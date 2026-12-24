"use strict";

const id = name => document.getElementById(name);
const set = (node, value) => {
  const next = String(value);
  if (node.textContent !== next) node.textContent = next;
};
const dash = "—";
const numbers = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 1 });
const price = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const clock = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
const calendar = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", month: "long", day: "numeric", weekday: "long",
});
const format = value => Number.isFinite(value) ? numbers.format(value) : dash;
const money = value => Number.isFinite(value) ? (value < 0 ? "−¥" : "¥") + price.format(Math.abs(value)) : dash;
const compact = value => !Number.isFinite(value) ? dash :
  value >= 1e8 ? format(value / 1e8) + " 亿" :
  value >= 1e4 ? format(value / 1e4) + " 万" : format(value);
const cells = ["ustc", "codex"];
const providerLabel = { ustc: "USTC · 账单", "ustc-log": "USTC · 本机", codex: "Codex" };

function duration(minutes) {
  const n = Math.floor(minutes);
  if (n < 60) return n + " 分钟";
  if (n < 1440) return Math.floor(n / 60) + " 小时 " + (n % 60) + " 分钟";
  return Math.floor(n / 1440) + " 天 " + Math.floor(n % 1440 / 60) + " 小时";
}

/* ---------- 跟随鼠标的数据提示框：悬停图表时贴近指针显示 ---------- */
const TIP = { node: null };

function tipNode() {
  if (!TIP.node) {
    TIP.node = document.createElement("div");
    TIP.node.className = "chart-tip";
    TIP.node.setAttribute("role", "tooltip");
    TIP.node.hidden = true;
    document.body.append(TIP.node);
  }
  return TIP.node;
}

/* head 一行标题，rows 是 [{cls, text}]，贴在鼠标右下，靠近窗口边缘时自动翻到另一侧 */
function showTip(head, rows, event) {
  const node = tipNode();
  node.replaceChildren();
  if (head) {
    const title = document.createElement("div");
    title.className = "tip-head";
    title.textContent = head;
    node.append(title);
  }
  for (const row of rows) {
    if (!row.text) continue;
    const line = document.createElement("div");
    line.className = "tip-row" + (row.cls ? " " + row.cls : "");
    if (row.dot) {
      const dot = document.createElement("i");
      dot.className = "dot " + row.dot;
      line.append(dot);
    }
    line.append(document.createTextNode(row.text));
    node.append(line);
  }
  if (!node.childElementCount) {
    node.hidden = true;
    return;
  }
  node.hidden = false;
  const pad = 16;
  const box = node.getBoundingClientRect();
  let x = event.clientX + pad;
  let y = event.clientY + pad;
  if (x + box.width > innerWidth - 8) x = event.clientX - box.width - pad;
  if (y + box.height > innerHeight - 8) y = event.clientY - box.height - pad;
  node.style.left = Math.max(8, Math.round(x)) + "px";
  node.style.top = Math.max(8, Math.round(y)) + "px";
}

function hideTip() {
  if (TIP.node) TIP.node.hidden = true;
}

function renderCards(data) {
  const estimated = Boolean(data.providers.ustc.estimated);
  const local = data.billing_seen === false || data.billing_age_min >= 1e9;
  for (const key of cells) {
    const { today, hour1, m5, last } = data.providers[key];
    const show = (suffix, value) => set(id(key + "-" + suffix), value);
    show("total", compact(today.total));
    id(key + "-total").title = format(today.total) + " tokens";
    show("spend", key === "codex" ? dash : money(today.spend));
    show("n", format(today.n));
    show("cache", today.prompt > 0 ? format(today.cached / today.prompt * 100) + "%" : dash);
    show("hour", compact(hour1.total) + " tokens");
    // 与徽标、浮窗同一口径：近 5 分钟加权速度，空闲时退回最后一次的速度
    const rate = m5?.tps ?? last?.tps ?? today.tps;
    show("speed", Number.isFinite(rate) ? format(rate) + " tok/s" : dash);
    id(key + "-speed").title = key === "codex"
      ? "按轮次推算（轮次结束时更新）：Σ 输出 token ÷ Σ 生成秒"
      : "近 5 分钟加权输出速度";
  }
  const age = duration(data.billing_age_min);
  id("ustc-state").className = "badge" + (estimated ? (local ? " neutral" : " warn") : "");
  set(id("ustc-state"), estimated ? (local ? "本机计算" : "账单停更") : "网关账单");
  set(id("ustc-source"), !estimated ? "金额来自网关账单" :
    local ? (data.local_only ? "仅本机账本 · 金额按单价表计算，不读网关账单" : "尚无账单记录 · 金额按单价表计算") :
    (data.billing_freshness_basis === "last_sync" ? "账单停更 " : "距最近账单记录 ") +
    age + " · 已切到本机用量和计算金额");
  return estimated;
}

/* ---------- 近期：柱＝用量、线＝速度，空档超 1/5 宽度折成断点 ---------- */
const SHORT_STEPS = [30, 60, 300, 900, 1800, 3600];
const STEP_KEY = "ustc-token-step";
const SHORT_PAD = { left: 56, right: 50, top: 14, bottom: 24 };
const SHORT = { cells: [], hover: null, estimated: false, shown: 1 };

const shortClock = stamp => clock.format(new Date(stamp * 1000)).slice(0, 5);

/* 展示口径：账单停更时看本机日志，否则看账单，与其它面板一致 */
function shortPick(cell) {
  if (cell.brk) return { total: 0, n: 0, tps: null };
  const row = (!SHORT.estimated || !cell.ustc_local?.n) ? cell.ustc : cell.ustc_local;
  return row || { total: 0, n: 0, tps: null };
}

function shortSpan(cell) {
  const step = SHORT.shown;
  return shortClock(cell.t) + "–" + shortClock(cell.t + step);
}

/* 底部那行只放固定摘要，单格明细跟着鼠标走 */
function shortCaption() {
  const cells = SHORT.cells;
  if (!cells.length) { set(id("short-detail"), "这段时间没有请求"); return; }
  const gaps = cells.filter(cell => cell.brk).length;
  set(id("short-detail"), cells[0].label + " – " + cells[cells.length - 1].label + " · " +
    cells.length + " 格" + (gaps ? "（含 " + gaps + " 处空档已折叠）" : ""));
}

function shortTip(cell) {
  if (cell.brk) {
    return { head: "空档 " + cell.gap_label,
      rows: [{ text: cell.from_label + " → " + cell.to_label + " 中间没有请求", cls: "muted" }] };
  }
  const ustc = shortPick(cell), codex = cell.codex || { total: 0, n: 0, tps: null };
  const rows = [
    { dot: "ustc", text: "USTC " + compact(ustc.total) + " token / " + format(ustc.n) + " 次" },
    { dot: "codex", text: "Codex " + compact(codex.total) + " token / " + format(codex.n) + " 次" },
  ];
  const speed = [Number.isFinite(ustc.tps) ? format(ustc.tps) : dash];
  if (codex.n) speed.push(Number.isFinite(codex.tps) ? format(codex.tps) + "（推算）" : dash);
  rows.push({ text: "tok/s " + speed.join(" · ") + (codex.n ? "（USTC · Codex）" : ""), cls: "muted" });
  return { head: shortSpan(cell), rows };
}

function shortHover(index, event) {
  SHORT.hover = index;
  for (const node of document.querySelectorAll("#short-chart rect.band")) {
    node.classList.toggle("on", Number(node.dataset.i) === index);
  }
  const cell = index === null ? null : SHORT.cells[index];
  if (!cell || !event) { hideTip(); return; }
  const tip = shortTip(cell);
  showTip(tip.head, tip.rows, event);
}

function drawShort() {
  const svg = id("short-chart");
  const cells = SHORT.cells;
  svg.replaceChildren();
  if (!cells.length) {
    shortCaption();
    return;
  }
  const width = Math.max(320, Math.round(svg.clientWidth || svg.parentElement.clientWidth || 720));
  const height = 176;
  const top = SHORT_PAD.top, bottom = height - SHORT_PAD.bottom;
  const units = cells.reduce((total, cell) => total + (cell.brk ? 2 : 1), 0);
  const unit = (width - SHORT_PAD.left - SHORT_PAD.right) / units;
  let cursor = SHORT_PAD.left;
  const geo = cells.map(cell => {
    const box = { x: cursor, w: unit * (cell.brk ? 2 : 1) };
    cursor += box.w;
    return box;
  });
  const picked = cells.map(shortPick);
  const maxTokens = niceMax(Math.max(...cells.map((cell, i) =>
    Math.max(picked[i].total, (cell.codex || {}).total || 0)), 1));
  const tpsValues = cells.map((cell, i) => Math.max(
    Number.isFinite(picked[i].tps) ? picked[i].tps : 0,
    Number.isFinite((cell.codex || {}).tps) ? cell.codex.tps : 0));
  const maxTps = niceMax(Math.max(...tpsValues, 1));
  const yTok = value => bottom - (bottom - top) * Math.min(1, Math.max(0, value / maxTokens));
  const yTps = value => bottom - (bottom - top) * Math.min(1, Math.max(0, value / maxTps));

  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  for (let i = 0; i <= 3; i++) {
    const y = top + (bottom - top) * i / 3;
    svgAdd(svg, "line", { x1: SHORT_PAD.left, y1: y, x2: width - SHORT_PAD.right, y2: y, class: "grid" });
    svgAdd(svg, "text", { x: SHORT_PAD.left - 8, y: y + 4, "text-anchor": "end", class: "tick" },
      i === 3 ? "0" : compact(maxTokens * (3 - i) / 3));
    svgAdd(svg, "text", { x: width - SHORT_PAD.right + 8, y: y + 4, class: "tick tick-tps" },
      i === 3 ? "0" : format(maxTps * (3 - i) / 3));
  }

  // 柱：一格两组，左 USTC 右 Codex，和 24 小时趋势同一画法
  cells.forEach((cell, i) => {
    if (cell.brk) return;
    const box = geo[i], cx = box.x + box.w / 2;
    const barWidth = Math.max(2, Math.min(16, box.w * 0.3));
    const stacks = [[picked[i].total, "ustc-bar"], [(cell.codex || {}).total || 0, "codex-bar"]];
    stacks.forEach(([total, cls], slot) => {
      if (!total) return;
      const y = yTok(total);
      svgAdd(svg, "rect", { x: cx + (slot ? 1 : -barWidth - 1), y,
        width: barWidth, height: Math.max(1, bottom - y), class: cls });
    });
  });

  // 折线：同一格内的相邻点连实线，跨过空格子用虚线，遇到断点整段断开
  const drawLine = (values, cls) => {
    let run = [], last = null;
    const flush = () => {
      if (run.length > 1) {
        svgAdd(svg, "path", {
          d: run.map((p, k) => (k ? "L" : "M") + p.x.toFixed(1) + "," + p.y.toFixed(1)).join(""),
          class: "line " + cls,
        });
      }
      for (const p of run) svgAdd(svg, "circle", { cx: p.x.toFixed(1), cy: p.y.toFixed(1), r: 1.7 });
      run = [];
    };
    cells.forEach((cell, i) => {
      const value = values[i];
      // 断点把折线彻底断开；只是空格子（这一格没有计时）则保留上一个点，跨过去画虚线
      if (cell.brk) { flush(); last = null; return; }
      if (!Number.isFinite(value)) { flush(); return; }
      const point = { i, x: geo[i].x + geo[i].w / 2, y: yTps(value) };
      if (last && point.i - last.i > 1) {
        flush();
        svgAdd(svg, "line", { x1: last.x.toFixed(1), y1: last.y.toFixed(1), x2: point.x.toFixed(1),
          y2: point.y.toFixed(1), class: "line " + cls, "stroke-dasharray": "4 3", opacity: "0.75" });
      }
      run.push(point);
      last = point;
    });
    flush();
  };
  drawLine(cells.map((cell, i) => picked[i].tps), "tps");
  const hasCodex = cells.some(cell => !cell.brk && Number.isFinite((cell.codex || {}).tps) && cell.codex.n);
  if (hasCodex) drawLine(cells.map(cell => (cell.brk ? null : (cell.codex || {}).tps)), "codex");
  id("short-codex-legend").hidden = !hasCodex;

  // 断点：竖虚线 + 两道斜杠 + 空档时长
  cells.forEach((cell, i) => {
    if (!cell.brk) return;
    const cx = geo[i].x + geo[i].w / 2, mid = (top + bottom) / 2;
    svgAdd(svg, "line", { x1: cx.toFixed(1), y1: top, x2: cx.toFixed(1), y2: bottom, class: "brk" });
    const slash = `M${(cx - 5).toFixed(1)},${(mid + 5).toFixed(1)}L${(cx - 2).toFixed(1)},${(mid - 5).toFixed(1)}`
      + `M${(cx + 1).toFixed(1)},${(mid + 5).toFixed(1)}L${(cx + 4).toFixed(1)},${(mid - 5).toFixed(1)}`;
    svgAdd(svg, "path", { d: slash, class: "brk-slash" });
    svgAdd(svg, "text", { x: cx.toFixed(1), y: height - 8, "text-anchor": "middle", class: "brk-label" },
      cell.gap_label);
  });

  // x 轴：每格最多标一个时间，宽度不够就按像素间距抽稀；断点的空档标签一定画
  const every = Math.max(1, Math.ceil(46 / unit));
  cells.forEach((cell, i) => {
    if (cell.brk) return;
    if (i % every !== 0 && i !== cells.length - 1) return;
    svgAdd(svg, "text", { x: (geo[i].x + geo[i].w / 2).toFixed(1), y: height - 8,
      "text-anchor": "middle", class: "tick" }, cell.label);
  });

  cells.forEach((cell, i) => {
    const band = svgAdd(svg, "rect", { x: geo[i].x.toFixed(1), y: top, width: geo[i].w.toFixed(1),
      height: bottom - top, class: "band" });
    band.dataset.i = i;
    band.addEventListener("mouseenter", event => shortHover(i, event));
    band.addEventListener("mousemove", event => shortHover(i, event));
    band.addEventListener("mouseleave", () => shortHover(null));
  });
  svg.addEventListener("mouseleave", () => shortHover(null));
  shortCaption();
  shortHover(null);
}

function renderShort(data, estimated) {
  SHORT.cells = data.short?.series || [];
  SHORT.shown = data.short?.step || 300;
  SHORT.estimated = Boolean(estimated);
  SHORT.hover = null;
  hideTip();
  drawShort();
  for (const [suffix, view] of [["m5", data.providers.ustc.m5], ["m15", data.providers.ustc.m15],
    ["h1", data.providers.ustc.hour1], ["today", data.providers.ustc.today]]) {
    const rate = view?.tps ?? null;
    const node = id("short-" + suffix);
    set(node, Number.isFinite(rate) ? format(rate) + " tok/s" : dash);
    node.title = "该窗口的加权输出速度";
    set(id("short-" + suffix + "-u"), view ? compact(view.total) + " token · " + format(view.n) + " 次" : dash);
  }
}

/* ---------- 每日：用量柱 + 速度/首 token 双轴折线，悬停联动 ---------- */
const NS = "http://www.w3.org/2000/svg";
const DAILY_PAD = { left: 58, right: 52, top: 16, bottom: 22 };
const DAILY = { days: [], hover: null, col: 1 };

function svgAdd(svg, name, attrs = {}, text) {
  const node = document.createElementNS(NS, name);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.setAttribute("class", value);
    else if (key === "text") node.textContent = value;
    else node.setAttribute(key, value);
  }
  if (text !== undefined) node.textContent = text;
  svg.append(node);
  return node;
}

function niceMax(value) {
  if (!(value > 0)) return 1;
  const unit = value / 4;
  const exp = 10 ** Math.floor(Math.log10(unit));
  const m = unit / exp;
  const stepped = m <= 1 ? 1 : m <= 1.2 ? 1.2 : m <= 1.5 ? 1.5 : m <= 2 ? 2 : m <= 2.5 ? 2.5 :
    m <= 3 ? 3 : m <= 4 ? 4 : m <= 5 ? 5 : m <= 6 ? 6 : m <= 8 ? 8 : 10;
  return stepped * exp * 4;
}

function dailyBand(svg, x, col, height, index) {
  const rect = svgAdd(svg, "rect", { x, y: 0, width: col, height, class: "band" });
  rect.dataset.i = index;
  rect.addEventListener("mouseenter", event => setDailyHover(index, event));
  rect.addEventListener("mousemove", event => setDailyHover(index, event));
  rect.addEventListener("mouseleave", () => setDailyHover(null));
  return rect;
}

function drawDaily() {
  const days = DAILY.days;
  const tokens = id("daily-tokens"), perf = id("daily-perf");
  for (const svg of [tokens, perf]) svg.replaceChildren();
  if (!days.length) {
    set(id("daily-detail"), "暂无每日数据");
    set(id("perf-detail"), "暂无每日数据");
    return;
  }
  const width = Math.max(320, Math.round(tokens.clientWidth || tokens.parentElement.clientWidth || 720));
  const col = (width - DAILY_PAD.left - DAILY_PAD.right) / days.length;
  const labelEvery = col >= 34 ? 1 : 2;      // 窄屏隔天标日期、省掉柱顶数字
  DAILY.col = col;
  const cx = index => DAILY_PAD.left + (index + 0.5) * col;

  // 用量柱
  const tokenHeight = 162, tTop = DAILY_PAD.top, tBottom = tokenHeight - DAILY_PAD.bottom;
  const maxTokens = niceMax(Math.max(...days.map(day => day.total), 1));
  tokens.setAttribute("viewBox", `0 0 ${width} ${tokenHeight}`);
  for (let i = 0; i <= 4; i++) {
    const y = tTop + (tBottom - tTop) * i / 4;
    svgAdd(tokens, "line", { x1: DAILY_PAD.left, y1: y, x2: width - DAILY_PAD.right, y2: y, class: "grid" });
    svgAdd(tokens, "text", { x: DAILY_PAD.left - 8, y: y + 4, "text-anchor": "end", class: "tick" },
      i === 4 ? "0" : compact(maxTokens * (4 - i) / 4));
  }
  days.forEach((day, i) => {
    const barWidth = Math.max(3, Math.min(22, col * 0.32));
    const cxDay = cx(i);
    const yU = tBottom - (tBottom - tTop) * (day.ustc.total / maxTokens);
    const yC = tBottom - (tBottom - tTop) * (day.codex.total / maxTokens);
    svgAdd(tokens, "rect", { x: cxDay - barWidth - 1, y: yU, width: barWidth,
      height: Math.max(0, tBottom - yU), class: "ustc-bar" });
    svgAdd(tokens, "rect", { x: cxDay + 1, y: yC, width: barWidth,
      height: Math.max(0, tBottom - yC), class: "codex-bar" });
    /* 柱顶不再写总数：14 天并排时「2.1亿」这类标签会挤，数值看悬停明细和下面的合计行 */
    if (i % labelEvery === 0) {
      svgAdd(tokens, "text", { x: cxDay, y: tokenHeight - 6, "text-anchor": "middle", class: "tick" }, day.label);
    }
    dailyBand(tokens, DAILY_PAD.left + i * col, col, tokenHeight, i);
  });

  // 速度与首 token
  const perfHeight = 146, pTop = DAILY_PAD.top, pBottom = perfHeight - DAILY_PAD.bottom;
  const maxTps = niceMax(Math.max(...days.map(day => Number.isFinite(day.tps) ? day.tps : 0), 1));
  const maxTtft = niceMax(Math.max(...days.map(day =>
    Number.isFinite(day.ttft_ms) ? day.ttft_ms / 1000 : 0), 1));
  perf.setAttribute("viewBox", `0 0 ${width} ${perfHeight}`);
  const yOf = (value, ceiling) => pBottom - (pBottom - pTop) * Math.min(1, Math.max(0, value / ceiling));
  for (let i = 0; i <= 4; i++) {
    const y = pTop + (pBottom - pTop) * i / 4;
    svgAdd(perf, "line", { x1: DAILY_PAD.left, y1: y, x2: width - DAILY_PAD.right, y2: y, class: "grid" });
    svgAdd(perf, "text", { x: DAILY_PAD.left - 8, y: y + 4, "text-anchor": "end", class: "tick" },
      i === 4 ? "0" : format(maxTps * (4 - i) / 4));
    svgAdd(perf, "text", { x: width - DAILY_PAD.right + 8, y: y + 4, class: "tick ttft-tick" },
      i === 4 ? "0s" : (maxTtft * (4 - i) / 4).toFixed(1) + "s");
  }
  const polyline = (values, ceiling, style) => {
    let d = "", drawing = false;
    values.forEach((value, i) => {
      if (!Number.isFinite(value)) { drawing = false; return; }
      d += (drawing ? "L" : "M") + cx(i).toFixed(1) + "," + yOf(value, ceiling).toFixed(1);
      drawing = true;
    });
    if (d) svgAdd(perf, "path", { d, class: "line " + style });
  };
  polyline(days.map(day => day.tps), maxTps, "tps");
  polyline(days.map(day => Number.isFinite(day.ttft_ms) ? day.ttft_ms / 1000 : null), maxTtft, "ttft");
  const usable = days.map(day => day.tps).filter(Number.isFinite);
  if (usable.length > 1) {
    const mean = usable.reduce((total, value) => total + value, 0) / usable.length;
    const y = yOf(mean, maxTps);
    svgAdd(perf, "line", { x1: DAILY_PAD.left, y1: y, x2: width - DAILY_PAD.right, y2: y, class: "mean-line" });
    svgAdd(perf, "text", { x: DAILY_PAD.left + 5, y: y - 5, class: "tick mean-text" }, "均值 " + format(mean));
  }
  days.forEach((day, i) => {
    if (i % labelEvery === 0) {
      svgAdd(perf, "text", { x: cx(i), y: perfHeight - 6, "text-anchor": "middle", class: "tick" }, day.label);
    }
    dailyBand(perf, DAILY_PAD.left + i * col, col, perfHeight, i);
  });
  for (const rect of document.querySelectorAll(".daily svg .band")) {
    rect.classList.toggle("on", Number(rect.dataset.i) === DAILY.hover);
  }
  for (const svg of [tokens, perf]) svg.addEventListener("mouseleave", () => setDailyHover(null));
  dailyCaption();
}

function dailyTip(day) {
  return {
    head: day.label + " · " + format(day.n) + " 次",
    rows: [
      { dot: "ustc", text: "USTC " + compact(day.ustc.total) + " token" },
      { dot: "codex", text: "Codex " + compact(day.codex.total) + " token" },
      { text: "合计 " + compact(day.total) + " token" +
        (Number.isFinite(day.spend) ? " · " + money(day.spend) : ""), cls: "muted" },
      { text: (Number.isFinite(day.tps) ? format(day.tps) + " tok/s" : "速度 —") +
        (Number.isFinite(day.ttft_ms) ? " · 首 token " + (day.ttft_ms / 1000).toFixed(2) + "s" : ""),
        cls: "muted" },
    ],
  };
}

/* 底部只留固定摘要，每天的明细跟着鼠标走 */
function dailyCaption() {
  const days = DAILY.days;
  if (!days.length) return;
  const total = days.reduce((sum, day) => sum + day.total, 0);
  const usable = days.map(day => day.tps).filter(Number.isFinite);
  const mean = usable.length ? usable.reduce((sum, value) => sum + value, 0) / usable.length : null;
  set(id("daily-detail"), "近 " + days.length + " 天合计 " + compact(total) + " token · 日均 " +
    compact(total / days.length) + " · 悬停看单日明细");
  set(id("perf-detail"), (Number.isFinite(mean) ? "14 天平均 " + format(mean) + " tok/s" : "速度 —") +
    (Number.isFinite(mean) ? " · 悬停看单日速度与首 token" : ""));
}

function setDailyHover(index, event) {
  DAILY.hover = index;
  for (const rect of document.querySelectorAll(".daily svg .band")) {
    rect.classList.toggle("on", Number(rect.dataset.i) === index);
  }
  const day = index === null ? null : DAILY.days[index];
  if (!day || !event) { hideTip(); return; }
  const tip = dailyTip(day);
  showTip(tip.head, tip.rows, event);
}

function renderDaily(days) {
  DAILY.days = Array.isArray(days) ? days : [];
  DAILY.hover = null;
  hideTip();
  drawDaily();
  setDailyHover(null);
}

let dailyResize = 0;
if (typeof ResizeObserver === "function") {
  new ResizeObserver(() => {
    clearTimeout(dailyResize);
    dailyResize = setTimeout(() => {
      if (SHORT.cells.length) drawShort();
      if (DAILY.days.length) drawDaily();
    }, 80);
  }).observe(id("short-chart").parentElement);
}

const columns = [
  ["provider", "来源"], ["model", "模型"], ["n", "请求数"], ["prompt", "输入 tokens"],
  ["completion", "输出 tokens"], ["total", "总 tokens"], ["spend", "金额"],
];
const modelRows = new Map();
const headers = new Map();
let modelData = [];
let sort = "total";
let direction = -1;
const valueOf = (model, key) => key === "total" ? model.prompt + model.completion : model[key];
for (const [key, label] of columns) {
  const th = document.createElement("th");
  const button = document.createElement("button");
  th.scope = "col";
  button.type = "button";
  set(button, label);
  button.addEventListener("click", () => {
    direction = sort === key ? -direction : (["provider", "model"].includes(key) ? 1 : -1);
    sort = key;
    renderModels();
  });
  th.append(button);
  id("model-head").append(th);
  headers.set(key, th);
}

function renderModels() {
  for (const [key, th] of headers) {
    const label = columns.find(column => column[0] === key)[1];
    if (key === sort) {
      th.setAttribute("aria-sort", direction === 1 ? "ascending" : "descending");
      set(th.firstChild, label + (direction === 1 ? " ↑" : " ↓"));
    } else {
      th.removeAttribute("aria-sort");
      set(th.firstChild, label);
    }
  }
  const sorted = modelData.slice().sort((a, b) => {
    const x = valueOf(a, sort), y = valueOf(b, sort);
    if (x == null || y == null) return Number(x == null) - Number(y == null);
    return direction * (typeof x === "string" ? x.localeCompare(y, "zh-CN") : x - y);
  });
  const parent = id("model-body");
  const keys = new Set();
  let previous = null;
  for (const m of sorted) {
    const key = JSON.stringify([m.provider, m.model]);
    keys.add(key);
    let row = modelRows.get(key);
    if (!row) {
      row = document.createElement("tr");
      for (const _ of columns) row.insertCell();
      modelRows.set(key, row);
    }
    const values = [providerLabel[m.provider] || m.provider, m.model, format(m.n), format(m.prompt),
      format(m.completion), format(valueOf(m, "total")), m.provider === "codex" ? dash : money(m.spend)];
    row.cells[0].className = "model-provider " + (m.provider === "codex" ? "codex" : "ustc");
    values.forEach((value, i) => set(row.cells[i], value ?? dash));
    const next = previous ? previous.nextSibling : parent.firstChild;
    if (next !== row) parent.insertBefore(row, next);
    previous = row;
  }
  for (const [key, row] of modelRows) {
    if (!keys.has(key)) { row.remove(); modelRows.delete(key); }
  }
  id("model-message").hidden = sorted.length > 0;
  set(id("model-message"), "近 24 小时暂无模型用量。");
}

const quotaTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", month: "numeric", day: "numeric",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
function quotaPlanName(plan) {
  const names = { promax: "Pro Max", pro: "Pro", plus: "Plus", free: "Free", team: "Team", business: "Business", enterprise: "Enterprise" };
  const key = String(plan || "").toLowerCase().replace(/[\s_-]+/g, "");
  return names[key] || null;
}
function quotaWindow(item) {
  const minutes = item.minutes;
  if (!Number.isFinite(minutes)) return item.provider === "codex" ? "额度窗口" : item.bucket;
  if (minutes % 1440 === 0) return minutes / 1440 + " 天";
  if (minutes % 60 === 0) return minutes / 60 + " 小时";
  return minutes + " 分钟";
}
function quotaDate(value) {
  const date = new Date(typeof value === "number" ? value * 1000 : value || NaN);
  return Number.isFinite(date.getTime()) ? quotaTime.format(date) : null;
}

let quotaSignature = "";
function renderQuota(limits) {
  const items = (limits || []).filter(limit => Number.isFinite(limit.used_percent));
  id("quota").hidden = !items.length;
  id("quota").parentElement.classList.toggle("has-quota", items.length > 0);
  const signature = JSON.stringify(items);
  if (quotaSignature === signature) return;
  quotaSignature = signature;
  id("quota-items").replaceChildren(...items.map(item => {
    const wrap = document.createElement("div"), name = document.createElement("div");
    const heading = document.createElement("strong"), balance = document.createElement("b");
    const progress = document.createElement("progress");
    const details = document.createElement("p");
    wrap.className = "quota-item " + (item.provider === "codex" ? "codex" : "ustc");
    name.className = "quota-line";
    details.className = "quota-details";
    const title = [item.provider === "codex" ? "Codex" : "USTC", quotaWindow(item), quotaPlanName(item.plan)]
      .filter(Boolean).join(" · ");
    const remaining = 100 - Math.max(0, Math.min(100, item.used_percent));
    set(heading, title);
    set(balance, "剩余 " + format(remaining) + "%");
    progress.max = 100;
    progress.value = remaining;
    progress.setAttribute("aria-label", title + " 剩余额度");
    const reset = quotaDate(item.resets_at), recorded = quotaDate(item.timestamp);
    const stampLabel = item.source === "live" ? "实时 " : item.source === "local" ? "本机 " : "记录 ";
    set(details, [reset && "重置 " + reset, recorded && stampLabel + recorded].filter(Boolean).join(" · "));
    details.hidden = !details.textContent;
    name.append(heading, balance);
    wrap.append(name, progress, details);
    return wrap;
  }));
}

function status(label, state, notice = "") {
  id("connection").parentElement.className = "connection " + state;
  set(id("connection"), label);
  id("notice").className = "notice " + state;
  id("notice").hidden = !notice;
  set(id("notice"), notice);
}

const widgetTrigger = id("widget-trigger");
widgetTrigger.addEventListener("click", async () => {
  const message = id("widget-message");
  widgetTrigger.disabled = true;
  try {
    const response = await fetch("/api/widget/open", { method: "POST", signal: AbortSignal.timeout(3000) });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || "当前无法打开悬浮窗");
    message.hidden = true;
  } catch (error) {
    set(message, error.name === "TimeoutError" ? "打开悬浮窗超时，请重试。" :
      "悬浮窗未打开。 " + error.message);
    message.hidden = false;
  } finally {
    widgetTrigger.disabled = false;
  }
});

const stepSelect = id("short-step");
const savedStep = Number(new URLSearchParams(location.search).get("step") || localStorage.getItem(STEP_KEY));
if (SHORT_STEPS.includes(savedStep)) stepSelect.value = String(savedStep);
stepSelect.addEventListener("change", () => {
  localStorage.setItem(STEP_KEY, stepSelect.value);
  clearTimeout(timer);
  refresh();
});

/* 「看板」按钮要不要新开标签页，服务端只能靠这个心跳判断本页还开着 */
function beat() {
  fetch("/api/dashboard/alive", { cache: "no-store", keepalive: true }).catch(() => {});
}
beat();
setInterval(beat, 10000);
window.addEventListener("pagehide", () => {
  try { navigator.sendBeacon("/api/dashboard/closed", ""); } catch (_) { /* 关页面时失败无所谓 */ }
});

let timer = 0;
let loaded = false;
async function refresh() {
  const step = Number(stepSelect.value) || 300;
  try {
    const response = await fetch("/api/overview?hours=24&days=14&step=" + step,
      { cache: "no-store", signal: AbortSignal.timeout(4500) });
    if (!response.ok) throw new Error("HTTP " + response.status);
    const data = await response.json();
    if (data.collection?.ready === false && !loaded) {
      status("正在采集", "", "正在读取本机日志与账单，请稍候。");
      return;
    }
    const estimated = renderCards(data);
    renderShort(data, estimated);
    renderDaily(data.daily);
    modelData = data.display_models || data.models.filter(m => cells.includes(m.provider) || m.provider === "ustc-log");
    renderModels();
    renderQuota(data.limits);
    const time = new Date(data.generated_at * 1000);
    set(id("current-date"), calendar.format(time) + " · 北京时间");
    id("updated").dateTime = time.toISOString();
    set(id("updated"), clock.format(time) + " 北京时间");
    id("dashboard").setAttribute("aria-busy", "false");
    loaded = true;
    const warnings = Object.entries(data.collection?.errors || {}).map(([source, message]) => source + " · " + message);
    if (warnings.length) status("采集有异常", "warn", warnings.join("　｜　"));
    else status("本机服务已连接", "ok");
  } catch (error) {
    console.error("看板刷新失败", error);
    id("dashboard").setAttribute("aria-busy", "false");
    status("连接失败", "error", loaded ? "暂时无法更新。当前显示上次成功读取的数据，每 5 秒重试。" :
      "暂时无法读取用量。请检查看板程序是否正在运行，每 5 秒重试。");
  } finally {
    timer = setTimeout(refresh, 5000);
  }
}
refresh();
