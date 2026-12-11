"""Local generation store and version-aware dependency resolution."""
from collections import deque
from contextlib import closing
import hashlib
import json
from pathlib import Path
import posixpath
import re
import sqlite3
from uuid import uuid4

from . import config, git, pipelines
from .discovery import scan

SCHEMA = 1
DDL = """
CREATE TABLE meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE files (id TEXT PRIMARY KEY, checkout TEXT, path TEXT, revision TEXT,
                    digest TEXT, platform TEXT, data TEXT);
CREATE INDEX by_path ON files(path, revision);
CREATE INDEX by_checkout ON files(checkout, revision);
CREATE TABLE edges (source TEXT, target TEXT, status TEXT, data TEXT);
CREATE INDEX forward ON edges(source);
CREATE INDEX reverse ON edges(target);
PRAGMA user_version=1;
"""


def fingerprint(policy):
    return hashlib.sha256(repr((policy, pipelines.PARSER)).encode()).hexdigest()


def database(policy, writing):
    path = policy.state / "analysis.sqlite3"
    if writing:
        policy.state.mkdir(parents=True, exist_ok=True)
    if policy.state.resolve().is_relative_to(policy.root) or git.link(policy.state):
        raise config.Denied("Unsafe state directory.")
    for suffix in ("", "-journal", "-wal", "-shm"):
        item = path.with_name(path.name + suffix)
        if git.link(item) or (item.exists() and (not item.is_file() or item.stat().st_nlink != 1)):
            raise config.Denied("Unsafe database path.")
    if not writing and not path.is_file():
        raise config.Invalid("Run index before querying this workspace.")
    mode = "rwc" if writing else "ro"
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA trusted_schema=OFF")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if writing and version == 0:
        db.executescript("BEGIN IMMEDIATE;\n" + DDL + "\nCOMMIT;")
    elif version != SCHEMA:
        db.close()
        raise config.Invalid("Incompatible index. Use a new state directory.")
    return db


def node_id(checkout, path, revision=""):
    key = posixpath.join(checkout, path) if checkout != "." else path
    return key + ("@" + revision if revision else "")


def commit(admin, ref):
    if not re.fullmatch(r"[\w./-]+", ref) or ref.startswith("-") or ".." in ref:
        raise git.Unavailable("invalid_revision")
    names = [ref] if ref == "HEAD" or ref.startswith("refs/") or re.fullmatch("[a-fA-F0-9]{40,64}", ref) else [
        "refs/tags/" + ref, "refs/heads/" + ref, "refs/remotes/origin/" + ref]
    hits = set()
    for name in names:
        raw = git.run("rev-parse", "--verify", "--quiet", "--end-of-options",
                      name + "^{commit}", admin=admin, allow=(1,))
        if raw:
            hits.add(raw.decode("ascii").strip())
    if len(hits) != 1:
        raise git.Unavailable("ambiguous_revision" if hits else "missing_revision")
    return hits.pop()


def historical(admin, oid, path):
    # Read only regular blobs. Never dereference Git symlinks or gitlinks.
    tree = git.run("--literal-pathspecs", "ls-tree", "-z", oid, "--", path, admin=admin)
    if not tree:
        return None
    header, _, actual = tree.rstrip(b"\0").partition(b"\t")
    if actual != path.encode() or not header.startswith((b"100644 blob ", b"100755 blob ")):
        return None
    blob = header.split()[-1].decode("ascii")
    if int(git.run("cat-file", "-s", blob, admin=admin)) > pipelines.LIMIT:
        raise git.Unavailable("oversize_source")
    return git.run("cat-file", "blob", blob, admin=admin)


class Builder:
    def __init__(self, db, policy, reuse):
        self.db, self.policy, self.reuse = db, policy, reuse
        self.pending = deque()
        self.seen = set()
        self.admins = {}
        self.issues = []
        self.reused = 0
        self.revisions = {}

    def visit(self, owner, path):
        checkout = owner.row["path"]
        self.admins[checkout] = owner.admin
        name = path.relative_to(owner.path).as_posix()
        if not pipelines.candidate(path) and node_id(checkout, name) not in self.policy.applications.values():
            return
        try:
            raw = git.bounded(path, pipelines.LIMIT)
        except git.Unavailable as exc:
            self.issues.append(dict(path=node_id(checkout, name), code=str(exc)))
            return
        self.add(checkout, name, "", raw)

    def add(self, checkout, name, revision, raw):
        key = node_id(checkout, name, revision)
        digest = hashlib.sha256(raw).hexdigest()
        old = self.db.execute("SELECT data FROM files WHERE id=? AND digest=?", (key, digest)).fetchone()
        if self.reuse and old:
            self.reused += 1
            data = json.loads(old[0])
        else:
            data = pipelines.extract(name, raw)
            self.db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?)",
                            (key, checkout, name, revision, digest, data["platform"], json.dumps(data)))
        self.seen.add(key)
        for issue in sorted(set(data["issues"])):
            self.issues.append(dict(path=key, code=issue))
        if data["calls"]:
            self.pending.append((key, checkout, name, revision, data))

    def repository(self, source, call):
        repo = call["repo"]
        if not repo:
            return source
        for key in (call.get("alias"), repo):
            if key in self.policy.aliases:
                target = self.policy.aliases[key]
                if target not in self.rows:
                    raise git.Unavailable("alias_unavailable")
                return target
        hits = []
        for path, row in self.rows.items():
            origin = row["origin"] or ""
            if (origin == repo or origin.endswith("/" + repo)
                    or (not origin and (path == repo or row["name"] == repo))):
                hits.append(path)
        if len(hits) != 1:
            raise git.Unavailable("ambiguous_repository" if hits else "missing_repository")
        return hits[0]

    def resolve(self, source, name, revision, call, facts):
        target = call["path"]
        binding = {}
        for fact in facts:
            if fact["kind"] != "definition" or fact["scope"]:
                continue
            key = fact["name"]
            value = fact["value"]
            binding[key] = None if key in binding or value.startswith("[") else value
        target = re.sub(r"\$\{\{\s*(?:parameters|variables|inputs)\.([\w-]+)\s*\}\}",
                        lambda m: binding.get(m[1]) or m[0], target)
        if any(re.search(r"[\[\]$*{}]|://", x) for x in (target, call["repo"], call["ref"])):
            raise git.Unavailable("dynamic_or_redacted")
        checkout = self.repository(source, call)
        if call["repo"]:
            revision = ""
        if call["ref"]:
            key = checkout, call["ref"]
            if key not in self.revisions:
                self.revisions[key] = commit(self.admins[checkout], call["ref"])
            revision = self.revisions[key]
        if call["base"] == "file" and not target.startswith("/"):
            target = posixpath.join(posixpath.dirname(name), target)
        target = posixpath.normpath(target.lstrip("/"))
        candidates = [target]
        if call["kind"] == "action" and not target.endswith((".yaml", ".yml")):
            candidates = [posixpath.normpath(posixpath.join(target, f)) for f in ("action.yml", "action.yaml")]
        elif call["kind"] == "module":
            candidates = [posixpath.join(target, "main.tf")]
        elif call["kind"] == "library":
            raise git.Unavailable("library_entry_unknown")
        elif call["kind"] == "downstream":
            raise git.Unavailable("jenkins_job_mapping_unknown")
        for path in candidates:
            rel = Path(checkout) / path
            if (rel.anchor or ".." in rel.parts or ":" in path or "@" in path
                    or any(p.casefold() == ".git" for p in rel.parts)):
                raise git.Unavailable("invalid_path")
            if any(self.policy.blocked(x) or x.as_posix() in self.excluded
                   for x in (rel, *rel.parents)):
                raise git.Unavailable("excluded")
            if any(p.as_posix() in self.rows and p != Path(checkout)
                   and p.is_relative_to(checkout) for p in rel.parents):
                raise git.Unavailable("nested_checkout")
            key = node_id(checkout, path, revision)
            if key in self.seen:
                return key
            if revision:
                if len(self.seen) - self.live >= 2500:
                    raise git.Unavailable("historical_budget")
                raw = historical(self.admins[checkout], revision, path)
                if raw is not None:
                    self.add(checkout, path, revision, raw)
                    return key
        raise git.Unavailable("missing_file")

    def build(self):
        inventory, diagnostics = scan(self.policy, visitor=self.visit)
        return self.finish(inventory, diagnostics)

    def finish(self, inventory, diagnostics):
        self.rows = {r["path"]: r for r in inventory["repositories"]}
        for path in self.rows:
            if path not in self.admins:
                self.admins[path] = git.locate(self.policy, self.policy.root / path)[0]
        self.live = len(self.seen)
        self.excluded = set(inventory["excluded"])
        self.db.execute("DELETE FROM edges")
        while self.pending:
            key, checkout, name, revision, data = self.pending.popleft()
            for call in data["calls"]:
                try:
                    target = self.resolve(checkout, name, revision, call, data["facts"])
                    status = "resolved"
                except git.Unavailable as exc:
                    target, status = None, str(exc)
                    self.issues.append(dict(path=key, code=status, line=call["line"]))
                self.db.execute("INSERT INTO edges VALUES (?,?,?,?)",
                                (key, target, status, json.dumps(call)))
        removed = set(r[0] for r in self.db.execute("SELECT id FROM files")) - self.seen
        self.db.executemany("DELETE FROM files WHERE id=?", [(key,) for key in removed])
        return inventory, diagnostics + self.issues


def update(policy, refresh):
    with closing(database(policy, True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        previous = dict(db.execute("SELECT name,value FROM meta WHERE name='policy'"))
        signature = fingerprint(policy)
        builder = Builder(db, policy, refresh and previous.get("policy") == signature)
        inventory, issues = builder.build()
        generation = uuid4().hex
        meta = {"policy": signature, "generation": generation,
                "inventory": json.dumps(inventory), "diagnostics": json.dumps(issues)}
        db.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", meta.items())
        summary = dict(files=len(builder.seen), reused=builder.reused,
                       checkouts=len(inventory["repositories"]), excluded=len(inventory["excluded"]),
                       edges=db.execute("SELECT count(*) FROM edges").fetchone()[0])
        return generation, summary, issues
