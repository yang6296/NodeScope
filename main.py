import sys
import tempfile
import time
import tkinter as tk

from nodescope.app import Dashboard


def main():
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    if sys.argv[1:] == ["--smoke-test"]:
        import paramiko
        from nodescope.storage import Store, _native_vault

        root.withdraw()
        _native_vault()
        with tempfile.TemporaryDirectory() as directory:
            ui = Dashboard(root, Store(directory))
            try:
                deadline = time.monotonic() + 5
                while not ui.ready and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                if not ui.ready:
                    raise RuntimeError("设备列表启动自检超时。")
            finally:
                ui.close()
        return
    Dashboard(root)
    root.mainloop()


if __name__ == "__main__":
    main()
