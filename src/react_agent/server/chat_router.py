"""Route /v1/chat to mainstream application handlers."""
from __future__ import annotations

import os
from typing import Any

from react_agent.server.http_util import error_response


def _http_trajectory(
    *,
    request_id: str,
    query: str,
    answer: str,
    mode: str,
    steps: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Serialize an execution result at the HTTP adapter boundary."""
    from react_agent.harness.contracts import serialize_trajectory

    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(steps or [], start=1):
        item = dict(raw or {})
        item["step"] = index
        if "action" not in item:
            tool = str(item.get("tool") or item.get("action") or "").strip()
            if tool:
                item["action"] = {
                    "name": tool,
                    "arguments": item.get("arguments") or "{}",
                }
        normalized.append(item)
    if not normalized:
        return None
    return serialize_trajectory(
        session_id=request_id,
        query=query,
        final_answer=answer,
        steps=normalized,
        metadata={
            "transport": "http",
            "execution_mode": mode,
        },
    )

APP_ALIASES = {
    "": "default",
    "default": "default",
    "react": "default",
    "general": "default",
}

APPLICATIONS = [
    {
        "id": "default",
        "pillar": "coding_execution",
        "description": "通用 ReAct（Live LLM 或 OFFLINE_REACT smoke）",
        "offline": False,
    },
]


def normalize_app(raw: str | None) -> str:
    key = (raw or "").strip().lower()
    if not key:
        key = os.environ.get("REACT_AGENT_DEFAULT_APP", "").strip().lower()
    return APP_ALIASES.get(key, key)


def list_applications() -> list[dict[str, Any]]:
    return [dict(a) for a in APPLICATIONS]


def registry_pillars() -> list[str]:
    """已实现应用实际覆盖的 pillar（去重、保持注册顺序）。

    注意与对外宣称的三支柱区分：``rag_research`` 目前没有绑定应用，
    因此不会出现在这里。见 docs/guide/APPLICATION_DIRECTION.md。
    """
    seen: list[str] = []
    for app in APPLICATIONS:
        pillar = str(app.get("pillar") or "").strip()
        if pillar and pillar not in seen:
            seen.append(pillar)
    return seen


def _handle_chat(body: dict, request_id: str) -> tuple[int, dict]:
    app = normalize_app(body.get("app") or body.get("application"))
    use_llm = os.environ.get("REACT_AGENT_SERVER_LLM", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )

    if app == "default":
        use_offline_react = os.environ.get("REACT_AGENT_SERVER_OFFLINE_REACT", "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        message = (body.get("message") or body.get("query") or "").strip()
        if not message:
            return error_response("invalid_request", "message is required", request_id, 400)

        if use_offline_react:
            from react_agent.server.offline_react import offline_react_loop

            out = offline_react_loop(message, max_steps=int(body.get("max_steps") or 6))
            if not out.get("ok"):
                return error_response(
                    "not_implemented",
                    out.get("answer", "offline_react unsupported query"),
                    request_id,
                    501,
                )
            payload = {
                "request_id": request_id,
                "app": "default",
                "answer": out.get("answer", ""),
                "tools_called": out.get("tools_called") or [],
                "agent_steps": out.get("agent_steps") or [],
                "mode": "offline_react",
            }
            payload["trajectory"] = _http_trajectory(
                request_id=request_id,
                query=message,
                answer=str(payload["answer"]),
                mode="offline_react",
                steps=list(payload["agent_steps"]),
            )
            return 200, payload

        if not use_llm:
            return error_response(
                "invalid_request",
                "app=default requires REACT_AGENT_SERVER_LLM=1 or "
                "REACT_AGENT_SERVER_OFFLINE_REACT=1",
                request_id,
                400,
            )
        try:
            os.environ.pop("REACT_AGENT_APP", None)
            from react_agent.harness.recorder import current_trajectory
            from react_agent.react_loop import get_last_trajectory_steps, react_loop

            answer = react_loop(message, max_steps=int(body.get("max_steps") or 6))
            if not isinstance(answer, str):
                answer = str(answer.get("output", answer))
            traj = current_trajectory()
            tid = ""
            if traj is not None:
                tid = getattr(traj, "session_id", "") or getattr(traj, "id", "") or ""
            payload = {
                "request_id": request_id,
                "app": "default",
                "answer": answer,
                "trajectory_id": tid or request_id,
                "agent_steps": get_last_trajectory_steps(),
                "mode": "llm",
            }
            payload["trajectory"] = _http_trajectory(
                request_id=request_id,
                query=message,
                answer=answer,
                mode="llm",
                steps=list(payload["agent_steps"]),
            )
            return 200, payload
        except Exception as e:
            return error_response("internal_error", str(e)[:300], request_id, 500)

    return error_response("invalid_request", f"unknown app: {app}", request_id, 400)


def handle_chat(body: dict, request_id: str) -> tuple[int, dict]:
    """Run one HTTP request and attach the source RuntimeEpisode."""
    from react_agent.harness.runtime import (
        HttpRunnerAdapter,
        start_runtime_metrics,
        stop_runtime_metrics,
    )

    _collector, collector_token = start_runtime_metrics()
    try:
        status, payload = _handle_chat(body, request_id)
        mode = str(payload.get("mode") or ("workflow" if payload.get("workflow") else "react"))
        adapted, _episode = HttpRunnerAdapter().adapt_response(
            payload,
            request_id=request_id,
            execution_mode=mode,
            status_code=status,
        )
        return status, adapted
    finally:
        stop_runtime_metrics(collector_token)
