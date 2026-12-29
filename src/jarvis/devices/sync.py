"""Idempotent, permission-scoped history and memory synchronization."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from typing import Any

from jarvis.devices.manager import DeviceManager
from jarvis.devices.security import DeviceSecurityError
from jarvis.memory.db import Database
from jarvis.memory.store import MemoryStore
from jarvis.security import assert_safe_for_memory, contains_sensitive_data, redact_sensitive_data

log = logging.getLogger(__name__)
_ROLES = {"user", "assistant", "tool"}
_KINDS = {"fact", "contact", "task", "note"}
_MAX_ENTRIES = 200


class SyncEngine:
    def __init__(self, db: Database, devices: DeviceManager, memory: MemoryStore | None = None) -> None:
        self._db = db
        self._devices = devices
        self._memory = memory

    @staticmethod
    def _event_key(device_id: str, event_id: str) -> str:
        return f"{device_id}:sync:{event_id}"[:300]

    @staticmethod
    def _valid_event_id(value: Any) -> bool:
        return (
            isinstance(value, str)
            and 1 <= len(value) <= 160
            and all(char.isalnum() or char in ":_.-" for char in value)
        )

    def _record(self, device_id: str):
        record = self._devices.get(device_id)
        if record is None:
            raise DeviceSecurityError("Device is not registered")
        return record

    async def export_history(self, device_id: str, *, since: int = 0, limit: int = 100) -> list[dict]:
        record = self._record(device_id)
        self._devices.require_command_permission(record)
        rows = await self._db.fetchall(
            "SELECT id, ts, session_id, role, content, tool_call_id FROM dialogs "
            "WHERE id > ? ORDER BY id LIMIT ?",
            (max(0, int(since)), max(1, min(int(limit), _MAX_ENTRIES))),
        )
        result = []
        for row in rows:
            content = row["content"] or ""
            # Never export a credential merely because it was redacted later.
            if contains_sensitive_data(content):
                continue
            result.append(
                {
                    "event_id": f"dialog:{row['id']}",
                    "ts": row["ts"],
                    "session_id": row["session_id"],
                    "role": row["role"],
                    "content": content,
                    "tool_call_id": row["tool_call_id"],
                }
            )
        return result

    async def import_history(self, device_id: str, entries: list[dict]) -> dict:
        record = self._record(device_id)
        self._devices.require_command_permission(record)
        if not isinstance(entries, list) or len(entries) > _MAX_ENTRIES:
            raise ValueError("History must be a list of at most 200 entries")
        added = skipped = rejected = 0
        for entry in entries:
            try:
                if not isinstance(entry, dict) or not self._valid_event_id(entry.get("event_id")):
                    raise ValueError("invalid event id")
                role = entry.get("role")
                content = entry.get("content", "")
                if role not in _ROLES or not isinstance(content, str) or len(content) > 12000:
                    raise ValueError("invalid dialog entry")
                if contains_sensitive_data(content):
                    raise ValueError("secrets are not accepted in synced history")
                session = str(entry.get("session_id", "imported"))
                if not session or len(session) > 160 or any(char in session for char in "\x00\r\n"):
                    raise ValueError("invalid session")
                local_session = f"device:{device_id}:{session}"[:220]
                event_key = self._event_key(device_id, entry["event_id"])
                timestamp = float(entry.get("ts") or time.time())
                if timestamp <= 0 or timestamp > time.time() + 86400:
                    timestamp = time.time()
                tool_call_id = entry.get("tool_call_id")
                if not isinstance(tool_call_id, str):
                    tool_call_id = None
                await self._db.execute_transaction(
                    [
                        (
                            "INSERT INTO sync_events (event_id, device_id, kind, created_at) "
                            "VALUES (?, ?, 'history', ?)",
                            (event_key, device_id, time.time()),
                        ),
                        (
                            "INSERT INTO dialogs (ts, session_id, role, content, tool_calls, tool_call_id) "
                            "VALUES (?, ?, ?, ?, NULL, ?)",
                            (timestamp, local_session, role, content, tool_call_id),
                        ),
                    ]
                )
                added += 1
            except sqlite3.IntegrityError:
                skipped += 1
            except Exception as exc:
                rejected += 1
                log.warning("Rejected history entry from %s: %s", device_id, type(exc).__name__)
        return {"added": added, "skipped": skipped, "rejected": rejected}

    async def export_memory(self, device_id: str, *, since: int = 0, limit: int = 100) -> list[dict]:
        record = self._record(device_id)
        self._devices.require_memory_permission(record)
        rows = await self._db.fetchall(
            "SELECT f.id, f.kind, f.text, f.meta, f.updated_at FROM facts f "
            "JOIN device_memory_grants g ON g.fact_id = f.id "
            "WHERE g.device_id = ? AND g.allowed = 1 AND f.id > ? "
            "ORDER BY f.id LIMIT ?",
            (device_id, max(0, int(since)), max(1, min(int(limit), _MAX_ENTRIES))),
        )
        result = []
        for row in rows:
            if contains_sensitive_data(row["text"]):
                continue
            try:
                meta = json.loads(row["meta"]) if row["meta"] else {}
            except (ValueError, TypeError):
                meta = {}
            if contains_sensitive_data(meta):
                continue
            result.append(
                {
                    # Include the version so an edited fact is a new sync event,
                    # rather than being suppressed by the old event id.
                    "event_id": f"fact:{row['id']}:{int(float(row['updated_at']) * 1000)}",
                    "since_id": row["id"],
                    "kind": row["kind"],
                    "text": row["text"],
                    "meta": meta,
                    "updated_at": row["updated_at"],
                }
            )
        return result

    async def import_memory(self, device_id: str, entries: list[dict]) -> dict:
        record = self._record(device_id)
        self._devices.require_memory_permission(record)
        if not isinstance(entries, list) or len(entries) > _MAX_ENTRIES:
            raise ValueError("Memory must be a list of at most 200 entries")
        added = skipped = rejected = 0
        for entry in entries:
            fact_id: int | None = None
            text = ""
            try:
                if not isinstance(entry, dict) or not self._valid_event_id(entry.get("event_id")):
                    raise ValueError("invalid event id")
                text = entry.get("text")
                kind = entry.get("kind", "fact")
                if not isinstance(text, str) or not text.strip() or len(text) > 4000 or kind not in _KINDS:
                    raise ValueError("invalid memory entry")
                meta = entry.get("meta") or {}
                if not isinstance(meta, dict):
                    raise ValueError("memory metadata must be an object")
                # Reject secrets in both the fact and its metadata.  Redaction is
                # for audit/export, not a way to silently import a credential.
                assert_safe_for_memory({"text": text, "meta": meta})
                event_key = self._event_key(device_id, entry["event_id"])
                now = time.time()
                try:
                    updated = float(entry.get("updated_at") or now)
                except (TypeError, ValueError):
                    updated = now
                if updated <= 0 or updated > now + 86400:
                    updated = now
                encoded_meta = json.dumps(meta, ensure_ascii=False)
                row_ids = await self._db.execute_transaction(
                    [
                        (
                            "INSERT INTO sync_events (event_id, device_id, kind, created_at) "
                            "VALUES (?, ?, 'memory', ?)",
                            (event_key, device_id, now),
                        ),
                        (
                            "INSERT INTO facts (kind, text, meta, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?)",
                            (kind, text.strip(), encoded_meta, now, updated),
                        ),
                        (
                            "INSERT INTO facts_fts (text, fact_id) VALUES (?, last_insert_rowid())",
                            (text.strip(),),
                        ),
                    ]
                )
                fact_id = row_ids[1] if len(row_ids) > 1 else None
                added += 1
            except sqlite3.IntegrityError:
                skipped += 1
            except Exception as exc:
                rejected += 1
                log.warning("Rejected memory entry from %s: %s", device_id, type(exc).__name__)
                continue
            if fact_id is not None and self._memory is not None:
                try:
                    await self._memory.index_fact(fact_id, text.strip())
                except Exception:
                    # FTS is committed and searchable even if optional vector
                    # embeddings are unavailable; do not roll back the fact.
                    log.debug("Could not vector-index imported fact", exc_info=True)
        return {"added": added, "skipped": skipped, "rejected": rejected}

    async def grant_fact(self, fact_id: int, device_id: str, *, allowed: bool) -> None:
        if self._devices.get(device_id) is None:
            raise KeyError(device_id)
        if await self._db.fetchone("SELECT 1 FROM facts WHERE id = ?", (fact_id,)) is None:
            raise KeyError(fact_id)
        await self._db.execute(
            "INSERT OR REPLACE INTO device_memory_grants (fact_id, device_id, allowed) VALUES (?, ?, ?)",
            (fact_id, device_id, int(bool(allowed))),
        )

    async def granted_facts(self, device_id: str) -> list[dict]:
        rows = await self._db.fetchall(
            "SELECT f.id, f.kind, f.text, g.allowed FROM facts f "
            "JOIN device_memory_grants g ON g.fact_id = f.id WHERE g.device_id = ? ORDER BY f.id",
            (device_id,),
        )
        return [dict(row) for row in rows]

    async def command_seen(self, device_id: str, event_id: str) -> bool:
        if not self._valid_event_id(event_id):
            raise ValueError("invalid event id")
        row = await self._db.fetchone(
            "SELECT 1 FROM sync_events WHERE event_id = ?",
            (self._event_key(device_id, f"command:{event_id}"),),
        )
        return row is not None

    async def reserve_command(self, device_id: str, event_id: str) -> bool:
        """Atomically claim a command before performing any side effect.

        A retry after a lost response is reported as a duplicate instead of
        executing the operation twice.  If the process dies after claim but
        before execution, the owner can inspect the audit/sync record and retry
        with a new event id; this is safer than repeating a mutation blindly.
        """
        if not self._valid_event_id(event_id):
            raise ValueError("invalid event id")
        try:
            await self._db.execute(
                "INSERT INTO sync_events (event_id, device_id, kind, created_at) VALUES (?, ?, 'command', ?)",
                (self._event_key(device_id, f"command:{event_id}"), device_id, time.time()),
            )
            return True
        except sqlite3.IntegrityError:
            return False

    async def record_command(self, device_id: str, event_id: str) -> None:
        """Compatibility helper for callers that already reserved the event."""
        await self.reserve_command(device_id, event_id)


__all__ = ["SyncEngine"]
