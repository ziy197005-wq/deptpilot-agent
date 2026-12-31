"""Department-local version history and inclusive China business dates."""
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone

ZONE = timezone(timedelta(hours=8))


@contextmanager
def history(root):
    path = root.parent / ".rag-state" / "versions.sqlite3"
    if path.is_symlink() or path.resolve() != path or (path.exists() and path.stat().st_nlink != 1):
        raise ValueError("Invalid version store")
    path.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS versions(
            id INTEGER PRIMARY KEY, name TEXT, revision TEXT, content BLOB,
            author TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP, start TEXT, end TEXT)""")
        db.execute("CREATE INDEX IF NOT EXISTS versions_name ON versions(name,id)")
        yield db


def inactive(root):
    if not (root.parent / ".rag-state" / "versions.sqlite3").exists():
        return set()
    today = datetime.now(ZONE).date().isoformat()
    with history(root) as db:
        return {row[0] for row in db.execute("""SELECT name FROM versions WHERE id IN
            (SELECT max(id) FROM versions GROUP BY name) AND (start>? OR end<?)""", (today,today))}
