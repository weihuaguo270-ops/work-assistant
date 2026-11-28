"""Validate and format personal-KB chat quotes (document / chat message).

Quotes are reference material attached to a user instruction — not system
prompts. Verification reloads the source under the current actor; client
titles and IDs alone are never trusted.
"""
from __future__ import annotations

import re
from typing import Any

from react_agent.apps.docs_troubleshoot.personal_kb import (
    _content_fingerprint,
    get_document,
)

# Hard caps — over-limit returns a clear error (no silent truncation).
MAX_QUOTE_TEXT_CHARS = 8000
MAX_QUOTE_TITLE_CHARS = 200
MAX_QUOTE_ID_CHARS = 80

SOURCE_DOCUMENT = "document"
SOURCE_CHAT_MESSAGE = "chat_message"
_ALLOWED_SOURCES = frozenset({SOURCE_DOCUMENT, SOURCE_CHAT_MESSAGE})
_MARKDOWN_TABLE = re.compile(
    r"^\|[^\r\n]+\|\r?\n\|[-:| ]+\|\r?\n(?:\|[^\r\n]+\|(?:\r?\n|$))+",
    re.MULTILINE,
)


class QuoteValidationError(ValueError):
    """Raised when a quote payload fails validation or source checks."""

    def __init__(self, message: str, *, code: str = "invalid_quote"):
        super().__init__(message)
        self.code = code


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def _strip_md_light(text: str) -> str:
    """Light markdown peel for rendered-selection vs source-body matching."""
    s = text or ""
    s = re.sub(r"```[\s\S]*?```", lambda m: m.group(0).replace("`", ""), s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", s)
    s = re.sub(r"(?m)^\s{0,3}>\s?", "", s)
    s = re.sub(r"[*_~]{1,3}", "", s)
    return s


def _rendered_table_text(match: re.Match[str]) -> str:
    header, _, *rows = match.group().splitlines()
    return "\n".join(
        "\t".join(cell.strip() for cell in row[1:-1].split("|") if cell.strip())
        for row in [header, *rows]
    ) + "\n"


def text_contained_in_source(quote_text: str, source_text: str) -> bool:
    """True if quote appears in source, allowing markdown/render whitespace gaps.

    Presence-only — does not invent edit offsets for write-back.
    """
    q = quote_text or ""
    src = source_text or ""
    if not q.strip():
        return False
    if q in src:
        return True
    q_ws = _collapse_ws(q)
    src_ws = _collapse_ws(src)
    if q_ws and q_ws in src_ws:
        return True
    q_plain = _collapse_ws(_strip_md_light(q))
    src_plain = _collapse_ws(_strip_md_light(src))
    if q_plain and q_plain in src_plain:
        return True
    # Rendered text vs raw markdown: quote may be stripped form of a span.
    if q_ws and q_ws in src_plain:
        return True
    if q_plain and q_plain in src_ws:
        return True
    rendered_tables = _MARKDOWN_TABLE.sub(_rendered_table_text, src)
    if rendered_tables == src:
        return False
    rendered_plain = _collapse_ws(_strip_md_light(rendered_tables))
    return q_ws in rendered_plain or bool(q_plain and q_plain in rendered_plain)


def _require_nonempty_str(value: object, field: str, *, max_len: int) -> str:
    if not isinstance(value, str):
        raise QuoteValidationError(f"{field} 必须是字符串", code="invalid_quote")
    text = value.strip()
    if not text:
        raise QuoteValidationError(f"{field} 不能为空", code="invalid_quote")
    if len(value) > max_len:
        raise QuoteValidationError(
            f"{field} 超过上限（{max_len} 字符），请缩短后再试",
            code="quote_too_long",
        )
    # Reject after strip if the unstripped length already over — user asked no
    # silent truncate; length check uses raw field length above.
    if len(text) > max_len:
        raise QuoteValidationError(
            f"{field} 超过上限（{max_len} 字符），请缩短后再试",
            code="quote_too_long",
        )
    return text


def parse_quote_payload(raw: object) -> dict[str, Any] | None:
    """Normalize the optional request ``quote`` object (structure only)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise QuoteValidationError("quote 必须是对象", code="invalid_quote")
    if not raw:
        return None
    source_type = str(raw.get("source_type") or "").strip()
    if source_type not in _ALLOWED_SOURCES:
        raise QuoteValidationError(
            "quote.source_type 必须是 document 或 chat_message",
            code="invalid_quote",
        )
    text = _require_nonempty_str(
        raw.get("text"), "quote.text", max_len=MAX_QUOTE_TEXT_CHARS
    )
    title_raw = raw.get("source_title")
    source_title = ""
    if title_raw is not None and str(title_raw).strip():
        source_title = _require_nonempty_str(
            str(title_raw), "quote.source_title", max_len=MAX_QUOTE_TITLE_CHARS
        )
    out: dict[str, Any] = {
        "source_type": source_type,
        "text": text,
        "source_title": source_title,
    }
    if source_type == SOURCE_DOCUMENT:
        doc_id = _require_nonempty_str(
            raw.get("document_id"), "quote.document_id", max_len=MAX_QUOTE_ID_CHARS
        )
        out["document_id"] = doc_id
        ua = raw.get("source_updated_at") or raw.get("document_updated_at")
        if ua is not None and str(ua).strip():
            out["source_updated_at"] = str(ua).strip()[:64]
        fp = raw.get("content_fingerprint")
        if fp is not None and str(fp).strip():
            out["content_fingerprint"] = str(fp).strip()[:64]
    else:
        session_id = _require_nonempty_str(
            raw.get("session_id"), "quote.session_id", max_len=MAX_QUOTE_ID_CHARS
        )
        message_id = _require_nonempty_str(
            raw.get("message_id"), "quote.message_id", max_len=MAX_QUOTE_ID_CHARS
        )
        out["session_id"] = session_id
        out["message_id"] = message_id
    return out


def validate_and_resolve_quote(
    actor_id: str,
    quote: dict[str, Any],
    *,
    current_session_id: str | None = None,
    chat_session: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reload source under actor and return a trusted snapshot for model + disk."""
    from react_agent.apps.docs_troubleshoot.personal_chat_store import load_session

    source_type = quote["source_type"]
    text = quote["text"]

    if source_type == SOURCE_DOCUMENT:
        doc_id = quote["document_id"]
        doc = get_document(actor_id, doc_id)
        if not doc:
            raise QuoteValidationError(
                "引用的文档不存在或不属于当前工号",
                code="quote_source_missing",
            )
        body = str(doc.get("body") or "")
        if not text_contained_in_source(text, body):
            raise QuoteValidationError(
                "引用文字无法在当前文档中核对（文档可能已变更，或选区无效）",
                code="quote_text_mismatch",
            )
        current_fp = _content_fingerprint(body)
        client_fp = quote.get("content_fingerprint")
        if client_fp and str(client_fp) != current_fp:
            raise QuoteValidationError(
                "文档内容已变化，请重新选中引用后再试",
                code="quote_version_mismatch",
            )
        client_ua = quote.get("source_updated_at")
        server_ua = str(doc.get("updated_at") or "")
        if client_ua and server_ua and str(client_ua) != server_ua:
            raise QuoteValidationError(
                "文档版本已变化，请重新选中引用后再试",
                code="quote_version_mismatch",
            )
        title = str(doc.get("title") or "").strip() or "未命名文档"
        return {
            "source_type": SOURCE_DOCUMENT,
            "document_id": doc_id,
            "text": text,
            "source_title": title[:MAX_QUOTE_TITLE_CHARS],
            "source_updated_at": server_ua,
            "content_fingerprint": current_fp,
        }

    # chat_message
    session_id = quote["session_id"]
    message_id = quote["message_id"]
    if current_session_id and session_id != current_session_id:
        raise QuoteValidationError(
            "聊天引用必须属于当前会话",
            code="quote_session_mismatch",
        )
    session = chat_session
    if session is None or str(session.get("id") or "") != session_id:
        session = load_session(actor_id, session_id)
    if session is None:
        raise QuoteValidationError(
            "引用的会话不存在或不属于当前工号",
            code="quote_source_missing",
        )
    if str(session.get("actor_id") or "") and str(session.get("actor_id")) != str(
        actor_id
    ):
        # load_session already scopes by actor dir; belt-and-suspenders.
        raise QuoteValidationError(
            "引用的会话不存在或不属于当前工号",
            code="quote_source_missing",
        )
    found = None
    for item in session.get("messages") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("id") or "") == message_id:
            found = item
            break
    if found is None:
        raise QuoteValidationError(
            "引用的消息不存在",
            code="quote_source_missing",
        )
    content = str(found.get("content") or "")
    if not text_contained_in_source(text, content):
        raise QuoteValidationError(
            "引用文字无法在该消息中核对",
            code="quote_text_mismatch",
        )
    role = str(found.get("role") or "").strip().lower()
    role_label = "用户" if role == "user" else "助手" if role == "assistant" else "消息"
    # Prefer verified role label; ignore client title for trust.
    return {
        "source_type": SOURCE_CHAT_MESSAGE,
        "session_id": session_id,
        "message_id": message_id,
        "text": text,
        "source_title": role_label,
        "message_role": role,
    }


def format_quote_for_model(quote: dict[str, Any] | None) -> str:
    """Render quote as user-visible reference material (not a system directive)."""
    if not quote:
        return ""
    source_type = quote.get("source_type")
    title = str(quote.get("source_title") or "").strip() or "未命名来源"
    text = str(quote.get("text") or "")
    if source_type == SOURCE_DOCUMENT:
        doc_id = quote.get("document_id") or ""
        header = f"来源：文档「{title}」（{doc_id}）"
    else:
        header = f"来源：聊天消息「{title}」"
        mid = quote.get("message_id") or ""
        if mid:
            header += f"（{mid}）"
    return (
        "【参考引用】\n"
        f"{header}\n"
        "引用内容：\n"
        f"{text}\n"
    )


def format_user_turn_for_model(instruction: str, quote: dict[str, Any] | None) -> str:
    """Combine verified quote (reference) with user instruction for the model."""
    instr = (instruction or "").strip()
    block = format_quote_for_model(quote)
    if not block:
        return instr
    return f"{block}\n【处理要求】\n{instr}"


def public_quote_snapshot(quote: dict[str, Any] | None) -> dict[str, Any] | None:
    """UI-safe quote snapshot for session payloads (send-time frozen)."""
    if not isinstance(quote, dict) or not quote:
        return None
    source_type = quote.get("source_type")
    text = quote.get("text")
    if source_type not in _ALLOWED_SOURCES or not isinstance(text, str) or not text.strip():
        return None
    out: dict[str, Any] = {
        "source_type": source_type,
        "text": text,
        "source_title": str(quote.get("source_title") or "")[:MAX_QUOTE_TITLE_CHARS],
    }
    if source_type == SOURCE_DOCUMENT:
        out["document_id"] = str(quote.get("document_id") or "")
        if quote.get("source_updated_at"):
            out["source_updated_at"] = str(quote.get("source_updated_at"))
        if quote.get("content_fingerprint"):
            out["content_fingerprint"] = str(quote.get("content_fingerprint"))
    else:
        out["session_id"] = str(quote.get("session_id") or "")
        out["message_id"] = str(quote.get("message_id") or "")
        if quote.get("message_role"):
            out["message_role"] = str(quote.get("message_role"))
    return out
