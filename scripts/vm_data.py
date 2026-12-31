"""Offline VM snapshots. Restore into a new directory and never revive old sessions."""
import argparse
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


def snapshot(source, target):
    db_path = Path("workspace/.rag-state/access.sqlite3")
    if not (source / db_path).is_file() or target.exists() or target.is_symlink():
        raise ValueError("需要已初始化的数据目录和不存在的目标目录")
    if source.resolve() in target.resolve().parents or source.is_symlink():
        raise ValueError("禁止嵌套目录或符号链接")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp) / "data"
        shutil.copytree(source, stage, symlinks=True)
        if any(path.is_symlink() for path in stage.rglob("*")):
            raise ValueError("数据目录不能包含符号链接")
        with closing(sqlite3.connect(stage / db_path)) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("账号库完整性检查失败")
            with db:
                db.execute("DELETE FROM sessions")
                db.execute("UPDATE approvals SET status='revoked' WHERE status='pending'")
        stage.chmod(0o700)
        stage.rename(target)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    snapshot(args.source, args.target)
