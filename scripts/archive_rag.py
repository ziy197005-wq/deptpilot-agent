"""Offline retention for the lab. Archive in a separate SQLite file beside each source."""
import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path


def archive(path, days=180, keep=10, apply=False):
    if days < 1 or keep < 1:
        raise ValueError("Retention and version count must be positive")
    target = path.with_suffix(".archive.sqlite3")
    for file in (path,target):
        if file.resolve()!=file or file.is_symlink() or (file.exists() and file.stat().st_nlink!=1):
            raise ValueError("Unsafe archive path")
    tickets = path.name == "access.sqlite3"
    table = "tickets" if tickets else "versions"
    if tickets:
        condition = "status IN ('approved','rejected','withdrawn','recorded')"
    else:
        condition = """id NOT IN (SELECT id FROM (
            SELECT id,row_number() OVER (PARTITION BY name ORDER BY id DESC) AS position FROM versions
            ) WHERE position<=:keep)"""
    args = {"days":f"-{days} days","keep":keep}
    with closing(sqlite3.connect(path.as_uri()+"?mode=rw",uri=True)) as db, db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
            return 0
        if apply:
            if db.execute("PRAGMA journal_mode").fetchone()[0]!="delete":
                raise ValueError("Require SQLite rollback journal")
            db.execute("ATTACH DATABASE ? AS cold",(str(target),))
            if db.execute("PRAGMA cold.journal_mode").fetchone()[0]!="delete":
                raise ValueError("Require archive rollback journal")
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        db.execute(f"""CREATE TEMP TABLE chosen AS SELECT id FROM {table}
            WHERE created<datetime('now',:days) AND {condition}""",args)
        count = db.execute("SELECT count(*) FROM chosen").fetchone()[0]
        if apply and count:
            db.execute(f"CREATE TABLE IF NOT EXISTS cold.{table} AS SELECT * FROM main.{table} WHERE 0")
            db.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS cold.unique_id ON {table}(id)")
            db.execute(f"INSERT INTO cold.{table} SELECT * FROM main.{table} WHERE id IN (SELECT id FROM chosen)")
            removed = db.execute(f"DELETE FROM main.{table} WHERE id IN (SELECT id FROM chosen)")
            if removed.rowcount!=count:
                raise RuntimeError("Archive mismatch")
        return count


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data",type=Path)
    parser.add_argument("--days",type=int,default=180)
    parser.add_argument("--keep",type=int,default=10)
    parser.add_argument("--apply",action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    root = args.data.resolve() / "workspace"
    account = root / ".rag-state/access.sqlite3"
    if not account.is_file():
        raise SystemExit("Missing workspace database")
    for file in [account,*root.glob(".rag-state/versions.sqlite3"),
                 *root.glob(".departments/*/workspace/.rag-state/versions.sqlite3")]:
        print("archived" if args.apply else "preview", file.relative_to(root),
              archive(file,args.days,args.keep,args.apply))
