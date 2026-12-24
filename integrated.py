"""Local Windows dashboard for USTC billing, DSH and Codex usage."""
from __future__ import annotations

import argparse
import glob
import logging
import math
import socket
from contextlib import closing
from pathlib import Path
import json
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
import urllib.request

HERE = Path(__file__).resolve().parent
LEGACY_ROOT = HERE.parent / "ustc-token-monitor"
if not getattr(sys, "frozen", False):
    # 自包含布局优先用本目录的 sources/，同时兼容旧的相邻 ustc-token-monitor 布局
    for _root in (HERE, LEGACY_ROOT):
        if (_root / "sources" / "dsh_log.py").is_file():
            sys.path.insert(0, str(_root))
            break

def _pick_data_dir():
    """优选用 %LOCALAPPDATA%；写不进去（只读配置、被占用、受限账户）就退到程序旁的 data/。"""
    override = os.environ.get("LLM_USAGE_DATA_DIR")
    if override:
        return Path(override), False
    preferred = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "LLMUsageDashboard"
    try:
        preferred.mkdir(parents=True, exist_ok=True)
        probe = preferred / "write-probe.tmp"
        probe.write_bytes(b"ok")
        probe.unlink()
        return preferred, False
    except OSError:
        base = Path(sys.executable).parent if getattr(sys, "frozen", False) else HERE
        portable = base / "data"
        try:
            portable.mkdir(parents=True, exist_ok=True)
        except OSError:
            return preferred, True
        return portable, True


APP_DIR, DATA_DIR_FALLBACK = _pick_data_dir()
APP_VERSION = "1.1.18"
DEFAULT_PORT = 8795
DB = APP_DIR / "integrated.db"
BILL_DB = APP_DIR / "usage.db"
USTC_DB = os.environ.get("LLM_USAGE_USTC_DB") or next(
    (p for p in (HERE / "usage.db", LEGACY_ROOT / "usage.db") if p.is_file()),
    HERE / "usage.db",
)
CODEX_HOME = os.environ.get("LLM_USAGE_CODEX_HOME") or os.environ.get("CODEX_HOME") or Path.home() / ".codex"
TZ = timezone(timedelta(hours=8))
LOG = logging.getLogger("usage")
LOCAL_SYNC = {"ready": False, "errors": {}}
BILLING_SYNC = {"checked_at": None, "error": None}
IMPORT_STAMPS = {}
LIMITS = []
# 仅本机账本模式（source=local，没有在线采集器）：不导入网关账单、不标「账单停更」，
# 金额和 3h / 12h 额度条都按本机 DSH 日志 × 单价表算。
LOCAL_ONLY = False
# 3h / 12h 预算上限（元），与网关 /key/info 的 budget_limits 对齐；
# 窗口按北京时间 0 点对齐。可用 LLM_USAGE_USTC_BUDGETS="3h=30,12h=70" 覆盖。
USTC_BUDGET_WINDOWS = (("3h", 3, 30.0), ("12h", 12, 70.0))
STATIC = {
    "/": ("index.html", "text/html"),
    "/dashboard.css": ("dashboard.css", "text/css"),
    "/dashboard.js": ("dashboard.js", "text/javascript"),
}


SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id          TEXT PRIMARY KEY,
  provider    TEXT NOT NULL,
  ts          REAL NOT NULL,
  t1          REAL,
  t2          REAL,
  model       TEXT,
  prompt      INTEGER DEFAULT 0,
  cached      INTEGER DEFAULT 0,
  completion  INTEGER DEFAULT 0,
  reasoning   INTEGER DEFAULT 0,
  spend       REAL,
  source      TEXT,
  account     TEXT
);
CREATE INDEX IF NOT EXISTS idx_ev_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_ev_prov ON events(provider, ts);
CREATE TABLE IF NOT EXISTS cursor (
  path TEXT PRIMARY KEY, offset INTEGER, size INTEGER, mtime REAL
);
CREATE TABLE IF NOT EXISTS turn_models (
  turn_id TEXT PRIMARY KEY, model TEXT
);
CREATE TABLE IF NOT EXISTS codex_quota (
  bucket TEXT PRIMARY KEY, ts REAL NOT NULL, windows TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS codex_speed (
  turn_id TEXT PRIMARY KEY, ts REAL NOT NULL, completion INTEGER NOT NULL, seconds REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS codex_turn (
  turn_id TEXT PRIMARY KEY, tokens INTEGER NOT NULL DEFAULT 0,
  calls INTEGER NOT NULL DEFAULT 0, tool_s REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS collector_meta (
  name TEXT PRIMARY KEY
);
"""

EV_FIELDS = ("provider", "ts", "t1", "t2", "model", "prompt", "cached",
             "completion", "reasoning", "spend", "source", "account")
EV_SQL = (
    f"INSERT INTO events (id,{','.join(EV_FIELDS)}) VALUES ({','.join('?' for _ in range(13))}) "
    + "ON CONFLICT(id) DO UPDATE SET "
    + ",".join(f"{key}=excluded.{key}" for key in EV_FIELDS)
    + " WHERE " + " OR ".join(f"events.{key} IS NOT excluded.{key}" for key in EV_FIELDS)
)


def read_only(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


# ------------------------------------------------------------------ 存储
def connect():
    c = sqlite3.connect(DB, timeout=15)
    c.row_factory = sqlite3.Row
    return c


def init():
    APP_DIR.mkdir(parents=True, exist_ok=True)
    legacy = HERE / "integrated.db"
    if not getattr(sys, "frozen", False) and legacy.is_file() and not Path(DB).exists():
        pending = Path(DB).with_suffix(".migration")
        with closing(read_only(legacy)) as src, closing(sqlite3.connect(pending)) as dst:
            src.backup(dst)
        os.replace(pending, DB)
    with closing(connect()) as c, c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("pragma table_info(events)")}
        for name in ("t1", "t2"):
            if name not in cols:
                c.execute(f"ALTER TABLE events ADD COLUMN {name} REAL")


# ---------------------------------------------------------------- USTC 源
def ustc_event(row):
    source = row.get("usage_source") or "billing"
    account = row.get("provider") or "ustc"
    if source not in {"billing", "estimated"}:
        return None
    provider = ("other-gw" if account != "ustc" else
                "ustc-log" if source == "estimated" else "ustc")
    t0 = float(row.get("t0") or 0)
    t1, t2 = row.get("t1"), row.get("t2")
    if not (t1 is not None and t2 is not None and t0 <= t1 < t2):
        t1 = t2 = None
    return (f"{provider}:{row['request_id']}", provider, t0, t1, t2,
            row.get("mgroup") or row.get("model") or "?",
            *(int(row.get(k) or 0) for k in ("prompt", "cached", "completion", "reasoning")),
            row.get("spend"), "computed" if source == "estimated" else "billing", account)


def sync_ustc(path=None, table=None):
    from sources import dsh_log
    path = Path(path or USTC_DB)
    if not path.is_file():
        return 0
    def stamp():
        stats = []
        for member in (path, path.with_name(path.name + "-wal")):
            try:
                st = member.stat()
                stats.append((st.st_size, st.st_mtime_ns))
            except FileNotFoundError:
                stats.append(None)
        return tuple(stats), table

    before = stamp()
    if IMPORT_STAMPS.get(path) == before:
        return 0
    with closing(read_only(path)) as src:
        src.row_factory = sqlite3.Row
        cols = {r[1] for r in src.execute("pragma table_info(requests)")}
        wanted = ("request_id", "t0", "t1", "t2", "model", "mgroup", "prompt",
                  "completion", "cached", "reasoning", "spend", "provider", "usage_source")
        names = ", ".join(c for c in wanted if c in cols)
        rows = []
        for r in src.execute(f"select {names} from requests"):
            d = dict(r)
            if d.get("usage_source") == "estimated":
                prompt, cached = (int(d.get(k) or 0) for k in ("prompt", "cached"))
                d["spend"] = dsh_log.compute_cost({
                    "provider": d.get("provider") or "ustc", "model": d.get("model"),
                    "uncached": max(0, prompt - cached), "cache_read": cached,
                    "cache_write": 0, "output": int(d.get("completion") or 0),
                }, table)
                if d["spend"] is not None:
                    d["spend"] = round(d["spend"], 6)
            event = ustc_event(d)
            if event:
                rows.append(event)
    with closing(connect()) as c, c:
        c.executemany(EV_SQL, rows)
        changed = c.total_changes
    if stamp() == before:
        IMPORT_STAMPS[path] = before
    return changed


def sync_dsh(table):
    from sources import dsh_log
    if not dsh_log.has_zstd():
        raise RuntimeError("缺少 zstandard。发布版请重新解压完整目录，源码版请安装 zstandard。")
    events = dsh_log.load_events()
    with closing(connect()) as c, c:
        rows = (ustc_event(dict(zip(dsh_log.ROW_COLUMNS, r)))
                for r in dsh_log.as_rows(events, table))
        c.executemany(EV_SQL, rows)
    if dsh_log.LAST_ERROR:
        raise RuntimeError(dsh_log.LAST_ERROR)


def _iso_to_epoch(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.timestamp() if dt.tzinfo else dt.replace(tzinfo=TZ).timestamp()
    except (AttributeError, ValueError):
        return None


def _quota_snapshot(payload):
    raw = payload.get("rate_limits")
    if not isinstance(raw, dict):
        return None
    bucket = raw.get("limit_id") or "codex"
    if not (
        isinstance(bucket, str)
        and 1 <= len(bucket) <= 64
        and all(ch.isascii() and (ch.isalnum() or ch in "_-") for ch in bucket)
    ):
        return None
    windows = []
    for slot in ("primary", "secondary"):
        window = raw.get(slot)
        if not isinstance(window, dict):
            continue
        used = window.get("used_percent")
        if type(used) not in (int, float) or not (0 <= used <= 10000):
            continue
        minutes = window.get("window_minutes")
        minutes = minutes if type(minutes) is int and 0 < minutes <= 525600 else None
        reset = window.get("resets_at")
        reset = reset if type(reset) in (int, float) and 0 < reset < 253402300800 else None
        windows.append({"slot": slot, "minutes": minutes, "resets_at": reset, "used_percent": used})
    return (bucket, windows) if windows else None


def _read_codex_quota(c, now):
    items = []
    for bucket, ts, windows in c.execute("select bucket, ts, windows from codex_quota order by bucket"):
        for row in json.loads(windows):
            expires = row["resets_at"] or ts + min(60, row["minutes"] or 60) * 60
            if expires > now:
                items.append({**row, "provider": "codex", "bucket": bucket, "timestamp": ts,
                              "source": "log"})
    return items


# Codex 在线额度：直接问 ChatGPT 后端（Codex 桌面/CLI 用的同一个接口），
# 只读本机 Codex 自己的登录凭据；拿不到或请求失败就退回上面那套日志快照。
CODEX_USAGE_URL = "https://chatgpt.com/backend-api/codex/usage"
CODEX_LIVE_TTL = 60        # 两次请求的最小间隔（秒）
CODEX_LIVE_STALE = 1800    # 超过这个时间没刷新成功，就不再拿它覆盖日志数据
CODEX_LIVE_ENABLED = os.environ.get("LLM_USAGE_CODEX_LIVE", "1") != "0"
CODEX_LIVE_RETRY = 300     # 失败后隔多久再试（凭据过期时不必每 60 秒打一次接口）
CODEX_LIVE = {"at": None, "tried": None, "items": [], "error": None, "missing": True}


def _codex_bearer():
    """读 ~/.codex/auth.json 里的 access_token（严格本机，不外传）。"""
    try:
        raw = json.loads((Path(CODEX_HOME) / "auth.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    tokens = raw.get("tokens") if isinstance(raw, dict) else None
    if not isinstance(tokens, dict):
        return None, None
    token = tokens.get("access_token")
    if not isinstance(token, str) or len(token) < 40:
        return None, None
    account = tokens.get("account_id")
    return token, account if isinstance(account, str) else None


def codex_live_items(payload, now):
    """把 /backend-api/codex/usage 的返回换成额度卡片条目（纯函数，单测直接喂数据）。"""
    rate = payload.get("rate_limit") if isinstance(payload, dict) else None
    if not isinstance(rate, dict):
        return []
    plan = payload.get("plan_type") if isinstance(payload.get("plan_type"), str) else None
    items = []
    for slot in ("primary", "secondary"):
        window = rate.get(f"{slot}_window")
        if not isinstance(window, dict):
            continue
        used = window.get("used_percent")
        if type(used) not in (int, float) or not (0 <= used <= 10000):
            continue
        seconds = window.get("limit_window_seconds")
        minutes = int(seconds // 60) if type(seconds) in (int, float) and seconds > 0 else None
        reset = window.get("reset_at")
        if type(reset) not in (int, float) or not (0 < reset < 253402300800):
            after = window.get("reset_after_seconds")
            reset = int(now + after) if type(after) in (int, float) and after >= 0 else None
        items.append({
            "provider": "codex", "bucket": "codex", "slot": slot,
            "minutes": minutes, "resets_at": reset, "used_percent": used,
            "timestamp": now, "source": "live", "plan": plan,
        })
    return items


def refresh_codex_quota(force=False):
    """问一次后端额度；任何异常都只记在 CODEX_LIVE['error']，不打断采集。"""
    global CODEX_LIVE
    now = time.time()
    if not CODEX_LIVE_ENABLED:
        return CODEX_LIVE
    if not force and CODEX_LIVE["at"] and now - CODEX_LIVE["at"] < CODEX_LIVE_TTL:
        return CODEX_LIVE
    if not force and CODEX_LIVE["error"] and now - (CODEX_LIVE["tried"] or 0) < CODEX_LIVE_RETRY:
        return CODEX_LIVE
    token, account = _codex_bearer()
    if not token:
        CODEX_LIVE = {"at": None, "tried": now, "items": [], "error": None, "missing": True}
        return CODEX_LIVE
    request = urllib.request.Request(CODEX_USAGE_URL, headers={
        "Authorization": f"Bearer {token}",
        "chatgpt-account-id": account or "",
        "Accept": "application/json",
        "User-Agent": f"LLMUsageDashboard/{APP_VERSION}",
    })
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            payload = json.loads(response.read(65536).decode("utf-8", "replace"))
        items = codex_live_items(payload, now)
        if not items:
            raise ValueError("接口没有返回额度窗口")
        CODEX_LIVE = {"at": now, "tried": now, "items": items, "error": None, "missing": False}
    except Exception as exc:  # noqa: BLE001 - 网络/凭据/格式问题都只降级，不报错
        if not CODEX_LIVE["error"]:
            LOG.warning("Codex 在线额度读取失败：%s", exc)
        else:
            LOG.debug("Codex 在线额度仍未恢复：%s", exc)
        CODEX_LIVE = {**CODEX_LIVE, "tried": now, "error": type(exc).__name__, "missing": False}
    return CODEX_LIVE


def sync_codex():
    files = sorted(glob.glob(os.path.join(CODEX_HOME, "sessions", "**", "*.jsonl"), recursive=True))
    if not files:
        return (0, "无 Codex rollout")
    failures = 0
    added = 0
    observed = {}
    future_bound = time.time() + 300
    with closing(connect()) as c, c:
        bootstrap = not c.execute(
            "select 1 from collector_meta where name='codex_quota_initialized'"
        ).fetchone()
        backfill = not c.execute(
            "select 1 from collector_meta where name='codex_speed_backfilled'"
        ).fetchone()
        cursors = {r["path"]: r for r in c.execute("select * from cursor")}
        turns = {r["turn_id"]: r["model"] for r in c.execute("select * from turn_models")}
        for p in files:
            try:
                with open(p, "rb") as f:
                    st = os.fstat(f.fileno())
                    prev = cursors.get(p)
                    offset = 0
                    if prev:
                        if not bootstrap and not backfill:
                            if st.st_size == prev["size"] == prev["offset"] and st.st_mtime == prev["mtime"]:
                                continue
                        if st.st_size >= prev["offset"] and (st.st_size > prev["size"] or st.st_mtime == prev["mtime"]):
                            offset = prev["offset"]
                    usage_start = 0 if bootstrap or backfill else offset
                    if bootstrap or backfill:
                        offset = 0
                    f.seek(offset)
                    events, local_turns = [], {}
                    turn_tokens, turn_calls, turn_tool, finished = {}, {}, {}, []
                    for raw in f:
                        if not raw.endswith(b"\n"):
                            break
                        offset += len(raw)
                        try:
                            o = json.loads(raw)
                            pl = o.get("payload") or {}
                            kind = o.get("type")
                            if kind == "event_msg" and isinstance(pl, dict):
                                if pl.get("type") == "token_count":
                                    snapshot = _quota_snapshot(pl)
                                    stamp = _iso_to_epoch(o.get("timestamp"))
                                    if snapshot and stamp is not None and 0 < stamp <= future_bound:
                                        bucket, windows = snapshot
                                        if bucket not in observed or stamp >= observed[bucket][0]:
                                            observed[bucket] = (stamp, windows)
                            if offset <= usage_start:
                                continue
                            if kind == "event_msg" and isinstance(pl, dict):
                                if pl.get("type") == "item_completed":
                                    span = (pl.get("item") or {}).get("duration")
                                    turn = pl.get("turn_id")
                                    if turn and isinstance(span, dict):
                                        try:
                                            secs = float(span.get("secs") or 0) + float(span.get("nanos") or 0) / 1000000000.0
                                        except (TypeError, ValueError):
                                            secs = 0.0
                                        if 0 < secs < 3600:
                                            turn_tool[turn] = turn_tool.get(turn, 0) + secs
                                elif pl.get("type") == "task_complete":
                                    finished.append(pl)
                                continue
                            if kind == "turn_context" and pl.get("turn_id"):
                                local_turns[pl["turn_id"]] = pl.get("model")
                            if kind != "token_usage_record":
                                continue
                            u = pl.get("usage") or {}
                            rid, ts = pl.get("response_id"), _iso_to_epoch(o.get("timestamp"))
                            if not (isinstance(rid, str) and rid and ts is not None):
                                continue
                            turn = pl.get("turn_id")
                            model = local_turns.get(turn) or turns.get(turn) or "?"
                            events.append((
                                "codex:" + rid, "codex", ts, None, None, model,
                                *(int(u.get(k) or 0) for k in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")),
                                None, "local", pl.get("session_id"),
                            ))
                            if turn:
                                cum = (pl.get("turn_token_usage") or {}).get("output_tokens")
                                if isinstance(cum, int):
                                    turn_tokens[turn] = max(turn_tokens.get(turn, 0), cum)
                                turn_calls[turn] = turn_calls.get(turn, 0) + 1
                        except (AttributeError, TypeError, ValueError, OverflowError):
                            continue
            except OSError:
                failures += 1
                continue
            before = c.total_changes
            c.executemany(EV_SQL, events)
            added += c.total_changes - before
            c.executemany("INSERT OR REPLACE INTO turn_models VALUES (?,?)", local_turns.items())
            turns.update(local_turns)
            if turn_tokens or turn_calls or turn_tool:
                c.executemany(
                    "insert into codex_turn (turn_id, tokens, calls, tool_s) values (?,?,?,?)\n"
                    "                       on conflict(turn_id) do update set\n"
                    "                         tokens=max(codex_turn.tokens, excluded.tokens),\n"
                    "                         calls=codex_turn.calls + excluded.calls,\n"
                    "                         tool_s=codex_turn.tool_s + excluded.tool_s",
                    [(turn, turn_tokens.get(turn, 0), turn_calls.get(turn, 0), turn_tool.get(turn, 0))
                     for turn in set(turn_tokens) | set(turn_calls) | set(turn_tool)],
                )
            if finished:
                speeds = []
                for pl in finished:
                    turn = pl.get("turn_id")
                    row = c.execute("select tokens, calls, tool_s from codex_turn where turn_id=?", (turn,)).fetchone()
                    ended = pl.get("completed_at")
                    if not (row and isinstance(ended, (int, float)) and 0 < ended <= future_bound):
                        continue
                    tok, calls, tool_s = int(row[0] or 0), max(1, int(row[1] or 0)), float(row[2] or 0)
                    duration = float(pl.get("duration_ms") or 0) / 1000
                    first = min(duration, max(0.0, float(pl.get("time_to_first_token_ms") or 0) / 1000))
                    gen_s = duration - first - min(tool_s, duration) - max(0, calls - 1) * first / 2
                    if tok >= 20 and gen_s >= 0.8:
                        speeds.append((turn, float(ended), tok, gen_s))
                if speeds:
                    c.executemany("insert or replace into codex_speed values (?,?,?,?)", speeds)
                    c.executemany("delete from codex_turn where turn_id=?", [(s[0],) for s in speeds])
            c.execute(
                "INSERT OR REPLACE INTO cursor VALUES (?,?,?,?)",
                (p, offset, st.st_size, st.st_mtime))
        c.executemany(
            "insert into codex_quota values (?,?,?)\n"
            "               on conflict(bucket) do update set ts=excluded.ts, windows=excluded.windows\n"
            "               where excluded.ts>=codex_quota.ts",
            ((bucket, stamp, json.dumps(windows)) for bucket, (stamp, windows) in observed.items()),
        )
        if not failures:
            if bootstrap:
                c.execute("insert or ignore into collector_meta values ('codex_quota_initialized')")
            if backfill:
                c.execute("insert or ignore into collector_meta values ('codex_speed_backfilled')")
    if failures:
        raise RuntimeError(f"{failures} 个 Codex 文件暂时不可读，下轮重试")
    return added, f"{len(files)} 文件，写入或更新 {added}"


import sqlite3
import time
from datetime import datetime


def _current_speed(c, now):
    """近 5 分钟的加权输出速度，供徽标和浮窗共用同一口径。

    优先本机日志（实时、只含本机），它没有带计时的新请求时才用账单窗口，
    这样两个接口不会各算一套、也不会把别的机器的流量算进本机速度。
    """
    for prov in ("ustc-log", "ustc"):
        r = c.execute("""select coalesce(sum(completion),0) co, coalesce(sum(t2-t1),0) dt
                         from events where provider=? and t2>t1 and ts>=?""", (prov, now - 300)).fetchone()
        if r["dt"]:
            return round(r["co"] / r["dt"], 2), prov
    return None, None


def _speed_total(c, provider, lo, hi):
    """并发叠加的总速度：Σ输出 token ÷ 并集生成秒（重叠的会话时间只算一遍）。

    单对话口径是 Σ输出 ÷ Σ生成秒；两路并发时它大约只等于一路的速度，
    这里给同一窗口里所有会话一起产出的总吞吐，和单对话口径并排显示。
    """
    try:
        rows = c.execute(
            """select t1, t2, completion from events
               where provider=? and t1 is not null and t2>t1 and ts>=?""",
            (provider, lo)).fetchall()
    except sqlite3.Error:
        return None
    spans, tokens = [], 0
    for t1, t2, co in rows:
        a, b = max(float(t1), lo), min(float(t2), hi)
        if b > a:
            spans.append((a, b))
            tokens += int(co or 0)
    if not spans:
        return None
    spans.sort()
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    union = sum(b - a for a, b in merged)
    return round(tokens / union, 2) if union >= 0.05 else None


# 近期用量图的格子数与空档折叠阈值（60 格里的 12 格 ＝ 1/5 图表宽度）
SHORT_CELLS = 60
GAP_CELLS = 12


def _codex_speed(c, since, until=None):
    """Codex 的输出速度（按轮次推算）：Σ输出 token ÷ Σ生成秒，数据来自 codex_speed 表。

    Codex 日志没有单次请求的起止时间，速度只能在每轮 task_complete 时算好落表；
    卡片、浮窗、徽标和图表那条虚线都取这一张表，口径才对得上。
    """
    sql = "select coalesce(sum(completion),0) co, coalesce(sum(seconds),0) sec from codex_speed where ts>=?"
    args = [since]
    if until is not None:
        sql += " and ts<=?"
        args.append(until)
    try:
        r = c.execute(sql, args).fetchone()
    except sqlite3.Error:
        return None
    return round(r["co"] / r["sec"], 2) if r["sec"] else None


def _codex_last_speed(c, now):
    """最后一个有轮次结束的 5 分钟窗口速度，供空闲时回退显示。"""
    end = c.execute("select max(ts) from codex_speed").fetchone()[0]
    if not end:
        return {"tps": None, "req": 0, "age_s": None, "at": None}
    r = c.execute("select count(*) n from codex_speed where ts>=? and ts<=?", (end - 299, end)).fetchone()
    return {"tps": _codex_speed(c, end - 299, end), "req": r["n"],
            "age_s": max(0.0, now - end), "at": end}


def _codex_speed_map(c, start, step, count):
    """每格的 Codex 速度（按轮次推算）：Σ输出 token ÷ Σ生成秒。

    Codex 不写单次请求的起止时间，只能从每轮结束时的 duration_ms、首 token 延迟和
    工具耗时反推生成时间（见 sync_codex）。拿不到就是这个格子的 None，前端不画线。
    """
    out = [None] * count
    try:
        rows = c.execute("""select cast((ts-?)/? as integer) i, sum(completion), sum(seconds)
                            from codex_speed where ts>=? group by 1""",
                         (start, step, start)).fetchall()
    except sqlite3.Error:
        return out
    for i, tok, secs in rows:
        if secs and tok and 0 <= i < count:
            out[i] = round(tok / secs, 2)
    return out


def _gap_label(sec):
    m = max(1, int(round(sec / 60.0)))
    if m < 60:
        return f"{m}m"
    if m < 1440:
        return f"{m // 60}h{m % 60:02d}m"
    d, rem = divmod(m, 1440)
    return f"{d}d" + (f"{rem // 60}h" if rem >= 60 else "")


def _budget_windows():
    """3h / 12h 预算窗口：默认 30 / 70 元，可用 LLM_USAGE_USTC_BUDGETS 覆盖。"""
    raw = os.environ.get("LLM_USAGE_USTC_BUDGETS", "").strip()
    if not raw:
        return USTC_BUDGET_WINDOWS
    parsed = []
    for part in raw.split(","):
        name, _, cap = part.partition("=")
        name = name.strip().lower()
        try:
            hours = int(name.rstrip("h"))
            limit = float(cap)
        except ValueError:
            continue
        if hours > 0 and limit > 0:
            parsed.append((name, hours, limit))
    return tuple(parsed) or USTC_BUDGET_WINDOWS


def _budget_window(now, hours):
    """按北京时间 0 点对齐的固定窗口：3h 是 00–03、03–06…，12h 是 00–12、12–24。"""
    span = hours * 3600
    start = math.floor((now + 8 * 3600) / span) * span - 8 * 3600
    return start, start + span


def local_budget_limits(c, now):
    """本机账本模式下的 3h / 12h 额度条：窗口内本机金额 ÷ 预算上限。

    网关的 /key/info 额度来自平台侧，本机模式不联网，所以用同一套预算上限
    和窗口边界，金额取本机 DSH 日志按单价表算出来的那份（已对过账）。
    """
    items = []
    for name, hours, cap in _budget_windows():
        start, end = _budget_window(now, hours)
        try:
            used = c.execute(
                "select coalesce(sum(spend),0) from events where provider='ustc-log' and ts>=? and ts<?",
                (start, now)).fetchone()[0]
        except sqlite3.Error:
            continue
        if cap <= 0:
            continue
        items.append({
            "provider": "ustc", "bucket": name, "slot": "", "minutes": None,
            "resets_at": datetime.fromtimestamp(end, TZ).isoformat(),
            "timestamp": now, "used_percent": round(100.0 * float(used or 0) / cap, 2),
            "source": "local",
        })
    return items


def overview(hours=24.0, step=300.0, days=14):
    with closing(connect()) as c:
        c.execute("BEGIN")
        return _overview(c, hours, step, days)


def _overview(c, hours, step, days):
    now = time.time()
    since = now - hours * 3600
    day0 = datetime.fromtimestamp(now, TZ).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp()

    def agg(where, args):
        r = c.execute(f"""select count(*) n, coalesce(sum(prompt),0) p, coalesce(sum(cached),0) ca,
                                 coalesce(sum(completion),0) co, coalesce(sum(reasoning),0) re,
                                 sum(spend) sp, sum(case when spend is not null then 1 else 0 end) spn,
                                 sum(case when ts <= t1 and t1 < t2 then completion else 0 end) tco,
                                 sum(case when ts <= t1 and t1 < t2 then t2 - t1 else 0 end) tdt,
                                 sum(case when ts <= t1 and t1 < t2 then t1 - ts else 0 end) tgap,
                                 sum(case when ts <= t1 and t1 < t2 then 1 else 0 end) tann
                          from events where {where}""", args).fetchone()
        return {
            "n": r["n"],
            "prompt": r["p"],
            "cached": r["ca"],
            "completion": r["co"],
            "reasoning": r["re"],
            "total": r["p"] + r["co"],
            "spend": r["sp"],
            "spend_rows": r["spn"],
            "tps": round(r["tco"] / r["tdt"], 2) if r["tdt"] else None,
            "ttft_ms": round(r["tgap"] / r["tann"] * 1000) if r["tann"] else None,
        }

    out = {
        "generated_at": now,
        "hours": hours,
        "providers": {},
        "models": [],
        "series": [],
    }

    for prov in ("ustc", "codex"):
        out["providers"][prov] = {
            "today": agg("provider=? and ts>=?", (prov, day0)),
            "hour1": agg("provider=? and ts>=?", (prov, now - 3600)),
            "m15": agg("provider=? and ts>=?", (prov, now - 900)),
            "m5": agg("provider=? and ts>=?", (prov, now - 300)),
            "all": agg("provider=?", (prov,)),
            "window": agg("provider=? and ts>=?", (prov, since)),
        }

    last_bill = c.execute(
        """select max(ts) from events where provider='ustc'""").fetchone()[0]
    billing = BILLING_SYNC
    state = LOCAL_SYNC
    basis = billing["checked_at"] or last_bill
    age_min = max(0, (now - basis) / 60) if basis is not None else 1000000000.0
    estimated = age_min > 15
    active = "ustc-log" if estimated else "ustc"
    if LOCAL_ONLY:
        # 本机账本模式：不看网关账单，金额始终按本机日志算，不显示「账单停更」
        basis = None
        age_min = 1000000000.0
        estimated = True
        active = "ustc-log"
    out["billing_age_min"] = round(age_min, 1)
    out["billing_seen"] = basis is not None
    out["billing_freshness_basis"] = (
        "local_only" if LOCAL_ONLY else ("last_sync" if billing["checked_at"] else "last_request"))
    out["local_only"] = LOCAL_ONLY
    if estimated:
        p = out["providers"]["ustc"]
        for name, lower in (
            ("today", day0),
            ("hour1", now - 3600),
            ("m15", now - 900),
            ("m5", now - 300),
            ("window", since),
        ):
            p[name] = agg("provider=? and ts>=?", (active, lower))
        p["all"] = agg("provider=?", (active,))
        p["estimated"] = True

    def last_speed(provs):
        """最后一个有输出的 5 分钟窗口速度，供空闲时回退显示。

        在候选来源里挑最近有计时的那一个，避免账单与本机日志重复计数。
        """
        best = None
        for prov in provs:
            mark = c.execute(
                """select max(ts) from events
                                where provider=? and t2 is not null and t2>t1""",
                (prov,)).fetchone()[0]
            if mark is None:
                continue
            if best is None or mark > best[0]:
                best = (mark, prov)
        if best is None:
            return {"tps": None, "tps_total": None, "req": 0, "age_s": None, "at": None}
        end, prov = best
        r = c.execute(
            """select coalesce(sum(completion),0) co, coalesce(sum(t2-t1),0) dt, count(*) n
                         from events where provider=? and t2>t1 and ts>=? and ts<=?""",
            (prov, end - 299, end)).fetchone()
        return {
            "tps": round(r["co"] / r["dt"], 2) if r["dt"] else None,
            "tps_total": _speed_total(c, prov, end - 299, end),
            "req": r["n"],
            "age_s": max(0.0, now - end),
            "at": end,
        }

    out["providers"]["ustc"]["last"] = last_speed(("ustc", "ustc-log"))
    out["providers"]["codex"]["last"] = _codex_last_speed(c, now)
    speed, speed_source = _current_speed(c, now)
    out["providers"]["ustc"]["m5"]["tps"] = speed
    out["providers"]["ustc"]["m5"]["tps_total"] = (
        _speed_total(c, speed_source, now - 300, now) if speed_source else None)
    out["providers"]["ustc"]["speed_source"] = speed_source
    # Codex 的 tps 走按轮次推算那张表，不然卡片/浮窗/徽标一直是「—」，只有图表上有数
    for name, lower in (("m5", now - 300), ("m15", now - 900), ("hour1", now - 3600),
                        ("today", day0), ("window", since)):
        out["providers"]["codex"][name]["tps"] = _codex_speed(c, lower)

    def model_rows(extra="", params=()):
        return [dict(r) for r in c.execute(
            f"""select provider, model, count(*) n, sum(prompt) prompt, sum(cached) cached,
                       sum(completion) completion, sum(spend) spend
                from events where ts>=? {extra} group by provider, model
                order by (sum(prompt)+sum(completion)) desc, provider, model limit 20""",
            (since, *params))]

    out["models"] = model_rows()
    out["display_models"] = model_rows("and provider in (?, 'codex')", (active,))

    buckets = 24
    span = hours * 3600 / buckets

    out["series"] = [
        {
            "t": since + i * span,
            "label": datetime.fromtimestamp(since + i * span, TZ).strftime("%H:%M"),
            **{p: {"total": 0, "n": 0} for p in ("ustc", "ustc_local", "codex")},
        }
        for i in range(buckets)
    ]

    for i, prov, total, count in c.execute(
            """select min(23, cast((ts-?) / ? as integer)), provider, sum(prompt+completion), count(*)
           from events where ts>=? and ts<? and provider in ('ustc','ustc-log','codex')
           group by 1, 2""",
            (since, span, since, now)):
        out["series"][i]["ustc_local" if prov == "ustc-log" else prov] = {
            "total": total, "n": count}

    short_step = min(3600.0, max(30.0, float(step)))

    last_any = c.execute(
        """select max(ts) from events
                            where provider in ('ustc','ustc-log','codex')""").fetchone()[0]
    lo = min(now - 172800, (last_any or now) - 1800)
    lo = max(lo, now - 4000 * short_step, now - 1209600)
    a0 = (int(lo) // short_step + 1) * short_step
    cells = max(1, int((now - a0) // short_step) + 1)

    def stamp(ts):
        d = datetime.fromtimestamp(ts, TZ)
        return d.strftime("%H:%M:%S" if short_step < 60 else "%H:%M")

    raw = [
        {
            "t": a0 + i * short_step,
            "label": stamp(a0 + i * short_step),
            **{p: {"total": 0, "n": 0, "tps": None}
               for p in ("ustc", "ustc_local", "codex")},
        }
        for i in range(cells)
    ]

    for i, prov, total, count, tco, tdt in c.execute(
            """select min(?, cast((ts-?) / ? as integer)), provider, sum(prompt+completion), count(*),
                  sum(case when ts <= t1 and t1 < t2 then completion else 0 end),
                  sum(case when ts <= t1 and t1 < t2 then t2 - t1 else 0 end)
           from events where ts>=? and provider in ('ustc','ustc-log','codex')
           group by 1, 2""",
            (cells - 1, a0, short_step, a0)):
        key = "ustc_local" if prov == "ustc-log" else prov
        raw[i][key] = {
            "total": total,
            "n": count,
            "tps": round(tco / tdt, 2) if tdt else None,
        }

    codex_tps = _codex_speed_map(c, a0, short_step, cells)
    for i, rate in enumerate(codex_tps):
        if rate is None:
            continue
        raw[i]["codex"]["tps"] = rate

    def busy(cell):
        return bool(cell["ustc"]["n"] or cell["ustc_local"]["n"] or cell["codex"]["n"])

    empty = {}
    i = 0
    while i < cells:
        if busy(raw[i]):
            i += 1
            continue
        j = i
        while j < cells and not busy(raw[j]):
            j += 1
        if j - i >= GAP_CELLS:
            empty[i] = j - i
        i = j

    series = []
    i = 0
    while i < cells:
        run = empty.get(i)
        if run:
            to_ts = a0 + (i + run) * short_step if i + run < cells else now
            label = _gap_label(run * short_step)
            series.append({
                "t": a0 + i * short_step,
                "label": label,
                "brk": True,
                "gap_s": run * short_step,
                "gap_label": label,
                "from_label": stamp(a0 + i * short_step),
                "to_label": stamp(to_ts),
                **{p: {"total": 0, "n": 0, "tps": None}
                   for p in ("ustc", "ustc_local", "codex")},
            })
            i += run
        else:
            series.append(raw[i])
            i += 1

    if len(series) > SHORT_CELLS:
        series = series[-SHORT_CELLS:]

    if any(cell.get("brk") for cell in series):
        while series and not series[0].get("brk") and not busy(series[0]):
            series.pop(0)
        while series and series[0].get("brk"):
            series.pop(0)

    out["short"] = {
        "step": short_step,
        "buckets": len(series),
        "cells": len(series),
        "gap_cells": GAP_CELLS,
        "gap_s": GAP_CELLS * short_step,
        "start": series[0]["t"] if series else a0,
        "end": now,
        "series": series,
    }

    day_count = min(60, max(7, int(days)))
    lo = day0 - (day_count - 1) * 86400
    by_day = {}
    for d_, prov, n, tok, spend, tco, tdt, tgap, tann in c.execute(
            """select date(ts,'unixepoch','+8 hours') d, provider, count(*), sum(prompt+completion),
                  sum(spend),
                  sum(case when ts <= t1 and t1 < t2 then completion else 0 end),
                  sum(case when ts <= t1 and t1 < t2 then t2 - t1 else 0 end),
                  sum(case when ts <= t1 and t1 < t2 then t1 - ts else 0 end),
                  sum(case when ts <= t1 and t1 < t2 then 1 else 0 end)
           from events where ts>=? and provider in ('ustc','ustc-log','codex')
           group by 1, 2""", (lo,)):
        by_day[(d_, prov)] = {
            "n": n,
            "total": tok or 0,
            "spend": spend,
            "tco": tco or 0,
            "tdt": tdt or 0,
            "tgap": tgap or 0,
            "tann": tann or 0,
        }

    out["daily"] = []
    for index in range(day_count):
        key = datetime.fromtimestamp(lo + index * 86400, TZ).strftime("%Y-%m-%d")
        pick = (
            by_day.get((key, "ustc-log")) or by_day.get((key, "ustc"))
            if estimated
            else by_day.get((key, "ustc")) or by_day.get((key, "ustc-log"))
        ) or {}
        codex = by_day.get((key, "codex")) or {}
        out["daily"].append({
            "date": key,
            "label": key[5:],
            "n": pick.get("n", 0) + codex.get("n", 0),
            "total": pick.get("total", 0) + codex.get("total", 0),
            "spend": pick.get("spend"),
            "tps": round(pick["tco"] / pick["tdt"], 2) if pick.get("tdt") else None,
            "ttft_ms": round(pick["tgap"] / pick["tann"] * 1000) if pick.get("tann") else None,
            "ustc": {"total": pick.get("total", 0), "n": pick.get("n", 0)},
            "codex": {"total": codex.get("total", 0), "n": codex.get("n", 0)},
        })

    codex_limits = _read_codex_quota(c, now)
    live = CODEX_LIVE
    if live["items"] and live["at"] and now - live["at"] < CODEX_LIVE_STALE:
        codex_limits = live["items"]
    # 本机账本模式（或没有在线额度时）：3h / 12h 额度条按本机日志算
    local_limits = local_budget_limits(c, now) if LOCAL_ONLY else []
    out["limits"] = [*local_limits, *LIMITS, *codex_limits]
    out["codex_quota"] = {
        "source": "live" if codex_limits is live["items"] else "log",
        "at": live["at"],
        "miss": bool(live["missing"]),
        "error": live["error"],
    }
    errors = dict(state["errors"])
    if billing["error"]:
        errors["USTC 在线采集"] = billing["error"]
    out["collection"] = {"ready": state["ready"], "errors": errors}

    lo30 = day0 - 2592000
    bill = agg("provider='ustc' and ts>=? and ts<?", (lo30, day0))
    local = agg("provider='ustc-log' and ts>=? and ts<?", (lo30, day0))
    out["reconcile"] = {
        "bill": bill,
        "local": local,
        "other": {
            "n": bill["n"] - local["n"],
            "total": bill["total"] - local["total"],
            "spend": (bill["spend"] or 0) - (local["spend"] or 0),
        },
        "bill_stale": age_min > 15,
        "window_days": 30,
    }

    out["unbilled"] = [
        {"provider": r[0], "n": r[1], "total": r[2], "spend": r[3]}
        for r in c.execute("""select provider, count(*), sum(prompt+completion), sum(spend)
                              from events where provider='other-gw' and source='computed' group by 1""")
    ]

    today_key = datetime.fromtimestamp(now, TZ).strftime("%Y-%m-%d")
    rows = c.execute("""
        select b.d, b.n, b.tok, coalesce(l.n,0), coalesce(l.tok,0)
        from (select date(ts,'unixepoch','+8 hours') d, count(*) n,
                     sum(prompt+completion) tok from events
              where provider='ustc' and (prompt+completion) > 0 group by 1) b
        left join (select date(ts,'unixepoch','+8 hours') d, count(*) n,
                          sum(prompt+completion) tok from events
                   where provider='ustc-log' group by 1) l on b.d = l.d
        where b.n >= 20 and b.d < ?
        order by b.d desc limit 14""", (today_key,)).fetchall()
    per_day = []
    for d_, bn, btok, ln, ltok in rows:
        per_day.append({
            "d": d_,
            "count_pct": round(ln / bn * 100, 2) if bn else None,
            "token_pct": round((ltok / btok - 1) * 100, 2) if btok else None,
        })

    if per_day:
        tvals = sorted(x["token_pct"] for x in per_day[:7] if x["token_pct"] is not None)
        cvals = sorted(x["count_pct"] for x in per_day[:7] if x["count_pct"] is not None)
        out["coverage"] = {
            "token_median": tvals[len(tvals) // 2] if tvals else None,
            "token_worst": min(tvals) if tvals else None,
            "count_median": cvals[len(cvals) // 2] if cvals else None,
            "days": len(per_day),
            "per_day": per_day,
        }
    else:
        out["coverage"] = None
    return out


import time
from datetime import datetime


def _local_provider(c, since):
    """实时口径走本机日志；近期没有日志时退回账单（账单只有轮询粒度）。"""
    row = c.execute("select count(*) from events where provider='ustc-log' and ts>=?",
                    (since,)).fetchone()
    return 'ustc-log' if row[0] else 'ustc'


def summary(now=None):
    """/api/summary —— DSH badge 用的旧契约，字段名一个不动，值来自统一库。

    badge 只读这几个键：h1.total/req、m5.total/tps/idle_s/start_local/end_local/
    last_call_local/req、ttft_ms、day.total/spend、budgets[]。多给的字段无所谓。
    """
    now = time.time() if now is None else now
    c = connect()
    try:
        prov = _local_provider(c, now - 3600)

        def window(since):
            r = c.execute('select count(*) n, coalesce(sum(prompt),0) p,\n                                    coalesce(sum(cached),0) ca, coalesce(sum(completion),0) co,\n                                    sum(case when t2 is not null and t2>t1 then completion end) tco,\n                                    sum(case when t2 is not null and t2>t1 then t2-t1 end) tdt,\n                                    sum(case when t1 is not null and t1>ts then t1-ts end) tgap,\n                                    sum(case when t1 is not null and t1>ts then 1 else 0 end) tann,\n                                    max(ts) last\n                             from events where provider=? and ts>=?',
                          (prov, since)).fetchone()
            return {'n': r['n'],
                    'total': r['p'] + r['co'], 'p': r['p'], 'ca': r['ca'],
                    'co': r['co'], 'tps': r['tco'] / r['tdt'] if r['tdt'] else None,
                    'ttft': r['tgap'] / r['tann'] * 1000 if r['tann'] else None,
                    'last': r['last']}

        m5, h1 = window(now - 300), window(now - 3600)
        day0 = datetime.fromtimestamp(now, TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        day = window(day0.timestamp())

        checked = BILLING_SYNC.get('checked_at')
        bill_fresh = bool(checked and now - checked < 900)
        if bill_fresh:
            spend = c.execute("select sum(spend) from events where provider='ustc' and ts>=?",
                              (day0.timestamp(),)).fetchone()[0]
        else:
            spend = c.execute("select sum(spend) from events where provider='ustc-log' and ts>=?",
                              (day0.timestamp(),)).fetchone()[0]

        def hhmm(ts):
            return datetime.fromtimestamp(ts, TZ).strftime('%H:%M') if ts else None

        def last_speed():
            """空闲时徽标显示"最后的速度"：取最后一个有输出的 5 分钟窗口。

            近 5 分钟没有调用时 m5.tps 为 None，徽标会退回这个值，配合 idle_s
            说明时效，不会只剩一个「— tok/s」。账单和本机日志里挑更近的那份，
            避免同一批请求算两遍。
            """
            best = None
            for candidate in (prov, 'ustc-log', 'ustc'):
                mark = c.execute('select max(ts) from events\n                                    where provider=? and t2 is not null and t2>t1',
                                 (candidate,)).fetchone()[0]
                if mark is None:
                    continue
                if best is None or mark > best[0]:
                    best = (mark, candidate)
            if best is None:
                return None
            end, pick = best
            r = c.execute('select coalesce(sum(completion),0) co, coalesce(sum(t2-t1),0) dt,\n                                    count(*) n\n                             from events where provider=? and t2>t1 and ts>=? and ts<=?',
                          (pick, end - 299, end)).fetchone()
            if not r['dt']:
                return None
            return {'tps': round(r['co'] / r['dt'], 2),
                    'tps_total': _speed_total(c, pick, end - 299, end),
                    'req': r['n'],
                    'age_s': max(0.0, now - end), 'at_local': hhmm(end)}

        last = last_speed()
        speed, speed_source = _current_speed(c, now)
        return {
            'ok': True, 'generated_at': now, 'source': prov,
            'h1': {'total': h1['total'], 'req': h1['n'], 'tps': h1['tps']},
            'm5': {'total': m5['total'], 'req': m5['n'], 'tps': speed,
                   'tps_total': _speed_total(c, speed_source, now - 300, now) if speed_source else None,
                   'idle_s': now - m5['last'] if m5['last'] else None,
                   'start_local': hhmm(now - 300), 'end_local': hhmm(now),
                   'last_call_local': hhmm(m5['last'])},
            'speed_source': speed_source,
            'day': {'total': day['total'], 'req': day['n'], 'spend': spend},
            'last': last,
            'ttft_ms': round(h1['ttft'], 1) if h1['ttft'] else None,
            'budgets': [],
        }
    finally:
        c.close()


import os
import time
import threading


def open_url(url):
    """用默认浏览器打开看板。

    进程如果被提权（从管理员终端、计划任务或"以管理员身份运行"启动），直接
    webbrowser.open 会拉起一个管理员权限的浏览器实例；之后普通权限的浏览器
    再打开同一浏览器就会弹"现有实例正在以提升的权限运行，是否用普通权限重启"。
    所以提权时把这个动作交给非提权的 explorer 转发，浏览器始终以普通权限启动。
    """
    import webbrowser
    if os.name == 'nt':
        try:
            import ctypes
            if ctypes.windll.shell32.IsUserAnAdmin():
                import subprocess
                subprocess.Popen(['explorer.exe', url])
                return
        except OSError:
            pass
    webbrowser.open(url)


DASHBOARD_TITLE = "LLM 用量看板"
# 浏览器主进程的镜像名；浏览器窗口标题跟着活动标签走，只靠标题认不出"同一个窗口"
BROWSER_IMAGES = {
    "chrome.exe", "msedge.exe", "brave.exe", "opera.exe",
    "firefox.exe", "vivaldi.exe", "arc.exe",
}
# 上次抬起过的窗口句柄等状态，给 dashboard_open 复用
DASH_STATE = {"opened_at": 0.0, "action": None, "window": None, "hwnd": None, "error": None}
# 页面心跳：看板页每 10 秒打一次 /api/dashboard/alive，关页时发 /api/dashboard/closed
DASH_SEEN = {"ts": 0.0}
DASH_ALIVE_WINDOW = 120.0


def _enum_windows():
    """[(hwnd, 标题, pid, 窗口类, 是否可见)]；只调 user32，出错返回空表。"""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    out = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lparam):
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        cls = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(hwnd, cls, 256)
        title = ''
        n = u.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value
        out.append((hwnd, title, pid.value, cls.value, bool(u.IsWindowVisible(hwnd))))
        return True

    u.EnumWindows(proc(cb), 0)
    return out


def _proc_image(pid):
    """进程 exe 名（小写）；拿不到返回空串。"""
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(4096, False, pid)
    if not h:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
    except OSError:
        pass
    finally:
        k.CloseHandle(h)
    return ''


def _force_foreground(hwnd):
    """恢复/最大化窗口并抢到前台。

    后台进程直接 SetForegroundWindow 常被系统的「防抢焦点」挡下来（返回 0、窗口不动），
    所以先把自己的输入线程挂到当前前台窗口上，失败再模拟一次 ALT 解锁。
    """
    import ctypes
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)
    if not u.IsZoomed(hwnd):
        u.ShowWindow(hwnd, 3)
    fg = u.GetForegroundWindow()
    tid_fg = u.GetWindowThreadProcessId(fg, None) if fg else 0
    tid_me = k.GetCurrentThreadId()
    attached = False
    if tid_fg and tid_fg != tid_me:
        try:
            attached = bool(u.AttachThreadInput(tid_me, tid_fg, True))
        except OSError:
            attached = False
    ok = bool(u.SetForegroundWindow(hwnd))
    if not ok:
        vk_alt, keyup = 18, 2
        u.keybd_event(vk_alt, 0, 0, 0)
        u.keybd_event(vk_alt, 0, keyup, 0)
        ok = bool(u.SetForegroundWindow(hwnd))
    u.BringWindowToTop(hwnd)
    try:
        u.SwitchToThisWindow(hwnd, True)
    except OSError:
        pass
    if attached:
        try:
            u.AttachThreadInput(tid_me, tid_fg, False)
        except OSError:
            pass
    return ok


def _page_alive(window=DASH_ALIVE_WINDOW):
    """看板页面还开着吗——只信页面自己的心跳，不信窗口标题。"""
    return time.time() - (DASH_SEEN.get('ts') or 0.0) <= window


def _page_seen(alive):
    DASH_SEEN['ts'] = time.time() if alive else 0.0
    return DASH_SEEN['ts']


def _find_dashboard_window():
    """正在显示看板的浏览器窗口 (hwnd, 标题)；没有返回 None。

    先按标题找「LLM 用量看板」；找不到再退回上次抬过的窗口句柄——浏览器窗口标题
    跟着活动标签走，切走后标题里就没有看板字样了，但窗口还是同一个。
    """
    windows = [(hwnd, title, pid) for hwnd, title, pid, _cls, visible in _enum_windows() if visible]
    for hwnd, title, pid in windows:
        if DASHBOARD_TITLE in title and _proc_image(pid) in BROWSER_IMAGES:
            return hwnd, title

    remembered = DASH_STATE.get('hwnd')
    if remembered and _page_alive():
        for hwnd, title, pid in windows:
            if hwnd == remembered and _proc_image(pid) in BROWSER_IMAGES:
                return hwnd, title
    return None


def _watch_and_raise(seconds=8.0):
    """浏览器冷启动要几秒才有窗口，后台等它出现再抬前台（不阻塞请求）。"""

    def run():
        end = time.time() + seconds
        while time.time() < end:
            hit = _find_dashboard_window()
            if hit:
                _force_foreground(hit[0])
                DASH_STATE.update(hwnd=hit[0], window=hit[1])
                return
            time.sleep(0.2)

    threading.Thread(target=run, daemon=True).start()


def dashboard_open(port=None):
    """有看板窗口就抬到最前；没有才新开，开完再等窗口出现抬起来。

    返回的 action 说明这次到底做了什么：focused（复用已有窗口）、browser
    （2.5 秒内连点，只把浏览器窗口抬起来）、opened（新开了一个标签页）。
    """
    port = port or DEFAULT_PORT
    url = f'http://127.0.0.1:{port}/'
    if os.name != 'nt':
        open_url(url)
        DASH_STATE.update(opened_at=time.time(), action='opened', window=None, error=None)
        return {'ok': True, 'action': 'opened', 'window': None, 'page': False}

    try:
        hit = _find_dashboard_window()
    except OSError as exc:
        hit, DASH_STATE['error'] = None, str(exc)

    if hit:
        _force_foreground(hit[0])
        DASH_STATE.update(opened_at=time.time(), action='focused', window=hit[1], hwnd=hit[0])
        return {'ok': True, 'action': 'focused', 'window': hit[1], 'page': _page_alive()}

    if time.time() - (DASH_STATE.get('opened_at') or 0) < 2.5:
        try:
            for hwnd, title, pid, cls, visible in _enum_windows():
                if visible and title and cls == 'Chrome_WidgetWin_1' and _proc_image(pid) in BROWSER_IMAGES:
                    _force_foreground(hwnd)
                    DASH_STATE.update(action='browser', window=title, hwnd=hwnd)
                    return {'ok': True, 'action': 'browser', 'window': title, 'page': _page_alive()}
        except OSError:
            pass

    try:
        open_url(url)
    except OSError as exc:
        DASH_STATE.update(action='failed', error=str(exc))
        return {'ok': False, 'action': 'failed', 'error': str(exc), 'page': _page_alive()}

    DASH_STATE.update(opened_at=time.time(), action='opened', window=None)
    _watch_and_raise()
    return {'ok': True, 'action': 'opened', 'window': None, 'page': _page_alive()}


import argparse
import json
import logging
import math
import os
import socket
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def _send(self, code, body, ctype='application/json'):
        self.send_response(code)
        self.send_header('Content-Type', ctype + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header(
            'Content-Security-Policy',
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, value):
        self._send(code, json.dumps(value, ensure_ascii=False, allow_nan=False).encode())

    def do_POST(self):
        host = self.headers.get('Host')
        if host not in {
            f'127.0.0.1:{self.server.server_port}',
            f'localhost:{self.server.server_port}',
        }:
            self._json(403, {'error': '仅支持本机访问'})
            return

        origin = self.headers.get('Origin')
        if origin and not _local_origin(origin):
            self._json(403, {'error': '来源不受信任'})
            return
        if self.path == '/api/widget/open':
            signal = self.server.widget_signal
            if signal is None:
                self._json(409, {'error': '当前未启用悬浮窗。源码启动时可加 --widget。'})
                return
            signal.set()
            self._json(200, {'ok': True})
            return
        if self.path == '/api/dashboard/open':
            self._json(200, dashboard_open(self.server.server_port))
            return
        if self.path == '/api/dashboard/closed':
            _page_seen(False)
            self._json(200, {'ok': True})
            return
        self._json(404, {'error': 'not found'})

    def do_GET(self):
        if self.headers.get('Host') not in {
            f'127.0.0.1:{self.server.server_port}',
            f'localhost:{self.server.server_port}',
        }:
            self._json(400, {'error': '仅支持本机访问'})
            return
        try:
            u = urlparse(self.path)
            if u.path in STATIC:
                filename, ctype = STATIC[u.path]
                self._send(200, (HERE / 'web' / filename).read_bytes(), ctype)
                return
            if u.path == '/api/overview':
                query = parse_qs(u.query, keep_blank_values=True)
                hours = float(query.get('hours', ['24'])[0])
                step = float(query.get('step', ['300'])[0])
                days = int(float(query.get('days', ['14'])[0]))
                if not (math.isfinite(hours) and 1 / 60 <= hours <= 8784):
                    raise ValueError
                if not (math.isfinite(step) and 1 <= step <= 86400):
                    raise ValueError
                if not 1 <= days <= 400:
                    raise ValueError
                self._json(200, overview(hours, step, days))
                return
            if u.path == '/api/summary':
                self._json(200, summary())
                return
            if u.path == '/api/dashboard/alive':
                _page_seen(True)
                self._json(200, {'ok': True})
                return
            if u.path == '/healthz':
                self._json(200, {'ok': True})
                return
            self._json(404, {'error': 'not found'})
        except ValueError:
            self._json(400, {'error': 'hours/step/days 参数不合法'})
        except ConnectionError:
            return
        except (OSError, sqlite3.Error):
            LOG.error('看板读取失败，请检查数据目录、磁盘空间和 SQLite 库')
            self._json(503, {'error': '暂时无法读取用量数据，请稍后重试'})


def sync_all(online=False):
    global LOCAL_SYNC
    from sources import dsh_log
    errors = {}
    table = dsh_log.price_table()
    if dsh_log.PRICE_WARNING:
        errors['price'] = dsh_log.PRICE_WARNING
    tasks = [
        ('DSH', lambda: sync_dsh(table)),
        ('Codex', sync_codex),
    ]
    if not LOCAL_ONLY:
        tasks.insert(0, ('USTC 账单库', lambda: sync_ustc(table=table)))
        if not online:
            tasks.insert(1, ('USTC 历史账单', lambda: sync_ustc(BILL_DB, table)))
    for name, task in tasks:
        try:
            task()
        except RuntimeError as exc:
            errors[name] = str(exc)
        except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
            errors[name] = f'采集失败（{type(exc).__name__}），下轮重试'
    previous = LOCAL_SYNC
    LOCAL_SYNC = {'ready': True, 'errors': errors}
    if errors and errors != previous['errors']:
        LOG.warning('采集状态 %s', errors)


def poll_billing(collector):
    global LIMITS, BILLING_SYNC
    try:
        if collector.poll_once(verbose=False) < 0:
            detail = collector.STATE.get('last_err') or '拉取失败'
            raise RuntimeError(detail)
        sync_ustc(BILL_DB)
        BILLING_SYNC = {'checked_at': time.time(), 'error': None}
    except (RuntimeError, OSError, sqlite3.Error, ValueError, TypeError) as exc:
        # 账单接口失败（例如这个 Key 不允许 /spend/logs/v2）时也把 /key/info 的额度刷一下：
        # poll_once 里已经顺手刷过，这里只是兜底，失败不额外报错。
        try:
            collector.refresh_budget(verbose=False)
        except Exception:  # noqa: BLE001
            pass
        BILLING_SYNC = {**BILLING_SYNC, 'error': str(exc) or '拉取失败'}
    # 额度（/key/info 的 3h / 12h 预算）和账单是两条接口：账单挂了这排照样显示
    limits = collector.STATE.get('budget', []) if time.time() - collector.STATE['budget_ts'] < 300 else []
    LIMITS = [
        {
            'provider': 'ustc', 'bucket': b['window'], 'slot': '',
            'minutes': None, 'resets_at': b['reset_at'], 'timestamp': collector.STATE['budget_ts'],
            'used_percent': 100 * b['used'] / b['max'],
        }
        for b in limits if b['used'] is not None and b['max'] > 0
    ]


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if os.name == 'nt':
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _acquire_instance():
    if os.name != 'nt':
        return None
    import msvcrt
    APP_DIR.mkdir(parents=True, exist_ok=True)
    file = (APP_DIR / 'instance.lock').open('a+b')
    file.seek(0)
    try:
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        file.close()
        raise RuntimeError('看板已在运行，或实例锁不可用。')
    return file


def _local_origin(origin):
    try:
        parsed = urlparse(origin)
    except ValueError:
        return False
    return parsed.scheme in ('http', 'https') and parsed.hostname in ('127.0.0.1', 'localhost')


def _configured_source():
    """APP_DIR/settings.json 里的 source，供双击启动时固定采集模式。"""
    try:
        value = json.loads((APP_DIR / 'settings.json').read_text(encoding='utf-8')).get('source')
    except (OSError, ValueError, TypeError):
        return 'local'
    return value if value in ('local', 'both') else 'local'


def _import_bills_enabled():
    """本机模式下是否仍然导入旧账单库（默认关；settings 或环境变量可开）。"""
    raw = os.environ.get("LLM_USAGE_IMPORT_BILLS", "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    try:
        return bool(json.loads((APP_DIR / 'settings.json').read_text(encoding='utf-8')).get('import_bills'))
    except (OSError, ValueError, TypeError):
        return False


def main():
    global LOCAL_ONLY
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=DEFAULT_PORT, metavar='1–65535')
    ap.add_argument('--source', choices=('local', 'both'), default=None,
                    help='采集模式；缺省读 settings.json，没有则 local')
    browser = ap.add_mutually_exclusive_group()
    browser.add_argument('--open', action='store_true', help='启动时同时打开网页（默认只显示浮窗）')
    browser.add_argument('--no-open', action='store_true', help='不打开网页')
    ap.add_argument('--widget', action=argparse.BooleanOptionalAction, default=None,
                    help='启动置顶浮窗（默认开启）')
    args = ap.parse_args()
    if not 1 <= args.port <= 65535:
        ap.error('--port 必须在 1–65535 之间')

    instance = _acquire_instance()
    try:
        init()
        from logging.handlers import RotatingFileHandler
        handler = RotatingFileHandler(APP_DIR / 'dashboard.log', maxBytes=256000, backupCount=1,
                                      encoding='utf-8')
        logging.basicConfig(level=logging.INFO, handlers=[handler])
        if DATA_DIR_FALLBACK:
            LOG.warning('系统数据目录不可写，已改用程序旁的 data 目录：%s', APP_DIR)
        os.environ.setdefault('USTC_TOKEN_CACHE', str(APP_DIR / 'dsh-usage-cache.json'))
        if not os.environ.get('USTC_TOKEN_PRICES'):
            price_path = next((p for p in (HERE / 'prices.json', LEGACY_ROOT / 'prices.json') if p.is_file()),
                      HERE / 'prices.json')
            os.environ['USTC_TOKEN_PRICES'] = str(price_path)
        collector = None
        source = args.source or _configured_source()
        if source == 'both':
            try:
                import monitor as monitor_module
            except ImportError:
                monitor_module = None
            if monitor_module is not None and monitor_module.ensure_key():
                collector = monitor_module
                collector.DB_PATH = str(BILL_DB)
                if not BILL_DB.exists():
                    collector.init_db()
            elif args.source == 'both':
                raise RuntimeError('在线账单模式缺少 USTC_API_KEY。可用默认本机模式启动。')
            else:
                LOG.warning('settings.json 要求在线账单，但缺少 USTC_API_KEY；已回退本机模式')
        LOCAL_ONLY = collector is None and not _import_bills_enabled()

        def loop(task, every=10):
            while True:
                try:
                    task()
                except Exception:  # noqa: BLE001 - 采集线程不能因为一次失败就退出
                    LOG.exception('采集循环异常')
                time.sleep(every)

        with LocalServer(('127.0.0.1', args.port), Handler) as srv:
            url = f'http://127.0.0.1:{args.port}/'
            threading.Thread(target=loop, args=(lambda: sync_all(collector is not None),), daemon=True).start()
            threading.Thread(target=loop, args=(refresh_codex_quota, 30), daemon=True).start()
            if collector:
                threading.Thread(target=loop, args=(lambda: poll_billing(collector),), daemon=True).start()
            open_browser = bool(args.open)
            with_widget = args.widget if args.widget is not None else True

            def open_dashboard():
                threading.Thread(target=dashboard_open, args=(args.port,), daemon=True).start()

            widget = None
            if with_widget:
                try:
                    from floating import UsageWidget, tk
                    signal = threading.Event()
                    widget = UsageWidget(overview, open_dashboard, APP_DIR / 'widget.json', signal)
                    srv.widget_signal = signal
                except ImportError as exc:
                    LOG.warning('悬浮窗依赖不可用：%s', type(exc).__name__)
                except tk.TclError as exc:
                    LOG.warning('无法创建悬浮窗：%s', type(exc).__name__)

            if widget is None and not open_browser and not args.no_open:
                open_browser = True
                LOG.warning('浮窗不可用，改为打开网页看板')
            LOG.info('启动 v%s 端口=%d 浮窗=%s 网页=%s 采集=%s 数据=%s',
                     APP_VERSION, args.port, widget is not None, open_browser,
                     '在线账单+本机' if collector else '仅本机', APP_DIR)
            if open_browser:
                open_dashboard()
            if sys.stdout:
                print(url, flush=True)
            if widget is None:
                srv.serve_forever()
            else:
                server_thread = threading.Thread(target=srv.serve_forever, daemon=True)
                server_thread.start()
                try:
                    widget.run()
                finally:
                    srv.shutdown()
                    server_thread.join()
    finally:
        if instance:
            instance.close()


def entry():
    try:
        main()
    except KeyboardInterrupt:
        return 0
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        detail = f'{type(exc).__name__}: {exc}'
        if isinstance(exc, RuntimeError):
            message = f'{exc}\n{APP_DIR}'
        elif isinstance(exc, sqlite3.Error):
            message = f'用量数据库无法打开或恢复，请保留数据库及 WAL 文件。\n{detail}\n{APP_DIR}'
        else:
            message = f'无法启动，请检查端口是否被占用、磁盘空间与目录权限。\n{detail}\n{APP_DIR}'
        if sys.stderr:
            print(message, file=sys.stderr)
        elif os.name == 'nt' and '--no-open' not in sys.argv:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, 'LLM 用量看板', 16)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(entry())
