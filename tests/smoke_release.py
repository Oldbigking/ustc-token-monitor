"""Exercise the extracted Windows executable with synthetic local input."""
import argparse
import json
import os
from pathlib import Path
import socket
import sqlite3
import statistics
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

import zstandard


def fixture(root, now):
    root.mkdir(parents=True, exist_ok=True)
    dsh = root / "会话" / "工作区" / "session-fixture" / "session.v4.jsonl.zstd"
    codex = root / "Codex" / "sessions" / "fixture.jsonl"
    dsh.parent.mkdir(parents=True, exist_ok=True)
    codex.parent.mkdir(parents=True, exist_ok=True)
    def encode(item):
        return json.dumps(item).encode() + b"\n"
    data = {"turn": "t", "step": 1, "stream": [{"time": now - 34000}],
            "message": {"source": {"provider": "ustc", "model": "test-dsh"}},
            "usage": {"inputTokens": 100, "cacheReadTokens": 17900, "outputTokens": 2000}}
    z = zstandard.ZstdCompressor()
    dsh.write_bytes(z.compress(encode({"type": "session", "createdAt": now - 37000})) +
                    z.compress(encode({"type": "step/start", "time": now - 35000, "data": data}) +
                               encode({"type": "assistant/message", "time": now - 1000, "data": data})))
    stamp = datetime.fromtimestamp(now / 1000, timezone.utc).isoformat()
    codex.write_bytes(encode({"type": "turn_context", "payload": {"turn_id": "t", "model": "test-codex"}}) +
                      encode({"timestamp": stamp, "type": "token_usage_record", "payload": {
                          "turn_id": "t", "response_id": "one",
                          "usage": {"input_tokens": 24000, "cached_input_tokens": 20000,
                                    "output_tokens": 1600}}}) +
                      encode({"timestamp": stamp, "type": "event_msg", "payload": {"type": "token_count",
                          "rate_limits": {"limit_id": "codex", "primary": {"window_minutes": 10080,
                              "used_percent": 38, "resets_at": now // 1000 + 86400}}}}))
    env = os.environ.copy()
    env.update(LOCALAPPDATA=str(root / "本地数据"), USTC_TOKEN_DSH_ROOT=str(root / "会话"),
               LLM_USAGE_CODEX_HOME=str(root / "Codex"),
               LLM_USAGE_USTC_DB=str(root / "无账单.db"),
               PATH=os.path.join(env["SYSTEMROOT"], "System32"),
               HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1",
               ALL_PROXY="http://127.0.0.1:1", NO_PROXY="127.0.0.1")
    env["TEMP"] = env["TMP"] = str(root / "不存在的目录" / "不可用TEMP")
    for key in ("USTC_API_KEY", "PYTHONHOME", "PYTHONPATH", "USTC_TOKEN_CACHE", "USTC_TOKEN_PRICES"):
        env.pop(key, None)
    return env


def status(url, code):
    try:
        urllib.request.urlopen(url, timeout=2).close()
    except urllib.error.HTTPError as exc:
        assert exc.code == code, exc.code
    else:
        assert code == 200


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("scratch", type=Path)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    health, ready = [], []
    def read(url, endpoint):
        return json.load(opener.open(url + endpoint, timeout=1))
    for i in range(args.runs):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        root = args.scratch.resolve() / str(i)
        env = fixture(root, int(time.time() * 1000))
        cmd = [str(args.exe.resolve()), "--port", str(port), "--no-open", "--no-widget"]
        url = f"http://127.0.0.1:{port}"
        start = time.perf_counter()
        p = subprocess.Popen(cmd, cwd=args.exe.resolve().parent, env=env)
        try:
            listening = False
            while time.perf_counter() - start < 15:
                try:
                    if not listening:
                        assert read(url, "/healthz")["ok"]
                        health.append(round((time.perf_counter() - start) * 1000, 1))
                        listening = True
                    data = read(url, "/api/overview")
                    if data["collection"]["ready"]:
                        ready.append(round((time.perf_counter() - start) * 1000, 1))
                        break
                except (OSError, urllib.error.URLError):
                    time.sleep(0.015)
            else:
                raise RuntimeError("Timed out waiting for local usage")
            assert data["collection"]["errors"] == {}, data["collection"]
            assert data["providers"]["ustc"]["all"]["total"] == 20000, data["providers"]["ustc"]
            assert data["providers"]["codex"]["all"]["total"] == 25600
            assert data["providers"]["codex"]["all"]["spend"] is None
            assert data["providers"]["ustc"]["estimated"]
            assert not data["billing_seen"]
            assert [(x["provider"], x["minutes"], x["used_percent"]) for x in data["limits"]] == [
                ("codex", 10080, 38)
            ]
            if i == 0:
                for endpoint in ("/", "/dashboard.css", "/dashboard.js"):
                    status(url + endpoint, 200)
                for param in ("nan", "inf", "0", "1e90", "wrong", ""):
                    status(url + "/api/overview?hours=" + param, 400)
                status(url + "/%2e%2e/prices.json", 404)
                other = subprocess.run(cmd, cwd=args.exe.resolve().parent, env=env,
                                       timeout=5)
                assert other.returncode == 1, other.returncode
        finally:
            p.terminate()
            p.wait(5)
        target = root / "本地数据" / "LLMUsageDashboard"
        assert (target / "dsh-usage-cache.json").is_file()
        with sqlite3.connect(target / "integrated.db") as c:
            assert c.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        c.close()

    # Simulate replacing the installation. Reopen the same user data with empty sources.
    env["USTC_TOKEN_DSH_ROOT"] = str(root / "missing-dsh")
    env["LLM_USAGE_CODEX_HOME"] = str(root / "missing-codex")
    p = subprocess.Popen(cmd, cwd=args.exe.resolve().parent, env=env)
    try:
        for _ in range(250):
            try:
                data = read(url, "/api/overview")
                if data["collection"]["ready"]:
                    assert data["providers"]["ustc"]["all"]["total"] == 20000
                    assert data["providers"]["codex"]["all"]["total"] == 25600
                    break
            except OSError:
                pass
            time.sleep(0.02)
        else:
            raise RuntimeError("Historical data did not reopen")
    finally:
        p.terminate()
        p.wait(5)

    print(json.dumps({"health_ms": health, "ready_ms": ready, "history_reopened": True,
                      "median_health_ms": statistics.median(health),
                      "median_ready_ms": statistics.median(ready)}, indent=2))


if __name__ == "__main__":
    main()
