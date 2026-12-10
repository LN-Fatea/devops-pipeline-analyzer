"""Read Git metadata without status, checkout, external filters or credential helpers."""
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import urlsplit


class Unavailable(Exception):
    pass


def run(*args, admin=None, source=None, allow=()):
    executable = shutil.which("git")
    if not executable:
        raise Unavailable("git_missing")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
               GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1",
               GIT_CEILING_DIRECTORIES=str(Path(executable).parent))
    command = [executable, "--no-pager", "-c", "core.fsmonitor=false",
               "-c", "core.hooksPath=" + os.devnull, "-c", "core.untrackedCache=false"]
    if admin:
        command.extend(["--git-dir", str(admin)])
    try:
        result = subprocess.run([*command, *args], input=source or b"", env=env,
                                cwd=Path(executable).parent, timeout=45,
                                capture_output=True, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise Unavailable("git_unavailable") from None
    if result.returncode not in (0, *allow):
        raise Unavailable("metadata_unreadable")
    return result.stdout


def identity(url):
    """Keep only host and repository path, never userinfo, query or fragment."""
    if not url:
        return None
    if "://" not in url:
        match = re.fullmatch(r"(?:[^/@\s]+@)?([^:/\s]+):(.+)", url)
        if not match or len(match[1]) == 1:
            return None
        url = f"ssh://{match[1]}/{match[2]}"
    try:
        info = urlsplit(url)
        host = info.hostname
        if not host or info.scheme not in {"ssh", "git", "https", "http"}:
            return None
        if info.port and info.port != {"ssh": 22, "https": 443, "http": 80}.get(info.scheme):
            host += f":{info.port}"
    except ValueError:
        return None
    path = info.path.strip("/").removesuffix(".git")
    if not path or not re.fullmatch(r"[\w.:%/-]+", path) or not re.fullmatch(r"[\w.:-]+", host):
        return None
    if host == "ssh.dev.azure.com" and path.startswith("v3/"):
        host, path = "dev.azure.com", path[3:]
    if host == "dev.azure.com":
        path = path.replace("/_git/", "/")
    return f"{host}/{path}"


def platform(origin):
    host = (origin or "").partition("/")[0]
    return {"github.com": "github", "bitbucket.org": "bitbucket",
            "dev.azure.com": "azure-devops", "gitlab.com": "gitlab"}.get(host)


def link(path):
    return path.is_symlink() or path.is_junction()


def bounded(path, limit=4096):
    if link(path) or not path.is_file():
        raise Unavailable("unsafe_metadata")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise Unavailable("oversize_metadata")
    return data


def storage(policy, base, raw):
    text = os.fsdecode(raw.rstrip(b"\r\n"))
    if (not text or "\0" in text or text.replace("\\", "/").startswith("//")
            or (Path(text).drive and not Path(text).is_absolute())):
        raise Unavailable("external_git_storage")
    target = Path(os.path.abspath(base / text))
    if not target.is_relative_to(policy.root):
        raise Unavailable("external_git_storage")
    rel = target.relative_to(policy.root)
    current = policy.root
    for part in rel.parts:
        current /= part
        if policy.blocked(current.relative_to(policy.root)) or link(current):
            raise Unavailable("restricted_git_storage")
    if not target.is_dir():
        raise Unavailable("missing_git_storage")
    return target


def locate(policy, checkout):
    marker = checkout / ".git"
    if link(marker):
        raise Unavailable("linked_git_marker")
    admin = marker
    if not marker.is_dir():
        raw = bounded(marker)
        if not raw.startswith(b"gitdir: "):
            raise Unavailable("invalid_git_marker")
        admin = storage(policy, checkout, raw[8:])
    common = admin
    if link(admin / "commondir"):
        raise Unavailable("linked_git_metadata")
    if (admin / "commondir").exists():
        common = storage(policy, admin, bounded(admin / "commondir"))
    for parent in dict.fromkeys((common, admin)):
        for name in ("objects", "refs", "packed-refs", "HEAD", "index", "config",
                     "config.worktree", "commondir", "objects/info", "objects/info/alternates"):
            if link(parent / name):
                raise Unavailable("linked_git_metadata")
    if (common / "objects/info/alternates").exists():
        raise Unavailable("alternate_object_store")
    origin = None
    for config in dict.fromkeys((common / "config", admin / "config",
                                 common / "config.worktree", admin / "config.worktree")):
        if not config.exists():
            continue
        data = bounded(config, 1048576)
        entries = run("config", "--no-includes", "--file", "-", "-z", "--list", source=data)
        for entry in entries.split(b"\0"):
            key, _, value = entry.partition(b"\n")
            if key.lower().startswith((b"include.", b"includeif.")):
                raise Unavailable("config_includes_unsupported")
            if key == b"remote.origin.url":
                origin = identity(value.decode("utf-8", "replace"))
    return admin, common, origin


def metadata(admin):
    def read(*args, allow=()):
        return run(*args, admin=admin, allow=allow)

    head = read("rev-parse", "--verify", "--quiet", "HEAD", allow=(1,)).strip()
    branch = read("symbolic-ref", "--quiet", "HEAD", allow=(1,)).strip()
    refs = read("for-each-ref", "--format=%(refname)", "refs/heads", "refs/tags", "refs/remotes")
    tracked, modules = {}, {}
    for record in read("ls-files", "--stage", "-z").split(b"\0"):
        if not record:
            continue
        header, name = record.split(b"\t", 1)
        mode, oid, stage = header.split()
        path = Path(os.fsdecode(name))
        if path.anchor or ".." in path.parts:
            raise Unavailable("invalid_index_path")
        if mode == b"160000":
            modules[path] = oid.decode("ascii")
        else:
            tracked[path] = (mode, oid, stage)
    details = {
        "head": head.decode("ascii") or None,
        "branch": os.fsdecode(branch).removeprefix("refs/heads/") or None,
        "refs": sorted(os.fsdecode(refs).splitlines()),
    }
    return details, tracked, modules


def staged(admin, head):
    if not head:
        return None
    raw = run("diff-index", "--cached", "--no-ext-diff", "--no-textconv",
              "--no-renames", "--ignore-submodules=dirty", "--name-only", "-z",
              head, "--", admin=admin)
    return [Path(os.fsdecode(name)) for name in raw.split(b"\0") if name]
