"""Offline tests for personal KB tags + unified document search."""
from __future__ import annotations

import json

from tests.apps.docs_troubleshoot.personal_kb_testutil import fresh_actor, patch_react_loop


def test_tags_persist_across_reload_and_legacy_empty(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb

    actor = fresh_actor("tagpersist")
    out = kb.ingest_document(
        actor,
        text="安装依赖后执行 migrate，再启动服务。",
        title_hint="部署笔记",
        tags=["部署", "迁移"],
    )
    assert out["ok"] is True
    doc_id = out["document"]["id"]
    assert out["document"]["tags"] == ["部署", "迁移"]

    # Reload from disk via a fresh normalize path.
    loaded = kb.get_document(actor, doc_id)
    assert loaded is not None
    assert loaded["tags"] == ["部署", "迁移"]

    # Import an older JSON actor store with a record that has no tags field.
    legacy_actor = fresh_actor("legacytags")
    path = kb.actor_dir(legacy_actor) / "documents.json"
    path.write_text(
        json.dumps(
            [
                {
                    "id": "legacy-no-tags",
                    "title": "旧文档",
                    "summary": "旧摘要",
                    "keywords": ["旧词"],
                    "body": "旧正文内容足够长用于打开",
                    "url": "",
                    "filename": "",
                    "kind": "text",
                    "draft": False,
                }
            ],
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    legacy = kb.get_document(legacy_actor, "legacy-no-tags")
    assert legacy is not None
    assert legacy["tags"] == []
    assert legacy["body"].startswith("旧正文")
    assert legacy["summary"] == "旧摘要"


def test_user_cleared_tags_not_auto_restored(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb

    actor = fresh_actor("tagclear")
    out = kb.ingest_document(
        actor, text="主题是缓存策略与过期时间。", title_hint="缓存", tags=["缓存", "过期"]
    )
    doc_id = out["document"]["id"]
    cleared = kb.save_document(actor, doc_id, tags=[])
    assert cleared["ok"] is True
    assert cleared["document"]["tags"] == []
    # Omitting tags leaves them empty — no refill from keywords.
    again = kb.save_document(actor, doc_id, summary="仍无标签")
    assert again["document"]["tags"] == []


def test_search_title_body_tag_and_combination(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb

    actor = fresh_actor("searchmix")
    kb.ingest_document(
        actor,
        text="正文里只有独有词：蓝宝石引擎。",
        title_hint="普通标题甲",
        tags=["引擎"],
    )
    kb.ingest_document(
        actor,
        text="另一篇完全不同的内容。",
        title_hint="标题含部署流程",
        tags=["运维"],
    )
    kb.ingest_document(
        actor,
        text="与标签无关的一篇。",
        title_hint="无关",
        tags=["归档"],
    )

    by_title = kb.search_documents(actor, "部署流程", top_k=10)
    assert by_title["ok"] is True
    assert any("部署流程" in (r["title"] or "") for r in by_title["results"])

    by_body = kb.search_documents(actor, "蓝宝石引擎", top_k=10)
    assert by_body["ok"] is True
    assert any("蓝宝石" in (r["content"] or "") for r in by_body["results"])

    by_tag = kb.search_documents(actor, "", tag="引擎", top_k=10)
    assert by_tag["ok"] is True
    assert len(by_tag["documents"]) == 1
    assert by_tag["documents"][0]["tags"] == ["引擎"]

    # Substring must not match a different full tag.
    partial = kb.search_documents(actor, "", tag="引", top_k=10)
    assert partial["ok"] is False or not partial["documents"]

    combo = kb.search_documents(actor, "蓝宝石", tag="引擎", top_k=10)
    assert combo["ok"] is True
    assert len(combo["documents"]) == 1

    all_docs = kb.list_documents(actor)
    assert len(all_docs) == 3
    cleared = kb.list_documents(actor, query="", tag="")
    assert len(cleared) == 3


def test_chinese_query_does_not_spray_unrelated_bigrams(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb

    actor = fresh_actor("zhq")
    kb.ingest_document(
        actor,
        text="本文讨论数据库连接池配置。",
        title_hint="连接池",
        tags=["数据库"],
    )
    kb.ingest_document(
        actor,
        text="完全无关：花园浇水指南。",
        title_hint="浇水",
        tags=["园艺"],
    )
    # Query "数据库连接" should hit the DB doc, not the garden doc via bigrams.
    hits = kb.search_documents(actor, "数据库连接", top_k=10)
    titles = [r["title"] for r in hits.get("results") or []]
    assert "连接池" in titles
    assert "浇水" not in titles


def test_http_list_query_and_tag_params(personal_http, personal_tmp):
    from urllib.parse import quote

    from react_agent.apps.docs_troubleshoot import personal_kb as kb

    actor = fresh_actor("httpq")
    kb.ingest_document(
        actor, text="HTTP 检索正文：独有口令芝麻开门", title_hint="口令文", tags=["口令"]
    )
    kb.ingest_document(
        actor, text="另一篇", title_hint="其它", tags=["其它"]
    )

    st, body = personal_http.request_json(
        "GET",
        "/v1/docs/personal/documents?q=" + quote("芝麻开门"),
        actor_id=actor,
    )
    assert st == 200
    assert body["document_count"] == 1
    assert body["documents"][0]["title"] == "口令文"

    st2, body2 = personal_http.request_json(
        "GET",
        "/v1/docs/personal/documents?tag=" + quote("口令"),
        actor_id=actor,
    )
    assert st2 == 200
    assert body2["document_count"] == 1

    st3, body3 = personal_http.request_json(
        "GET", "/v1/docs/personal/documents", actor_id=actor
    )
    assert st3 == 200
    assert body3["document_count"] == 2


def test_actor_isolation_for_tag_search(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb

    a = fresh_actor("isoA")
    b = fresh_actor("isoB")
    kb.ingest_document(a, text="A 的秘密标签文", title_hint="A文", tags=["机密A"])
    hits = kb.search_documents(b, "秘密", tag="机密A", top_k=10)
    assert not hits.get("documents")
    assert hits.get("ok") is False


def test_agent_update_writes_tags_via_tool_args(personal_tmp, monkeypatch):
    """Tags must be written through tool parameters into metadata, not only reply text."""
    from react_agent.apps.docs_troubleshoot import personal_kb as kb
    from react_agent.apps.docs_troubleshoot.personal_agent import personal_update_document

    actor = fresh_actor("tooltag")
    out = kb.ingest_document(actor, text="需要补标签的正文。", title_hint="待标")
    doc_id = out["document"]["id"]
    token = kb.set_actor_id(actor)
    try:
        raw = personal_update_document(
            document_id=doc_id,
            tags="运维, 告警, 值班",
        )
    finally:
        kb.reset_actor_id(token)
    payload = json.loads(raw)
    assert payload["ok"] is True
    assert payload["document"]["tags"] == ["运维", "告警", "值班"]
    assert kb.get_document(actor, doc_id)["tags"] == ["运维", "告警", "值班"]


def test_agent_search_shares_tag_filter(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb
    from react_agent.apps.docs_troubleshoot.personal_agent import (
        personal_search_documents,
    )

    actor = fresh_actor("toolsearch")
    kb.ingest_document(actor, text="共享检索实现", title_hint="共享", tags=["共享标签"])
    token = kb.set_actor_id(actor)
    try:
        raw = personal_search_documents(query="", tag="共享标签", top_k=5)
    finally:
        kb.reset_actor_id(token)
    payload = json.loads(raw)
    assert payload["ok"] is True
    assert payload["tag"] == "共享标签"
    assert len(payload["documents"]) == 1


def test_sync_file_ingest_does_not_require_tags(personal_http, personal_tmp):
    actor = fresh_actor("fileup")
    import base64

    content = base64.b64encode("本地文件正文：无需模型即可入库。".encode("utf-8")).decode(
        "ascii"
    )
    st, body = personal_http.request_json(
        "POST",
        "/v1/docs/personal/ingest",
        actor_id=actor,
        body={
            "filename": "note.txt",
            "content_base64": content,
            "content_type": "text/plain",
        },
    )
    assert st == 200
    assert body["ok"] is True
    assert body["document"]["tags"] == []


def test_tag_change_visible_on_next_query(personal_tmp):
    from react_agent.apps.docs_troubleshoot import personal_kb as kb

    actor = fresh_actor("taglive")
    out = kb.ingest_document(
        actor, text="即时索引文", title_hint="即时", tags=["旧标签"]
    )
    doc_id = out["document"]["id"]
    assert kb.search_documents(actor, "", tag="旧标签")["ok"] is True
    kb.save_document(actor, doc_id, tags=["新标签"])
    assert kb.search_documents(actor, "", tag="旧标签").get("ok") is False
    assert kb.search_documents(actor, "", tag="新标签")["ok"] is True
