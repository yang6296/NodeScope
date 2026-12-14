import tkinter as tk
from datetime import datetime

from .terminal import ssh_command
from .theme import ACCENT, GREEN, INK, LINE, MUTED, RED, WHITE


def percent(value):
    return "未提供" if value is None else f"{value:.0f}%"


def gib(value):
    return f"{value / (1024 ** 3):.1f} GiB"


def disk_space(disk):
    if not disk:
        return "未提供"
    used = "—"
    if disk.used_bytes is not None:
        if disk.partial:
            # Round a lower bound down, even when the nearest tenth is higher.
            used = f"≥{(disk.used_bytes * 10 // 1024 ** 3) / 10:.1f}"
        else:
            used = f"{disk.used_bytes / 1024 ** 3:.1f}"
    return f"{used} / {gib(disk.total_bytes)}"


class Inspector(tk.Frame):
    def __init__(self, parent, theme, edit, delete, verify, copy, terminal):
        super().__init__(parent, bg=WHITE, highlightthickness=1, highlightbackground=LINE)
        u = theme.px
        self.u = u
        head = tk.Frame(self, bg=WHITE)
        head.pack(fill="x", padx=u(18), pady=(u(11), u(4)))
        theme.button(head, "删除", delete, "Danger").pack(side="right")
        theme.button(head, "编辑", edit).pack(side="right", padx=(u(6), u(7)))
        self.name = theme.label(head, size=19, fg=INK, bold=True)
        self.name.pack(anchor="w", fill="x")
        self.system = theme.label(head, size=12, fg=MUTED)
        self.system.pack(anchor="w", fill="x")
        self.connection = tk.Frame(self, bg=WHITE)
        self.connection.pack(fill="x", padx=u(18), pady=(u(2), u(6)))
        self.verify = theme.button(self.connection, "核对 SSH 指纹", verify)
        self.ssh = theme.label(self.connection, size=12)
        self.ssh.pack(side="left", fill="x", expand=True)
        self.ssh.bind("<Configure>", lambda e: self.ssh.configure(wraplength=max(1, e.width-2)))
        tk.Frame(self, bg=LINE, height=1).pack(fill="x")
        hardware = tk.Frame(self, bg=WHITE)
        hardware.pack(fill="x", padx=u(18), pady=u(9))
        self.metrics = []
        blocks = []
        for i, title in enumerate(("CPU", "GPU", "内存", "硬盘")):
            hardware.columnconfigure(i, weight=1, uniform="metric")
            block = tk.Frame(hardware, bg=WHITE)
            block.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else u(15), u(9)))
            blocks.append(block)
            top = tk.Frame(block, bg=WHITE)
            top.pack(fill="x")
            theme.label(top, title, 13, INK, bold=True).pack(side="left")
            reading = theme.label(top, size=13, fg=ACCENT)
            reading.pack(side="right")
            rail = tk.Frame(block, bg="#E4EBF0", height=u(4))
            rail.pack(fill="x", pady=(u(6), u(5)))
            fill = tk.Frame(rail, bg="#4D89B2")
            model = theme.label(block, size=12, fg=MUTED, justify="left", height=2, width=1)
            model.pack(fill="x", anchor="w")
            model.bind("<Configure>", lambda e, label=model: label.configure(wraplength=max(1, e.width-2)))
            self.metrics.append((reading, fill, model))
        columns = 4
        def layout_metrics(event):
            nonlocal columns
            count = 4 if event.width >= u(1000) else 2
            if count == columns:
                return
            columns = count
            for i in range(4):
                hardware.columnconfigure(i, weight=1 if i < count else 0,
                                         uniform="metric" if i < count else "")
            for i, block in enumerate(blocks):
                row, column = divmod(i, count)
                block.grid(row=row, column=column, padx=(0 if column == 0 else u(15), u(9)),
                           pady=(0 if row == 0 else u(12), 0))
        hardware.bind("<Configure>", layout_metrics)
        bar = tk.Frame(self, bg="#F5F8FA")
        bar.pack(fill="x", side="bottom")
        theme.button(bar, "打开终端", terminal, "Primary").pack(side="right", padx=(0, u(14)), pady=u(8))
        theme.button(bar, "复制命令", copy).pack(side="right", padx=u(7))
        theme.label(bar, "SSH", 12, MUTED, bold=True).pack(side="left", padx=(u(18), u(9)))
        self.cmd = tk.StringVar(self)
        tk.Entry(bar, textvariable=self.cmd, state="readonly", font=theme.font(14, family=theme.mono),
                 readonlybackground=bar.cget("bg"), fg=INK, bd=0, highlightthickness=0).pack(
                     side="left", fill="x", expand=True)

    def show(self, device, state):
        self.name.configure(text=device.name)
        self.cmd.set(ssh_command(device))
        result = state.probe
        m = result.metrics if result else None
        system = [m.board_model, m.os_name, m.hostname] if m else []
        self.system.configure(text="  ·  ".join(dict.fromkeys(x for x in system if x)) or device.host)
        needs_trust = result and result.status in {"untrusted", "host_key_changed"}
        if needs_trust:
            if not self.verify.winfo_manager():
                self.verify.pack(side="right", before=self.ssh, padx=(self.u(8), 0))
        else:
            self.verify.pack_forget()
        if not result:
            ssh_text, color = "正在通过 SSH 读取设备信息…", MUTED
        elif result.status == "ok":
            timestamp = datetime.fromtimestamp(state.probe_time).strftime("%H:%M:%S")
            ssh_text, color = f"SSH 采集成功，上次更新于 {timestamp}", GREEN
        else:
            ssh_text = result.message
            color = ACCENT if result.status == "untrusted" else RED
        self.ssh.configure(text=ssh_text, fg=color)
        cpu = m.cpu_model if m and m.cpu_model else ""
        if m and m.cpu_cores:
            cpu = f"{cpu} · {m.cpu_cores} 核" if cpu else f"{m.cpu_cores} 核"
        used, total = (m.memory_used_bytes, m.memory_total_bytes) if m else (None, None)
        memory = f"共 {gib(total)}" if total is not None else ""
        if used is not None and total is not None:
            memory = f"已用 {gib(used)} / 共 {gib(total)}"
        disk = m.disk if m else None
        disk_percent = None
        disk_description = ""
        if disk:
            scope = "已挂载用量 / 整盘容量"
            if disk.used_bytes is None:
                scope = "用量未知 / 整盘容量"
            elif disk.partial:
                scope = "部分用量 / 整盘容量"
            else:
                disk_percent = 100 * disk.used_bytes / disk.total_bytes
            disk_description = f"{disk.disk_count} 块盘 · {scope}\n{disk_space(disk)}"
        values = (
            (m.cpu_percent if m else None, cpu),
            (m.gpu_percent if m else None, m.gpu_model if m else None),
            (100 * used / total if total and used is not None else None, memory),
            (disk_percent, disk_description),
        )
        for (reading, fill, model), (value, description) in zip(self.metrics, values):
            reading.configure(text=percent(value) if m else "—")
            fill.place(x=0, y=0, relheight=1, relwidth=max(0, min(1, (value or 0) / 100)))
            model.configure(text=description or ("未提供" if m else "—"))

    def destroy(self):
        super().destroy()
        self.cmd = None
