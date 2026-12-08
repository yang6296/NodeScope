import base64
import hashlib
import logging
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import threading
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

from nodescope import monitor

try:
    import paramiko
except ImportError:
    paramiko = None


JETSON = b'''welcome banner
NS1 kernel=Linux
NS1 hostname=jetson-dev
NS1 os="Ubuntu 22.04.5 LTS"
NS1 board=NVIDIA Jetson Orin Nano Developer Kit
NS1 compat=nvidia,p3768-0000+p3767-0005,nvidia,tegra234,
NS1 cores=6
NS1 model=Cortex-A78AE
NS1 cpu1=cpu 100 0 20 1000 10 3 4 0 5 0
NS1 cpu2=cpu 110 0 30 1080 10 3 4 0 10 0
NS1 memtotal=8000000
NS1 memavail=3000000
NS1 tegra=RAM 500/7618MB (lfb 4x4MB) GR3D_FREQ 45%@[306,306]
'''


class MetricsTests(unittest.TestCase):
    def test_jetson_and_shared_memory(self):
        result = monitor._parse_metrics(JETSON)
        self.assertEqual(result.cpu_percent, 20.0)
        self.assertEqual(result.cpu_cores, 6)
        self.assertEqual(result.gpu_percent, 45.0)
        self.assertEqual(result.gpu_model, 'NVIDIA Ampere')
        self.assertEqual(result.os_name, 'Ubuntu 22.04.5 LTS')
        self.assertEqual(result.memory_total_bytes, 8000000 * 1024)
        self.assertEqual(result.memory_used_bytes, 5000000 * 1024)

    def test_pi_and_missing_values(self):
        result = monitor._parse_metrics(b'NS1 kernel=Linux\nNS1 board=Raspberry Pi 5 Model B\n'
                                        b'NS1 compat=raspberrypi,5-model-b,brcm,bcm2712,\n'
                                        b'NS1 memtotal=10000\nNS1 cores=?')
        self.assertEqual(result.gpu_model, 'Broadcom VideoCore VII')
        self.assertIsNone(result.gpu_percent)
        self.assertIsNone(result.cpu_percent)
        self.assertIsNone(result.cpu_cores)
        self.assertIsNone(result.memory_used_bytes)

    def test_clock_is_not_utilization(self):
        result = monitor._parse_metrics(JETSON.replace(b'45%@[306,306]', b'@[306,306]'))
        self.assertIsNone(result.gpu_percent)

    def test_missing_nvidia_smi_load_falls_back_to_tegrastats(self):
        result = monitor._parse_metrics(JETSON + b'NS1 nvidia=Orin, [N/A]\n')
        self.assertEqual(result.gpu_percent, 45.0)

    def test_discrete_gpu(self):
        result = monitor._parse_metrics(b'NS1 kernel=Linux\nNS1 nvidia=NVIDIA RTX 2000 Ada, 0\n')
        self.assertEqual((result.gpu_model, result.gpu_percent), ('NVIDIA RTX 2000 Ada', 0.0))

    def test_non_linux(self):
        self.assertIsNone(monitor._parse_metrics(b'NS1 kernel=Darwin\n'))

    def test_root_flash_capacity_uses_kib_and_preserves_zero_usage(self):
        for used in (0, 12582912, 31457280):
            with self.subTest(used=used):
                sample = JETSON + f'NS1 flashtotal=31457280\nNS1 flashused={used}\n'.encode()
                result = monitor._parse_metrics(sample)
                self.assertEqual(result.flash_total_bytes, 31457280 * 1024)
                self.assertEqual(result.flash_used_bytes, used * 1024)
                self.assertEqual(result.memory_used_bytes, 5000000 * 1024)

    def test_invalid_or_missing_flash_does_not_discard_other_metrics(self):
        for total, used in ((None, None), ('100', None), (None, '20'), ('0', '0'),
                            ('100', '101'), ('100', '-1'), ('-100', '10'),
                            ('bad', '10'), ('100', '1.5'), ('1e9', '10'),
                            ('100', 'N/A'), ('1000000000000000000', '10')):
            with self.subTest(total=total, used=used):
                extra = ''.join(f'NS1 {key}={value}\n' for key, value in
                                (('flashtotal', total), ('flashused', used)) if value is not None)
                result = monitor._parse_metrics(JETSON + extra.encode())
                self.assertIsNone(result.flash_total_bytes)
                self.assertIsNone(result.flash_used_bytes)
                self.assertEqual(result.cpu_percent, 20.0)
                self.assertEqual(result.memory_used_bytes, 5000000 * 1024)


class FlashCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shell = shutil.which('sh')
        if cls.shell is None and (git := shutil.which('git')):
            # Git for Windows may have its shell outside PATH.
            candidate = Path(git).parent.parent / 'bin' / 'sh.exe'
            if candidate.is_file():
                cls.shell = str(candidate)
        if cls.shell is None:
            raise unittest.SkipTest('A POSIX shell is required to exercise the remote df command')

    def sample(self, output, returncode=0):
        script = ('df() { [ "$#" -eq 2 ] && [ "$1" = -Pk ] && [ "$2" = / ] || return 2; '
                  f"printf '%s\\n' {shlex.quote(output)}; return {returncode}; }}\n" + monitor._FLASH_SCRIPT)
        result = subprocess.run([self.shell, '-c', script], capture_output=True, timeout=5, check=True)
        return monitor._parse_metrics(JETSON + result.stdout)

    def test_gnu_and_busybox_formats_read_only_root_and_do_not_use_available(self):
        for output in (
            'Filesystem 1024-blocks Used Available Capacity Mounted on\n'
            '/dev/mmcblk0p2 31457280 12582912 17301504 43% /',
            'Filesystem 1K-blocks Used Available Use% Mounted on\n'
            '/dev/root 31457280 12582912 17301504 43% /',
            'Filesystem 1024-blocks Used Available Capacity Mounted on\n'
            '/dev/mapper/a-very-long-volume-name 31457280 12582912 17301504 43% /\n'
            '/dev/sda1 1000000 900000 100000 90% /mnt/data',
        ):
            with self.subTest(output=output):
                result = self.sample(output)
                self.assertEqual(result.flash_total_bytes, 31457280 * 1024)
                self.assertEqual(result.flash_used_bytes, 12582912 * 1024)

    def test_failed_missing_or_malformed_df_keeps_other_metrics(self):
        for output, code in (
            ('Filesystem 1024-blocks Used Available Capacity Mounted on\n'
             '/dev/root 100 20 70 23% /', 1),
            ('', 127),
            ('Filesystem 1024-blocks Used Available Capacity Mounted on', 0),
            ('broken output', 0),
            ('/dev/root not-a-number 20 70 23% /', 0),
        ):
            with self.subTest(output=output, code=code):
                result = self.sample(output, code)
                self.assertIsNone(result.flash_total_bytes)
                self.assertIsNone(result.flash_used_bytes)
                self.assertEqual(result.cpu_percent, 20.0)


class PingTests(unittest.TestCase):
    def test_windows_unreachable_is_red_even_with_zero_exit(self):
        with patch.object(monitor.sys, 'platform', 'win32'), \
             patch.object(monitor.subprocess, 'CREATE_NO_WINDOW', 0, create=True), \
             patch.object(monitor.subprocess, 'run') as run:
            run.return_value = SimpleNamespace(returncode=0, stdout='来自网关的回复: 无法访问目标主机。'.encode())
            self.assertFalse(monitor.ping_host('192.0.2.22'))
            run.return_value = SimpleNamespace(returncode=0, stdout=b'Reply from 192.0.2.22: time<1ms TTL=64')
            self.assertTrue(monitor.ping_host('192.0.2.22'))

    def test_unsafe_host_never_becomes_a_command(self):
        with patch.object(monitor.subprocess, 'run') as run:
            self.assertFalse(monitor.ping_host('-n'))
            run.assert_not_called()


@unittest.skipUnless(paramiko, 'Paramiko is required for the local SSH fixture')
class LocalSshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = paramiko.RSAKey.generate(2048)
        digest = hashlib.sha256(cls.key.asbytes()).digest()
        cls.fingerprint = 'SHA256:' + base64.b64encode(digest).decode().rstrip('=')
        # A deliberately rejected host key can reset the Windows fixture socket.
        logger = logging.getLogger('nodescope.test_monitor.server')
        logger.addHandler(logging.NullHandler())
        logger.propagate = False

    def probe(self, trusted, password='fixture-password'):
        auth_calls, commands = [], []
        command_seen = threading.Event()
        client_done = threading.Event()

        class Fixture(paramiko.ServerInterface):
            def check_auth_password(self, username, password):
                auth_calls.append(username)
                return paramiko.AUTH_SUCCESSFUL if password == 'fixture-password' else paramiko.AUTH_FAILED

            def get_allowed_auths(self, username):
                return 'password'

            def check_channel_request(self, kind, chanid):
                return paramiko.OPEN_SUCCEEDED

            def check_channel_exec_request(self, channel, command):
                commands.append(command)
                command_seen.set()
                return True

        # Windows implements socketpair over TCP loopback. Restricted sandboxes
        # may permit listen() but silently drop the connection before accept().
        previous_timeout = socket.getdefaulttimeout()
        try:
            socket.setdefaulttimeout(1)
            local, remote = socket.socketpair()
        except OSError as exc:
            self.skipTest(f'The local SSH fixture needs a socket pair: {exc}')
        finally:
            socket.setdefaulttimeout(previous_timeout)

        def serve():
            with closing(remote), paramiko.Transport(remote) as server:
                server.set_log_channel('nodescope.test_monitor.server')
                server.add_server_key(self.key)
                try:
                    server.start_server(server=Fixture())
                except (EOFError, ConnectionResetError):
                    if trusted != self.fingerprint:
                        return
                    raise
                channel = server.accept(4)
                if channel is not None and command_seen.wait(3):
                    channel.sendall(JETSON)
                    channel.send_exit_status(0)
                    channel.shutdown_write()
                    # Let the client drain the reply before closing the fixture.
                    client_done.wait(4)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        with closing(local), patch.object(monitor.socket, 'create_connection', return_value=local):
            try:
                result = monitor.probe_device({'host': '127.0.0.1', 'port': 22, 'username': 'test-user'}, password, trusted)
            finally:
                client_done.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        return result, auth_calls, commands

    def test_first_connection_discloses_no_credentials(self):
        result, auth, commands = self.probe(None)
        self.assertEqual((result.status, result.fingerprint), ('untrusted', self.fingerprint))
        self.assertEqual(auth, [])
        self.assertEqual(commands, [])

    def test_changed_host_key_stops_before_auth(self):
        result, auth, _ = self.probe('SHA256:previous')
        self.assertEqual((result.status, result.fingerprint), ('host_key_changed', self.fingerprint))
        self.assertEqual(auth, [])

    def test_trusted_key_collects(self):
        result, auth, commands = self.probe(self.fingerprint)
        self.assertEqual(result.status, 'ok')
        self.assertEqual(result.metrics.hostname, 'jetson-dev')
        self.assertEqual(auth, ['test-user'])
        self.assertEqual(commands, [monitor._COMMAND.encode()])
        self.assertIn(b'df -Pk /', commands[0])
        self.assertNotIn(b'fixture-password', commands[0])

    def test_wrong_password_is_distinct_from_ping(self):
        result, _, commands = self.probe(self.fingerprint, 'wrong')
        self.assertEqual(result.status, 'auth_error')
        self.assertEqual(commands, [])


if __name__ == '__main__':
    unittest.main()
