"""Named graph snapshots and opt-in diagnosis of a single sanitized local log."""
from contextlib import closing
import json
from pathlib import Path
import re

from . import config, engineering, git, knowledge, queries


def metadata(db, policy):
    meta = dict(db.execute("SELECT name,value FROM meta WHERE name IN "
                           "('generation','inventory','policy','diagnostics')"))
    if meta.get("policy") != knowledge.fingerprint(policy):
        raise config.Invalid("Refresh the workspace before using this index.")
    return meta


def snapshot_key(name):
    if not name or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name):
        raise config.Invalid("Use a short snapshot name with letters, digits, dot, dash or underscore.")
    return "snapshot:" + name


def compare_graphs(first, second, limit):
    changes = list(engineering.file_changes(first, second))
    output = dict(before=first["generation"], after=second["generation"],
                  file_count=len(changes),
                  files=[dict(file=key, change=kind) for key, kind in changes[:limit]],
                  **engineering.edge_delta(first, second, limit))
    issues = []
    if max(output["added_edge_count"], output["removed_edge_count"], len(changes)) > limit:
        issues.append(dict(code="snapshot_limit"))
    if first["diagnostics"] or second["diagnostics"]:
        issues.append(dict(code="partial_snapshot"))
    return output, issues


def snapshot(policy, args):
    write = args.target == "create"
    if not (policy.state / "analysis.sqlite3").is_file():
        raise config.Invalid("Run refresh before saving an index snapshot.")
    with closing(knowledge.database(policy, write)) as db, db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        meta = metadata(db, policy)
        if write:
            key = snapshot_key(args.name)
            if db.execute("SELECT 1 FROM meta WHERE name=?", (key,)).fetchone():
                raise config.Invalid("Snapshot already exists. Use a different name.")
            graph = engineering.graph(db)
            graph.update(generation=meta["generation"], policy=meta["policy"],
                         diagnostics=len(json.loads(meta["diagnostics"])))
            db.execute("INSERT INTO meta VALUES (?,?)", (key, json.dumps(graph)))
            return meta["generation"], dict(name=args.name, files=len(graph["files"]),
                                            edges=len(graph["edges"])), (
                [dict(code="partial_snapshot")] if graph["diagnostics"] else [])
        graphs = []
        for name in args.snapshots:
            row = db.execute("SELECT value FROM meta WHERE name=?", (snapshot_key(name),)).fetchone()
            if not row:
                raise config.Invalid("Snapshot not found.")
            graph = json.loads(row[0])
            if graph["policy"] != meta["policy"]:
                raise config.Denied("Snapshot belongs to a different workspace policy.")
            graphs.append(graph)
        output, issues = compare_graphs(*graphs, args.limit)
        return None, output, issues


PATTERNS = [
    ("permission", re.compile(r"permission denied|access denied|unauthorized|forbidden|authentication failed", re.I)),
    ("missing_input", re.compile(r"no such file|file not found|cannot find (?:the )?(?:path|file)|missing required", re.I)),
    ("dependency", re.compile(r"could not resolve|module not found|unable to resolve|failed to download", re.I)),
    ("timeout", re.compile(r"timed out|deadline exceeded|timeout exceeded", re.I)),
    ("compilation", re.compile(r"compilation (?:error|failed)|error (?:CS|TS)\d+|syntaxerror", re.I)),
    ("tests", re.compile(r"tests? failed|failures:\s*[1-9]|failed tests", re.I)),
    ("generic_failure", re.compile(r"##\[error\]|\bfatal:|\berror:|exit(?:ed with)? code [1-9]|build failed", re.I)),
]
HINTS = {
    "permission": "Check the job identity and permissions on the named resource.",
    "missing_input": "Check checkout paths, generated files and preceding artifact downloads.",
    "dependency": "Check dependency coordinates, registry availability and lockfiles.",
    "timeout": "Compare the task timeout with its preceding run durations.",
    "compilation": "Check the compiler version and the earliest compiler diagnostic.",
    "tests": "Inspect the corresponding test report and failing test cases.",
    "generic_failure": "Inspect the preceding task output for a more specific error.",
}


def log_bytes(policy, value):
    path = config.validate_path(value).absolute()
    if any(git.link(p) for p in (path, *path.parents)):
        raise config.Denied("Use a regular log file without linked directories.")
    path = path.resolve(strict=True)
    if (path.is_relative_to(policy.root) or path.is_relative_to(policy.state)
            or any(part.casefold() == ".git" for part in path.parts)
            or path.suffix.lower() not in {".txt", ".log"} or path.stat().st_nlink != 1):
        raise config.Denied("Choose a separate sanitized .log or .txt outside source and state.")
    return git.bounded(path, 8 * 1024 * 1024)


def diagnose(policy, args):
    raw = log_bytes(policy, args.log)
    with closing(knowledge.database(policy, False)) as db:
        db.execute("BEGIN")
        meta = metadata(db, policy)
        target = policy.applications.get(args.target, args.target)
        initial = queries.roots(db, target, meta, False)
        if not initial:
            raise config.Invalid("No indexed pipeline entries for this target.")
        keys, edges, issues = queries.traverse(db, initial, False, args.limit)
        if json.loads(meta["diagnostics"]):
            issues.append(dict(code="partial_index"))
        evidence = []
        for key in sorted(keys):
            data = json.loads(db.execute("SELECT data FROM files WHERE id=?", (key,)).fetchone()[0])
            for fact in data["facts"]:
                if fact["kind"] in {"stage", "job", "tool", "deployment"}:
                    evidence.append((fact["name"], key, fact["line"], fact["kind"]))
        for edge in edges:
            if edge["target"]:
                evidence.append((Path(edge["path"]).name, edge["source"], edge["line"], "reference"))
        failures = []
        for number, line in enumerate(raw.decode("utf-8-sig", "replace").splitlines(), 1):
            category = next((name for name, regex in PATTERNS if regex.search(line)), None)
            if category is None:
                continue
            if len(failures) >= args.limit:
                issues.append(dict(code="failure_limit"))
                break
            candidates = []
            for token, key, at, kind in evidence:
                if (len(token) >= 3 and not token.startswith("[")
                        and re.search(r"(?<!\w)" + re.escape(token) + r"(?!\w)", line, re.I)):
                    candidates.append(dict(file=key, line=at, kind=kind))
                    if len(candidates) == 5:
                        break
            failures.append(dict(log_line=number, category=category,
                                 possible_sources=candidates, next_check=HINTS[category]))
        if not failures:
            issues.append(dict(code="no_recognized_failure"))
        first = next((f for f in failures if f["category"] != "generic_failure"),
                     failures[0] if failures else None)
        return meta["generation"], dict(first_specific_or_generic=first, signals=failures,
                                        correlation="same-line token match, not causal proof"), issues
