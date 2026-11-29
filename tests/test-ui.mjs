import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import path from "node:path";

const [edge, screenshots] = process.argv.slice(2);
assert.ok(edge && screenshots, "node tests/test-ui.mjs <msedge.exe> <screenshot-dir>");
const profile = await mkdtemp(path.join(tmpdir(), "llm-edge-"));
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const assets = { "/": ["index.html", "text/html"], "/dashboard.js": ["dashboard.js", "text/javascript"],
  "/dashboard.css": ["dashboard.css", "text/css"] };
const amounts = (n, spend, prompt = 2000000, completion = 800000) => ({
  n, spend, prompt, completion, total: prompt + completion, cached: prompt * 0.92, tps: 54.3,
});
const now = Date.now() / 1000;
const series = Array.from({length: 24}, (_, i) => {
  const t = now - (24 - i) * 3600;
  const count = [0, 0, 1, 3, 13, 5, 2, 8, 24, 8, 10, 2][i % 12];
  return {t, label: String((i + 22) % 24).padStart(2, "0") + ":00",
    ustc: {total: count * 61000, n: count}, ustc_local: {total: count * 49000, n: count},
    codex: {total: count ? (i % 9) * 73000 : 0, n: count ? i % 9 : 0}};
});
const models = [
  {provider: "ustc", model: "deepseek-flash", ...amounts(45, 12.42)},
  {provider: "codex", model: "gpt-codex", ...amounts(28, null, 800000, 200000)},
  {provider: "codex", model: "gpt-research", ...amounts(2, null, 100, 20)},
];
const hhmm = stamp => new Intl.DateTimeFormat("zh-CN", {timeZone: "Asia/Shanghai", hour: "2-digit",
  minute: "2-digit", hourCycle: "h23"}).format(new Date(stamp * 1000));
const shortCells = Array.from({length: 60}, (_, i) => {
  const t = now - (60 - i) * 300;
  const count = i % 5 === 0 ? 0 : (i % 7) + 1;
  return {t, label: hhmm(t),
    ustc: {total: count * 47000, n: count, tps: count ? 60 + (i % 9) * 7 : null},
    ustc_local: {total: count * 46000, n: count, tps: count ? 61 + (i % 9) * 7 : null},
    codex: {total: count * 18000, n: count ? 1 : 0, tps: count && i % 3 === 0 ? 44.2 : null}};
});
/* 连着空 17 格（> 15 = 1/4 屏宽）→ 服务端折成一个断点格 */
const gapCell = {t: shortCells[20].t, label: "1h25m", brk: true, gap_s: 17 * 300, gap_label: "1h25m",
  from_label: "18:00", to_label: "19:25",
  ustc: {total: 0, n: 0, tps: null}, ustc_local: {total: 0, n: 0, tps: null},
  codex: {total: 0, n: 0, tps: null}};
const shortSeries = [...shortCells.slice(0, 20), gapCell, ...shortCells.slice(37)];
const dailyTotals = [88, 120, 0, 156, 111, 235, 93, 180, 99, 210, 140, 60, 170, 93];
const daily = dailyTotals.map((millions, i) => {
  const total = millions * 1e6;
  const date = new Intl.DateTimeFormat("en-CA", {timeZone: "Asia/Shanghai", year: "numeric",
    month: "2-digit", day: "2-digit"}).format(new Date((now - (13 - i) * 86400) * 1000));
  return {date, label: date.slice(5), n: Math.round(total / 120000), total,
    spend: total ? total / 4.2e6 : null, tps: total ? 38 + i * 3.5 : null,
    ttft_ms: total ? 420 + i * 45 : null,
    ustc: {total: total * 0.94, n: Math.round(total / 125000)},
    codex: {total: total * 0.06, n: Math.round(total / 400000)}};
});
const fixture = { generated_at: now, billing_seen: true, billing_age_min: 3,
  providers: {
    ustc: {today: amounts(45, 12.42), hour1: {total: 240000, n: 12, tps: 51.2},
      m15: {total: 78000, n: 4, tps: 63.4}, m5: {total: 26000, n: 2, tps: 58.9}},
    codex: {today: {...amounts(28, null), tps: null}, hour1: {total: 84000, n: 6, tps: null},
      m15: {total: 21000, n: 2, tps: null}, m5: {total: 7000, n: 1, tps: null}}},
  series, daily, short: {step: 300, cells: shortSeries.length, gap_cells: 15, series: shortSeries}, models, display_models: models,
  reconcile: {local: amounts(6051, 184.58), bill: amounts(6221, 187.68),
    other: {n: 170, spend: 3.1}, bill_stale: false},
  limits: [{provider: "codex", bucket: "codex", minutes: 10080, used_percent: 38,
    timestamp: now, resets_at: now + 86400}, {provider: "ustc", bucket: "3h", used_percent: 18}],
  collection: {ready: true, errors: {}},
};
let state = "loading";
let first = true;
let widgetRequests = 0;
let closedBeacons = 0;
const overviewUrls = [];
const beats = [];
const server = createServer(async (req, res) => {
  const pathname = req.url.split("?")[0];
  res.setHeader("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:");
  if (assets[pathname]) {
    const [file, mime] = assets[pathname];
    res.setHeader("Content-Type", mime + "; charset=utf-8");
    res.end(await readFile(new URL("../web/" + file, import.meta.url)));
    return;
  }
  if (pathname === "/api/dashboard/alive") {
    beats.push(req.url);
    res.setHeader("Content-Type", "application/json");
    res.end('{"ok":true}');
    return;
  }
  if (pathname === "/api/dashboard/closed" && req.method === "POST") {
    closedBeacons++;
    res.setHeader("Content-Type", "application/json");
    res.end('{"ok":true}');
    return;
  }
  if (pathname === "/api/widget/open" && req.method === "POST") {
    widgetRequests++;
    res.setHeader("Content-Type", "application/json");
    res.end('{"ok":true}');
    return;
  }
  if (pathname !== "/api/overview") { res.writeHead(404).end(); return; }
  overviewUrls.push(req.url);
  res.setHeader("Content-Type", "application/json");
  if (state === "error") { res.writeHead(503).end("{}"); return; }
  const data = structuredClone(fixture);
  if (state === "loading") {
    if (first) { first = false; state = "fresh"; }
    data.collection.ready = false;
  } else if (state === "stale") {
    data.billing_age_min = 132;
    data.providers.ustc.estimated = true;
    data.providers.ustc.today.spend = 10.11;
    data.display_models[0].provider = "ustc-log"; data.display_models[0].spend = 10.11;
    data.limits = data.limits.filter(item => item.provider === "codex");
  } else if (state === "empty") {
    data.billing_seen = false;
    data.billing_age_min = 1e9;
    data.providers.ustc.estimated = true;
    for (const p of Object.values(data.providers)) {
      p.today = amounts(0, null, 0, 0); p.hour1.total = 0;
      p.m15 = {total: 0, n: 0, tps: null}; p.m5 = {total: 0, n: 0, tps: null};
    }
    data.display_models = [];
    data.limits = [];
    for (const bucket of data.series)
      for (const p of ["ustc", "ustc_local", "codex"]) bucket[p] = {n: 0, total: 0};
    for (const bucket of data.short.series)
      for (const p of ["ustc", "ustc_local", "codex"]) bucket[p] = {n: 0, total: 0, tps: null};
    data.daily = data.daily.map(day => ({...day, n: 0, total: 0, spend: null, tps: null, ttft_ms: null,
      ustc: {total: 0, n: 0}, codex: {total: 0, n: 0}}));
  }
  res.end(JSON.stringify(data));
});
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
const proc = spawn(edge, ["--headless=new", "--disable-gpu", "--disable-background-networking",
  "--no-first-run", "--hide-scrollbars", "--remote-debugging-port=0", "--user-data-dir=" + profile,
  "about:blank"], {windowsHide: true, stdio: "ignore"});
try {
  let port;
  for (let i = 0; i < 100 && !port; i++) {
    await wait(100);
    port = await readFile(path.join(profile, "DevToolsActivePort"), "utf8").then(txt => txt.split("\n")[0], () => null);
  }
  assert.ok(port, "Edge did not open its automation port");
  const tabs = await fetch("http://127.0.0.1:" + port + "/json/list").then(r => r.json());
  const ws = new WebSocket(tabs.find(tab => tab.type === "page").webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, {once: true}); ws.addEventListener("error", reject, {once: true});
  });
  let id = 0;
  const pending = new Map();
  ws.addEventListener("message", ({data}) => {
    const msg = JSON.parse(data);
    if (msg.method === "Runtime.exceptionThrown") {
      console.error("页面异常:", msg.params.exceptionDetails.exception?.description ||
        msg.params.exceptionDetails.text);
    }
    if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") {
      const text = msg.params.args.map(arg => arg.description || arg.value).join(" ");
      if (!text.includes("HTTP 503")) console.error("页面报错:", text);   // 503 是故意造的失败态
    }
    const handlers = pending.get(msg.id);
    if (handlers) {
      pending.delete(msg.id);
      if (msg.error) handlers.reject(msg.error); else handlers.resolve(msg.result);
    }
  });
  const call = (method, params = {}) => new Promise((resolve, reject) => {
    pending.set(++id, {resolve, reject});
    ws.send(JSON.stringify({id, method, params}));
  });
  const evaluate = async expression => {
    const value = await call("Runtime.evaluate", {expression, returnByValue: true});
    if (value.exceptionDetails) throw Error(value.exceptionDetails.text);
    return value.result.value;
  };
  const eventually = async condition => {
    for (let i = 0; i < 90; i++) {
      if (await evaluate(condition)) return;
      await wait(100);
    }
    assert.fail(condition);
  };
  await call("Emulation.setDeviceMetricsOverride", {width:1280,height:1080,deviceScaleFactor:1,mobile:false});
  await call("Runtime.enable");
  await call("Page.navigate", {url: "http://127.0.0.1:" + server.address().port + "/"});
  await eventually('document.querySelector("#connection")?.textContent === "正在采集"');
  await eventually('document.querySelector("#ustc-state")?.textContent === "网关账单"');
  assert.equal(await evaluate('document.querySelector("#codex-spend").textContent'), "—");
  assert.equal(await evaluate('getComputedStyle(document.documentElement).colorScheme'), "light");
  await evaluate('document.querySelector("#widget-trigger").click()');
  await eventually('document.querySelector("#widget-trigger").disabled === false');
  assert.equal(widgetRequests, 1);
  assert.equal(await evaluate('document.querySelector("#quota").hidden'), false);
  assert.match(await evaluate('document.querySelector("#quota").textContent'), /Codex · 7 天.*剩余 62%/);
  // 24 小时趋势图已删掉：近期图就是 24 小时视图，页面上不应再有那条卡片
  assert.equal(await evaluate('document.querySelector("#trend-title") === null'), true, "24 小时趋势卡片应已删除");
  assert.equal(await evaluate('document.querySelectorAll(".bar").length'), 0);
  assert.equal(await evaluate('document.documentElement.scrollWidth'), 1280);
  // 近期：柱＝用量、线＝速度，一个断点格，四个短窗瓦片
  assert.ok(await evaluate('document.querySelectorAll("#short-chart rect.ustc-bar").length > 25'));
  assert.ok(await evaluate('document.querySelectorAll("#short-chart rect.codex-bar").length > 25'));
  assert.ok(await evaluate('document.querySelectorAll("#short-chart .line.tps").length >= 1'));
  assert.ok(await evaluate('document.querySelectorAll("#short-chart .line.codex").length >= 1'));
  assert.equal(await evaluate('document.querySelector("#short-codex-legend").hidden'), false);
  assert.equal(await evaluate('document.querySelectorAll("#short-chart .brk-slash").length'), 1);
  assert.match(await evaluate('document.querySelectorAll("#short-chart .brk-label")[0].textContent'), /1h25m/);
  // 几何自检：柱子与折线点都落在绘图区内，不会溢出卡片
  const shortGeom = await evaluate(`(() => {
    const svg = document.querySelector("#short-chart");
    const w = Number(svg.getAttribute("viewBox").split(" ")[2]);
    const h = Number(svg.getAttribute("viewBox").split(" ")[3]);
    const rects = Array.from(svg.querySelectorAll("rect.ustc-bar, rect.codex-bar"),
      r => [Number(r.getAttribute("x")), Number(r.getAttribute("width")), Number(r.getAttribute("y"))]);
    const dots = Array.from(svg.querySelectorAll("circle"), c => [Number(c.getAttribute("cx")), Number(c.getAttribute("cy"))]);
    return {w, h, badRects: rects.filter(([x, width]) => x < 0 || x + width > w).length,
      badDots: dots.filter(([x, y]) => x < 0 || x > w || y < 0 || y > h).length, rects: rects.length, dots: dots.length};
  })()`);
  assert.equal(shortGeom.badRects, 0, "柱子不能超出绘图区");
  assert.equal(shortGeom.badDots, 0, "折线点不能超出绘图区");
  assert.ok(shortGeom.rects >= 40 && shortGeom.dots >= 10);
  // 断点格是普通格的两倍宽：空档被压扁而不是留一大片空白
  const bandWidths = await evaluate('Array.from(document.querySelectorAll("#short-chart rect.band"), r => Number(r.getAttribute("width")))');
  assert.ok(Math.max(...bandWidths) > 1.5 * Math.min(...bandWidths), "断点格应更宽");
  // 悬停：明细跟着鼠标走，图表下面只留固定摘要
  const tipAt = await evaluate(`(() => {
    const band = document.querySelectorAll("#short-chart rect.band");
    band[band.length - 1].dispatchEvent(new MouseEvent("mousemove", {clientX: 520, clientY: 300, bubbles: true}));
    const tip = document.querySelector(".chart-tip");
    const box = tip.getBoundingClientRect();
    return {hidden: tip.hidden, text: tip.textContent, x: box.left, y: box.top,
      width: box.width, height: box.height, detail: document.querySelector("#short-detail").textContent};
  })()`);
  assert.equal(tipAt.hidden, false, "悬停应弹出提示框");
  assert.match(tipAt.text, /USTC .*token \/ .*次/);
  assert.match(tipAt.text, /tok\/s/);
  assert.ok(tipAt.x >= 516 && tipAt.x <= 560, "提示框要贴在鼠标右侧，实际 left=" + tipAt.x);
  assert.ok(tipAt.y >= 296 && tipAt.y <= 340, "提示框要贴在鼠标下方，实际 top=" + tipAt.y);
  assert.match(tipAt.detail, /格/);
  assert.match(tipAt.detail, /空档已折叠/);
  // 换个位置再移，提示框跟着动
  const moved = await evaluate(`(() => {
    const band = document.querySelectorAll("#short-chart rect.band");
    band[10].dispatchEvent(new MouseEvent("mousemove", {clientX: 300, clientY: 260, bubbles: true}));
    const box = document.querySelector(".chart-tip").getBoundingClientRect();
    return {x: box.left, y: box.top};
  })()`);
  assert.ok(Math.abs(moved.x - 316) <= 4 && Math.abs(moved.y - 276) <= 4, "提示框应跟随鼠标");
  // 断点格给出空档时长
  assert.match(await evaluate(`(() => {
    document.querySelectorAll("#short-chart rect.band")[20].dispatchEvent(new MouseEvent("mousemove", {clientX: 300, clientY: 260, bubbles: true}));
    return document.querySelector(".chart-tip").textContent;
  })()`), /空档 1h25m/);
  // 移出图表就收起
  await evaluate('document.querySelector("#short-chart").dispatchEvent(new MouseEvent("mouseleave", {bubbles: true}))');
  assert.equal(await evaluate('document.querySelector(".chart-tip").hidden'), true);
  // 页面心跳：服务端靠它判断看板还开着，决定复用窗口还是新开
  assert.ok(beats.length >= 1, "看板页面应上报心跳");
  assert.match(await evaluate('document.querySelector("#short-m5").textContent'), /58\.9 tok\/s/);
  assert.match(await evaluate('document.querySelector("#short-m5-u").textContent'), /2\.6 万 token/);
  assert.match(await evaluate('document.querySelector("#short-h1").textContent'), /51\.2 tok\/s/);
  assert.match(await evaluate('document.querySelector("#short-today-u").textContent'), /次/);
  // 每日：14 天柱（两家各一根）+ 双轴折线 + 均值虚线
  assert.equal(await evaluate('document.querySelectorAll("#daily-tokens rect.ustc-bar").length'), 14);
  assert.equal(await evaluate('document.querySelectorAll("#daily-tokens rect.codex-bar").length'), 14);
  assert.equal(await evaluate('document.querySelectorAll("#daily-perf path.line").length'), 2);
  assert.equal(await evaluate('document.querySelectorAll("#daily-perf line.mean-line").length'), 1);
  assert.equal(await evaluate('document.querySelectorAll("#daily-tokens text.value").length'), 14);
  // 两张每日图共用同一列宽：同一天的悬停带 x 坐标必须一致
  const dailyBands = await evaluate(`(() => {
    const a = document.querySelectorAll("#daily-tokens rect.band");
    const b = document.querySelectorAll("#daily-perf rect.band");
    return Array.from(a).map((rect, i) => [Number(rect.getAttribute("x")), Number(b[i].getAttribute("x"))]);
  })()`);
  assert.equal(dailyBands.length, 14);
  assert.ok(dailyBands.every(([x, y]) => Math.abs(x - y) < 0.5), "两张每日图必须逐列对齐");
  const dailyHover = await evaluate(`(() => {
    document.querySelectorAll("#daily-tokens rect.band")[6].dispatchEvent(
      new MouseEvent("mousemove", {clientX: 480, clientY: 700, bubbles: true}));
    const tip = document.querySelector(".chart-tip");
    const box = tip.getBoundingClientRect();
    return {hidden: tip.hidden, text: tip.textContent, x: box.left, y: box.top,
      daily: document.querySelector("#daily-detail").textContent,
      perf: document.querySelector("#perf-detail").textContent,
      onTokens: document.querySelectorAll("#daily-tokens rect.band.on").length,
      onPerf: document.querySelectorAll("#daily-perf rect.band.on").length};
  })()`);
  assert.equal(dailyHover.onTokens, 1);
  assert.equal(dailyHover.onPerf, 1);
  assert.equal(dailyHover.hidden, false, "每日图悬停也要弹提示框");
  assert.match(dailyHover.text, /USTC .*token/);
  assert.match(dailyHover.text, /Codex .*token/);
  assert.match(dailyHover.text, /tok\/s|首 token/);
  assert.ok(Math.abs(dailyHover.x - 496) <= 4, "每日图提示框也贴鼠标");
  assert.match(dailyHover.daily, /近 14 天合计/);
  assert.match(dailyHover.perf, /平均|悬停/);
  // 细度切换会重新拉数据
  await evaluate('(() => { const el = document.querySelector("#short-step"); el.value = "900"; el.dispatchEvent(new Event("change")); })()');
  await eventually('document.querySelector("#short-chart").childElementCount > 10');
  assert.ok(overviewUrls.some(url => url.includes("step=900")), "切换细度后应按新 step 请求");
  await evaluate('(() => { const el = document.querySelector("#short-step"); el.value = "300"; el.dispatchEvent(new Event("change")); })()');
  await eventually('document.querySelector("#short-chart").childElementCount > 10');
  // 24 小时趋势删掉后，鼠标悬停明细只来自近期图（真鼠标事件走一遍）
  const point = await evaluate('(() => { const r = document.querySelectorAll("#short-chart rect.band")[8].getBoundingClientRect(); return {x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)}; })()');
  await call("Input.dispatchMouseEvent", {type: "mouseMoved", ...point});
  await eventually('!document.querySelector(".chart-tip").hidden && document.querySelector(".chart-tip").textContent.includes("Codex")');
  assert.match(await evaluate('document.querySelector(".chart-tip").textContent'), /USTC.*Codex/);
  assert.match(await evaluate('document.querySelector("#short-detail").textContent'), /格|空档/);
  await evaluate('document.querySelector("#model-head th:nth-child(3) button").click()');
  assert.match(await evaluate('document.querySelector("#model-head th[aria-sort]").textContent'), /请求数/);
  const snap = async name => {
    const shot = await call("Page.captureScreenshot", {format:"png"});
    await writeFile(path.join(screenshots, name), Buffer.from(shot.data, "base64"));
  };
  await snap("dashboard-1280.png");
  state = "stale";
  await eventually('document.querySelector("#ustc-state").textContent === "账单停更"');
  assert.match(await evaluate('document.querySelector("#ustc-source").textContent'), /2 小时 12 分钟/);
  assert.equal(await evaluate('document.querySelector("#ustc-spend").textContent'), "¥10.11");
  assert.match(await evaluate('document.querySelector("#quota").textContent'), /Codex · 7 天/);
  await call("Emulation.setDeviceMetricsOverride", {width:1920,height:1080,deviceScaleFactor:1,mobile:false});
  assert.equal(await evaluate('document.documentElement.scrollWidth'), 1920);
  await snap("dashboard-1920.png");
  state = "error";
  await eventually('document.querySelector("#connection").textContent === "连接失败"');
  assert.equal(await evaluate('document.querySelector("#ustc-spend").textContent'), "¥10.11");
  state = "empty";
  await eventually('document.querySelector("#model-message").hidden === false && document.querySelector("#connection").textContent === "本机服务已连接"');
  assert.match(await evaluate('document.querySelector("#short-detail").textContent'), /格|没有请求/);
  assert.equal(await evaluate('document.querySelector("#recon-title") === null'), true);
  assert.equal(await evaluate('document.querySelector("#quota").hidden'), true);
  // Codex 拿不到速度就整条线不出现，图例也跟着隐藏
  assert.equal(await evaluate('document.querySelectorAll("#short-chart .line.codex").length'), 0);
  assert.equal(await evaluate('document.querySelector("#short-codex-legend").hidden'), true);
  await call("Emulation.setDeviceMetricsOverride", {width:390,height:844,deviceScaleFactor:1,mobile:false});
  assert.equal(await evaluate('document.documentElement.scrollWidth'), 390);
  // 窄屏：每日图跟着面板宽度重画，日期标签隔天标，柱顶数字省略
  await eventually('Number(document.querySelector("#daily-tokens").getAttribute("viewBox").split(" ")[2]) <= 400');
  assert.ok(await evaluate('document.querySelectorAll("#daily-tokens text.value").length === 0'));
  assert.ok(await evaluate('document.querySelectorAll("#daily-tokens text.tick").length <= 12'));
  ws.close();
  console.log("PASS loading, billing, degraded, failure, empty, quota, sort, floating control, 近期柱+线, 空档折叠, Codex 推算线, 每日 14 天双轴, 细度切换, 390/1280/1920");
} finally {
  server.close();
  const exited = new Promise(resolve => proc.once("exit", resolve));
  proc.kill();
  await Promise.race([exited, wait(2000)]);
  await rm(profile, {recursive: true, force: true, maxRetries: 10}).catch(() => {});
}
