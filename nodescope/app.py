import queue
import threading
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

from .dialogs import DeviceDialog
from .inspector import Inspector, gib, percent
from .polling import Polling
from .row_buttons import PasswordButtons
from .storage import CredentialCleanupError, Store
from .terminal import open_terminal, ssh_command
from .theme import BG, GREEN, GREY, INK, LINE, MUTED, RED, WHITE, Theme


class Dashboard:
    def __init__(self, root, store=None):
        self.root = root
        self.store = store if store is not None else Store()
        self.polling = Polling(self.store)
        self.theme = Theme(root)
        self.events = queue.SimpleQueue()
        self.storage_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="devices")
        self.ready = False
        self.store_busy = False
        self.awaiting_prompt = None
        self.note_timer = None
        self.last_update = None
        self._deferred_rows = set()
        self._detail_key = None
        t, u = self.theme, self.theme.px
        root.title("NodeScope | 局域网设备")
        root.configure(bg=BG)
        width = min(u(1240), root.winfo_screenwidth() - u(24))
        height = min(u(740), root.winfo_screenheight() - u(85))
        root.geometry(f"{width}x{height}")
        root.minsize(min(width, u(760)), min(height, u(580)))
        icon = Path(__file__).resolve().parent.parent / "assets" / "nodescope.png"
        if icon.exists():
            self.icon = tk.PhotoImage(file=str(icon))
            root.iconphoto(True, self.icon)
        self.dots = {True: t.dot(root, GREEN), False: t.dot(root, RED), None: t.dot(root, GREY)}
        self._header()
        self._footer()

        body = tk.Frame(root, bg=BG, padx=u(23), pady=u(14))
        body.pack(fill="both", expand=True)
        toolbar = tk.Frame(body, bg=BG)
        toolbar.pack(fill="x", pady=(0, u(11)))
        t.label(toolbar, "设备列表", 22, INK, bold=True).pack(side="left")
        self.count = t.label(toolbar, size=13, fg=MUTED)
        self.count.pack(side="left", padx=(u(10), 0), pady=(u(4), 0))
        t.button(toolbar, "＋ 添加设备", self.add, "Primary").pack(side="right")

        self.inspector = None
        self.panel = tk.Frame(body, bg=WHITE, highlightbackground=LINE, highlightthickness=1)
        self.panel.pack(fill="both", expand=True)
        self._table()
        self.empty = self._empty_state()
        self._render()
        root.bind("<F5>", lambda _: self.refresh(True))
        for key in ("<Control-n>", "<Command-n>" if root.tk.call("tk", "windowingsystem") == "aqua" else "<Control-N>"):
            root.bind(key, lambda _: self.add())
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._load()
        self._tick()
        self._drain()

    def _header(self):
        t, u = self.theme, self.theme.px
        head = tk.Frame(self.root, bg=INK, padx=u(24), pady=u(13))
        head.pack(fill="x")
        t.topology(head, compact=True).pack(side="left")
        brand = t.label(head, "NodeScope", 24, WHITE, bold=True)
        brand.configure(font=t.font(24, True, t.latin))
        brand.pack(side="left", padx=(u(7), u(17)))
        tk.Frame(head, bg="#4A667B", width=1, height=u(20)).pack(side="left")
        t.label(head, "局域网设备管理", 14, "#D2E3EF").pack(side="left", padx=u(15))
        t.button(head, "立即刷新", lambda: self.refresh(True), "Header").pack(side="right")
        t.label(head, "每 10 秒刷新", 12, "#CADEEC").pack(side="right", padx=u(13))

    def _footer(self):
        t, u = self.theme, self.theme.px
        footer = tk.Frame(self.root, bg="#E7EDF1", padx=u(23), pady=u(5))
        footer.pack(side="bottom", fill="x")
        self.note = t.label(footer, size=12, fg=MUTED)
        self.note.pack(side="right")
        self.counters = {}
        for state in (True, False, None):
            label = t.label(footer, size=12, fg=MUTED)
            label.configure(image=self.dots[state], compound="left")
            label.pack(side="left", padx=(0, u(14)))
            self.counters[state] = label

    def _table(self):
        u = self.theme.px
        cols = [
            ("#0", "Ping 状态", 90, 83), ("name", "设备名称", 148, 92),
            ("username", "用户名", 90, 70), ("host", "IP 地址", 160, 122),
            ("password", "密码", 142, 94), ("copy", "", 48, 48), ("cpu", "CPU", 75, 54),
            ("gpu", "GPU", 75, 54), ("ram", "已用内存", 135, 114),
            ("flash", "已用闪存", 150, 134),
        ]
        self.table_frame = tk.Frame(self.panel, bg=WHITE)
        self.table_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(self.table_frame, columns=[col[0] for col in cols[1:]],
                                 selectmode="browse", show="tree headings", height=4)
        for key, title, width, minimum in cols:
            self.tree.heading(key, text=title, anchor="w")
            self.tree.column(key, width=u(width), minwidth=u(minimum), anchor="w", stretch=key != "copy")
        self.tree.tag_configure("alternate", background="#F7F9FA")
        self.password_buttons = PasswordButtons(self.tree, self.theme, self.copy_password,
                                               self._has_password)
        bar = ttk.Scrollbar(self.table_frame, orient="vertical", command=self.tree.yview)
        horizontal = ttk.Scrollbar(self.table_frame, orient="horizontal", command=self.tree.xview)
        def scroll(scrollbar, first, last):
            scrollbar.set(first, last)
            if float(first) <= 0 and float(last) >= 1:
                if scrollbar.winfo_manager():
                    scrollbar.grid_remove()
            elif not scrollbar.winfo_manager():
                scrollbar.grid()
            self.password_buttons.schedule()
        self.tree.configure(yscrollcommand=lambda a, b: scroll(bar, a, b),
                            xscrollcommand=lambda a, b: scroll(horizontal, a, b))
        self.table_frame.columnconfigure(0, weight=1)
        self.table_frame.rowconfigure(0, weight=1)
        self.tree.grid(row=0, column=0, sticky="nsew")
        bar.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<<TreeviewSelect>>", lambda _: self._detail())
        self.tree.bind("<Return>", lambda _: self.terminal())

    def _empty_state(self):
        t, u = self.theme, self.theme.px
        outer = tk.Frame(self.panel, bg=WHITE)
        stack = tk.Frame(outer, bg=WHITE)
        stack.place(relx=.5, rely=.48, anchor="center")
        t.topology(stack).pack(pady=(0, u(15)))
        t.label(stack, "添加第一台设备", 21, INK, bold=True).pack()
        t.label(stack, "输入局域网设备的 IP 和 SSH 账户，即可查看连接状态与资源。", 13, MUTED).pack(
            pady=(u(8), u(16)))
        t.button(stack, "添加设备", self.add).pack()
        return outer

    def _selected(self):
        selection = self.tree.selection()
        return self.polling.devices.get(selection[0]) if selection else None

    def _select(self, device_id):
        self.tree.selection_set(device_id)
        self.tree.focus(device_id)
        self.tree.see(device_id)
        self._detail()

    def _render(self, changed=None):
        devices = self.polling.devices
        if devices:
            self.empty.pack_forget()
            if not self.table_frame.winfo_manager():
                self.table_frame.pack(fill="both", expand=True)
        else:
            self.table_frame.pack_forget()
            if self.inspector is not None:
                self.inspector.pack_forget()
            self.empty.pack(fill="both", expand=True)
        self.count.configure(text=f"共 {len(devices)} 台")
        counts = {True: 0, False: 0, None: 0}
        for i, device in enumerate(devices.values()):
            state = self.polling.states[device.id]
            counts[state.ping] += 1
            if changed is not None and device.id not in changed:
                continue
            text = {True: " 可达", False: " 不可达", None: " 待检测"}[state.ping]
            metrics = state.probe.metrics if state.probe else None
            cpu = percent(metrics.cpu_percent) if metrics else "—"
            gpu = percent(metrics.gpu_percent) if metrics else "—"
            memory = "未提供" if metrics else "—"
            if metrics and metrics.memory_used_bytes is not None and metrics.memory_total_bytes:
                memory = f"{metrics.memory_used_bytes / 1024 ** 3:.1f} / {gib(metrics.memory_total_bytes)}"
            flash = "未提供" if metrics else "—"
            if metrics and metrics.flash_used_bytes is not None and metrics.flash_total_bytes:
                flash = f"{metrics.flash_used_bytes / 1024 ** 3:.1f} / {gib(metrics.flash_total_bytes)}"
            password = "不可用" if state.probe and state.probe.status == "credential_error" else "读取中…"
            if state.credential is not None:
                password = state.credential.password
            values = dict(text=text, values=(device.name, device.username, device.host, password, "", cpu, gpu, memory, flash),
                          image=self.dots[state.ping], tags=("alternate",) if i % 2 else ())
            if self.tree.exists(device.id):
                self.tree.item(device.id, **values)
            else:
                self.tree.insert("", "end", iid=device.id, **values)
        for state, caption in ((True, "可达"), (False, "不可达"), (None, "待检测")):
            self.counters[state].configure(text=f" {caption} {counts[state]}")
        self._detail()
        self.password_buttons.schedule()
        self._status()

    def _detail(self):
        device = self._selected()
        if device:
            if self.inspector is None:
                self.inspector = Inspector(self.panel.master, self.theme, self.edit, self.delete,
                                           self.verify, self.copy, self.terminal)
            state = self.polling.states[device.id]
            key = (device, state.probe, state.probe_time)
            if key != self._detail_key:
                self.inspector.show(device, state)
                self._detail_key = key
            if not self.inspector.winfo_manager():
                self.inspector.pack(side="bottom", fill="x", pady=(self.theme.px(12), 0), before=self.panel)
        elif self.inspector is not None:
            self.inspector.pack_forget()

    def _status(self):
        if self.note_timer:
            return
        if self.store_busy:
            text = "正在处理设备信息…"
        elif not self.ready:
            text = "设备列表未载入，可点击立即刷新重试"
        elif self.polling.busy:
            text = "正在检测设备…"
        elif self.polling.devices and self.last_update:
            text = "最近检测  " + self.last_update
        else:
            text = "等待添加设备"
        self.note.configure(text=text)

    def refresh(self, manual=False):
        if not self.ready:
            if manual and not self.store_busy:
                self._load()
            return
        self.polling.refresh(manual=manual)
        self._status()

    def _tick(self):
        self.refresh()
        self.tick_timer = self.root.after(10_000, self._tick)

    def _drain(self):
        changed = self.polling.collect()
        if changed:
            self.last_update = datetime.now().strftime("%H:%M:%S")
            self._deferred_rows.update(changed)
        if self._deferred_rows and not self.root.grab_current():
            self._render(self._deferred_rows)
            self._deferred_rows.clear()
        try:
            while True:
                callback, value = self.events.get_nowait()
                callback(value)
        except queue.Empty:
            pass
        device = self._selected()
        if device and device.id == self.awaiting_prompt:
            result = self.polling.states[device.id].probe
            if result:
                self.awaiting_prompt = None
                if result.status == "untrusted" and not self.root.grab_current():
                    self.root.after_idle(self.verify)
        delay = 12 if self.store_busy else (50 if self.polling.busy else 150)
        self.drain_timer = self.root.after(delay, self._drain)

    def _flash(self, text):
        if self.note_timer:
            self.root.after_cancel(self.note_timer)
        self.note.configure(text=text)
        def clear():
            self.note_timer = None
            self._status()
        self.note_timer = self.root.after(2500, clear)

    def _error(self, message):
        messagebox.showerror("NodeScope", str(message), parent=self.root)

    def _load(self):
        def loaded(devices):
            self.ready = True
            for device in devices:
                self.polling.set_device(device)
            self._render()
            if devices:
                self._select(devices[0].id)
                self.refresh()
        self._submit_io(self.store.list, loaded, self._error)

    def _submit_io(self, operation, on_success, on_error):
        # Keychain access can wait for an OS authorization dialog. Tk still
        # processes ping results, redraws, and user input during that wait.
        self.store_busy = True
        self._status()
        def finished(future):
            self.store_busy = False
            try:
                result = future.result()
            except Exception as error:
                on_error(error)
            else:
                on_success(result)
            self._status()
        future = self.storage_pool.submit(operation)
        future.add_done_callback(lambda f: self.events.put((finished, f)))

    def add(self):
        if self.ready and not self.store_busy and not self.root.grab_current():
            DeviceDialog(self.root, self.theme, self.store, self._saved, submit=self._submit_io)

    def edit(self):
        device = self._selected()
        if device and not self.store_busy and not self.root.grab_current():
            DeviceDialog(self.root, self.theme, self.store, self._saved, device, submit=self._submit_io)

    def _saved(self, device):
        self.polling.set_device(device)
        self.awaiting_prompt = device.id if not device.fingerprint else None
        self._render()
        self._select(device.id)
        self.polling.refresh([device.id])
        self._status()

    def delete(self):
        device = self._selected()
        if not device or self.store_busy or not messagebox.askyesno(
            "删除设备", f"从列表中删除「{device.name}」（{device.host}）并移除已保存的密码？",
            icon="warning", default="no", parent=self.root
        ):
            return
        def removed(_):
            self.polling.forget(device.id)
            self.tree.delete(device.id)
            self._render()
            if self.polling.devices and not self._selected():
                self._select(next(iter(self.polling.devices)))
        def failed(error):
            if isinstance(error, CredentialCleanupError):
                removed(None)
            self._error(error)
        self._submit_io(lambda: self.store.delete(device.id), removed, failed)

    def verify(self):
        device = self._selected()
        if not device or self.store_busy:
            return
        result = self.polling.states[device.id].probe
        if not result or result.status not in {"untrusted", "host_key_changed"} or not result.fingerprint:
            return
        changed = result.status == "host_key_changed"
        lines = [f"{device.name}（{device.host}，端口 {device.port}）"]
        if changed:
            lines += ["设备的 SSH 主机指纹已变化。", f"原指纹　{device.fingerprint}"]
        lines += [f"新指纹　{result.fingerprint}", "请与设备端或管理员提供的主机指纹核对。一致后，是否信任并连接？"]
        if not messagebox.askyesno("核对 SSH 主机指纹", "\n\n".join(lines),
                                   icon="warning" if changed else "question", default="no", parent=self.root):
            return
        self._submit_io(
            lambda: self.store.trust(device.id, result.fingerprint, expected_device=device, replace=changed),
            self._saved, self._error,
        )

    def copy(self):
        device = self._selected()
        if device:
            self.root.clipboard_clear()
            self.root.clipboard_append(ssh_command(device))
            self._flash("已复制 SSH 命令")

    def _has_password(self, device_id):
        state = self.polling.states.get(device_id)
        return state is not None and state.credential is not None

    def copy_password(self, device_id):
        if self._has_password(device_id):
            self.root.clipboard_clear()
            self.root.clipboard_append(self.polling.states[device_id].credential.password)
            self._flash("已复制设备密码")

    def terminal(self):
        device = self._selected()
        if not device:
            return
        def launch():
            try:
                open_terminal(device)
            except (RuntimeError, ValueError) as error:
                self.events.put((self._error, str(error)))
        threading.Thread(target=launch, name="terminal", daemon=True).start()

    def close(self):
        self.root.after_cancel(self.tick_timer)
        self.root.after_cancel(self.drain_timer)
        if self.note_timer:
            self.root.after_cancel(self.note_timer)
        self.password_buttons.close()
        self.polling.close()
        self.storage_pool.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()
        self.dots.clear()
        self.icon = None
