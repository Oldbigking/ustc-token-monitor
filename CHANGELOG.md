# 变更记录

## 1.1.12

- 仓库自包含：把应用真正依赖的 `sources/dsh_log.py`（本机 DSH 日志解析与计价）、`prices.json`（价格表）、`monitor.py`（在线账单采集，仅 `--source both` 用）和 `LICENSE` 收进项目根目录，不再依赖相邻的旧监测器目录；`integrated.py` 的内置布局与 `LLMUsageDashboard.spec` 同步改为本地优先（旧目录仍可用作回退）。
- 完全弃用旧的 DSH 聊天插件：仓库里删除 `plugin/`、`install-plugin.ps1`、`start.bat`、`start-widget.vbs`、`widget.py` 和旧看板 `web/_selftest.html`；各 DSH profile 里的 `dsh-plugin-ustc-token` 安装副本也已移除。
- 仓库只保留当前使用的代码与一个发布包（`release/` 里只有最新版本）。

## 1.1.11

- 删除「24 小时趋势」柱图，趋势统一由「近期用量与速度」承担（柱＝用量、折线＝速度、空档超过 1/4 图宽折叠、悬停浮层贴鼠标）。
- Codex 速度按轮次推算，只画在近期图里（虚线），拿不到就不画。

## 1.1.10

- 看板心跳：页面每 10 秒打一次 `alive`，关页 `sendBeacon` 通知；超过 120 秒没心跳就当作页面已关，点「看板 ↗」会真的打开页面，而不是抬一个空的浏览器窗口。
- 悬停明细改为贴着鼠标的浮层，靠边自动翻向另一侧。

## 1.1.9

- 近期图合并用量与速度（同一张图、双轴），空档超过 1/4 图宽压成断点格并标注时长。
