"""Build a separate, read-only-at-runtime SQLite evaluation bank."""
import argparse
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "examples/agent-eval"
BANK = ROOT / "evaluation/agent-eval.sqlite3"


def source(extended=True):
    cases = json.loads((DATA / "cases.json").read_bytes())
    lines = (DATA / "knowledge/policy.md").read_text("utf-8").splitlines()
    if extended:
        cases += json.loads((DATA / "extended.json").read_bytes())
        lines += (DATA / "extra.txt").read_text("utf-8").splitlines()
    return cases, lines


def read_bank(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("评测库完整性检查失败")
        lines = [text for _, text in db.execute("SELECT line, body FROM policies ORDER BY line")]
        cases = []
        for key, question, answer, tools, line, refusal, history in db.execute(
            "SELECT id,question,answer_pattern,tools,line,refusal,history FROM cases ORDER BY position"
        ):
            case = dict(id=key, question=question, answer=answer, tools=json.loads(tools))
            if line is not None:
                case["line"] = line
            if refusal:
                case["refusal"] = True
            if history:
                case["history"] = json.loads(history)
            cases.append(case)
        if not cases or not lines or db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("评测库为空或引用无效")
        return cases, lines


def build(path):
    cases, lines = source()
    if path.exists():
        if read_bank(path) != (cases, lines):
            raise FileExistsError("目标库已有其他内容，请另选新文件")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as root:
        candidate = Path(root) / "bank.sqlite3"
        with closing(sqlite3.connect(candidate)) as db, db:
            db.executescript("""
                PRAGMA foreign_keys=ON;
                CREATE TABLE policies(line INTEGER PRIMARY KEY, body TEXT NOT NULL);
                CREATE TABLE cases(position INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL,
                    question TEXT UNIQUE NOT NULL, answer_pattern TEXT NOT NULL, tools TEXT NOT NULL,
                    line INTEGER REFERENCES policies(line), refusal INTEGER NOT NULL, history TEXT);
            """)
            db.executemany("INSERT INTO policies VALUES (?,?)", enumerate(lines, 1))
            for i, c in enumerate(cases, 1):
                re.compile(c["answer"])
                db.execute("INSERT INTO cases VALUES (?,?,?,?,?,?,?,?)",
                           (i, c["id"], c["question"], c["answer"], json.dumps(c["tools"]),
                            c.get("line"), c.get("refusal", False),
                            json.dumps(c["history"], ensure_ascii=False) if "history" in c else None))
        if read_bank(candidate) != (cases, lines):
            raise ValueError("题库回读与原始数据不符")
        os.link(candidate, path)  # Atomic publish, never replace another database.


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=BANK)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if not args.check:
        build(args.path)
    cases, lines = read_bank(args.path)
    print(args.path, len(cases), "题", len(lines), "条制度")
