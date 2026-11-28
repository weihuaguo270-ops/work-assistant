"""
LLM 调用封装 — 多 Provider 支持、配置驱动、零代码改动切换模型

用法：
    from react_agent.llm import LLM
    llm = LLM(provider="deepseek")      # 或 "openai" / "ollama" / "custom"
    reply = llm.chat(messages, tool_defs=...)

配置：
    默认从 llm_config.json 读取 provider 定义。
    可通过 LLM_PROVIDER 环境变量覆盖当前使用的 provider。

CLI 切换：
    export LLM_PROVIDER=openai
    python react_loop.py "你好"

    export LLM_PROVIDER=ollama
    python react_loop.py "你好"

自定义 API（通过环境变量）：
    export LLM_PROVIDER=custom
    export LLM_BASE_URL=https://api.xxx.com/v1
    export LLM_API_KEY=sk-xxx
    export LLM_MODEL=gpt-4o-mini
"""

import json
import os
import time
from contextvars import ContextVar
from typing import Any, Callable, Mapping, Optional

# Request-scoped metrics for personal KB runtime UI (no secrets).
_usage_acc: ContextVar[Optional[dict[str, Any]]] = ContextVar(
    "llm_usage_acc", default=None
)
_reasoning_observed: ContextVar[Optional[bool]] = ContextVar(
    "llm_reasoning_observed", default=None
)
_thinking_mode_observed: ContextVar[Optional[str]] = ContextVar(
    "llm_thinking_mode_observed", default=None
)
# "main" = agent dialogue request; "context_compress" = summarize/auto helper.
_llm_call_purpose: ContextVar[str] = ContextVar("llm_call_purpose", default="main")
_llm_call_step: ContextVar[Optional[int]] = ContextVar("llm_call_step", default=None)
_context_prepare_events: ContextVar[Optional[list]] = ContextVar(
    "llm_context_prepare_events", default=None
)


class LLMCancelled(Exception):
    """流式调用被调用方主动中止（例如客户端断开 SSE 连接）。

    刻意不继承 URLError/HTTPError：取消不是失败，上层需要区分「出错」与
    「用户已离开」，后者不应重试、不应上报为错误。
    """
from urllib import request as req
from urllib.error import URLError

# 查找 llm_config.json：包目录 → 项目根 → 当前工作目录 → example 模板
_pkg_dir = os.path.dirname(os.path.abspath(__file__))
_project_root = os.path.abspath(os.path.join(_pkg_dir, "..", ".."))
_candidates = [
    os.path.join(_pkg_dir, "llm_config.json"),
    os.path.join(_project_root, "llm_config.json"),
    os.path.join(os.getcwd(), "llm_config.json"),
    os.path.join(_project_root, "llm_config.example.json"),
    os.path.join(os.getcwd(), "llm_config.example.json"),
    os.path.join(_pkg_dir, "llm_config.example.json"),
]
CONFIG_FILE = next((p for p in _candidates if os.path.exists(p)), _candidates[0])


def _load_dotenv(override: bool = True) -> Optional[str]:
    """加载项目根目录 / 当前目录的 .env 到 os.environ。

    默认 override=True：让项目内 .env 覆盖系统/用户级环境变量。
    避免 Windows 用户环境里残留的旧 API Key 盖住 .env 中的有效 Key。
    """
    candidates = [
        os.path.join(os.getcwd(), ".env"),
        os.path.join(_project_root, ".env"),
        os.path.join(os.path.dirname(CONFIG_FILE), ".env"),
    ]
    seen = set()
    for path in candidates:
        path = os.path.abspath(path)
        if path in seen or not os.path.isfile(path):
            continue
        seen.add(path)
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                key, _, val = s.partition("=")
                key = key.strip()
                val = val.strip()
                if (val.startswith('"') and val.endswith('"')) or (
                    val.startswith("'") and val.endswith("'")
                ):
                    val = val[1:-1]
                if not key:
                    continue
                if override or key not in os.environ:
                    os.environ[key] = val
        return path
    return None


# 在解析 provider / 创建默认 LLM 之前加载 .env
_load_dotenv(override=True)

# 全局缓存，避免多次解析
_CONFIG: Optional[dict] = None


def _load_config() -> dict:
    global _CONFIG
    if _CONFIG is not None:
        return _CONFIG
    if not os.path.exists(CONFIG_FILE):
        raise FileNotFoundError(
            f"LLM 配置文件不存在: {CONFIG_FILE}\n"
            f"请复制 llm_config.json 模板并填写 API Key。"
        )
    with open(CONFIG_FILE, encoding="utf-8") as f:
        _CONFIG = json.load(f)
    return _CONFIG


def _resolve_provider(name: str) -> dict:
    """
    解析指定 provider 的配置，返回 {
        base_url, api_key, model, temperature, max_tokens
    }
    支持环境变量覆盖：base_url_env / api_key_env / model_env
    """
    config = _load_config()
    providers = config.get("providers", {})
    if name not in providers:
        available = ", ".join(providers.keys())
        raise ValueError(
            f"未知 provider: '{name}'。可用选项: {available}\n"
            f"可通过 LLM_PROVIDER 环境变量指定，或修改 llm_config.json 中的 default 字段。"
        )

    p = dict(providers[name])  # 浅拷贝

    # 解析 api_key：优先环境变量，没有则用配置文件中直接填的 api_key
    api_key_env = p.pop("api_key_env", "")
    direct_key = p.pop("api_key", "")
    if api_key_env:
        api_key = os.environ.get(api_key_env, direct_key if direct_key else "")
    else:
        api_key = direct_key
    p["api_key"] = api_key

    # 解析 base_url：支持环境变量覆盖
    base_url_env = p.pop("base_url_env", "")
    if base_url_env:
        p["base_url"] = os.environ.get(base_url_env, p.get("base_url", ""))

    # 解析 model：支持环境变量覆盖
    model_env = p.pop("model_env", "")
    if model_env:
        p["model"] = os.environ.get(model_env, p.get("model", ""))
    # 全局 LLM_MODEL 环境变量覆盖（不依赖配置文件）
    env_model = os.environ.get("LLM_MODEL", "")
    if env_model:
        p["model"] = env_model

    # 移除描述字段（非 payload 字段）
    p.pop("description", None)

    return p


def _list_providers() -> list[str]:
    """返回所有可用的 provider 名称"""
    config = _load_config()
    return list(config.get("providers", {}).keys())


# Retired request aliases → current callable id (+ optional thinking default).
# These must NOT appear in the selectable catalog.
_LEGACY_DEEPSEEK_MODELS = {
    "deepseek-chat": ("deepseek-flash", "disabled"),
    "deepseek-reasoner": ("deepseek-flash", "enabled"),
    "deepseek-v4-flash": ("deepseek-flash", None),
}

# Official DeepSeek Chat Completions catalog (display name + request id).
# Source of truth for the runtime picker — not a “recommended set” product feature.
_DEEPSEEK_MODEL_CATALOG: list[dict[str, str]] = [
    {"id": "deepseek-flash", "display_name": "DeepSeek-V4.1-Flash"},
    {"id": "deepseek-v4-pro", "display_name": "DeepSeek-V4-Pro"},
]


def _normalize_api_key(key: str) -> str:
    key = (key or "").strip().strip('"').strip("'")
    if key.lower().startswith("bearer "):
        key = key[7:].strip()
    return key


def _resolve_model_and_thinking(model: str) -> tuple[str, Optional[str]]:
    """返回 (model_id, thinking_type|None)。thinking 由 LLM_THINKING 可覆盖。"""
    model = (model or "").strip()
    thinking: Optional[str] = None
    legacy = _LEGACY_DEEPSEEK_MODELS.get(model)
    if legacy:
        model, legacy_thinking = legacy
        if legacy_thinking is not None:
            thinking = legacy_thinking
        print(f"[LLM] 旧模型名已映射为 {model} (thinking={thinking})")
    env_think = os.environ.get("LLM_THINKING", "").strip().lower()
    if env_think in ("enabled", "disabled", "on", "off", "1", "0"):
        thinking = {
            "enabled": "enabled",
            "on": "enabled",
            "1": "enabled",
            "disabled": "disabled",
            "off": "disabled",
            "0": "disabled",
        }[env_think]
    elif thinking is None and (
        model.startswith("deepseek-v4") or model == "deepseek-flash"
    ):
        # Default off for DeepSeek chat models — lowers tool multi-turn 400 risk.
        thinking = "disabled"
    return model, thinking


def _ollama_native_base(base_url: str) -> str:
    """Map OpenAI-compatible ``.../v1`` base to Ollama's native root."""
    text = (base_url or "").rstrip("/")
    if text.endswith("/v1"):
        text = text[:-3]
    return text.rstrip("/") or "http://localhost:11434"


def list_ollama_installed_models(base_url: str = "") -> list[str]:
    """Return locally installed Ollama model names (no secrets).

    Uses ``GET {native}/api/tags``. Failures yield an empty list so callers can
    fall back to the configured model. Tests monkeypatch this helper — never
    hit the network from default offline tests.
    """
    import urllib.error
    import urllib.request

    root = _ollama_native_base(base_url)
    url = f"{root}/api/tags"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        payload = json.loads(raw) if raw else {}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError):
        return []
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for item in models:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("model") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def _configured_model_entry(resolved: Mapping[str, Any]) -> Optional[dict[str, str]]:
    """Single catalog entry from the provider's configured default model id."""
    raw_model = str(resolved.get("model") or "").strip()
    if not raw_model:
        return None
    model_id, _ = _resolve_model_and_thinking(raw_model)
    if not model_id:
        return None
    if model_id in _LEGACY_DEEPSEEK_MODELS or model_id == "deepseek-v4-flash":
        model_id, _ = _resolve_model_and_thinking(model_id)
    if model_id in _LEGACY_DEEPSEEK_MODELS or model_id == "deepseek-v4-flash":
        return None
    return {"id": model_id, "display_name": model_id}


def _normalize_catalog_entry(raw: object) -> Optional[dict[str, str]]:
    if isinstance(raw, str):
        mid = raw.strip()
        if not mid:
            return None
        return {"id": mid, "display_name": mid}
    if not isinstance(raw, dict):
        return None
    mid = str(raw.get("id") or raw.get("model") or "").strip()
    if not mid:
        return None
    display = str(raw.get("display_name") or raw.get("label") or mid).strip() or mid
    return {"id": mid, "display_name": display}


def provider_model_catalog(provider: str, resolved: Mapping[str, Any]) -> list[dict[str, str]]:
    """Callable model directory for a credentialed provider (Codex-style).

    DeepSeek exposes the official Flash / Pro ids. Ollama lists installed local
    models. Other providers may declare ``models`` / ``model_catalog``; otherwise
    only the configured default model id is offered. Retired DeepSeek aliases are
    never listed.
    """
    name = (provider or "").strip().lower()
    declared = resolved.get("models") or resolved.get("model_catalog")
    if isinstance(declared, list) and declared:
        entries = [
            entry
            for entry in (_normalize_catalog_entry(item) for item in declared)
            if entry is not None
        ]
        # Still drop known retired DeepSeek aliases if someone lists them.
        return [
            entry
            for entry in entries
            if entry["id"] not in _LEGACY_DEEPSEEK_MODELS
            and entry["id"] != "deepseek-v4-flash"
        ]

    if name == "deepseek":
        return [dict(item) for item in _DEEPSEEK_MODEL_CATALOG]

    if name == "ollama":
        installed = list_ollama_installed_models(str(resolved.get("base_url") or ""))
        if installed:
            return [
                {"id": mid, "display_name": mid}
                for mid in installed
                if mid and mid.strip()
            ]
        # Tags failed or returned empty — keep the configured local model so the
        # provider is not dropped entirely (and DeepSeek is unaffected).
        fallback = _configured_model_entry(resolved)
        return [fallback] if fallback else []

    # Generic OpenAI-compatible provider: only the configured model, not a
    # fabricated multi-model “recommended” set.
    fallback = _configured_model_entry(resolved)
    return [fallback] if fallback else []


def _sanitize_messages(messages: list) -> list:
    """规范化 messages：None content→\"\"；保留 reasoning_content（DeepSeek thinking 多轮必需）。"""
    out = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        msg = dict(m)
        if msg.get("content") is None and not msg.get("tool_calls"):
            msg["content"] = ""
        out.append(msg)
    return out


def _http_error_detail(err: Exception) -> str:
    """尽量附带 HTTP 响应体，便于诊断 400 model / thinking 问题。"""
    from urllib.error import HTTPError

    if isinstance(err, HTTPError):
        body = ""
        try:
            raw = err.read()
            body = raw.decode("utf-8", errors="replace") if raw else ""
        except Exception:
            body = ""
        detail = f"HTTP Error {err.code}: {err.reason}"
        if body:
            detail = f"{detail} | {body[:500]}"
        return detail
    return str(err)


def _pricing_for_model(pricing: object, model: str) -> Mapping[str, object] | None:
    """Use a configured price only when it explicitly covers the resolved model."""
    if not isinstance(pricing, Mapping):
        return None
    models = pricing.get("models")
    if isinstance(models, list) and model not in models:
        return None
    if isinstance(models, tuple) and model not in models:
        return None
    if not isinstance(pricing.get("input_usd_per_million_tokens"), (int, float)):
        return None
    if not isinstance(pricing.get("output_usd_per_million_tokens"), (int, float)):
        return None
    return pricing


def begin_llm_turn_metrics() -> tuple[Any, Any, Any, Any]:
    """Start accumulating provider usage / reasoning for one agent turn."""
    from datetime import datetime, timezone

    usage_token = _usage_acc.set(
        {
            # Turn-cumulative consumption (all calls, including compress).
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "from_provider": False,
            # Last *main* agent request input only (never overwritten by compress).
            "last_main": None,
        }
    )
    reasoning_token = _reasoning_observed.set(None)
    mode_token = _thinking_mode_observed.set(None)
    prepare_token = _context_prepare_events.set([])
    return usage_token, reasoning_token, mode_token, prepare_token


def reset_llm_turn_metrics(tokens: tuple[Any, ...]) -> None:
    """Restore previous turn-metrics ContextVar bindings."""
    usage_token, reasoning_token, mode_token = tokens[0], tokens[1], tokens[2]
    _usage_acc.reset(usage_token)
    _reasoning_observed.reset(reasoning_token)
    _thinking_mode_observed.reset(mode_token)
    if len(tokens) > 3:
        _context_prepare_events.reset(tokens[3])


def set_llm_call_purpose(purpose: str) -> Any:
    """Bind call purpose for the current LLM request (``main`` / ``context_compress``)."""
    return _llm_call_purpose.set((purpose or "main").strip() or "main")


def reset_llm_call_purpose(token: Any) -> None:
    _llm_call_purpose.reset(token)


def set_llm_call_step(step: int | None) -> Any:
    return _llm_call_step.set(step)


def reset_llm_call_step(token: Any) -> None:
    _llm_call_step.reset(token)


def note_context_prepare(stats: dict[str, Any] | None) -> None:
    """Record one pre-request prepare/compress event for the active turn."""
    if not isinstance(stats, dict):
        return
    events = _context_prepare_events.get()
    if events is None:
        return
    events.append(dict(stats))


def snapshot_llm_turn_metrics() -> dict[str, Any]:
    """Secret-free snapshot of usage + whether reasoning was observed this turn."""
    from datetime import datetime, timezone

    acc = _usage_acc.get()
    usage = None
    usage_last_main = None
    if isinstance(acc, dict) and acc.get("from_provider"):
        usage = {
            "prompt_tokens": int(acc.get("prompt_tokens") or 0),
            "completion_tokens": int(acc.get("completion_tokens") or 0),
            "total_tokens": int(acc.get("total_tokens") or 0),
        }
        last = acc.get("last_main")
        if isinstance(last, dict) and last.get("prompt_tokens") is not None:
            usage_last_main = {
                "prompt_tokens": int(last.get("prompt_tokens") or 0),
                "at": last.get("at"),
                "step": last.get("step"),
                "purpose": "main",
            }
    events = list(_context_prepare_events.get() or [])
    compression = None
    if events:
        last_ev = events[-1]
        compression = {
            "occurred": bool(last_ev.get("occurred")),
            "strategy": last_ev.get("strategy"),
            "estimated_before": last_ev.get("estimated_before"),
            "estimated_after": last_ev.get("estimated_after"),
            "messages_removed": last_ev.get("messages_removed"),
            "approximate": True,
            "action": last_ev.get("action") or "",
            "events": events,
        }
    return {
        # Backward-compat alias: turn cumulative (NOT occupancy).
        "usage": usage,
        "usage_turn": usage,
        "usage_last_main": usage_last_main,
        "context_compression": compression,
        "thinking_observed": _reasoning_observed.get(),
        "thinking_mode": _thinking_mode_observed.get(),
    }


def _accumulate_turn_usage(usage: object) -> None:
    if not isinstance(usage, dict):
        return
    acc = _usage_acc.get()
    if not isinstance(acc, dict):
        return
    try:
        prompt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    except (TypeError, ValueError):
        prompt = 0
    try:
        completion = int(
            usage.get("completion_tokens") or usage.get("output_tokens") or 0
        )
    except (TypeError, ValueError):
        completion = 0
    try:
        total = int(usage.get("total_tokens") or 0)
    except (TypeError, ValueError):
        total = 0
    if total <= 0:
        total = prompt + completion
    if prompt <= 0 and completion <= 0 and total <= 0:
        return
    # Always accumulate turn consumption (incl. compress / finalize helpers).
    acc["prompt_tokens"] = int(acc.get("prompt_tokens") or 0) + max(prompt, 0)
    acc["completion_tokens"] = int(acc.get("completion_tokens") or 0) + max(
        completion, 0
    )
    acc["total_tokens"] = int(acc.get("total_tokens") or 0) + max(total, 0)
    acc["from_provider"] = True
    purpose = (_llm_call_purpose.get() or "main").strip() or "main"
    if purpose == "main" and prompt > 0:
        from datetime import datetime, timezone

        acc["last_main"] = {
            "prompt_tokens": max(prompt, 0),
            "at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "step": _llm_call_step.get(),
            "purpose": "main",
        }


def _note_assistant_reasoning(message: object) -> None:
    """Record whether ``reasoning_content`` appeared — never invent an effort tier."""
    if not isinstance(message, dict):
        return
    reasoning = message.get("reasoning_content")
    has_reasoning = bool(isinstance(reasoning, str) and reasoning.strip())
    # Also accept an explicit boolean marker some adapters may set.
    if message.get("thinking") is True or message.get("reasoning") is True:
        has_reasoning = True

    # Explicit provider effort fields may confirm acceptance; do not parse the
    # chain text to invent a level.
    mode: Optional[str] = None
    raw_effort = message.get("reasoning_effort")
    if raw_effort is not None and str(raw_effort).strip():
        mode = normalize_thinking_mode(raw_effort)
    raw_thinking = message.get("thinking")
    if mode is None and isinstance(raw_thinking, dict):
        effort = raw_thinking.get("reasoning_effort") or raw_thinking.get("effort")
        if effort is not None and str(effort).strip():
            mode = normalize_thinking_mode(effort)

    current = _reasoning_observed.get()
    if has_reasoning:
        _reasoning_observed.set(True)
        if mode and mode != "disabled":
            _thinking_mode_observed.set(mode)
    elif current is None:
        _reasoning_observed.set(False)
        if mode is not None:
            _thinking_mode_observed.set(mode)


def _record_usage(
    usage: object,
    *,
    pricing: Mapping[str, object] | None = None,
) -> None:
    """Forward provider token usage to the active RuntimeEpisode collector."""
    _accumulate_turn_usage(usage)
    if not isinstance(usage, dict):
        return
    try:
        from react_agent.harness.runtime.observability import current_runtime_metrics

        collector = current_runtime_metrics()
        if collector is not None:
            collector.record_usage(usage, pricing=pricing)
    except (ImportError, TypeError, ValueError):
        return


# DeepSeek provider catalog (Chat Completions thinking + reasoning_effort).
# Labels live here so the UI never hardcodes official Off/Low/High/Max copy.
_DEEPSEEK_THINKING_CATALOG: list[dict[str, Any]] = [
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


def _public_request_fields(raw: object) -> dict[str, Any]:
    """Keep only secret-free wire fields for catalog / runtime responses."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    thinking = raw.get("thinking")
    if isinstance(thinking, dict):
        tip = thinking.get("type")
        if tip is not None and str(tip).strip() != "":
            out["thinking"] = {"type": str(tip).strip()}
    elif isinstance(thinking, str) and thinking.strip():
        out["thinking"] = {"type": thinking.strip()}
    effort = raw.get("reasoning_effort")
    if effort is not None and str(effort).strip() != "":
        out["reasoning_effort"] = str(effort).strip()
    return out


def _normalize_thinking_option(raw: object) -> Optional[dict[str, Any]]:
    """Normalize one catalog thinking option (id + label + request fields)."""
    if not isinstance(raw, dict):
        return None
    oid = raw.get("id")
    if oid is None or str(oid).strip() == "":
        return None
    option_id = str(oid).strip()
    label = raw.get("label")
    label_text = str(label).strip() if label is not None else option_id
    request = _public_request_fields(raw.get("request") or raw.get("wire") or {})
    return {
        "id": option_id,
        "label": label_text or option_id,
        "request": request,
    }


def _capability_from_options(options: list[dict[str, Any]]) -> dict[str, Any]:
    clean = [opt for opt in (_normalize_thinking_option(o) for o in options) if opt]
    if not clean:
        return {
            "thinking_control": "none",
            "thinking_modes": [],
            "thinking_options": [],
        }
    return {
        "thinking_control": "levels",
        "thinking_modes": [opt["id"] for opt in clean],
        "thinking_options": clean,
    }


def _declared_thinking_catalog(declared: object) -> Optional[dict[str, Any]]:
    """Accept provider-config / fixture catalogs shaped like Codex model entries."""
    if declared is None:
        return None
    if isinstance(declared, list):
        return _capability_from_options(declared)
    if not isinstance(declared, dict):
        return None
    if declared.get("thinking_control") == "none":
        return {
            "thinking_control": "none",
            "thinking_modes": [],
            "thinking_options": [],
        }
    options = declared.get("thinking_options") or declared.get("options")
    if isinstance(options, list):
        return _capability_from_options(options)
    modes = declared.get("thinking_modes") or declared.get("modes")
    if isinstance(modes, list) and modes:
        # Modes without per-option request fields are ids only — no invented wire map.
        clean = []
        for mode in modes:
            mid = str(mode).strip()
            if not mid:
                continue
            clean.append({"id": mid, "label": mid, "request": {}})
        return _capability_from_options(clean)
    return None


def normalize_thinking_mode(value: object) -> Optional[str]:
    """Normalize UI/API aliases to a catalog option id when possible.

    DeepSeek compatibility: ``medium``/``xhigh`` → ``high``, ``minimal`` →
    ``low``, bare on/enabled → default effort ``high``. Unknown values return
    ``None`` (callers may still match raw ids against a catalog).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return "high" if value else "disabled"
    text = str(value).strip().lower()
    if not text:
        return None
    mapping = {
        "disabled": "disabled",
        "off": "disabled",
        "none": "disabled",
        "0": "disabled",
        "false": "disabled",
        "no": "disabled",
        "enabled": "high",
        "on": "high",
        "1": "high",
        "true": "high",
        "yes": "high",
        "low": "low",
        "minimal": "low",
        "medium": "high",
        "high": "high",
        "xhigh": "high",
        "max": "max",
        "ultra": "max",
    }
    return mapping.get(text)


def thinking_request_fields(
    mode: str,
    *,
    model: str = "",
    provider: str = "",
    options: list | None = None,
) -> dict[str, Any]:
    """Resolve wire fields from the model catalog option (not a base toggle)."""
    catalog = list(options) if options is not None else None
    if catalog is None:
        caps = thinking_capability_for(model, provider)
        catalog = list(caps.get("thinking_options") or [])
    canonical = normalize_thinking_mode(mode) or str(mode or "").strip().lower()
    for opt in catalog:
        if not isinstance(opt, dict):
            continue
        if opt.get("id") == canonical:
            return dict(opt.get("request") or {})
    return {}


def thinking_capability_for(
    model: str,
    provider: str = "",
    *,
    declared: object = None,
) -> dict[str, Any]:
    """Return thinking controls declared for this model (Codex-style catalog).

    Prefer an explicit provider/fixture ``declared`` catalog. Official DeepSeek
    models get the provider directory (Off/Low/High/Max → 关/低/高/最大 with
    ``thinking.type`` + ``reasoning_effort`` request fields). Models with no
    declaration (e.g. local qwen) expose no fake tiers.
    """
    from_declared = _declared_thinking_catalog(declared)
    if from_declared is not None:
        return from_declared

    model_l = (model or "").strip().lower()
    provider_l = (provider or "").strip().lower()
    if provider_l == "deepseek" or model_l.startswith("deepseek"):
        return _capability_from_options(_DEEPSEEK_THINKING_CATALOG)
    return {
        "thinking_control": "none",
        "thinking_modes": [],
        "thinking_options": [],
    }


class LLM:
    """LLM 调用封装，支持任意 OpenAI 兼容 API"""

    def __init__(self, provider: Optional[str] = None, *, retry_policy=None):
        """
        初始化 LLM 客户端。

        参数:
            provider: provider 名称（llm_config.json 中定义）。
                      默认从 LLM_PROVIDER 环境变量读取，仍为空则用配置中的 default。
        """
        config = _load_config()
        if provider is None:
            provider = os.environ.get("LLM_PROVIDER", config.get("default", "deepseek"))

        resolved = _resolve_provider(provider)
        self.base_url = resolved["base_url"].rstrip("/")
        self.api_key = _normalize_api_key(resolved["api_key"])
        model, thinking = _resolve_model_and_thinking(resolved.get("model", ""))
        self.model = model
        self.pricing = _pricing_for_model(resolved.get("pricing"), model)
        declared = (
            resolved.get("thinking")
            or resolved.get("thinking_catalog")
            or resolved.get("thinking_options")
        )
        caps = thinking_capability_for(model, provider, declared=declared)
        modes = list(caps.get("thinking_modes") or [])
        mode = normalize_thinking_mode(thinking) if thinking is not None else None
        if mode and modes and mode not in modes:
            mode = None
        self.thinking = mode
        self.thinking_options = list(caps.get("thinking_options") or [])
        self.temperature = resolved.get("temperature", 0.7)
        self.max_tokens = resolved.get("max_tokens", 2000)
        self.provider_name = provider
        from react_agent.harness.runtime import RetryPolicy

        self.retry_policy = retry_policy or RetryPolicy(
            max_attempts=3,
            base_delay=1.0,
            max_delay=10.0,
            total_budget_seconds=60.0,
        )

        # 检查 API Key（仅对需要 key 的 provider 检查）
        needs_key = provider != "ollama"  # Ollama 本地不需要 key
        if needs_key and not self.api_key.strip():
            print(f"[!] 没有配置 {provider} 的 API Key。")
            print(f"    方式一：设置环境变量")
            print(f"      Windows: set {config['providers'][provider]['api_key_env']}=sk-xxx")
            print(f"      Linux:   export {config['providers'][provider]['api_key_env']}=sk-xxx")
            print(f"    方式二：请在 llm_config.json 中对应的 provider 下设置 api_key 字段")
            print()

    def build_payload(
        self,
        messages: list,
        tool_defs: Optional[list] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> dict:
        """构造 chat/completions 请求体（供测试与调用共用）。"""
        payload = {
            "model": self.model,
            "messages": _sanitize_messages(messages),
            "temperature": temperature if temperature is not None else self.temperature,
            "max_tokens": max_tokens if max_tokens is not None else self.max_tokens,
        }
        # 空列表表示「本步禁用工具」；勿发送 tools:[]（部分 API 会 400）
        if tool_defs:
            payload["tools"] = tool_defs
            payload["tool_choice"] = "auto"
        # Emit only wire fields declared on the selected catalog option.
        if self.thinking is not None and str(self.thinking).strip() != "":
            fields = thinking_request_fields(
                str(self.thinking),
                model=getattr(self, "model", "") or "",
                provider=getattr(self, "provider_name", "") or "",
                options=getattr(self, "thinking_options", None),
            )
            if fields:
                payload.update(fields)
        return payload

    def chat(self, messages: list, tool_defs: Optional[list] = None,
             temperature: Optional[float] = None,
             max_tokens: Optional[int] = None,
             max_retries: Optional[int] = None,
             on_delta: Optional[Callable[[str], None]] = None,
             retry_policy=None) -> dict:
        """
        调用 LLM chat/completions API。

        参数:
            messages: 消息列表 [{"role": "...", "content": "..."}, ...]
            tool_defs: 工具定义列表（OpenAI Function Calling 格式）
            temperature: 覆盖配置中的 temperature
            max_tokens: 覆盖配置中的 max_tokens
            max_retries: 兼容用的失败重试次数覆盖；省略时使用 ``retry_policy``
            on_delta: 提供时走流式（``stream: true``），每收到一段增量正文即回调。
                      回调抛出的异常会直接向上传播（用于取消）。
            retry_policy: 非流式调用使用的 Harness RetryPolicy；流式调用忽略它。

        返回:
            LLM 返回的消息对象 {"role": "assistant", "content": "...", "tool_calls": [...]}
        """
        from urllib.error import HTTPError

        payload = self.build_payload(messages, tool_defs, temperature, max_tokens)
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Content-Type": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        if on_delta is not None:
            # 流式路径不做自动重试：部分内容已交付给调用方，重试会重复输出。
            payload["stream"] = True
            # Ask OpenAI-compatible providers to emit a final usage chunk.
            # Ollama may reject unknown stream_options.
            if self.provider_name != "ollama":
                payload["stream_options"] = {"include_usage": True}
            try:
                message = self._chat_stream(url, headers, payload, on_delta)
                _note_assistant_reasoning(message)
                return message
            except Exception as e:  # noqa: BLE001 - 取消异常需原样上抛
                from urllib.error import HTTPError as _HE

                if isinstance(e, _HE):
                    return {"role": "assistant", "content": f"LLM调用失败: {_http_error_detail(e)}", "provider_error": True}
                if isinstance(e, URLError):
                    return {"role": "assistant", "content": f"LLM调用失败: {e}", "provider_error": True}
                raise

        body = json.dumps(payload).encode("utf-8")

        def _do_request():
            # 每次重试新建 Request（避免已读 body / 连接状态问题）
            r = req.Request(url, data=body, headers=headers, method="POST")
            try:
                with req.urlopen(r, timeout=60) as resp:
                    result = json.loads(resp.read().decode("utf-8"))
                    _record_usage(result.get("usage"), pricing=self.pricing)
                    message = result["choices"][0]["message"]
                    _note_assistant_reasoning(message)
                    return message
            except HTTPError as e:
                # 包装为带响应体的 URLError，便于 classify / 上层展示
                raise URLError(_http_error_detail(e)) from e

        policy = retry_policy or self.retry_policy
        if max_retries is not None:
            policy = policy.with_max_attempts(max_retries + 1)
        try:
            return policy.run(
                _do_request,
                on_retry=lambda a, m, w, c, e: print(
                    f"  [重试] {a}/{m} ({c}) 等待 {w:.0f}s"
                ),
            )
        except URLError as e:
            return {"role": "assistant", "content": f"LLM调用失败: {e}", "provider_error": True}
        except json.JSONDecodeError as e:
            return {"role": "assistant", "content": f"解析LLM返回失败: {e}", "provider_error": True}
        except Exception as e:
            return {"role": "assistant", "content": f"LLM调用异常: {e}", "provider_error": True}

    def _chat_stream(self, url: str, headers: dict, payload: dict,
                     on_delta: Callable[[str], None]) -> dict:
        """流式请求：解析 SSE 增量，拼接正文与 tool_calls 分片。"""
        body = json.dumps(payload).encode("utf-8")
        r = req.Request(url, data=body, headers=headers, method="POST")
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_fragments: dict[int, dict] = {}
        usage: dict | None = None
        with req.urlopen(r, timeout=120) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if isinstance(chunk.get("usage"), dict):
                    usage = chunk["usage"]
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                piece = delta.get("content")
                if piece:
                    content_parts.append(piece)
                    on_delta(piece)  # 取消异常由此向上传播
                if delta.get("reasoning_content"):
                    reasoning_parts.append(delta["reasoning_content"])
                for frag in delta.get("tool_calls") or []:
                    idx = frag.get("index")
                    if idx is None:
                        idx = 0
                    slot = tool_fragments.setdefault(
                        idx, {"id": "", "name": "", "arguments": ""}
                    )
                    if frag.get("id"):
                        slot["id"] = frag["id"]
                    fn = frag.get("function") or {}
                    if fn.get("name"):
                        slot["name"] = fn["name"]
                    if fn.get("arguments"):
                        slot["arguments"] += fn["arguments"]

        _record_usage(usage, pricing=self.pricing)
        message: dict = {"role": "assistant", "content": "".join(content_parts)}
        if reasoning_parts:
            message["reasoning_content"] = "".join(reasoning_parts)
        if tool_fragments:
            message["tool_calls"] = [
                {
                    "id": slot["id"] or f"call_{idx}",
                    "type": "function",
                    "function": {
                        "name": slot["name"],
                        "arguments": slot["arguments"] or "{}",
                    },
                }
                for idx, slot in sorted(tool_fragments.items())
            ]
        return message

    def __repr__(self) -> str:
        return f"LLM(provider={self.provider_name}, model={self.model})"


# ===== 全局默认实例 =====
# 模块加载时自动创建，供 react_loop.py 等模块直接使用。
# 用户可通过 LLM_PROVIDER 环境变量切换默认 provider，
# 或手动创建 LLM(provider="openai") 使用不同模型。
# CI 等场景：.env / Secret 可能在首次 import 之后才就绪，用 get_default_llm() 懒加载。
try:
    LLM_DEFAULT = LLM()
except (FileNotFoundError, ValueError) as e:
    print(f"[警告] LLM 初始化失败: {e}")
    LLM_DEFAULT = None


def get_default_llm(force_reload: bool = False) -> LLM:
    """返回可用的默认 LLM；必要时在运行时重新初始化（读取当前环境变量）。"""
    global LLM_DEFAULT
    if force_reload or LLM_DEFAULT is None:
        LLM_DEFAULT = LLM()
    elif not (LLM_DEFAULT.api_key or "").strip() and LLM_DEFAULT.provider_name != "ollama":
        LLM_DEFAULT = LLM(provider=LLM_DEFAULT.provider_name)
    return LLM_DEFAULT


def is_llm_configured() -> bool:
    """True when the shared llm_config / LLM_PROVIDER setup can drive react_loop.

    Ollama needs no API key. Other providers need a non-empty key from env or
    llm_config.json. Callers that must stay offline (CI) should set
    ``REACT_AGENT_SERVER_LLM=0`` explicitly — that forces False without
    probing keys.
    """
    forced = os.environ.get("REACT_AGENT_SERVER_LLM", "").strip().lower()
    if forced in ("0", "false", "no", "off"):
        return False
    try:
        llm = get_default_llm()
    except Exception:
        return False
    if llm is None:
        return False
    if getattr(llm, "provider_name", "") == "ollama":
        return True
    return bool((getattr(llm, "api_key", None) or "").strip())


def _server_llm_forced_off() -> bool:
    forced = os.environ.get("REACT_AGENT_SERVER_LLM", "").strip().lower()
    return forced in ("0", "false", "no", "off")


def normalize_thinking_flag(value: object) -> Optional[str]:
    """Map request/UI values to ``enabled`` / ``disabled``; ``None`` if unset/empty."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "enabled" if value else "disabled"
    text = str(value).strip().lower()
    if not text:
        return None
    if text in ("enabled", "on", "1", "true", "yes"):
        return "enabled"
    if text in ("disabled", "off", "0", "false", "no"):
        return "disabled"
    return None


def list_selectable_models() -> list[dict]:
    """Secret-free callable model directory for credentialed providers.

    Each item includes ``provider``, request ``model`` id, ``display_name``, and
    that model's thinking catalog fields. Missing API keys omit the provider
    (ollama is allowed without a key). Forced offline
    (``REACT_AGENT_SERVER_LLM=0``) yields an empty list. Retired DeepSeek
    aliases are never listed.
    """
    if _server_llm_forced_off():
        return []
    try:
        config = _load_config()
    except Exception:
        return []

    items: list[dict] = []
    for name in config.get("providers", {}) or {}:
        try:
            resolved = _resolve_provider(name)
        except Exception:
            continue
        key = _normalize_api_key(resolved.get("api_key", ""))
        if name != "ollama" and not key:
            continue
        catalog = provider_model_catalog(name, resolved)
        if not catalog:
            continue
        # Provider-level thinking declaration applies when a model has none of
        # its own; DeepSeek models use the built-in capability map.
        declared = (
            resolved.get("thinking")
            or resolved.get("thinking_catalog")
            or resolved.get("thinking_options")
        )
        for entry in catalog:
            model_id = entry["id"]
            caps = thinking_capability_for(model_id, name, declared=declared)
            items.append(
                {
                    "provider": name,
                    "model": model_id,
                    "display_name": entry["display_name"],
                    "thinking_control": caps["thinking_control"],
                    "thinking_modes": list(caps["thinking_modes"]),
                    "thinking_options": list(caps.get("thinking_options") or []),
                }
            )
    return items


def _find_selectable_model(
    selectable: list[dict],
    *,
    provider: Optional[str] = None,
    model: Optional[str] = None,
) -> Optional[dict]:
    provider_name = (provider or "").strip() or None
    model_name = (model or "").strip() or None
    resolved_model = None
    if model_name:
        resolved_model, _ = _resolve_model_and_thinking(model_name)

    matches = selectable
    if provider_name:
        matches = [item for item in matches if item.get("provider") == provider_name]
    if model_name:
        matches = [
            item
            for item in matches
            if item.get("model") == model_name
            or (resolved_model and item.get("model") == resolved_model)
        ]
    return matches[0] if matches else None


def build_session_llm(
    *,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    thinking: object = None,
) -> "LLM":
    """Build a request-scoped LLM from selectable config entries.

    Does not write ``llm_config.json`` or environment variables. Raises
    ``ValueError`` when the requested provider/model is not selectable or
    thinking is not a valid on/off flag.
    """
    selectable = list_selectable_models()
    if not selectable:
        raise ValueError("no selectable models configured")

    provider_name = (provider or "").strip() or None
    model_name = (model or "").strip() or None
    chosen: Optional[dict] = None

    if provider_name or model_name:
        chosen = _find_selectable_model(
            selectable, provider=provider_name, model=model_name
        )
        if chosen is None:
            if provider_name and model_name:
                raise ValueError(
                    f"model {model_name!r} is not available for provider {provider_name}"
                )
            if provider_name:
                raise ValueError(f"provider not available: {provider_name}")
            raise ValueError(f"model not available: {model_name}")
    else:
        try:
            default_llm = get_default_llm()
        except Exception:
            default_llm = None
        default_provider = getattr(default_llm, "provider_name", None) if default_llm else None
        default_model = getattr(default_llm, "model", None) if default_llm else None
        chosen = _find_selectable_model(
            selectable, provider=default_provider, model=default_model
        )
        if chosen is None and default_provider:
            chosen = _find_selectable_model(selectable, provider=default_provider)
        if chosen is None:
            chosen = selectable[0]

    assert chosen is not None
    llm = LLM(provider=chosen["provider"])
    llm.model = chosen["model"]

    # Prefer the selectable catalog entry (fixture / provider directory).
    caps = {
        "thinking_control": chosen.get("thinking_control") or "none",
        "thinking_modes": list(chosen.get("thinking_modes") or []),
        "thinking_options": list(chosen.get("thinking_options") or []),
    }
    if not caps["thinking_modes"] and not caps["thinking_options"]:
        caps = thinking_capability_for(llm.model, chosen["provider"])
    llm.thinking_options = list(caps.get("thinking_options") or [])
    modes = list(caps.get("thinking_modes") or [])
    if thinking is not None and str(thinking).strip() != "":
        if caps.get("thinking_control") == "none" or not modes:
            raise ValueError(
                f"model {llm.model!r} does not support thinking controls"
            )
        raw = str(thinking).strip()
        mode = normalize_thinking_mode(raw)
        if mode is None:
            mode = raw.lower()
        if mode not in modes:
            raise ValueError(
                f"thinking mode {raw!r} is not supported by model {llm.model!r}"
            )
        llm.thinking = mode
    elif caps.get("thinking_control") == "none":
        # Do not invent a forced on/off default for models without the API.
        llm.thinking = None
    return llm


def _display_name_for_model(provider: str, model: str) -> Optional[str]:
    """Best-effort display name when the catalog entry is not yet listed."""
    mid = (model or "").strip()
    if not mid:
        return None
    provider_l = (provider or "").strip().lower()
    if provider_l == "deepseek" or mid.startswith("deepseek"):
        for entry in _DEEPSEEK_MODEL_CATALOG:
            if entry["id"] == mid:
                return entry["display_name"]
    return mid


def public_runtime_info(
    *,
    messages: list | None = None,
    tool_defs: list | None = None,
    include_context_estimate: bool = False,
    llm: Optional["LLM"] = None,
    usage: dict | None = None,
    usage_turn: dict | None = None,
    usage_last_main: dict | None = None,
    context_compression: dict | None = None,
    thinking_observed: bool | None = None,
    thinking_mode: str | None = None,
) -> dict:
    """Secret-free LLM / context fields for ``/v1/info`` and chat responses.

    Never includes API keys, base URLs with credentials, or raw config paths.

    Context occupancy fields (do not confuse with turn consumption):
    - ``context_input_estimated``: pre-send character heuristic for the request
      copy (messages + tool defs). Always approximate when set.
    - ``context_input_last``: provider ``prompt_tokens`` of the last *main*
      agent call only (not compress helpers, not completion tokens).
    - ``usage`` / ``usage_turn``: cumulative turn consumption (all calls).
    - ``workspace_input_budget``: CONTEXT max − output reserve (not a model
      window). ``model_context_window`` is only set from a trusted catalog
      field — never invented.
    """
    available_models = list_selectable_models()
    # Callable default under current credentials — not "catalog non-empty".
    llm_available = is_llm_configured()

    workspace_budget: int | None = None
    output_reserve: int | None = None
    try:
        from react_agent.context import CONTEXT

        workspace_budget = int(getattr(CONTEXT, "workspace_input_budget", 0) or 0) or None
        output_reserve = int(getattr(CONTEXT, "reserve_tokens", 0) or 0) or None
        # Legacy field: keep workspace max for older UI, but label the source.
        legacy_window = int(getattr(CONTEXT, "max_tokens", 0) or 0) or None
    except Exception:
        workspace_budget = None
        output_reserve = None
        legacy_window = None

    info: dict = {
        "llm_available": llm_available,
        "provider": None,
        "model": None,
        "display_name": None,
        # Accepted sent level on a turn; never invent from reasoning text.
        "thinking": None,
        "thinking_requested": None,
        "thinking_observed": None,
        "thinking_control": "none",
        "thinking_modes": [],
        "thinking_options": [],
        # Denominators — model window only when catalog provides it (never guess).
        "model_context_window": None,
        "workspace_input_budget": workspace_budget,
        "output_reserve_tokens": output_reserve,
        "effective_input_budget": workspace_budget,
        "effective_input_budget_source": (
            "workspace_budget" if workspace_budget else None
        ),
        # Legacy alias kept for older clients; NOT a trusted model window.
        "context_window": legacy_window,
        "context_window_source": "workspace_budget" if legacy_window else None,
        # Occupancy (pre-send estimate / last main prompt) — never turn totals.
        "context_input_estimated": None,
        "context_input_approximate": True,
        "context_input_estimate_label": "上次发送前估算",
        "context_input_estimate_note": None,
        "context_input_last": None,
        "context_input_last_at": None,
        "context_input_last_step": None,
        # Legacy names: mapped to estimate for occupancy, not usage.total.
        "context_tokens_used": None,
        "context_tokens_estimated": None,
        "context_tokens_approximate": True,
        "usage": None,
        "usage_turn": None,
        "usage_last_main": None,
        "context_compression": None,
        "available_models": available_models,
    }

    active = llm
    if active is None and llm_available:
        try:
            active = get_default_llm()
        except Exception:
            active = None
        if active is not None and available_models:
            names = {item["provider"] for item in available_models}
            if getattr(active, "provider_name", None) not in names:
                # Prefer a catalog entry when the directory is ready; otherwise
                # keep the credentialed default so llm_available stays meaningful.
                try:
                    active = build_session_llm(provider=available_models[0]["provider"])
                except Exception:
                    pass

    requested: Optional[str] = None
    if active is not None and llm_available:
        provider = (getattr(active, "provider_name", None) or "").strip() or None
        model = (getattr(active, "model", None) or "").strip() or None
        if model:
            model, _ = _resolve_model_and_thinking(model)
        info["provider"] = provider
        info["model"] = model
        match = next(
            (
                item
                for item in available_models
                if item.get("provider") == provider and item.get("model") == model
            ),
            None,
        )
        if match is not None:
            caps = {
                "thinking_control": match.get("thinking_control") or "none",
                "thinking_modes": list(match.get("thinking_modes") or []),
                "thinking_options": list(match.get("thinking_options") or []),
            }
            info["display_name"] = match.get("display_name") or model
            # Only trust an explicit catalog window — never invent one.
            raw_win = match.get("context_window") or match.get("context_window_tokens")
            try:
                win = int(raw_win) if raw_win is not None else None
            except (TypeError, ValueError):
                win = None
            if win and win > 0:
                info["model_context_window"] = win
                # Effective = min(model_window - reserve, workspace) when both known.
                reserve = int(output_reserve or 0)
                model_input = max(win - reserve, 0)
                if workspace_budget:
                    effective = min(model_input, int(workspace_budget))
                    # Single deduction of reserve already applied to model_input;
                    # workspace_budget is already net of reserve.
                    info["effective_input_budget"] = effective
                    info["effective_input_budget_source"] = (
                        "model_window"
                        if effective == model_input
                        else "workspace_budget"
                    )
                else:
                    info["effective_input_budget"] = model_input
                    info["effective_input_budget_source"] = "model_window"
        else:
            caps = thinking_capability_for(model or "", provider or "")
            info["display_name"] = _display_name_for_model(provider or "", model or "")
        info["thinking_control"] = caps["thinking_control"]
        info["thinking_modes"] = list(caps["thinking_modes"])
        info["thinking_options"] = list(caps.get("thinking_options") or [])
        raw_requested = getattr(active, "thinking", None)
        if raw_requested and raw_requested in (caps.get("thinking_modes") or []):
            requested = str(raw_requested)
            info["thinking_requested"] = requested

    # Chat turns pass ``messages``; /v1/info does not. Surface the accepted
    # sent level for the turn — never invent a tier from reasoning text.
    turn_report = (
        messages is not None
        or thinking_observed is not None
        or usage is not None
        or usage_turn is not None
        or usage_last_main is not None
        or (thinking_mode is not None and str(thinking_mode).strip() != "")
    )
    if turn_report and requested:
        info["thinking"] = requested
    if thinking_observed is True:
        info["thinking_observed"] = True
    elif thinking_observed is False:
        info["thinking_observed"] = False

    def _norm_usage(raw: dict | None) -> dict | None:
        if not isinstance(raw, dict):
            return None
        try:
            prompt = int(raw.get("prompt_tokens") or raw.get("input_tokens") or 0)
        except (TypeError, ValueError):
            prompt = 0
        try:
            completion = int(
                raw.get("completion_tokens") or raw.get("output_tokens") or 0
            )
        except (TypeError, ValueError):
            completion = 0
        try:
            total = int(raw.get("total_tokens") or 0)
        except (TypeError, ValueError):
            total = 0
        if total <= 0:
            total = prompt + completion
        if total <= 0 and prompt <= 0 and completion <= 0:
            return None
        return {
            "prompt_tokens": max(prompt, 0),
            "completion_tokens": max(completion, 0),
            "total_tokens": max(total, 0),
        }

    turn_payload = _norm_usage(usage_turn if usage_turn is not None else usage)
    if turn_payload:
        info["usage"] = turn_payload
        info["usage_turn"] = turn_payload

    last_main = usage_last_main if isinstance(usage_last_main, dict) else None
    if last_main and last_main.get("prompt_tokens") is not None:
        try:
            last_prompt = int(last_main.get("prompt_tokens") or 0)
        except (TypeError, ValueError):
            last_prompt = 0
        if last_prompt > 0:
            info["context_input_last"] = last_prompt
            info["context_input_last_at"] = last_main.get("at")
            info["context_input_last_step"] = last_main.get("step")
            info["usage_last_main"] = {
                "prompt_tokens": last_prompt,
                "at": last_main.get("at"),
                "step": last_main.get("step"),
                "purpose": "main",
            }

    if isinstance(context_compression, dict):
        info["context_compression"] = context_compression

    # Pre-send estimate from the prepared request copy (messages + tool defs).
    if include_context_estimate and messages is not None:
        try:
            from react_agent.context import estimate_request_tokens

            est = estimate_request_tokens(messages, tool_defs)
            estimated = int(est.get("estimated_tokens") or 0)
            info["context_input_estimated"] = estimated
            info["context_input_approximate"] = True
            info["context_input_estimate_note"] = est.get("unmeasured_note")
            # Legacy occupancy fields track the estimate — never turn totals.
            info["context_tokens_estimated"] = estimated
            info["context_tokens_used"] = estimated
            info["context_tokens_approximate"] = True
        except Exception:
            info["context_input_estimated"] = None
            info["context_tokens_estimated"] = None
            info["context_tokens_used"] = None
            info["context_tokens_approximate"] = True

    return info


def list_providers() -> list[str]:
    """列出所有可用的 provider 名称"""
    return _list_providers()
