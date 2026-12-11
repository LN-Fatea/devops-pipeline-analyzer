"""Bounded queries over one consistent generation."""
from collections import deque
from contextlib import closing
import json

from . import config
from .knowledge import database, fingerprint


def roots(db, target, meta, reverse):
    if db.execute("SELECT 1 FROM files WHERE id=?", (target,)).fetchone():
        return [target]
    rows = json.loads(meta["inventory"])["repositories"]
    selected = [r for r in rows if r["path"] == target]
    if not selected:
        selected = [r for r in rows if target in (r["name"], r["origin"])]
    if len(selected) > 1:
        raise config.Invalid("Ambiguous checkout. Use its workspace-relative path.")
    if not selected:
        raise config.Invalid("Unknown target. Search for an indexed path or refresh the index.")
    condition = ("AND id IN (SELECT target FROM edges WHERE target IS NOT NULL)" if reverse
                 else "AND revision='' AND platform NOT IN ('support','configuration')")
    result = db.execute("SELECT id FROM files WHERE checkout=? " + condition + " ORDER BY id",
                        (selected[0]["path"],))
    return [r[0] for r in result]


def traverse(db, initial, reverse, limit):
    src, dst = ("target", "source") if reverse else ("source", "target")
    queue = deque((key, ()) for key in initial)
    seen, edges, notices = set(), [], []
    while queue:
        key, ancestors = queue.popleft()
        if key in seen:
            continue
        if len(seen) >= limit:
            notices.append(dict(code="node_limit", path=key))
            break
        seen.add(key)
        chain = ancestors + (key,)
        for row in db.execute(f"SELECT * FROM edges WHERE {src}=? ORDER BY rowid", (key,)):
            if len(edges) >= limit * 4:
                notices.append(dict(code="edge_limit", path=key))
                return seen, edges, notices
            other = row[dst]
            edge = dict(source=row["source"], target=row["target"], status=row["status"],
                        **json.loads(row["data"]))
            edges.append(edge)
            if other in chain:
                notices.append(dict(code="cycle", path=key, target=other))
            elif other and other not in seen:
                queue.append((other, chain))
    # Multiple entry points may mask a cycle during breadth-first discovery.
    children = {key: [] for key in seen}
    for edge in edges:
        if edge["target"] in seen and edge["source"] in seen:
            children[edge["source"]].append(edge["target"])
    active, finished = set(), set()
    def visit(key):
        if key in active:
            if not any(n["code"] == "cycle" for n in notices):
                notices.append(dict(code="cycle", path=key))
            return
        if key not in finished:
            active.add(key)
            for child in children[key]:
                visit(child)
            active.remove(key)
            finished.add(key)
    for key in sorted(seen):
        visit(key)
    return seen, edges, notices


def bindings(facts):
    """Record same-file lexical candidates. Never collapse conditional alternatives."""
    result = []
    for use in facts:
        if use["kind"] != "reference" or use["name"].startswith("["):
            continue
        candidates = [d for d in facts if d["kind"] == "definition"
                      and d["name"] == use["name"] and (not d["scope"]
                      or d["scope"] == use["scope"] or use["scope"].startswith(d["scope"] + "/"))]
        if candidates:
            depth = max(len(d["scope"]) for d in candidates)
            closest = [d for d in candidates if len(d["scope"]) == depth]
            result.append(dict(name=use["name"], line=use["line"],
                               candidate_lines=[d["line"] for d in closest],
                               status="lexical_candidate" if len(closest) == 1 else "ambiguous"))
    return result


def focused(db, args, policy, meta):
    reverse = args.command == "consumers"
    target = policy.applications.get(args.target, args.target)
    initial = roots(db, target, meta, reverse)
    if not initial and reverse:
        return {"entries": [], "files": [], "relationships": []}, [dict(code="no_resolved_consumers")]
    if not initial:
        return {"entries": []}, [dict(code="no_pipeline_entries")]
    seen, edges, issues = traverse(db, initial, reverse, args.limit)
    output = dict(entries=initial[:args.limit], files=[], relationships=edges)
    incoming = {}
    for edge in edges:
        for argument in edge.pop("arguments", []):
            if edge["target"] and not argument["name"].startswith("["):
                incoming.setdefault((edge["target"], argument["name"]), []).append(
                    dict(caller=edge["source"], **argument))
    matches = []
    envs = args.environments.split(",") if args.environments else []
    comparisons = {env: [] for env in envs}
    remaining = args.limit * 8
    for key in sorted(seen):
        row = db.execute("SELECT * FROM files WHERE id=?", (key,)).fetchone()
        data = json.loads(row["data"])
        file = dict(id=key, platform=row["platform"], revision=row["revision"] or "working-tree",
                    fingerprint=row["digest"][:12])
        output["files"].append(file)
        facts = data["facts"]
        if args.command in ("explain", "analyze", "trace"):
            selected = facts if not args.variable else [f for f in facts if f["name"] == args.variable]
            file["bindings"] = bindings(selected[:args.limit * 8])[:args.limit]
            supplied = []
            for definition in selected:
                if definition.get("source") not in ("parameters", "inputs"):
                    continue
                options = incoming.get((key, definition["name"]), [])
                if options:
                    supplied.append(dict(name=definition["name"], declaration=definition["line"],
                                         default=definition["value"], callers=options[:args.limit]))
            if supplied:
                file["supplied_inputs"] = supplied[:args.limit]
        if args.command in ("analyze", "explain"):
            if len(facts) > remaining:
                issues.append(dict(code="fact_limit", path=key))
            file["facts"] = sorted(facts, key=lambda f: f["line"])[:remaining]
            remaining -= len(file["facts"])
        if args.command == "trace":
            kinds = ("definition", "reference") if args.variable else ("produces", "consumes")
            for fact in facts:
                if fact["kind"] in kinds and fact["name"] == (args.variable or args.artifact):
                    matches.append(dict(file=key, **fact))
        if envs:
            for env in envs:
                scopes = {f["scope"] for f in facts if f["kind"] == "environment"
                          and f["name"].casefold() == env.casefold()}
                for f in facts:
                    if f["kind"] == "definition" and f["scope"] in scopes:
                        comparisons[env].append(dict(file=key, **f))
                    if f["kind"] == "environment" and f["name"].casefold() == env.casefold():
                        comparisons[env].append(dict(file=key, **f))
    if args.command == "trace":
        output["matches"] = matches[:args.limit]
        if not matches:
            issues.append(dict(code="no_static_match"))
        if len(matches) > args.limit:
            issues.append(dict(code="match_limit"))
    if envs:
        output["environments"] = {k: v[:args.limit] for k, v in comparisons.items()}
        if any(not v or len(v) > args.limit for v in comparisons.values()):
            issues.append(dict(code="incomplete_environment_comparison"))
    diagnostics = json.loads(meta["diagnostics"])
    output["index_diagnostics"] = len(diagnostics)
    if reverse and diagnostics:
        issues.append(dict(code="incomplete_reverse_coverage"))
    for item in diagnostics:
        if item["path"] in seen or item["code"] in {
                "unreadable_directory", "unreadable_entry", "external_git_storage",
                "submodule_unavailable", "link_skipped", "oversize_source"}:
            issues.append(item)
    return output, issues


def query(policy, args):
    with closing(database(policy, False)) as db:
        db.execute("BEGIN")
        meta = dict(db.execute("SELECT name,value FROM meta WHERE name NOT LIKE 'snapshot:%'"))
        if meta.get("policy") != fingerprint(policy):
            raise config.Invalid("Workspace policy or parser changed. Refresh before querying.")
        if args.command == "search":
            term = args.target.lower()
            rows = db.execute("""SELECT id,platform FROM files
                WHERE instr(lower(id), ?) OR instr(lower(platform), ?)
                ORDER BY id LIMIT ?""", (term, term, args.limit + 1)).fetchall()
            matches = [dict(r) for r in rows]
            issues = [dict(code="search_limit")] if len(matches) > args.limit else []
            result = {"matches": matches[:args.limit],
                      "index_diagnostics": len(json.loads(meta["diagnostics"]))}
        else:
            result, issues = focused(db, args, policy, meta)
        return meta["generation"], result, issues
