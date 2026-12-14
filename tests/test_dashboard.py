"""Exercise the desktop entry points using two local, simulated devices."""

from pathlib import Path
from tempfile import TemporaryDirectory
import time
import threading
import tkinter as tk
from tkinter import font as tkfont
import unittest
from unittest.mock import patch

from nodescope.app import Dashboard
from nodescope.dialogs import DeviceDialog
from nodescope.disk import DiskUsage
from nodescope.monitor import Metrics, ProbeResult
from nodescope.storage import Store


class MemoryVault:
    def __init__(self):
        self.values = {}

    def get_password(self, service, account):
        return self.values.get((service, account))

    def set_password(self, service, account, value):
        self.values[service, account] = value

    def delete_password(self, service, account):
        del self.values[service, account]


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.vault = MemoryVault()
        self.store = Store(Path(self.directory), backend=self.vault)
        self.ping = self.enterContext(patch("nodescope.polling.ping_host", return_value=True))
        self.probe = self.enterContext(patch("nodescope.polling.probe_device"))
        self.confirm = self.enterContext(patch("nodescope.app.messagebox.askyesno", return_value=True))
        self.root = tk.Tk()
        self.root.withdraw()
        self.errors = []
        self.root.report_callback_exception = lambda kind, value, trace: self.errors.append(value)

    def start(self):
        self.ui = Dashboard(self.root, self.store)
        self.addCleanup(self.ui.close)
        self.settle(lambda: self.ui.ready)

    def settle(self, check):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.root.update()
            if self.errors:
                raise self.errors[0]
            if check():
                return
            time.sleep(0.01)
        self.fail("The desktop did not receive the expected result")

    def dialog(self):
        return next(w for w in self.root.winfo_children() if isinstance(w, DeviceDialog))

    def test_startup_lights_follow_ping_even_if_ssh_disagrees(self):
        a = self.store.save(host="192.0.2.2", username="pi", password="test")
        b = self.store.save(host="192.0.2.3", username="pi", password="test")
        self.ping.side_effect = lambda host: host == a.host
        metrics = Metrics(cpu_cores=4, cpu_percent=0, memory_used_bytes=2**30, memory_total_bytes=4*2**30)
        self.probe.side_effect = lambda device, *args, **kwargs: (
            ProbeResult("auth_error", "密码错误") if device.id == a.id
            else ProbeResult("ok", "已连接", metrics=metrics)
        )
        self.start()
        self.settle(lambda: not self.ui.polling.busy)
        tree = self.ui.tree
        self.assertEqual(tree.item(a.id, "text").strip(), "可达")
        self.assertEqual(tree.item(b.id, "text").strip(), "不可达")
        self.assertEqual(str(tree.item(a.id, "image")[0]), str(self.ui.dots[True]))
        self.assertEqual(str(tree.item(b.id, "image")[0]), str(self.ui.dots[False]))
        self.assertEqual(tree.set(b.id, "cpu"), "0%")
        self.assertEqual(tree.set(b.id, "gpu"), "未提供")
        self.ui._select(a.id)
        self.assertEqual(self.ui.inspector.ssh.cget("text"), "密码错误")
        self.ping.side_effect = lambda host: host == b.host
        self.ui.refresh()
        self.settle(lambda: not self.ui.polling.busy)
        self.assertEqual(tree.item(a.id, "text").strip(), "不可达")
        self.assertEqual(tree.item(b.id, "text").strip(), "可达")
        self.assertEqual(self.probe.call_count, 3)

    def test_add_trust_refresh_edit_copy_and_delete(self):
        self.probe.side_effect = lambda device, password, trusted_fingerprint: (
            ProbeResult("ok", "已连接", metrics=Metrics(cpu_model="ARM"))
            if trusted_fingerprint == "SHA256:test" else ProbeResult("untrusted", "核对指纹", "SHA256:test")
        )
        self.start()
        self.ui.add()
        form = self.dialog()
        for key, value in (("host", "192.0.2.10"), ("username", "pi"), ("password", "test")):
            form.fields[key].insert(0, value)
        form.save()
        self.settle(lambda: not self.ui.store_busy and self.ui.tree.get_children())
        device_id = self.store.list()[0].id
        self.settle(lambda: self.ui.polling.states[device_id].probe and
                    self.ui.polling.states[device_id].probe.status == "ok")
        self.assertEqual(self.store.list()[0].fingerprint, "SHA256:test")
        self.ui.edit()
        form = self.dialog()
        form.fields["name"].delete(0, "end")
        form.fields["name"].insert(0, "工作台 1")
        form.save()
        self.settle(lambda: not self.ui.store_busy)
        self.assertEqual(self.store.list()[0].name, "工作台 1")
        with patch.object(self.root, "clipboard_clear"), patch.object(self.root, "clipboard_append") as append:
            self.ui.copy()
        append.assert_called_once_with("ssh pi@192.0.2.10")
        self.ui.delete()
        self.settle(lambda: not self.ui.store_busy)
        self.assertFalse(self.store.list())
        self.assertFalse(self.ui.tree.get_children())
        self.assertFalse(self.vault.values)
        self.assertFalse(self.errors)

    def test_visible_password_copy_rotation_and_delete(self):
        self.probe.return_value = ProbeResult("connection_error", "SSH 服务不可达")
        first = self.store.save(host="192.0.2.14", username="pi", password="test-1")
        second = self.store.save(host="192.0.2.15", username="jetson", password="  T{e}st 密码  ")
        with patch.object(self.vault, "get_password", wraps=self.vault.get_password) as get:
            self.start()
            self.root.deiconify()
            self.settle(lambda: not self.ui.polling.busy and second.id in self.ui.password_buttons.buttons)
            columns = self.ui.tree.cget("columns")
            self.assertEqual(columns[columns.index("host") - 1:columns.index("host") + 2],
                             ("username", "host", "password"))
            self.assertEqual(self.ui.tree.set(second.id, "username"), "jetson")
            self.assertEqual(self.ui.tree.set(second.id, "password"), "  T{e}st 密码  ")
            self.ui._select(first.id)
            with patch.object(self.root, "clipboard_clear"), patch.object(self.root, "clipboard_append") as copy:
                self.ui.password_buttons.buttons[second.id].invoke()
                copy.assert_called_once_with("  T{e}st 密码  ")
            self.ui.refresh()
            self.settle(lambda: not self.ui.polling.busy)
            self.assertEqual(get.call_count, 2)
        # A second running app can rotate the password without changing the address.
        other = Store(self.directory, backend=self.vault)
        other.save(host=second.host, username=second.username, device_id=second.id, password="rotated")
        self.ui.refresh()
        self.settle(lambda: self.ui.tree.set(second.id, "password") == "rotated")
        self.ui._select(second.id)
        self.ui.delete()
        self.settle(lambda: not self.ui.store_busy)
        self.assertFalse(self.ui._has_password(second.id))
        self.assertNotIn(second.id, self.ui.password_buttons.buttons)

    def test_credentials_display_before_slow_ssh_and_manual_retry(self):
        device = self.store.save(host="192.0.2.16", username="pi", password="unit-test")
        release = threading.Event()
        def slow_probe(*args):
            release.wait(3)
            return ProbeResult("timeout", "SSH 超时")
        self.probe.side_effect = slow_probe
        self.start()
        try:
            self.settle(lambda: self.ui.tree.set(device.id, "password") == "unit-test")
            self.assertTrue(self.ui.polling.busy)
        finally:
            release.set()
        self.settle(lambda: not self.ui.polling.busy)
        with patch.object(self.vault, "get_password", side_effect=PermissionError):
            self.ui.refresh(True)
            self.settle(lambda: self.ui.tree.set(device.id, "password") == "不可用")
        with patch.object(self.root, "clipboard_clear") as clear:
            self.ui.copy_password(device.id)
            clear.assert_not_called()
        self.ui.refresh(True)
        self.settle(lambda: self.ui.tree.set(device.id, "password") == "unit-test")

    def test_password_typing_defers_background_table_paints(self):
        device = self.store.save(host="192.0.2.17", username="pi", password="fixture")
        self.probe.return_value = ProbeResult("timeout", "SSH 超时")
        self.start()
        self.settle(lambda: not self.ui.polling.busy)
        self.ui.add()
        form = self.dialog()
        self.ping.return_value = False
        self.ui.refresh()
        self.settle(lambda: not self.ui.polling.busy)
        form.fields["password"].insert(0, "typing")
        self.assertEqual(self.ui.tree.item(device.id, "text").strip(), "可达")
        form.cancel()
        self.settle(lambda: self.ui.tree.item(device.id, "text").strip() == "不可达")

    def test_disk_usage_refresh_zero_missing_and_ssh_failure(self):
        device = self.store.save(host="192.0.2.18", username="pi", password="fixture")
        with patch("nodescope.polling.Polling.refresh", return_value=None):
            self.start()
        tree = self.ui.tree
        self.assertEqual(tree.cget("columns")[-2:], ("ram", "disk"))
        self.assertEqual(tree.heading("disk", "text"), "硬盘")
        self.assertEqual(tree.set(device.id, "disk"), "—")
        reading, fill, model = self.ui.inspector.metrics[3]
        self.assertEqual(reading.cget("text"), "—")
        for used, expected, percentage in ((8, "8.0 / 32.0 GiB", "25%"),
                                           (0, "0.0 / 32.0 GiB", "0%"),
                                           (12, "12.0 / 32.0 GiB", "38%"),
                                           (None, "未提供", "未提供")):
            with self.subTest(used_gib=used):
                disk = DiskUsage(32 * 2**30, used * 2**30, 2) if used is not None else None
                metrics = Metrics(cpu_percent=20, disk=disk)
                self.probe.return_value = ProbeResult("ok", "资源已更新", metrics=metrics)
                self.ui.refresh()
                self.settle(lambda: not self.ui.polling.busy)
                self.assertEqual(tree.set(device.id, "disk"), expected)
                self.assertEqual(tree.set(device.id, "cpu"), "20%")
                self.assertEqual(reading.cget("text"), percentage)
                if used is None:
                    self.assertIn("未提供", model.cget("text"))
                else:
                    self.assertIn("2 块盘", model.cget("text"))
                    self.assertIn(expected, model.cget("text"))
                self.assertAlmostEqual(float(fill.place_info()["relwidth"]), (used or 0) / 32)
        for used, expected in ((8 * 2**30, "≥8.0 / 64.0 GiB"), (None, "— / 64.0 GiB")):
            metrics = Metrics(disk=DiskUsage(64 * 2**30, used, 2, partial=True))
            self.probe.return_value = ProbeResult("ok", "资源已更新", metrics=metrics)
            self.ui.refresh()
            self.settle(lambda: not self.ui.polling.busy)
            self.assertEqual(tree.set(device.id, "disk"), expected)
            self.assertIn(expected, model.cget("text"))
            self.assertEqual(reading.cget("text"), "未提供")
            self.assertEqual(float(fill.place_info()["relwidth"]), 0)
        self.probe.return_value = ProbeResult("connection_error", "SSH 服务不可达")
        self.ui.refresh()
        self.settle(lambda: not self.ui.polling.busy)
        self.assertEqual(tree.set(device.id, "disk"), "—")
        self.assertEqual(reading.cget("text"), "—")
        self.assertIn("SSH 服务不可达", self.ui.inspector.ssh.cget("text"))

    def test_disk_details_fit_wide_and_narrow_windows(self):
        self.store.save(host="192.0.2.19", username="pi", password="fixture")
        self.probe.return_value = ProbeResult("ok", "资源已更新", metrics=Metrics(
            disk=DiskUsage(256 * 2**30, 128 * 2**30, 1)))
        self.start()
        self.root.deiconify()
        self.settle(lambda: not self.ui.polling.busy)
        model = self.ui.inspector.metrics[3][2]
        for width in (1240, 760):
            with self.subTest(width=width):
                self.root.geometry(f"{self.ui.theme.px(width)}x{self.ui.theme.px(740)}")
                self.root.update()
                self.assertTrue(model.winfo_ismapped())
                font = tkfont.Font(root=self.root, font=model.cget("font"))
                self.assertGreaterEqual(model.winfo_width(), max(font.measure(line) for line in
                                                                 model.cget("text").splitlines()))
                self.assertGreaterEqual(model.winfo_height(), 2 * font.metrics("linespace"))
                self.assertLessEqual(model.winfo_rootx() + model.winfo_width(),
                                     self.root.winfo_rootx() + self.root.winfo_width())
                self.assertGreater(self.ui.tree.winfo_height(), self.ui.theme.px(45))

    def test_password_button_follows_cell_when_list_scrolls_or_resizes(self):
        devices = [self.store.save(host=f"192.0.2.{n}", username="pi", password=f"demo-{n}")
                   for n in range(1, 15)]
        self.probe.return_value = ProbeResult("timeout", "SSH 超时")
        self.start()
        self.root.deiconify()
        self.settle(lambda: not self.ui.polling.busy)
        self.ui.tree.yview_moveto(1)
        last = devices[-1].id
        self.settle(lambda: last in self.ui.password_buttons.buttons)
        self.assertNotIn(devices[0].id, self.ui.password_buttons.buttons)
        # Use the same heading drag, resize and scroll events as a desktop user.
        tree = self.ui.tree
        x, _, width, _ = tree.bbox(last, "password")
        divider = x + width
        tree.event_generate("<ButtonPress-1>", x=divider, y=10)
        tree.event_generate("<B1-Motion>", x=divider + 65, y=10)
        tree.event_generate("<ButtonRelease-1>", x=divider + 65, y=10)
        min_width, min_height = self.root.minsize()
        self.root.geometry(f"{min_width}x{min_height}")
        self.root.update()
        tree.xview_moveto(1)
        tree.yview_moveto(1)
        self.root.update()
        button = self.ui.password_buttons.buttons[last]
        cx = button.winfo_x() + button.winfo_width() // 2
        cy = button.winfo_y() + button.winfo_height() // 2
        self.assertEqual(self.ui.tree.identify_row(cy), last)
        col = self.ui.tree.identify_column(cx)
        self.assertEqual(self.ui.tree.column(col, "id"), "copy")
        with patch.object(self.root, "clipboard_clear"), patch.object(self.root, "clipboard_append") as copy:
            button.invoke()
            copy.assert_called_once_with("demo-14")
