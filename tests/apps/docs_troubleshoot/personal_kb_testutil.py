"""Shared helpers for personal KB property + mock HTTP e2e tests."""
from __future__ import annotations

import json
import string
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import ThreadingHTTPServer
from typing import Any, Callable

from hypothesis import strategies as st

# Actor ids accepted by normalize_actor_id (no path separators / "..").
_ACTOR_FIRST = string.ascii_letters + string.digits
_ACTOR_REST = _ACTOR_FIRST + "._-"

actor_id_st = st.builds(
    lambda first, rest: first + "".join(rest),
    st.sampled_from(_ACTOR_FIRST),
    st.lists(st.sampled_from(_ACTOR_REST), min_size=2, max_size=16),
).filter(lambda s: ".." not in s)

# Public https hosts only — never localhost / literal private IPs / file://.
public_https_url_st = st.builds(
    lambda host, slug: f"https://{host}.example.com/notes/{slug}",
    st.from_regex(r"[a-z][a-z0-9]{2,10}", fullmatch=True),
    st.from_regex(r"[a-z0-9-]{3,20}", fullmatch=True),
)

body_text_st = st.text(
    alphabet=string.ascii_letters + string.digits + " 。，：、-依赖安装启动",
    min_size=24,
    max_size=80,
).map(lambda s: (s.strip() or "默认正文安装依赖后执行migrate再启动服务")[:80])

ILLEGAL_INGEST_URLS = (
    "file:///etc/passwd",
    "ftp://files.example.com/secret",
    "data:text/plain,hello",
    "http://localhost/secret",
    "https://localhost.localdomain/x",
    "http://127.0.0.1/x",
    "https://127.0.0.1/y",
    "http://192.168.1.10/internal",
    "http://10.0.0.5/private",
    "http://172.16.0.1/intranet",
)

CORPUS_TOOL_NAMES = frozenset(
    {
        "search_docs",
        "lookup_api",
        "verify_citations",
        "parse_error_evidence",
        "probe_service_health",
        "parse_log_evidence",
        "parse_trace_context",
        "fetch_trace",
    }
)

REFUSE_PHRASE = "个人库中没有足够依据"
CORPUS_LEAK_MARKERS = ("401", "unauthorized", "builtin corpus", "Builtin corpus")


def personal_kb_scripted_answer(actor_id: str, question: str) -> dict[str, Any]:
    """Test-only personal-library Q&A stub (no corpus / no answer_offline).

    Uses real ``search_personal`` / ``get_document``. On miss, returns the
    refuse phrase required by product invariants.
    """
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        get_document,
        search_personal,
    )

    process: list[dict[str, Any]] = [
        {"step": "personal_search", "query": question},
    ]
    hit = search_personal(actor_id, question)
    results = hit.get("results") if isinstance(hit, dict) else None
    if not hit.get("ok") or not results:
        process.append(
            {
                "step": "personal_search_result",
                "ok": False,
                "message": hit.get("message") if isinstance(hit, dict) else "no_hits",
            }
        )
        return {
            "ok": False,
            "refused": True,
            "answer": REFUSE_PHRASE,
            "retrieval_process": process,
            "docs_sources": ["personal"],
        }

    top = results[0]
    doc_id = str(top.get("id") or "")
    doc = get_document(actor_id, doc_id) if doc_id else None
    process.append(
        {
            "step": "personal_get_document",
            "document_id": doc_id,
            "found": bool(doc),
        }
    )
    if not doc:
        return {
            "ok": False,
            "refused": True,
            "answer": REFUSE_PHRASE,
            "retrieval_process": process,
            "docs_sources": ["personal"],
        }
    summary = str(doc.get("summary") or doc.get("title") or "").strip()
    return {
        "ok": True,
        "refused": False,
        "answer": summary or REFUSE_PHRASE,
        "retrieval_process": process,
        "docs_sources": ["personal"],
        "document_id": doc_id,
    }


def fresh_actor(prefix: str = "u") -> str:
    """Return a unique actor id so Hypothesis examples do not share libraries."""
    raw = f"{prefix}{uuid.uuid4().hex[:12]}"
    return raw[:64]


def wipe_actor_documents(actor_id: str) -> None:
    """Empty one actor's isolated SQLite document store for tests."""
    from react_agent.apps.docs_troubleshoot.personal_kb import _personal_database_path
    from react_agent.apps.docs_troubleshoot.personal_sqlite_store import reset_actor_for_test

    reset_actor_for_test(_personal_database_path(), actor_id)


def assert_no_corpus_leak(payload: dict[str, Any]) -> None:
    """Refuse answers must not regurgitate builtin-corpus content.

    User questions may literally contain markers like ``401`` / ``builtin corpus``;
    those are ignored inside ``query`` echoes. Answers and non-query process
    fields must stay free of corpus traces.
    """
    answer = str(payload.get("answer") or "")
    answer_l = answer.lower()
    for marker in ("401", "unauthorized", "builtin corpus"):
        assert marker not in answer_l, f"corpus-like token in answer: {marker}"

    for step in payload.get("retrieval_process") or []:
        if not isinstance(step, dict):
            continue
        # Skip the user query echo — it may quote the forbidden tokens on purpose.
        scrubbed = {
            k: v for k, v in step.items() if k not in ("query", "question", "message")
        }
        blob = json.dumps(scrubbed, ensure_ascii=False).lower()
        assert "builtin corpus" not in blob
        assert scrubbed.get("source") != "builtin"
        assert scrubbed.get("docs_sources") != ["builtin"]


class PersonalHttpServer:
    """Local ThreadingHTTPServer bound to port 0; call close() when done."""

    def __init__(self) -> None:
        from react_agent.server.app import AgentHandler
        from react_agent.tools import enable_app_tools

        enable_app_tools()
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), AgentHandler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        time.sleep(0.05)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def request_json(
        self,
        method: str,
        path: str,
        *,
        actor_id: str,
        body: dict[str, Any] | None = None,
        timeout: float = 8.0,
    ) -> tuple[int, dict[str, Any]]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"X-Actor-Id": actor_id}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                payload = json.loads(raw) if raw else {}
                return int(resp.status), payload
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            try:
                payload = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                payload = {"raw": raw}
            return int(exc.code), payload

    def request_sse(
        self,
        path: str,
        *,
        actor_id: str,
        body: dict[str, Any],
        timeout: float = 20.0,
    ) -> tuple[int, list[tuple[str, dict[str, Any]]], str]:
        """POST and read a full SSE response (until the server closes)."""
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "X-Actor-Id": actor_id,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return int(resp.status), parse_sse_events(raw), raw


def parse_sse_events(raw: str) -> list[tuple[str, dict[str, Any]]]:
    """Parse ``event`` / ``data`` blocks from an SSE response body."""
    events: list[tuple[str, dict[str, Any]]] = []
    for block in str(raw or "").split("\n\n"):
        block = block.strip("\n")
        if not block or block.startswith(":"):
            continue
        event = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip(" "))
        if not data_lines:
            continue
        try:
            payload = json.loads("\n".join(data_lines))
        except json.JSONDecodeError:
            payload = {"raw": "\n".join(data_lines)}
        if isinstance(payload, dict):
            events.append((event, payload))
    return events


def patch_react_loop(monkeypatch, fake: Callable[..., Any]) -> None:
    """Patch react_loop where the personal chat handler resolves it."""
    import react_agent.react_loop as rl

    monkeypatch.setattr(rl, "react_loop", fake)
    monkeypatch.setattr(rl, "get_last_trajectory_steps", lambda: [])
    monkeypatch.setattr("react_agent.llm.is_llm_configured", lambda: True)
    # Handler gates on public_runtime_info → selectable models, not only
    # is_llm_configured. Provide a secret-free offline catalog (multi-model).
    _deepseek_thinking = [
        {
            "id": "disabled",
            "label": "关",
            "request": {
                "thinking": {"type": "disabled"},
                "reasoning_effort": "none",
            },
        },
        {
            "id": "low",
            "label": "低",
            "request": {
                "thinking": {"type": "enabled"},
                "reasoning_effort": "low",
            },
        },
        {
            "id": "high",
            "label": "高",
            "request": {
                "thinking": {"type": "enabled"},
                "reasoning_effort": "high",
            },
        },
        {
            "id": "max",
            "label": "最大",
            "request": {
                "thinking": {"type": "enabled"},
                "reasoning_effort": "max",
            },
        },
    ]
    monkeypatch.setattr(
        "react_agent.llm.list_selectable_models",
        lambda: [
            {
                "provider": "deepseek",
                "model": "deepseek-flash",
                "display_name": "DeepSeek-V4.1-Flash",
                "thinking_control": "levels",
                "thinking_modes": ["disabled", "low", "high", "max"],
                "thinking_options": list(_deepseek_thinking),
            },
            {
                "provider": "deepseek",
                "model": "deepseek-v4-pro",
                "display_name": "DeepSeek-V4-Pro",
                "thinking_control": "levels",
                "thinking_modes": ["disabled", "low", "high", "max"],
                "thinking_options": list(_deepseek_thinking),
            },
            {
                "provider": "ollama",
                "model": "qwen2.5:7b",
                "display_name": "qwen2.5:7b",
                "thinking_control": "none",
                "thinking_modes": [],
                "thinking_options": [],
            },
        ],
    )


def patch_personal_kb_offline_network(
    monkeypatch,
    *,
    page_html: str,
    page_text: str = "",
) -> None:
    """Block outbound fetch/search; serve fixture HTML/text instead.

    Patches both the personal-agent tool callables (and TOOL_REGISTRY entries)
    and the ingest ``_default_fetcher`` path used by URL upsert.
    """
    import react_agent.apps.docs_troubleshoot.personal_agent as personal_agent
    import react_agent.apps.docs_troubleshoot.personal_kb as personal_kb

    html = page_html
    text = (page_text or "").strip() or _strip_html_rough(html)

    def fake_fetcher(url: str) -> tuple[bool, str, bytes]:
        return True, url, html.encode("utf-8")

    def fake_fetch_page(url: str = "") -> str:
        u = (url or "").strip()
        if not u:
            return json.dumps(
                {"ok": False, "error": "invalid_request", "message": "url required"},
                ensure_ascii=False,
            )
        return json.dumps(
            {"ok": True, "url": u, "content": text},
            ensure_ascii=False,
        )

    def fake_web_search(query: str = "", max_results: int = 3) -> str:
        _ = max_results
        return json.dumps(
            {
                "ok": False,
                "error": "search_unavailable",
                "message": f"offline fixture: refused live search for {query!r}"[:200],
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(personal_kb, "_default_fetcher", fake_fetcher)
    monkeypatch.setattr(personal_agent, "personal_fetch_page", fake_fetch_page)
    monkeypatch.setattr(personal_agent, "personal_web_search", fake_web_search)
    monkeypatch.setitem(
        personal_agent.TOOL_REGISTRY, "personal_fetch_page", fake_fetch_page
    )
    monkeypatch.setitem(
        personal_agent.TOOL_REGISTRY, "personal_web_search", fake_web_search
    )

    # Belt-and-suspenders: core tools if anything imports them directly.
    monkeypatch.setattr(
        "react_agent.tools.fetch_page.fetch_page",
        lambda url, **kwargs: text,
    )
    monkeypatch.setattr(
        "react_agent.tools.web_search.web_search",
        lambda query, max_results=3: "搜索未找到相关结果（offline fixture）",
    )


def _strip_html_rough(html: str) -> str:
    import re

    text = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", html)
    text = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()
