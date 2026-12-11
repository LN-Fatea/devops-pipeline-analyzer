"""Evaluate fixed checks against bounded evidence without executing policy code."""
from datetime import date
import math
import re

import yaml

from . import config, git


DEFAULTS = {
    "immutable_ref": ("high", "External references use full commit IDs",
                      "Review the selected upstream revision and pin its full commit ID."),
    "inline_value": ("high", "Sensitive environment keys avoid literal values",
                     "Review the assignment and use a managed secret reference."),
    "permissions": ("high", "GitHub permissions avoid write-all",
                    "Grant only the permissions needed by this job."),
    "resolution": ("medium", "Static dependencies resolve locally",
                   "Check excluded paths, repository aliases and local Git revisions."),
    "approval": ("high", "Production approval has run evidence",
                 "Obtain approval evidence for this exact entry and run."),
    "runtime": ("medium", "Runtime declarations meet configured minimums",
                "Update the runtime and check the build and deployment images together."),
}
LEVELS = ("critical", "high", "medium", "low", "info")


def supplied(policy, value):
    path = config.validate_path(value).absolute()
    if any(git.link(p) for p in (path, *path.parents)):
        raise config.Denied("Select an unlinked local input.")
    path = path.resolve(strict=True)
    if (path.is_relative_to(policy.root) or path.is_relative_to(policy.state)
            or path.stat().st_nlink != 1 or path.suffix.lower() not in (".yaml", ".yml", ".json")
            or any(part.casefold() == ".git" for part in path.parts)):
        raise config.Denied("Use a separate YAML or JSON input outside source and state.")
    try:
        raw = git.bounded(path, 131072)
        data = yaml.load(raw, Loader=config.Loader)
    except (ValueError, TypeError, yaml.YAMLError, RecursionError):
        raise config.Invalid("Malformed rules or run evidence.") from None
    if not isinstance(data, dict):
        raise config.Invalid("Expected a mapping.")
    return data


def rules(policy, path):
    data = supplied(policy, path) if path else {}
    levels = data.get("severity", {})
    minimum = data.get("minimum_versions", {})
    exceptions = data.get("exceptions", [])
    if (set(data) - {"severity", "minimum_versions", "exceptions"}
            or not isinstance(levels, dict) or set(levels) - DEFAULTS.keys()
            or not all(v in LEVELS for v in levels.values())
            or not isinstance(minimum, dict) or set(minimum) - {"java", "python", "node", "dotnet"}
            or not all(isinstance(v, str) and re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){0,2}", v)
                       for v in minimum.values())
            or not isinstance(exceptions, list) or len(exceptions) > 200):
        raise config.Invalid("Invalid rule configuration. Quote version numbers.")
    exemptions = {}
    for item in exceptions:
        if (not isinstance(item, dict) or set(item) != {"rule", "file", "reason", "expires"}
                or not all(isinstance(item[k], str) and item[k].strip() for k in ("rule", "file", "reason"))
                or item["rule"] not in DEFAULTS or len(item["reason"]) > 500):
            raise config.Invalid("Exceptions need a rule, exact file ID, reason and expiration date.")
        try:
            expires = date.fromisoformat(str(item["expires"]))
        except ValueError:
            raise config.Invalid("Use an ISO date for exception expiry.") from None
        key = item["rule"], item["file"]
        if key in exemptions:
            raise config.Invalid("Duplicate exception.")
        exemptions[key] = expires
    return levels, minimum, exemptions


def run_evidence(policy, path, entries, generation):
    if not path:
        return None
    data = supplied(policy, path)
    fields = {"entry", "generation", "run_id", "duration_seconds", "cost", "currency",
              "production_approved"}
    if (set(data) - fields or not ({"production_approved", "cost", "duration_seconds"} & data.keys())
            or entries != [data.get("entry")] or data.get("generation") != generation
            or not isinstance(data.get("run_id"), str)
            or not re.fullmatch(r"[\w.-]{1,64}", data["run_id"])):
        raise config.Invalid("Run evidence must identify one matching entry, generation and run ID.")
    for key in ("duration_seconds", "cost"):
        if key in data and (type(data[key]) not in (int, float)
                            or not 0 <= data[key] <= 1e15 or not math.isfinite(data[key])):
            raise config.Invalid("Run metrics must be finite, nonnegative numbers.")
    if (("cost" in data) != ("currency" in data) or ("cost" in data and
            not re.fullmatch("[A-Z]{3}", str(data["currency"])))
            or ("production_approved" in data and type(data["production_approved"]) is not bool)):
        raise config.Invalid("Use a three-letter currency with cost and a boolean for approval.")
    return {k: v for k, v in data.items() if k in {"duration_seconds", "cost", "currency",
                                                   "production_approved"}}


def version(value):
    parts = tuple(map(int, value.split(".")))
    return parts + (0,) * (3 - len(parts))


def evaluate(files, edges, settings, run, incomplete):
    levels, minimum, exceptions = settings
    results = []
    applicable = set()

    def add(rule, outcome, path=None, line=None, detail=""):
        severity, title, advice = DEFAULTS[rule]
        result = dict(rule=rule, title=title, severity=levels.get(rule, severity), outcome=outcome,
                      file=path, line=line, detail=detail, recommendation="")
        expires = exceptions.get((rule, path))
        if outcome == "fail" and expires and expires >= date.today():
            result.update(outcome="excepted", underlying="fail", expires=expires.isoformat())
        if result["outcome"] in ("fail", "unknown"):
            result["recommendation"] = advice
        results.append(result)
        applicable.add(rule)

    for edge in edges:
        if edge["repo"]:
            ref = edge["ref"]
            outcome = ("unknown" if ref.startswith("[") or "$" in ref else
                       "pass" if re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", ref) else "fail")
            add("immutable_ref", outcome, edge["source"], edge["line"], edge["kind"])
        if edge["status"] != "resolved":
            add("resolution", "unknown", edge["source"], edge["line"], edge["status"])

    observed_tools = set()
    production_sites = sum(f["kind"] in ("environment", "deployment")
                           and f["name"].casefold() in ("prod", "production")
                           for file in files for f in file["facts"])
    for file in files:
        for f in file["facts"]:
            kind, name = f["kind"], f["name"]
            at = file["id"], f["line"]
            if kind == "artifact_action":
                add("immutable_ref", "pass" if f["pinned"] else "fail", *at, name)
            elif kind == "sensitive_literal":
                add("inline_value", "fail", *at, "Potential literal assignment. Inspect locally.")
            elif kind == "permission":
                add("permissions", "fail", *at, "Explicit write-all declaration")
            elif kind in ("environment", "deployment") and name.casefold() in ("prod", "production"):
                observed = (run or {}).get("production_approved") if production_sites == 1 else None
                add("approval", {True: "pass", False: "fail", None: "unknown"}[observed],
                    *at, "Multiple production declarations need individual evidence" if production_sites > 1
                    else "Applies only to the supplied run" if observed is not None else "No run evidence")
            elif kind == "runtime" and name in minimum:
                observed_tools.add(name)
                floor = minimum[name]
                outcome = "pass" if version(f["version"]) >= version(floor) else "fail"
                add("runtime", outcome, *at, f"{name} {f['version']} (minimum {floor})")

    for tool in sorted(minimum.keys() - observed_tools):
        add("runtime", "unknown", detail=f"No static version for {tool} in the selected scope")
    for rule in DEFAULTS:
        if rule in applicable:
            continue
        if rule == "runtime" and not minimum:
            add(rule, "not_applicable", detail="No runtime minimum configured")
        elif incomplete or not files or rule == "approval" or (rule == "runtime" and minimum):
            add(rule, "unknown", detail="Insufficient evidence in the selected scope")
        elif rule == "resolution" and edges:
            add(rule, "pass", detail="All observed references resolved")
        elif rule in ("inline_value", "permissions") and any(
                f["platform"] == "github" or (rule == "inline_value" and
                f["platform"] in ("azure", "gitlab", "bitbucket")) for f in files):
            add(rule, "pass", detail="No matching pattern in inspected declarations")
        else:
            add(rule, "not_applicable", detail="No relevant declaration observed")
    order = ("fail", "unknown", "excepted", "pass", "not_applicable")
    return sorted(results, key=lambda r: (order.index(r["outcome"]), LEVELS.index(r["severity"]),
                                          r["rule"], r["file"] or "", r["line"] or 0))
