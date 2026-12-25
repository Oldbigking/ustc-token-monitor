# 变更记录

## 未发布

- `install-plugin.ps1`：徽标插件改走 DSH profile 依赖安装——源码复制到 `<profile>\local-plugins\dsh-plugin-ustc-token`，用 `dsh plugin --profile desktop add file:./local-plugins/dsh-plugin-ustc-token` 登记并安装，不再往 `node_modules` 手抄。原来那种手抄包没写进 profile `package.json`，下一次装/卸别的插件时会被 pnpm 挪到 `node_modules\.ignored`：2026-12-24 装 `dshmarket` / `dsh-agent-compare` 时，`dsh-plugin-ustc-token` 与 `dsh-plugin-persistent` 同时掉线就是这个原因，不是插件崩溃。`-Uninstall` 也改成走 `dsh plugin remove`，并清掉 local-plugins 副本。
- README 的「DSH 右上角徽标（插件）」一节同步说明这种装法及为什么不能手抄 `node_modules`。
- 修 `install-plugin.ps1` 写 `cordis.patch.yml` 的方式：旧逻辑把整个 `- insert:` 块删掉再重建，同一 `insert:` 列表里其他插件（例如 `persistent-mode`）的条目会被一起删掉；现在只增删 `ustc-token-badge` 自己那一条，共用 `insert:` 列表时互不影响。2026-12-25 已恢复被误删的 `persistent-mode` 条目（`defaultHours: 24`、`defaultMaxContinuations: 128`），常驻插件重新加载。

## 1.1.18

- 采集模式分清楚：`--source local`（默认）现在是**纯本机账本**——只采集 DSH / Codex 本机日志，不联网、不读凭证、不再导入已有 `usage.db` 账单；金额、3h / 12h 额度条都按本机 DSH 日志 × 单价表算。本机模式下不再出现「采集异常」「账单停更 / 本机 · 停更」：状态写「本机计算」，来源写「仅本机账本 · 金额按单价表计算，不读网关账单」，`/api/overview` 新增 `local_only`。
- 3h / 12h 额度条（本机模式）：窗口按北京时间 0 点对齐（3h：00–03、03–06…；12h：00–12、12–24），`used_percent = 窗口内本机金额 ÷ 预算上限`，`resets_at` 为窗口结束，`source: "local"`，卡片写「本机 HH:MM」。默认上限 30 / 70 元（与网关 `/key/info` 的 `budget_limits` 一致），可用 `LLM_USAGE_USTC_BUDGETS="3h=30,12h=70"` 覆盖。
- 本机模式想保留旧的账单导入：设 `LLM_USAGE_IMPORT_BILLS=1` 或 `settings.json` 的 `"import_bills": true`，行为回到「本机日志 + 只读导入账单」。

## 1.1.17

- 修 Codex 的 tok/s 只有图表有、卡片/浮窗/徽标一直是「—」：`overview` 的 `providers.codex.{m5,m15,hour1,today,window}.tps` 和 `providers.codex.last` 现在都取按轮次推算的 `codex_speed` 表（Σ 输出 token ÷ Σ 生成秒），和图上那条虚线同一口径；空闲时退回最后一轮的速度。
- 没有轮次结束时仍是 `null`（不伪造速度）；Codex 卡片的「输出速度」悬停说明改成「按轮次推算（轮次结束时更新）」。
- DSH 徽标和浮窗对 USTC 并排显示「单个对话 → 并发叠加总速度」：新增 `tps_total`（`Σ输出 ÷ 并集生成秒`，多路会话重叠的时间只算一遍，`/api/summary` 的 `m5`、`last` 和 `/api/overview` 的 `providers.ustc.m5`、`last` 都带）。没有并发时总速度≈单个，不显示箭头。实测近 5 分钟 50.9 → 85.2 tok/s（并发约 1.7 倍）。

## 1.1.16

- 采集异常不再只说「拉取失败，请检查网络、密钥或数据目录」，而是把平台返回的原因写出来，例如 `USTC 在线采集 · 平台返回 403（Key 无权调用这个接口）`。网关可能只放行 `['llm_api_routes', '/key/info']` 而拒绝 `/spend/logs/v2`，这种情况下账单会停更，看板自动切到本机日志口径。
- `/key/info` 的额度刷新与账单拉取解耦：账单接口失败时额度（3h / 12h 预算）照样更新，「可用额度」里的 USTC 那一排不再跟着消失（之前失败会把 LIMITS 清空）。
- 额度有效期窗口从 180 秒放宽到 300 秒，避免一次刷新慢一点就整排消失。

## 1.1.15

- Codex 剩余额度改为**在线实时读取**：用本机 Codex 的登录凭据请求 `https://chatgpt.com/backend-api/codex/usage`，每 60 秒一次，卡片显示「Codex · 7 天 · Pro Max · 剩余 xx% · 重置 … · 实时 HH:MM」。之前只看本机日志快照，Codex 不跑就一直停在旧读数（实测日志停在 39%、接口实际是 65%）。
- 在线读取不可用时自动退回日志快照（失败 30 分钟后不再用实时数据覆盖），卡片写「记录 HH:MM」；`LLM_USAGE_CODEX_LIVE=0` 可完全关掉联网。
- `/api/overview` 的 `limits[]` 新增 `source`、`plan` 字段，另加 `codex_quota{source,at,error,miss}` 说明本次数据来源。
- 采集循环的异常不再让整条线程退出（之前 `loop` 里任何一次抛错都会静默停掉该路采集）。

## 1.1.14

- 空档折叠阈值从 1/4 图宽改成 1/5：60 格里连空 12 格（含）就折成一个断点格（原来 15 格），细度 1 分钟时约 12 分钟、5 分钟时约 1 小时。网页副标题、README 和接口说明里的 `gap_cells` 同步改成 12。
- 修 DSH 右上角徽标：读的字段是 `data.m5a`（接口里没有这个字段），导致一直是「– tok/s · 无数据」；改成 `data.m5`。另外近 5 分钟没有输出时退回「最后一次有输出的速度」并加 `~` 前缀（悬停写明「最后速度 N 分钟前的那次输出」），不再只剩一个破折号。

## 1.1.13

- 每日用量图：柱顶不再画「2.1 亿」这类当日总量；数值看该面板的合计行（近 14 天合计 / 日均）和悬停明细。

## 1.1.12

- 仓库自包含：把应用真正依赖的 `sources/dsh_log.py`（本机 DSH 日志解析与计价）、`prices.json`（价格表）、`monitor.py`（在线账单采集，仅 `--source both` 用）和 `LICENSE` 收进项目根目录，不再依赖相邻的旧监测器目录；`integrated.py` 的内置布局与 `LLMUsageDashboard.spec` 同步改为本地优先（旧目录仍可用作回退）。
- 清掉旧监测器的遗留：`widget.py`、`start.bat`、`start-widget.vbs`、旧看板 `web/_selftest.html` 不再保留。
- `plugin/`（DSH 聊天窗口右上角的 tok/s 徽标）保留并收进仓库：服务端默认端口改为 8795，上游没起来时会自己拉起看板程序；`install-plugin.ps1` 可一键装/卸。
- 仓库只保留当前使用的代码与一个发布包（`release/` 里只有最新版本）。

## 1.1.11

- 删除「24 小时趋势」柱图，趋势统一由「近期用量与速度」承担（柱＝用量、折线＝速度、空档超过 1/4 图宽折叠、悬停浮层贴鼠标）。
- Codex 速度按轮次推算，只画在近期图里（虚线），拿不到就不画。

## 1.1.10

- 看板心跳：页面每 10 秒打一次 `alive`，关页 `sendBeacon` 通知；超过 120 秒没心跳就当作页面已关，点「看板 ↗」会真的打开页面，而不是抬一个空的浏览器窗口。
- 悬停明细改为贴着鼠标的浮层，靠边自动翻向另一侧。

## 1.1.9

- 近期图合并用量与速度（同一张图、双轴），空档超过 1/4 图宽压成断点格并标注时长。
