from __future__ import annotations

import json

import pytest

from react_agent.apps.docs_troubleshoot.personal_storage import write_json_atomic


def test_atomic_json_write_preserves_previous_file_on_replace_failure(
    tmp_path, monkeypatch
):
    path = tmp_path / "actor" / "store.json"
    write_json_atomic(path, {"body": "previous"})
    original = path.read_bytes()

    def fail_replace(source, destination):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(
        "react_agent.apps.docs_troubleshoot.personal_storage.os.replace",
        fail_replace,
    )

    with pytest.raises(OSError, match="simulated replace failure"):
        write_json_atomic(path, {"body": "replacement"})

    assert path.read_bytes() == original
    assert json.loads(path.read_text(encoding="utf-8")) == {"body": "previous"}
    assert list(path.parent.iterdir()) == [path]
