"""Post-deploy smoke — health, ready, offline chat, workflow list.

Runnable without pip install (docker-smoke host): inserts ``src/`` on sys.path.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
sys.path.insert(0, str(ROOT / "src"))

from react_agent.eval.http_execution import run_execution_http_smoke  # noqa: E402


def _get(url: str) -> tuple[int, dict]:
    with urllib.request.urlopen(url, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def main() -> int:
    p = argparse.ArgumentParser(description="Deploy smoke for react-agent HTTP server")
    p.add_argument("--url", default="http://127.0.0.1:8765", help="Base URL")
    args = p.parse_args()
    base = args.url.rstrip("/")
    ok = True

    status, health = _get(f"{base}/health")
    print(f"[deploy] health {status} -> {health.get('status')} v{health.get('version')}")
    ok &= status == 200 and health.get("status") == "ok"

    status, ready = _get(f"{base}/ready")
    print(f"[deploy] ready  {status} -> {ready.get('status')}")
    ok &= status == 200 and ready.get("status") == "ready"

    with urllib.request.urlopen(f"{base}/ui", timeout=10) as response:
        print(f"[deploy] GET /ui {response.status}")
        ok &= response.status == 200 and "<title>个人知识库</title>" in response.read().decode("utf-8")

    library = urllib.request.Request(
        f"{base}/v1/docs/personal/documents",
        headers={"X-Actor-Id": "deploy-smoke"},
    )
    with urllib.request.urlopen(library, timeout=10) as response:
        payload = json.load(response)
        print(f"[deploy] personal documents {response.status}")
        ok &= (
            response.status == 200
            and payload.get("actor_id") == "deploy-smoke"
            and isinstance(payload.get("documents"), list)
        )

    status, info = _get(f"{base}/v1/info")
    apps = [a["id"] for a in info.get("applications", [])]
    print(f"[deploy] info apps={apps}")
    ok &= status == 200 and apps == ["default"]

    exec_http = run_execution_http_smoke(base)
    s = exec_http["summary"]
    print(f"[deploy] execution http {s['passed']}/{s['total']} app=default")
    ok &= s.get("failed", 1) == 0

    status, wfs = _get(f"{base}/v1/workflows")
    names = [w.get("name") for w in wfs.get("workflows", [])]
    print(f"[deploy] workflows {status} -> {names}")
    ok &= status == 200 and "docs_troubleshoot" in names

    print(f"[deploy] overall={'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
