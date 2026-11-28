"""Offline LLM payload / DeepSeek model migration guards."""
from __future__ import annotations

from react_agent.llm import (
    LLM,
    _resolve_model_and_thinking,
    _sanitize_messages,
    public_runtime_info,
)
from react_agent.resilience import ErrorCategory, classify_error


def test_public_runtime_info_omits_secrets_when_llm_forced_off(monkeypatch):
    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "0")
    info = public_runtime_info(
        messages=[{"role": "user", "content": "你好"}],
        include_context_estimate=True,
    )
    assert info["llm_available"] is False
    assert info["provider"] is None
    assert info["model"] is None
    assert info["thinking"] is None
    assert info["thinking_observed"] is None
    assert info["available_models"] == []
    assert info["usage"] is None
    assert "api_key" not in info
    assert "base_url" not in info
    dumped = str(info)
    assert "sk-" not in dumped
    assert info["context_tokens_approximate"] is True
    assert isinstance(info["context_tokens_used"], int)
    assert info["context_window"] is None or isinstance(info["context_window"], int)


def test_public_runtime_info_does_not_invent_live_thinking(monkeypatch):
    class _Fake:
        provider_name = "deepseek"
        model = "deepseek-flash"
        thinking = "disabled"
        api_key = "sk-should-never-leak"

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    monkeypatch.setattr(
        "react_agent.llm.list_selectable_models",
        lambda: [
            {
                "provider": "deepseek",
                "model": "deepseek-flash",
                "thinking_control": "levels",
                "thinking_modes": ["disabled", "low", "high", "max"],
                "thinking_options": [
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
                ],
            }
        ],
    )
    monkeypatch.setattr("react_agent.llm.get_default_llm", lambda: _Fake())
    info = public_runtime_info()
    assert info["llm_available"] is True
    assert info["provider"] == "deepseek"
    assert info["model"] == "deepseek-flash"
    # /v1/info has no completed turn — do not copy defaults into live thinking.
    assert info["thinking"] is None
    assert info["thinking_observed"] is None
    assert info["thinking_requested"] == "disabled"
    assert info["thinking_control"] == "levels"
    assert [o["label"] for o in info["thinking_options"]] == ["关", "低", "高", "最大"]
    assert info["thinking_options"][0]["request"]["reasoning_effort"] == "none"
    assert info["context_tokens_used"] is None
    assert info["usage"] is None
    assert "api_key" not in info
    assert "sk-should-never-leak" not in str(info)


def test_public_runtime_info_separates_turn_usage_from_occupancy(monkeypatch):
    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "0")
    info = public_runtime_info(
        messages=[{"role": "user", "content": "hello " * 200}],
        include_context_estimate=True,
        usage={
            "prompt_tokens": 120,
            "completion_tokens": 40,
            "total_tokens": 160,
        },
        usage_turn={
            "prompt_tokens": 120,
            "completion_tokens": 40,
            "total_tokens": 160,
        },
        usage_last_main={
            "prompt_tokens": 95,
            "at": "2026-01-01T00:00:00Z",
            "step": 2,
        },
        thinking_observed=True,
    )
    # Turn cumulative is spend — not occupancy.
    assert info["usage"] == {
        "prompt_tokens": 120,
        "completion_tokens": 40,
        "total_tokens": 160,
    }
    assert info["usage_turn"]["total_tokens"] == 160
    assert info["usage_last_main"]["prompt_tokens"] == 95
    assert info["context_input_last"] == 95
    # Occupancy is the pre-send estimate (approximate), never turn total 160.
    assert isinstance(info["context_input_estimated"], int)
    assert info["context_input_estimated"] > 0
    assert info["context_input_estimated"] != 160
    assert info["context_tokens_approximate"] is True
    assert info["context_input_approximate"] is True
    assert info["context_tokens_used"] == info["context_input_estimated"]
    assert info["workspace_input_budget"] is None or isinstance(
        info["workspace_input_budget"], int
    )
    assert info["effective_input_budget_source"] in (
        None,
        "workspace_budget",
        "model_window",
    )
    # No session level was sent — do not invent intensity from the chain.
    assert info["thinking"] is None
    assert info["thinking_observed"] is True


def test_public_runtime_info_missing_usage_keeps_occupancy_estimate(monkeypatch):
    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "0")
    info = public_runtime_info(
        messages=[{"role": "user", "content": "短问"}],
        include_context_estimate=True,
    )
    assert info["usage"] is None
    assert info["usage_last_main"] is None
    assert info["context_input_last"] is None
    assert isinstance(info["context_input_estimated"], int)
    assert info["context_input_approximate"] is True


def test_list_selectable_models_skips_providers_without_keys(monkeypatch):
    from react_agent.llm import list_selectable_models

    monkeypatch.delenv("REACT_AGENT_SERVER_LLM", raising=False)
    monkeypatch.setattr(
        "react_agent.llm.list_ollama_installed_models",
        lambda base_url="": ["qwen2.5:7b", "llama3.2:3b"],
    )
    monkeypatch.setattr(
        "react_agent.llm._load_config",
        lambda: {
            "default": "deepseek",
            "providers": {
                "deepseek": {
                    "base_url": "https://api.deepseek.com",
                    "api_key": "sk-live",
                    "model": "deepseek-v4-flash",
                },
                "openai": {
                    "base_url": "https://api.openai.com/v1",
                    "api_key": "",
                    "model": "gpt-4o-mini",
                },
                "ollama": {
                    "base_url": "http://localhost:11434/v1",
                    "api_key": "",
                    "model": "qwen2.5:7b",
                },
            },
        },
    )
    items = list_selectable_models()
    providers = {item["provider"] for item in items}
    assert "deepseek" in providers
    assert "ollama" in providers
    assert "openai" not in providers
    assert all("api_key" not in item for item in items)
    assert all("base_url" not in item for item in items)

    deepseek_items = [item for item in items if item["provider"] == "deepseek"]
    assert [item["model"] for item in deepseek_items] == [
        "deepseek-flash",
        "deepseek-v4-pro",
    ]
    assert [item["display_name"] for item in deepseek_items] == [
        "DeepSeek-V4.1-Flash",
        "DeepSeek-V4-Pro",
    ]
    assert "deepseek-v4-flash" not in [item["model"] for item in items]
    deepseek_opts = deepseek_items[0]["thinking_options"]
    assert deepseek_items[0]["thinking_control"] == "levels"
    assert [o["id"] for o in deepseek_opts] == ["disabled", "low", "high", "max"]
    assert [o["label"] for o in deepseek_opts] == ["关", "低", "高", "最大"]
    assert deepseek_opts[0]["request"] == {
        "thinking": {"type": "disabled"},
        "reasoning_effort": "none",
    }
    assert deepseek_opts[3]["request"] == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "max",
    }

    ollama_items = [item for item in items if item["provider"] == "ollama"]
    assert [item["model"] for item in ollama_items] == ["qwen2.5:7b", "llama3.2:3b"]
    assert all(item["thinking_control"] == "none" for item in ollama_items)
    assert all(item["thinking_options"] == [] for item in ollama_items)
    assert "medium" not in [o["id"] for o in deepseek_opts]
    assert "中" not in [o["label"] for o in deepseek_opts]
    assert "下次" not in str(items)
    assert "5.6 Sol" not in str(items)
    assert "Luna" not in str(items)


def test_deepseek_thinking_request_includes_type_and_effort():
    from react_agent.llm import LLM, thinking_capability_for, thinking_request_fields

    caps = thinking_capability_for("deepseek-flash", "deepseek")
    assert thinking_request_fields("disabled", model="deepseek-flash") == {
        "thinking": {"type": "disabled"},
        "reasoning_effort": "none",
    }
    assert thinking_request_fields("low", model="deepseek-flash") == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "low",
    }
    assert thinking_request_fields("high", model="deepseek-flash") == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "high",
    }
    assert thinking_request_fields("max", model="deepseek-flash") == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "max",
    }
    # Official compatibility: medium → high catalog id.
    assert thinking_request_fields("medium", model="deepseek-flash")[
        "reasoning_effort"
    ] == "high"
    assert all("request" in opt for opt in caps["thinking_options"])

    llm = LLM.__new__(LLM)
    llm.model = "deepseek-flash"
    llm.provider_name = "deepseek"
    llm.thinking_options = caps["thinking_options"]
    llm.thinking = "max"
    llm.temperature = 0.1
    llm.max_tokens = 100
    payload = llm.build_payload([{"role": "user", "content": "hi"}], tool_defs=[])
    assert payload["thinking"] == {"type": "enabled"}
    assert payload["reasoning_effort"] == "max"

    llm.thinking = "disabled"
    payload_off = llm.build_payload([{"role": "user", "content": "hi"}], tool_defs=[])
    assert payload_off["thinking"] == {"type": "disabled"}
    assert payload_off["reasoning_effort"] == "none"


def test_thinking_capability_differs_by_model_fixture(monkeypatch):
    from react_agent import llm as llm_mod

    monkeypatch.delenv("REACT_AGENT_SERVER_LLM", raising=False)
    monkeypatch.setattr(
        "react_agent.llm.list_ollama_installed_models",
        lambda base_url="": ["qwen2.5:7b"],
    )
    monkeypatch.setattr(
        "react_agent.llm._load_config",
        lambda: {
            "default": "deepseek",
            "providers": {
                "deepseek": {
                    "base_url": "https://api.deepseek.com",
                    "api_key": "sk-live",
                    "model": "deepseek-flash",
                },
                "tiered": {
                    "base_url": "https://example.invalid/v1",
                    "api_key": "sk-live",
                    "model": "custom-reasoner",
                    "thinking": {
                        "thinking_control": "levels",
                        "thinking_options": [
                            {
                                "id": "sparks",
                                "label": "轻量",
                                "request": {"reasoning_effort": "sparks"},
                            },
                            {
                                "id": "forge",
                                "label": "深推",
                                "request": {"reasoning_effort": "forge"},
                            },
                        ],
                    },
                },
                "ollama": {
                    "base_url": "http://localhost:11434/v1",
                    "api_key": "",
                    "model": "qwen2.5:7b",
                },
            },
        },
    )
    items = llm_mod.list_selectable_models()
    by_provider = {}
    for item in items:
        by_provider.setdefault(item["provider"], []).append(item)
    assert [o["label"] for o in by_provider["deepseek"][0]["thinking_options"]] == [
        "关",
        "低",
        "高",
        "最大",
    ]
    assert len(by_provider["deepseek"]) == 2
    assert [o["id"] for o in by_provider["tiered"][0]["thinking_options"]] == [
        "sparks",
        "forge",
    ]
    assert by_provider["tiered"][0]["thinking_options"][0]["request"] == {
        "reasoning_effort": "sparks"
    }
    assert by_provider["ollama"][0]["thinking_options"] == []
    assert by_provider["ollama"][0]["thinking_control"] == "none"
    # Undeclared models must not inherit DeepSeek Off/Low/High/Max.
    assert "disabled" not in [
        o["id"] for o in by_provider["tiered"][0]["thinking_options"]
    ]
    assert "低" not in [o["label"] for o in by_provider["tiered"][0]["thinking_options"]]


def test_ollama_catalog_only_lists_installed_models(monkeypatch):
    from react_agent.llm import list_selectable_models

    monkeypatch.delenv("REACT_AGENT_SERVER_LLM", raising=False)
    monkeypatch.setattr(
        "react_agent.llm.list_ollama_installed_models",
        lambda base_url="": ["qwen2.5:7b"],
    )
    monkeypatch.setattr(
        "react_agent.llm._load_config",
        lambda: {
            "default": "ollama",
            "providers": {
                "ollama": {
                    "base_url": "http://localhost:11434/v1",
                    "api_key": "",
                    "model": "not-installed:99b",
                },
                "openai": {
                    "base_url": "https://api.openai.com/v1",
                    "api_key": "",
                    "model": "gpt-4o-mini",
                },
            },
        },
    )
    items = list_selectable_models()
    assert [item["model"] for item in items] == ["qwen2.5:7b"]
    assert "not-installed:99b" not in [item["model"] for item in items]
    assert "openai" not in {item["provider"] for item in items}


def test_ollama_tags_empty_keeps_configured_model(monkeypatch):
    from react_agent.llm import list_selectable_models

    monkeypatch.delenv("REACT_AGENT_SERVER_LLM", raising=False)
    monkeypatch.setattr(
        "react_agent.llm.list_ollama_installed_models",
        lambda base_url="": [],
    )
    monkeypatch.setattr(
        "react_agent.llm._load_config",
        lambda: {
            "default": "ollama",
            "providers": {
                "deepseek": {
                    "base_url": "https://api.deepseek.com",
                    "api_key": "sk-live",
                    "model": "deepseek-flash",
                },
                "ollama": {
                    "base_url": "http://localhost:11434/v1",
                    "api_key": "",
                    "model": "qwen2.5:7b",
                },
            },
        },
    )
    items = list_selectable_models()
    by_provider = {}
    for item in items:
        by_provider.setdefault(item["provider"], []).append(item)
    assert [item["model"] for item in by_provider["deepseek"]] == [
        "deepseek-flash",
        "deepseek-v4-pro",
    ]
    assert [item["display_name"] for item in by_provider["deepseek"]] == [
        "DeepSeek-V4.1-Flash",
        "DeepSeek-V4-Pro",
    ]
    assert [item["model"] for item in by_provider["ollama"]] == ["qwen2.5:7b"]
    assert "deepseek-v4-flash" not in [item["model"] for item in items]


def test_llm_available_true_when_catalog_temporarily_empty(monkeypatch):
    class _Fake:
        provider_name = "deepseek"
        model = "deepseek-flash"
        thinking = "disabled"
        api_key = "sk-live"

    monkeypatch.setenv("REACT_AGENT_SERVER_LLM", "1")
    monkeypatch.setattr("react_agent.llm.list_selectable_models", lambda: [])
    monkeypatch.setattr("react_agent.llm.is_llm_configured", lambda: True)
    monkeypatch.setattr("react_agent.llm.get_default_llm", lambda: _Fake())
    info = public_runtime_info()
    assert info["llm_available"] is True
    assert info["available_models"] == []
    assert info["provider"] == "deepseek"
    assert info["model"] == "deepseek-flash"
    assert info["display_name"] == "DeepSeek-V4.1-Flash"


def test_docs_troubleshoot_runtime_helpers_with_node():
    """Execute the same runtime helpers the page loads — no string-only asserts."""
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    assert node, "node is required for personal-KB runtime helper tests"
    script = (
        Path(__file__).resolve().parent / "test_docs_troubleshoot_runtime.js"
    )
    proc = subprocess.run(
        [node, str(script)],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ok" in proc.stdout


def test_docs_troubleshoot_ui_html_injects_runtime_helpers():
    from react_agent.server.static_files import docs_troubleshoot_ui_html

    html = docs_troubleshoot_ui_html().decode("utf-8")
    assert "PersonalKbRuntime" in html
    assert "resolveSessionModel" in html
    assert "toggleRuntimeMenu()" in html
    assert "refreshRuntimeCatalog" in html
    assert "点击重试" in html


def test_build_session_llm_applies_thinking_without_env_write(monkeypatch):
    from react_agent.llm import build_session_llm

    monkeypatch.delenv("REACT_AGENT_SERVER_LLM", raising=False)
    monkeypatch.delenv("LLM_THINKING", raising=False)
    monkeypatch.setattr(
        "react_agent.llm.list_selectable_models",
        lambda: [
            {
                "provider": "deepseek",
                "model": "deepseek-flash",
                "display_name": "DeepSeek-V4.1-Flash",
                "thinking_control": "levels",
                "thinking_modes": ["disabled", "low", "high", "max"],
                "thinking_options": [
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
                ],
            },
            {
                "provider": "deepseek",
                "model": "deepseek-v4-pro",
                "display_name": "DeepSeek-V4-Pro",
                "thinking_control": "levels",
                "thinking_modes": ["disabled", "low", "high", "max"],
                "thinking_options": [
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
                ],
            },
        ],
    )

    class _Built:
        def __init__(self, provider=None):
            self.provider_name = provider
            self.model = "deepseek-flash"
            self.thinking = None
            self.api_key = "sk-live"

    monkeypatch.setattr("react_agent.llm.LLM", _Built)
    llm = build_session_llm(
        provider="deepseek", model="deepseek-v4-pro", thinking="low"
    )
    assert llm.provider_name == "deepseek"
    assert llm.model == "deepseek-v4-pro"
    assert llm.thinking == "low"
    assert llm.thinking_options[1]["request"]["reasoning_effort"] == "low"
    # Bare enabled maps to default effort high.
    llm_on = build_session_llm(provider="deepseek", thinking="enabled")
    assert llm_on.thinking == "high"
    assert llm_on.model == "deepseek-flash"
    assert "LLM_THINKING" not in __import__("os").environ


def test_legacy_deepseek_chat_maps_to_flash(monkeypatch):
    monkeypatch.delenv("LLM_THINKING", raising=False)
    model, thinking = _resolve_model_and_thinking("deepseek-chat")
    assert model == "deepseek-flash"
    assert thinking == "disabled"


def test_legacy_deepseek_reasoner_enables_thinking(monkeypatch):
    monkeypatch.delenv("LLM_THINKING", raising=False)
    model, thinking = _resolve_model_and_thinking("deepseek-reasoner")
    assert model == "deepseek-flash"
    assert thinking == "enabled"


def test_retired_deepseek_v4_flash_alias_maps_to_flash(monkeypatch):
    monkeypatch.delenv("LLM_THINKING", raising=False)
    model, thinking = _resolve_model_and_thinking("deepseek-v4-flash")
    assert model == "deepseek-flash"
    assert thinking == "disabled"


def test_empty_tools_omitted_from_payload():
    llm = LLM.__new__(LLM)
    llm.model = "deepseek-flash"
    llm.provider_name = "deepseek"
    llm.thinking = "disabled"
    llm.temperature = 0.1
    llm.max_tokens = 100
    payload = llm.build_payload(
        [{"role": "user", "content": "hi"}],
        tool_defs=[],
    )
    assert "tools" not in payload
    assert "tool_choice" not in payload
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["reasoning_effort"] == "none"
    assert payload["model"] == "deepseek-flash"


def test_nonempty_tools_included():
    llm = LLM.__new__(LLM)
    llm.model = "deepseek-flash"
    llm.provider_name = "deepseek"
    llm.thinking = "disabled"
    llm.temperature = 0.1
    llm.max_tokens = 100
    tools = [
        {
            "type": "function",
            "function": {
                "name": "calculator",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    payload = llm.build_payload(
        [{"role": "user", "content": "1+1"}], tool_defs=tools
    )
    assert payload["tools"] == tools
    assert payload["tool_choice"] == "auto"
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["reasoning_effort"] == "none"


def test_qwen_payload_omits_thinking_fields():
    llm = LLM.__new__(LLM)
    llm.model = "qwen2.5:7b"
    llm.provider_name = "ollama"
    llm.thinking = "high"  # should be ignored — model declares no modes
    llm.temperature = 0.1
    llm.max_tokens = 100
    payload = llm.build_payload(
        [{"role": "user", "content": "hi"}],
        tool_defs=[],
    )
    assert "thinking" not in payload
    assert "reasoning_effort" not in payload


def test_sanitize_keeps_reasoning_content():
    msgs = _sanitize_messages(
        [
            {
                "role": "assistant",
                "content": None,
                "reasoning_content": "step",
                "tool_calls": [{"id": "1"}],
            },
        ]
    )
    assert msgs[0]["reasoning_content"] == "step"
    assert msgs[0].get("content") is None  # has tool_calls, leave content


def test_http_400_is_not_retryable():
    assert (
        classify_error("LLM调用失败: HTTP Error 400: Bad Request")
        == ErrorCategory.VALIDATION
    )

