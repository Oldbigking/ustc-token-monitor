import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";

// 空环境 UI 自检：node fresh-ui.mjs <msedge.exe> <screenshot.png> [url]
const [edge, shot, url = "http://127.0.0.1:8824/"] = process.argv.slice(2);
assert.ok(edge && shot, "node tests/fresh-ui.mjs <msedge.exe> <screenshot.png> [url]");
const profile = await mkdtemp(path.join(tmpdir(), "llm-edge-fresh-"));
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const proc = spawn(edge, ["--headless=new", "--disable-gpu", "--disable-background-networking",
  "--no-first-run", "--hide-scrollbars", "--remote-debugging-port=0", "--user-data-dir=" + profile,
  "about:blank"], {windowsHide: true, stdio: "ignore"});
const problems = [];
try {
  let port;
  for (let i = 0; i < 100 && !port; i++) {
    await wait(100);
    port = await readFile(path.join(profile, "DevToolsActivePort"), "utf8").then(txt => txt.split("\n")[0], () => null);
  }
  assert.ok(port, "Edge 没打开调试端口");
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
      problems.push("页面异常: " + (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text));
    }
    if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") {
      problems.push("console.error: " + msg.params.args.map(arg => arg.description || arg.value).join(" "));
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
    for (let i = 0; i < 120; i++) {
      if (await evaluate(condition)) return;
      await wait(100);
    }
    assert.fail(condition);
  };
  await call("Emulation.setDeviceMetricsOverride", {width:1280,height:1000,deviceScaleFactor:1,mobile:false});
  await call("Runtime.enable");
  await call("Page.navigate", {url});
  await eventually('document.querySelector("#dashboard")?.getAttribute("aria-busy") === "false"');
  const state = await evaluate(`(() => ({
    connection: document.querySelector("#connection").textContent,
    notice: document.querySelector("#notice").hidden ? "" : document.querySelector("#notice").textContent.slice(0, 80),
    trendCard: document.querySelector("#trend-title") !== null,
    shortChart: document.querySelector("#short-chart") !== null,
    dailyTokens: document.querySelector("#daily-tokens") !== null,
    dailyPerf: document.querySelector("#daily-perf") !== null,
    shortDetail: document.querySelector("#short-detail").textContent,
    dailyDetail: document.querySelector("#daily-detail").textContent,
    ustcState: document.querySelector("#ustc-state").textContent,
    ustcTotal: document.querySelector("#ustc-total").textContent,
    codexTotal: document.querySelector("#codex-total").textContent,
    modelMessage: document.querySelector("#model-message").hidden ? "" : document.querySelector("#model-message").textContent,
    widgetButton: document.querySelector("#widget-trigger").textContent.trim(),
    cards: document.querySelectorAll("section.panel").length,
  }))()`);
  console.log(JSON.stringify(state, null, 2));
  assert.equal(state.trendCard, false, "24 小时趋势卡片必须不存在");
  assert.equal(state.shortChart, true);
  assert.equal(state.dailyTokens, true);
  assert.equal(state.dailyPerf, true);
  assert.ok(["0", "—"].includes(state.ustcTotal), "空环境首页应是 0 或占位符，实际 " + state.ustcTotal);
  assert.ok(["0", "—"].includes(state.codexTotal), "Codex 首页应是 0 或占位符，实际 " + state.codexTotal);
  assert.match(state.widgetButton, /悬浮窗/);
  assert.ok(state.cards >= 5, "卡片数 " + state.cards);
  const screenshot = await call("Page.captureScreenshot", {format:"png"});
  await writeFile(shot, Buffer.from(screenshot.data, "base64"));
  assert.deepEqual(problems, [], "页面不应有 JS 异常/console.error");
  console.log("PASS 空环境页面：无 JS 异常、24 小时趋势已删、近期/每日图与占位符都正常");
} finally {
  proc.kill();
  await rm(profile, {recursive: true, force: true}).catch(() => {});
}
