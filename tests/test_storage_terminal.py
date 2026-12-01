import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nodescope import terminal
from nodescope.storage import CredentialCleanupError, Device, Store


class MemoryVault:
    def __init__(self):
        self.secrets = {}
        self.locked = False

    def get_password(self, service, user):
        if self.locked:
            raise PermissionError
        return self.secrets.get((service, user))

    def set_password(self, service, user, password):
        if self.locked:
            raise PermissionError
        self.secrets[service, user] = password

    def delete_password(self, service, user):
        del self.secrets[service, user]


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.vault = MemoryVault()
        self.store = Store(self.directory.name, backend=self.vault)
        self.device = self.store.save(host="192.168.1.10", username="robot", password="  秘密 pass!  ")

    def test_credentials_not_in_metadata_and_reload(self):
        self.assertEqual(self.device.name, self.device.host)
        self.assertNotIn("pass", self.store.path.read_text(encoding="utf-8"))
        self.assertNotIn("秘密", self.store.path.read_text(encoding="utf-8"))
        second = Store(self.directory.name, backend=self.vault)
        self.assertEqual(second.list(), [self.device])
        self.assertEqual(second.password(self.device.id), "  秘密 pass!  ")

    def test_edit_rotate_then_delete(self):
        self.store.trust(self.device.id, "SHA256:first", expected_device=self.device)
        trusted = self.store.save(name="小板", host=self.device.host, username="robot", device_id=self.device.id)
        self.assertEqual(trusted.fingerprint, "SHA256:first")
        updated = self.store.save(name="小板", host="[fd00::a]", port="2200", username="robot",
                                  device_id=trusted.id, password="new pass")
        self.assertEqual((updated.host, updated.port, updated.fingerprint), ("fd00::a", 2200, ""))
        self.assertEqual(list(self.vault.secrets.values()), ["new pass"])
        with self.assertRaises(ValueError):
            self.store.password(updated.id, expected_device=trusted)
        with self.assertRaises(ValueError):
            self.store.trust(updated.id, "old-job", expected_device=trusted)
        self.store.delete(updated.id)
        self.assertEqual(self.store.list(), [])
        self.assertEqual(self.vault.secrets, {})

    def test_changed_host_key_requires_explicit_replacement_and_current_snapshot(self):
        trusted = self.store.trust(self.device.id, "key1")
        for kwargs in ({}, {"replace": True}, {"replace": True, "expected_device": self.device}):
            with self.assertRaises(ValueError):
                self.store.trust(trusted.id, "key2", **kwargs)
        replacement = self.store.trust(trusted.id, "key2", replace=True, expected_device=trusted)
        self.assertEqual(replacement.fingerprint, "key2")
        with self.assertRaises(ValueError):
            self.store.password(trusted.id, expected_device=trusted)

    def test_failed_post_commit_cleanup_reports_real_state_and_retries(self):
        with patch.object(self.vault, "delete_password", side_effect=PermissionError):
            with self.assertRaises(CredentialCleanupError) as result:
                self.store.save(device_id=self.device.id, host=self.device.host, username="robot",
                                name="更名", password="replacement")
        self.assertEqual([result.exception.committed_device], self.store.list())
        self.assertEqual(self.store.password(self.device.id), "replacement")
        self.store.save(device_id=self.device.id, host=self.device.host, username="robot", name="更名")
        self.assertEqual(list(self.vault.secrets.values()), ["replacement"])
        with patch.object(self.vault, "delete_password", side_effect=PermissionError):
            with self.assertRaises(CredentialCleanupError) as result:
                self.store.delete(self.device.id)
        self.assertIsNone(result.exception.committed_device)
        self.assertEqual(self.store.list(), [])
        self.store.save(host="::1", username="pi", password="success")
        self.assertEqual(list(self.vault.secrets.values()), ["success"])

    def test_locked_vault_preserves_device_and_original_password(self):
        self.vault.locked = True
        with self.assertRaises(RuntimeError):
            self.store.save(device_id=self.device.id, name="new", host="127.0.0.1",
                            username="root", password="new")
        self.assertEqual(self.store.list(), [self.device])
        with self.assertRaises(RuntimeError):
            self.store.delete(self.device.id)
        self.assertEqual(self.store.list(), [self.device])
        self.vault.locked = False
        self.assertEqual(self.store.password(self.device.id), "  秘密 pass!  ")

    def test_failed_metadata_commit_cleans_staged_secret(self):
        with patch.object(self.store, "_write", side_effect=OSError):
            with self.assertRaises(RuntimeError):
                self.store.save(device_id=self.device.id, name="new", host="127.0.0.1",
                                username="root", password="new")
        self.assertEqual(self.store.list(), [self.device])
        self.assertEqual(list(self.vault.secrets.values()), ["  秘密 pass!  "])

    def test_recovers_interrupted_credential_rotation_before_next_edit(self):
        active_slot = json.loads(self.store.path.read_text(encoding="utf-8"))["devices"][0]["credential_id"]
        abandoned = "0" * 32
        self.vault.set_password(f"NodeScope SSH/{abandoned}", "ssh", "interrupted")
        self.store._journal.write_text(json.dumps([active_slot, abandoned]), encoding="utf-8")
        self.store.save(device_id=self.device.id, name="new", host=self.device.host, username="robot")
        self.assertEqual(list(self.vault.secrets.values()), ["  秘密 pass!  "])
        self.assertFalse(self.store._journal.exists())

    def test_corrupt_configuration_is_preserved(self):
        self.store.path.write_text("{", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            self.store.save(host="::1", username="robot", password="new")
        self.assertEqual(self.store.path.read_text(encoding="utf-8"), "{")


class TerminalTests(unittest.TestCase):
    def test_standard_commands(self):
        device = Device("id", "显示名", "192.168.10.20", 22, "jetson")
        self.assertEqual(terminal.ssh_command(device), "ssh jetson@192.168.10.20")
        device = Device("id", "板", "fe80::a%en0", 2200, "user")
        self.assertEqual(terminal.ssh_command(device), "ssh -p 2200 user@fe80::a%en0")

    def test_bad_ip_username_or_port_is_rejected_before_process_launch(self):
        cases = [("host.tld", 22, "pi"), ("::1", 22, "-oOption"), ("::1", 22, "u;env"),
                 ("fe80::1%en0;env", 22, "pi"), ("127.0.0.1", 0, "pi"),
                 ("::1", 65536, "pi"), ("127.0.0.1", "22x", "pi")]
        for host, port, user in cases:
            with self.subTest(host=host, port=port, user=user), self.assertRaises(ValueError):
                terminal.open_terminal(Device("id", "", host, port, user))

    def test_windows_console_launches_ssh_with_argument_list(self):
        device = Device("id", 'label & echo bad', "192.168.1.1", 23, "pi")
        with patch.object(terminal.sys, "platform", "win32"), \
                patch.object(Path, "is_file", return_value=False), \
                patch.object(terminal.shutil, "which", return_value="ssh.exe"), \
                patch.object(terminal.subprocess, "CREATE_NEW_CONSOLE", 16, create=True), \
                patch.object(terminal.subprocess, "Popen") as launch:
            terminal.open_terminal(device)
        args, kwargs = launch.call_args
        self.assertEqual(args[0], ["ssh.exe", "-p", "23", "pi@192.168.1.1"])
        self.assertEqual(kwargs["creationflags"], 16)
        self.assertFalse(kwargs.get("shell"))

    def test_mac_uses_fixed_script_and_separate_command_argument(self):
        device = Device("id", 'label & echo bad', "::1", 22, "pi")
        with patch.object(terminal.sys, "platform", "darwin"), \
                patch.object(terminal.subprocess, "run") as run:
            run.return_value.returncode = 0
            terminal.open_terminal(device)
            self.assertEqual(run.call_args.args[0][-1], "/usr/bin/ssh pi@::1")
            self.assertNotIn("pi@::1", run.call_args.args[0][-2])
            run.return_value.returncode = 1
            with self.assertRaises(RuntimeError):
                terminal.open_terminal(device)


if __name__ == "__main__":
    unittest.main()
