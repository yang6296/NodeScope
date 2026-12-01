"""Archive the complete Windows executable directory produced by NodeScope.spec."""

from pathlib import Path
import zipfile


def main():
    dist = Path(__file__).resolve().parents[1] / "dist"
    bundle = dist / "NodeScope"
    if not (bundle / "NodeScope.exe").is_file() or not (bundle / "_internal").is_dir():
        raise SystemExit("请先使用 NodeScope.spec 构建 Windows 应用目录。")
    destination = dist / "NodeScope-Windows-x64.zip"
    pending = destination.with_suffix(".zip.tmp")
    with zipfile.ZipFile(pending, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for file in sorted(bundle.rglob("*")):
            if file.is_file():
                archive.write(file, file.relative_to(dist))
    pending.replace(destination)
    print(destination)


if __name__ == "__main__":
    main()
