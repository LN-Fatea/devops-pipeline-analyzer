"""Command entry point. JSON stdout is the machine interface."""
import argparse
import json
from pathlib import Path
import sys
import sqlite3

from . import config, engineering, evidence, git, knowledge, queries, reporting
from .discovery import scan


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise config.Invalid("Invalid arguments. Use --help for command syntax.")


def execute(argv, response):
    parser = Parser(prog="devops-analyzer", allow_abbrev=False)
    indexed = ("index", "refresh")
    reports = ("assess", "document", "report", "diagnostics")
    queries_with_target = ("search", "analyze", "explain", "resolve", "dependencies",
                           "consumers", "trace", "compare", "snapshot", "diagnose",
                           "assess", "document", "report")
    parser.add_argument("command", choices=("init", "doctor", "discover", "inventory",
                                            "impact", "diagnostics", *indexed, *queries_with_target))
    parser.add_argument("target", nargs="?", help="Checkout, file, application or search term")
    parser.add_argument("snapshots", nargs="*", help="Two names for snapshot compare")
    parser.add_argument("--repo", help="Checkout to inspect for impact")
    parser.add_argument("--from", dest="before", help="Local baseline ref")
    parser.add_argument("--to", dest="after", help="Local comparison ref")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--working-tree", action="store_true")
    mode.add_argument("--staged", action="store_true")
    parser.add_argument("--name", help="New immutable snapshot name")
    parser.add_argument("--log", help="Sanitized local log outside source and state")
    parser.add_argument("--limit", type=int, default=40, help="Query size, 1 to 500")
    traces = parser.add_mutually_exclusive_group()
    traces.add_argument("--variable")
    traces.add_argument("--artifact")
    parser.add_argument("--environments", help="Two comma-separated environment names")
    parser.add_argument("--root", help="Existing local repository directory (init only)")
    parser.add_argument("--config", default="workspace.yaml")
    parser.add_argument("--format", choices=tuple(reporting.FORMATS))
    parser.add_argument("--rules", help="External declarative YAML or JSON policy")
    parser.add_argument("--run-evidence", help="External run measurements for a single entry")
    parser.add_argument("--output", help="New filename inside workspace.reports")
    args = parser.parse_args(argv)
    response["command"] = args.command
    args.format = args.format or ("markdown" if args.command == "document" else "json")
    if args.command not in reports and (args.format != "json" or args.output is not None):
        raise config.Invalid("File output and other formats require a reporting command.")
    if args.command not in ("report", "assess", "document") and (
            args.rules is not None or args.run_evidence is not None or args.format != "json"):
        raise config.Invalid("Use report, document or assess for governance options.")
    if args.output == "" or args.rules == "" or args.run_evidence == "":
        raise config.Invalid("Supply a nonempty path.")
    if not 1 <= args.limit <= 500:
        raise config.Invalid("Use --limit from 1 to 500.")
    if (args.command in queries_with_target) != bool(args.target):
        raise config.Invalid("Provide one target for queries only.")
    if (args.command == "trace") != bool(args.variable or args.artifact):
        raise config.Invalid("trace requires --variable or --artifact.")
    revision_compare = args.command == "compare" and bool(args.before or args.after)
    if (args.command == "impact") != bool(args.repo):
        raise config.Invalid("impact requires --repo CHECKOUT.")
    if args.command == "impact":
        if not (args.working_tree or args.staged) or args.after:
            raise config.Invalid("Choose --working-tree or --staged for impact. Use compare for two refs.")
    elif args.working_tree or args.staged or ((args.before or args.after) and not revision_compare):
        raise config.Invalid("Unexpected comparison options.")
    if revision_compare and not (args.before and args.after):
        raise config.Invalid("Supply both --from and --to.")
    if (args.command == "diagnose") != bool(args.log):
        raise config.Invalid("diagnose requires --log PATH.")
    if args.command == "snapshot":
        if not ((args.target == "create" and args.name and not args.snapshots) or
                (args.target == "compare" and not args.name and len(args.snapshots) == 2)):
            raise config.Invalid("Use snapshot create --name NAME or snapshot compare A B.")
    elif args.snapshots or args.name:
        raise config.Invalid("Unexpected snapshot arguments.")
    if args.command == "compare" and not revision_compare:
        names = [v.strip() for v in (args.environments or "").split(",")]
        if len(names) != 2 or not all(names) or names[0].casefold() == names[1].casefold():
            raise config.Invalid("compare requires --environments DEV,PROD.")
        args.environments = ",".join(names)
    elif args.environments is not None:
        raise config.Invalid("--environments requires compare.")
    file = config.validate_path(args.config).absolute()
    if args.command == "init":
        if args.root is None:
            raise config.Invalid("init requires --root PATH.")
        config.initialize(file, args.root)
        response["results"] = {"configuration_created": True}
        return 0
    if args.root is not None:
        raise config.Invalid("--root applies only to init.")
    policy = config.load(file)
    if args.command in reports:
        generation, result, issues = reporting.build(policy, args)
        code = 3 if issues else 0
        response.update(status="partial" if issues else "complete", results=result,
                        generation=generation, freshness="indexed_snapshot_not_checked_against_disk",
                        diagnostics=issues[:args.limit], coverage={"diagnostics": len(issues),
                        "omitted_diagnostics": max(0, len(issues) - args.limit)})
        return code, reporting.export(policy, args, response)
    if args.command in indexed or args.command in queries_with_target or args.command == "impact":
        if args.command == "impact" or revision_compare:
            generation, result, issues = engineering.impact(policy, args)
            freshness = "live_local_comparison"
        elif args.command == "snapshot":
            generation, result, issues = evidence.snapshot(policy, args)
            freshness = "retained_generation"
        elif args.command == "diagnose":
            generation, result, issues = evidence.diagnose(policy, args)
            freshness = "supplied_log_and_indexed_snapshot"
        elif args.command in indexed:
            git.run("--version")
            generation, result, issues = knowledge.update(policy, args.command == "refresh")
            freshness = "new_generation"
        else:
            generation, result, issues = queries.query(policy, args)
            freshness = "indexed_snapshot_not_checked_against_disk"
        response.update(results=result, generation=generation, freshness=freshness,
                        diagnostics=issues[:args.limit], coverage={"diagnostics": len(issues),
                        "omitted_diagnostics": max(0, len(issues) - args.limit)})
        return 3 if issues else 0
    version = git.run("--version").decode("ascii", "replace").strip()
    if args.command == "doctor":
        response["results"] = {"python": sys.version.split()[0], "git": version,
                               "configuration": "valid", "inventory": "live"}
        return 0
    result, diagnostics = scan(policy, detailed=args.command == "inventory")
    response.update(results=result, diagnostics=diagnostics, freshness="live",
                    coverage={"checkouts": len(result["repositories"]),
                              "excluded": len(result["excluded"]),
                              "diagnostics": len(diagnostics)})
    return 3 if diagnostics else 0


def main(argv=None):
    response = dict(schema_version=1, command=None, generation=None, freshness=None,
                    results={}, coverage={}, diagnostics=[])
    try:
        code = execute(argv, response)
        if isinstance(code, tuple):
            status, body = code
            print(body)
            return status
    except config.Invalid as exc:
        code, error = 2, str(exc)
    except FileExistsError:
        code, error = 4, "Destination already exists. Choose a new filename."
    except FileNotFoundError:
        code, error = 4, "Configuration, root or parent directory does not exist."
    except (config.Denied, git.Unavailable) as exc:
        code, error = 4, str(exc)
    except OSError:
        code, error = 4, "Filesystem access failed."
    except sqlite3.Error:
        code, error = 4, "Index unavailable. Check state path, permissions and database locks."
    except Exception:
        code, error = 5, "Unexpected analyzer failure. No source details emitted."
    if code not in (0, 3):
        response["diagnostics"].append({"code": "error", "message": error})
    response["status"] = {0: "complete", 2: "invalid", 3: "partial",
                          4: "denied", 5: "error"}[code]
    print(json.dumps(response, sort_keys=True))
    return code
