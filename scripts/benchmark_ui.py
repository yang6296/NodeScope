"""Measure Windows application launches and Tk password keystrokes in isolated fixtures."""

import argparse
import ctypes
from ctypes import wintypes
from contextlib import ExitStack
import hashlib
import json
import math
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
import tempfile
from time import monotonic, perf_counter_ns, sleep
from unittest.mock import patch


def summary(samples):
    return {"n": len(samples), "median_ms": round(median(samples), 3),
            "p95_ms": sorted(samples)[math.ceil(.95 * len(samples)) - 1],
            "samples_ms": samples}


def window_for_process(launcher):
    """Find only our launched process's window or its one-file bootloader child's window."""
    user, kernel = ctypes.windll.user32, ctypes.windll.kernel32
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    ntdll = ctypes.windll.ntdll
    ntdll.NtQueryInformationProcess.argtypes = [
        wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p
    ]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    result = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(window, _):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(pid))
        if not user.IsWindowVisible(window):
            return True
        if pid.value != launcher.pid:
            handle = kernel.OpenProcess(0x1000, False, pid.value)
            if not handle:
                return True
            try:
                # The sixth pointer-sized slot of PROCESS_BASIC_INFORMATION is the parent PID.
                info = (ctypes.c_size_t * 6)()
                status = ntdll.NtQueryInformationProcess(handle, 0, ctypes.byref(info), ctypes.sizeof(info), None)
                if status != 0 or info[5] != launcher.pid:
                    return True
            finally:
                kernel.CloseHandle(handle)
        title = ctypes.create_unicode_buffer(256)
        user.GetWindowTextW(window, title, len(title))
        if title.value.startswith("NodeScope |"):
            result.append(window)
            return False
        return True

    user.EnumWindows(visit, 0)
    return result[0] if result else None


def launch_sample(executable):
    with tempfile.TemporaryDirectory(prefix="nodescope-gui-") as folder:
        # This directory starts empty. The benchmark process has no registered devices.
        env = {**os.environ, "LOCALAPPDATA": folder, "TEMP": folder, "TMP": folder}
        user = ctypes.windll.user32
        user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                             wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
        started = perf_counter_ns()
        process = subprocess.Popen([str(executable)], cwd=folder, env=env)
        window = None
        try:
            deadline = monotonic() + 45
            while monotonic() < deadline and process.poll() is None:
                window = window_for_process(process)
                if window and user.SendMessageTimeoutW(window, 0, 0, 0, 2, 200, None):
                    return round((perf_counter_ns() - started) / 1e6, 3)
                sleep(.005)
            raise RuntimeError("The instrumented application did not display a responsive main window.")
        finally:
            if window:
                user.PostMessageW(window, 0x0010, 0, 0)
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                process.wait(timeout=5)


class MemoryVault:
    def __init__(self):
        self.values = {}

    def get_password(self, service, account):
        return self.values.get((service, account))

    def set_password(self, service, account, value):
        self.values[service, account] = value

    def delete_password(self, service, account):
        del self.values[service, account]


def input_sample(source, count, collide, keys):
    # A separate invisible Win32 desktop isolates keyboard focus from real users,
    # other test windows and notifications. No switch of the interactive desktop.
    user = ctypes.windll.user32
    user.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p,
                                    wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    user.CreateDesktopW.restype = wintypes.HANDLE
    user.SetThreadDesktop.argtypes = [wintypes.HANDLE]
    desktop = user.CreateDesktopW(f"NodeScopeBench{os.getpid()}", None, None, 0, 0x01FF, None)
    if not desktop or not user.SetThreadDesktop(desktop):
        raise ctypes.WinError()
    sys.path.insert(0, str(source))
    import tkinter as tk
    from nodescope.app import Dashboard
    from nodescope.dialogs import DeviceDialog
    from nodescope.storage import Store

    ctypes.windll.user32.SetProcessDPIAware()
    with ExitStack() as stack:
        work = stack.enter_context(tempfile.TemporaryDirectory(prefix="nodescope-keys-"))
        store = Store(work, backend=MemoryVault())
        for index in range(count):
            device = store.save(host=f"192.0.2.{index + 1}", name=f"Test {index + 1}",
                                username="fixture", password="local fixture")
        # Network latency is outside the UI thread and should not affect this comparison.
        stack.enter_context(patch("nodescope.polling.Polling.refresh", return_value=None))
        root = tk.Tk()
        app = Dashboard(root, store)
        stack.callback(app.close)
        deadline = monotonic() + 15
        while not app.ready or app.store_busy:
            if monotonic() > deadline:
                raise TimeoutError("could not load local fixture")
            root.update()
            sleep(.002)
        # Populate the credential display in versions that support it. Both
        # versions use the same simulated accounts; fixture setup is untimed.
        if hasattr(store, "read_credential"):
            for record in app.polling.devices.values():
                app.polling.states[record.id].credential = store.read_credential(
                    record.id, expected_device=record)
            app._render()
        root.update()
        app.add()
        form = next(w for w in root.winfo_children() if isinstance(w, DeviceDialog))
        entry = form.fields["password"]
        root.update()
        root.after_cancel(app.drain_timer)
        root.after_cancel(app.tick_timer)
        def changed():
            state = app.polling.states[device.id]
            state.ping = not state.ping
            return {device.id}
        stack.enter_context(patch.object(app.polling, "collect", side_effect=changed))
        samples = []
        for i in range(keys + 12):
            if i % 12 == 0:
                entry.delete(0, "end")
            previous = entry.get()
            # The OS may have a different foreground window between samples.
            # Restore the benchmark field before starting the clock.
            if root.focus_get() != entry:
                entry.focus_force()
            root.update()
            char = "abcd"[i % 4]
            started = perf_counter_ns()
            entry.event_generate(f"<KeyPress-{char}>", when="tail", state=0)
            entry.event_generate(f"<KeyRelease-{char}>", when="tail", state=0)
            if collide:
                # Model a key arriving while the GUI has already dispatched its results callback.
                app._drain()
                root.after_cancel(app.drain_timer)
            root.update()
            entry.update_idletasks()
            elapsed = (perf_counter_ns() - started) / 1e6
            if entry.get() != previous + char:
                raise RuntimeError(f"Keystroke failed at index {i}; field focused={root.focus_get() == entry}, "
                                   f"expected length={len(previous)+1}, actual length={len(entry.get())}.")
            if i >= 12:
                samples.append(round(elapsed, 3))
            sleep(.015)
        form.cancel()
        return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="version's source directory")
    parser.add_argument("--exe", type=Path, help="version's extracted executable")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--runs", type=int, default=9, help="recorded launches or processes per input scenario")
    parser.add_argument("--keys", type=int, default=36, help="recorded keystrokes in each input process")
    parser.add_argument("--worker", choices=["idle2", "refresh2", "refresh64"], help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.platform != "win32" or args.runs < 1 or args.keys < 1:
        parser.error("Run on Windows with positive sample counts.")
    if args.worker:
        result = input_sample(args.source.resolve(), 64 if args.worker == "refresh64" else 2,
                              args.worker != "idle2", args.keys)
        print(json.dumps(result))
        return
    if not (args.source or args.exe) or not args.output:
        parser.error("Specify --exe and/or --source, plus --output.")
    result = {"platform": platform.platform(), "python": platform.python_version(), "runs": args.runs}
    def record(name, samples):
        result[name] = summary(samples)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(name, result[name]["median_ms"], result[name]["p95_ms"], flush=True)
    if args.exe:
        executable = args.exe.resolve(strict=True)
        result["exe_sha256"] = hashlib.sha256(executable.read_bytes()).hexdigest()
        launch_sample(executable)  # discard first launch; measure repeat opens under warm file cache
        record("launch", [launch_sample(executable) for _ in range(args.runs)])
    if args.source:
        import tkinter
        result["tk_version"] = tkinter.TkVersion
        for scenario in ("idle2", "refresh2", "refresh64"):
            samples = []
            for _ in range(args.runs):
                output = subprocess.check_output(
                    [sys.executable, __file__, "--worker", scenario, "--source", str(args.source.resolve()),
                     "--keys", str(args.keys)], text=True, timeout=90,
                )
                samples.extend(json.loads(output))
            record(scenario, samples)


if __name__ == "__main__":
    main()
