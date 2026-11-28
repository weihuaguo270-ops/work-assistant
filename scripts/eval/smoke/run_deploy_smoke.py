"""Post-deploy smoke — health, ready, offline chat, workflow list.

Runnable without pip install (docker-smoke host): inserts ``src/`` on sys.path.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
sys.path.insert(0, str(ROOT / "src"))

from react_agent.eval.http_execution import run_execution_http_smoke  # noqa: E402


def _get(url: str) -> tuple[int, dict]:
    with urllib.request.urlopen(url, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _post(url: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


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

    for path, title in (("/ui", "<title>个人知识库</title>"), ("/expense", "<title>报销办理")):
        with urllib.request.urlopen(f"{base}{path}", timeout=10) as response:
            print(f"[deploy] GET {path} {response.status}")
            ok &= response.status == 200 and title in response.read().decode("utf-8")

    status, exp = _post(
        f"{base}/v1/chat",
        {
            "app": "expense",
            "claim": {"category": "餐饮", "amount": 128, "has_receipt": True},
        },
    )
    print(f"[deploy] chat expense {status} decision={exp.get('decision')}")
    ok &= status == 200 and exp.get("decision") == "approve_manager"

    status, info = _get(f"{base}/v1/info")
    apps = [a["id"] for a in info.get("applications", [])]
    print(f"[deploy] info apps={apps}")
    ok &= status == 200 and "expense" in apps and "default" in apps

    exec_http = run_execution_http_smoke(base)
    s = exec_http["summary"]
    print(f"[deploy] execution http {s['passed']}/{s['total']} app=default")
    ok &= s.get("failed", 1) == 0

    status, wfs = _get(f"{base}/v1/workflows")
    names = [w.get("name") for w in wfs.get("workflows", [])]
    print(f"[deploy] workflows {status} -> {names}")
    ok &= status == 200 and "expense_claim_review@1" in names

    print(f"[deploy] overall={'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
