"""Workspace-scoped pgvector cache. Only digests and vectors are persisted."""
import json
import os
from hashlib import sha256


def digest(text):
    return sha256(text.encode()).hexdigest()


def _connect():
    import psycopg

    return psycopg.connect(host="127.0.0.1", port=55432, dbname="knowledge", user="nanobot",
                           password=os.environ["NANOBOT_RAG_PASSWORD"], connect_timeout=3,
                           options="-c statement_timeout=15000")


def existing(scope):
    with _connect() as db:
        db.execute("CREATE EXTENSION IF NOT EXISTS vector")
        db.execute("""CREATE TABLE IF NOT EXISTS knowledge_vectors (
            scope text NOT NULL, digest text NOT NULL, embedding vector(1024) NOT NULL,
            PRIMARY KEY (scope, digest))""")
        return {row[0] for row in db.execute(
            "SELECT digest FROM knowledge_vectors WHERE scope=%s", (scope,))}


def sync_rank(scope, keys, additions, query, min_similarity=-1.0):
    with _connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (scope,))
        with db.cursor() as cur:
            cur.executemany("""INSERT INTO knowledge_vectors VALUES (%s,%s,%s::vector)
                ON CONFLICT (scope,digest) DO NOTHING""",
                [(scope, key, json.dumps(list(vec))) for key, vec in additions.items()])
        db.execute("DELETE FROM knowledge_vectors WHERE scope=%s AND NOT (digest=ANY(%s::text[]))",
                   (scope, keys))
        count = db.execute("SELECT count(*) FROM knowledge_vectors WHERE scope=%s", (scope,)).fetchone()[0]
        if count != len(keys):
            raise RuntimeError("Concurrent index change")
        if not keys or query is None:
            return []
        return [row[0] for row in db.execute("""SELECT digest, embedding <=> %s::vector AS distance
            FROM knowledge_vectors WHERE scope=%s ORDER BY distance, digest LIMIT 20""",
            (json.dumps(list(query)), scope)) if 1 - row[1] >= min_similarity]
