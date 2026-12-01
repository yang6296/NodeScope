"""Exercise the desktop entry points using two local, simulated devices."""

from pathlib import Path
from tempfile import TemporaryDirectory
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from nodescope.app import Dashboard
from nodescope.dialogs import DeviceDialog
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
