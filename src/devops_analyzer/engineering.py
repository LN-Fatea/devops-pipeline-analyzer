"""Compare local pipeline inputs without switching branches or writing to Git."""
from collections import defaultdict, deque
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3

import yaml

from . import config, git, knowledge, pipelines
from .discovery import scan


def checkout_for(policy, inventory, target):
    entries = inventory["repositories"]
    if target in policy.applications:
        path = Path(policy.applications[target])
        owners = [r for r in entries if path.is_relative_to(r["path"])]
        if owners:
            return max(owners, key=lambda r: len(Path(r["path"]).parts))
    exact = [r for r in entries if target == r["path"]]
    matches = exact or [r for r in entries if target in (r["name"], r["origin"])]
    if len(matches) != 1:
        raise config.Invalid("Select a unique checkout by workspace-relative path.")
    return matches[0]


def declarations(path, raw):
    """Retain scalar defaults in memory only for equality comparisons."""
    if not path.lower().endswith((".yml", ".yaml")):
        return {}
    try:
        doc = pipelines.document(raw.decode("utf-8-sig"))
    except (UnicodeError, ValueError, TypeError, yaml.YAMLError, RecursionError):
        return {}
    if not isinstance(doc, dict):
        return {}
    result = {}
    params = doc.get("parameters", [])
    if isinstance(params, list):
        params = {p["name"]: p for p in params if isinstance(p, dict)
                  and isinstance(p.get("name"), str)}
    events = doc.get("on")
    workflow = events.get("workflow_call") if isinstance(events, dict) else None
    inputs = workflow.get("inputs") if isinstance(workflow, dict) else doc.get("inputs")
    for kind, group in (("parameter", params), ("input", inputs)):
        if not isinstance(group, dict):
            continue
        for key, obj in group.items():
            if pipelines.label(key).startswith("["):
                continue
            if isinstance(obj, dict):
                value = obj.get("default")
                required = str(obj.get("required", "")).lower() == "true"
                line = getattr(obj, "line", None)
                if kind == "parameter" and "default" not in obj:
                    required = True
            else:
                value, required = obj, False
                line = getattr(group, "lines", {}).get(key)
            result[kind, key] = (value, required, line)
    return result


def changes_in_contract(before, after):
    changes = []
    for key in sorted(set(before) | set(after)):
        kind, name = key
        old, new = before.get(key), after.get(key)
        if new is None:
            change = "removed"
        elif old is None:
            change = "required_added" if new[1] else "optional_added"
        elif old[1] != new[1]:
            change = "now_required" if new[1] else "now_optional"
        elif old[0] != new[0]:
            change = "default_changed"
        else:
            continue
        changes.append(dict(kind=kind, name=name, change=change,
                            before_line=old[2] if old else None, after_line=new[2] if new else None))
    return changes


VERSIONS = {
    "java": r"(?:java-version|java\.version>|maven\.compiler\.release>|sourceCompatibility|(?:openjdk|temurin):)\s*[:=]?\s*['\x22]?(\d{1,2}(?:\.\d{1,2})?)",
    "node": r"(?:node-version|node:|[\x22']node[\x22'])\s*[:=]?\s*[\x22'~^>= ]*(\d{1,2}(?:\.\d{1,2})?)",
    "python": r"(?:python-version|python:|requires-python)\s*[:=]?\s*[\x22'~^>= ]*(\d{1,2}(?:\.\d{1,2})?)",
    "dotnet": r"(?:dotnet-version|TargetFramework>net|dotnet/sdk:)\s*[:=]?\s*['\x22]?(\d{1,2}(?:\.\d{1,2})?)",
}


def versions(raw):
    result = defaultdict(set)
    for line in raw.decode("utf-8", "replace").splitlines():
        if line.strip().startswith(("#", "//")):
            continue
        for tool, expression in VERSIONS.items():
            for value in re.findall(expression, line, re.I):
                result[tool].add(value)
    return result


def read_blobs(admin, records, issues):
    """Check sizes first, then read small groups instead of spawning Git per file."""
    def request(group, mode):
        source = b"".join(oid + b"\n" for _, oid in group)
        return git.run("cat-file", mode, admin=admin, source=source)

    def contents(group):
        data = request(group, "--batch")
        offset = 0
        for path, oid in group:
            end = data.find(b"\n", offset)
            header = data[offset:end].split()
            if end < 0 or len(header) != 3 or header[:2] != [oid, b"blob"]:
                raise git.Unavailable("invalid_blob_response")
            offset = end + 1 + int(header[2])
            if data[offset:offset + 1] != b"\n":
                raise git.Unavailable("incomplete_blob")
            yield path, data[end + 1:offset]
            offset += 1

    if not records:
        return
    headers = request(records, "--batch-check").splitlines()
    if len(headers) != len(records):
        raise git.Unavailable("incomplete_object_list")
    group, total = [], 0
    for (path, oid), header in zip(records, headers):
        fields = header.split()
        if len(fields) != 3 or fields[:2] != [oid, b"blob"]:
            raise git.Unavailable("invalid_blob")
        size = int(fields[2])
        if size > pipelines.LIMIT:
            issues.append(dict(path=path, code="oversize_source"))
            continue
        if total + size > 8 * 1024 * 1024 or len(group) >= 512:
            yield from contents(group)
            group, total = [], 0
        group.append((path, oid))
        total += size
    if group:
        yield from contents(group)


class Overlay(knowledge.Builder):
    def __init__(self, db, policy, checkout):
        super().__init__(db, policy, False)
        self.checkout = checkout
        self.contracts = {}
        self.versions = {}

    def add(self, checkout, name, revision, raw):
        if checkout == self.checkout and not revision:
            key = knowledge.node_id(checkout, name)
            self.contracts[key] = declarations(name, raw)
            self.versions[key] = versions(raw)
        super().add(checkout, name, revision, raw)

    def read_tree(self, admin, revision, inventory):
        if revision == "STAGED":
            entries = git.run("ls-files", "--stage", "-z", admin=admin)
        else:
            entries = git.run("ls-tree", "-r", "-z", revision, admin=admin)
        nested = {Path(r["path"]) for r in inventory["repositories"]
                  if r["path"] != self.checkout and Path(r["path"]).is_relative_to(self.checkout)}
        blocked = set(map(Path, inventory["excluded"]))
        records = []
        for entry in entries.split(b"\0"):
            if not entry:
                continue
            header, _, name = entry.partition(b"\t")
            mode, second, third = header.split()
            path = os.fsdecode(name)
            rel = Path(self.checkout) / path
            if (mode not in (b"100644", b"100755") or rel.anchor or ".." in rel.parts
                    or any(p.casefold() == ".git" for p in rel.parts)
                    or any(p in nested or p in blocked or self.policy.blocked(p)
                           for p in (rel, *rel.parents))):
                continue
            if not pipelines.candidate(rel) and rel.as_posix() not in self.policy.applications.values():
                continue
            if revision == "STAGED" and third != b"0":
                raise config.Invalid("Resolve unmerged pipeline entries before comparing staged content.")
            records.append((path, second if revision == "STAGED" else third))
        for path, raw in read_blobs(admin, records, self.issues):
            self.add(self.checkout, path, "", raw)


def graph(db):
    files = {}
    for row in db.execute("SELECT id, checkout, revision, digest, data FROM files ORDER BY id"):
        facts = json.loads(row["data"])["facts"]
        files[row["id"]] = dict(checkout=row["checkout"], revision=row["revision"],
                                digest=row["digest"],
                                conditional=any(f["kind"] == "condition" for f in facts))
    edges = []
    for row in db.execute("SELECT * FROM edges ORDER BY source,target,data"):
        data = json.loads(row["data"])
        edges.append(dict(source=row["source"], target=row["target"], status=row["status"],
                          kind=data["kind"], path=data["path"], repo=data["repo"],
                          ref=data["ref"], line=data["line"]))
    return {"files": files, "edges": edges}


def file_changes(left, right, checkout=None):
    old, new = left["files"], right["files"]
    for key in sorted(old.keys() | new.keys()):
        row = new.get(key) or old[key]
        if checkout is not None and (row["revision"] or row["checkout"] != checkout):
            continue
        if key not in old:
            yield key, "added"
        elif key not in new:
            yield key, "deleted"
        elif old[key]["digest"] != row["digest"]:
            yield key, "modified"


def reverse(graphs):
    parents = defaultdict(list)
    for side, graph_data in graphs.items():
        for edge in graph_data["edges"]:
            if edge["target"]:
                parents[edge["target"]].append((side, edge))
    return parents


def callers(key, graphs, parents, limit, refs):
    """Keep a shortest evidence chain per side, revision and conditional state."""
    results, visited = [], set()
    queue = deque()
    for side, data in graphs.items():
        for node, row in data["files"].items():
            rev = row["revision"]
            if node == key or (rev and node == key + "@" + rev):
                queue.append((side, node, [], False, rev))
    while queue:
        side, node, chain, conditional, revision = queue.popleft()
        state = side, node, conditional, revision
        if state in visited:
            continue
        visited.add(state)
        for graph_side, edge in parents[node]:
            if side != graph_side or any(e["source"] == edge["source"] for e in chain):
                continue
            source = edge["source"]
            if source == key:
                continue
            guarded = conditional or graphs[side]["files"][source]["conditional"]
            route = [edge, *chain]
            if len(results) >= limit or len(route) > 64:
                return results, True
            ref = next((e["ref"] for e in reversed(route) if e["ref"]), "")
            if revision:
                if re.fullmatch("[0-9a-fA-F]{40,64}", ref):
                    relation = "pinned_commit"
                elif ref.startswith("refs/tags/") or ("refs/tags/" + ref in refs
                        and "refs/heads/" + ref not in refs and "refs/remotes/origin/" + ref not in refs):
                    relation = "pinned_tag"
                else:
                    relation = "separate_revision"
            else:
                relation = "potential_impact"
            results.append(dict(side=side, consumer=source, distance=len(route),
                                conditional_file=guarded, classification=relation,
                                resolved_revision=revision or None, chain=route))
            queue.append((side, source, route, guarded, revision))
    return results, False


def edge_delta(left, right, limit):
    """Compare structural calls without treating line shifts as rewiring."""
    def signature(edge):
        return tuple(edge[k] for k in ("source", "target", "status", "kind", "path", "repo", "ref"))

    old, new = ({signature(e): e for e in graph["edges"]} for graph in (left, right))
    added = [v for k, v in new.items() if k not in old]
    removed = [v for k, v in old.items() if k not in new]
    return dict(added_edge_count=len(added), removed_edge_count=len(removed),
                added_edges=added[:limit], removed_edges=removed[:limit])


def regression(change):
    checks = []
    if change["change"] == "deleted":
        checks.append("Verify old callers have replacement paths.")
    if change["contract_changes"]:
        checks.append("Check explicit arguments and callers that rely on defaults.")
    if change["technology_changes"]:
        checks.append("Rebuild and run compatibility tests with both toolchains.")
    if any(c["conditional_file"] for c in change["consumers"]):
        checks.append("Exercise matching and skipped trigger conditions.")
    if any(c["classification"] != "potential_impact" for c in change["consumers"]):
        checks.append("Verify the actual resolved revision before planning upgrades.")
    return checks or ["Compare the affected pipeline steps and produced artifacts."]


def impact(policy, args):
    inventory, diagnostics = scan(policy)
    row = checkout_for(policy, inventory, args.repo or args.target)
    checkout = row["path"]
    admin = git.locate(policy, policy.root / checkout)[0]
    start = knowledge.commit(admin, args.before or "HEAD")
    end = ("STAGED" if args.staged else "WORKTREE" if args.working_tree
           else knowledge.commit(admin, args.after))
    graphs, views = {}, {}
    for side, revision in (("before", start), ("after", end)):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            db.executescript(knowledge.DDL)
            view = Overlay(db, policy, checkout)

            def visit(owner, path):
                if owner.row["path"] != checkout or revision == "WORKTREE":
                    view.visit(owner, path)

            current, notices = scan(policy, visitor=visit)
            if current != inventory:
                raise config.Invalid("Workspace changed during analysis. Retry on a stationary workspace.")
            if revision != "WORKTREE":
                view.read_tree(admin, revision, inventory)
            _, issues = view.finish(inventory, [])
            diagnostics.extend(dict(item, side=side) for item in notices if item not in diagnostics)
            diagnostics.extend(dict(item, side=side) for item in issues)
            graphs[side] = graph(db)
            views[side] = view.contracts, view.versions
    left, right = graphs.values()
    changes = list(file_changes(left, right, checkout))
    parents = reverse(graphs)
    output = dict(checkout=checkout, before=start, after=end, changed_count=len(changes),
                  changes=[], excluded_count=len(inventory["excluded"]),
                  **edge_delta(left, right, args.limit))
    if max(output["added_edge_count"], output["removed_edge_count"]) > args.limit:
        diagnostics.append(dict(code="edge_limit"))
    if len(changes) > args.limit:
        diagnostics.append(dict(code="change_limit"))
    remaining = args.limit * 4
    for key, kind in changes[:args.limit]:
        routes, truncated = callers(key, graphs, parents, remaining, set(row["refs"]))
        remaining -= len(routes)
        if truncated:
            diagnostics.append(dict(code="consumer_limit", path=key))
        old, new = (v[0].get(key, {}) for v in views.values())
        first, last = (v[1].get(key, {}) for v in views.values())
        technology = [dict(tool=t, before=sorted(first.get(t, [])), after=sorted(last.get(t, [])))
                      for t in sorted(first.keys() | last.keys()) if first.get(t) != last.get(t)]
        contract = changes_in_contract(old, new)
        if len(contract) > args.limit:
            diagnostics.append(dict(code="contract_limit", path=key))
        change = dict(file=key, change=kind, contract_changes=contract[:args.limit],
                      technology_changes=technology, consumers=routes)
        change["regression_checks"] = regression(change)
        output["changes"].append(change)
    return None, output, diagnostics
