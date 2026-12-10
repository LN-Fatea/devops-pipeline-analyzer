"""Bounded queries over one consistent generation."""
from collections import deque
from contextlib import closing
import json

from . import config
from .knowledge import database, fingerprint


def query(policy, args):
    with closing(database(policy, False)) as db:
        db.execute("BEGIN")
        meta = dict(db.execute("SELECT name,value FROM meta"))
        if meta.get("policy") != fingerprint(policy):
            raise config.Invalid("Workspace policy or parser changed. Refresh before querying.")
        if args.command == "search":
            term = args.target.lower()
            rows = db.execute("""SELECT id,platform FROM files
                WHERE instr(lower(id), ?) OR instr(lower(platform), ?)
                ORDER BY id LIMIT ?""", (term, term, args.limit + 1)).fetchall()
            matches = [dict(r) for r in rows]
            issues = [dict(code="search_limit")] if len(matches) > args.limit else []
            result = {"matches": matches[:args.limit],
                      "index_diagnostics": len(json.loads(meta["diagnostics"]))}
        return meta["generation"], result, issues
