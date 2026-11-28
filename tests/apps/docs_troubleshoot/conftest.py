"""Fixtures for docs_troubleshoot personal KB property + e2e suites."""
from __future__ import annotations

import pytest

from tests.apps.docs_troubleshoot.personal_kb_testutil import PersonalHttpServer


@pytest.fixture()
def personal_tmp(tmp_path, monkeypatch):
    """Isolated personal-library data root for one test function."""
    monkeypatch.setenv("REACT_AGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("REACT_AGENT_PERSONAL_KB_DIR", raising=False)
    monkeypatch.delenv("REACT_AGENT_PERSONAL_KB_DB_PATH", raising=False)
    monkeypatch.setenv("REACT_AGENT_RAG_MODE", "keyword")
    monkeypatch.setenv("REACT_AGENT_DISABLE_MCP", "1")
    from react_agent.apps.docs_troubleshoot.personal_kb import clear_actor_cache

    clear_actor_cache()
    yield tmp_path
    clear_actor_cache()


@pytest.fixture()
def personal_http(personal_tmp):
    """One local AgentHandler server reused for the whole test (port 0)."""
    server = PersonalHttpServer()
    try:
        yield server
    finally:
        server.close()
