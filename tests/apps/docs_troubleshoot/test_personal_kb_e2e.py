"""Mock-LLM HTTP end-to-end cases for personal KB (E3/E5/E8/E9/E10/E11/E13)."""
from __future__ import annotations

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from tests.apps.docs_troubleshoot.personal_kb_testutil import patch_react_loop


def test_folder_upload_preserves_same_named_files(personal_http):
    actor = "folder-upload"
    folder_route = "/v1/docs/personal/ingest/folder-file"
    docs_route = "/v1/docs/personal/documents"
    shared_text = "installation migrate deploy rollback database"

    def upload(path, *, filename="readme.md", text=shared_text, route=folder_route):
        return personal_http.request_json(
            "POST", route, actor_id=actor,
            body={
                "filename": filename,
                "content_base64": base64.b64encode(text.encode()).decode(),
                "source_relative_path": path,
            },
        )

    paths = ["项目/A/readme.md", "项目/B/readme.md"]
    status, first = upload(paths[0])
    assert status == 200 and first["merged"] is False
    for path, filename, text in [
        ("项目/../readme.md", "readme.md", shared_text),
        ("/项目/readme.md", "readme.md", shared_text),
        ("C:/项目/readme.md", "readme.md", shared_text),
        ("项目/readme.md", "other.md", shared_text),
        ("项目/file.png", "file.png", shared_text),
        ("项目/empty.md", "empty.md", " "),
    ]:
        status, rejected = upload(path, filename=filename, text=text)
        assert status == 400
        assert rejected["error"]["code"] in {"invalid_upload", "empty_body"}
    status, second = upload(paths[1])
    assert status == 200 and second["merged"] is False
    status, ordinary = upload(None, route="/v1/docs/personal/ingest")
    assert status == 200 and ordinary["merged"] is False

    ids = set()
    for path, response in zip(paths, (first, second)):
        doc = response["document"]
        ids.add(doc["id"])
        assert doc["filename"] == "readme.md"
        assert doc["source_relative_path"] == path
        status, detail = personal_http.request_json(
            "GET", f"{docs_route}/{doc['id']}", actor_id=actor
        )
        assert status == 200
        assert detail["document"]["source_relative_path"] == path
        assert detail["document"]["body"] == shared_text
        assert detail["document"]["revision"] == 1
        status, _ = personal_http.request_json(
            "GET", f"{docs_route}/{doc['id']}", actor_id="other-folder-upload"
        )
        assert status == 404
    assert len(ids) == 2
    status, listed = personal_http.request_json("GET", docs_route, actor_id=actor)
    assert status == 200
    assert {item["id"] for item in listed["documents"]} == ids | {ordinary["document"]["id"]}


def test_personal_kb_refusal_phrase_is_whole_answer_only():
    """Refuse detection must not fire when the phrase is only mentioned."""
    from react_agent.apps.docs_troubleshoot.personal_kb import is_personal_kb_refusal

    assert is_personal_kb_refusal("个人库中没有足够依据") is True
    assert is_personal_kb_refusal("个人库中没有足够依据。") is True
    assert is_personal_kb_refusal("  个人库中没有足够依据  ") is True
    assert (
        is_personal_kb_refusal(
            "我是个人知识库助手。证据不足时会回答「个人库中没有足够依据」。"
        )
        is False
    )
    assert is_personal_kb_refusal("个人库中没有足够依据，请先加入资料。") is False


def test_personal_kb_skips_repo_rag_index(monkeypatch, personal_tmp):
    """Personal KB react_loop must not call _ensure_rag_loaded."""
    from react_agent import react_loop as rl
    from react_agent.tools import set_request_app

    class _Scripted:
        model = "scripted"
        api_key = "x"
        provider_name = "scripted"

        def chat(self, messages, tool_defs=None, temperature=None,
                 max_tokens=None, max_retries=2, on_delta=None):
            content = "你好，我是个人知识库助手。"
            if on_delta:
                on_delta(content)
            return {"role": "assistant", "content": content}

    rag_calls = {"n": 0}

    def boom_rag():
        rag_calls["n"] += 1
        raise AssertionError("personal_kb must not load repo RAG")

    monkeypatch.setattr(rl, "_ensure_rag_loaded", boom_rag)
    monkeypatch.setattr(rl, "_active_llm", lambda: _Scripted())
    monkeypatch.setattr(rl, "start_trajectory", lambda *a, **k: None)
    monkeypatch.setattr(rl, "_finish_with_save", lambda *a, **k: None)
    monkeypatch.setattr(rl, "current_trajectory", lambda: None)
    monkeypatch.setenv("REACT_AGENT_LLM_STREAM", "1")

    set_request_app("personal_kb")
    try:
        out = rl.react_loop("你好", max_steps=2)
    finally:
        set_request_app("")
    assert "个人知识库" in out
    assert rag_calls["n"] == 0


def test_personal_kb_system_prompt_omits_final_answer_dogma(personal_tmp):
    """Personal KB system prompt must not include ReAct FINAL ANSWER rules."""
    from react_agent.apps import app_system_prompt
    from react_agent.tools import set_request_app

    set_request_app("personal_kb")
    try:
        prompt = app_system_prompt("你好") or ""
    finally:
        set_request_app("")
    assert "个人知识库" in prompt
    assert "FINAL ANSWER" not in prompt
    assert "THOUGHT" not in prompt
    assert "用 THOUGHT / ACTION / OBSERVATION / FINAL ANSWER 格式" not in prompt
    assert "运行时补充规则" not in prompt
    assert "直接作答" in prompt or "不要先调用" in prompt


def test_personal_kb_greeting_does_not_call_search_tools(monkeypatch, personal_tmp):
    """Greeting under personal_kb should answer without list/search tool calls."""
    from react_agent import react_loop as rl
    from react_agent.apps.docs_troubleshoot.personal_agent import TOOL_DEFINITIONS
    from react_agent.tools import set_request_app

    tool_calls_seen: list[str] = []
    captured: dict = {}

    class _Scripted:
        model = "scripted"
        api_key = "x"
        provider_name = "scripted"
        calls = 0

        def chat(self, messages, tool_defs=None, temperature=None,
                 max_tokens=None, max_retries=2, on_delta=None):
            self.calls += 1
            # Mimic a well-behaved greeting: text only, no tools.
            content = "你好，我是个人知识库助手，可以帮你整理文档。"
            if on_delta:
                on_delta(content)
            return {"role": "assistant", "content": content, "tool_calls": []}

    scripted = _Scripted()

    def boom_rag():
        raise AssertionError("should skip RAG")

    def capture_traj(query, model, system_prompt):
        captured["system"] = system_prompt

    monkeypatch.setattr(rl, "_ensure_rag_loaded", boom_rag)
    monkeypatch.setattr(rl, "_active_llm", lambda: scripted)
    monkeypatch.setattr(rl, "start_trajectory", capture_traj)
    monkeypatch.setattr(rl, "_finish_with_save", lambda *a, **k: None)
    monkeypatch.setattr(rl, "current_trajectory", lambda: None)

    real_execute = rl.execute_tool_call

    def tracking_execute(tc):
        tool_calls_seen.append(tc["function"]["name"])
        return real_execute(tc)

    monkeypatch.setattr(rl, "execute_tool_call", tracking_execute)
    monkeypatch.setenv("REACT_AGENT_LLM_STREAM", "1")

    set_request_app("personal_kb")
    try:
        out = rl.react_loop(
            "你是谁",
            max_steps=3,
            tool_defs=TOOL_DEFINITIONS,
        )
    finally:
        set_request_app("")

    assert "个人知识库" in out
    assert tool_calls_seen == []
    assert scripted.calls == 1
    system = captured.get("system") or ""
    assert "FINAL ANSWER" not in system
    assert "运行时补充规则" not in system


def test_personal_chat_session_model_thinking_applied(personal_tmp, personal_http, monkeypatch):
    """Session provider/model/thinking from the request bind the request LLM."""
    from react_agent.react_loop import _active_llm

    seen: list[dict] = []

    def fake_react_loop(user_query, max_steps=None, tool_defs=None, history=None):
        llm = _active_llm()
        seen.append(
            {
                "provider": getattr(llm, "provider_name", None),
                "model": getattr(llm, "model", None),
                "thinking": getattr(llm, "thinking", None),
            }
        )
        return "你好，会话模型已生效。"

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")

    class _Built:
        def __init__(self, provider=None):
            self.provider_name = provider
            self.model = "deepseek-flash"
            self.thinking = None
            self.api_key = "sk-test"

    monkeypatch.setattr("react_agent.llm.LLM", _Built)
    monkeypatch.setattr(
        "react_agent.llm.get_default_llm",
        lambda: _Built("deepseek"),
    )
    patch_react_loop(monkeypatch, fake_react_loop)

    status, body = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="session-model-user",
        body={
            "message": "你好",
            "provider": "deepseek",
            "model": "deepseek-v4-pro",
            "thinking": "max",
        },
    )
    assert status == 200
    assert body.get("ok") is True
    assert seen == [
        {
            "provider": "deepseek",
            "model": "deepseek-v4-pro",
            "thinking": "max",
        }
    ]
    runtime = body.get("runtime") or {}
    assert runtime.get("provider") == "deepseek"
    assert runtime.get("model") == "deepseek-v4-pro"
    # Accepted sent level is surfaced; mock loop has no reasoning_content.
    assert runtime.get("thinking_observed") is None
    assert runtime.get("thinking") == "max"
    assert runtime.get("thinking_requested") == "max"
    assert runtime.get("thinking_control") == "levels"
    assert [o["label"] for o in (runtime.get("thinking_options") or [])] == [
        "关",
        "低",
        "高",
        "最大",
    ]
    assert (runtime.get("thinking_options") or [])[3]["request"] == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "max",
    }
    assert "api_key" not in runtime
    available = runtime.get("available_models") or []
    assert [item["display_name"] for item in available if item["provider"] == "deepseek"] == [
        "DeepSeek-V4.1-Flash",
        "DeepSeek-V4-Pro",
    ]
    assert "deepseek-v4-flash" not in [item["model"] for item in available]
    assert available[0]["provider"] == "deepseek"

    bad_status, bad = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="session-model-user",
        body={"message": "你好", "provider": "missing-provider"},
    )
    assert bad_status == 400
    assert (bad.get("error") or {}).get("code") == "invalid_request"


def test_personal_chat_runtime_reports_fake_usage_and_reasoning(
    personal_tmp, personal_http, monkeypatch
):
    """Chat runtime separates turn spend from occupancy (no live API)."""

    def fake_react_loop(user_query, max_steps=None, tool_defs=None, history=None):
        return "用量与思考来自回包。"

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    patch_react_loop(monkeypatch, fake_react_loop)
    monkeypatch.setattr(
        "react_agent.llm.snapshot_llm_turn_metrics",
        lambda: {
            "usage": {
                "prompt_tokens": 321,
                "completion_tokens": 29,
                "total_tokens": 350,
            },
            "usage_turn": {
                "prompt_tokens": 321,
                "completion_tokens": 29,
                "total_tokens": 350,
            },
            "usage_last_main": {
                "prompt_tokens": 210,
                "at": "2026-01-01T00:00:00Z",
                "step": 3,
                "purpose": "main",
            },
            "context_compression": {
                "occurred": False,
                "strategy": "truncate",
                "estimated_before": 200,
                "estimated_after": 200,
                "messages_removed": 0,
                "approximate": True,
            },
            "thinking_observed": True,
        },
    )

    status, body = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="usage-user",
        body={"message": "你好"},
    )
    assert status == 200
    runtime = body.get("runtime") or {}
    assert runtime.get("usage") == {
        "prompt_tokens": 321,
        "completion_tokens": 29,
        "total_tokens": 350,
    }
    assert runtime.get("usage_turn", {}).get("total_tokens") == 350
    assert runtime.get("usage_last_main", {}).get("prompt_tokens") == 210
    assert runtime.get("context_input_last") == 210
    # Occupancy is estimate / last-main — never turn total 350 as exact %.
    assert runtime.get("context_tokens_used") != 350 or runtime.get(
        "context_tokens_approximate"
    ) is True
    assert runtime.get("context_input_approximate") is True
    assert isinstance(runtime.get("context_input_estimated"), int)
    assert runtime.get("thinking_observed") is True
    # Default DeepSeek catalog level may be reported; never invent from the chain.
    assert runtime.get("thinking") in (None, "disabled")
    assert runtime.get("thinking") != "high"
    # Legacy context_window is workspace budget alias — not a forged model window.
    assert runtime.get("model_context_window") is None or isinstance(
        runtime.get("model_context_window"), int
    )
    assert runtime.get("workspace_input_budget") is None or isinstance(
        runtime.get("workspace_input_budget"), int
    )
    assert runtime.get("context_window") in (None, 48000) or isinstance(
        runtime.get("context_window"), int
    )
    assert "api_key" not in runtime


def test_e3_greeting_does_not_mutate_library(personal_tmp, personal_http, monkeypatch):
    """E3: 你好/你是谁 returns greeting only; library stays empty."""
    from react_agent.apps.docs_troubleshoot.personal_kb import list_documents

    calls: list[dict] = []

    def fake_react_loop(user_query, max_steps=None, tool_defs=None, history=None):
        calls.append(
            {
                "user_query": user_query,
                "history": list(history or []),
                "tools_called": False,
            }
        )
        # Deliberately do not call ingest/save tools.
        if "谁" in user_query:
            return "我是个人知识库助手，可以帮你整理文档。"
        return "你好，有什么可以帮忙的？"

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    patch_react_loop(monkeypatch, fake_react_loop)

    for message in ("你好", "你是谁"):
        status, body = personal_http.request_json(
            "POST",
            "/v1/docs/personal/chat",
            actor_id="e3-user",
            body={"message": message, "history": []},
        )
        assert status == 200
        assert body.get("ok") is True
        assert body.get("library_changed") is False
        assert body.get("document_change") is None
        assert "个人知识库" in (body.get("answer") or body.get("reply") or "") or (
            "你好" in (body.get("answer") or "")
        )

    assert list_documents("e3-user") == []
    assert len(calls) == 2
    assert all(c["tools_called"] is False for c in calls)


def test_e5_same_url_upsert_merges_via_chat(personal_tmp, personal_http, monkeypatch):
    """E5: two chat turns upserting the same https URL merge to one document id."""
    from react_agent.apps.docs_troubleshoot.personal_agent import (
        personal_upsert_document,
    )
    from react_agent.apps.docs_troubleshoot.personal_kb import list_documents

    url = "https://docs.example.com/notes/e5-rate-limit"
    turn = {"n": 0}
    ids: list[str] = []

    def fake_react_loop(user_query, max_steps=None, tool_defs=None, history=None):
        _ = user_query, max_steps, tool_defs, history
        turn["n"] += 1
        text = (
            f"第{turn['n']}次入库正文：429 时尊重 Retry-After，并记录冷却窗口。"
            if turn["n"] == 1
            else f"第{turn['n']}次合并正文：补充幂等键与重复请求处理说明。"
        )
        out = json.loads(
            personal_upsert_document(
                url=url,
                text=text,
                requirement="摘要适合复习",
            )
        )
        assert out["ok"] is True
        ids.append(out["document"]["id"])
        return "已写入个人库" if turn["n"] == 1 else "已合并更新"

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    patch_react_loop(monkeypatch, fake_react_loop)

    status1, body1 = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="e5-user",
        body={"message": f"加入链接 {url}", "history": []},
    )
    status2, body2 = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="e5-user",
        body={"message": f"再加入同一链接 {url}", "history": []},
    )
    assert status1 == 200 and status2 == 200
    assert body1.get("library_changed") is True
    assert body2.get("library_changed") is True
    change1 = body1.get("document_change") or {}
    change2 = body2.get("document_change") or {}
    assert change1.get("document_id")
    assert change2.get("document_id") == change1["document_id"]
    assert change2.get("action") == "merged" or change2.get("merged") is True
    assert ids[0] == ids[1] == change1["document_id"]
    assert len(list_documents("e5-user")) == 1


def test_e8_multi_turn_save_uses_history_draft(
    personal_tmp, personal_http, monkeypatch
):
    """E8: round-2 save sees prior draft history and persists via structured change."""
    from react_agent.apps.docs_troubleshoot.personal_agent import (
        personal_save_generated_document,
    )
    from react_agent.apps.docs_troubleshoot.personal_kb import get_document

    draft = "草稿：1. 安装依赖 2. migrate 3. 启动服务"
    captured: list[dict] = []

    def fake_react_loop(user_query, max_steps=None, tool_defs=None, history=None):
        hist = list(history or [])
        captured.append({"user_query": user_query, "history": hist})
        if "保存" in user_query:
            assert hist, "second turn must receive prior history"
            assert all(m.get("content") != user_query for m in hist)
            prior_assistant = next(
                (m["content"] for m in hist if m.get("role") == "assistant"), ""
            )
            assert "草稿" in prior_assistant or "migrate" in prior_assistant
            out = json.loads(
                personal_save_generated_document(
                    title="E8会话草稿",
                    body=prior_assistant + "\n\n（用户确认保存）",
                    summary="多轮保存",
                )
            )
            assert out["ok"] is True
            return "已保存到个人库"
        return draft

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    patch_react_loop(monkeypatch, fake_react_loop)

    status1, body1 = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="e8-user",
        body={"message": "生成一篇安装步骤草稿", "history": []},
    )
    assert status1 == 200
    assert body1.get("library_changed") is False
    assert draft in (body1.get("answer") or "")

    history = [
        {"role": "user", "content": "生成一篇安装步骤草稿"},
        {"role": "assistant", "content": draft},
    ]
    status2, body2 = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="e8-user",
        body={
            "message": "保存到个人库",
            "history": history,
        },
    )
    assert status2 == 200
    assert body2.get("library_changed") is True
    change = body2.get("document_change") or {}
    doc_id = change.get("document_id")
    assert doc_id
    stored = get_document("e8-user", doc_id)
    assert stored is not None
    assert "migrate" in (stored.get("body") or "")

    assert captured[0]["history"] == []
    assert captured[0]["user_query"] == "生成一篇安装步骤草稿"
    assert captured[1]["user_query"] == "保存到个人库"
    assert len(captured[1]["history"]) == 2
    assert all(m["content"] != "保存到个人库" for m in captured[1]["history"])


def test_e9_update_open_document_via_chat(personal_tmp, personal_http, monkeypatch):
    """E9: chat with document_id updates that document; action is updated."""
    from react_agent.apps.docs_troubleshoot.personal_agent import (
        personal_update_document,
    )
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        get_document,
        ingest_document,
    )

    created = ingest_document(
        "e9-user",
        text="原文：安装依赖后执行 migrate，再启动服务。足够长以便入库。",
        requirement="摘要适合复习",
        resolve=False,
    )
    assert created["ok"] is True
    doc_id = created["document"]["id"]
    new_body = "改写后正文：安装 → migrate → 启动（E9已更新）。"

    def fake_react_loop(user_query, max_steps=None, tool_defs=None, history=None):
        _ = user_query, max_steps, tool_defs, history
        out = json.loads(
            personal_update_document(document_id=doc_id, body=new_body)
        )
        assert out["ok"] is True
        assert out["document"]["id"] == doc_id
        return "已按要求改写当前文档"

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    patch_react_loop(monkeypatch, fake_react_loop)

    status, body = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="e9-user",
        body={
            "message": "把这篇改短一点",
            "document_id": doc_id,
            "history": [],
        },
    )
    assert status == 200
    assert body.get("library_changed") is True
    change = body.get("document_change") or {}
    assert change.get("document_id") == doc_id
    assert change.get("action") == "updated"
    stored = get_document("e9-user", doc_id)
    assert stored is not None
    assert "E9已更新" in (stored.get("body") or "")


def test_e10_actor_b_cannot_see_actor_a_docs(personal_tmp, personal_http):
    """E10: after A has documents, B lists empty and cannot GET A's id."""
    status_in, ingested = personal_http.request_json(
        "POST",
        "/v1/docs/personal/ingest",
        actor_id="e10-alice",
        body={
            "text": "Alice 私有笔记：密钥轮换周期九十天，仅 Alice 可见。",
            "requirement": "摘要适合复习",
        },
    )
    assert status_in == 200
    assert ingested.get("ok") is True
    doc = ingested.get("document") or {}
    doc_id = doc.get("id")
    assert doc_id

    status_list, listed = personal_http.request_json(
        "GET",
        "/v1/docs/personal/documents",
        actor_id="e10-bob",
    )
    assert status_list == 200
    assert listed.get("document_count") == 0

    status_get, got = personal_http.request_json(
        "GET",
        f"/v1/docs/personal/documents/{doc_id}",
        actor_id="e10-bob",
    )
    assert status_get in (403, 404)
    assert not (got.get("document") or {}).get("id")


def test_e11_needs_llm_but_ingest_still_works(personal_tmp, personal_http, monkeypatch):
    """E11: LLM off → chat needs_llm; same actor can still ingest local text."""
    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "0")

    status_chat, chat = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="e11-user",
        body={"message": "你好"},
    )
    assert status_chat == 200
    assert chat.get("needs_llm") is True
    assert "未接入对话模型" in (chat.get("reply") or chat.get("answer") or "")
    runtime = chat.get("runtime") or {}
    assert runtime.get("llm_available") is False
    assert runtime.get("provider") in (None, "")
    assert runtime.get("model") in (None, "")
    assert "api_key" not in runtime

    status_in, ingested = personal_http.request_json(
        "POST",
        "/v1/docs/personal/ingest",
        actor_id="e11-user",
        body={
            "text": "本地文件路径替代：粘贴正文入库，幂等键 Idempotency-Key。",
            "filename": "note.txt",
            "requirement": "摘要适合复习",
        },
    )
    assert status_in == 200
    assert ingested.get("ok") is True

    status_list, listed = personal_http.request_json(
        "GET",
        "/v1/docs/personal/documents",
        actor_id="e11-user",
    )
    assert status_list == 200
    assert listed.get("document_count") == 1


def test_personal_chat_stream_keeps_personal_kb_scope(
    personal_tmp, personal_http, monkeypatch
):
    """Streaming personal chat runs with personal_kb tool scope (no real LLM)."""
    from react_agent.tools import active_tools_app, get_registry

    seen: dict = {}

    def fake_react_loop(user_query, max_steps=None, tool_defs=None, history=None):
        _ = user_query, max_steps, history
        seen["app"] = active_tools_app()
        names = set(get_registry())
        seen["has_personal"] = "personal_list_documents" in names
        seen["has_corpus"] = "search_docs" in names
        seen["tool_defs"] = [
            d.get("function", {}).get("name")
            for d in (tool_defs or [])
            if isinstance(d, dict)
        ]
        return (
            "我是个人知识库助手。"
            "提问取回证据不足时会明确回答「个人库中没有足够依据」。"
        )

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    patch_react_loop(monkeypatch, fake_react_loop)

    status, events, raw = personal_http.request_sse(
        "/v1/docs/personal/chat/stream",
        actor_id="stream-scope-user",
        body={"message": "你是谁", "history": []},
    )
    assert status == 200
    assert "event: done" in raw
    assert seen.get("app") == "personal_kb"
    assert seen.get("has_personal") is True
    assert seen.get("has_corpus") is False
    assert "personal_list_documents" in (seen.get("tool_defs") or [])

    result_events = [data for name, data in events if name == "result"]
    assert result_events
    result = result_events[-1].get("result") or {}
    assert result.get("refused") is False
    assert result.get("app") == "personal_kb"
    assert "个人库中没有足够依据" in (result.get("answer") or "")


def test_concurrent_personal_streams_keep_their_own_answer_events(personal_http, monkeypatch):
    from types import SimpleNamespace

    from react_agent import react_loop as rl

    first_in_model = Event()
    second_in_model = Event()
    first_finished = Event()
    patch_react_loop(monkeypatch, rl.react_loop)
    monkeypatch.setattr(rl, "_active_llm", lambda: SimpleNamespace(
        provider_name="scripted", api_key="stub", model="scripted",
    ))
    monkeypatch.setattr(rl, "start_trajectory", lambda *args, **kwargs: None)
    monkeypatch.setattr(rl, "_finish_with_save", lambda *args, **kwargs: None)
    monkeypatch.setattr(rl, "current_trajectory", lambda: None)
    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    monkeypatch.setenv("REACT_AGENT_LLM_STREAM", "1")

    def scripted_model(messages, *, on_delta, **kwargs):
        question = messages[-1]["content"]
        if question == "first request":
            first_in_model.set()
            assert second_in_model.wait(10)
            answer = "first answer"
        else:
            assert question == "second request"
            second_in_model.set()
            assert first_finished.wait(10)
            answer = "second answer"
        on_delta(answer)
        return {"role": "assistant", "content": answer}

    monkeypatch.setattr(rl, "call_llm", scripted_model)

    def receive(name, max_steps):
        try:
            return personal_http.request_sse(
                "/v1/docs/personal/chat/stream",
                actor_id=f"concurrent-stream-{name}",
                body={"message": f"{name} request", "max_steps": max_steps},
            )
        finally:
            if name == "first":
                first_finished.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(receive, "first", 3)
        assert first_in_model.wait(10)
        second = pool.submit(receive, "second", 8)
        results = [first.result(timeout=25), second.result(timeout=25)]

    for (status, events, _), name, max_steps in zip(results, ("first", "second"), (3, 8)):
        assert status == 200
        assert events[-1][0] == "done" and events[-1][1]["ok"] is True, events
        for kind, field in (("answer_delta", "delta"), ("answer", "answer")):
            frames = [data for event, data in events if event == kind]
            assert [(frame["step"], frame["max_steps"], frame[field]) for frame in frames] == [
                (1, max_steps, f"{name} answer")
            ]
        assert [data["result"]["answer"] for kind, data in events if kind == "result"] == [f"{name} answer"]


def test_personal_chat_marks_true_refusal_only(personal_tmp, personal_http, monkeypatch):
    """HTTP refused=true only when the whole answer is the refuse phrase."""
    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")

    def fake_react_loop(user_query, max_steps=None, tool_defs=None, history=None):
        _ = max_steps, tool_defs, history
        if "空库" in user_query:
            return "个人库中没有足够依据"
        return "可以自我介绍；证据不足时会说个人库中没有足够依据。"

    patch_react_loop(monkeypatch, fake_react_loop)

    status_ok, mention = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="refuse-user",
        body={"message": "你是谁"},
    )
    assert status_ok == 200
    assert mention.get("refused") is False

    status_refuse, refused = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="refuse-user",
        body={"message": "空库提问"},
    )
    assert status_refuse == 200
    assert refused.get("refused") is True
    assert refused.get("answer") == "个人库中没有足够依据"


def test_e14_tool_guard_thread_resolves_personal_tools(personal_tmp):
    """E14: real execute_tool_call under ToolGuard finds personal_kb tools.

    Reproduces the live failure mode where request-thread set_request_app was
    invisible inside the ToolGuard timeout worker (tool_not_found).
    """
    import json

    from react_agent.apps.docs_troubleshoot.personal_kb import (
        reset_actor_id,
        set_actor_id,
    )
    from react_agent.react_loop import execute_tool_call
    from react_agent.tools import set_request_app
    from tests.apps.docs_troubleshoot.personal_kb_testutil import (
        fresh_actor,
        wipe_actor_documents,
    )

    actor = fresh_actor("e14")
    wipe_actor_documents(actor)
    token = set_actor_id(actor)
    set_request_app("personal_kb")
    try:
        raw = execute_tool_call(
            {
                "function": {
                    "name": "personal_list_documents",
                    "arguments": "{}",
                }
            }
        )
        payload = json.loads(raw) if isinstance(raw, str) else raw
        assert payload.get("error_code") != "tool_not_found", payload
        assert "未知工具" not in json.dumps(payload, ensure_ascii=False)
        assert payload.get("ok") is True
        assert payload.get("actor_id") == actor
    finally:
        set_request_app("")
        reset_actor_id(token)


def test_e13_explicit_empty_history_after_clear(
    personal_tmp, personal_http, monkeypatch
):
    """E13: history=[] reaches mock empty; current message only in user_query."""
    captured: dict = {}

    def fake_react_loop(user_query, max_steps=None, tool_defs=None, history=None):
        captured["user_query"] = user_query
        captured["history"] = list(history or [])
        return "清空后的新开场回复"

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    patch_react_loop(monkeypatch, fake_react_loop)

    message = "清空之后再问一句"
    status, body = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id="e13-user",
        body={"message": message, "history": []},
    )
    assert status == 200
    assert captured.get("user_query") == message
    assert captured.get("history") == []
    assert all(
        (m.get("content") if isinstance(m, dict) else m) != message
        for m in (captured.get("history") or [])
    )
    assert body.get("library_changed") is False
