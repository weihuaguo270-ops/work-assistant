"""Live personal-KB organize experiments (O1–O3).

These call a real ``react_loop`` + configured model. They stay skipped unless
both ``is_llm_configured()`` and ``REACT_AGENT_PERSONAL_KB_LIVE=1`` are set.
Ordinary offline CI must never execute them (see workflow ``--ignore``).
"""
from __future__ import annotations

import os
import re

import pytest

from tests.apps.docs_troubleshoot.personal_kb_testutil import (
    fresh_actor,
    patch_personal_kb_offline_network,
    wipe_actor_documents,
)

CHAT_TIMEOUT_SEC = 90.0
LIVE_ENV = "REACT_AGENT_PERSONAL_KB_LIVE"

O1_SOURCE = (
    "安装步骤：先安装 python-dotenv 与 fastapi；"
    "然后执行 alembic upgrade head；"
    "最后用 uvicorn 启动服务，监听 8765 端口。"
    "公司年会安排在下周五。"
)
O1_MESSAGE = (
    f"{O1_SOURCE}\n\n"
    "请整理进个人库：重点摘安装步骤，标题适合复习，不要写无关背景。"
)

O2_URL = "https://docs.example.com/notes/rate-limit-retry"
O2_HTML = """<!doctype html><html><body>
<h1>限流与重试</h1>
<p>当上游返回 429 时，应指数退避，并优先尊重 Retry-After。</p>
<p>无关广告：今日特价咖啡。</p>
</body></html>
"""
O2_MESSAGE = (
    f"{O2_URL}\n请整理成复习摘要，突出限流与重试，并保存到个人库。"
)

O3_BODY = (
    "安装三步：1) 安装依赖；2) 执行 migrate；3) 启动服务。"
    "补充说明可以很长，但核心仍是这三步。"
)


def _live_organize_enabled() -> bool:
    if os.environ.get(LIVE_ENV, "").strip() != "1":
        return False
    from react_agent.llm import is_llm_configured

    return bool(is_llm_configured())


pytestmark = [
    pytest.mark.real_llm,
    pytest.mark.skipif(
        not _live_organize_enabled(),
        reason=(
            f"requires {LIVE_ENV}=1 and is_llm_configured(); "
            "offline CI must skip this module"
        ),
    ),
]


def _doc_blob(doc: dict) -> str:
    return " ".join(
        str(doc.get(k) or "") for k in ("title", "summary", "body", "keywords")
    )


def _count_install_hits(text: str) -> int:
    low = text.lower()
    markers = ("fastapi", "alembic", "uvicorn", "8765", "python-dotenv")
    return sum(1 for m in markers if m in low)


def _chat(
    server,
    *,
    actor_id: str,
    message: str,
    history: list[dict] | None = None,
    document_id: str = "",
    operation: str = "update",
) -> dict:
    payload: dict = {
        "message": message,
        "history": list(history or []),
    }
    if document_id:
        payload["document_id"] = document_id
    payload["library_write"] = {"operation": operation}
    if operation == "update":
        payload["library_write"]["document_id"] = document_id
    status, body = server.request_json(
        "POST",
        "/v1/docs/personal/chat",
        actor_id=actor_id,
        body=payload,
        timeout=CHAT_TIMEOUT_SEC,
    )
    assert status == 200, f"chat HTTP {status}: {body}"
    assert body.get("needs_llm") is not True, body.get("reply") or body
    return body


def _organize_until_saved(
    server,
    *,
    actor_id: str,
    message: str,
    document_id: str = "",
) -> tuple[dict, dict]:
    """At most two turns: organize, then explicit save if still only a draft."""
    from react_agent.apps.docs_troubleshoot.personal_kb import get_document

    first = _chat(
        server,
        actor_id=actor_id,
        message=message,
        history=[],
        document_id=document_id,
        operation="ingest",
    )
    change = first.get("document_change") or {}
    doc_id = str(change.get("document_id") or "")
    if first.get("library_changed") and doc_id:
        doc = get_document(actor_id, doc_id)
        assert doc is not None
        return first, doc

    history = [
        {"role": "user", "content": message},
        {
            "role": "assistant",
            "content": str(first.get("answer") or first.get("reply") or ""),
        },
    ]
    second = _chat(
        server,
        actor_id=actor_id,
        message="保存到个人库",
        history=history,
        document_id=document_id,
        operation="save_draft",
    )
    assert second.get("library_changed") is True, (
        "两轮后仍未入库："
        f"first={str(first.get('answer') or '')[:180]!r} "
        f"second={str(second.get('answer') or '')[:180]!r}"
    )
    change = second.get("document_change") or {}
    doc_id = str(change.get("document_id") or "")
    assert doc_id, second
    doc = get_document(actor_id, doc_id)
    assert doc is not None
    return second, doc


def test_o1_paste_text_with_organize_requirement(
    personal_tmp, personal_http, monkeypatch
):
    """O1: paste body + organize requirement → saved doc covers install points."""
    # Paste path must not need the network; still patch tools as a safety net.
    patch_personal_kb_offline_network(
        monkeypatch,
        page_html="<html><body>unused</body></html>",
        page_text="unused",
    )
    actor = fresh_actor("o1")
    wipe_actor_documents(actor)

    _resp, doc = _organize_until_saved(
        personal_http, actor_id=actor, message=O1_MESSAGE
    )
    assert (doc.get("title") or "").strip()
    assert (doc.get("summary") or "").strip()
    assert (doc.get("body") or "").strip()

    blob = _doc_blob(doc)
    assert _count_install_hits(blob) >= 2, blob[:300]
    low = blob.lower()
    assert "401" not in low
    assert "builtin corpus" not in low
    # Soft check: unrelated company party should not dominate the summary.
    summary = str(doc.get("summary") or "")
    assert "年会" not in summary or _count_install_hits(summary) >= 1


def test_o2_url_with_organize_requirement_and_merge(
    personal_tmp, personal_http, monkeypatch
):
    """O2: fixture URL organize → 429/Retry-After; second pass merges same id."""
    patch_personal_kb_offline_network(
        monkeypatch,
        page_html=O2_HTML,
        page_text=(
            "当上游返回 429 时，应指数退避，并优先尊重 Retry-After。"
        ),
    )
    actor = fresh_actor("o2")
    wipe_actor_documents(actor)

    first_resp, doc = _organize_until_saved(
        personal_http, actor_id=actor, message=O2_MESSAGE
    )
    doc_id = doc["id"]
    blob = _doc_blob(doc)
    assert "429" in blob
    assert re.search(r"retry[\s\-]?after", blob, flags=re.I)

    second_msg = (
        f"{O2_URL}\n请按原链接更新复习摘要，继续突出限流与重试，并保存到个人库。"
    )
    second_resp, doc2 = _organize_until_saved(
        personal_http, actor_id=actor, message=second_msg
    )
    assert doc2["id"] == doc_id
    change = second_resp.get("document_change") or {}
    # Prefer structured merge signal when the tool recorded it.
    if change.get("document_id"):
        assert change["document_id"] == doc_id
        assert change.get("action") in ("merged", "updated", "created")
    from react_agent.apps.docs_troubleshoot.personal_kb import list_documents

    assert len(list_documents(actor)) == 1


def test_o3_revise_existing_document_keeps_id(
    personal_tmp, personal_http, monkeypatch
):
    """O3: revise open document; id unchanged and three install steps remain."""
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        get_document,
        ingest_document,
    )

    patch_personal_kb_offline_network(
        monkeypatch,
        page_html="<html><body>unused</body></html>",
        page_text="unused",
    )
    actor = fresh_actor("o3")
    wipe_actor_documents(actor)

    created = ingest_document(
        actor,
        text=O3_BODY,
        requirement="摘要适合复习，保留安装三步",
        resolve=False,
    )
    assert created["ok"] is True
    doc_id = created["document"]["id"]

    resp = _chat(
        personal_http,
        actor_id=actor,
        message="摘要再短一点，但保留安装三步，并写回当前文档。",
        history=[],
        document_id=doc_id,
    )
    # Allow a follow-up save turn if the model only drafted.
    if not resp.get("library_changed"):
        history = [
            {
                "role": "user",
                "content": "摘要再短一点，但保留安装三步，并写回当前文档。",
            },
            {
                "role": "assistant",
                "content": str(resp.get("answer") or resp.get("reply") or ""),
            },
        ]
        resp = _chat(
            personal_http,
            actor_id=actor,
            message="按刚才的改写保存到当前文档",
            history=history,
            document_id=doc_id,
        )

    assert resp.get("library_changed") is True, str(resp.get("answer") or "")[:200]
    change = resp.get("document_change") or {}
    assert change.get("document_id") == doc_id
    if change.get("action"):
        assert change["action"] == "updated"

    updated = get_document(actor, doc_id)
    assert updated is not None
    assert updated["id"] == doc_id
    blob = _doc_blob(updated)
    # Three-step install should still be recognizable.
    step_hits = sum(
        1
        for token in ("安装", "migrate", "启动", "依赖")
        if token.lower() in blob.lower() or token in blob
    )
    assert step_hits >= 2, blob[:300]
