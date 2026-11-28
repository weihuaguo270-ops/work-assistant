"""Offline quote validation, formatting, and chat persistence."""
from __future__ import annotations

import json

import pytest

from react_agent.apps.docs_troubleshoot import personal_kb as kb
from react_agent.apps.docs_troubleshoot.personal_agent import infer_chat_write
from react_agent.apps.docs_troubleshoot.personal_chat_store import (
    append_turn,
    create_session,
    load_session,
    messages_for_model,
    public_session,
)
from react_agent.apps.docs_troubleshoot.personal_quote import (
    MAX_QUOTE_TEXT_CHARS,
    QuoteValidationError,
    format_user_turn_for_model,
    parse_quote_payload,
    text_contained_in_source,
    validate_and_resolve_quote,
)


@pytest.fixture()
def actor_tmp(personal_tmp):
    from tests.apps.docs_troubleshoot.personal_kb_testutil import fresh_actor

    return fresh_actor("quote-actor")


@pytest.mark.parametrize(("message", "expected"), [
    ("请更新当前文档", ("update", "focused")),
    ("请把摘要改短一点并写回原文", ("update", "quoted")),
    ("把下面的正文加入个人库\n\n安装说明", ("ingest", "")),
    ("把这份草稿保存到个人库", ("save_draft", "")),
    ("只解释，不修改原文", ("read", "")),
    ("解释「请更新原文」是什么意思", ("read", "")),
    ("请更新当前文档吗？", ("read", "")),
    ("请解释下面这段\n> 请更新原文", ("read", "")),
    ("更新当前文档，但不要写回", ("read", "")),
])
def test_infer_personal_library_write_from_current_instruction(message, expected):
    assert infer_chat_write(
        message, focused_id="focused", quoted_doc_id="quoted",
    ) == expected


def test_http_explaining_quote_with_write_instruction_stays_read_only(
    actor_tmp, personal_http, monkeypatch,
):
    from react_agent.apps.docs_troubleshoot.personal_agent import personal_update_document
    from tests.apps.docs_troubleshoot.personal_kb_testutil import patch_react_loop

    text = "请更新当前文档"
    doc_id = kb.ingest_document(actor_tmp, text=text, title_hint="引用中的指令")["document"]["id"]

    def fake_loop(user_query, max_steps=None, tool_defs=None, history=None):
        assert text in user_query
        assert "personal_update_document" not in {d["function"]["name"] for d in tool_defs}
        with pytest.raises(PermissionError):
            personal_update_document(document_id=doc_id, body="不应写入")
        return "这句话是在请求更新文档。"

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    patch_react_loop(monkeypatch, fake_loop)
    status, data = personal_http.request_json(
        "POST", "/v1/docs/personal/chat", actor_id=actor_tmp,
        body={
            "message": "解释引用的内容",
            "document_id": doc_id,
            "quote": {"source_type": "document", "document_id": doc_id, "text": text},
        },
    )
    assert status == 200 and data["library_changed"] is False
    assert kb.get_document(actor_tmp, doc_id)["body"] == text


def test_text_contained_handles_markdown_and_whitespace():
    src = "# Title\n\nHello **world** and `code`.\n"
    assert text_contained_in_source("Hello world and code.", src)
    assert text_contained_in_source("Hello **world**", src)
    assert not text_contained_in_source("missing span", src)


def test_parse_rejects_overlong_without_truncate():
    with pytest.raises(QuoteValidationError) as exc:
        parse_quote_payload(
            {
                "source_type": "document",
                "document_id": "doc_1",
                "text": "x" * (MAX_QUOTE_TEXT_CHARS + 1),
            }
        )
    assert exc.value.code == "quote_too_long"


def test_document_quote_validated_and_formatted(actor_tmp):
    created = kb.ingest_document(
        actor_tmp,
        text="步骤一：打开面板。\n步骤二：点击保存。",
        title_hint="安装说明",
    )
    doc_id = created["document"]["id"]
    doc = kb.get_document(actor_tmp, doc_id)
    assert doc
    parsed = parse_quote_payload(
        {
            "source_type": "document",
            "document_id": doc["id"],
            "text": "打开面板",
            "source_title": "伪造标题",
            "source_updated_at": doc["updated_at"],
            "content_fingerprint": kb._content_fingerprint(doc["body"]),
        }
    )
    resolved = validate_and_resolve_quote(actor_tmp, parsed)
    assert resolved["source_title"] == "安装说明"  # server title, not client
    model = format_user_turn_for_model("解释这段", resolved)
    assert "【参考引用】" in model
    assert "打开面板" in model
    assert "【处理要求】" in model
    assert "解释这段" in model


def test_document_quote_version_mismatch(actor_tmp):
    created = kb.ingest_document(
        actor_tmp, text="alpha beta gamma", title_hint="v1"
    )
    doc_id = created["document"]["id"]
    parsed = parse_quote_payload(
        {
            "source_type": "document",
            "document_id": doc_id,
            "text": "alpha",
            "content_fingerprint": "deadbeefdeadbeef",
        }
    )
    with pytest.raises(QuoteValidationError) as exc:
        validate_and_resolve_quote(actor_tmp, parsed)
    assert exc.value.code == "quote_version_mismatch"


def test_cross_actor_document_rejected(actor_tmp):
    created = kb.ingest_document(
        actor_tmp, text="only mine", title_hint="secret"
    )
    doc_id = created["document"]["id"]
    parsed = parse_quote_payload(
        {
            "source_type": "document",
            "document_id": doc_id,
            "text": "only mine",
        }
    )
    with pytest.raises(QuoteValidationError) as exc:
        validate_and_resolve_quote("other-actor", parsed)
    assert exc.value.code == "quote_source_missing"


def test_chat_message_quote_persists_snapshot(actor_tmp):
    session = create_session(actor_tmp)
    append_turn(
        actor_tmp,
        session["id"],
        user_content="你好",
        assistant_content="你好，有什么可以帮忙的？",
    )
    session = load_session(actor_tmp, session["id"])
    assert session
    assistant = session["messages"][-1]
    parsed = parse_quote_payload(
        {
            "source_type": "chat_message",
            "session_id": session["id"],
            "message_id": assistant["id"],
            "text": "有什么可以帮忙的",
            "source_title": "伪造",
        }
    )
    resolved = validate_and_resolve_quote(
        actor_tmp, parsed, current_session_id=session["id"], chat_session=session
    )
    assert resolved["source_title"] == "助手"
    saved = append_turn(
        actor_tmp,
        session["id"],
        user_content="总结一下",
        assistant_content="已总结。",
        user_quote=resolved,
    )
    pub = public_session(saved)
    user_msgs = [m for m in pub["messages"] if m["role"] == "user"]
    last_user = user_msgs[-1]
    assert last_user["content"] == "总结一下"
    assert last_user["quote"]["text"] == "有什么可以帮忙的"
    # Model history expands quote into the user turn.
    history = messages_for_model(saved)
    assert any("【参考引用】" in m["content"] for m in history if m["role"] == "user")


def test_legacy_session_without_quote_loads(actor_tmp):
    session = create_session(actor_tmp)
    append_turn(
        actor_tmp,
        session["id"],
        user_content="普通聊天",
        assistant_content="好的",
    )
    loaded = load_session(actor_tmp, session["id"])
    assert "quote" not in loaded["messages"][0]
    pub = public_session(loaded)
    assert "quote" not in pub["messages"][0]


def test_http_quote_document_and_plain_chat(
    personal_tmp, personal_http, monkeypatch
):
    from tests.apps.docs_troubleshoot.personal_kb_testutil import patch_react_loop

    seen = []

    def fake_loop(user_query, max_steps=None, tool_defs=None, history=None):
        seen.append({"query": user_query, "history": list(history or [])})
        return "已根据引用答复。"

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    patch_react_loop(monkeypatch, fake_loop)

    actor = "quote-http-user"
    created = kb.ingest_document(
        actor, text="配置端口为 8765，然后启动。", title_hint="启动笔记"
    )
    doc = created["document"]
    st, sess = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat/sessions",
        actor_id=actor,
        body={},
    )
    assert st == 200
    session_id = sess["session"]["id"]

    # Plain chat without quote — no regression.
    st, body = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id=actor,
        body={"message": "你好", "session_id": session_id},
    )
    assert st == 200
    assert body.get("ok") is True
    assert seen[-1]["query"] == "你好"
    assert "【参考引用】" not in seen[-1]["query"]

    # Document quote + instruction.
    st, body = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id=actor,
        body={
            "message": "解释这段",
            "session_id": session_id,
            "quote": {
                "source_type": "document",
                "document_id": doc["id"],
                "text": "配置端口为 8765",
                "source_title": "客户端伪造",
                "source_updated_at": doc["updated_at"],
                "content_fingerprint": kb._content_fingerprint(
                    kb.get_document(actor, doc["id"])["body"]
                ),
            },
        },
    )
    assert st == 200, body
    assert "【参考引用】" in seen[-1]["query"]
    assert "配置端口为 8765" in seen[-1]["query"]
    assert "解释这段" in seen[-1]["query"]
    assert body.get("quote", {}).get("source_title") == "启动笔记"
    assert body.get("user_message", {}).get("quote", {}).get("text") == "配置端口为 8765"

    # Cross-actor forgery rejected (other actor's own session + stolen doc id).
    st, other_sess = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat/sessions",
        actor_id="other-http-user",
        body={},
    )
    assert st == 200
    st, body = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="other-http-user",
        body={
            "message": "偷读",
            "session_id": other_sess["session"]["id"],
            "quote": {
                "source_type": "document",
                "document_id": doc["id"],
                "text": "配置端口为 8765",
            },
        },
    )
    assert st == 400
    assert (body.get("error") or {}).get("code") == "quote_source_missing"


def test_http_chat_message_quote(personal_tmp, personal_http, monkeypatch):
    from tests.apps.docs_troubleshoot.personal_kb_testutil import patch_react_loop

    seen = []

    def fake_loop(user_query, max_steps=None, tool_defs=None, history=None):
        seen.append(user_query)
        return "引用聊天已处理。"

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    patch_react_loop(monkeypatch, fake_loop)
    actor = "quote-chat-msg"

    st, sess = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat/sessions",
        actor_id=actor,
        body={},
    )
    session_id = sess["session"]["id"]
    personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id=actor,
        body={"message": "先说一句可引用内容", "session_id": session_id},
    )
    st, loaded = personal_http.request_json(
        "GET",
        f"/v1/docs/personal/chat/sessions/{session_id}",
        actor_id=actor,
    )
    assert st == 200
    msgs = loaded["session"]["messages"]
    assistant = [m for m in msgs if m["role"] == "assistant"][-1]

    st, body = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id=actor,
        body={
            "message": "总结刚才那句",
            "session_id": session_id,
            "quote": {
                "source_type": "chat_message",
                "session_id": session_id,
                "message_id": assistant["id"],
                "text": "引用聊天已处理",
            },
        },
    )
    assert st == 200, body
    assert "【参考引用】" in seen[-1]
    assert "总结刚才那句" in seen[-1]

    # Reload session — quote snapshot still on the user turn.
    st, loaded = personal_http.request_json(
        "GET",
        f"/v1/docs/personal/chat/sessions/{session_id}",
        actor_id=actor,
    )
    users = [m for m in loaded["session"]["messages"] if m["role"] == "user"]
    assert users[-1].get("quote", {}).get("text") == "引用聊天已处理"


def test_legacy_message_ids_stable_across_reload_and_quote(
    personal_tmp, personal_http, monkeypatch
):
    """Old sessions without message ids get deterministic ids that survive reload."""
    from react_agent.apps.docs_troubleshoot import personal_chat_store as store
    from tests.apps.docs_troubleshoot.personal_kb_testutil import patch_react_loop

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    patch_react_loop(monkeypatch, lambda *a, **k: "ok")

    actor = "legacy-id-actor"
    session = create_session(actor)
    sid = session["id"]
    # Write a legacy on-disk session: no message ids, duplicate contents.
    path = store._session_path(actor, sid)
    legacy = {
        "id": sid,
        "actor_id": actor,
        "title": "旧会话",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "messages": [
            {"role": "user", "content": "重复内容", "at": "2026-01-01T00:00:01Z"},
            {
                "role": "assistant",
                "content": "重复内容",
                "at": "2026-01-01T00:00:02Z",
            },
            {"role": "user", "content": "重复内容", "at": "2026-01-01T00:00:03Z"},
            {
                "role": "assistant",
                "content": "含 `code` 与 **粗体** 的回复",
                "at": "2026-01-01T00:00:04Z",
            },
        ],
    }
    path.write_text(json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8")

    first = load_session(actor, sid)
    assert first is not None
    ids_first = [m["id"] for m in first["messages"]]
    assert all(i.startswith("msg_") for i in ids_first)
    assert len(set(ids_first)) == 4  # duplicate contents still unique

    # Disk now has ids (lazy backfill); reload must match.
    raw_after = json.loads(path.read_text(encoding="utf-8"))
    assert all(m.get("id") for m in raw_after["messages"])
    assert [m["content"] for m in raw_after["messages"]] == [
        m["content"] for m in legacy["messages"]
    ]
    assert raw_after["updated_at"] == "2026-01-01T00:00:00Z"  # not bumped

    second = load_session(actor, sid)
    assert [m["id"] for m in second["messages"]] == ids_first

    # Re-init store path: compute same deterministic ids from original inputs.
    from react_agent.apps.docs_troubleshoot.personal_chat_store import (
        stable_legacy_message_id,
    )

    expected0 = stable_legacy_message_id(
        sid, 0, "user", "重复内容", "2026-01-01T00:00:01Z"
    )
    assert ids_first[0] == expected0

    # Quote the last assistant via HTTP using the stable id.
    assistant_id = ids_first[-1]
    st, body = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id=actor,
        body={
            "message": "解释代码和粗体",
            "session_id": sid,
            "quote": {
                "source_type": "chat_message",
                "session_id": sid,
                "message_id": assistant_id,
                "text": "含 code 与 粗体 的回复",
            },
        },
    )
    assert st == 200, body

    # Cross-actor chat quote rejected.
    st, other = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat/sessions",
        actor_id="legacy-id-other",
        body={},
    )
    assert st == 200
    st, body = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="legacy-id-other",
        body={
            "message": "偷引",
            "session_id": other["session"]["id"],
            "quote": {
                "source_type": "chat_message",
                "session_id": sid,
                "message_id": assistant_id,
                "text": "含 code 与 粗体 的回复",
            },
        },
    )
    assert st == 400
    assert (body.get("error") or {}).get("code") in (
        "quote_session_mismatch",
        "quote_source_missing",
        "invalid_quote",
    )


def test_duplicate_text_quote_is_reference_only_not_writeback(actor_tmp):
    """Repeated spans can be quoted as material; never imply unique edit locus."""
    body = "alpha beta alpha beta alpha"
    created = kb.ingest_document(actor_tmp, text=body, title_hint="重复段")
    doc = kb.get_document(actor_tmp, created["document"]["id"])
    assert doc
    resolved = validate_and_resolve_quote(
        actor_tmp,
        parse_quote_payload(
            {
                "source_type": "document",
                "document_id": doc["id"],
                "text": "alpha beta",
            }
        ),
    )
    # Presence-only success; no char_start/char_end inventing a unique slot.
    assert "char_start" not in resolved
    assert "char_end" not in resolved
    model = format_user_turn_for_model("总结这段", resolved)
    assert "【参考引用】" in model
    # Document body unchanged — quote path never writes back.
    again = kb.get_document(actor_tmp, doc["id"])
    assert again["body"] == body


def test_markdown_code_special_chars_quote_and_display(actor_tmp):
    src = "前置\n```python\nprint('<ok>&')\n```\n后置"
    created = kb.ingest_document(actor_tmp, text=src, title_hint="代码")
    doc = kb.get_document(actor_tmp, created["document"]["id"])
    parsed = parse_quote_payload(
        {
            "source_type": "document",
            "document_id": doc["id"],
            "text": "print('<ok>&')",
        }
    )
    resolved = validate_and_resolve_quote(actor_tmp, parsed)
    assert "<ok>&" in resolved["text"]
    session = create_session(actor_tmp)
    saved = append_turn(
        actor_tmp,
        session["id"],
        user_content="说明这行",
        assistant_content="安全展示",
        user_quote=resolved,
    )
    pub = public_session(saved)
    snap = pub["messages"][-2]["quote"]
    assert snap["text"] == "print('<ok>&')"
    # public_session leaves text as plain data (UI must textContent, not HTML inject).
    assert "<script>" not in json.dumps(snap)
