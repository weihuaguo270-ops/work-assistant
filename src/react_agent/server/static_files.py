"""读取随包发布的 HTTP 静态资源。"""
from __future__ import annotations

from importlib import resources


_RUNTIME_MARKER = "<!-- RUNTIME_HELPERS -->"


def docs_troubleshoot_runtime_js() -> str:
    """Pure personal-KB runtime helpers shared by the UI and offline Node tests."""
    return (
        resources.files("react_agent.server.static")
        .joinpath("docs_troubleshoot_runtime.js")
        .read_text(encoding="utf-8")
    )


def docs_troubleshoot_ui_html() -> bytes:
    """返回文档排障页面的原始 UTF-8 HTML 字节（注入无环 runtime helpers）。"""
    html = (
        resources.files("react_agent.server.static")
        .joinpath("docs_troubleshoot_ui.html")
        .read_text(encoding="utf-8")
    )
    runtime = docs_troubleshoot_runtime_js()
    snippet = f"<script>\n{runtime}\n</script>\n{_RUNTIME_MARKER}"
    if _RUNTIME_MARKER in html:
        html = html.replace(_RUNTIME_MARKER, snippet, 1)
    else:
        html = html.replace("<script>\n// ===== State =====", snippet + "\n<script>\n// ===== State =====", 1)
    return html.encode("utf-8")


def expense_form_ui_html() -> bytes:
    """Return the standalone applicant form (no embedded business data)."""
    return resources.files("react_agent.server.static").joinpath("expense_form_ui.html").read_bytes()


def expense_ops_ui_html() -> bytes:
    """Return the queue pending list and approval desk shell (no embedded business data)."""
    return resources.files("react_agent.server.static").joinpath("expense_ops_ui.html").read_bytes()
