from __future__ import annotations

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier

import pytest

from tests.apps.docs_troubleshoot.personal_kb_testutil import fresh_actor


def test_sqlite_document_revisions_reject_stale_base_and_restore(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb

    actor = fresh_actor("revision")
    created = kb.ingest_document(
        actor,
        text="原始版本正文足够长，用于隔离的 SQLite 修订测试。",
        resolve=False,
    )
    document_id = created["document"]["id"]
    first_view = kb.get_document(actor, document_id)
    stale_view = kb.get_document(actor, document_id)
    assert first_view["revision"] == 1

    saved = kb.save_document(
        actor,
        document_id,
        body="第二版本正文足够长，用于验证 Base 版本冲突。",
        expected_revision=first_view["revision"],
    )
    assert saved["ok"] is True
    assert saved["document"]["revision"] == 2

    stale = kb.save_document(
        actor,
        document_id,
        body="过期分支不能覆盖主版本。",
        expected_revision=stale_view["revision"],
    )
    assert stale["ok"] is False
    assert stale["error"] == "version_conflict"
    assert stale["current_revision"] == 2
    assert kb.get_document(actor, document_id)["body"].startswith("第二版本")

    restored = kb.restore_document_revision(
        actor,
        document_id,
        source_revision=1,
        expected_revision=2,
    )
    assert restored["ok"] is True
    assert restored["document"]["revision"] == 3
    assert restored["document"]["body"].startswith("原始版本")
    assert [item["revision"] for item in kb.list_document_revisions(actor, document_id)] == [3, 2, 1]


def test_legacy_json_is_imported_once_and_kept_as_source(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb

    actor = fresh_actor("jsonimport")
    actor_path = kb.actor_dir(actor)
    legacy_path = actor_path / "documents.json"
    legacy_document = {
        "id": "legacy-doc",
        "title": "旧资料",
        "summary": "旧摘要",
        "keywords": ["迁移"],
        "body": "保留完整的旧版 JSON 正文。",
        "tags": [],
        "url": "",
        "filename": "",
        "kind": "text",
        "draft": False,
    }
    legacy_path.write_text(
        json.dumps([legacy_document], ensure_ascii=False), encoding="utf-8"
    )
    original_json = legacy_path.read_bytes()

    imported = kb.get_document(actor, "legacy-doc")
    assert imported is not None
    assert imported["revision"] == 1
    assert imported["body"] == legacy_document["body"]
    assert legacy_path.read_bytes() == original_json

    changed = kb.save_document(
        actor,
        "legacy-doc",
        body="SQLite 中的新内容。",
        expected_revision=1,
    )
    assert changed["ok"] is True
    assert legacy_path.read_bytes() == original_json
    assert kb.get_document(actor, "legacy-doc")["body"] == "SQLite 中的新内容。"


def test_sqlite_document_rows_are_scoped_by_actor(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb

    actor_a = fresh_actor("sqlactor")
    actor_b = fresh_actor("sqlactor")
    created = kb.ingest_document(
        actor_a, text="这份资料只属于工号 A。", resolve=False
    )
    document_id = created["document"]["id"]

    assert kb.get_document(actor_b, document_id) is None
    assert kb.list_documents(actor_b) == []


def test_failed_legacy_import_can_be_retried(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb

    actor = fresh_actor("retryimport")
    legacy = kb.actor_dir(actor) / "documents.json"
    legacy.write_text('[{"id":"legacy-doc","body":"recoverable"}', encoding="utf-8")

    with pytest.raises(json.JSONDecodeError):
        kb.list_documents(actor)

    legacy.write_text('[{"id":"legacy-doc","body":"recoverable"}]', encoding="utf-8")
    assert kb.get_document(actor, "legacy-doc")["body"] == "recoverable"


def test_two_database_connections_cannot_commit_from_the_same_base(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb
    from react_agent.apps.docs_troubleshoot.personal_sqlite_store import (
        DocumentRevisionConflict,
        save_document,
    )

    actor = fresh_actor("concurrent")
    created = kb.ingest_document(
        actor, text="并发测试的初始文档内容。", resolve=False
    )
    document_id = created["document"]["id"]
    base_a = kb._load_documents(actor)
    base_b = deepcopy(base_a)
    base_a[0]["body"] = "来自并发分支 A 的修改。"
    base_b[0]["body"] = "来自并发分支 B 的修改。"
    barrier = Barrier(2)
    path = kb._personal_database_path()

    def commit(branch):
        barrier.wait()
        try:
            save_document(path, actor, branch[0])
            return "saved"
        except DocumentRevisionConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(commit, (base_a, base_b)))

    assert sorted(results) == ["conflict", "saved"]
    current = kb.get_document(actor, document_id)
    assert current["revision"] == 2
    assert current["body"] in {base_a[0]["body"], base_b[0]["body"]}


def test_concurrent_ingest_of_same_url_keeps_one_document(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb

    actor = fresh_actor("ingest")
    barrier = Barrier(2)

    def ingest(body):
        barrier.wait(timeout=10)
        return kb.ingest_document(actor, url="https://example.com/notes", text=body, resolve=False)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(ingest, ("first source body", "second source body"))

    assert first["ok"] and second["ok"]
    assert first["document"]["id"] == second["document"]["id"]
    assert len(kb.list_documents(actor)) == 1
    assert sorted([first["document"]["revision"], second["document"]["revision"]]) == [1, 2]


def test_agent_write_uses_focused_document_base_revision(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb
    from react_agent.apps.docs_troubleshoot.personal_agent import (
        bind_chat_write,
        personal_update_document,
        reset_chat_write,
    )

    actor = fresh_actor("agentbase")
    created = kb.ingest_document(
        actor, text="Agent 基准版本测试的初始正文。", resolve=False
    )
    document_id = created["document"]["id"]
    focused = kb.get_document(actor, document_id)
    actor_token = kb.set_actor_id(actor)
    focused_token = kb.set_focused_document(focused)
    write_token = bind_chat_write("update", document_id)
    try:
        outside = kb.save_document(
            actor,
            document_id,
            body="并发操作已经更新的内容。",
            expected_revision=focused["revision"],
        )
        assert outside["ok"] is True

        result = json.loads(
            personal_update_document(
                document_id=document_id,
                body="Agent 基于过期内容生成的修改。",
            )
        )
        assert result["ok"] is False
        assert result["error"] == "version_conflict"
        assert kb.get_document(actor, document_id)["body"] == "并发操作已经更新的内容。"
    finally:
        reset_chat_write(write_token)
        kb.reset_focused_document(focused_token)
        kb.reset_actor_id(actor_token)


def test_document_and_revision_roll_back_together(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb

    actor = fresh_actor("atomicrevision")
    created = kb.ingest_document(
        actor, text="事务测试的原始内容。", resolve=False
    )
    document_id = created["document"]["id"]
    database = kb._personal_database_path()
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            """CREATE TRIGGER reject_second_revision
               BEFORE INSERT ON personal_document_revisions
               WHEN NEW.revision = 2
               BEGIN SELECT RAISE(ABORT, 'simulated revision failure'); END"""
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(sqlite3.IntegrityError, match="simulated revision failure"):
        kb.save_document(
            actor,
            document_id,
            body="不应成为当前版本的内容。",
            expected_revision=1,
        )

    current = kb.get_document(actor, document_id)
    assert current["revision"] == 1
    assert current["body"] == "事务测试的原始内容。"
    assert [item["revision"] for item in kb.list_document_revisions(actor, document_id)] == [1]


def test_http_revision_conflict_history_and_restore(
    personal_http, personal_tmp
):
    actor = fresh_actor("httprevision")
    status, created = personal_http.request_json(
        "POST",
        "/v1/docs/personal/ingest",
        actor_id=actor,
        body={"text": "HTTP 历史版本测试的初始正文。"},
    )
    assert status == 200
    document_id = created["document"]["id"]

    status, initial = personal_http.request_json(
        "GET", f"/v1/docs/personal/documents/{document_id}", actor_id=actor
    )
    assert status == 200
    assert initial["document"]["revision"] == 1

    status, updated = personal_http.request_json(
        "POST",
        f"/v1/docs/personal/documents/{document_id}",
        actor_id=actor,
        body={"body": "HTTP 第二版正文。", "expected_revision": 1},
    )
    assert status == 200
    assert updated["document"]["revision"] == 2

    stale_status, stale = personal_http.request_json(
        "POST",
        f"/v1/docs/personal/documents/{document_id}",
        actor_id=actor,
        body={"body": "过期 HTTP 请求不能覆盖。", "expected_revision": 1},
    )
    assert stale_status == 409
    assert stale["error"]["code"] == "version_conflict"
    assert stale["error"]["current_revision"] == 2

    history_status, history = personal_http.request_json(
        "GET",
        f"/v1/docs/personal/documents/{document_id}/revisions",
        actor_id=actor,
    )
    assert history_status == 200
    assert [item["revision"] for item in history["revisions"]] == [2, 1]

    historical_status, historical = personal_http.request_json(
        "GET",
        f"/v1/docs/personal/documents/{document_id}?revision=1",
        actor_id=actor,
    )
    assert historical_status == 200
    assert historical["document"]["body"] == initial["document"]["body"]

    restore_status, restored = personal_http.request_json(
        "POST",
        f"/v1/docs/personal/documents/{document_id}/restore",
        actor_id=actor,
        body={"revision": 1, "expected_revision": 2},
    )
    assert restore_status == 200
    assert restored["document"]["revision"] == 3
    assert restored["document"]["body"] == initial["document"]["body"]

    document_url = f"/v1/docs/personal/documents/{document_id}"
    for caller, grant, expected_status, expected_code in (
        (actor, {}, 400, "invalid_request"),
        (fresh_actor("other"), {"base_revision": 3}, 404, "not_found"),
        (actor, {"base_revision": 2}, 409, "version_conflict"),
    ):
        status, rejected = personal_http.request_json(
            "POST", f"{document_url}/delete", actor_id=caller, body=grant,
        )
        assert (status, rejected["error"]["code"]) == (expected_status, expected_code)

    status, deleted = personal_http.request_json(
        "POST", f"{document_url}/delete", actor_id=actor, body={"base_revision": 3},
    )
    assert status == 200 and deleted["document_id"] == document_id
    for suffix in ("", "?revision=1", "/revisions"):
        assert personal_http.request_json("GET", document_url + suffix, actor_id=actor)[0] == 404
    assert personal_http.request_json("POST", f"{document_url}/delete", actor_id=actor,
                                     body={"base_revision": 3})[0] == 404
    status, library = personal_http.request_json("GET", "/v1/docs/personal/documents", actor_id=actor)
    assert status == 200 and library["documents"] == []


def test_fastapi_personal_revision_routes(personal_tmp):
    import httpx

    from react_agent.server.fastapi_app import create_app

    actor = fresh_actor("fastapirevision")

    async def run():
        transport = httpx.ASGITransport(app=create_app(initialize_runtime=False))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1"
        ) as client:
            headers = {"X-Actor-Id": actor}
            created = await client.post(
                "/v1/docs/personal/ingest",
                headers=headers,
                json={"text": "FastAPI 修订路径初始正文。"},
            )
            assert created.status_code == 200
            document_id = created.json()["document"]["id"]

            changed = await client.post(
                f"/v1/docs/personal/documents/{document_id}",
                headers=headers,
                json={"body": "FastAPI 修订路径新正文。", "expected_revision": 1},
            )
            assert changed.status_code == 200

            history = await client.get(
                f"/v1/docs/personal/documents/{document_id}/revisions",
                headers=headers,
            )
            assert history.status_code == 200
            assert [item["revision"] for item in history.json()["revisions"]] == [2, 1]

            deleted = await client.post(
                f"/v1/docs/personal/documents/{document_id}/delete",
                headers=headers,
                json={"base_revision": 2},
            )
            assert deleted.status_code == 200
            assert (await client.get(f"/v1/docs/personal/documents/{document_id}", headers=headers)).status_code == 404

    asyncio.run(run())
