"""Per-actor personal chat sessions, messages, and model/thinking prefs.

Documents and revisions use ``personal_sqlite_store``. This module still owns
chat continuity under ``{actor_dir}/chat/`` — not trajectories or memory.json.

Isolation is by actor directory only (local workspace partitioning, not auth).
Full message history is retained for viewing; callers trim a *copy* for the
model context window and must not delete stored turns for that reason.
"""
from __future__ import annotations

from .cloud_database import database

import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import Any, Optional

from react_agent.apps.docs_troubleshoot.personal_kb import (
    _lock_for,
    _now,
    actor_dir,
    normalize_actor_id,
)

MAX_SESSION_TITLE = 40
MAX_LIST_SESSIONS = 100
DEFAULT_SESSION_TITLE = "新对话"


def _chat_root(actor_id: str) -> Path:
    path = actor_dir(actor_id) / "chat"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _prefs_path(actor_id: str) -> Path:
    return _chat_root(actor_id) / "prefs.json"


def _sessions_dir(actor_id: str) -> Path:
    path = _chat_root(actor_id) / "sessions"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _safe_session_id(session_id: str) -> str:
    raw = (session_id or "").strip()
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", raw)[:80]
    if not safe or safe == "prefs":
        raise ValueError("session_id required")
    return safe


def _session_path(actor_id: str, session_id: str) -> Path:
    return _sessions_dir(actor_id) / f"{_safe_session_id(session_id)}.json"


def new_session_id() -> str:
    return f"sess_{uuid.uuid4().hex[:12]}"


def new_message_id() -> str:
    return f"msg_{uuid.uuid4().hex[:10]}"


def chat_turn_session_id(turn_id: str) -> str:
    return "sess_" + hashlib.sha256(turn_id.encode()).hexdigest()[:32]


def chat_turn_message_id(turn_id: str, role: str) -> str:
    return "msg_" + hashlib.sha256(f"{turn_id}:{role}".encode()).hexdigest()[:32]


def stable_legacy_message_id(
    session_id: str,
    index: int,
    role: str,
    content: str,
    at: str = "",
) -> str:
    """Deterministic id for legacy turns that never stored ``id``.

    Index is included so identical role/content pairs in one session stay unique.
    Same inputs always yield the same id across reloads and process restarts.
    """
    payload = (
        f"{session_id}\n{int(index)}\n{role}\n{at or ''}\n{content}"
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:10]
    return f"msg_{digest}"


def _empty_prefs() -> dict[str, Any]:
    return {
        "provider": None,
        "model": None,
        "thinking": None,
        "last_session_id": None,
        "document_sessions": {},
        "updated_at": "",
    }


def _empty_session(actor_id: str, session_id: str) -> dict[str, Any]:
    now = _now()
    return {
        "id": session_id,
        "actor_id": actor_id,
        "document_id": None,
        "title": DEFAULT_SESSION_TITLE,
        "created_at": now,
        "updated_at": now,
        "messages": [],
    }


def _read_json(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _write_json(path: Path, data: Any) -> None:
    from react_agent.apps.docs_troubleshoot.personal_storage import write_json_atomic

    write_json_atomic(path, data)


def _read_record(actor_id: str, key: str) -> Any:
    target = database.get()
    if target is None:
        return _read_json(_prefs_path(actor_id) if key == "prefs" else _session_path(actor_id, key))
    with target.connect() as connection:
        row = connection.execute(
            "SELECT payload FROM cloud_chat_records WHERE actor_id = %s AND record_id = %s",
            (actor_id, key),
        ).fetchone()
    return row["payload"] if row else None


def _write_record(actor_id: str, key: str, data: dict) -> None:
    target = database.get()
    if target is None:
        _write_json(_prefs_path(actor_id) if key == "prefs" else _session_path(actor_id, key), data)
        return
    from psycopg.types.json import Jsonb

    with target.connect() as connection:
        connection.execute(
            """INSERT INTO cloud_chat_records (actor_id, record_id, payload) VALUES (%s, %s, %s)
               ON CONFLICT (actor_id, record_id) DO UPDATE SET payload = EXCLUDED.payload""",
            (actor_id, key, Jsonb(data)),
        )


def _session_records(actor_id: str, document_id: str | None, cap: int):
    target = database.get()
    if target is None:
        files = sorted(_sessions_dir(actor_id).glob("sess_*.json"),
                       key=lambda path: path.stat().st_mtime, reverse=True)
        for path in files:
            raw = _read_json(path)
            if isinstance(raw, dict) and (raw.get("document_id") or None) == document_id:
                yield path.stem, raw
        return
    with target.connect() as connection:
        records = connection.execute(
            """SELECT record_id, payload FROM cloud_chat_records
               WHERE actor_id = %s AND record_id <> 'prefs'
                 AND (payload->>'document_id') IS NOT DISTINCT FROM %s
               ORDER BY payload->>'updated_at' DESC, record_id LIMIT %s""",
            (actor_id, document_id, cap),
        ).fetchall()
    for row in records:
        yield row["record_id"], row["payload"]


def _normalize_message(
    item: dict[str, Any],
    *,
    session_id: str = "",
    index: int = 0,
    used_ids: set[str] | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Normalize one message. Returns ``(message, id_was_assigned)``.

    Legacy rows without ``id`` get a deterministic id (not a fresh UUID) so
    quote verification stays stable across reloads. ``id_was_assigned`` is True
    when the caller should persist the backfill.
    """
    if not isinstance(item, dict):
        return None, False
    role = str(item.get("role") or "").strip().lower()
    if role not in ("user", "assistant"):
        return None, False
    content = item.get("content")
    if content is None:
        return None, False
    text = str(content)
    if not text.strip():
        return None, False
    # Preserve original ``at`` for hashing; only fill display default later.
    at_raw = str(item.get("at") or "")
    id_assigned = False
    mid = str(item.get("id") or "").strip()
    if not mid:
        mid = stable_legacy_message_id(
            session_id or "", index, role, text, at_raw
        )
        id_assigned = True
    if used_ids is not None:
        if mid in used_ids:
            # Extremely rare collision / duplicate stored ids — disambiguate.
            mid = f"{mid}_{index}"
            id_assigned = True
        used_ids.add(mid)
    out: dict[str, Any] = {
        "id": mid,
        "role": role,
        "content": text,
        "at": at_raw or _now(),
    }
    # Optional send-time quote snapshot (legacy messages omit it).
    raw_quote = item.get("quote")
    if isinstance(raw_quote, dict) and raw_quote:
        try:
            from react_agent.apps.docs_troubleshoot.personal_quote import (
                public_quote_snapshot,
            )

            snap = public_quote_snapshot(raw_quote)
            if snap:
                out["quote"] = snap
        except Exception:
            pass
    return out, id_assigned


def _normalize_session(actor_id: str, data: dict[str, Any], session_id: str) -> dict[str, Any]:
    msgs_raw = data.get("messages") if isinstance(data.get("messages"), list) else []
    messages = []
    used_ids: set[str] = set()
    ids_backfilled = False
    for index, item in enumerate(msgs_raw):
        if not isinstance(item, dict):
            continue
        normalized, assigned = _normalize_message(
            item,
            session_id=session_id,
            index=index,
            used_ids=used_ids,
        )
        if normalized:
            messages.append(normalized)
            if assigned:
                ids_backfilled = True
    title = str(data.get("title") or "").strip() or DEFAULT_SESSION_TITLE
    out = {
        "id": session_id,
        "actor_id": actor_id,
        "document_id": str(data.get("document_id") or "").strip() or None,
        "title": title[:MAX_SESSION_TITLE],
        "created_at": str(data.get("created_at") or _now()),
        "updated_at": str(data.get("updated_at") or _now()),
        "messages": messages,
    }
    if ids_backfilled:
        # Internal marker for load_session lazy persist; stripped before write.
        out["_ids_backfilled"] = True
    return out


def _session_summary(session: dict[str, Any]) -> dict[str, Any]:
    msgs = session.get("messages") or []
    return {
        "id": session.get("id") or "",
        "document_id": session.get("document_id"),
        "title": session.get("title") or DEFAULT_SESSION_TITLE,
        "created_at": session.get("created_at") or "",
        "updated_at": session.get("updated_at") or "",
        "message_count": len(msgs),
    }


def load_prefs(actor_id: str) -> dict[str, Any]:
    """Return actor chat prefs (may be empty defaults)."""
    safe = normalize_actor_id(actor_id)
    with _lock_for(safe):
        raw = _read_record(safe, "prefs")
    prefs = _empty_prefs()
    if not isinstance(raw, dict):
        return prefs
    for key in ("provider", "model", "thinking", "last_session_id"):
        val = raw.get(key)
        if val is None:
            prefs[key] = None
        else:
            text = str(val).strip()
            prefs[key] = text or None
    prefs["updated_at"] = str(raw.get("updated_at") or "")
    if isinstance(raw.get("document_sessions"), dict):
        prefs["document_sessions"] = raw["document_sessions"]
    return prefs


def save_prefs(actor_id: str, prefs: dict[str, Any]) -> dict[str, Any]:
    """Persist prefs; returns the normalized record written."""
    safe = normalize_actor_id(actor_id)
    out = _empty_prefs()
    for key in ("provider", "model", "thinking", "last_session_id"):
        val = prefs.get(key)
        if val is None:
            out[key] = None
        else:
            text = str(val).strip()
            out[key] = text or None
    out["updated_at"] = _now()
    if isinstance(prefs.get("document_sessions"), dict):
        out["document_sessions"] = dict(prefs["document_sessions"])
    with _lock_for(safe):
        _write_record(safe, "prefs", out)
    return out


def update_prefs(
    actor_id: str,
    *,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    thinking: object = None,
    last_session_id: Optional[str] = None,
    touch_provider: bool = False,
    touch_model: bool = False,
    touch_thinking: bool = False,
    touch_last_session: bool = False,
) -> dict[str, Any]:
    """Merge selected fields into stored prefs."""
    with _lock_for(normalize_actor_id(actor_id)):
        current = load_prefs(actor_id)
        if touch_provider:
            current["provider"] = (provider or "").strip() or None
        if touch_model:
            current["model"] = (model or "").strip() or None
        if touch_thinking:
            if thinking is None or str(thinking).strip() == "":
                current["thinking"] = None
            else:
                current["thinking"] = str(thinking).strip()
        if touch_last_session:
            current["last_session_id"] = (last_session_id or "").strip() or None
        return save_prefs(actor_id, current)


def load_session(actor_id: str, session_id: str) -> dict[str, Any] | None:
    """Load one session with full messages, or None if missing.

    Legacy messages without ``id`` receive a deterministic id. The first load
    that backfills ids persists them in-place (same session file only) so
    subsequent loads and quote checks see the same identifiers. ``updated_at``
    is not bumped for id-only backfill.
    """
    safe = normalize_actor_id(actor_id)
    try:
        sid = _safe_session_id(session_id)
    except ValueError:
        return None
    with _lock_for(safe):
        raw = _read_record(safe, sid)
        if not isinstance(raw, dict):
            return None
        normalized = _normalize_session(safe, raw, sid)
        if normalized.pop("_ids_backfilled", False):
            # Persist assigned ids without treating this as a content edit.
            _write_record(safe, sid, normalized)
        return normalized


def save_session(actor_id: str, session: dict[str, Any]) -> dict[str, Any]:
    """Write a full session record (does not trim messages)."""
    safe = normalize_actor_id(actor_id)
    sid = _safe_session_id(str(session.get("id") or ""))
    normalized = _normalize_session(safe, session, sid)
    normalized.pop("_ids_backfilled", None)
    normalized["updated_at"] = _now()
    with _lock_for(safe):
        _write_record(safe, sid, normalized)
    return normalized


def activate_session(actor_id: str, session: dict[str, Any]) -> None:
    """Remember the selected session within its own scope."""
    with _lock_for(normalize_actor_id(actor_id)):
        prefs = load_prefs(actor_id)
        document_id = session.get("document_id")
        if document_id:
            prefs["document_sessions"][document_id] = session["id"]
        else:
            prefs["last_session_id"] = session["id"]
        save_prefs(actor_id, prefs)


def create_session(
    actor_id: str, *, title: str | None = None, document_id: str | None = None
) -> dict[str, Any]:
    """Create an empty session and mark it as active in its scope."""
    safe = normalize_actor_id(actor_id)
    sid = new_session_id()
    session = _empty_session(safe, sid)
    session["document_id"] = document_id
    if title and str(title).strip():
        session["title"] = str(title).strip()[:MAX_SESSION_TITLE]
    saved = save_session(safe, session)
    activate_session(safe, saved)
    return saved


def list_sessions(
    actor_id: str, *, document_id: str | None = None, limit: int = MAX_LIST_SESSIONS
) -> list[dict[str, Any]]:
    """List session summaries for one actor and scope, newest updated first."""
    safe = normalize_actor_id(actor_id)
    cap = max(1, min(int(limit or MAX_LIST_SESSIONS), MAX_LIST_SESSIONS))
    summaries: list[dict[str, Any]] = []
    with _lock_for(safe):
        for sid, raw in _session_records(safe, document_id, cap):
            session = _normalize_session(safe, raw, sid)
            summaries.append(_session_summary(session))
            if len(summaries) == cap:
                break
    summaries.sort(key=lambda s: s.get("updated_at") or "", reverse=True)
    return summaries[:cap]


def ensure_active_session(actor_id: str) -> dict[str, Any]:
    """Return last session if present, otherwise create a new empty one."""
    safe = normalize_actor_id(actor_id)
    prefs = load_prefs(safe)
    last_id = prefs.get("last_session_id")
    if last_id:
        session = load_session(safe, str(last_id))
        if session is not None and session.get("document_id") is None:
            return session
    return create_session(safe)


def append_turn(
    actor_id: str,
    session_id: str | None,
    *,
    user_content: str,
    assistant_content: str,
    user_quote: dict[str, Any] | None = None,
    activate: bool = True,
    document_id: str | None = None,
    turn_id: str = "",
) -> dict[str, Any]:
    """Append one user+assistant turn. Never drops earlier messages."""
    safe = normalize_actor_id(actor_id)
    with _lock_for(safe):
        if session_id is None:
            if not document_id:
                raise ValueError("document id required for a first turn")
            session = _empty_session(safe, chat_turn_session_id(turn_id) if turn_id else new_session_id())
            session["document_id"] = document_id
        else:
            session = load_session(safe, session_id)
        if session is None:
            raise ValueError(f"session not found: {session_id}")
        user_text = str(user_content or "").strip()
        assistant_text = str(assistant_content if assistant_content is not None else "")
        if not user_text:
            raise ValueError("user message required")
        now = _now()
        msgs = list(session.get("messages") or [])
        user_msg: dict[str, Any] = {
            "id": chat_turn_message_id(turn_id, "user") if turn_id else new_message_id(),
            "role": "user",
            "content": user_text,
            "at": now,
        }
        if isinstance(user_quote, dict) and user_quote:
            try:
                from react_agent.apps.docs_troubleshoot.personal_quote import (
                    public_quote_snapshot,
                )

                snap = public_quote_snapshot(user_quote)
                if snap:
                    user_msg["quote"] = snap
            except Exception:
                pass
        msgs.append(user_msg)
        msgs.append(
            {
                "id": chat_turn_message_id(turn_id, "assistant") if turn_id else new_message_id(),
                "role": "assistant",
                "content": assistant_text,
                "at": now,
            }
        )
        session["messages"] = msgs
        if (session.get("title") or DEFAULT_SESSION_TITLE) == DEFAULT_SESSION_TITLE:
            session["title"] = user_text[:MAX_SESSION_TITLE]
        saved = save_session(safe, session)
        if activate:
            activate_session(safe, saved)
        return saved


def messages_for_model(session: dict[str, Any]) -> list[dict[str, str]]:
    """Return full user/assistant turns as plain role/content dicts (no trim).

    User turns that stored a quote snapshot are expanded so the model sees the
    same reference+instruction shape as the live turn (frozen text, not live
    document re-fetch).
    """
    from react_agent.apps.docs_troubleshoot.personal_quote import (
        format_user_turn_for_model,
        public_quote_snapshot,
    )

    out: list[dict[str, str]] = []
    for item in session.get("messages") or []:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        if role not in ("user", "assistant"):
            continue
        content = item.get("content")
        if content is None:
            continue
        text = str(content).strip()
        if not text:
            continue
        if role == "user":
            snap = public_quote_snapshot(item.get("quote"))
            text = format_user_turn_for_model(text, snap)
        out.append({"role": role, "content": text})
    return out


def resolve_stored_prefs(
    prefs: dict[str, Any],
    available_models: list[dict[str, Any]],
) -> dict[str, Any]:
    """Validate stored model/thinking against the selectable catalog.

    When the saved model is gone, fall back to the first available model and
    surface an explicit warning. Thinking is cleared when unsupported.
    """
    models = [m for m in (available_models or []) if isinstance(m, dict) and m.get("provider") and m.get("model")]
    provider = (prefs.get("provider") or "").strip() or None
    model = (prefs.get("model") or "").strip() or None
    thinking = prefs.get("thinking")
    thinking_s = str(thinking).strip() if thinking is not None and str(thinking).strip() else None

    result = {
        "provider": provider,
        "model": model,
        "thinking": thinking_s,
        "last_session_id": prefs.get("last_session_id"),
        "model_fallback": False,
        "requested_provider": provider,
        "requested_model": model,
        "warning": None,
    }
    if not models:
        result["provider"] = None
        result["model"] = None
        result["thinking"] = None
        if provider or model:
            result["model_fallback"] = True
            result["warning"] = "保存的模型当前不可用，且没有可用默认模型。"
        return result

    def _find(p: str | None, m: str | None) -> dict[str, Any] | None:
        for item in models:
            if p and item.get("provider") != p:
                continue
            if m and item.get("model") != m:
                continue
            if p or m:
                return item
        return None

    chosen = _find(provider, model) if (provider or model) else None
    if chosen is None and (provider or model):
        # Saved selection unavailable → default to first catalog entry.
        chosen = models[0]
        result["model_fallback"] = True
        req = model or provider or "—"
        disp = chosen.get("display_name") or chosen.get("model")
        result["warning"] = (
            f"保存的模型「{req}」当前不可用，已回退到「{disp}」。"
        )
    elif chosen is None:
        chosen = models[0]

    result["provider"] = chosen.get("provider")
    result["model"] = chosen.get("model")

    modes = list(chosen.get("thinking_modes") or [])
    control = chosen.get("thinking_control") or "none"
    if control == "none" or not modes:
        result["thinking"] = None
    elif thinking_s and thinking_s not in modes:
        result["thinking"] = None
    else:
        result["thinking"] = thinking_s
    return result


def public_session(session: dict[str, Any]) -> dict[str, Any]:
    """UI-safe session payload including full messages for display."""
    return {
        "id": session.get("id") or "",
        "document_id": session.get("document_id"),
        "title": session.get("title") or DEFAULT_SESSION_TITLE,
        "created_at": session.get("created_at") or "",
        "updated_at": session.get("updated_at") or "",
        "message_count": len(session.get("messages") or []),
        "messages": [
            _public_message(m)
            for m in (session.get("messages") or [])
            if isinstance(m, dict)
        ],
    }


def _public_message(m: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": m.get("id") or "",
        "role": m.get("role") or "",
        "content": m.get("content") or "",
        "at": m.get("at") or "",
    }
    raw_quote = m.get("quote")
    if isinstance(raw_quote, dict) and raw_quote:
        try:
            from react_agent.apps.docs_troubleshoot.personal_quote import (
                public_quote_snapshot,
            )

            snap = public_quote_snapshot(raw_quote)
            if snap:
                out["quote"] = snap
        except Exception:
            pass
    return out
