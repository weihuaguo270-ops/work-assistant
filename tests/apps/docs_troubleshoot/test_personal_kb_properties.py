"""Property-based invariants for the personal knowledge base (P1–P8)."""
from __future__ import annotations

import json
import uuid

from hypothesis import HealthCheck, given, settings, strategies as st

from tests.apps.docs_troubleshoot.personal_kb_testutil import (
    CORPUS_TOOL_NAMES,
    ILLEGAL_INGEST_URLS,
    REFUSE_PHRASE,
    assert_no_corpus_leak,
    body_text_st,
    fresh_actor,
    patch_react_loop,
    personal_kb_scripted_answer,
    wipe_actor_documents,
)

HYP_SETTINGS = settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)


@HYP_SETTINGS
@given(body=body_text_st)
def test_p1_actor_isolation(personal_tmp, body):
    """P1: documents belonging to A are invisible and immutable to B."""
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        get_document,
        ingest_document,
        list_documents,
        revise_document,
        search_personal,
    )

    actor_a = fresh_actor("a")
    actor_b = fresh_actor("b")
    wipe_actor_documents(actor_a)
    wipe_actor_documents(actor_b)

    created = ingest_document(
        actor_a,
        text=f"{body} 归属标记-{actor_a}",
        requirement="摘要适合复习",
        resolve=False,
    )
    assert created["ok"] is True
    doc_id = created["document"]["id"]

    assert any(d["id"] == doc_id for d in list_documents(actor_a))
    assert list_documents(actor_b) == []
    assert get_document(actor_b, doc_id) is None
    hit_b = search_personal(actor_b, body[:20] or "归属")
    assert not hit_b.get("ok") or not hit_b.get("results")

    revised = revise_document(actor_b, doc_id, requirement="试图改写他人文档")
    assert revised.get("ok") is False
    still = get_document(actor_a, doc_id)
    assert still is not None
    assert still["id"] == doc_id


@HYP_SETTINGS
@given(body1=body_text_st, body2=body_text_st, host=st.from_regex(r"[a-z]{4,10}", fullmatch=True))
def test_p2_same_url_merges(personal_tmp, body1, body2, host):
    """P2: re-ingesting the same public https URL keeps one id and merges."""
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        ingest_document,
        list_documents,
    )

    actor = fresh_actor("p2")
    wipe_actor_documents(actor)
    url = f"https://{host}.example.com/notes/{uuid.uuid4().hex}"

    first = ingest_document(
        actor,
        url=url,
        text=f"{body1} first-pass",
        requirement="摘要适合复习",
        resolve=False,
    )
    assert first["ok"] is True
    assert first.get("merged") is False
    doc_id = first["document"]["id"]

    second = ingest_document(
        actor,
        url=url,
        text=f"{body2} second-pass-merge-marker",
        requirement="摘要适合复习",
        resolve=False,
    )
    assert second["ok"] is True
    assert second.get("merged") is True
    assert second["document"]["id"] == doc_id
    assert len(list_documents(actor)) == 1


@HYP_SETTINGS
@given(bad_url=st.sampled_from(ILLEGAL_INGEST_URLS))
def test_p3_illegal_urls_rejected(personal_tmp, bad_url):
    """P3: file/non-http(s)/localhost/loopback/private URLs never create docs."""
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        ingest_document,
        list_documents,
    )

    actor = fresh_actor("p3")
    wipe_actor_documents(actor)
    before = len(list_documents(actor))
    out = ingest_document(actor, url=bad_url, resolve=False)
    assert out["ok"] is False
    assert out.get("error") == "invalid_url"
    assert len(list_documents(actor)) == before


@HYP_SETTINGS
@given(
    unrelated=st.sampled_from(
        [
            "差旅餐补上限八十元需保留发票。",
            "团建经费报销流程与发票粘贴说明。",
            "会议室预约与茶歇标准备忘。",
        ]
    ),
    question=st.sampled_from(
        [
            "缺少 Authorization 返回什么？",
            "HTTP 401 unauthorized 怎么排查？",
            "builtin corpus 里 401 错误码是什么？",
        ]
    ),
    mode=st.sampled_from(["empty", "unrelated"]),
)
def test_p4_no_corpus_fallback_scripted(personal_tmp, unrelated, question, mode):
    """P4: scripted personal search refuses without builtin corpus traces."""
    from react_agent.apps.docs_troubleshoot.personal_kb import ingest_document

    actor = fresh_actor("p4")
    wipe_actor_documents(actor)

    if mode == "unrelated":
        created = ingest_document(
            actor,
            text=unrelated,
            generator=lambda body, **kw: {
                "title": "无关文档",
                "summary": unrelated[:40],
                "keywords": ["差旅", "餐补", "发票", "团建"],
                "draft": True,
            },
            resolve=False,
        )
        assert created["ok"] is True

    out = personal_kb_scripted_answer(actor, question)
    assert REFUSE_PHRASE in (out.get("answer") or "")
    assert out.get("refused") is True
    assert_no_corpus_leak(out)


@HYP_SETTINGS
@given(
    message=st.one_of(
        st.just("你好"),
        st.just("你是谁"),
        st.builds(
            lambda prefix, core: f"{prefix}{core}",
            st.sampled_from(["", "请问", "嘿，"]),
            st.sampled_from(["你好", "你是谁", "你好啊", "你是谁呀"]),
        ),
    ),
)
def test_p5_no_model_no_fake_chat(personal_tmp, personal_http, monkeypatch, message):
    """P5: with LLM off, chat is needs_llm and never records a requirement."""
    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "0")
    status, body = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id=fresh_actor("p5"),
        body={"message": message},
    )
    assert status == 200
    assert body.get("needs_llm") is True
    reply = body.get("reply") or body.get("answer") or ""
    assert "已记住整理要求" not in reply
    assert "REACT_AGENT_SERVER_LLM" not in reply
    assert "REACT_AGENT_DATA_DIR" not in reply


@HYP_SETTINGS
@given(
    noise=st.lists(
        st.fixed_dictionaries(
            {
                "role": st.sampled_from(["system", "tool", "user", "assistant", ""]),
                "content": st.one_of(
                    st.just(""),
                    st.just("   "),
                    st.text(
                        alphabet=st.characters(whitelist_categories=("L", "N")),
                        min_size=1,
                        max_size=40,
                    ),
                    st.none(),
                ),
            }
        ),
        min_size=0,
        max_size=20,
    ),
    max_messages=st.integers(min_value=1, max_value=8),
    max_chars=st.integers(min_value=20, max_value=200),
)
def test_p6_normalize_chat_history(noise, max_messages, max_chars):
    """P6: history keeps non-empty user/assistant only and truncates oldest."""
    from react_agent.react_loop import normalize_chat_history

    cleaned = normalize_chat_history(
        noise, max_messages=max_messages, max_chars=max_chars
    )
    assert all(m["role"] in ("user", "assistant") for m in cleaned)
    assert all(str(m["content"]).strip() for m in cleaned)
    assert len(cleaned) <= max_messages
    total_chars = sum(len(m["content"]) for m in cleaned)
    # A single oversized newest message may exceed max_chars; otherwise the
    # kept suffix stays within the budget.
    if len(cleaned) > 1:
        assert total_chars <= max_chars
    elif len(cleaned) == 1 and total_chars > max_chars:
        assert len(cleaned[0]["content"]) == total_chars

    full = normalize_chat_history(noise, max_messages=10_000, max_chars=10_000_000)
    if cleaned:
        assert full[-len(cleaned) :] == cleaned
        assert cleaned[-1] == full[-1]
        by_count = full[-max_messages:] if max_messages else full
        if sum(len(m["content"]) for m in by_count) <= max_chars:
            assert cleaned == by_count


def test_p7_personal_tools_isolated(personal_tmp):
    """P7: personal_kb request scope exposes only personal tools, not corpus."""
    from react_agent.tools import get_registry, get_tool_definitions, set_request_app

    set_request_app("personal_kb")
    try:
        registry = get_registry()
        defs = get_tool_definitions()
        names = set(registry)
        def_names = {
            d.get("function", {}).get("name")
            for d in defs
            if isinstance(d, dict) and d.get("function")
        }
        assert names
        assert all(n.startswith("personal_") for n in names)
        assert CORPUS_TOOL_NAMES.isdisjoint(names)
        assert CORPUS_TOOL_NAMES.isdisjoint(def_names)
        assert "search_docs" not in names
        assert "lookup_api" not in names
    finally:
        set_request_app("")


@HYP_SETTINGS
@given(body=body_text_st)
def test_p8_save_generated_belongs_to_actor(personal_tmp, body):
    """P8: generated saves land only in A with kind=agent; B cannot see them."""
    from react_agent.apps.docs_troubleshoot.personal_agent import (
        personal_save_generated_document,
    )
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        get_document,
        list_documents,
        reset_actor_id,
        set_actor_id,
    )

    actor_a = fresh_actor("p8a")
    actor_b = fresh_actor("p8b")
    wipe_actor_documents(actor_a)
    wipe_actor_documents(actor_b)

    token = set_actor_id(actor_a)
    try:
        out = json.loads(
            personal_save_generated_document(
                title="P8草稿",
                body=f"{body} agent-generated-body",
                summary="P8摘要",
            )
        )
    finally:
        reset_actor_id(token)

    assert out["ok"] is True
    doc = out["document"]
    assert doc.get("kind") == "agent"
    doc_id = doc["id"]
    assert get_document(actor_a, doc_id) is not None
    assert get_document(actor_b, doc_id) is None
    assert list_documents(actor_b) == []


def test_p8_chat_reports_structured_library_change(
    personal_tmp, personal_http, monkeypatch
):
    """P8 (chat path): save via mock react_loop returns library_changed + id."""
    from react_agent.apps.docs_troubleshoot.personal_agent import (
        personal_save_generated_document,
    )
    from react_agent.apps.docs_troubleshoot.personal_kb import get_document

    actor_a = fresh_actor("p8c")
    actor_b = fresh_actor("p8d")
    wipe_actor_documents(actor_a)
    wipe_actor_documents(actor_b)

    def fake_react_loop(user_query, max_steps=None, tool_defs=None, history=None):
        _ = user_query, max_steps, tool_defs, history
        saved = json.loads(
            personal_save_generated_document(
                title="P8聊天入库",
                body="chat-save-body-long-enough-for-personal-library",
                summary="聊天保存",
            )
        )
        assert saved["ok"] is True
        return "已保存到个人库"

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    patch_react_loop(monkeypatch, fake_react_loop)
    status, chat = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id=actor_a,
        body={"message": "保存到个人库", "library_write": {"operation": "save_draft"}},
    )
    assert status == 200
    assert chat.get("library_changed") is True
    change = chat.get("document_change") or {}
    assert change.get("document_id")
    assert get_document(actor_a, change["document_id"]) is not None
    assert get_document(actor_b, change["document_id"]) is None
