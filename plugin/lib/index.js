/**
 * Host half: exposes the local dashboard on same-origin routes so the browser
 * half never depends on CORS or a fixed localhost port.
 *
 * Routes:
 *   GET  /ustc-token/summary         -> proxy of http://127.0.0.1:<port>/api/summary
 *   POST /ustc-token/widget/open     -> proxy of /api/widget/open (raise or spawn the floating widget)
 *   POST /ustc-token/dashboard/open  -> proxy of /api/dashboard/open
 *   GET  /ustc-token/status          -> diagnostic: did the browser half call us?
 *
 * 上游没在跑时会自动拉起看板程序，所以点徽标就够了，不用自己去找 exe。
 * 程序位置：USTC_DASHBOARD_EXE 环境变量 -> %LOCALAPPDATA%\LLMUsageDashboard\app-path.txt
 * -> %LOCALAPPDATA%\Programs\LLMUsageDashboard\LLMUsageDashboard.exe。
 *
 * The monitor port defaults to 8795. If you start the dashboard on another port,
 * set USTC_MONITOR_PORT=9000 in the environment that launches DSH.
 */
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

const MONITOR_PORT = Number.parseInt(process.env.USTC_MONITOR_PORT || "8795", 10) || 8795;
const MONITOR_BASE = `http://127.0.0.1:${MONITOR_PORT}`;
const UPSTREAM = `${MONITOR_BASE}/api/summary`;
const UPSTREAM_OPEN = `${MONITOR_BASE}/api/widget/open`;
const UPSTREAM_DASH = `${MONITOR_BASE}/api/dashboard/open`;
const HEALTH = `${MONITOR_BASE}/healthz`;

const LAUNCH_COOLDOWN_MS = 15000;
const LAUNCH_WAIT_MS = 6000;

function resolveExe() {
	if (process.env.USTC_DASHBOARD_EXE) return process.env.USTC_DASHBOARD_EXE;
	const local = process.env.LOCALAPPDATA || "";
	if (!local) return "";
	try {
		const hint = fs.readFileSync(path.join(local, "LLMUsageDashboard", "app-path.txt"), "utf8").trim();
		if (hint) return hint;
	} catch {
		/* 没有提示文件就走默认安装位置 */
	}
	return path.join(local, "Programs", "LLMUsageDashboard", "LLMUsageDashboard.exe");
}

const APP_EXE = resolveExe();
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function healthy() {
	try {
		const res = await fetch(HEALTH, { cache: "no-store", signal: AbortSignal.timeout(1200) });
		return res.ok;
	} catch {
		return false;
	}
}

export const inject = ["webServer"];

export function apply(ctx) {
	const stats = {
		loadedAt: new Date().toISOString(),
		clientHits: 0,
		lastClientAt: null,
		lastUpstreamStatus: null,
		lastUpstreamAt: null,
		lastError: null,
		appExe: APP_EXE,
		launch: { at: null, ok: null, error: null },
	};

	let launching = null;
	let lastAttempt = 0;

	/* 上游没起来就拉起程序并等它开监听；15 秒内不重复尝试，避免每 5 秒轮询就 spawn 一次。 */
	async function ensureUpstream() {
		if (await healthy()) return true;
		if (launching) return launching;
		if (Date.now() - lastAttempt < LAUNCH_COOLDOWN_MS) return false;
		lastAttempt = Date.now();
		if (!APP_EXE || !fs.existsSync(APP_EXE)) {
			stats.launch = { at: new Date().toISOString(), ok: false, error: `找不到看板程序：${APP_EXE || "(未配置)"}` };
			return false;
		}
		launching = (async () => {
			try {
				const child = spawn(APP_EXE, ["--no-open"], {
					detached: true,
					stdio: "ignore",
					cwd: path.dirname(APP_EXE),
				});
				child.unref();
			} catch (error) {
				stats.launch = { at: new Date().toISOString(), ok: false, error: String((error && error.message) || error) };
				return false;
			}
			for (let waited = 0; waited < LAUNCH_WAIT_MS; waited += 250) {
				await sleep(250);
				if (await healthy()) {
					stats.launch = { at: new Date().toISOString(), ok: true, error: null };
					return true;
				}
			}
			stats.launch = { at: new Date().toISOString(), ok: false, error: "看板程序启动超时" };
			return false;
		})().finally(() => {
			launching = null;
		});
		return launching;
	}

	/* 直连失败才尝试拉起，成功则重试一次；正常运行只是一次普通 fetch。 */
	async function proxyFetch(url, init) {
		try {
			return await fetch(url, init);
		} catch (first) {
			if (!(await ensureUpstream())) throw first;
			return fetch(url, init);
		}
	}

	ctx.effect(
		() =>
			ctx.webServer.register({
				kind: "prefix",
				path: "/ustc-token",
				handler: async (req, res) => {
					const json = (status, value) => {
						res.writeHead(status, {
							"Content-Type": "application/json; charset=utf-8",
							"Cache-Control": "no-store",
						});
						res.end(JSON.stringify(value));
					};
					const url = new URL(req.url ?? "/", "http://127.0.0.1");
					/* 两个 POST 转发：唤起浮窗 / 打开看板（看板已有窗口时会抬到最前） */
					const posts = {
						"/ustc-token/widget/open": UPSTREAM_OPEN,
						"/ustc-token/dashboard/open": UPSTREAM_DASH,
					};
					if (posts[url.pathname]) {
						if (req.method !== "POST") {
							res.writeHead(405, { "Content-Type": "text/plain" });
							res.end("method not allowed");
							return;
						}
						try {
							const upstream = await proxyFetch(posts[url.pathname], { method: "POST", cache: "no-store" });
							const body = await upstream.text();
							res.writeHead(upstream.status, {
								"Content-Type": "application/json; charset=utf-8",
								"Cache-Control": "no-store",
							});
							res.end(body);
						} catch (error) {
							json(503, { ok: false, error: String((error && error.message) || error) });
						}
						return;
					}
					if (req.method !== "GET" && req.method !== "HEAD") {
						res.writeHead(405, { "Content-Type": "text/plain" });
						res.end("method not allowed");
						return;
					}
					if (url.pathname === "/ustc-token/status") {
						json(200, { ...stats, upstream: UPSTREAM });
						return;
					}
					if (url.searchParams.has("probe")) {
						stats.clientHits += 1;
						stats.lastClientAt = new Date().toISOString();
					}
					try {
						const upstream = await proxyFetch(UPSTREAM, { cache: "no-store" });
						const body = await upstream.text();
						stats.lastUpstreamStatus = upstream.status;
						stats.lastUpstreamAt = new Date().toISOString();
						res.writeHead(upstream.status, {
							"Content-Type": "application/json; charset=utf-8",
							"Cache-Control": "no-store",
						});
						res.end(req.method === "HEAD" ? undefined : body);
					} catch (error) {
						stats.lastError = String((error && error.message) || error);
						json(503, { error: stats.lastError });
					}
				},
			}),
		"ustc-token: summary route",
	);
}
