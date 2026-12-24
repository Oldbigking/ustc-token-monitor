from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import integrated as app
import monitor
from sources import dsh_log
import zstandard


def line(kind, ms=0, data=None, **extra):
    return json.dumps({"type": kind, "time": ms, "data": data, **extra}).encode() + b"\n"


def dsh_record(end=5000, first=4000):
    return line("assistant/message", end, {
        "turn": "t", "step": 1, "stream": [{"time": first}],
        "message": {"source": {"provider": "ustc", "model": "test"},
                    "content": "PRIVATE_DSH_BODY"},
        "usage": {"inputTokens": 10, "cacheReadTokens": 20, "cacheWriteTokens": 30,
                  "outputTokens": 5},
    })


class Regression(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache = self.root / "cache.json"
        self.dsh = self.root / "dsh"
        self.codex = self.root / "codex"
        self.dst = self.root / "derived.db"
        self.src = self.root / "usage.db"
        self.patch(app, DB=self.dst, CODEX_HOME=self.codex, USTC_DB=self.src,
                   APP_DIR=self.root, HERE=self.root, BILL_DB=self.root / "own-bill.db", IMPORT_STAMPS={})
        self.patch(monitor, DB_PATH=self.src)
        env = patch.dict(os.environ, {"USTC_TOKEN_CACHE": str(self.cache),
                                      "USTC_TOKEN_DSH_ROOT": str(self.dsh),
                                      "USTC_TOKEN_PRICES": str(Path(app.__file__).resolve().parent / "prices.json")})
        env.start()
        self.addCleanup(env.stop)
        monitor.init_db()
        app.init()

    def patch(self, obj, **settings):
        manager = patch.multiple(obj, **settings)
        manager.start()
        self.addCleanup(manager.stop)

    def put(self, name, *frames):
        p = self.dsh / "workspace" / name / "session.v4.jsonl.zstd"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"".join(zstandard.ZstdCompressor().compress(f) for f in frames))
        return p

    def test_multiframe_fork_headers_timing_and_privacy(self):
        step = lambda ms: line("step/start", ms, {"turn": "t", "step": 1})
        comp = lambda ident: line("compaction/summary", 6000, {
            "compactionId": ident, "provider": "ustc", "model": "test",
            "usage": {"inputTokens": 8},
        })
        self.put("z-mixed", line("session", createdAt=1) + step(3000) + dsh_record(),
                 line("session", createdAt=3, isSeeded=True) + step(4500) + dsh_record()
                 + comp("a") + comp("b") + line("assistant/attempt", 8000, {"usage": {"inputTokens": 99}}))
        self.put("a-fork", line("session", createdAt=2, isSeeded=True) + step(4500) + dsh_record())
        events = dsh_log.load_events()
        self.assertEqual([item["kind"] for item in events], ["call", "compact", "compact"])
        self.assertEqual((events[0]["t0"], events[0]["t1"], events[0]["t2"]), (3, 4, 5))
        self.assertEqual(dsh_log.as_rows(events)[0][6:9], (60, 5, 50))
        self.assertNotIn("PRIVATE_DSH_BODY", self.cache.read_text())
        self.assertEqual(monitor.poll_local(False), 3)
        monitor.poll_local(False)
        with closing(sqlite3.connect(self.src)) as c:
            self.assertEqual(c.execute("select count(*) from requests").fetchone()[0], 3)
        self.assertNotIn(b"PRIVATE_DSH_BODY", self.src.read_bytes())

    def test_truncated_frame_is_not_cached(self):
        p = self.put("partial", line("session", createdAt=10), dsh_record())
        complete = p.read_bytes()
        p.write_bytes(complete[:-2])
        self.assertEqual(dsh_log.load_events(), [])
        self.assertIsNotNone(dsh_log.LAST_ERROR)
        self.assertFalse(self.cache.exists())
        p.write_bytes(complete)
        self.assertEqual(len(dsh_log.load_events()), 1)
        self.assertEqual(json.loads(self.cache.read_text())["v"], dsh_log.CACHE_VERSION)

    def test_reversed_timing_is_excluded(self):
        bad = line("step/start", 4500, {"turn": "t", "step": 1}) + dsh_record(5000, 4000)
        self.put("timing", line("session", createdAt=1) + bad)
        event, = dsh_log.load_events()
        self.assertLess(event["t0"], event["t2"])
        self.assertIsNone(event["t1"])
        self.assertEqual(app._iso_to_epoch("2026-11-26T14:00:00"),
                         app._iso_to_epoch("2026-11-26T06:00:00Z"))

    def test_local_poll_never_loads_credentials(self):
        self.put("local", line("session", createdAt=1) + dsh_record())
        with patch.object(monitor, "load_key", side_effect=AssertionError("credential read")), \
             patch.object(monitor, "api_get", side_effect=AssertionError("network request")):
            self.assertEqual(monitor.poll_local(False), 1)
            app.sync_all()
        self.assertEqual(app.overview()["providers"]["ustc"]["all"]["n"], 1)

    def test_bad_prices_use_known_default(self):
        p = self.root / "prices.json"
        with patch.dict(os.environ, {"USTC_TOKEN_PRICES": str(p)}):
            self.assertEqual(dsh_log.price_table()["default"]["uncached"], 2)
            self.assertIsNotNone(dsh_log.PRICE_WARNING)
            p.write_text('{"prices":{"bad":{"output":"text"}}}')
            self.assertEqual(dsh_log.price_table()["default"]["cache_read"], 0.2)
            self.assertIsNotNone(dsh_log.PRICE_WARNING)

    def test_codex_partial_duplicate_and_unknown_money(self):
        p = self.codex / "sessions" / "fixture.jsonl"
        p.parent.mkdir(parents=True)
        common = {"timestamp": "2026-11-26T06:00:00Z"}
        metadata = line("turn_context", payload={"turn_id": "t", "model": "codex-model"})
        usage = line("token_usage_record", payload={"turn_id": "t", "response_id": "r",
                     "usage": {"input_tokens": 100, "cached_input_tokens": 20, "output_tokens": 5},
                     "body": "PRIVATE_CODEX_BODY"}, **common)
        p.write_bytes(metadata + usage[:-1])
        self.assertEqual(app.sync_codex()[0], 0)
        p.write_bytes(metadata + usage)
        self.assertEqual(app.sync_codex()[0], 1)
        (p.parent / "fork.jsonl").write_bytes(metadata + usage)
        self.assertEqual(app.sync_codex()[0], 0)
        with closing(app.connect()) as c:
            rows = c.execute("select model, prompt, cached, completion, spend from events").fetchall()
        self.assertEqual([tuple(row) for row in rows], [("codex-model", 100, 20, 5, None)])
        self.assertNotIn("PRIVATE_CODEX_BODY", "\n".join(map(str, rows)))

    def test_codex_speed_backfills_existing_db_once(self):
        p = self.codex / "sessions" / "fixture.jsonl"
        p.parent.mkdir(parents=True)
        start, done = "2026-11-26T06:00:00Z", "2026-11-26T06:01:00Z"
        body = (line("turn_context", payload={"turn_id": "t", "model": "m"}, timestamp=start)
                + line("token_usage_record", payload={"turn_id": "t", "response_id": "r",
                       "usage": {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 1200},
                       "turn_token_usage": {"input_tokens": 10, "output_tokens": 2400}},
                       timestamp=start)
                + line("event_msg", payload={"type": "task_complete", "turn_id": "t",
                       "started_at": 1, "completed_at": 1, "duration_ms": 60000,
                       "time_to_first_token_ms": 500, "last_agent_message": ""}, timestamp=done)
                + line("event_msg", payload={"type": "task_started", "turn_id": "t"}, timestamp=start))
        p.write_bytes(body)
        # 老库：配额标记已在，但没有 backfill 标记 → 应主动重扫一遍把速度补出来
        with closing(app.connect()) as c, c:
            c.execute("insert or ignore into collector_meta values ('codex_quota_initialized')")
        self.assertEqual(app.sync_codex()[0], 1)
        with closing(app.connect()) as c:
            rows = [tuple(r) for r in c.execute("select turn_id, completion, round(seconds,1) from codex_speed")]
            marks = [r[0] for r in c.execute("select name from collector_meta")]
        self.assertEqual(rows, [("t", 2400, 59.5)])   # 60s − 0.5s 首 token，没有工具调用
        self.assertIn("codex_speed_backfilled", marks)
        # 补过一次就不再重扫，也不会重复计数
        self.assertEqual(app.sync_codex()[0], 0)
        with closing(app.connect()) as c:
            self.assertEqual(c.execute("select count(*) from codex_speed").fetchone()[0], 1)

    def test_codex_quota_bootstrap_updates_and_expiry(self):
        now = int(time.time())
        p = self.codex / "sessions" / "fixture.jsonl"
        p.parent.mkdir(parents=True)
        def quota(when, used, expires):
            return line("event_msg", timestamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when)),
                        payload={"type": "token_count", "rate_limits": {
                            "limit_id": "codex", "primary": {"used_percent": used,
                                "window_minutes": 300, "resets_at": expires},
                            "secondary": {"used_percent": 26, "window_minutes": 10080,
                                "resets_at": now + 86400},
                            "credits": {"marker": "not_persisted"},
                        }})
        p.write_bytes(quota(now - 60, 20, now + 3600))
        with closing(app.connect()) as c, c:
            st = p.stat()
            c.execute("insert into cursor values (?,?,?,?)", (str(p), st.st_size, st.st_size, st.st_mtime))
        self.assertEqual(app.sync_codex()[0], 0)
        first = app.overview()["limits"]
        self.assertEqual([(x["minutes"], x["used_percent"]) for x in first], [(300, 20), (10080, 26)])

        with p.open("ab") as file:
            file.write(quota(now - 30, 45, now + 10))
            file.write(quota(now - 90, 9, now + 3600))
        self.assertEqual(app.sync_codex()[0], 0)
        limits = app.overview()["limits"]
        self.assertEqual(limits[0]["used_percent"], 45)
        self.assertNotIn("not_persisted", json.dumps(limits))
        with patch.object(app.time, "time", return_value=now + 11):
            self.assertEqual([x["minutes"] for x in app.overview()["limits"]], [10080])

    def test_codex_live_quota_parsing(self):
        payload = {"plan_type": "promax", "rate_limit": {
            "primary_window": {"used_percent": 65, "limit_window_seconds": 604800,
                               "reset_at": 1796039797},
            "secondary_window": {"used_percent": 12.5, "limit_window_seconds": 18000,
                                 "reset_after_seconds": 600},
        }}
        items = app.codex_live_items(payload, 1796000000.0)
        self.assertEqual([(x["slot"], x["minutes"], x["used_percent"]) for x in items],
                         [("primary", 10080, 65), ("secondary", 300, 12.5)])
        self.assertEqual(items[0]["resets_at"], 1796039797)
        self.assertEqual(items[1]["resets_at"], 1796000600)     # 没给 reset_at 就用 reset_after 推
        self.assertTrue(all(x["source"] == "live" and x["plan"] == "promax" for x in items))
        self.assertEqual(app.codex_live_items({"rate_limit": {}}, 0), [])
        self.assertEqual(app.codex_live_items({}, 0), [])
        self.assertEqual(app.codex_live_items({"rate_limit": {"primary_window": {"used_percent": "x"}}}, 0), [])

    def test_overview_prefers_live_codex_quota(self):
        live_items = app.codex_live_items({"plan_type": "promax", "rate_limit": {
            "primary_window": {"used_percent": 65, "limit_window_seconds": 604800,
                               "reset_at": time.time() + 86400}}}, time.time())
        state = {"at": time.time(), "items": live_items, "error": None, "missing": False}
        with patch.object(app, "CODEX_LIVE", state):
            data = app.overview()
        codex = [x for x in data["limits"] if x["provider"] == "codex"]
        self.assertEqual([x["used_percent"] for x in codex], [65])
        self.assertEqual(data["codex_quota"]["source"], "live")
        stale = {"at": time.time() - app.CODEX_LIVE_STALE - 1, "items": live_items,
                 "error": "HTTPError", "missing": False}
        with patch.object(app, "CODEX_LIVE", stale):
            self.assertEqual(app.overview()["codex_quota"]["source"], "log")

    def test_summary_falls_back_to_last_speed_when_idle(self):
        now = time.time()
        ts = now - 3600                      # 最后一次调用在一小时前
        # (id, t0, t1, t2, model, mgroup, prompt, completion, ...)：输出 100 token / 1.0s
        row = ("idle-one", ts, ts + 0.1, ts + 1.1, "test", "test", 10, 100, 0, 0, None, "", "",
               "ustc", "billing")
        monitor.upsert_rows([row])
        self.assertEqual(app.sync_ustc(table=dsh_log.price_table()), 1)
        data = app.summary(now)
        self.assertIsNone(data["m5"]["tps"])                 # 近 5 分钟没有输出
        self.assertAlmostEqual(data["last"]["tps"], 100.0, delta=0.5)
        self.assertGreater(data["last"]["age_s"], 3000)
        self.assertEqual(data["last"]["req"], 1)

    def test_speed_matches_between_badge_and_overview(self):
        now = time.time()
        ts = now - 60                        # 一分钟前的一次输出：200 token / 1.0s
        row = ("speed-one", ts, ts + 0.1, ts + 1.1, "test", "test", 10, 200, 0, 0, None, "", "",
               "ustc", "billing")
        monitor.upsert_rows([row])
        self.assertEqual(app.sync_ustc(table=dsh_log.price_table()), 1)
        with patch.object(app.time, "time", return_value=now):
            badge = app.summary()
            board = app.overview()
        self.assertAlmostEqual(badge["m5"]["tps"], 200.0, delta=1.0)
        # 两个界面必须拿到同一个数
        self.assertAlmostEqual(badge["m5"]["tps"], board["providers"]["ustc"]["m5"]["tps"], places=6)

    def test_short_and_daily_buckets(self):
        now = time.time()
        day0 = app.datetime.fromtimestamp(now, app.TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        day0 = day0.timestamp()

        def row(name, at, completion, spend, duration=None, provider="ustc"):
            t2 = at + 0.1 + duration if duration else None
            return (name, at, at + 0.1, t2, "test", "test", 10, completion, 0, 0, spend, "", "",
                    provider, "billing")

        # 两条今天的数据放进同一个 5 分钟格（对齐格边界，避免刚好跨格导致用例不稳定）
        base = (now // 300) * 300
        monitor.upsert_rows([
            row("today-a", base + 10, 200, 1.0, 1.0),
            row("today-b", base + 20, 100, 0.5, 0.5),
            row("yesterday", day0 - 3600, 300, 1.5, 1.0),
            row("two-days-ago", day0 - 90000, 400, 2.0, 1.0),
        ])
        self.assertEqual(app.sync_ustc(table=dsh_log.price_table()), 4)
        # Codex 走自己的采集链路，直接写进统一库，验证每日/短时都能合并统计
        with closing(app.connect()) as c:
            c.execute("""insert into events (id, provider, ts, model, prompt, completion, spend, source)
                         values ('codex-today', 'codex', ?, 'test', 10, 250, null, 'codex')""",
                      (base + 5,))
            c.commit()
        with patch.object(app.time, "time", return_value=now):
            data = app.overview(24, 300, 14)

        short = data["short"]
        self.assertEqual(short["step"], 300)
        # 两天前那条与本轮之间是大段空档，会被折成断点格，所以格子数少于 60
        self.assertEqual(short["gap_cells"], 12)
        self.assertLessEqual(short["buckets"], 60)
        self.assertEqual(short["buckets"], len(short["series"]))
        self.assertTrue(any(cell.get("brk") for cell in short["series"]), "长空档应折成断点")
        today = [cell for cell in short["series"] if not cell.get("brk") and cell["t"] >= day0]
        self.assertEqual(sum(cell["ustc"]["total"] for cell in today), 320)   # 含输入 20
        self.assertEqual(sum(cell["ustc"]["n"] for cell in today), 2)
        busy = [cell for cell in today if cell["ustc"]["n"]]
        self.assertTrue(busy and all(cell["ustc"]["tps"] for cell in busy))
        # 两个 5 分钟格各自算自己的加权速度，不互相平均
        self.assertEqual(len(busy), 1)
        self.assertAlmostEqual(busy[0]["ustc"]["tps"], 300 / 1.5, places=2)
        self.assertEqual(data["providers"]["ustc"]["m15"]["total"], 320)
        self.assertEqual(data["providers"]["ustc"]["m5"]["total"], 320)
        # Codex 没有生成时点，用量在、速度不在
        self.assertEqual(sum(cell["codex"]["total"] for cell in today), 260)
        self.assertIsNone(sum(cell["codex"]["tps"] or 0 for cell in short["series"]) or None)

        daily = data["daily"]
        self.assertEqual(len(daily), 14)
        self.assertEqual(daily[-1]["date"], app.datetime.fromtimestamp(now, app.TZ).strftime("%Y-%m-%d"))
        self.assertEqual(daily[-1]["label"], daily[-1]["date"][5:])
        self.assertEqual(daily[-1]["total"], 580)          # 今天 USTC 320 + Codex 260
        self.assertEqual(daily[-1]["ustc"]["total"], 320)
        self.assertEqual(daily[-1]["codex"]["total"], 260)
        self.assertAlmostEqual(daily[-1]["tps"], 200.0, places=2)
        self.assertEqual(daily[-1]["ttft_ms"], 100)
        self.assertEqual(sum(day["total"] for day in daily), 1300)
        self.assertEqual(sum(day["n"] for day in daily), 5)
        self.assertEqual(daily[-2]["total"], 310)
        self.assertEqual(daily[-3]["total"], 410)
        with closing(app.connect()) as c:
            spend = c.execute("select sum(spend) from events where provider='ustc' and ts>=?",
                              (day0,)).fetchone()[0]
        self.assertAlmostEqual(daily[-1]["spend"], spend, places=6)

    def test_short_folds_long_gaps(self):
        now = time.time()

        def row(name, at, completion):
            return (name, at, at + 0.1, at + 0.6, "test", "test", 10, completion, 0, 0, 1.0, "", "",
                    "ustc", "billing")

        # 三小时前一条、一分钟前一条，中间连空几十格：应压成一个断点格
        monitor.upsert_rows([row("old", now - 3 * 3600, 100), row("new", now - 60, 200)])
        self.assertEqual(app.sync_ustc(table=dsh_log.price_table()), 2)
        with patch.object(app.time, "time", return_value=now):
            data = app.overview(24, 300, 14)
        short = data["short"]
        self.assertEqual(short["step"], 300)
        self.assertEqual(short["gap_cells"], 12)
        self.assertLessEqual(short["buckets"], 60)
        breaks = [cell for cell in short["series"] if cell.get("brk")]
        self.assertEqual(len(breaks), 1)
        self.assertGreaterEqual(breaks[0]["gap_s"], 15 * 300)
        self.assertRegex(breaks[0]["gap_label"], r"^\d+h\d{2}m$")
        self.assertFalse(short["series"][0].get("brk"), "开头不留断点")
        self.assertEqual(sum(cell["ustc"]["total"] for cell in short["series"]), 320)
        self.assertEqual(sum(cell["ustc"]["n"] for cell in short["series"]), 2)

    def test_short_uses_codex_turn_speed(self):
        now = time.time()
        base = (now // 300) * 300
        with closing(app.connect()) as c, c:
            c.execute("insert into codex_speed values ('t1', ?, 1000, 25.0)", (base + 10,))
            c.execute("insert into codex_speed values ('t2', ?, 500, 25.0)", (base + 20,))
            c.execute("""insert into events (id, provider, ts, model, prompt, completion, source)
                         values ('codex:r1','codex',?, 'm', 0, 1500, 'local')""", (base + 15,))
        with patch.object(app.time, "time", return_value=now):
            data = app.overview(24, 300, 14)
        cells = [cell for cell in data["short"]["series"] if not cell.get("brk") and cell["codex"]["n"]]
        self.assertEqual(len(cells), 1)
        self.assertEqual(cells[0]["codex"]["total"], 1500)
        self.assertAlmostEqual(cells[0]["codex"]["tps"], 1500 / 50.0, places=2)
        # 用量没被重复计算，短时里的 token 总量仍是三条记录之和
        self.assertEqual(sum(cell["codex"]["total"] for cell in data["short"]["series"]), 1500)

    def test_codex_speed_in_cards_and_last(self):
        now = time.time()
        with closing(app.connect()) as c, c:
            c.execute("insert into codex_speed values ('t1', ?, 1000, 25.0)", (now - 40,))
            c.execute("insert into codex_speed values ('t2', ?, 500, 25.0)", (now - 80,))
        with patch.object(app.time, "time", return_value=now):
            data = app.overview(24, 300, 14)
        codex = data["providers"]["codex"]
        self.assertAlmostEqual(codex["m5"]["tps"], 30.0, places=2)
        self.assertAlmostEqual(codex["today"]["tps"], 30.0, places=2)
        self.assertAlmostEqual(codex["last"]["tps"], 30.0, places=2)   # 空闲时退回最后窗口
        self.assertEqual(codex["last"]["req"], 2)
        self.assertAlmostEqual(codex["last"]["age_s"], 40.0, places=1)
        # 没有轮次数据时保持 None，不伪造速度
        with closing(app.connect()) as c, c:
            c.execute("delete from codex_speed")
        with patch.object(app.time, "time", return_value=now + 100000):
            bare = app.overview(24, 300, 14)["providers"]["codex"]
        self.assertIsNone(bare["m5"]["tps"])
        self.assertIsNone(bare["last"]["tps"])

    def test_local_budget_limits_from_local_ledger(self):
        now = datetime(2026, 12, 24, 16, 50, tzinfo=app.TZ).timestamp()
        with closing(app.connect()) as c, c:
            c.execute("""insert into events (id, provider, ts, model, prompt, completion, spend, source)
                         values ('ustc-log:a', 'ustc-log', ?, 'm', 10, 10, 4.5, 'computed')""",
                      (now - 600,))
            c.execute("""insert into events (id, provider, ts, model, prompt, completion, spend, source)
                         values ('ustc-log:b', 'ustc-log', ?, 'm', 10, 10, 10.0, 'computed')""",
                      (now - 3600 * 3,))
        with closing(app.connect()) as c:
            items = {i["bucket"]: i for i in app.local_budget_limits(c, now)}
        self.assertEqual(set(items), {"3h", "12h"})
        self.assertAlmostEqual(items["3h"]["used_percent"], 15.0, places=2)   # 4.5 / 30
        self.assertAlmostEqual(items["12h"]["used_percent"], 20.71, places=2)  # 14.5 / 70
        self.assertEqual(items["3h"]["resets_at"], "2026-12-24T18:00:00+08:00")
        self.assertEqual(items["12h"]["resets_at"], "2026-12-25T00:00:00+08:00")
        self.assertTrue(all(i["provider"] == "ustc" and i["source"] == "local"
                            for i in items.values()))

    def test_local_only_ignores_bill_and_uses_local_budget(self):
        now = time.time()
        with closing(app.connect()) as c, c:
            c.execute("""insert into events (id, provider, ts, model, prompt, completion, spend, source)
                         values ('ustc:old', 'ustc', ?, 'm', 10, 10, 99.0, 'billing')""",
                      (now - 86400 * 20,))
            c.execute("""insert into events (id, provider, ts, model, prompt, completion, spend, source)
                         values ('ustc-log:new', 'ustc-log', ?, 'm', 10, 10, 2.5, 'computed')""",
                      (now - 60,))
        with patch.object(app, "LOCAL_ONLY", True):
            data = app.overview(24, 300, 14)
        self.assertTrue(data["local_only"])
        self.assertFalse(data["billing_seen"])
        self.assertEqual(data["billing_freshness_basis"], "local_only")
        self.assertTrue(data["providers"]["ustc"]["estimated"])
        self.assertEqual(data["providers"]["ustc"]["today"]["n"], 1)
        ustc_items = [x for x in data["limits"] if x["provider"] == "ustc"]
        self.assertEqual([x["bucket"] for x in ustc_items], ["3h", "12h"])
        self.assertTrue(all(x["source"] == "local" for x in ustc_items))

    def test_dashboard_open_reuses_existing_window(self):
        app.DASH_STATE.update(opened_at=0.0, action=None)
        opened = []
        with patch.object(app, "_find_dashboard_window",
                          return_value=(4321, "LLM 用量看板 - Microsoft Edge")), \
             patch.object(app, "_force_foreground") as raise_it, \
             patch.object(app, "open_url", side_effect=opened.append):
            result = app.dashboard_open(8795)
        self.assertEqual(result["action"], "focused")
        self.assertEqual(raise_it.call_args[0][0], 4321)
        self.assertEqual(opened, [], "已经有看板窗口时不该再开一个")

    def test_dashboard_window_falls_back_to_remembered_handle(self):
        edge = "Chrome_WidgetWin_1"
        other = [(7, "别的标签 - Microsoft Edge", 10, edge, True)]
        with patch.object(app, "_enum_windows", return_value=other), \
             patch.object(app, "_proc_image", return_value="msedge.exe"):
            app.DASH_STATE.update(hwnd=None)
            app._page_seen(False)
            self.assertIsNone(app._find_dashboard_window())
            # 切到别的标签后标题变了，但页面还在心跳、句柄还是那个窗口
            app.DASH_STATE.update(hwnd=7)
            app._page_seen(True)
            self.assertEqual(app._find_dashboard_window(), (7, "别的标签 - Microsoft Edge"))
            # 心跳过期（标签早关了）就不再按句柄认领
            app.DASH_SEEN["ts"] = time.time() - app.DASH_ALIVE_WINDOW - 1
            self.assertIsNone(app._find_dashboard_window())
        both = [(7, "别的标签 - Microsoft Edge", 10, edge, True),
                (8, "LLM 用量看板 - Microsoft Edge", 10, edge, True)]
        with patch.object(app, "_enum_windows", return_value=both), \
             patch.object(app, "_proc_image", return_value="msedge.exe"):
            self.assertEqual(app._find_dashboard_window()[0], 8, "看着板标题的窗口优先")

    def test_dashboard_reopens_when_page_is_gone(self):
        # 浏览器窗口还在、看板标签已经关了：不能只看句柄就「复用」，必须重新打开
        app.DASH_STATE.update(opened_at=0.0, action=None, hwnd=7, window="别的标签")
        app._page_seen(False)
        edge = "Chrome_WidgetWin_1"
        windows = [(7, "别的标签 - Microsoft Edge", 10, edge, True)]
        opened = []
        with patch.object(app, "_enum_windows", return_value=windows), \
             patch.object(app, "_proc_image", return_value="msedge.exe"), \
             patch.object(app, "_force_foreground"), \
             patch.object(app, "_watch_and_raise"), \
             patch.object(app, "open_url", side_effect=opened.append):
            result = app.dashboard_open(8795)
        self.assertEqual(result["action"], "opened")
        self.assertFalse(result["page"])
        self.assertEqual(len(opened), 1, "页面不在了就必须新开一个标签页")
        # 页面重新发出心跳后，同一个窗口又可以直接复用
        app._page_seen(True)
        with patch.object(app, "_enum_windows", return_value=windows), \
             patch.object(app, "_proc_image", return_value="msedge.exe"), \
             patch.object(app, "_force_foreground") as raise_it, \
             patch.object(app, "open_url", side_effect=opened.append):
            again = app.dashboard_open(8795)
        self.assertEqual(again["action"], "focused")
        self.assertTrue(again["page"])
        self.assertEqual(raise_it.call_args[0][0], 7)
        self.assertEqual(len(opened), 1, "页面还开着就不该再开标签页")

    def test_dashboard_open_debounces_repeat_clicks(self):
        app.DASH_STATE.update(opened_at=0.0, action=None)
        opened = []
        windows = [(1, "新标签页 - Microsoft Edge", 10, "Chrome_WidgetWin_1", True)]
        with patch.object(app, "_find_dashboard_window", return_value=None), \
             patch.object(app, "_enum_windows", return_value=windows), \
             patch.object(app, "_proc_image", return_value="msedge.exe"), \
             patch.object(app, "_force_foreground") as raise_it, \
             patch.object(app, "_watch_and_raise"), \
             patch.object(app, "open_url", side_effect=opened.append):
            first = app.dashboard_open(8795)
            second = app.dashboard_open(8795)
        self.assertEqual(first["action"], "opened")
        self.assertEqual(second["action"], "browser")
        self.assertEqual(len(opened), 1, "连点只开一个标签页")
        self.assertTrue(raise_it.called)

    def test_overview_preserves_contract_and_splits_sources(self):
        now = time.time()
        ts = now - 1600
        def row(i, provider, source, tokens):
            return (i, ts, ts + 0.1, ts + 0.2, "test", "test", tokens, 10, 0,
                    0, 1.0, "", "", provider, source)
        monitor.upsert_rows([row("bill", "ustc", "billing", 100), row("local", "ustc", "estimated", 60),
                             row("external", "deepseek-account", "estimated", 999),
                             row("external-bill", "deepseek-account", "billing", 888)])
        self.assertEqual(app.sync_ustc(table=dsh_log.price_table()), 4)
        self.assertEqual(app.sync_ustc(table=dsh_log.price_table()), 0)
        with patch.object(app.time, "time", return_value=now):
            data = app.overview()
        self.assertTrue(data["providers"]["ustc"]["estimated"])
        self.assertEqual(sum(s["ustc"]["total"] for s in data["series"]), 110)
        self.assertEqual(sum(s["ustc_local"]["total"] for s in data["series"]), 70)
        self.assertEqual([m["provider"] for m in data["display_models"]], ["ustc-log"])
        self.assertEqual(data["unbilled"][0]["total"], 1009)
        self.assertIsNone(data["providers"]["codex"]["today"]["spend"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
