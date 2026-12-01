import tkinter as tk
from tkinter import messagebox, ttk

from .storage import CredentialCleanupError
from .theme import INK, MUTED, RED, WHITE


class DeviceDialog(tk.Toplevel):
    def __init__(self, parent, theme, store, on_saved, device=None, *, submit):
        super().__init__(parent)
        self.withdraw()
        self.parent = parent
        self.store = store
        self.device = device
        self.on_saved = on_saved
        self.submit = submit
        self.saving = False
        self.configure(bg=WHITE)
        title = "编辑设备" if device else "添加设备"
        self.title(title)
        self.transient(parent)
        self.resizable(False, False)
        u = theme.px
        body = tk.Frame(self, bg=WHITE, padx=u(23), pady=u(19))
        body.pack(fill="both", expand=True)
        theme.label(body, title, 22, INK, bold=True).pack(anchor="w")
        theme.label(body, "通过 SSH 读取设备的硬件配置和实时负载。", 13, MUTED).pack(
            anchor="w", pady=(u(5), u(13))
        )
        self.fields = {}

        def field(frame, key, caption, value="", width=38, secret=False):
            theme.label(frame, caption, size=13, bold=True).pack(anchor="w", pady=(u(7), u(4)))
            entry = ttk.Entry(frame, width=width, font=theme.font(14), show="*" if secret else "")
            entry.insert(0, str(value))
            entry.pack(fill="x")
            self.fields[key] = entry
            return entry

        field(body, "name", "设备名称（选填）", device.name if device else "")
        endpoint = tk.Frame(body, bg=WHITE)
        endpoint.pack(fill="x")
        left = tk.Frame(endpoint, bg=WHITE)
        left.pack(side="left", fill="x", expand=True)
        field(left, "host", "IP 地址", device.host if device else "", width=26)
        right = tk.Frame(endpoint, bg=WHITE)
        right.pack(side="right", padx=(u(12), 0))
        field(right, "port", "SSH 端口", device.port if device else 22, width=7)
        field(body, "username", "SSH 用户名", device.username if device else "")
        pw_label = "新密码（留空保留已保存的密码）" if device else "SSH 密码"
        pw = field(body, "password", pw_label, secret=True)
        self.visible = tk.BooleanVar(self, False)
        reveal = ttk.Checkbutton(body, text="显示密码", variable=self.visible,
                                 command=lambda: pw.configure(show="" if self.visible.get() else "*"))
        reveal.pack(anchor="w", pady=(u(5), 0))
        theme.label(body, "密码保存在本机系统凭据库中。", 12, MUTED).pack(anchor="w", pady=(u(5), 0))
        self.error = theme.label(body, "", 12, RED, wraplength=u(370), justify="left")
        self.error.pack(fill="x", pady=(u(5), 0))
        buttons = tk.Frame(body, bg=WHITE)
        buttons.pack(fill="x", pady=(u(8), 0))
        save_button = theme.button(buttons, "保存并检测", self.save, "Primary")
        save_button.pack(side="right")
        cancel_button = theme.button(buttons, "取消", self.cancel)
        cancel_button.pack(side="right", padx=u(8))
        self.controls = [*self.fields.values(), reveal, save_button, cancel_button]
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda _: self.cancel())
        self.bind("<Return>", lambda _: self.save())
        self.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 2
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.deiconify()
        self.grab_set()
        self.fields["host"].focus_set()

    def cancel(self):
        if not self.saving:
            self.destroy()

    def destroy(self):
        super().destroy()
        # Release widgets and their Tcl variable on Tk's thread. Otherwise
        # the dialog -> entry -> master cycle can be collected by a worker.
        self.controls.clear()
        self.fields.clear()
        self.error = None
        self.visible = None

    def _set_saving(self, saving):
        self.saving = saving
        for control in self.controls:
            control.state(["disabled" if saving else "!disabled"])
        self.error.configure(text="正在保存…" if saving else "", fg=MUTED if saving else RED)

    def save(self):
        if self.saving:
            return
        data = {name: entry.get() for name, entry in self.fields.items()}
        if self.device and data["password"] == "":
            data["password"] = None
        device_id = self.device.id if self.device else None
        self._set_saving(True)
        try:
            self.submit(lambda: self.store.save(**data, device_id=device_id), self._saved, self._failed)
        except RuntimeError as error:
            self._failed(error)

    def _failed(self, error):
        if isinstance(error, CredentialCleanupError) and error.committed_device is not None:
            messagebox.showwarning("设备已保存", str(error), parent=self)
            self._saved(error.committed_device)
        else:
            self._set_saving(False)
            self.error.configure(text=str(error))

    def _saved(self, device):
        self._set_saving(False)
        self.destroy()
        self.on_saved(device)
