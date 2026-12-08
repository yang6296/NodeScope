"""ICMP reachability and read-only SSH telemetry for a single configured device."""

from __future__ import annotations

import base64
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
import hashlib
import hmac
import ipaddress
import os
import re
import shlex
import socket
import subprocess
import sys
import threading


@dataclass(frozen=True)
class Metrics:
    hostname: str | None = None
    os_name: str | None = None
    board_model: str | None = None
    cpu_model: str | None = None
    cpu_cores: int | None = None
    cpu_percent: float | None = None
    gpu_model: str | None = None
    gpu_percent: float | None = None
    memory_total_bytes: int | None = None
    memory_used_bytes: int | None = None
    flash_total_bytes: int | None = None
    flash_used_bytes: int | None = None


@dataclass(frozen=True)
class ProbeResult:
    status: str
    message: str
    fingerprint: str | None = None
    metrics: Metrics | None = None


def ping_host(host: str) -> bool:
    """Test one numeric address. No reverse lookup and no shell interpolation."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    env = None
    flags = 0
    if sys.platform == 'win32':
        flags = subprocess.CREATE_NO_WINDOW
        if address.version == 4:
            args = ['ping', '-4', '-n', '1', '-w', '1200', str(address)]
        else:
            # Some Windows ping.exe versions report exit code zero on an ICMP
            # error. IPv6 output has no TTL= field to distinguish an echo reply.
            args = ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                    '$p = New-Object Net.NetworkInformation.Ping; try { '
                    'if ($p.Send($env:NODESCOPE_PING_IP, 1200).Status -eq "Success") '
                    '{ exit 0 } } catch {} finally { $p.Dispose() }; exit 1']
            env = {**os.environ, 'NODESCOPE_PING_IP': str(address)}
    elif sys.platform == 'darwin':
        args = ['ping6' if address.version == 6 else 'ping', '-n', '-c', '1', str(address)]
    else:
        args = ['ping', '-6' if address.version == 6 else '-4', '-n', '-c', '1', '-W', '2', str(address)]
    try:
        probe = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               stdin=subprocess.DEVNULL, timeout=3, env=env, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if sys.platform == 'win32' and address.version == 4:
        return probe.returncode == 0 and b'TTL=' in probe.stdout.upper()
    return probe.returncode == 0


# Every remote command is fixed and independent of device names and credentials.
# Prefix telemetry lines so that login banners do not become part of the sample.
_FLASH_SCRIPT = r'''
# POSIX format keeps long filesystem names on one line; -k fixes units to KiB.
# Read only the filesystem containing /, not an aggregate of mounted disks.
if flash=$(df -Pk / 2>/dev/null); then
    printf '%s\n' "$flash" | awk 'NF >= 6 && $NF == "/" {
        print "NS1 flashtotal=" $(NF-4)
        print "NS1 flashused=" $(NF-3)
    }'
fi
'''

_SCRIPT = r'''
export LC_ALL=C
field() { printf 'NS1 %s=%s\n' "$1" "$2"; }
kernel=$(uname -s)
field kernel "$kernel"
[ "$kernel" = Linux ] || exit 0
cpu_sample() { awk '/^cpu / {print; exit}' /proc/stat; }
field cpu1 "$(cpu_sample)"
field hostname "$(uname -n)"
field os "$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release | head -n 1)"
field arch "$(uname -m)"
dt=/proc/device-tree
[ -d "$dt" ] || dt=/sys/firmware/devicetree/base
field board "$(tr -d '\000' < "$dt/model" 2>/dev/null)"
field compat "$(tr '\000' ',' < "$dt/compatible" 2>/dev/null)"
field cores "$(getconf _NPROCESSORS_ONLN || grep -c '^processor[[:space:]]*:' /proc/cpuinfo)"
cpu=$(lscpu 2>/dev/null | sed -n 's/^[[:space:]]*Model name:[[:space:]]*//p' | sort -u | paste -sd '/' -)
[ -n "$cpu" ] || cpu=$(awk -F ': *' '/^(model name|Hardware)[[:space:]]*:/ {print $2; exit}' /proc/cpuinfo)
field model "$cpu"
awk '/^MemTotal:/ {print "NS1 memtotal=" $2} /^MemAvailable:/ {print "NS1 memavail=" $2}' /proc/meminfo
''' + _FLASH_SCRIPT + r'''
if command -v timeout >/dev/null && command -v nvidia-smi >/dev/null; then
    field nvidia "$(timeout -k 1 2 nvidia-smi --query-gpu=name,utilization.gpu --format=csv,noheader,nounits 2>/dev/null | head -n 1)"
fi
if command -v timeout >/dev/null && command -v tegrastats >/dev/null; then
    field tegra "$(timeout -k 1 2 tegrastats --interval 250 2>/dev/null | head -n 1)"
fi
if command -v lspci >/dev/null; then
    field pci "$(lspci 2>/dev/null | sed -nE 's/^.*(VGA compatible controller|3D controller|Display controller):[[:space:]]*//p' | head -n 1)"
fi
sleep 0.3 || sleep 1
field cpu2 "$(cpu_sample)"
'''
_COMMAND = 'sh -c ' + shlex.quote(_SCRIPT) + ' 2>/dev/null'


def _integer(value: str | None) -> int | None:
    if value and re.fullmatch(r'[0-9]{1,18}', value):
        return int(value)
    return None


def _percent(value: str) -> float | None:
    try:
        percent = float(value)
    except ValueError:
        return None
    return percent if 0 <= percent <= 100 else None


def _cpu_percent(first: str, second: str) -> float | None:
    # Linux accounts guest times inside user and nice. Include only the first
    # eight counters. Idle and I/O wait both contribute to idle CPU time.
    def counters(line: str) -> tuple[int, int]:
        fields = line.split()
        if len(fields) < 5 or fields[0] != 'cpu':
            raise ValueError
        counts = [int(n) for n in fields[1:9]]
        return sum(counts), sum(counts[3:5])

    try:
        total1, idle1 = counters(first)
        total2, idle2 = counters(second)
    except ValueError:
        return None
    elapsed, idle = total2 - total1, idle2 - idle1
    if elapsed <= 0 or not 0 <= idle <= elapsed:
        return None
    return round(100 * (elapsed - idle) / elapsed, 1)


def _gpu(data: dict[str, str]) -> tuple[str | None, float | None]:
    name, _, usage = data.get('nvidia', '').rpartition(',')
    name = name.strip()
    nvidia_usage = _percent(usage.strip())
    if name and nvidia_usage is not None:
        return name, nvidia_usage

    board = data.get('board', '').lower()
    compat = data.get('compat', '').lower()
    if 'raspberry pi' in board or 'raspberrypi,' in compat:
        for chip, gpu in (('bcm2712', 'VII'), ('bcm2711', 'VI'), ('bcm283', 'IV'),
                          ('bcm2708', 'IV'), ('bcm2709', 'IV'), ('bcm2710', 'IV')):
            if chip in compat:
                return 'Broadcom VideoCore ' + gpu, None
        return 'Broadcom VideoCore', None
    if 'tegra' in compat or 'jetson' in board or data.get('tegra'):
        gpu = 'NVIDIA Tegra GPU'
        for chip, architecture in (('tegra264', 'Blackwell'), ('tegra234', 'Ampere'),
                                   ('tegra194', 'Volta'), ('tegra186', 'Pascal'), ('tegra210', 'Maxwell')):
            if chip in compat:
                gpu = 'NVIDIA ' + architecture
                break
        reading = re.search(r'\bGR3D_FREQ\s+(\d+(?:\.\d+)?)%', data.get('tegra', ''))
        return gpu, _percent(reading.group(1)) if reading else None
    return name or data.get('pci'), None


def _parse_metrics(output: bytes) -> Metrics | None:
    data = {}
    for line in output.decode('utf-8', 'replace').splitlines():
        if line.startswith('NS1 '):
            key, separator, value = line[4:].partition('=')
            if separator and value.strip():
                data[key] = ''.join(c for c in value.strip()[:1024] if c.isprintable())
    if data.get('kernel') != 'Linux':
        return None
    total, available = _integer(data.get('memtotal')), _integer(data.get('memavail'))
    used = total - available if total and available is not None and 0 <= available <= total else None
    flash_total, flash_used = _integer(data.get('flashtotal')), _integer(data.get('flashused'))
    if not flash_total or flash_used is None or flash_used > flash_total:
        flash_total = flash_used = None
    gpu, gpu_usage = _gpu(data)
    return Metrics(
        hostname=data.get('hostname'), os_name=data.get('os', 'Linux').strip('"\''),
        board_model=data.get('board'), cpu_model=data.get('model') or data.get('arch'),
        cpu_cores=_integer(data.get('cores')) or None,
        cpu_percent=_cpu_percent(data.get('cpu1', ''), data.get('cpu2', '')),
        gpu_model=gpu, gpu_percent=gpu_usage,
        memory_total_bytes=total * 1024 if total else None,
        memory_used_bytes=used * 1024 if used is not None else None,
        flash_total_bytes=flash_total * 1024 if flash_total is not None else None,
        flash_used_bytes=flash_used * 1024 if flash_used is not None else None,
    )


class _CheckHostKey(Exception):
    def __init__(self, fingerprint: str, changed: bool):
        self.fingerprint = fingerprint
        self.changed = changed


class _PinnedKeyPolicy:
    def __init__(self, trusted: str | None):
        self.trusted = trusted

    def missing_host_key(self, client, hostname, key) -> None:
        digest = hashlib.sha256(key.asbytes()).digest()
        fingerprint = 'SHA256:' + base64.b64encode(digest).decode('ascii').rstrip('=')
        if not self.trusted or not hmac.compare_digest(self.trusted, fingerprint):
            raise _CheckHostKey(fingerprint, bool(self.trusted))


def _read_sample(client) -> bytes:
    limit = 64 * 1024
    with client.get_transport().open_session(timeout=4) as channel:
        channel.settimeout(8)
        channel.set_combine_stderr(True)
        channel.exec_command(_COMMAND)
        channel.shutdown_write()
        output = bytearray()
        while chunk := channel.recv(8192):
            output.extend(chunk)
            if len(output) > limit:
                raise ValueError('sample too large')
    return bytes(output)


def probe_device(device, password: str, trusted_fingerprint: str | None = None) -> ProbeResult:
    """Check the SSH server key before authenticating, then read Linux telemetry."""
    try:
        import paramiko
    except ImportError:
        return ProbeResult('dependency_error', '缺少 SSH 组件，请重新安装应用依赖。')

    value = device.__getitem__ if isinstance(device, Mapping) else lambda key: getattr(device, key)
    try:
        host = str(ipaddress.ip_address(value('host')))
        port, username = int(value('port')), value('username')
        if not 1 <= port <= 65535 or not username:
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        return ProbeResult('connection_error', '请检查设备的 IP 地址、SSH 端口和用户名。')

    expired = threading.Event()
    try:
        with closing(socket.create_connection((host, port), timeout=3)) as sock:
            # The absolute deadline also covers a server that accepts a channel
            # but never acknowledges an exec request or keeps streaming data.
            def disconnect() -> None:
                expired.set()
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            timer = threading.Timer(12, disconnect)
            timer.daemon = True
            timer.start()
            try:
                with paramiko.SSHClient() as client:
                    client.set_missing_host_key_policy(_PinnedKeyPolicy(trusted_fingerprint))
                    client.connect(host, port=port, username=username, password=password, sock=sock,
                                   allow_agent=False, look_for_keys=False, timeout=4,
                                   banner_timeout=4, auth_timeout=4, channel_timeout=4)
                    metrics = _parse_metrics(_read_sample(client))
            finally:
                timer.cancel()
            if expired.is_set():
                return ProbeResult('timeout', 'SSH 查询超时，请稍后刷新。')
            if metrics is None:
                return ProbeResult('unsupported', '未能读取 Linux 系统信息，请检查目标系统和账户权限。')
            return ProbeResult('ok', '资源已更新', trusted_fingerprint, metrics)
    except _CheckHostKey as error:
        if error.changed:
            return ProbeResult('host_key_changed', '设备的 SSH 主机指纹已变化，请核对新指纹。', error.fingerprint)
        return ProbeResult('untrusted', '首次连接，请核对设备的 SSH 主机指纹。', error.fingerprint)
    except paramiko.AuthenticationException:
        return ProbeResult('auth_error', 'SSH 身份验证失败，请检查用户名、密码和设备的密码登录设置。')
    except (TimeoutError, socket.timeout):
        return ProbeResult('timeout', 'SSH 查询超时，请稍后刷新。')
    except (OSError, EOFError, ValueError, paramiko.SSHException):
        if expired.is_set():
            return ProbeResult('timeout', 'SSH 查询超时，请稍后刷新。')
        return ProbeResult('connection_error', 'SSH 查询失败，请检查设备的 SSH 服务、端口和网络连接。')
