"""Command entry point. JSON stdout is the machine interface."""
import argparse
import json
from pathlib import Path
import sys
import sqlite3

from . import config, git, knowledge, queries
from .discovery import scan


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise config.Invalid("Invalid arguments. Use --help for command syntax.")


def execute(argv, response):
    parser = Parser(prog="devops-analyzer")
    indexed = ("index", "refresh")
    queries_with_target = ("search", "analyze", "explain", "resolve", "dependencies",
                           "consumers", "trace", "compare")
    parser.add_argument("command", choices=("init", "doctor", "discover", "inventory",
                                            *indexed, *queries_with_target))
    parser.add_argument("target", nargs="?", help="Checkout, file, application or search term")
    parser.add_argument("--limit", type=int, default=40, help="Query size, 1 to 500")
    traces = parser.add_mutually_exclusive_group()
    traces.add_argument("--variable")
    traces.add_argument("--artifact")
    parser.add_argument("--environments", help="Two comma-separated environment names")
    parser.add_argument("--root", help="Existing local repository directory (init only)")
    parser.add_argument("--config", default="workspace.yaml")
    parser.add_argument("--format", choices=("json",), default="json")
    args = parser.parse_args(argv)
    response["command"] = args.command
    if not 1 <= args.limit <= 500:
        raise config.Invalid("Use --limit from 1 to 500.")
    if (args.command in queries_with_target) != bool(args.target):
        raise config.Invalid("Provide one target for queries only.")
    if (args.command == "trace") != bool(args.variable or args.artifact):
        raise config.Invalid("trace requires --variable or --artifact.")
    if args.command == "compare":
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
    if args.command in indexed or args.command in queries_with_target:
        if args.command in indexed:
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
    except config.Invalid as exc:
        code, error = 2, str(exc)
    except FileExistsError:
        code, error = 4, "Configuration already exists. Choose another --config."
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
