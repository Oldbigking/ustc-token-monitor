import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";

// 对着"真在跑的服务"验 1.1.10 的悬停浮层：node hover-live.mjs <msedge.exe> <截图目录> [url]
const [edge, screenshots, url = "http://127.0.0.1:8795/"] = process.argv.slice(2);
assert.ok(edge && screenshots, "node tests/hover-live.mjs <msedge.exe> <截图目录> [url]");
const profile = await mkdtemp(path.join(tmpdir(), "llm-edge-live-"));
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const proc = spawn(edge, ["--headless=new", "--disable-gpu", "--disable-background-networking",
  "--no-first-run", "--hide-scrollbars", "--remote-debugging-port=0", "--user-data-dir=" + profile,
  "about:blank"], {windowsHide: true, stdio: "ignore"});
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
      console.error("页面异常:", msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text);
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
  await call("Emulation.setDeviceMetricsOverride", {width:1280,height:1200,deviceScaleFactor:1,mobile:false});
  await call("Runtime.enable");
  await call("Page.navigate", {url});
  await eventually('document.querySelector("#short-chart")?.childElementCount > 10');
  const summary = await evaluate(`(() => ({
    connection: document.querySelector("#connection").textContent,
    cells: document.querySelectorAll("#short-chart rect.band").length,
    brk: document.querySelectorAll("#short-chart .brk-slash").length,
    codexLine: document.querySelectorAll("#short-chart .line.codex").length,
    tpsLine: document.querySelectorAll("#short-chart .line.tps").length,
    dailyTokens: document.querySelectorAll("#daily-tokens rect.ustc-bar").length,
    dailyPerf: document.querySelectorAll("#daily-perf path.line").length,
  }))()`);
  console.log("页面:", JSON.stringify(summary, null, 0));

  const hover = async (selector, index, x, y) => {
    const point = await evaluate(`(() => {
      const nodes = document.querySelectorAll(${JSON.stringify(selector)});
      const node = nodes[${index}];
      if (!node) return null;
      node.dispatchEvent(new MouseEvent("mousemove", {clientX: ${x}, clientY: ${y}, bubbles: true}));
      const tip = document.querySelector(".chart-tip");
      const box = tip.getBoundingClientRect();
      return {hidden: tip.hidden, text: tip.textContent.slice(0, 120), left: box.left, top: box.top};
    })()`);
    assert.ok(point, "找不到 " + selector);
    return point;
  };
  const cases = [
    ["近期", "#short-chart rect.band", 30, 420, 320],
    ["每日用量", "#daily-tokens rect.band", 6, 480, 760],
    ["每日速度", "#daily-perf rect.band", 6, 500, 980],
  ];
  const results = {};
  for (const [name, selector, index, x, y] of cases) {
    const result = await hover(selector, index, x, y);
    results[name] = result;
    assert.equal(result.hidden, false, name + " 悬停应弹出提示框");
    assert.ok(Math.abs(result.left - (x + 16)) <= 20, name + " 提示框要贴鼠标右侧，实际 left=" + result.left);
    assert.ok(Math.abs(result.top - (y + 16)) <= 20, name + " 提示框要贴鼠标下方，实际 top=" + result.top);
    const moved = await hover(selector, index + 1, x - 120, y - 40);
    assert.ok(Math.abs(moved.left - (x - 120 + 16)) <= 20, name + " 提示框跟着鼠标走，实际 left=" + moved.left);
  }
  await evaluate('document.querySelector("#short-chart").dispatchEvent(new MouseEvent("mouseleave", {bubbles: true}))');
  assert.equal(await evaluate('document.querySelector(".chart-tip").hidden'), true, "移出图表应收起提示框");
  const shot = await call("Page.captureScreenshot", {format:"png"});
  await writeFile(path.join(screenshots, "live-hover-1280.png"), Buffer.from(shot.data, "base64"));
  console.log(JSON.stringify(results, null, 2));
  console.log("PASS 真服务悬停：近期 / 每日用量 / 每日速度都贴鼠标浮出，移出即收起");
} finally {
  proc.kill();
  await rm(profile, {recursive: true, force: true}).catch(() => {});
}
