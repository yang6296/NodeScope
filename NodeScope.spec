from pathlib import Path
import sys

root = Path(SPECPATH)
on_mac = sys.platform == "darwin"
icon = root / "assets" / ("nodescope.icns" if on_mac else "nodescope.ico")

analysis = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    datas=[(str(root / "assets" / "nodescope.png"), "assets")],
    excludes=["pytest", "IPython"],
)
archive = PYZ(analysis.pure)
options = dict(name="NodeScope", console=False, icon=str(icon), upx=False)

if on_mac:
    executable = EXE(archive, analysis.scripts, [], exclude_binaries=True, **options)
    directory = COLLECT(executable, analysis.binaries, analysis.datas, name="NodeScope", upx=False)
    bundle = BUNDLE(
        directory,
        name="NodeScope.app",
        icon=str(icon),
        bundle_identifier="app.nodescope.desktop",
        info_plist={
            "CFBundleDisplayName": "NodeScope",
            "CFBundleShortVersionString": "1.0.0",
            "CFBundleVersion": "1",
            "NSHighResolutionCapable": True,
            "NSLocalNetworkUsageDescription": "NodeScope 通过 ping 和 SSH 访问您添加的局域网设备。",
            "NSAppleEventsUsageDescription": "NodeScope 使用终端打开所选设备的 SSH 会话。",
        },
    )
else:
    executable = EXE(archive, analysis.scripts, analysis.binaries, analysis.datas, [], **options)
