# LLM 用量看板

集成 USTC 网关账单、本机 DSH 和本机 Codex。默认只用本机账本：采集 DSH / Codex 日志，金额和 3h / 12h 额度条都按单价表算，不联网、不导入账单；要网关账单就显式启用在线采集。

## 目录结构

```
integrated.py          主程序：HTTP 服务、采集调度、网页数据
floating.py            置顶浮窗（tkinter）
monitor.py             在线账单采集（--source api/both 才用，可选，需要 USTC_API_KEY）
sources/dsh_log.py     本机 DSH 会话日志解析与计价（必需）
prices.json            价格表      LICENSE  MIT
web/                   看板页面（index.html / dashboard.css / dashboard.js）
plugin/                DSH 插件：聊天窗口右上角的 tok/s 徽标（+ 点击唤起浮窗 / 看板）
install-plugin.ps1     把 plugin/ 装进 DSH profile（或 -Uninstall 卸掉）
packaging/             图标、版本号、QUICKSTART、构建依赖
tests/                 单元测试、UI 测试、空环境验收脚本
release/               打包好的 win-x64 发布包
```

本机模式只用 `sources/dsh_log.py` + `prices.json`，不需要 `monitor.py`；在线账单模式才 import `monitor`，缺凭证或缺模块只会回退本机模式并记一条 WARNING。

## 下载即用（不装 Python）

1. 在仓库的 `release/` 里下载 `LLMUsageDashboard-<版本>-win-x64.zip`（或 Releases 里的同名附件）。
2. 解压到任意可写目录，例如 `D:\Tools\LLMUsageDashboard`，双击 `LLMUsageDashboard.exe`。
3. 默认只弹置顶浮窗、不自动开浏览器；点浮窗上的「看板 ↗」打开 `http://127.0.0.1:8795/`。想启动即开网页就加 `--open`，换端口用 `--port 9000`。

需要 Windows x64 和本机浏览器（Edge / Chrome / Firefox 任一，用来看看板）。**不需要装 Python、不需要 pip、不需要管理员权限**：Python 3.13 运行时、`zstandard` 和网页资源都打包在 `_internal\` 里。

第一次运行时程序会在 `%LOCALAPPDATA%\LLMUsageDashboard` 建 `integrated.db`；没有本机日志、没有 Codex 会话、也没配置网关凭证时并不是失败——看板会显示「本机服务已连接」，卡片按空数据显示 `—`，页面会写清楚缺哪一路数据。配额/账单类功能要等对应来源有数据才出现。

卸载：删掉解压目录和 `%LOCALAPPDATA%\LLMUsageDashboard` 即可，不写注册表、不建桌面快捷方式。

## 从源码启动

源码目录下运行 `python -m pip install zstandard==0.25.0`，然后运行 `python integrated.py`。启动后默认只弹出置顶浮窗，点浮窗上的「看板 ↗」打开网页；加 `--open` 可以让浏览器同时打开 `http://127.0.0.1:8795/`，可用 `--port 9000` 改端口。源码目录是自包含的：`integrated.py`、`floating.py`、`sources/`、`monitor.py`、`prices.json` 都在同一个目录里，不再依赖相邻的旧监测器目录。Windows x64 便携版完整解压后双击 `LLMUsageDashboard.exe`。

- `--source local` 是默认模式，**纯本机账本**：直接采集本机日志，无需凭证，不联网、不导入旧账单。金额和 3h / 12h 额度条都按本机 DSH 日志 × 单价表算，所以不会出现「采集异常」或「账单停更」，状态写「本机计算」。
- 本机模式想导入已有 `usage.db`（只读）：设 `LLM_USAGE_IMPORT_BILLS=1` 或 `settings.json` 里 `"import_bills": true`；任意版本可用 `LLM_USAGE_USTC_DB` 指向已有库（随 `--source both` 导入）。
- `--source both` 在本机采集之外请求 USTC 网关账单与 `/key/info` 额度。沿用现有监测器的 `USTC_API_KEY` / DSH 凭证配置。本应用在线账单存放在自己的 `usage.db`。
- 数据目录的 `settings.json` 可固定采集模式，例如 `{"source": "local", "import_bills": false}`；命令行 `--source` 优先。要求在线账单但缺凭证时，只回退本机模式并记一条 WARNING，不会启动失败。
- 应用数据默认存放在 `%LOCALAPPDATA%\LLMUsageDashboard`；该目录不可写（只读配置、受限账户、便携介质）时自动改用程序旁的 `data\`，启动日志会写明实际目录。可用 `LLM_USAGE_DATA_DIR` 指定。源码版在应用目录尚无派生库时，以 SQLite backup 从旧源码目录迁移 `integrated.db`，旧文件保留。
- DSH 和 Codex 文件位置可分别用 `USTC_TOKEN_DSH_ROOT` 和 `LLM_USAGE_CODEX_HOME` 覆盖。价格表使用同目录或包内的 `prices.json`，可用 `USTC_TOKEN_PRICES` 覆盖。

## 置顶悬浮窗

启动后默认只显示置顶浮窗，不开浏览器。网页从浮窗的「看板 ↗」按钮或右键菜单「打开网页看板」进入。浮窗把 USTC 和 Codex 上下排成两块：每块先给速率（与徽标同口径：近 5 分钟加权 tok/s，USTC 并排跟一个 `→总速度`，空闲时退回最后一次的速度），再一排铺开近 5 分钟、近 1 小时、今日 token 数；USTC 那格是今日金额、来源（账单 / 本机计算 / 本机 · 停更）写在标题右侧，Codex 那格是剩余额度。标题栏的「全部 / USTC / Codex」是选项栏，选单个服务商时只留那一块，四列数字仍铺满整个浮窗。选择写进 `widget.json`，下次启动沿用。拖动标题栏可定位，窗口记住位置。从网页的「悬浮窗」按钮可唤回已隐藏的浮窗。右键可重置位置或退出程序。要浏览器随启动一起打开用 `--open`；只开网页不要浮窗用 `--no-widget`；浮窗不可用时自动改为打开网页。

## 统计口径

网关账单覆盖同一把 key 在所有机器和客户端的请求。账单不可用时，页面标注 USTC 本机用量和计算金额。

DSH 的 `prompt = inputTokens + cacheReadTokens + cacheWriteTokens`，网关单价为 2 / 0.2 / 2 元每百万 tokens，分别对应未缓存输入、缓存读写和输出。本机金额按价格表计算，缺失或无效时报出提示并按同一内置单价计算。Codex 金额始终为 `null`；输出速度按轮次推算（`codex_speed` 表），卡片、浮窗、图表用的是同一份数据，没有轮次结束时才显示 `—`。其它网关的本机记录保留在 `other-gw`，与 USTC 对账隔离。

输出速度的主口径是近 5 分钟加权速度（`Σcompletion / Σ(t2−t1)`，只算有生成时点的请求），DSH 徽标、浮窗、网页卡片的「输出速度」共用同一个 `_current_speed()`，数字必须一致。徽标和浮窗还会在这个数右边并排显示**并发叠加的总速度**（`tps_total`：`Σcompletion ÷ 并集生成秒`，多路会话时间重叠只算一遍；没有并发、总速度≈单个时不显示箭头）。优先用本机日志（实时、只含本机），本机日志在这个窗口没有数据才退回账单窗口，以免把别的机器的流量算成本机速度。近 5 分钟完全没有输出时，退回最后一个活跃 5 分钟窗口的速度（`last`），界面上标注「最后速度，N 分钟前」，不会只剩一个 `—`。

在线模式用最近成功同步时间判断账单新鲜度。只读接入已有账单时以最新请求时间作为代理指标。超过 15 分钟时，首页 USTC 卡、趋势和模型表切到本机用量。默认的本机账本模式（`local`）不读网关账单、不导入旧库，全程用本机口径，不会进这个「账单停更」判断。USTC 额度来自在线模式的 `/key/info`（和账单接口 `/spend/logs/v2` 是两条路：账单被拒时额度照样刷新）。Codex 额度优先**在线实时读取**：用本机 Codex 自己的登录凭据（`~/.codex/auth.json` 的 access_token）请求 `GET https://chatgpt.com/backend-api/codex/usage`，每 60 秒一次，卡片上写「实时 HH:MM」；凭据缺失、过期或网络失败时退回本机 `event_msg / token_count` 的 `rate_limits` 快照（写「记录 HH:MM」），超过 30 分钟没刷新成功就不再拿实时数据覆盖。设 `LLM_USAGE_CODEX_LIVE=0` 可完全关掉联网读取，只用日志快照。窗口按接口返回的 `limit_window_seconds` 换算，显示实际存在的窗口，到期后隐藏。

## 网页看板

- **服务商卡片**：今日用量与金额、请求数、缓存命中率、近 1 小时用量、输出速度（近 5 分钟加权，空闲时退回最后速度）。
- **近期用量与速度**：`细度` 可选 30 秒 / 1 分钟 / 5 分钟 / 15 分钟 / 30 分钟 / 1 小时。同一张图里，柱＝该格的 token（左轴，USTC / Codex 并排），折线＝该格的加权 tok/s（右轴，USTC 蓝实线、Codex 绿虚线）。最多 60 格（细度 30 分钟时正好铺满 24 小时，5 分钟时约 5 小时，这就是唯一的一张趋势图，原来的「24 小时趋势」柱图已删除）；窗口回到「上次活动」，**连空 12 格（＝ 1/5 图宽）以上就压成一个断点格**，格子里写 `16h15m` 这样的空档时长，折线在断点处断开。上面四个瓦片给出近 5 分钟、近 15 分钟、近 1 小时、今日的速度和用量（token / 次数）。悬停任一格，明细卡片**贴着鼠标浮出**（右下方 16px，靠边会自动翻到另一侧），内容是该格的区间、两家的 token / 次数 / tok/s，断点格则写空档起止与时长；图表下面只留一行固定摘要，不再把明细压在坐标轴底下。
- **每日用量**：按北京时间切日、近 14 天，柱顶不再标数字（数值看合计行与悬停明细），USTC / Codex 各一根。
- **每日平均 tok/s 与首 token**：双轴折线（左轴 tok/s、右轴首 token 秒），虚线是 14 天均值。两张每日图共用同一列宽与同一套左右留白，悬停任意一张都会同时高亮当天，并给出 token / tok/s / 首 token / 次数 / 费用。
- **模型明细**与**可用额度**沿用原有排序和来源标注。

细度和天数可放进链接分享：`?step=30|60|300|900|1800|3600`，`?days=7…60`；细度选择同时记在 localStorage。

## API

`GET /api/overview?hours=24&step=300&days=14` 保留 `generated_at`、`hours`、`billing_age_min`、`providers`、`models`、`series`、`reconcile`、`unbilled`、`coverage` 和 `limits`。四类 provider 照旧使用 `ustc`、`ustc-log`、`codex`、`other-gw`。兼容字段 `series[].ustc` 继续表示账单，`models` 继续返回各源合计排名。

新增 `series[].ustc_local`、`display_models`、`billing_seen`、`billing_freshness_basis` 和 `collection`。页面依此选择一致的展示口径。无账单时 `billing_age_min` 保留原有的哨兵值，`billing_seen=false`。`limits` 的记录字段保留，按 `provider` 区分 USTC 额度与 Codex 额度（`source` 为 `live` 表示在线实时读取、`local` 表示本机账本算的 USTC 3h/12h、`log` 表示 Codex 本机日志快照；`plan` 是 Codex 套餐名）。`local_only` 表示当前是纯本机账本模式（没有用网关账单）。本机模式的 USTC 额度条：窗口按北京时间 0 点对齐，`used_percent = 窗口内本机金额 ÷ 预算上限`，默认 30 / 70 元，可用 `LLM_USAGE_USTC_BUDGETS="3h=30,12h=70"` 覆盖。`codex_quota` 说明本次用的哪一路（`source` / `at` / `error` / `miss`）。历史统计字段继续供已有 API 调用方使用。

`step`（1–86400 秒）决定 `short` 的格宽，`days`（1–400）决定 `daily` 的条数，两者超出范围或非数字返回 HTTP 400。`short` 形如 `{step,buckets,cells,gap_cells,gap_s,start,end,series[]}`：`buckets` 是格子数（≤ 60，折叠后可能更少），`gap_cells=12` 即 1/5 图宽，`gap_s` 是这个阈值对应的秒数。每个正常格子是 `{t,label,ustc,ustc_local,codex}`，每家带 `{total,n,tps}`；`tps` 是该格自己的加权速度（USTC 用 `t2−t1`，Codex 用上面那套轮次推算，没有就是 `null`）。断点格是 `{brk:true,gap_label,gap_s,from_label,to_label,t,label}`，三家用量恒为 0。`daily` 是 `{date,label,n,total,spend,tps,ttft_ms,ustc{total,n},codex{total,n}}` 的数组，`tps` 是当天 USTC 的加权速度、`ttft_ms` 是当天首 token 均值。`providers.X` 另加 `m15`。非法 `hours` 同样返回 400，存储暂时不可用时返回 503。

## Codex 速度（按轮次推算）

Codex 的 rollout 不写单次请求的起止时间，只写：每轮 `task_complete` 的 `duration_ms`、`time_to_first_token_ms`、`started_at` / `completed_at`，每次模型调用一条 `token_usage_record`（带该轮累计 `output_tokens`），以及工具项的 `duration`。所以整轮生成时间 = `duration_ms − 首 token − 工具耗时 − (调用次数−1)×首 token/2`（后续调用的 prefill 按首 token 的一半估），速度 = 整轮输出 token ÷ 生成时间，按轮次结束时刻落进 `codex_speed` 表。

校验口径：无工具调用的轮次（分母只有 `duration_ms − 首 token`，最干净）实测 45.6 / 51.2 / 51.2 / 49.2 tok/s，有工具轮次中位 46 tok/s，两者一致，所以这个推算可用。它衡量的是生成速度、不含工具等待，但每次调用的 prefill 只能估，**比网关口径粗**：因此只用来画图和 Codex 卡片的「输出速度」（轮次结束才更新，空闲时退回最后一轮的速度），不写进 USTC 的账单口径；某一格没有轮次结束就不画点，整张图一个点都没有就整条 Codex 线不出现。

## 打开看板只留一个窗口

`POST /api/dashboard/open`、浮窗的「看板 ↗」、`--open` 都走同一个 `dashboard_open()`：

- 已经有一个标题带 `LLM 用量看板` 的浏览器窗口 → 恢复/最大化并抢到前台，**不再新开标签页**（返回 `action=focused`）。Chrome/Edge 的窗口标题跟着活动标签走，用户切到别的标签后标题里就没有看板字样了，所以抬过一次就把那个窗口句柄记下来。
- 记住的句柄只在**页面还在**时才认：看板页每 10 秒打一次 `GET /api/dashboard/alive`，关标签页时还会 `sendBeacon` 一发 `POST /api/dashboard/closed`；超过 120 秒没有心跳就当页面已经关了，这时点「看板 ↗」会真的打开页面（`action=opened`），而不是去抬一个里面没有看板的浏览器窗口。
- 2.5 秒内连点（双击、脚本重试）→ 只把现有浏览器窗口抬起来（`action=browser`）。
- 都没有 → 才用默认浏览器打开（`action=opened`），随后在后台等窗口出现再抬前台。

## DSH 右上角徽标（插件）

聊天窗口右上角的 `⚡ 52.4→85.2 tok/s · 5m 1.2M`（单个对话 → 并发叠加总速度）来自 `plugin/` 这个 DSH 插件。它和看板是两件事：**看板（exe + 网页）不产生任何 DSH 界面元素**，徽标必须靠插件注入。

```powershell
powershell -ExecutionPolicy Bypass -File .\install-plugin.ps1              # 装进 desktop profile
powershell -ExecutionPolicy Bypass -File .\install-plugin.ps1 -Profile debug
powershell -ExecutionPolicy Bypass -File .\install-plugin.ps1 -Uninstall   # 卸载
```

脚本把 `plugin/` 复制到 `<profile>\local-plugins\dsh-plugin-ustc-token`，再用 DSH 自带的 `dsh plugin --profile desktop add file:./local-plugins/dsh-plugin-ustc-token` 把它登记成 profile 依赖并安装，最后补上 `cordis.patch.yml` 的 `insert:` 条目。**别把手抄目录直接放进 `node_modules`**：没写进 profile `package.json` 的包，会在下一次装/卸别的插件（`pnpm install`）时被挪到 `node_modules\.ignored`，徽标随之掉线（2026-12-24 装 `dshmarket` / `dsh-agent-compare` 时两个本地插件就这样同时掉过）。改完插件重跑一次 `install-plugin.ps1` 即可：profile 会热加载，路由 `/ustc-token/summary` 先恢复，徽标没重绘就按一次 Ctrl+R，一般不用重启 DSH。

插件本身只做三件事：

- 服务端 `lib/index.js`：在 DSH 同源路由上提供 `/ustc-token/summary`（代理到 `127.0.0.1:8795/api/summary`）、`/ustc-token/widget/open`、`/ustc-token/dashboard/open`、`/ustc-token/status`。端口默认 8795，可用 `USTC_MONITOR_PORT` 覆盖；**上游没起来时会自己拉起看板程序**（按 `USTC_DASHBOARD_EXE` → `%LOCALAPPDATA%\LLMUsageDashboard\app-path.txt` → `%LOCALAPPDATA%\Programs\LLMUsageDashboard\LLMUsageDashboard.exe` 解析，`--no-open` 启动，15 秒冷却）。
- 浏览器端 `lib/client.js`：每 5 秒取一次 summary 画徽标；点徽标唤起浮窗，右键/Shift 点打开看板。代理不通时回退直连 `127.0.0.1:8795`。
- 下面的 HTTP 接口就是给它的契约，也是给旧调用方保留的兼容层。

- `GET /api/summary` 返回旧徽标契约 `h1{total,req,tps}`、`m5{total,req,tps,tps_total,idle_s,start_local,end_local,last_call_local}`、`day{total,req,spend}`、`ttft_ms`、`budgets[]`，另加 `last{tps,req,age_s,at_local}`。近 5 分钟、近 1 小时与速度取本机日志（实时），金额优先取账单真值，账单停更超过 15 分钟时按单价表计算；`budgets` 现为空数组。
- 空闲时不再只剩「— tok/s」：近 5 分钟没有输出时，徽标退回 `last.tps`（最后一个有输出的 5 分钟窗口的速度，账单和本机日志里挑更近的那份），悬停显示「最后速度，N 分钟前」，右侧仍是「Nm 前」。浮窗的速率同理。无任何计时记录（如 Codex 不写生成时点）才显示 `—`。
- `POST /api/widget/open` 唤回置顶浮窗，`POST /api/dashboard/open` 在默认浏览器打开看板。两者只接受本机 `Host`；不带 `Origin` 的请求视为本机插件服务端转发，带 `Origin` 时只放行 `127.0.0.1` / `localhost`。

## 构建和测试

在 `integ` 中运行以下命令。构建需 Windows Python 3.13 x64，运行便携版需 Windows x64 和本机浏览器。

```powershell
python -B tests\test_dashboard.py
node tests\test-ui.mjs "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" tests\shots
node tests\hover-live.mjs "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" tests\shots
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1 -OutputDir .\release
```

`test_dashboard.py` 是单元测试，`test-ui.mjs` 起一个假数据的本地服务、用无头 Edge 走完加载/账单/降级/失败/空态/排序/近期柱+线/空档折叠/每日双轴/细度切换/三档宽度，并断言悬停提示框贴着鼠标、换格会跟着走、断点格写空档时长。`hover-live.mjs` 对着**正在跑的服务**（默认 `http://127.0.0.1:8795/`）用真 Edge 悬停四张图，确认线上数据和真实事件下浮层位置同样贴着鼠标。两者都可以传第二个参数指定截图目录。

成功时测试输出 `OK`，构建生成 `LLMUsageDashboard-<version>-win-x64.zip`（版本号取自 `packaging/version.txt`）并打印 SHA256。锁定依赖已安装的构建环境可传入 `-BuildEnv <venv> -Offline`。`build.ps1` 必须保持纯 ASCII：Windows PowerShell 5.1 会把无 BOM 的 `.ps1` 按 ANSI 解码，中文注释会直接导致解析失败。

### 验收发布包（模拟一台没配置过的电脑）

```powershell
powershell -ExecutionPolicy Bypass -File tests\fresh-pc.ps1
# 换成 GitHub 上的地址（真正验证「别人下载下来能不能用」）
powershell -ExecutionPolicy Bypass -File tests\fresh-pc.ps1 -Remote https://github.com/<user>/<repo>.git
```

脚本会：克隆仓库 → 取 `release/` 里最新的 zip → 解压到临时目录 → 把 `LOCALAPPDATA`、`LLM_USAGE_CODEX_HOME`、`LLM_USAGE_USTC_DB`、`USTC_TOKEN_DSH_ROOT` 全部指到空的临时目录（等于一台没有 Python、没有 Codex 日志、没有网关库、也没有旧数据的新机器）→ 启动 exe → 检查 `/healthz`、`/api/summary`、`/api/overview`、三个静态资源、数据目录是否建出来、日志有没有 `ERROR`/`Traceback`，最后关掉实例。

配合 `tests/fresh-ui.mjs` 还能在同样环境里跑无头 Edge，确认页面没有 JS 异常、24 小时趋势卡片确实不存在、图表与占位符正常：

```powershell
node tests\fresh-ui.mjs "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" tests\shots\fresh-empty.png http://127.0.0.1:8824/
```
