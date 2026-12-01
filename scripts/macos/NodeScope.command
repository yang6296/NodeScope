#!/bin/bash
set -eu
cd -- "$(dirname -- "$0")"

for candidate in "$(command -v python3 || true)" /usr/local/bin/python3 /opt/homebrew/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
    if [[ -x "$candidate" ]] && "$candidate" -c 'import sys, tkinter; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
        exec "$candidate" - "$PWD" <<'PYTHON'
import fcntl
import hashlib
import os
from pathlib import Path
import platform
import subprocess
import sys

source = Path(sys.argv[1])
requirements = source / "requirements.txt"
support = Path.home() / "Library" / "Application Support" / "NodeScope" / "Runtime"
support.mkdir(parents=True, exist_ok=True)
env = support / f"python-{sys.version_info.major}.{sys.version_info.minor}-{platform.machine()}"
interpreter = env / "bin" / "python"
stamp = env / ".nodescope-dependencies"
signature = hashlib.sha256(requirements.read_bytes() + os.fsencode(sys.executable)).hexdigest()
try:
    with (support / ".install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        ready = interpreter.is_file() and stamp.is_file() and stamp.read_text() == signature
        if not ready:
            print("正在准备 NodeScope 的 Python 环境，首次安装需要联网。", flush=True)
            subprocess.run([sys.executable, "-m", "venv", env], check=True)
            subprocess.run([interpreter, "-m", "pip", "install", "-r", requirements], check=True)
            stamp.write_text(signature)
    os.execv(interpreter, [str(interpreter), str(source / "main.py")])
except (OSError, subprocess.CalledProcessError) as error:
    print(f"NodeScope 启动失败。请检查上方错误并重新打开启动脚本。\n{error}", file=sys.stderr)
    sys.exit(1)
PYTHON
    fi
done

echo "请安装带 Tk 的 Python 3.11 或更高版本，再重新打开 NodeScope.command。" >&2
exit 1
