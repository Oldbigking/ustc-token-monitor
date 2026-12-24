"""Native, always-on-top view of the dashboard's current provider summaries.

两个服务商上下排：每块先给速率（与 DSH 徽标同口径的近 5 分钟加权速度），
再一排铺开 5 分钟 / 1 小时 / 今日用量，末尾那格是 USTC 的今日金额或
Codex 的剩余额度，账单来源写在各自标题右侧。
"""
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
from queue import Empty, SimpleQueue
import threading
import tkinter as tk

PAPER = "#fffefa"
HEADER = "#eaf0e7"
INK = "#202724"
MUTED = "#515d55"
EDGE = "#b9c3b7"
RULE = "#e8ebe2"
BLUE = "#345ec3"
GREEN = "#16705a"
AMBER = "#744709"
RED = "#9e3938"
TZ = timezone(timedelta(hours=8))

# 每块的四列：前三个是量，第四个按服务商换成金额或额度
FIELDS = ("m5", "h1", "today", "extra")


def metric(value):
    """与徽标、旧浮窗一致的 M/k 记法，避免 1240 万这种读法。"""
    if value is None or not math.isfinite(value):
        return "—"
    if value >= 1e9:
        return f"{value / 1e9:.2f}B"
    if value >= 1e6:
        return f"{value / 1e6:.1f}M"
    if value >= 1e3:
        return f"{value / 1e3:.0f}k"
    return str(int(round(value)))


def quota_text(limits):
    items = []
    for item in limits:
        if item["provider"] != "codex" or item["bucket"] != "codex":
            continue
        mins = item["minutes"]
        if mins and mins % 1440 == 0:
            duration = f"{mins // 1440} 天"
        elif mins and mins % 60 == 0:
            duration = f"{mins // 60} 小时"
        else:
            duration = f"{mins} 分钟" if mins else "窗口"
        available = 100 - min(100, max(0, item["used_percent"]))
        items.append(f"{duration} {available:.0f}%")
    return "  ·  ".join(items)


def project(data):
    if not data["collection"]["ready"]:
        return None
    columns = {}
    for provider in ("ustc", "codex"):
        view = data["providers"][provider]
        today, hour = view["today"], view["hour1"]
        m5 = view.get("m5") or {}
        last = view.get("last") or {}
        # 与 DSH 徽标同一口径：近 5 分钟加权速度，空闲时退回最后一次的速度
        speed = m5.get("tps")
        total = m5.get("tps_total")
        if speed is None:
            speed = last.get("tps")
            total = last.get("tps_total")
        # 只有 USTC 显示「单个对话 → 并发叠加总速度」；没并发时总速度≈单个，就不显示箭头
        if provider != "ustc" or total is None or speed is None or total <= speed + 0.05:
            total = None
        columns[provider] = {
            "tps": f"{speed:.1f}" if speed is not None else "—",
            "tps_total": f"→{total:.1f}" if total is not None else "",
            "m5": metric(m5.get("total")),
            "h1": metric(hour["total"]),
            "today": metric(today["total"]),
            "extra": "—",
            "tag": "",
            "stale": False,
        }
    ustc = data["providers"]["ustc"]
    if ustc.get("estimated"):
        stale = bool(data.get("billing_seen"))
        columns["ustc"]["tag"] = "本机 · 停更" if stale else "本机计算"
        columns["ustc"]["stale"] = stale
    else:
        columns["ustc"]["tag"] = "账单"
    columns["ustc"]["extra"] = f"¥{ustc['today']['spend']:,.2f}" if ustc["today"]["spend"] is not None else "—"
    columns["codex"]["tag"] = "本机日志"
    columns["codex"]["extra"] = quota_text(data.get("limits", [])) or "—"
    warning = "采集异常" if data["collection"]["errors"] else ""
    clock = datetime.fromtimestamp(data["generated_at"], TZ).strftime("%H:%M:%S")
    return columns, warning, clock


class UsageWidget:
    def __init__(self, snapshot, open_dashboard, state_path, show_signal):
        self.snapshot = snapshot
        self.state_path = Path(state_path)
        self.show_signal = show_signal
        self.stop = threading.Event()
        self.visible = threading.Event()
        self.visible.set()
        self.results = SimpleQueue()
        self.root = tk.Tk()
        self.root.title("LLM 用量浮窗")
        self.root.configure(bg=EDGE)
        self.root.overrideredirect(True)
        self.root.wm_attributes("-topmost", True)
        self.root.bind("<Escape>", lambda _: self.hide())
        self.cells = {}
        self.cards = {}
        self.seps = {}
        self.filters = {}
        self.filter = "all"
        self.drag_start = None

        body = tk.Frame(self.root, bg=PAPER)
        body.pack(fill="both", expand=True, padx=1, pady=1)
        header = tk.Frame(body, bg=HEADER)
        header.pack(fill="x")
        title = self.label(header, "用量浮窗", size=10, fg="#284035", bg=HEADER, bold=True)
        title.pack(side="left", padx=(13, 8), pady=8)
        for widget in (header, title):
            widget.configure(cursor="fleur")
            widget.bind("<ButtonPress-1>", self.start_drag)
            widget.bind("<B1-Motion>", self.drag)
            widget.bind("<ButtonRelease-1>", self.save_position)

        # 选项栏：全部 / 只看 USTC / 只看 Codex
        for key, caption in (("all", "全部"), ("ustc", "USTC"), ("codex", "Codex")):
            button = self.chip(header, caption, lambda name=key: self.set_filter(name))
            button.pack(side="left", padx=(0, 3))
            self.filters[key] = button

        self.button(header, "隐藏", self.hide).pack(side="right", padx=(3, 8))
        self.button(header, "看板 ↗", open_dashboard).pack(side="right")

        self.board = tk.Frame(body, bg=PAPER)
        self.board.pack(fill="x")
        for provider, name, color, captions in (
            ("ustc", "USTC", BLUE, ("5 分钟", "1 小时", "今日", "今日金额")),
            ("codex", "Codex", GREEN, ("5 分钟", "1 小时", "今日", "剩余额度")),
        ):
            self.cards[provider], self.cells[provider] = self.provider_card(
                self.board, provider, name, color, captions)
            self.seps[provider] = tk.Frame(self.board, bg=RULE, height=1)

        self.footer_rule = tk.Frame(body, bg=RULE, height=1)
        self.footer_rule.pack(fill="x")
        footer = tk.Frame(body, bg=PAPER)
        footer.pack(fill="x", padx=13, pady=6)
        self.note = self.label(footer, "正在读取本机用量", size=8, fg=MUTED)
        self.note.pack(side="left")
        self.clock = self.label(footer, "", size=8, fg=MUTED, numeric=True)
        self.clock.pack(side="right")

        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(label="全部服务商", command=lambda: self.set_filter("all"))
        menu.add_command(label="只看 USTC", command=lambda: self.set_filter("ustc"))
        menu.add_command(label="只看 Codex", command=lambda: self.set_filter("codex"))
        menu.add_separator()
        menu.add_command(label="打开网页看板", command=open_dashboard)
        menu.add_command(label="隐藏浮窗", command=self.hide)
        menu.add_command(label="重置位置", command=self.reset_position)
        menu.add_separator()
        menu.add_command(label="退出应用", command=self.root.quit)
        self.root.bind("<Button-3>", lambda e: menu.tk_popup(e.x_root, e.y_root))
        self.root.update_idletasks()
        self.restore_position()
        self.set_filter(self.filter, persist=False)

    def set_filter(self, name, persist=True):
        """选项栏：all 两块上下排；单个服务商只留一块，横向撑满整个浮窗。"""
        if name not in ("all", "ustc", "codex"):
            name = "all"
        self.filter = name
        for key, button in self.filters.items():
            active = key == name
            button.configure(bg="#c9dcc7" if active else HEADER, fg=INK if active else MUTED)
        order = [prov for prov in ("ustc", "codex") if name in ("all", prov)]
        for provider in ("ustc", "codex"):
            self.cards[provider].pack_forget()
            self.seps[provider].pack_forget()
        for index, provider in enumerate(order):
            self.cards[provider].pack(fill="x")
            if index:   # 分隔线插在这块前面，必须等 card 已经 pack 过
                self.seps[provider].pack(fill="x", padx=13, before=self.cards[provider])
        self.root.update_idletasks()
        if persist:
            self.save_position()

    def provider_card(self, parent, provider, name, color, captions):
        """一块 = 一个服务商：标题 + 大号速率 + 铺满宽度的四列数字。"""
        card = tk.Frame(parent, bg=PAPER)
        head = tk.Frame(card, bg=PAPER)
        head.pack(fill="x", padx=13, pady=(9, 0))
        self.label(head, "●", size=8, fg=color).pack(side="left", padx=(0, 4))
        self.label(head, name, size=10, fg=color, bold=True).pack(side="left")
        cells = {"tag": self.label(head, "", size=8, fg=MUTED)}
        cells["tag"].pack(side="right")

        rate_row = tk.Frame(card, bg=PAPER)
        rate_row.pack(fill="x", padx=13, pady=(1, 2))
        cells["tps"] = self.label(rate_row, "—", size=17, numeric=True, bold=True)
        cells["tps"].pack(side="left")
        cells["tps_total"] = self.label(rate_row, "", size=11, fg=MUTED, numeric=True, bold=True)
        cells["tps_total"].pack(side="left", padx=(4, 0), pady=(6, 0))
        self.label(rate_row, " tok/s（5 分钟）", size=8, fg=MUTED).pack(side="left", pady=(7, 0))

        # 四列等分铺满，单看一个服务商时也是整窗宽度
        grid = tk.Frame(card, bg=PAPER)
        grid.pack(fill="x", padx=13, pady=(2, 9))
        for index, (key, caption) in enumerate(zip(FIELDS, captions)):
            grid.grid_columnconfigure(index, weight=1, uniform="cell")
            cell = tk.Frame(grid, bg=PAPER)
            cell.grid(row=0, column=index, sticky="ew")
            self.label(cell, caption, size=7, fg=MUTED).pack(anchor="w")
            cells[key] = self.label(cell, "—", size=10, numeric=True, bold=True)
            cells[key].pack(anchor="w")
        return card, cells

    @staticmethod
    def label(parent, text, *, size=9, fg=INK, bg=PAPER, numeric=False, bold=False):
        return tk.Label(parent, text=text, bg=bg, fg=fg, padx=0, pady=0,
                        font=("Consolas" if numeric else "Microsoft YaHei UI",
                              size, "bold" if bold else "normal"))

    @staticmethod
    def chip(parent, text, command):
        """选项栏上的小开关，选中态由 set_filter 改颜色。"""
        return tk.Button(parent, text=text, command=command, borderwidth=0,
                         bg=HEADER, fg=MUTED, activebackground="#d7e5d5",
                         activeforeground=INK, cursor="hand2", padx=6, pady=1,
                         font=("Microsoft YaHei UI", 8))

    @staticmethod
    def button(parent, text, command):
        return tk.Button(parent, text=text, command=command, borderwidth=0,
                         bg=HEADER, fg="#284035", activebackground="#dce8db",
                         activeforeground=INK, cursor="hand2", padx=5, pady=2,
                         font=("Microsoft YaHei UI", 8))

    def position(self, x, y):
        width = self.root.winfo_reqwidth()
        height = self.root.winfo_reqheight()
        max_x = max(0, self.root.winfo_screenwidth() - width)
        max_y = max(0, self.root.winfo_screenheight() - height - 40)
        x, y = min(max(0, x), max_x), min(max(0, y), max_y)
        self.root.geometry(f"+{x}+{y}")

    def restore_position(self):
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            # 先按上次的选择定好布局，再拿真实尺寸夹住位置，免得换布局后跑出屏幕
            self.set_filter(state.get("filter", "all"), persist=False)
            self.root.update_idletasks()
            self.position(int(state["x"]), int(state["y"]))
        except (OSError, ValueError, TypeError, KeyError):
            self.reset_position()

    def reset_position(self):
        self.position(self.root.winfo_screenwidth() - self.root.winfo_reqwidth() - 24, 32)
        self.root.update_idletasks()
        self.save_position()

    def save_position(self, _=None):
        self.drag_start = None
        try:
            state = {"x": self.root.winfo_x(), "y": self.root.winfo_y(), "filter": self.filter}
            self.state_path.write_text(json.dumps(state), encoding="utf-8")
        except OSError:
            pass

    def start_drag(self, event):
        self.drag_start = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def drag(self, event):
        if self.drag_start:
            self.position(event.x_root - self.drag_start[0], event.y_root - self.drag_start[1])

    def hide(self):
        self.visible.clear()
        self.root.withdraw()

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.visible.set()

    def poll(self):
        while not self.stop.is_set():
            if not self.visible.wait(0.25):
                continue
            try:
                self.results.put((True, project(self.snapshot())))
            except Exception:
                self.results.put((False, None))
            self.stop.wait(5)

    def apply(self, columns):
        for provider, fields in columns.items():
            cells = self.cells[provider]
            for key in FIELDS:
                value = fields[key]
                if cells[key].cget("text") != value:
                    cells[key].configure(text=value)
            if cells["tps"].cget("text") != fields["tps"]:
                cells["tps"].configure(text=fields["tps"])
            total_text = fields.get("tps_total", "")
            if cells["tps_total"].cget("text") != total_text:
                cells["tps_total"].configure(text=total_text)
            cells["tag"].configure(text=fields["tag"], fg=AMBER if fields["stale"] else MUTED)

    def tick(self):
        if self.show_signal.is_set():
            self.show_signal.clear()
            self.show()
        try:
            while True:
                ok, result = self.results.get_nowait()
                if not ok:
                    self.note.configure(text="暂时无法更新 · 保留上次读数", fg=RED)
                elif result:
                    columns, warning, clock = result
                    self.apply(columns)
                    self.note.configure(text=warning, fg=AMBER if warning else MUTED)
                    self.clock.configure(text=clock)
        except Empty:
            pass
        self.root.after(200, self.tick)

    def run(self):
        threading.Thread(target=self.poll, daemon=True).start()
        self.tick()
        try:
            self.root.mainloop()
        finally:
            self.stop.set()
            self.root.destroy()
