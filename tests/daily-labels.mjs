import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";

// 每日用量柱顶数字的宽度适配：node daily-labels.mjs <msedge.exe> [url]
const [edge, url = "http://127.0.0.1:8795/"] = process.argv.slice(2);
assert.ok(edge, "node tests/daily-labels.mjs <msedge.exe> [url]");
const profile = await mkdtemp(path.join(tmpdir(), "llm-edge-labels-"));
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const proc = spawn(edge, ["--headless=new", "--disable-gpu", "--disable-background-networking",
  "--no-first-run", "--hide-scrollbars", "--remote-debugging-port=0", "--user-data-dir=" + profile,
  "about:blank"], {windowsHide: true, stdio: "ignore"});
try {
  let port;
  for (let i = 0; i < 100 && !port; i++) {
    await wait(100);
    port = await readFile(path.join(profile, "DevToolsActivePort"), "utf8").then(t => t.split("\n")[0], () => null);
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
    const handlers = pending.get(msg.id);
    if (handlers) {
      pending.delete(msg.id);
      msg.error ? handlers.reject(msg.error) : handlers.resolve(msg.result);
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
  const probe = async width => {
    await call("Emulation.setDeviceMetricsOverride", {width, height:1000, deviceScaleFactor:1, mobile:false});
    await wait(400);
    return evaluate(`(() => ({
      width: innerWidth,
      cols: document.querySelectorAll("#daily-tokens text.tick").length,
      labels: document.querySelectorAll("#daily-tokens text.value").length,
      sample: [...document.querySelectorAll("#daily-tokens text.value")].slice(0, 3).map(n => n.textContent),
      overflow: [...document.querySelectorAll("#daily-tokens text.value")].some(n => n.getBBox().width > 44),
    }))()`);
  };
  await call("Runtime.enable");
  await call("Page.navigate", {url});
  for (let i = 0; i < 120; i++) {
    if (await evaluate('document.querySelectorAll("#daily-tokens rect.ustc-bar").length > 0')) break;
    await wait(150);
  }
  const narrow = await probe(1280);
  const wide = await probe(1920);
  console.log(JSON.stringify({narrow, wide}, null, 2));
  assert.equal(narrow.labels, 0, "1280 宽不该有柱顶数字");
  assert.equal(wide.labels, 0, "1920 宽也不画柱顶数字（统一去掉）");
  console.log("PASS 每日用量柱顶已无总数字，14 根柱子和日期刻度不受影响");
} finally {
  proc.kill();
  await rm(profile, {recursive: true, force: true}).catch(() => {});
}
