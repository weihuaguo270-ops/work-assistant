"""HTTP helpers for personal knowledge-base ingest / list / update / agent chat."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import nullcontext
from typing import Any

from react_agent.apps.docs_troubleshoot.cloud_database import database
from react_agent.server.http_util import error_response


def _actor_from(body: dict | None, header_actor: str | None) -> str:
    raw = (header_actor or "").strip()
    if not raw and isinstance(body, dict):
        raw = str(body.get("actor_id") or body.get("actor") or "").strip()
    return raw


def _require_actor(body: dict | None, actor_id: str | None, request_id: str):
    from react_agent.apps.docs_troubleshoot.personal_kb import normalize_actor_id

    actor = _actor_from(body, actor_id)
    if not actor:
        return None, error_response(
            "forbidden_actor",
            "X-Actor-Id is required",
            request_id,
            403,
        )
    try:
        return normalize_actor_id(actor), None
    except ValueError as exc:
        return None, error_response("invalid_request", str(exc), request_id, 400)


def handle_personal_agent_chat(
    body: dict,
    request_id: str,
    *,
    actor_id: str | None = None,
) -> tuple[int, dict]:
    """Run or replay a personal Agent turn scoped to the requesting actor."""
    actor, err = _require_actor(body, actor_id, request_id)
    if err is not None:
        return err
    turn_id = body.get("turn_id")
    if turn_id is None:
        return _run_personal_agent_chat(body, request_id, actor)
    if not isinstance(turn_id, str) or not re.fullmatch(r"[a-f0-9]{32}", turn_id):
        return error_response("invalid_request", "无效的对话请求编号", request_id, 400)

    from react_agent.apps.docs_troubleshoot.personal_chat_store import (
        chat_turn_message_id,
        chat_turn_session_id,
        load_session,
    )
    from react_agent.apps.docs_troubleshoot.personal_kb import _personal_database_path
    from react_agent.apps.docs_troubleshoot.personal_sqlite_store import (
        active_chat_turn,
        chat_turn_writes,
        finish_chat_turn,
        open_chat_turn,
    )
    from react_agent.apps.docs_troubleshoot.personal_storage import try_file_lock

    request = {key: value for key, value in body.items() if key not in ("actor_id", "actor", "turn_id")}
    fingerprint = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    path = _personal_database_path()
    from react_agent.apps.docs_troubleshoot.cloud_database import CloudDatabase, advisory_lock

    lock_name = hashlib.sha256(f"{actor}:{turn_id}".encode()).hexdigest()
    if isinstance(path, CloudDatabase):
        lock = advisory_lock(path, "personal-turn:" + lock_name, wait=False)
    else:
        lock = try_file_lock(path.with_name(path.name + ".turn-locks") / lock_name)
    with lock as locked:
        if not locked:
            return error_response("turn_in_progress", "这条请求仍在处理，请稍后查询原结果。", request_id, 409)
        stored, created = open_chat_turn(path, actor, turn_id, fingerprint)
        if stored["fingerprint"] != fingerprint:
            return error_response("turn_payload_mismatch", "请求编号已用于其他内容或授权。", request_id, 409)
        if stored["result_json"] is not None:
            status, result = json.loads(stored["result_json"])
            return status, _chat_turn_response(result, turn_id, request_id, replayed=True)

        writes = json.loads(stored["writes_json"])
        session_id = str(body.get("session_id") or "").strip()
        if not session_id and body.get("new_document_session") is True:
            session_id = chat_turn_session_id(turn_id)
        session = load_session(actor, session_id) if not created and session_id else None
        user, assistant = _persisted_turn_messages(session, turn_id)
        recovered = bool(writes or user)
        if recovered:
            status, result = 200, _recover_chat_turn(actor, session_id, user, assistant, writes)
        else:
            try:
                with active_chat_turn(path, actor, turn_id, uuid.uuid4().hex):
                    status, result = _run_personal_agent_chat(body, request_id, actor, turn_id=turn_id)
            except Exception:
                writes = chat_turn_writes(path, actor, turn_id)
                if not writes:
                    raise
                status, result = 200, _recover_chat_turn(actor, session_id, None, None, writes)
            writes = chat_turn_writes(path, actor, turn_id)
            if writes and not result.get("library_changed"):
                status, result = 200, _recover_chat_turn(
                    actor, result.get("session_id") or session_id,
                    result.get("user_message"), result.get("assistant_message"), writes,
                )
        try:
            finish_chat_turn(path, actor, turn_id, status, result)
        except sqlite3.Error:
            # The document receipts and stable message IDs still permit recovery.
            if status >= 400:
                raise
        return status, _chat_turn_response(result, turn_id, request_id, replayed=recovered)


def _chat_turn_response(result: dict, turn_id: str, request_id: str, *, replayed: bool) -> dict:
    result = {**result, "turn_id": turn_id, "request_id": request_id, "replayed": replayed}
    if isinstance(result.get("error"), dict):
        result["error"] = {**result["error"], "request_id": request_id}
    return result


def _persisted_turn_messages(session: dict | None, turn_id: str) -> tuple[dict | None, dict | None]:
    from react_agent.apps.docs_troubleshoot.personal_chat_store import _public_message, chat_turn_message_id

    messages = {item["id"]: item for item in (session or {}).get("messages", [])}
    user = messages.get(chat_turn_message_id(turn_id, "user"))
    assistant = messages.get(chat_turn_message_id(turn_id, "assistant"))
    return _public_message(user) if user else None, _public_message(assistant) if assistant else None


def _recover_chat_turn(actor: str, session_id: str, user: dict | None, assistant: dict | None, writes: list) -> dict:
    answer = (assistant or {}).get("content") or "文档修改已保存，服务中断前未能保存本轮对话。"
    return {
        "ok": True,
        "actor_id": actor,
        "session_id": session_id if user else None,
        "answer": answer,
        "turn_status": "complete" if assistant else "partial",
        "history_saved": user is not None,
        "user_message": user,
        "assistant_message": assistant,
        "quote": (user or {}).get("quote"),
        "library_changed": bool(writes),
        "document_change": writes[-1] if writes else None,
        "document_changes": writes,
    }


def _run_personal_agent_chat(body: dict, request_id: str, actor: str, *, turn_id: str = "") -> tuple[int, dict]:
    """Workspace Agent chat via react_loop + personal KB tools (shared LLM config).

    When ``session_id`` is set, prior turns are loaded from the actor's chat
    store (full history retained on disk). Only a trimmed *copy* is passed to
    the model via ``normalize_chat_history``. Client ``history`` is ignored in
    that path so continue-chat does not depend on the browser array.
    """
    from react_agent.apps.docs_troubleshoot.personal_chat_store import (
        activate_session,
        append_turn,
        load_prefs,
        load_session,
        messages_for_model,
        resolve_stored_prefs,
        update_prefs,
    )
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        _lock_for,
        get_document,
        is_personal_kb_refusal,
        reset_actor_id,
        reset_focused_document,
        set_actor_id,
        set_focused_document,
    )
    from react_agent.llm import (
        begin_llm_turn_metrics,
        build_session_llm,
        list_selectable_models,
        public_runtime_info,
        reset_llm_turn_metrics,
        snapshot_llm_turn_metrics,
    )


    message = body.get("message")
    if not isinstance(message, str) or not message.strip():
        return error_response(
            "invalid_request",
            "message is required",
            request_id,
            400,
        )

    session_id = str(body.get("session_id") or "").strip()
    requested_document = str(body.get("document_id") or body.get("focused_document_id") or "").strip()
    first_document_turn = body.get("new_document_session") is True
    if first_document_turn and (session_id or not requested_document):
        return error_response("invalid_request", "新文档会话需要文档 ID", request_id, 400)
    chat_session = None
    if session_id:
        chat_session = load_session(actor, session_id)
        if chat_session is None:
            return error_response(
                "not_found",
                "会话不存在",
                request_id,
                404,
            )
    session_document = (chat_session or {}).get("document_id")
    if chat_session is not None and requested_document != (session_document or ""):
        return error_response("session_scope_mismatch", "会话与当前文档范围不一致", request_id, 409)
    document_scope = requested_document if first_document_turn else session_document
    focused_id = document_scope or requested_document
    focused_doc = get_document(actor, focused_id) if focused_id else None
    if document_scope and focused_doc is None:
        return error_response("not_found", "会话绑定的文档不存在", request_id, 404)

    from react_agent.apps.docs_troubleshoot.personal_quote import (
        QuoteValidationError,
        format_user_turn_for_model,
        parse_quote_payload,
        public_quote_snapshot,
        validate_and_resolve_quote,
    )

    resolved_quote = None
    try:
        parsed_quote = parse_quote_payload(body.get("quote"))
        if parsed_quote is not None:
            if (
                parsed_quote.get("source_type") == "chat_message"
                and not session_id
            ):
                raise QuoteValidationError(
                    "引用聊天消息时需要绑定当前会话",
                    code="invalid_quote",
                )
            resolved_quote = validate_and_resolve_quote(
                actor,
                parsed_quote,
                current_session_id=session_id or None,
                chat_session=chat_session,
            )
    except QuoteValidationError as quote_exc:
        return error_response(
            getattr(quote_exc, "code", None) or "invalid_quote",
            str(quote_exc),
            request_id,
            400,
        )

    instruction = message.strip()
    model_user_message = format_user_turn_for_model(instruction, resolved_quote)
    quote_snapshot = public_quote_snapshot(resolved_quote)

    from react_agent.apps.docs_troubleshoot.personal_agent import (
        begin_library_change_tracking,
        bind_chat_write,
        chat_tool_definitions,
        infer_chat_write,
        reset_chat_write,
        reset_library_change_tracking,
        summarize_library_changes,
    )
    operation = "read"
    write_target = ""
    base_revision = None
    write = body.get("library_write")
    if write is not None:
        if not isinstance(write, dict) or write.get("operation") not in (
            "update", "ingest", "save_draft",
        ):
            return error_response("invalid_request", "无效的个人库写入操作", request_id, 400)
        operation = write["operation"]
        if document_scope and operation != "update":
            return error_response(
                "session_scope_mismatch", "文档会话只允许更新绑定的文档", request_id, 409
            )
        if operation == "update":
            target = write.get("document_id")
            if not isinstance(target, str) or not target.strip():
                return error_response("invalid_request", "请指定要更新的文档", request_id, 400)
            write_target = target.strip()
            if document_scope and write_target != document_scope:
                return error_response(
                    "session_scope_mismatch", "更新目标必须是会话绑定的文档", request_id, 409
                )
            if (document_scope or database.get() is not None) and "base_revision" not in write:
                return error_response("invalid_request", "请提供更新基准版本", request_id, 400)
            if "base_revision" in write:
                base_revision = write["base_revision"]
                if type(base_revision) is not int or base_revision < 1:
                    return error_response("invalid_request", "base_revision 必须是正整数", request_id, 400)
        elif "document_id" in write:
            return error_response("invalid_request", "此写入操作无需指定文档", request_id, 400)
    elif not document_scope and database.get() is None:
        operation, write_target = infer_chat_write(
            instruction,
            focused_id=focused_id if focused_doc else "",
            quoted_doc_id=str((resolved_quote or {}).get("document_id") or ""),
        )
    if operation == "update":
        if write_target != focused_id:
            focused_doc = get_document(actor, write_target)
        if focused_doc is None:
            return error_response("not_found", "要更新的文档不存在", request_id, 404)
        if base_revision is not None and base_revision != focused_doc["revision"]:
            return _document_write_error(
                {
                    "error": "version_conflict",
                    "message": "文档已被其他操作更新，请刷新后比较版本",
                    "current_revision": focused_doc["revision"],
                },
                request_id,
            )
        focused_id = write_target
    turn_tools = chat_tool_definitions(operation, document_scope=document_scope or "")

    prefs_at_start = load_prefs(actor) if chat_session is not None or first_document_turn else None
    initial_selection = (
        prefs_at_start["document_sessions"].get(document_scope) if first_document_turn else None
    )

    def persist_turn(reply: str) -> tuple[dict, str | None]:
        with _lock_for(actor):
            saved = append_turn(
                actor,
                session_id or None,
                user_content=instruction,
                assistant_content=reply,
                user_quote=quote_snapshot,
                activate=False,
                document_id=document_scope,
                turn_id=turn_id,
            )
            if first_document_turn:
                try:
                    selected = load_prefs(actor)["document_sessions"].get(document_scope)
                    if selected == initial_selection:
                        activate_session(actor, saved)
                except OSError:
                    return saved, "会话已保存，但暂时无法记住当前会话选择。"
        return saved, None

    runtime_probe = public_runtime_info()
    if not runtime_probe.get("llm_available"):
        msg = (
            "当前未接入对话模型，暂不能通过对话改写或生成文档。"
            "仍可在左侧加入本地文件。"
        )
        prefs_warning = None
        if chat_session is not None or first_document_turn:
            try:
                chat_session, prefs_warning = persist_turn(msg)
                session_id = chat_session["id"]
            except (OSError, ValueError):
                return error_response("session_save_failed", "会话记录保存失败，请重试。", request_id, 500)
        return 200, {
            "request_id": request_id,
            "ok": False,
            "needs_llm": True,
            "llm_available": False,
            "actor_id": actor,
            "session_id": session_id or None,
            "answer": msg,
            "reply": msg,
            "mode": "needs_llm",
            "citations": [],
            "refused": False,
            "agent_steps": [],
            "library_changed": False,
            "document_change": None,
            "document_changes": [],
            "prefs_warning": prefs_warning,
            "quote": quote_snapshot,
            "user_message": _last_user_message_public(chat_session),
            "assistant_message": _last_assistant_message_public(chat_session),
            "runtime": runtime_probe,
        }

    session_provider = body.get("provider")
    if session_provider is None:
        session_provider = body.get("llm_provider")
    session_model = body.get("model")
    if session_model is None:
        session_model = body.get("llm_model")
    session_thinking = body.get("thinking")
    if session_thinking is None and "llm_thinking" in body:
        session_thinking = body.get("llm_thinking")

    has_session_override = any(
        [
            isinstance(session_provider, str) and session_provider.strip(),
            isinstance(session_model, str) and session_model.strip(),
            "thinking" in body,
            "llm_thinking" in body,
        ]
    )
    session_llm = None
    model_fallback = False
    model_warning = None
    if has_session_override:
        provider_s = (
            str(session_provider).strip() if session_provider else None
        ) or None
        model_s = (str(session_model).strip() if session_model else None) or None
        try:
            session_llm = build_session_llm(
                provider=provider_s,
                model=model_s,
                thinking=session_thinking,
            )
        except ValueError as exc:
            # Soft-fallback only when a concrete saved/selected model vanished.
            # Unknown provider (or other validation errors) stay 400.
            if not (provider_s and model_s):
                return error_response("invalid_request", str(exc), request_id, 400)
            resolved = resolve_stored_prefs(
                {
                    "provider": provider_s,
                    "model": model_s,
                    "thinking": session_thinking,
                },
                list_selectable_models(),
            )
            if not resolved.get("model_fallback"):
                return error_response("invalid_request", str(exc), request_id, 400)
            model_fallback = True
            model_warning = resolved.get("warning")
            try:
                session_llm = build_session_llm(
                    provider=resolved.get("provider"),
                    model=resolved.get("model"),
                    thinking=resolved.get("thinking"),
                )
            except ValueError as fallback_exc:
                return error_response(
                    "invalid_request", str(fallback_exc), request_id, 400
                )
    from react_agent.harness.recorder import current_trajectory, transient_trajectory
    from react_agent.react_loop import (
        get_last_trajectory_steps,
        normalize_chat_history,
        react_loop,
        reset_request_llm,
        set_request_llm,
    )
    from react_agent.tools import set_request_app

    if chat_session is not None:
        # Full session history for the model path; react_loop disables silent
        # 12/12k entry trim in personal scope and uses prepare_for_request.
        history = messages_for_model(chat_session)
    elif first_document_turn:
        history = []
    else:
        history = normalize_chat_history(body.get("history"))

    token = set_actor_id(actor)
    focus_token = set_focused_document(focused_doc)
    changes_token = begin_library_change_tracking()
    write_token = bind_chat_write(operation, write_target, document_scope=document_scope or "")
    llm_token = set_request_llm(session_llm) if session_llm is not None else None
    metrics_tokens = begin_llm_turn_metrics()
    set_request_app("personal_kb")
    answer = ""
    tid = ""
    steps: list = []
    turn_metrics: dict[str, Any] = {
        "usage": None,
        "usage_turn": None,
        "usage_last_main": None,
        "context_compression": None,
        "thinking_observed": None,
    }
    change_summary: dict[str, Any] = {
        "library_changed": False,
        "document_change": None,
        "document_changes": [],
        "tool_errors": [],
    }
    partial_failure: str | None = None
    try:
        try:
            with transient_trajectory() if database.get() else nullcontext():
                answer = react_loop(
                    model_user_message,
                    max_steps=int(body.get("max_steps") or 8),
                    tool_defs=turn_tools,
                    history=history,
                )
                if not isinstance(answer, str):
                    answer = str(answer.get("output", answer))
                traj = current_trajectory()
                if traj is not None:
                    tid = getattr(traj, "session_id", "") or getattr(traj, "id", "") or ""
            steps = get_last_trajectory_steps() or []
            change_summary = summarize_library_changes()
            turn_metrics = snapshot_llm_turn_metrics()
        except Exception as exc:  # noqa: BLE001
            change_summary = summarize_library_changes()
            if not change_summary.get("library_changed"):
                return error_response("internal_error", "对话处理失败。" if database.get() else str(exc)[:300], request_id, 500)
            partial_failure = str(exc)[:300]
            answer = (
                "文档修改已保存，但 Agent 在完成答复时遇到错误。"
                "请先检查文档，再决定是否继续修改。"
            )
            try:
                turn_metrics = snapshot_llm_turn_metrics()
            except Exception:  # noqa: BLE001
                pass
    finally:
        reset_chat_write(write_token)
        reset_library_change_tracking(changes_token)
        reset_focused_document(focus_token)
        reset_actor_id(token)
        if llm_token is not None:
            reset_request_llm(llm_token)
        reset_llm_turn_metrics(metrics_tokens)
        set_request_app("")

    history_saved = None
    if chat_session is not None or first_document_turn:
        try:
            chat_session, prefs_warning = persist_turn(answer)
            session_id = chat_session["id"]
            history_saved = True
            if prefs_warning:
                model_warning = " ".join(filter(None, (model_warning, prefs_warning)))
        except (OSError, ValueError):
            if not change_summary.get("library_changed"):
                return error_response("session_save_failed", "会话记录保存失败，请重试。", request_id, 500)
            chat_session = None
            history_saved = False
            partial_failure = "文档修改已保存，本轮会话记录保存失败。"
        if history_saved and session_llm is not None and not first_document_turn:
            try:
                with _lock_for(actor):
                    selected = (
                        prefs_at_start["document_sessions"].get(document_scope)
                        if document_scope
                        else prefs_at_start.get("last_session_id")
                    )
                    if selected == session_id and load_prefs(actor) == prefs_at_start:
                        update_prefs(
                            actor,
                            provider=session_llm.provider_name,
                            model=session_llm.model,
                            thinking=session_llm.thinking,
                            touch_provider=True,
                            touch_model=True,
                            touch_thinking=True,
                        )
            except OSError:
                model_warning = " ".join(filter(None, (model_warning, "会话已保存，但模型偏好保存失败。")))

    refused = is_personal_kb_refusal(answer)
    # Occupancy estimate must include the expanded quote+instruction text.
    compression = turn_metrics.get("context_compression")
    estimate_messages = list(history) + [
        {"role": "user", "content": model_user_message},
    ]
    runtime = public_runtime_info(
        messages=estimate_messages,
        tool_defs=turn_tools,
        include_context_estimate=True,
        llm=session_llm,
        usage=turn_metrics.get("usage_turn") or turn_metrics.get("usage"),
        usage_turn=turn_metrics.get("usage_turn") or turn_metrics.get("usage"),
        usage_last_main=turn_metrics.get("usage_last_main"),
        context_compression=compression,
        thinking_observed=turn_metrics.get("thinking_observed"),
        thinking_mode=turn_metrics.get("thinking_mode"),
    )
    # If prepare recorded a final estimate, prefer it over a fresh heuristic.
    if isinstance(compression, dict) and compression.get("estimated_after") is not None:
        try:
            after = int(compression.get("estimated_after") or 0)
        except (TypeError, ValueError):
            after = 0
        if after > 0:
            runtime["context_input_estimated"] = after
            runtime["context_tokens_estimated"] = after
            runtime["context_tokens_used"] = after
            runtime["context_input_approximate"] = True
            runtime["context_tokens_approximate"] = True
    return 200, {
        "request_id": request_id,
        "ok": True,
        "turn_status": "partial" if partial_failure else "complete",
        "completion_error": partial_failure,
        "history_saved": history_saved,
        "needs_llm": False,
        "llm_available": True,
        "actor_id": actor,
        "session_id": session_id or None,
        "answer": answer,
        "reply": answer,
        "mode": "llm",
        "app": "personal_kb",
        "trajectory_id": tid or request_id,
        "agent_steps": steps,
        # Structured citations are not assembled in this cut; leave empty rather
        # than inventing references from free-form answer text.
        "citations": [],
        "refused": refused,
        "focused_document_id": focused_id or "",
        "library_changed": bool(change_summary.get("library_changed")),
        "document_change": change_summary.get("document_change"),
        "document_changes": change_summary.get("document_changes") or [],
        "tool_errors": change_summary.get("tool_errors") or [],
        "model_fallback": model_fallback,
        "prefs_warning": model_warning,
        "quote": quote_snapshot,
        "user_message": _last_user_message_public(chat_session),
        "assistant_message": _last_assistant_message_public(chat_session),
        "runtime": runtime,
    }


def _last_role_message_public(
    chat_session: dict | None, role: str
) -> dict | None:
    if not isinstance(chat_session, dict):
        return None
    msgs = chat_session.get("messages") or []
    want = (role or "").strip().lower()
    for item in reversed(msgs):
        if not isinstance(item, dict):
            continue
        if str(item.get("role") or "").strip().lower() != want:
            continue
        from react_agent.apps.docs_troubleshoot.personal_chat_store import (
            _public_message,
        )

        return _public_message(item)
    return None


def _last_user_message_public(chat_session: dict | None) -> dict | None:
    """Return the last persisted user message (with quote) for UI id binding."""
    return _last_role_message_public(chat_session, "user")


def _last_assistant_message_public(chat_session: dict | None) -> dict | None:
    return _last_role_message_public(chat_session, "assistant")


def handle_personal_ingest(
    body: dict,
    request_id: str,
    *,
    actor_id: str | None = None,
    folder_file: bool = False,
    fetcher=None,
    generator=None,
) -> tuple[int, dict]:
    """Ingest a URL, pasted text, PDF, or local file as one document."""
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        ingest_document,
        normalize_actor_id,
        parse_ingest_message,
    )

    actor = _actor_from(body, actor_id)
    if not actor:
        return error_response(
            "forbidden_actor",
            "X-Actor-Id is required",
            request_id,
            403,
        )
    try:
        normalize_actor_id(actor)
    except ValueError as exc:
        return error_response("invalid_request", str(exc), request_id, 400)

    url = str(body.get("url") or body.get("link") or "").strip()
    text = body.get("text")
    text_s = text.strip() if isinstance(text, str) else ""
    title = str(body.get("title") or "").strip()
    requirement = str(
        body.get("requirement") or body.get("request") or body.get("ask") or ""
    ).strip()
    filename = str(body.get("filename") or body.get("file_name") or "").strip()
    content_base64 = str(
        body.get("content_base64") or body.get("file_base64") or ""
    ).strip()
    content_type = str(body.get("content_type") or body.get("mime") or "").strip()
    source_relative_path = body.get("source_relative_path") if folder_file else None
    if folder_file and not isinstance(source_relative_path, str):
        return error_response("invalid_upload", "需要文件夹相对路径", request_id, 400)
    # Tags only when the client/Agent explicitly sends them — sync file upload
    # should omit this field (no implicit model call on ingest).
    tags = body.get("tags") if "tags" in body else None

    message = body.get("message")
    if isinstance(message, str) and message.strip():
        parsed = parse_ingest_message(message)
        if not parsed.get("ok") and not url and not text_s and not content_base64:
            code = str(parsed.get("error") or "invalid_request")
            return error_response(
                code,
                str(parsed.get("message") or code),
                request_id,
                400,
            )
        if parsed.get("ok"):
            if not url:
                url = str(parsed.get("url") or "").strip()
            if not text_s:
                text_s = str(parsed.get("text") or "").strip()
            if not requirement:
                requirement = str(parsed.get("requirement") or "").strip()

    if not url and not text_s and not content_base64:
        return error_response(
            "invalid_request",
            "url, text, or file upload is required",
            request_id,
            400,
        )

    ingest_kwargs: dict[str, Any] = {
        "url": url,
        "text": text_s,
        "requirement": requirement,
        "title_hint": title,
        "filename": filename,
        "source_relative_path": source_relative_path,
        "content_base64": content_base64,
        "content_type": content_type,
        "fetcher": fetcher,
        "generator": generator,
        "resolve": True if url and not text_s and not content_base64 else False,
    }
    if tags is not None:
        ingest_kwargs["tags"] = tags
    out = ingest_document(actor, **ingest_kwargs)

    if not out.get("ok"):
        code = str(out.get("error") or "ingest_failed")
        status = (
            400
            if code
            in (
                "invalid_url",
                "empty_text",
                "empty_body",
                "empty_input",
                "invalid_upload",
                "too_large",
            )
            else 502
        )
        return error_response(code, str(out.get("message") or code), request_id, status)

    document = out.get("document") or out.get("bookmark") or {}
    return 200, {
        "request_id": request_id,
        "ok": True,
        "actor_id": out.get("actor_id") or actor,
        "document": document,
        "bookmark": document,
        "source": document,
        "merged": bool(out.get("merged")),
        "merge_reason": out.get("merge_reason") or "",
        "message": out.get("message") or "ok",
    }


def handle_personal_sources(
    request_id: str,
    *,
    actor_id: str | None = None,
    query: str | None = None,
    tag: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """List / search documents for the actor (shared rules with Agent search)."""
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        list_documents,
        normalize_actor_id,
        search_documents,
    )

    actor = (actor_id or "").strip()
    if not actor:
        return error_response(
            "forbidden_actor",
            "X-Actor-Id is required",
            request_id,
            403,
        )
    try:
        normalize_actor_id(actor)
    except ValueError as exc:
        return error_response("invalid_request", str(exc), request_id, 400)

    q = (query or "").strip()
    t = (tag or "").strip()
    if q or t:
        found = search_documents(actor, q, tag=t, top_k=200)
        documents = list(found.get("documents") or [])
        return 200, {
            "request_id": request_id,
            "ok": True,
            "actor_id": actor,
            "query": found.get("query") or q,
            "tag": found.get("tag") or t,
            "documents": documents,
            "bookmarks": documents,
            "sources": documents,
            "document_count": len(documents),
            "bookmark_count": len(documents),
            "source_count": len(documents),
            "message": found.get("message") or "",
        }

    documents = list_documents(actor)
    return 200, {
        "request_id": request_id,
        "ok": True,
        "actor_id": actor,
        "query": "",
        "tag": "",
        "documents": documents,
        "bookmarks": documents,
        "sources": documents,
        "document_count": len(documents),
        "bookmark_count": len(documents),
        "source_count": len(documents),
    }


def handle_personal_get(
    document_id: str,
    request_id: str,
    *,
    actor_id: str | None = None,
    revision: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Return one document including full body for the reader pane."""
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        get_document,
        get_document_revision,
        normalize_actor_id,
    )

    actor = (actor_id or "").strip()
    if not actor:
        return error_response(
            "forbidden_actor",
            "X-Actor-Id is required",
            request_id,
            403,
        )
    try:
        normalize_actor_id(actor)
    except ValueError as exc:
        return error_response("invalid_request", str(exc), request_id, 400)

    did = (document_id or "").strip()
    if not did:
        return error_response("invalid_request", "document id required", request_id, 400)

    if revision is None:
        doc = get_document(actor, did)
    else:
        try:
            number = int(revision)
        except ValueError:
            number = 0
        if not 0 < number <= 2**63 - 1:
            return error_response("invalid_request", "revision 必须是有效修订号", request_id, 400)
        doc = get_document_revision(actor, did, number)
    if not doc:
        return error_response("not_found", "文档不存在", request_id, 404)

    from react_agent.apps.docs_troubleshoot.personal_kb import _content_fingerprint

    # Computed verification mark — not persisted; storage format unchanged.
    doc_out = dict(doc)
    doc_out["content_fingerprint"] = _content_fingerprint(
        str(doc_out.get("body") or "")
    )

    return 200, {
        "request_id": request_id,
        "ok": True,
        "actor_id": actor,
        "document": doc_out,
        "bookmark": doc_out,
    }


def handle_personal_document_revisions(
    document_id: str,
    request_id: str,
    *,
    actor_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        get_document,
        list_document_revisions,
        normalize_actor_id,
    )

    actor = (actor_id or "").strip()
    if not actor:
        return error_response("forbidden_actor", "X-Actor-Id is required", request_id, 403)
    try:
        normalize_actor_id(actor)
    except ValueError as exc:
        return error_response("invalid_request", str(exc), request_id, 400)
    if get_document(actor, document_id) is None:
        return error_response("not_found", "文档不存在", request_id, 404)
    return 200, {
        "request_id": request_id,
        "ok": True,
        "actor_id": actor,
        "document_id": document_id,
        "revisions": list_document_revisions(actor, document_id),
    }


def _document_write_error(result: dict, request_id: str) -> tuple[int, dict]:
    code = str(result.get("error") or "update_failed")
    status = {"version_conflict": 409, "not_found": 404}.get(code, 400)
    status, payload = error_response(code, str(result.get("message") or code), request_id, status)
    if status == 409:
        payload["error"]["current_revision"] = result.get("current_revision")
    return status, payload


def handle_personal_document_delete(
    document_id: str,
    body: dict,
    request_id: str,
    *,
    actor_id: str | None = None,
) -> tuple[int, dict]:
    from react_agent.apps.docs_troubleshoot.personal_kb import delete_document

    actor, error = _require_actor(None, actor_id, request_id)
    if error is not None:
        return error
    revision = body.get("base_revision")
    if not document_id or type(revision) is not int or not 0 < revision <= 2**63 - 1:
        return error_response("invalid_request", "删除文档需要有效的文档 ID 和基准版本", request_id, 400)
    result = delete_document(actor, document_id, expected_revision=revision)
    if not result["ok"]:
        return _document_write_error(result, request_id)
    return 200, {"request_id": request_id, **result}


def handle_personal_document_restore(
    document_id: str,
    body: dict,
    request_id: str,
    *,
    actor_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        normalize_actor_id,
        restore_document_revision,
    )

    actor = _actor_from(body, actor_id)
    if not actor:
        return error_response("forbidden_actor", "X-Actor-Id is required", request_id, 403)
    try:
        normalize_actor_id(actor)
    except ValueError as exc:
        return error_response("invalid_request", str(exc), request_id, 400)
    source_revision = body.get("revision")
    expected_revision = body.get("base_revision", body.get("expected_revision"))
    if (
        isinstance(source_revision, bool)
        or not isinstance(source_revision, int)
        or not 0 < source_revision <= 2**63 - 1
        or isinstance(expected_revision, bool)
        or not isinstance(expected_revision, int)
        or expected_revision < 1
    ):
        return error_response(
            "invalid_request",
            "revision 与 base_revision 必须是有效修订号",
            request_id,
            400,
        )
    result = restore_document_revision(
        actor,
        document_id,
        source_revision=source_revision,
        expected_revision=expected_revision,
    )
    if not result.get("ok"):
        return _document_write_error(result, request_id)
    return 200, {
        "request_id": request_id,
        "ok": True,
        "actor_id": actor,
        "document": result["document"],
        "restored_from_revision": source_revision,
    }


def handle_personal_update(
    document_id: str,
    body: dict,
    request_id: str,
    *,
    actor_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Patch title / summary / body, or revise via requirement/message."""
    from react_agent.apps.docs_troubleshoot.personal_kb import (
        normalize_actor_id,
        revise_document,
        save_document,
    )

    actor = _actor_from(body, actor_id)
    if not actor:
        return error_response(
            "forbidden_actor",
            "X-Actor-Id is required",
            request_id,
            403,
        )
    try:
        normalize_actor_id(actor)
    except ValueError as exc:
        return error_response("invalid_request", str(exc), request_id, 400)

    did = (document_id or "").strip()
    if not did:
        return error_response("invalid_request", "document id required", request_id, 400)

    kwargs: dict[str, Any] = {}
    if "title" in body:
        kwargs["title"] = body.get("title")
    if "summary" in body:
        kwargs["summary"] = body.get("summary")
    if "body" in body:
        kwargs["body"] = body.get("body")
    if "keywords" in body:
        kwargs["keywords"] = body.get("keywords")
    if "tags" in body:
        kwargs["tags"] = body.get("tags")

    requirement = str(
        body.get("requirement") or body.get("message") or body.get("request") or ""
    ).strip()
    expected_revision = body.get("base_revision", body.get("expected_revision"))
    if expected_revision is not None and (
        isinstance(expected_revision, bool)
        or not isinstance(expected_revision, int)
        or expected_revision < 1
    ):
        return error_response(
            "invalid_request", "base_revision 必须是正整数", request_id, 400
        )

    if not kwargs and requirement:
        out = revise_document(
            actor,
            did,
            requirement=requirement,
            expected_revision=expected_revision,
        )
        if not out.get("ok"):
            return _document_write_error(out, request_id)
        document = out.get("document") or out.get("bookmark") or {}
        return 200, {
            "request_id": request_id,
            "ok": True,
            "actor_id": actor,
            "document": document,
            "bookmark": document,
            "revised": True,
            "message": out.get("message") or "已按要求更新文档",
        }

    if not kwargs:
        return error_response(
            "invalid_request",
            "provide title, summary, body, keywords, tags, and/or requirement",
            request_id,
            400,
        )

    out = save_document(
        actor, did, expected_revision=expected_revision, **kwargs
    )
    if not out.get("ok"):
        return _document_write_error(out, request_id)

    document = out.get("document") or out.get("bookmark") or {}
    return 200, {
        "request_id": request_id,
        "ok": True,
        "actor_id": actor,
        "document": document,
        "bookmark": document,
        "message": "已保存",
    }


def handle_personal_chat_workspace(
    request_id: str,
    *,
    actor_id: str | None = None,
    document_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Restore prefs + active session (+ session list) for one actor."""
    from react_agent.apps.docs_troubleshoot.personal_chat_store import (
        ensure_active_session,
        list_sessions,
        load_prefs,
        load_session,
        public_session,
        resolve_stored_prefs,
        update_prefs,
    )
    from react_agent.apps.docs_troubleshoot.personal_kb import get_document
    from react_agent.llm import list_selectable_models

    actor, err = _require_actor(None, actor_id, request_id)
    if err is not None:
        return err
    document_id = (document_id or "").strip() or None
    if document_id and get_document(actor, document_id) is None:
        return error_response("not_found", "文档不存在", request_id, 404)

    stored = load_prefs(actor)
    resolved = resolve_stored_prefs(stored, list_selectable_models())
    # Persist fallback so the next reload does not re-warn forever on the same miss.
    if resolved.get("model_fallback") or (
        resolved.get("provider") != stored.get("provider")
        or resolved.get("model") != stored.get("model")
        or resolved.get("thinking") != stored.get("thinking")
    ):
        update_prefs(
            actor,
            provider=resolved.get("provider"),
            model=resolved.get("model"),
            thinking=resolved.get("thinking"),
            touch_provider=True,
            touch_model=True,
            touch_thinking=True,
        )

    if document_id:
        sessions = list_sessions(actor, document_id=document_id)
        last_id = stored["document_sessions"].get(document_id)
        session = load_session(actor, last_id) if isinstance(last_id, str) else None
        if session is None or session.get("document_id") != document_id:
            session = load_session(actor, sessions[0]["id"]) if sessions else None
    else:
        session = ensure_active_session(actor)
        sessions = list_sessions(actor)
    return 200, {
        "request_id": request_id,
        "ok": True,
        "actor_id": actor,
        "prefs": {
            "provider": resolved.get("provider"),
            "model": resolved.get("model"),
            "thinking": resolved.get("thinking"),
            "last_session_id": (session or {}).get("id"),
        },
        "model_fallback": bool(resolved.get("model_fallback")),
        "prefs_warning": resolved.get("warning"),
        "session": public_session(session) if session is not None else None,
        "sessions": sessions,
    }


def handle_personal_chat_sessions_list(
    request_id: str,
    *,
    actor_id: str | None = None,
    document_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """List chat session summaries for the actor."""
    from react_agent.apps.docs_troubleshoot.personal_chat_store import list_sessions

    actor, err = _require_actor(None, actor_id, request_id)
    if err is not None:
        return err
    sessions = list_sessions(actor, document_id=(document_id or "").strip() or None)
    return 200, {
        "request_id": request_id,
        "ok": True,
        "actor_id": actor,
        "sessions": sessions,
    }


def handle_personal_chat_session_create(
    body: dict,
    request_id: str,
    *,
    actor_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Create a new empty chat session and make it active."""
    from react_agent.apps.docs_troubleshoot.personal_chat_store import (
        create_session,
        public_session,
    )
    from react_agent.apps.docs_troubleshoot.personal_kb import get_document

    actor, err = _require_actor(body, actor_id, request_id)
    if err is not None:
        return err
    title = body.get("title") if isinstance(body, dict) else None
    document_id = str(body.get("document_id") or "").strip() or None
    if document_id and get_document(actor, document_id) is None:
        return error_response("not_found", "文档不存在", request_id, 404)
    session = create_session(
        actor, title=str(title).strip() if isinstance(title, str) else None, document_id=document_id
    )
    return 200, {
        "request_id": request_id,
        "ok": True,
        "actor_id": actor,
        "session": public_session(session),
    }


def handle_personal_chat_session_get(
    session_id: str,
    request_id: str,
    *,
    actor_id: str | None = None,
    document_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Return one session including full messages for the thread UI."""
    from react_agent.apps.docs_troubleshoot.personal_chat_store import (
        activate_session,
        load_session,
        public_session,
    )

    actor, err = _require_actor(None, actor_id, request_id)
    if err is not None:
        return err
    sid = (session_id or "").strip()
    if not sid:
        return error_response("invalid_request", "session id required", request_id, 400)
    session = load_session(actor, sid)
    if session is None or (
        document_id is not None and session.get("document_id") != (document_id.strip() or None)
    ):
        return error_response("not_found", "会话不存在", request_id, 404)
    activate_session(actor, session)
    return 200, {
        "request_id": request_id,
        "ok": True,
        "actor_id": actor,
        "session": public_session(session),
    }


def handle_personal_chat_prefs_put(
    body: dict,
    request_id: str,
    *,
    actor_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Update and persist model/thinking prefs for the actor."""
    from react_agent.apps.docs_troubleshoot.personal_chat_store import (
        load_prefs,
        resolve_stored_prefs,
        update_prefs,
    )
    from react_agent.llm import list_selectable_models

    actor, err = _require_actor(body, actor_id, request_id)
    if err is not None:
        return err
    if not isinstance(body, dict):
        body = {}
    current = load_prefs(actor)
    candidate = {
        "provider": body.get("provider", current.get("provider")),
        "model": body.get("model", current.get("model")),
        "thinking": body.get("thinking", current.get("thinking")),
        "last_session_id": current.get("last_session_id"),
    }
    resolved = resolve_stored_prefs(candidate, list_selectable_models())
    saved = update_prefs(
        actor,
        provider=resolved.get("provider"),
        model=resolved.get("model"),
        thinking=resolved.get("thinking"),
        touch_provider=True,
        touch_model=True,
        touch_thinking=True,
    )
    return 200, {
        "request_id": request_id,
        "ok": True,
        "actor_id": actor,
        "prefs": {
            "provider": saved.get("provider"),
            "model": saved.get("model"),
            "thinking": saved.get("thinking"),
            "last_session_id": saved.get("last_session_id"),
        },
        "model_fallback": bool(resolved.get("model_fallback")),
        "prefs_warning": resolved.get("warning"),
    }
