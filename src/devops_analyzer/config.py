"""Workspace policy. Only explicit exclusions remove source directories."""
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
import os

import yaml


class Invalid(Exception):
    pass


class Denied(Exception):
    pass


class Loader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        keys = [key.value for key, _ in node.value]
        if any(not isinstance(k, str) for k in keys) or len(set(keys)) != len(keys):
            raise Invalid("Use unique text keys.")
        return super().construct_mapping(node, deep)


DEFAULTS = {
    "discovery": {
        "recursive": True, "exclude_directories": [], "exclude_paths": [],
        "exclude_patterns": [], "exclude_repositories": [],
        "respect_gitignore": False, "follow_external_links": False,
    },
    "git": {"view": "working-tree", "read_only": True, "fetch": False},
    "analysis": {"offline": True, "execute_repository_scripts": False,
                 "redact_secrets": True},
    "aliases": {}, "applications": {},
}


def validate_path(value):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise Invalid("Expected a nonempty path.")
    if value.replace("\\", "/").startswith("//"):
        raise Denied("Use local paths only.")
    return Path(value)


@dataclass(frozen=True)
class Policy:
    root: Path
    names: tuple
    paths: tuple
    patterns: tuple
    repositories: tuple
    state: Path
    aliases: dict
    applications: dict
    reports: Path = field(repr=False)

    def blocked(self, rel):
        return (any(os.path.normcase(part) in self.names for part in rel.parts)
                or any(rel.is_relative_to(p) for p in self.paths)
                or any(rel.full_match(p) or (p.endswith("/**") and rel.full_match(p[:-3]))
                       for p in self.patterns))


def parse(file, data):
    if not isinstance(data, dict) or set(data) - (set(DEFAULTS) | {"workspace"}):
        raise Invalid("Unknown top-level setting. See the workspace example.")
    workspace = data.get("workspace")
    if not isinstance(workspace, dict) or set(workspace) - {"root", "state", "reports"}:
        raise Invalid("Expected workspace.root and optional state and reports paths.")
    root = (file.parent / validate_path(workspace.get("root"))).resolve(strict=True)
    if not root.is_dir():
        raise Invalid("workspace.root must be an existing directory.")
    for output in [file, *(file.parent / validate_path(workspace[k])
                           for k in ("state", "reports") if k in workspace)]:
        if output.resolve().is_relative_to(root):
            raise Denied("Keep configuration and outputs outside workspace.root.")
    lists = {}
    mappings = {}
    for section, defaults in DEFAULTS.items():
        values = data.get(section, {})
        if section in ("aliases", "applications"):
            if not isinstance(values, dict):
                raise Invalid(f"{section} must map identifiers to workspace-relative paths.")
            for label, value in values.items():
                validate_path(value)
                if (not isinstance(label, str) or not label or PureWindowsPath(value).anchor
                        or ".." in PureWindowsPath(value).parts):
                    raise Invalid(f"Invalid {section} mapping.")
            mappings[section] = {k: Path(v.replace(chr(92), "/")).as_posix()
                                 for k, v in values.items()}
            continue
        if not isinstance(values, dict) or set(values) - set(defaults):
            raise Invalid(f"Unknown or unsupported setting in {section}.")
        for key, default in defaults.items():
            value = values.get(key, default)
            if not isinstance(default, list):
                if type(value) is not type(default) or value != default:
                    raise Invalid(f"{section}.{key} must be {default}.")
                continue
            if not isinstance(value, list):
                raise Invalid(f"{section}.{key} must be a list.")
            items = []
            for item in value:
                validate_path(item)
                item = item.replace("\\", "/").rstrip("/")
                if (not item or item.startswith("/") or PureWindowsPath(item).drive
                        or any(x in ("", ".", "..") for x in item.split("/"))
                        or (key == "exclude_directories" and "/" in item)):
                    raise Invalid(f"Use relative names in {section}.{key}.")
                items.append(item)
            lists[key] = items
    state = (file.parent / validate_path(workspace.get("state", ".devops-analyzer"))).resolve()
    if state.is_relative_to(root):
        raise Denied("Keep workspace.state outside the repository root.")
    reports = (file.parent / validate_path(workspace.get("reports", "reports"))).resolve()
    if reports.is_relative_to(root):
        raise Denied("Keep workspace.reports outside the repository root.")
    return Policy(root, tuple(map(os.path.normcase, lists["exclude_directories"])),
                  tuple(map(Path, lists["exclude_paths"])),
                  tuple(lists["exclude_patterns"]), tuple(lists["exclude_repositories"]),
                  state, mappings["aliases"], mappings["applications"], reports)


def initialize(file, root):
    data = {"workspace": {"root": str(validate_path(root).resolve(strict=True))}, **DEFAULTS}
    parse(file, data)
    if file.is_symlink():
        raise Denied("Configuration cannot be a symbolic link.")
    with file.open("x", encoding="utf-8") as stream:
        yaml.safe_dump(data, stream, sort_keys=False)


def load(file):
    with file.open("rb") as stream:
        raw = stream.read(262145)
    if len(raw) > 262144:
        raise Invalid("Configuration exceeds 256 KiB.")
    try:
        data = yaml.load(raw, Loader=Loader)
    except (yaml.YAMLError, RecursionError, UnicodeError, ValueError, TypeError):
        raise Invalid("Invalid workspace YAML. Check syntax and types.") from None
    return parse(file.resolve(), data)
