from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

from .models import Conversation

DEFAULT_AGY_DIR = Path.home() / ".gemini" / "antigravity-cli"


def parse_workspace_uris(raw: str | None) -> list[str]:
    """Parse JSON array of file:// URIs into local filesystem paths."""
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        items = [raw]
    if not isinstance(items, list):
        return []

    paths: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            continue
        if item.startswith("file://"):
            parsed = urlparse(item)
            path = unquote(parsed.path)
            if path:
                paths.append(path)
        else:
            paths.append(item)
    return paths


def parse_timestamp(raw: str | None) -> datetime | None:
    """Parse ISO timestamps stored in conversation_summaries.db."""
    if not raw:
        return None
    text = raw.strip()
    if not text or text.startswith("0001-01-01"):
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{db_path}?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=2.0)
    con.row_factory = sqlite3.Row
    return con


def _load_archived_ids(con: sqlite3.Connection) -> set[str]:
    try:
        rows = con.execute(
            "SELECT DISTINCT conversation_id FROM conversations_fts WHERE archived = 1"
        ).fetchall()
        return {str(row["conversation_id"]) for row in rows}
    except sqlite3.Error:
        return set()


def _conversation_size_bytes(agy_dir: Path, conversation_id: str) -> int:
    conv_dir = agy_dir / "conversations"
    total = 0
    for suffix in (".db", ".db-wal"):
        p = conv_dir / f"{conversation_id}{suffix}"
        try:
            if p.exists():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def load_conversations(
    agy_dir: Path = DEFAULT_AGY_DIR,
    include_subagents: bool = False,
) -> list[Conversation]:
    """Load all conversations from conversation_summaries.db in read-only mode."""
    db_path = agy_dir / "conversation_summaries.db"
    if not db_path.exists():
        return []

    con = _connect_readonly(db_path)
    try:
        archived_ids = _load_archived_ids(con)
        where_clause = "" if include_subagents else "WHERE non_top_level = 0"
        rows = con.execute(
            f"""
            SELECT
                conversation_id,
                title,
                preview,
                step_count,
                last_modified_time,
                last_user_input_time,
                workspace_uris,
                status,
                non_top_level,
                pinned,
                has_waiting_steps,
                not_fully_idle
            FROM conversation_summaries
            {where_clause}
            ORDER BY last_modified_time DESC
            """
        ).fetchall()
    finally:
        con.close()

    result: list[Conversation] = []
    now = datetime.now(timezone.utc)
    for row in rows:
        cid = str(row["conversation_id"])
        last_mod = parse_timestamp(row["last_modified_time"]) or now
        last_user = parse_timestamp(row["last_user_input_time"])
        result.append(
            Conversation(
                conversation_id=cid,
                title=str(row["title"] or ""),
                preview=str(row["preview"] or ""),
                step_count=int(row["step_count"] or 0),
                last_modified_time=last_mod,
                last_user_input_time=last_user,
                workspace_paths=parse_workspace_uris(row["workspace_uris"]),
                status=str(row["status"] or ""),
                non_top_level=bool(row["non_top_level"]),
                pinned=bool(row["pinned"]),
                archived=cid in archived_ids,
                has_waiting_steps=bool(row["has_waiting_steps"]),
                not_fully_idle=bool(row["not_fully_idle"]),
                size_bytes=_conversation_size_bytes(agy_dir, cid),
            )
        )
    return result


def search_fts_conversation_ids(
    query: str,
    agy_dir: Path = DEFAULT_AGY_DIR,
    limit: int = 100,
) -> set[str]:
    """Use built-in FTS5 table to search across titles, workspaces and message bodies."""
    cleaned = query.strip()
    if not cleaned:
        return set()

    db_path = agy_dir / "conversation_summaries.db"
    if not db_path.exists():
        return set()

    # Quote tokens safely for FTS5 prefix search
    tokens = [t.replace('"', "") for t in cleaned.split() if t.strip()]
    if not tokens:
        return set()
    fts_query = " AND ".join(f'"{t}"*' for t in tokens)

    con = _connect_readonly(db_path)
    try:
        rows = con.execute(
            """
            SELECT DISTINCT conversation_id
            FROM conversations_fts
            WHERE conversations_fts MATCH ?
            LIMIT ?
            """,
            (fts_query, limit),
        ).fetchall()
        return {str(row["conversation_id"]) for row in rows}
    except sqlite3.Error:
        return set()
    finally:
        con.close()


def load_conversation_excerpt(
    conversation_id: str,
    agy_dir: Path = DEFAULT_AGY_DIR,
    head_chars: int = 2400,
    tail_chars: int = 4400,
) -> str:
    """Extract head and tail text chunks for a conversation from conversations_fts."""
    db_path = agy_dir / "conversation_summaries.db"
    if not db_path.exists():
        return ""

    con = _connect_readonly(db_path)
    try:
        rows = con.execute(
            """
            SELECT chunk_index, user_body, agent_body
            FROM conversations_fts
            WHERE conversation_id = ? AND chunk_index >= 0
            ORDER BY chunk_index ASC
            """,
            (conversation_id,),
        ).fetchall()
    except sqlite3.Error:
        return ""
    finally:
        con.close()

    blocks: list[str] = []
    for row in rows:
        user_txt = str(row["user_body"] or "").strip()
        agent_txt = str(row["agent_body"] or "").strip()
        parts: list[str] = []
        if user_txt:
            parts.append(f"UTENTE: {user_txt}")
        if agent_txt:
            parts.append(f"AGENTE: {agent_txt}")
        if parts:
            blocks.append("\n".join(parts))

    if not blocks:
        return ""

    full = "\n\n---\n\n".join(blocks)
    if len(full) <= head_chars + tail_chars + 120:
        return full

    head = full[:head_chars].rstrip()
    tail = full[-tail_chars:].lstrip()
    return f"{head}\n\n[... parte centrale della conversazione omessa ...]\n\n{tail}"
