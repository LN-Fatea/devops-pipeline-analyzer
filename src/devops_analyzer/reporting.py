"""One evidence model for structured and human-readable local reports."""
from argparse import Namespace
from collections import Counter
from contextlib import closing
import json
from pathlib import Path, PureWindowsPath
import re

from . import config, evidence, git, governance, knowledge, queries

FORMATS = {"json": ".json", "html": ".html", "markdown": ".md", "mermaid": ".mmd"}


def aggregate(db, meta):
    # Fixed keys only. Never emit database values as keys, paths, IDs or input text.
    inventory = json.loads(meta["inventory"])
    totals = dict(checkouts=len(inventory["repositories"]), exclusions=len(inventory["excluded"]),
                  files=db.execute("SELECT count(*) FROM files").fetchone()[0],
                  diagnostics=len(json.loads(meta["diagnostics"])))
    for platform in ("azure", "azure-classic", "github", "bitbucket", "gitlab", "jenkins"):
        totals[platform] = db.execute(
            "SELECT count(*) FROM files WHERE platform=? AND revision=''", (platform,)).fetchone()[0]
    totals["references"], totals["resolved"] = db.execute(
        "SELECT count(*),count(target) FROM edges").fetchone()
    totals["unresolved"] = totals["references"] - totals["resolved"]
    return totals


def build(policy, args):
    with closing(knowledge.database(policy, False)) as db:
        db.execute("BEGIN")
        meta = evidence.metadata(db, policy)
        if args.command == "diagnostics":
            return None, aggregate(db, meta), []
        request = Namespace(command="explain", target=args.target, environments=None,
                            variable=None, artifact=None, limit=args.limit)
        result, issues = queries.focused(db, request, policy, meta)
        files = result.get("files", [])
        edges = result.get("relationships", [])
        entries = result["entries"]
        if args.run_evidence and (len(entries) != 1 or any(
                issue["code"] == "node_limit" for issue in issues)):
            raise config.Invalid("Choose a single complete entry scope for run evidence.")
        run = governance.run_evidence(policy, args.run_evidence, entries, meta["generation"])
        settings = governance.rules(policy, args.rules)
        excluded = len(json.loads(meta["inventory"])["excluded"])
        resolved = sum(e["status"] == "resolved" for e in edges)
        incomplete = bool(issues or resolved != len(edges) or excluded)
        findings = governance.evaluate(files, edges, settings, run, incomplete)
        summary = dict(files=len(files), references=len(edges), resolved=resolved,
                       unresolved=len(edges) - resolved, workspace_exclusions=excluded,
                       workspace_diagnostics=len(json.loads(meta["diagnostics"])),
                       selected_diagnostics=len(issues), findings=dict(Counter(
                           finding["outcome"] for finding in findings)))
        # Labels and locations only. Leave argument values and raw expressions out.
        sources = [dict(id=f["id"], revision=f["revision"], platform=f["platform"],
                        fingerprint=f["fingerprint"]) for f in files]
        steps = [dict(file=f["id"], line=item["line"], kind=item["kind"],
                      name=(item["name"] + " " + item["version"] if item["kind"] == "runtime"
                            else item["name"]), scope=item["scope"])
                 for f in files for item in f["facts"] if item["kind"] in {
                     "trigger", "job", "stage", "deployment", "environment", "tool",
                     "condition", "depends_on", "produces", "consumes", "step", "runtime"}]
        links = [{k: edge[k] for k in ("source", "line", "target", "kind", "status")}
                 for edge in edges]
        result = dict(entries=entries, summary=summary, sources=sources, relationships=links,
                      findings=findings, run=run, flow=steps,
                      limitations=["Static declarations in source order within each file.",
                                   "Refresh after edits. Coverage counts observed references only.",
                                   "Unknown controls require separate evidence."])
        if incomplete:
            result["limitations"].append("Incomplete scope. Review diagnostics and exclusions.")
        return meta["generation"], result, issues


def destination(policy, filename, fmt):
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", filename)
            or Path(filename).suffix.lower() != FORMATS[fmt]
            or PureWindowsPath(filename).stem.upper().split(".")[0] in
            {"CON", "PRN", "AUX", "NUL", *("COM%d" % n for n in range(1, 10)),
             *("LPT%d" % n for n in range(1, 10))}):
        raise config.Invalid("Use a plain report filename with an extension matching --format.")
    directory = policy.reports
    if (directory.resolve().is_relative_to(policy.root) or directory.is_relative_to(policy.state)
            or any(p.casefold() == ".git" for p in directory.parts)
            or any(git.link(p) for p in (directory, *directory.parents))):
        raise config.Denied("Use a dedicated report directory outside source, Git metadata and state.")
    directory.mkdir(parents=True, exist_ok=True)
    return directory / filename


def export(policy, args, response):
    from . import render
    fmt = args.format
    if fmt == "json":
        body = json.dumps(response, indent=2, sort_keys=True)
    elif fmt == "html":
        body = render.html_page(response)
    elif fmt == "markdown":
        body = render.markdown(response)
    else:
        body = render.mermaid(response)
    if args.output:
        path = destination(policy, args.output, fmt)
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(body + "\n")
        return json.dumps(dict(command=args.command, status=response["status"],
                               output=args.output, format=fmt, coverage=response["coverage"]))
    return body
