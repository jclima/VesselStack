#!/usr/bin/env python3
"""Local hybrid memory index for Boat Chat.

The index always supports SQLite FTS5 keyword retrieval. If sqlite-vec is
installed, it also stores deterministic hashed embeddings for vector KNN.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import struct
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
REPO_ROOT = ROOT.parent
# Code (ROOT) is root-owned in an installation; every runtime-written file lives
# under STATE_DIR (VESSELSTACK_DATA/boat-chat when installed). Defaults to ROOT
# for source checkouts and development.
STATE_DIR = Path(os.environ.get("BOAT_CHAT_STATE_DIR") or ROOT)
DEFAULT_DB_PATH = STATE_DIR / "memory" / "boat_memory.sqlite"
VECTOR_DIM = 384
CHUNK_TARGET_CHARS = 1400
CHUNK_OVERLAP_LINES = 3
# Raise when the stored chunk text changes shape: source_hash() then differs and ensure() rebuilds once.
INDEX_FORMAT = 2

DEFAULT_DOC_PATHS = [
    REPO_ROOT / "BOAT_AGENT.md",
    REPO_ROOT / "STACK_OVERVIEW.md",
    REPO_ROOT / "RESTORE.md",
    REPO_ROOT / "boat-chat" / "boat_facts.json",
    REPO_ROOT / "boat-chat" / "BOAT_CHAT_AGENT.md",
    REPO_ROOT / "boat-chat" / "README.md",
    REPO_ROOT / "boat-chat" / "POWER_MONITORING.md",
    REPO_ROOT / "boat-chat" / "knowledge" / "telemetry.md",
    REPO_ROOT / "boat-chat" / "knowledge" / "answering.md",
]
_SEMANTIC_MODEL: dict[str, Any] = {"name": None, "model": None, "failed": False}


def db_path() -> Path:
    return Path(os.environ.get("BOAT_CHAT_MEMORY_DB", str(DEFAULT_DB_PATH)))


def quarantine_corrupt(target: Path) -> Path:
    """Move a damaged database (and its WAL/SHM files) aside; return the new name."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    dest = target.with_name(f"{target.name}.corrupt-{stamp}")
    n = 0
    while dest.exists():
        n += 1
        dest = target.with_name(f"{target.name}.corrupt-{stamp}-{n}")
    target.rename(dest)
    for suffix in ("-wal", "-shm"):
        side = target.with_name(target.name + suffix)
        if side.exists():
            side.rename(dest.with_name(dest.name + suffix))
    return dest


def is_corruption(exc: BaseException) -> bool:
    """A damaged file, as opposed to a lock or permission problem (OperationalError)."""
    return isinstance(exc, sqlite3.DatabaseError) and not isinstance(exc, sqlite3.OperationalError)


def _open(target: Path, timeout: float) -> sqlite3.Connection:
    conn = sqlite3.connect(target, timeout=timeout)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("pragma journal_mode=wal")
        conn.execute("pragma synchronous=normal")
    except BaseException:
        conn.close()
        raise
    return conn


def connect(path: Path | None = None, timeout: float = 5.0) -> sqlite3.Connection:
    """Open the database; a damaged file is renamed to <name>.corrupt-<UTC time> and recreated."""
    target = path or db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        return _open(target, timeout)
    except sqlite3.DatabaseError as exc:
        if not is_corruption(exc) or not target.exists():
            raise
        quarantine_corrupt(target)
        return _open(target, timeout)


def load_sqlite_vec(conn: sqlite3.Connection) -> bool:
    try:
        import sqlite_vec  # type: ignore

        sqlite_vec.load(conn)
        return True
    except Exception:
        return False


def init_schema(conn: sqlite3.Connection) -> bool:
    has_vec = load_sqlite_vec(conn)
    conn.executescript(
        """
        create table if not exists chunks (
            id integer primary key,
            source text not null,
            path text not null,
            line integer not null,
            title text not null,
            text text not null,
            chunk_hash text not null unique,
            updated_at integer not null
        );
        create virtual table if not exists chunks_fts using fts5(
            title,
            path,
            text,
            tokenize='porter unicode61'
        );
        create table if not exists index_meta (
            key text primary key,
            value text not null
        );
        """
    )
    if has_vec:
        conn.execute(f"create virtual table if not exists chunk_vec using vec0(embedding float[{VECTOR_DIM}])")
    conn.commit()
    return has_vec


def tokenize(text: str) -> list[str]:
    return [token.lower() for token in re.findall(r"[a-zA-Z0-9][a-zA-Z0-9_./:-]{1,}", text)]


def configured_embedding_backend() -> str:
    """The backend the operator asked for; unlike embedding_backend() it never flips on a load failure."""
    model = os.environ.get("BOAT_CHAT_EMBEDDING_MODEL", "").strip()
    return f"sentence-transformers:{model}" if model else "hashed-token"


def embedding_backend() -> str:
    model = os.environ.get("BOAT_CHAT_EMBEDDING_MODEL")
    return f"sentence-transformers:{model}" if model and not _SEMANTIC_MODEL["failed"] else "hashed-token"


def semantic_embed_text(text: str, dim: int) -> list[float] | None:
    model_name = os.environ.get("BOAT_CHAT_EMBEDDING_MODEL", "").strip()
    if not model_name or _SEMANTIC_MODEL["failed"]:
        return None
    try:
        if _SEMANTIC_MODEL["model"] is None or _SEMANTIC_MODEL["name"] != model_name:
            from sentence_transformers import SentenceTransformer  # type: ignore
            _SEMANTIC_MODEL.update(name=model_name, model=SentenceTransformer(model_name), failed=False)
        values = [float(value) for value in _SEMANTIC_MODEL["model"].encode(text, normalize_embeddings=True).tolist()]
        values = (values + [0.0] * dim)[:dim]
        norm = math.sqrt(sum(value * value for value in values))
        return [value / norm for value in values] if norm else values
    except Exception:
        _SEMANTIC_MODEL["failed"] = True
        return None


def embed_text(text: str, dim: int = VECTOR_DIM) -> list[float]:
    semantic = semantic_embed_text(text, dim)
    if semantic is not None:
        return semantic
    vector = [0.0] * dim
    for token in tokenize(text):
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        raw = int.from_bytes(digest, "big")
        index = raw % dim
        sign = 1.0 if raw & (1 << 63) else -1.0
        vector[index] += sign
    norm = math.sqrt(sum(value * value for value in vector))
    if norm <= 0:
        return vector
    return [value / norm for value in vector]


def serialize_vector(vector: list[float]) -> bytes:
    try:
        import sqlite_vec  # type: ignore

        return sqlite_vec.serialize_float32(vector)
    except Exception:
        return struct.pack(f"{len(vector)}f", *vector)


def chunk_markdown(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(errors="ignore").splitlines()
    except Exception:
        return []

    chunks: list[dict[str, Any]] = []
    current: list[tuple[int, str]] = []
    current_title = path.name
    last_heading = path.name

    def flush() -> None:
        nonlocal current
        if not current:
            return
        text = "\n".join(line for _, line in current).strip()
        if text:
            chunks.append(
                {
                    "source": "markdown",
                    "path": str(path),
                    "line": current[0][0],
                    "title": current_title or last_heading,
                    "text": text,
                }
            )
        current = current[-CHUNK_OVERLAP_LINES:] if CHUNK_OVERLAP_LINES else []

    for line_no, line in enumerate(lines, start=1):
        heading = re.match(r"^(#{1,6})\s+(.+)$", line)
        if heading:
            last_heading = heading.group(2).strip()
            if current and sum(len(item[1]) for item in current) >= 300:
                flush()
            current_title = last_heading
        current.append((line_no, line))
        if sum(len(item[1]) + 1 for item in current) >= CHUNK_TARGET_CHARS:
            flush()

    if current:
        text = "\n".join(line for _, line in current).strip()
        if text and (not chunks or chunks[-1]["text"] != text):
            chunks.append(
                {
                    "source": "markdown",
                    "path": str(path),
                    "line": current[0][0],
                    "title": current_title or last_heading,
                    "text": text,
                }
            )
    return chunks


def _json_text_values(node: Any) -> Any:
    """Strings as they read, so that stored text can be recognised and redacted.

    Accents stay composed characters, not \\uXXXX escapes, and line breaks or tabs
    become spaces: once encoded, "\\n" would put the letter n in front of a name.
    """
    if isinstance(node, dict):
        return {_json_text_values(str(key)): _json_text_values(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_json_text_values(value) for value in node]
    if not isinstance(node, str):
        return node
    node = node.encode("utf-8", "replace").decode("utf-8")  # a lone surrogate cannot be stored
    return unicodedata.normalize("NFC", re.sub(r"[\x00-\x1f\x7f\x85\u2028\u2029]+", " ", node))


def chunk_json(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(errors="ignore"))
    except Exception:
        return []
    text = json.dumps(_json_text_values(data), indent=2, sort_keys=True, ensure_ascii=False)
    return [
        {
            "source": "json",
            "path": str(path),
            "line": 1,
            "title": path.name,
            "text": text,
        }
    ]


def chunk_file(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() == ".json":
        return chunk_json(path)
    return chunk_markdown(path)


def chunk_hash(chunk: dict[str, Any]) -> str:
    payload = json.dumps(
        {"path": chunk["path"], "line": chunk["line"], "title": chunk["title"], "text": chunk["text"]},
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def source_hash(paths: list[Path] | None = None) -> str:
    """Fingerprint of the documents the index is built from (paths and contents)."""
    digest = hashlib.sha256()
    for doc_path in paths or DEFAULT_DOC_PATHS:
        if doc_path.exists() and doc_path.is_file():
            digest.update(str(doc_path).encode("utf-8") + b"\0")
            digest.update(doc_path.read_bytes() + b"\0")
    digest.update(configured_embedding_backend().encode("utf-8"))
    digest.update(f"\0format:{INDEX_FORMAT}".encode("utf-8"))
    return digest.hexdigest()


def rebuild(paths: list[Path] | None = None, path: Path | None = None) -> dict[str, Any]:
    conn = connect(path)
    has_vec = init_schema(conn)
    docs = paths or DEFAULT_DOC_PATHS
    chunks: list[dict[str, Any]] = []
    for doc_path in docs:
        if doc_path.exists() and doc_path.is_file():
            chunks.extend(chunk_file(doc_path))

    now = int(time.time())
    with conn:
        conn.execute("delete from chunks")
        conn.execute("delete from chunks_fts")
        if has_vec:
            conn.execute("delete from chunk_vec")
        for chunk in chunks:
            digest = chunk_hash(chunk)
            cursor = conn.execute(
                """
                insert into chunks (source, path, line, title, text, chunk_hash, updated_at)
                values (?, ?, ?, ?, ?, ?, ?)
                """,
                (chunk["source"], chunk["path"], chunk["line"], chunk["title"], chunk["text"], digest, now),
            )
            rowid = cursor.lastrowid
            conn.execute(
                "insert into chunks_fts (rowid, title, path, text) values (?, ?, ?, ?)",
                (rowid, chunk["title"], chunk["path"], chunk["text"]),
            )
            if has_vec:
                conn.execute(
                    "insert into chunk_vec (rowid, embedding) values (?, ?)",
                    (rowid, serialize_vector(embed_text(chunk["title"] + "\n" + chunk["text"]))),
                )
        conn.execute(
            "insert or replace into index_meta (key, value) values (?, ?)",
            ("last_rebuild", json.dumps({"time": now, "chunks": len(chunks), "sqlite_vec": has_vec, "embedding_backend": embedding_backend()})),
        )
        conn.execute("insert or replace into index_meta (key, value) values (?, ?)", ("source_hash", source_hash(docs)))
    conn.close()
    return {"chunks": len(chunks), "sqlite_vec": has_vec, "embedding_backend": embedding_backend(), "path": str(path or db_path())}


def fts_query(query: str) -> str:
    tokens = tokenize(query)
    if not tokens:
        return ""
    # Tokens may contain FTS5 syntax characters (dots in SignalK paths, colons,
    # slashes), so each term must be quoted to stay a string literal.
    return " OR ".join('"' + token.replace('"', '') + '"' for token in tokens[:12])


def search(query: str, limit: int = 8, path: Path | None = None, vectors: bool = True) -> list[dict[str, Any]]:
    """`vectors` off answers from full-text search alone and embeds nothing."""
    target = path or db_path()
    if not target.exists():
        return []
    conn = connect(target)
    # Read-only path: never create tables here.  A missing index means no results.
    if conn.execute("select 1 from sqlite_master where name = 'chunks'").fetchone() is None:
        conn.close()
        return []
    has_vec = vectors and load_sqlite_vec(conn)
    scores: dict[int, dict[str, Any]] = {}

    fts = fts_query(query)
    if fts:
        try:
            rows = conn.execute(
                """
                select c.id, c.path, c.line, c.title, c.text, bm25(chunks_fts) as distance
                from chunks_fts
                join chunks c on c.id = chunks_fts.rowid
                where chunks_fts match ?
                order by bm25(chunks_fts)
                limit ?
                """,
                (fts, max(limit * 2, 12)),
            ).fetchall()
            for rank, row in enumerate(rows):
                scores[row["id"]] = {
                    "path": row["path"],
                    "line": row["line"],
                    "title": row["title"],
                    "excerpt": row["text"],
                    "score": round(1.0 / (rank + 1), 4),
                    "retrieval": "fts",
                }
        except sqlite3.Error:
            pass

    if has_vec:
        query_vector = serialize_vector(embed_text(query))
        meta_row = conn.execute("select value from index_meta where key = 'last_rebuild'").fetchone() if conn.execute(
            "select 1 from sqlite_master where name = 'index_meta'").fetchone() else None
        try:
            built_with = json.loads(meta_row["value"]).get("embedding_backend") if meta_row else None
        except (ValueError, AttributeError):
            built_with = None
        # Vectors from another backend/model are not comparable: until `ensure` rebuilds
        # the index (its source hash includes the backend), answer from full-text only.
        if built_with != embedding_backend():
            has_vec = False
    if has_vec:
        try:
            rows = conn.execute(
                """
                select c.id, c.path, c.line, c.title, c.text, v.distance
                from chunk_vec v
                join chunks c on c.id = v.rowid
                where v.embedding match ? and k = ?
                order by v.distance
                """,
                (query_vector, max(limit * 2, 12)),
            ).fetchall()
            for rank, row in enumerate(rows):
                current = scores.get(row["id"])
                vec_score = 0.2 / (rank + 1)
                if current:
                    current["score"] = round(float(current["score"]) + vec_score, 4)
                    current["retrieval"] = "hybrid"
                else:
                    scores[row["id"]] = {
                        "path": row["path"],
                        "line": row["line"],
                        "title": row["title"],
                        "excerpt": row["text"],
                        "score": round(vec_score, 4),
                        "distance": round(float(row["distance"]), 6),
                        "retrieval": "vector",
                    }
        except sqlite3.Error:
            pass

    conn.close()
    results = sorted(scores.values(), key=lambda item: float(item["score"]), reverse=True)
    return results[:limit]


def all_chunks(path: Path | None = None) -> list[dict[str, Any]]:
    """Every stored chunk, for a caller that must do its own matching.  Empty without an index."""
    target = path or db_path()
    if not target.exists():
        return []
    conn = connect(target)
    try:
        if conn.execute("select 1 from sqlite_master where name = 'chunks'").fetchone() is None:
            return []
        rows = conn.execute("select source, path, line, title, text from chunks order by id").fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def rank_chunks(query: str, chunks: list[dict[str, Any]], limit: int) -> list[int]:
    """Positions of the chunks that match, best first, from a throwaway index of exactly these texts."""
    fts = fts_query(query)
    if not fts or not chunks:
        return []
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("create virtual table found using fts5(title, path, text, tokenize='porter unicode61')")
        conn.executemany("insert into found (rowid, title, path, text) values (?, ?, ?, ?)",
                         [(number, chunk["title"], chunk["path"], chunk["text"]) for number, chunk in enumerate(chunks)])
        rows = conn.execute("select rowid from found where found match ? order by bm25(found), rowid limit ?",
                            (fts, limit)).fetchall()
        return [row[0] for row in rows]
    finally:
        conn.close()


def status(path: Path | None = None) -> dict[str, Any]:
    target = path or db_path()
    if not target.exists():
        return {"path": str(target), "exists": False, "chunks": 0, "sqlite_vec": False}
    conn = connect(target)
    has_vec = init_schema(conn)
    chunks = conn.execute("select count(*) from chunks").fetchone()[0]
    meta_row = conn.execute("select value from index_meta where key = 'last_rebuild'").fetchone()
    conn.close()
    return {
        "path": str(target),
        "exists": True,
        "chunks": chunks,
        "sqlite_vec": has_vec,
        "last_rebuild": json.loads(meta_row["value"]) if meta_row else None,
    }


def ensure(path: Path | None = None) -> dict[str, Any]:
    """Build the index when it is missing, empty or older than the documents.

    Idempotent and cheap when nothing changed: it only compares a hash. Used by the
    installer, `vesselstackctl start` and the telemetry indexer so a fresh install
    (and every upgrade that changes the bundled knowledge files) gets a usable index.
    """
    target = path or db_path()
    reason = ""
    if not target.exists():
        reason = "missing"
    else:
        conn = connect(target)
        try:
            init_schema(conn)
            chunks = conn.execute("select count(*) from chunks").fetchone()[0]
            row = conn.execute("select value from index_meta where key = 'source_hash'").fetchone()
        finally:
            conn.close()
        if chunks == 0:
            reason = "empty"
        elif row is None or row["value"] != source_hash():
            reason = "documents changed"
    if not reason:
        current = status(target)
        return {"action": "unchanged", "chunks": current["chunks"], "path": str(target)}
    result = rebuild(path=path)
    result.update(action="rebuilt", reason=reason)
    if result["chunks"] == 0:
        raise RuntimeError(f"memory index rebuilt but no documents were found to index ({target})")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Build and query the Boat Chat memory index.")
    parser.add_argument("command", choices=["rebuild", "ensure", "search", "status"])
    parser.add_argument("query", nargs="?", default="")
    parser.add_argument("--limit", type=int, default=8)
    args = parser.parse_args()

    # Owner data is imported before this command opens (and possibly quarantines) the database.
    try:
        import owner_store

        owner_store.startup()
    except Exception as exc:
        print(f"owner store: import did not run ({type(exc).__name__}: {exc})", file=sys.stderr)

    if args.command == "rebuild":
        print(json.dumps(rebuild(), indent=2, sort_keys=True))
    elif args.command == "ensure":
        print(json.dumps(ensure(), indent=2, sort_keys=True))
    elif args.command == "search":
        print(json.dumps(search(args.query, args.limit), indent=2, sort_keys=True))
    else:
        print(json.dumps(status(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
