"""Smoke test with a real Tk window and synthetic provider data."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from floating import UsageWidget, metric, project


def main():
    ustc = {"total": 20000, "tps": 47.5, "spend": 1.25}
    codex = {"total": 20000, "tps": 62.5, "spend": None}
    data = {"providers": {
        "ustc": {"today": ustc, "hour1": ustc, "m5": {"total": 123456, "tps": 52.3},
                 "estimated": True},
        "codex": {"today": codex, "hour1": codex, "m5": {"total": 8000, "tps": 62.5}},
    }, "generated_at": time.time(), "collection": {"ready": True, "errors": {}},
        "limits": [{"provider": "codex", "bucket": "codex", "minutes": 10080, "used_percent": 38}]}
    assert metric(123456) == "123k" and metric(None) == "—"

    columns, warning, clock = project(data)
    # 速率取 m5.tps（与徽标同窗口），不是 hour1.tps
    assert columns["ustc"]["tps"] == "52.3"
    assert (columns["ustc"]["m5"], columns["ustc"]["h1"], columns["ustc"]["today"]) == ("123k", "20k", "20k")
    assert columns["ustc"]["extra"] == "¥1.25" and columns["ustc"]["tag"] == "本机计算"
    assert columns["codex"]["tps"] == "62.5" and columns["codex"]["extra"] == "7 天 62%"
    assert columns["codex"]["tag"] == "本机日志"
    assert warning == "" and len(clock) == 8

    # 空闲超过 1 小时：5 分钟窗口没有输出，速率退回最后的速度，而不是「—」
    idle = {**data, "providers": {
        "ustc": {**data["providers"]["ustc"], "m5": {"total": 0},
                 "last": {"tps": 88.8, "age_s": 1800}},
        "codex": {**data["providers"]["codex"], "m5": {"total": 0}, "last": None},
    }, "limits": []}
    idle_columns = project(idle)[0]
    assert idle_columns["ustc"]["tps"] == "88.8"
    assert idle_columns["codex"]["tps"] == "—"          # 没有计时记录才留 —
    assert idle_columns["codex"]["extra"] == "—"        # 额度没了就空着

    with tempfile.TemporaryDirectory() as temp:
        state = Path(temp) / "widget.json"
        state.write_text('{"x":80,"y":95}', encoding="utf-8")
        signal = threading.Event()
        widget = UsageWidget(lambda: data, lambda: None, state, signal)
        try:
            widget.root.update()
            assert (widget.root.winfo_x(), widget.root.winfo_y()) == (80, 95)
            widget.results.put((True, project(data)))
            widget.tick()
            widget.root.update()
            assert widget.root.wm_attributes("-topmost")
            # 全部：上下两块，左边缘对齐；数字铺满宽度
            assert widget.cards["ustc"].winfo_ismapped() and widget.cards["codex"].winfo_ismapped()
            assert widget.cards["ustc"].winfo_rooty() < widget.cards["codex"].winfo_rooty()
            assert widget.cards["ustc"].winfo_rootx() == widget.cards["codex"].winfo_rootx()
            assert widget.seps["codex"].winfo_ismapped()
            assert not widget.seps["ustc"].winfo_ismapped()
            assert widget.cells["ustc"]["tps"].cget("text") == "52.3"
            assert widget.cells["ustc"]["m5"].cget("text") == "123k"
            assert widget.cells["ustc"]["extra"].cget("text") == "¥1.25"
            assert widget.cells["codex"]["extra"].cget("text") == "7 天 62%"
            assert widget.cells["ustc"]["tag"].cget("text") == "本机计算"
            # 只看 USTC：另一块收掉，这一块撑满整个浮窗
            widget.set_filter("ustc")
            widget.root.update()
            assert widget.filter == "ustc"
            assert widget.cards["ustc"].winfo_ismapped()
            assert not widget.cards["codex"].winfo_ismapped()
            assert not widget.seps["codex"].winfo_ismapped()
            assert widget.cards["ustc"].winfo_width() >= widget.root.winfo_width() - 40
            # 只看 Codex：额度那格跟着这块走
            widget.set_filter("codex")
            widget.root.update()
            assert widget.cards["codex"].winfo_ismapped()
            assert not widget.cards["ustc"].winfo_ismapped()
            assert widget.cells["codex"]["extra"].cget("text") == "7 天 62%"
            assert widget.cards["codex"].winfo_width() >= widget.root.winfo_width() - 40
            # 回到全部
            widget.set_filter("all")
            widget.root.update()
            assert widget.cards["ustc"].winfo_ismapped() and widget.cards["codex"].winfo_ismapped()
            assert widget.seps["codex"].winfo_ismapped()
            # 选择写进 widget.json，下次启动沿用
            widget.set_filter("ustc")
            saved = json.loads(state.read_text(encoding="utf-8"))
            assert saved["filter"] == "ustc"
            widget.set_filter("all")
            widget.hide()
            widget.root.update()
            assert not widget.root.winfo_viewable()
            signal.set()
            widget.tick()
            widget.root.update()
            assert widget.root.winfo_viewable()
            assert not signal.is_set()
        finally:
            widget.root.destroy()
    print("PASS 上下两块、账单/额度归位、单选铺满宽度、速率同口径、位置记忆、隐藏唤回")


if __name__ == "__main__":
    main()
