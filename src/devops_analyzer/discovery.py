"""Walk once, assigning files to the innermost checkout."""
from collections import defaultdict
from dataclasses import dataclass, field
import hashlib
from pathlib import Path

from . import git

MANIFESTS = {"package.json", "pom.xml", "build.gradle", "build.gradle.kts",
             "pyproject.toml", "go.mod", "Cargo.toml"}


@dataclass
class Checkout:
    path: Path
    admin: Path
    row: dict
    tracked: dict
    manifests: set = field(default_factory=set)
    skipped: set = field(default_factory=set)
    different: int = 0
    unindexed: int = 0
    compared: int = 0


def same_blob(path, expected):
    # Match Git's blob framing without invoking repository-defined clean filters.
    digest = hashlib.sha256() if len(expected) == 64 else hashlib.sha1(usedforsecurity=False)
    with path.open("rb") as stream:
        digest.update(f"blob {path.stat().st_size}\0".encode())
        for block in iter(lambda: stream.read(131072), b""):
            digest.update(block)
    return digest.hexdigest().encode() == expected


def observe(repo, path, detailed):
    name = path.relative_to(repo.path)
    if path.name in MANIFESTS or path.suffix == ".csproj":
        repo.manifests.add(name.parent)
    if not detailed:
        return
    record = repo.tracked.pop(name, None)
    if record is None:
        repo.unindexed += 1
        return
    mode, oid, stage = record
    if stage != b"0" or mode not in (b"100644", b"100755"):
        repo.skipped.add(name)
        return
    repo.different += int(not same_blob(path, oid))
    repo.compared += 1


def scan(policy, detailed=False, visitor=None):
    root = policy.root
    diagnostics, repos, excluded = [], [], []
    stack, seen = [(root, None)], set()
    pending = {}

    def relative(path):
        return path.relative_to(root).as_posix()

    def issue(path, code):
        diagnostics.append({"path": relative(path), "code": code})

    def skip(owner, path):
        if owner:
            owner.skipped.add(path.relative_to(owner.path))

    while stack:
        path, owner = stack.pop()
        try:
            stat = path.stat()
            key = (stat.st_dev, stat.st_ino) if stat.st_ino else path
            if key in seen:
                skip(owner, path)
                issue(path, "repeated_directory")
                continue
            seen.add(key)
            marker = path / ".git"
            if marker.exists() or git.link(marker):
                skip(owner, path)
                admin, common, origin = git.locate(policy, path)
                if (origin in policy.repositories or path.name in policy.repositories
                        or relative(path) in policy.repositories):
                    excluded.append(relative(path))
                    pending.pop(path, None)
                    continue
                details, tracked, modules = git.metadata(admin)
                pin = pending.pop(path, None)
                kind = ("submodule" if pin else "worktree" if admin != common
                        else "nested" if owner else "repository")
                row = dict(path=relative(path), name=path.name, origin=origin,
                           platform=git.platform(origin),
                           parent=owner.row["path"] if owner else None, kind=kind,
                           storage=relative(common), expected_commit=pin, **details)
                owner = Checkout(path, admin, row, tracked if detailed else {})
                repos.append(owner)
                for module, commit in modules.items():
                    child = path / module
                    if not policy.blocked(child.relative_to(root)):
                        pending[child] = commit
                    else:
                        excluded.append(relative(child))
            entries = sorted(path.iterdir(), key=lambda p: p.name)
        except (OSError, git.Unavailable, ValueError) as exc:
            skip(owner, path)
            issue(path, str(exc) if isinstance(exc, git.Unavailable) else "unreadable_directory")
            continue
        for entry in reversed(entries):
            if entry.name.casefold() == ".git":
                continue
            rel = entry.relative_to(root)
            if policy.blocked(rel):
                excluded.append(relative(entry))
                skip(owner, entry)
                continue
            try:
                if git.link(entry):
                    skip(owner, entry)
                    issue(entry, "link_skipped")
                elif entry.is_dir():
                    stack.append((entry, owner))
                elif owner and entry.is_file():
                    observe(owner, entry, detailed)
                    if visitor is not None:
                        visitor(owner, entry)
            except OSError:
                skip(owner, entry)
                issue(entry, "unreadable_entry")

    groups = defaultdict(list)
    for repo in repos:
        row = repo.row
        groups[row["name"].casefold()].append(row["path"])
        row["manifest_directories"] = sorted(p.as_posix() for p in repo.manifests)
        row["monorepo_candidate"] = len(repo.manifests) > 1
        if detailed:
            def visible(p):
                return not any(a in repo.skipped for a in (p, *p.parents))

            try:
                changed = git.staged(repo.admin, row["head"])
                staged_count = (sum(visible(p) for p in changed) if changed is not None
                                else None)
            except git.Unavailable as exc:
                issue(repo.path, str(exc))
                staged_count = None
            row["working_state"] = {
                "basis": "raw_bytes_vs_index",
                "compared": repo.compared,
                "different": repo.different,
                "missing": sum(visible(p) for p in repo.tracked),
                "unindexed_files": repo.unindexed,
                "staged_paths_vs_head": staged_count,
                "skipped_boundaries": len(repo.skipped),
            }
    for path in pending:
        issue(path, "submodule_unavailable")
    if any(len(paths) > 1 for paths in groups.values()):
        issue(root, "duplicate_checkout_name")
    return {
        "repositories": [repo.row for repo in repos],
        "duplicate_names": {k: v for k, v in groups.items() if len(v) > 1},
        "unavailable_submodules": [{"path": relative(p), "expected_commit": c}
                                   for p, c in pending.items()],
        "excluded": sorted(set(excluded)),
    }, sorted(diagnostics, key=lambda item: (item["path"], item["code"]))
