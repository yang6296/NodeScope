"""Build the macOS Python source launcher archive on any build host."""

from pathlib import Path
import stat
import zipfile


def main():
    root = Path(__file__).resolve().parents[1]
    files = {
        "NodeScope.command": root / "scripts/macos/NodeScope.command",
        "README.md": root / "scripts/macos/README.md",
        "main.py": root / "main.py",
        "requirements.txt": root / "requirements.txt",
        "assets/nodescope.png": root / "assets/nodescope.png",
    }
    for path in sorted((root / "nodescope").glob("*.py")):
        files[f"nodescope/{path.name}"] = path

    dest = root / "dist/NodeScope-macOS-source.zip"
    dest.parent.mkdir(exist_ok=True)
    pending = dest.with_suffix(".zip.tmp")
    with zipfile.ZipFile(pending, "w") as archive:
        for name, path in files.items():
            data = path.read_bytes()
            executable = name.endswith(".command")
            if executable:
                data = data.replace(b"\r\n", b"\n")
            entry = zipfile.ZipInfo(f"NodeScope/{name}")
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
            archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
    pending.replace(dest)
    print(dest)


if __name__ == "__main__":
    main()
