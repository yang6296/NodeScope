"""Build interactive OpenSSH commands for the local Windows or macOS terminal."""

from __future__ import annotations

import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

from .storage import Device, connection_fields


def _arguments(device: Device) -> list[str]:
    host, port, username = connection_fields(device.host, device.port, device.username)
    destination = f"{username}@{host}"
    return [destination] if port == 22 else ["-p", str(port), destination]


def ssh_command(device: Device) -> str:
    return shlex.join(["ssh", *_arguments(device)])


_TERMINAL_SCRIPT = """on run argv
    set loginCommand to item 1 of argv
    tell application "Terminal"
        activate
        do script loginCommand
    end tell
end run"""


def open_terminal(device: Device) -> None:
    arguments = _arguments(device)
    try:
        if sys.platform == "win32":
            native_ssh = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/OpenSSH/ssh.exe"
            executable = str(native_ssh) if native_ssh.is_file() else shutil.which("ssh.exe")
            if not executable:
                raise RuntimeError("未找到 ssh.exe，请在 Windows 可选功能中安装 OpenSSH 客户端。")
            subprocess.Popen(
                [executable, *arguments],
                creationflags=subprocess.CREATE_NEW_CONSOLE,
                cwd=Path.home(),
            )
        elif sys.platform == "darwin":
            result = subprocess.run(
                ["/usr/bin/osascript", "-e", _TERMINAL_SCRIPT,
                 shlex.join(["/usr/bin/ssh", *arguments])],
                capture_output=True, timeout=60, check=False,
            )
            if result.returncode:
                raise RuntimeError("无法打开终端。请在 macOS 的“隐私与安全性 → 自动化”中允许控制终端。")
        else:
            raise RuntimeError("打开系统终端功能支持 Windows 和 macOS，可复制 SSH 命令手动连接。")
    except subprocess.TimeoutExpired:
        raise RuntimeError("等待系统终端响应超时。") from None
    except OSError as error:
        raise RuntimeError("无法启动系统 SSH 客户端或终端。") from error
