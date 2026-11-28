"""Offline tests for per-actor personal chat sessions, prefs, and continue-chat."""
from __future__ import annotations

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.apps.docs_troubleshoot.personal_kb_testutil import fresh_actor, patch_react_loop


@pytest.mark.parametrize("failure", [None, "result", "history"])
def test_document_chat_retry_does_not_duplicate_write_or_history(personal_http, monkeypatch, failure):
    from react_agent.apps.docs_troubleshoot import personal_chat_store
    from react_agent.apps.docs_troubleshoot import personal_sqlite_store as sqlite_store
    from react_agent.apps.docs_troubleshoot.personal_agent import personal_update_document
    from react_agent.apps.docs_troubleshoot.personal_kb import get_document, ingest_document
    from react_agent.server import app as http_app
    from tests.apps.docs_troubleshoot.personal_kb_testutil import PersonalHttpServer

    actor = fresh_actor("retry")
    doc_id = ingest_document(actor, text="旧正文。", resolve=False)["document"]["id"]
    route = "/v1/docs/personal/chat"
    body = {
        "turn_id": uuid.uuid4().hex,
        "document_id": doc_id,
        "new_document_session": True,
        "message": "更新正文",
        "library_write": {"operation": "update", "document_id": doc_id, "base_revision": 1},
    }
    committed = threading.Event()
    release = threading.Event()
    calls = []

    def fake_loop(*args, **kwargs):
        calls.append(1)
        assert json.loads(personal_update_document(doc_id, body="新正文。"))["ok"]
        committed.set()
        assert release.wait(10)
        return "已修改。"

    patch_react_loop(monkeypatch, fake_loop)
    frame = http_app.sse_frame

    def drop_result(event, data, sequence=None):
        if event == "result":
            raise ConnectionResetError("response dropped after commit")
        return frame(event, data, sequence)

    monkeypatch.setattr(http_app, "sse_frame", drop_result)

    def fail_result_save(*args, **kwargs):
        raise sqlite_store.sqlite3.OperationalError("result unavailable")

    def fail_history_save(*args, **kwargs):
        raise OSError("history unavailable")

    with monkeypatch.context() as inject:
        if failure:
            inject.setattr(sqlite_store, "finish_chat_turn", fail_result_save)
        if failure == "history":
            inject.setattr(personal_chat_store, "save_session", fail_history_save)
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(personal_http.request_sse, route + "/stream", actor_id=actor, body=body)
            try:
                assert committed.wait(10)
                status, duplicate = personal_http.request_json("POST", route, actor_id=actor, body=body)
                assert status == 409 and duplicate["error"]["code"] == "turn_in_progress"
            finally:
                release.set()
            assert all(event != "result" for event, _ in first.result()[1])

    # A fresh server reads the same durable SQLite and JSON data.
    restarted = PersonalHttpServer()
    try:
        status, replay = restarted.request_json("POST", route, actor_id=actor, body=body)
        assert status == 200 and replay["replayed"] and replay["library_changed"]
        assert get_document(actor, doc_id)["revision"] == 2
        assert len(calls) == 1
        if failure == "history":
            assert replay["turn_status"] == "partial" and replay["history_saved"] is False
            assert replay["document_change"]["revision"] == 2
            assert replay["session_id"] is None
        else:
            assert replay["answer"] == "已修改。" and replay["history_saved"]
            status, session = restarted.request_json("GET", f"{route}/sessions/{replay['session_id']}", actor_id=actor)
            assert status == 200 and len(session["session"]["messages"]) == 2
        status, mismatch = restarted.request_json("POST", route, actor_id=actor, body={**body, "message": "别的请求"})
        assert status == 409 and mismatch["error"]["code"] == "turn_payload_mismatch"
        status, other = restarted.request_json("POST", route, actor_id=fresh_actor(), body=body)
        assert status == 404 and "answer" not in other
    finally:
        restarted.close()


def test_document_sessions_restore_in_scope_and_only_use_explicit_references(
    personal_http, monkeypatch
):
    from react_agent.apps.docs_troubleshoot import personal_agent as tools
    from react_agent.apps.docs_troubleshoot import personal_chat_store as store
    from react_agent.apps.docs_troubleshoot.personal_kb import get_document, ingest_document

    actor = fresh_actor("doc-scope")
    other = fresh_actor("other-scope")
    a = ingest_document(
        actor, text="可引用句。A 的未选正文。", title_hint="资料 A", resolve=False
    )["document"]["id"]
    b = ingest_document(actor, text="B 的正文。", resolve=False)["document"]["id"]
    legacy = store.create_session(actor)
    store.append_turn(actor, legacy["id"], user_content="旧工作区内容", assistant_content="旧回复")
    calls = []

    def fake_loop(message, max_steps=None, tool_defs=None, history=None):
        from react_agent.apps.docs_troubleshoot.personal_kb import current_focused_document

        target = current_focused_document()["id"]
        names = {item["function"]["name"] for item in tool_defs}
        assert json.loads(tools.personal_get_document(target))["ok"]
        with pytest.raises(PermissionError):
            tools.personal_get_document(a if target == b else b)
        with pytest.raises(PermissionError):
            tools.personal_search_documents("正文")
        calls.append((message, history, names))
        if "personal_update_document" in names:
            result = json.loads(tools.personal_update_document(target, body="B 更新后的正文。"))
            assert result["ok"]
        return "模型替身回复"

    patch_react_loop(monkeypatch, fake_loop)
    base = "/v1/docs/personal/chat"

    def request(method, path="", body=None, *, employee=actor):
        return personal_http.request_json(method, base + path, actor_id=employee, body=body)

    for doc in (a, b):
        status, workspace = request("GET", f"/workspace?document_id={doc}")
        assert status == 200
        assert workspace["session"] is None and workspace["sessions"] == []

    status, first_a = request("POST", body={
        "document_id": a, "new_document_session": True, "message": "A 独有的讨论",
    })
    assert status == 200
    assert request("GET", f"/workspace?document_id={b}")[1]["session"] is None
    status, first_b = request("POST", body={
        "document_id": b,
        "new_document_session": True,
        "message": "请更新当前文档",
        "history": [{"role": "user", "content": "旧工作区内容"}],
    })
    assert status == 200 and not first_b["library_changed"]
    assert first_b["session_id"] != first_a["session_id"]
    assert calls[-1][1:] == ([], {"personal_get_document"})
    assert "A 独有的讨论" not in calls[-1][0]

    for wrong_session in (first_a["session_id"], legacy["id"]):
        status, _ = request("POST", body={
            "document_id": b, "session_id": wrong_session, "message": "继续",
        })
        assert status == 409 and len(calls) == 2
    for grant in (
        {"operation": "update", "document_id": a, "base_revision": 1},
        {"operation": "update", "document_id": b, "base_revision": 2},
        {"operation": "ingest"},
    ):
        status, _ = request("POST", body={
            "document_id": b, "session_id": first_b["session_id"],
            "message": "继续", "library_write": grant,
        })
        assert status == 409 and len(calls) == 2
    status, cited = request("POST", body={
        "document_id": b,
        "session_id": first_b["session_id"],
        "message": "用引用更新 B",
        "quote": {"source_type": "document", "document_id": a, "text": "可引用句。"},
        "library_write": {"operation": "update", "document_id": b, "base_revision": 1},
    })
    assert status == 200 and cited["library_changed"]
    model_message, model_history, _ = calls[-1]
    assert "可引用句。" in model_message and "A 的未选正文。" not in model_message
    assert [turn["content"] for turn in model_history] == ["请更新当前文档", "模型替身回复"]
    assert get_document(actor, a)["revision"] == 1
    assert get_document(actor, b)["revision"] == 2

    for doc, session_id in ((a, first_a["session_id"]), (b, first_b["session_id"])):
        status, workspace = request("GET", f"/workspace?document_id={doc}")
        assert status == 200 and workspace["session"]["id"] == session_id
        assert [item["id"] for item in workspace["sessions"]] == [session_id]
    assert request("GET", "/workspace")[1]["session"]["id"] == legacy["id"]
    assert request("GET", f"/sessions/{first_a['session_id']}?document_id={b}")[0] == 404
    assert request("GET", f"/workspace?document_id={a}", employee=other)[0] == 404

    status, second_a = request("POST", body={
        "document_id": a, "new_document_session": True, "message": "A 的另一轮独立讨论",
    })
    assert status == 200 and calls[-1][1] == []
    assert request("GET", f"/workspace?document_id={a}")[1]["session"]["id"] == second_a["session_id"]
    request("GET", f"/sessions/{first_a['session_id']}?document_id={a}")
    workspace_a = request("GET", f"/workspace?document_id={a}")[1]
    assert workspace_a["session"]["id"] == first_a["session_id"]
    assert {item["id"] for item in workspace_a["sessions"]} == {
        first_a["session_id"], second_a["session_id"],
    }


def test_provider_failure_is_not_saved_as_a_successful_turn(personal_http, monkeypatch):
    from types import SimpleNamespace

    from react_agent import react_loop
    from react_agent.apps.docs_troubleshoot.personal_chat_store import create_session, load_session
    from react_agent.apps.docs_troubleshoot.personal_kb import ingest_document

    actor = fresh_actor("provider-failure")
    doc = ingest_document(actor, text="合成资料。", resolve=False)["document"]
    session = create_session(actor, document_id=doc["id"])
    original_loop = react_loop.react_loop
    patch_react_loop(monkeypatch, original_loop)
    monkeypatch.setattr(react_loop, "_active_llm", lambda: SimpleNamespace(
        provider_name="deepseek", model="deepseek-flash", api_key="test",
    ))
    monkeypatch.setattr(react_loop, "call_llm", lambda *args, **kwargs: {
        "role": "assistant", "content": "provider unavailable", "provider_error": True,
    })
    status, result = personal_http.request_json(
        "POST", "/v1/docs/personal/chat", actor_id=actor,
        body={"message": "读一下本文", "turn_id": uuid.uuid4().hex,
              "session_id": session["id"], "document_id": doc["id"]},
    )
    assert status == 500 and "模型请求失败" in result["error"]["message"]
    assert load_session(actor, session["id"])["messages"] == []


def test_late_first_turn_does_not_replace_newly_selected_session(personal_http, monkeypatch):
    from react_agent.apps.docs_troubleshoot.personal_chat_store import create_session
    from react_agent.apps.docs_troubleshoot.personal_kb import ingest_document

    actor = fresh_actor("late-turn")
    doc_id = ingest_document(actor, text="迟到回复回归的文档。", resolve=False)["document"]["id"]
    earlier = create_session(actor, document_id=doc_id)
    create_session(actor, document_id=doc_id)
    path = "/v1/docs/personal/chat"

    def fake_loop(message, max_steps=None, tool_defs=None, history=None):
        status, _ = personal_http.request_json(
            "GET", f"{path}/sessions/{earlier['id']}?document_id={doc_id}", actor_id=actor
        )
        assert status == 200
        return "迟到回复"

    patch_react_loop(monkeypatch, fake_loop)
    status, sent = personal_http.request_json(
        "POST", path, actor_id=actor,
        body={"document_id": doc_id, "new_document_session": True, "message": "初次提问"},
    )
    assert status == 200 and sent["history_saved"] is True
    status, workspace = personal_http.request_json(
        "GET", f"{path}/workspace?document_id={doc_id}", actor_id=actor
    )
    assert status == 200 and workspace["session"]["id"] == earlier["id"]
    assert sent["session_id"] in {session["id"] for session in workspace["sessions"]}


def test_agent_write_conflict_reports_current_revision_and_saves_turn(personal_http, monkeypatch):
    from react_agent.apps.docs_troubleshoot.personal_agent import personal_update_document
    from react_agent.apps.docs_troubleshoot.personal_kb import get_document, ingest_document, save_document

    actor = fresh_actor("agent-conflict")
    doc = ingest_document(actor, text="作为引用的句子。原始正文。", resolve=False)["document"]
    doc_id = doc["id"]

    def fake_loop(message, max_steps=None, tool_defs=None, history=None):
        assert save_document(actor, doc_id, body="其他操作提交的正文。", expected_revision=1)["ok"]
        assert not json.loads(personal_update_document(doc_id, body="Agent 的过期修改。"))["ok"]
        return "更新遇到版本冲突。"

    patch_react_loop(monkeypatch, fake_loop)
    status, events, _ = personal_http.request_sse(
        "/v1/docs/personal/chat/stream", actor_id=actor,
        body={
            "message": "根据这段引用更新文档",
            "document_id": doc_id,
            "new_document_session": True,
            "library_write": {"operation": "update", "document_id": doc_id, "base_revision": 1},
            "quote": {"source_type": "document", "document_id": doc_id, "text": "作为引用的句子。"},
        },
    )
    result = next(data["result"] for event, data in events if event == "result")
    assert status == 200 and result["history_saved"] and not result["library_changed"]
    assert result["tool_errors"][0]["error"] == "version_conflict"
    assert result["tool_errors"][0]["current_revision"] == 2
    assert result["user_message"]["quote"]["text"] == "作为引用的句子。"
    assert get_document(actor, doc_id)["body"] == "其他操作提交的正文。"


def test_chat_store_isolates_sessions_and_prefs(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_chat_store as store

    a = fresh_actor("a")
    b = fresh_actor("b")
    sa = store.create_session(a, title="A-talk")
    store.append_turn(a, sa["id"], user_content="你好A", assistant_content="答A")
    store.update_prefs(
        a,
        provider="deepseek",
        model="deepseek-flash",
        thinking="disabled",
        touch_provider=True,
        touch_model=True,
        touch_thinking=True,
    )

    sb = store.create_session(b, title="B-talk")
    store.append_turn(b, sb["id"], user_content="你好B", assistant_content="答B")
    store.update_prefs(
        b,
        provider="ollama",
        model="qwen2.5:7b",
        thinking=None,
        touch_provider=True,
        touch_model=True,
        touch_thinking=True,
    )

    assert store.load_session(a, sa["id"])["messages"][0]["content"] == "你好A"
    assert store.load_session(b, sa["id"]) is None
    assert store.load_prefs(a)["model"] == "deepseek-flash"
    assert store.load_prefs(b)["model"] == "qwen2.5:7b"
    assert all(item["id"] != sa["id"] for item in store.list_sessions(b))


def test_append_turn_keeps_full_history_beyond_model_window(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_chat_store as store
    from react_agent.react_loop import normalize_chat_history

    actor = fresh_actor("hist")
    session = store.create_session(actor)
    for i in range(20):
        store.append_turn(
            actor,
            session["id"],
            user_content=f"用户第{i}轮 " + ("内容" * 40),
            assistant_content=f"助手第{i}轮 " + ("回复" * 40),
        )
    full = store.load_session(actor, session["id"])
    assert len(full["messages"]) == 40
    # Model context is a trimmed *copy*; disk history must stay intact.
    trimmed = normalize_chat_history(store.messages_for_model(full))
    assert len(trimmed) < len(full["messages"])
    assert len(store.load_session(actor, session["id"])["messages"]) == 40


def test_resolve_stored_prefs_falls_back_with_warning():
    from react_agent.apps.docs_troubleshoot.personal_chat_store import resolve_stored_prefs

    catalog = [
        {
            "provider": "deepseek",
            "model": "deepseek-flash",
            "display_name": "DeepSeek-V4.1-Flash",
            "thinking_control": "levels",
            "thinking_modes": ["disabled", "low", "high", "max"],
        }
    ]
    resolved = resolve_stored_prefs(
        {"provider": "deepseek", "model": "retired-model", "thinking": "low"},
        catalog,
    )
    assert resolved["model_fallback"] is True
    assert resolved["model"] == "deepseek-flash"
    assert "不可用" in (resolved["warning"] or "")
    assert resolved["thinking"] == "low"


def test_workspace_restores_last_session_and_prefs(
    personal_http, personal_tmp, monkeypatch
):
    from react_agent.apps.docs_troubleshoot import personal_chat_store as store

    patch_react_loop(monkeypatch, lambda *a, **k: "unused")
    actor = fresh_actor("ws")
    http = personal_http
    session = store.create_session(actor)
    store.append_turn(
        actor, session["id"], user_content="记住这件事", assistant_content="已记下"
    )
    store.update_prefs(
        actor,
        provider="deepseek",
        model="deepseek-flash",
        thinking="disabled",
        last_session_id=session["id"],
        touch_provider=True,
        touch_model=True,
        touch_thinking=True,
        touch_last_session=True,
    )

    status, payload = http.request_json(
        "GET", "/v1/docs/personal/chat/workspace", actor_id=actor
    )
    assert status == 200
    assert payload["ok"] is True
    assert payload["session"]["id"] == session["id"]
    assert payload["session"]["messages"][0]["content"] == "记住这件事"
    assert payload["prefs"]["model"] == "deepseek-flash"
    assert payload["prefs"]["thinking"] == "disabled"


def test_new_session_and_actor_isolation_over_http(
    personal_http, personal_tmp, monkeypatch
):
    patch_react_loop(monkeypatch, lambda *a, **k: "unused")
    http = personal_http
    a = fresh_actor("isoA")
    b = fresh_actor("isoB")

    st, created = http.request_json(
        "POST", "/v1/docs/personal/chat/sessions", actor_id=a, body={}
    )
    assert st == 200
    sid = created["session"]["id"]

    http.request_json(
        "POST",
        "/v1/docs/personal/chat/prefs",
        actor_id=a,
        body={"provider": "deepseek", "model": "deepseek-flash", "thinking": "high"},
    )

    st_b, ws_b = http.request_json(
        "GET", "/v1/docs/personal/chat/workspace", actor_id=b
    )
    assert st_b == 200
    assert ws_b["session"]["id"] != sid
    assert (ws_b["prefs"].get("thinking") or None) != "high"
    assert all(item["id"] != sid for item in ws_b["sessions"])

    st_get, _missing = http.request_json(
        "GET",
        f"/v1/docs/personal/chat/sessions/{sid}",
        actor_id=b,
    )
    assert st_get == 404


def test_continue_chat_loads_server_history_not_client_array(
    personal_http, personal_tmp, monkeypatch
):
    """With session_id, react_loop must see server-stored prior turns."""
    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    http = personal_http
    actor = fresh_actor("cont")

    st, created = http.request_json(
        "POST", "/v1/docs/personal/chat/sessions", actor_id=actor, body={}
    )
    assert st == 200
    sid = created["session"]["id"]

    captured = {}

    def fake_loop(message, max_steps=None, tool_defs=None, history=None):
        captured["message"] = message
        captured["history"] = list(history or [])
        return "第二轮回复"

    patch_react_loop(monkeypatch, fake_loop)
    from react_agent.apps.docs_troubleshoot import personal_chat_store as store

    store.append_turn(
        actor,
        sid,
        user_content="第一轮问题",
        assistant_content="第一轮回答",
    )

    # Client deliberately sends empty/wrong history — server must ignore it.
    status, payload = http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id=actor,
        body={
            "message": "接着说",
            "session_id": sid,
            "history": [],
        },
    )

    assert status == 200
    assert payload["ok"] is True
    assert payload["answer"] == "第二轮回复"
    assert captured["message"] == "接着说"
    assert len(captured["history"]) == 2
    assert captured["history"][0]["content"] == "第一轮问题"
    assert captured["history"][1]["content"] == "第一轮回答"

    # Full transcript retained on disk after the new turn.
    loaded = store.load_session(actor, sid)
    assert len(loaded["messages"]) == 4
    assert loaded["messages"][-1]["content"] == "第二轮回复"


@pytest.mark.parametrize("failure", ["model", "history"])
def test_successful_document_write_is_reported_when_turn_partly_fails(
    personal_http, personal_tmp, monkeypatch, failure
):
    from react_agent.apps.docs_troubleshoot import personal_chat_store
    from react_agent.apps.docs_troubleshoot.personal_agent import personal_update_document
    from react_agent.apps.docs_troubleshoot.personal_chat_store import (
        create_session,
        load_session,
    )
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        get_document,
        ingest_document,
    )

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    actor = fresh_actor("partial-write")
    created = ingest_document(
        actor,
        text="原始正文：工作区文档用于隔离验证和恢复测试。",
        resolve=False,
    )
    document_id = created["document"]["id"]
    session = create_session(actor, document_id=document_id)
    updated_body = "更新正文：工作区文档已完成修改。"

    def fake_loop(message, max_steps=None, tool_defs=None, history=None):
        result = json.loads(
            personal_update_document(document_id=document_id, body=updated_body)
        )
        assert result["ok"] is True
        if failure == "model":
            raise RuntimeError("model failed after tool write")
        return "文档已保存。"

    if failure == "history":
        def unavailable(*args, **kwargs):
            raise OSError("history write unavailable")

        monkeypatch.setattr(personal_chat_store, "save_session", unavailable)

    patch_react_loop(monkeypatch, fake_loop)
    status, events, raw = personal_http.request_sse(
        "/v1/docs/personal/chat/stream",
        actor_id=actor,
        body={
            "message": "请更新当前文档",
            "document_id": document_id,
            "session_id": session["id"],
            "library_write": {"operation": "update", "document_id": document_id, "base_revision": 1},
        },
    )
    assert "event: done" in raw
    result_events = [data for event, data in events if event == "result"]
    assert result_events
    payload = result_events[-1]["result"]

    assert status == 200
    assert payload["turn_status"] == "partial"
    assert payload["library_changed"] is True
    assert payload["document_change"]["document_id"] == document_id
    assert "已保存" in payload["answer"]
    assert get_document(actor, document_id)["body"] == updated_body
    stored_session = load_session(actor, session["id"])
    assert payload["history_saved"] is (failure == "model")
    if failure == "model":
        assert stored_session["messages"][-2]["content"] == "请更新当前文档"
        assert stored_session["messages"][-1]["content"] == payload["answer"]
    else:
        assert stored_session["messages"] == []
        assert payload["user_message"] is None and payload["assistant_message"] is None


def test_workspace_model_fallback_when_saved_unavailable(
    personal_http, personal_tmp, monkeypatch
):
    from react_agent.apps.docs_troubleshoot import personal_chat_store as store

    patch_react_loop(monkeypatch, lambda *a, **k: "unused")
    actor = fresh_actor("fb")
    store.save_prefs(
        actor,
        {
            "provider": "deepseek",
            "model": "totally-gone-model",
            "thinking": None,
            "last_session_id": None,
        },
    )

    status, payload = personal_http.request_json(
        "GET", "/v1/docs/personal/chat/workspace", actor_id=actor
    )
    assert status == 200
    assert payload["model_fallback"] is True
    assert "不可用" in (payload.get("prefs_warning") or "")
    assert payload["prefs"]["model"] == "deepseek-flash"
    # Persisted so refresh does not keep pointing at the dead model.
    assert store.load_prefs(actor)["model"] == "deepseek-flash"


def test_chat_falls_back_when_concrete_model_unavailable(
    personal_http, personal_tmp, monkeypatch
):
    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")

    def fake_loop(message, max_steps=None, tool_defs=None, history=None):
        return "回退后仍可聊"

    patch_react_loop(monkeypatch, fake_loop)
    actor = fresh_actor("chatfb")
    st, created = personal_http.request_json(
        "POST", "/v1/docs/personal/chat/sessions", actor_id=actor, body={}
    )
    assert st == 200
    sid = created["session"]["id"]

    status, payload = personal_http.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id=actor,
        body={
            "message": "你好",
            "session_id": sid,
            "provider": "deepseek",
            "model": "totally-gone-model",
        },
    )
    assert status == 200
    assert payload.get("ok") is True
    assert payload.get("model_fallback") is True
    assert "不可用" in (payload.get("prefs_warning") or "")
    assert payload.get("answer") == "回退后仍可聊"
