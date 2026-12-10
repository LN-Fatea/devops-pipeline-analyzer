"""Command entry point. JSON stdout is the machine interface."""
import argparse
import json
from pathlib import Path
import sys

from . import config, git
from .discovery import scan


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise config.Invalid("Invalid arguments. Use --help for command syntax.")


def execute(argv, response):
    parser = Parser(prog="devops-analyzer")
    parser.add_argument("command", choices=("init", "doctor", "discover", "inventory"))
    parser.add_argument("--root", help="Existing local repository directory (init only)")
    parser.add_argument("--config", default="workspace.yaml")
    parser.add_argument("--format", choices=("json",), default="json")
    args = parser.parse_args(argv)
    response["command"] = args.command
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
    except Exception:
        code, error = 5, "Unexpected analyzer failure. No source details emitted."
    if code not in (0, 3):
        response["diagnostics"].append({"code": "error", "message": error})
    response["status"] = {0: "complete", 2: "invalid", 3: "partial",
                          4: "denied", 5: "error"}[code]
    print(json.dumps(response, sort_keys=True))
    return code
