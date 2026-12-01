"""Local device metadata and native OS credential storage."""

from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace as dataclass_replace


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    host: str
    port: int
    username: str
    fingerprint: str = ""


class CredentialCleanupError(RuntimeError):
    """A metadata commit succeeded but retiring its old secret needs a retry."""

    def __init__(self, committed_device: Device | None):
        super().__init__("设备列表已更新。旧凭据清理失败，解锁系统凭据库后再次修改设备即可重试。")
        self.committed_device = committed_device


def connection_fields(host: str, port: int | str, username: str) -> tuple[str, int, str]:
    host = host.strip()
    username = username.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError("请输入有效的 IPv4 或 IPv6 地址。") from None
    zone = getattr(address, "scope_id", None)
    if zone is not None and not re.fullmatch(r"[A-Za-z0-9_.-]+", zone):
        raise ValueError("IPv6 网络接口标识只能使用字母、数字、点、下划线和连字符。")
    if not re.fullmatch(r"[0-9]{1,5}", str(port).strip()) or not 1 <= int(port) <= 65535:
        raise ValueError("SSH 端口须为 1 至 65535 之间的整数。")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}", username):
        raise ValueError("SSH 用户名须为 1 至 64 位，可使用字母、数字、点、下划线和连字符。")
    return str(address), int(port), username


def config_directory() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Local") / "NodeScope"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "NodeScope"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "NodeScope"


def _write_json(path: Path, value) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}-", delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _native_vault():
    try:
        if sys.platform == "win32":
            from keyring.backends.Windows import WinVaultKeyring

            backend = WinVaultKeyring()
            backend.persist = "local machine"
        elif sys.platform == "darwin":
            from keyring.backends.macOS import Keyring

            backend = Keyring()
        else:
            raise RuntimeError("Unsupported platform")
        # The backend checks native library availability when priority is read.
        _ = backend.priority
        return backend
    except Exception:
        raise RuntimeError("系统凭据库不可用，请检查 keyring 安装及系统凭据库访问权限。") from None


@dataclass(frozen=True)
class _Entry:
    device: Device
    slot: str


@dataclass(frozen=True)
class Credential:
    slot: str
    password: str = field(repr=False)


class Store:
    def __init__(self, directory: str | Path | None = None, *, backend=None):
        self.directory = Path(directory) if directory is not None else config_directory()
        self.path = self.directory / "devices.json"
        self._journal = self.directory / "credentials-pending.json"
        self._mutex = threading.RLock()
        self._backend = backend
        self._index_version = None
        self._credential_index = {}

    @contextmanager
    def _locked(self):
        # Independent app windows must see each other's latest commit.
        try:
            with self._mutex:
                self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                with (self.directory / "devices.lock").open("a+b") as lock:
                    lock.seek(0)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(lock, fcntl.LOCK_EX)
                    # Closing the file releases its OS-level lock on either platform.
                    yield
        except OSError as error:
            raise RuntimeError("无法读写设备配置，请检查用户配置目录的访问权限。") from error

    def _read(self) -> dict[str, _Entry]:
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (ValueError, UnicodeError) as error:
            raise RuntimeError("设备配置文件损坏。") from error
        try:
            if doc["version"] != 1 or not isinstance(doc["devices"], list):
                raise ValueError
            entries = {}
            for row in doc["devices"]:
                slot = row["credential_id"]
                device = Device(**{key: row[key] for key in Device.__dataclass_fields__})
                if not re.fullmatch(r"[a-f0-9]{32}", slot) or device.id in entries:
                    raise ValueError
                connection_fields(device.host, device.port, device.username)
                entries[device.id] = _Entry(device, slot)
            return entries
        except (AttributeError, TypeError, KeyError, ValueError) as error:
            raise RuntimeError("设备配置格式无效或版本不受支持。") from error

    def _write(self, entries: dict[str, _Entry]) -> None:
        rows = [dict(asdict(e.device), credential_id=e.slot) for e in entries.values()]
        _write_json(self.path, {"version": 1, "devices": rows})

    def _credential(self, operation: str, slot: str, *args):
        if self._backend is None:
            self._backend = _native_vault()
        try:
            method = getattr(self._backend, operation)
            return method(f"NodeScope SSH/{slot}", "ssh", *args)
        except Exception:
            raise RuntimeError("无法访问系统凭据库，请解锁凭据库并允许 NodeScope 访问。") from None

    def _cleanup(self, entries: dict[str, _Entry]) -> None:
        # A crash may occur between a keychain write and the atomic JSON commit.
        # The journal contains only slot IDs. The active metadata decides which
        # credential to keep, so cleanup is safe on either side of the commit.
        if not self._journal.exists():
            return
        try:
            slots = json.loads(self._journal.read_text(encoding="utf-8"))
            if not isinstance(slots, list) or not all(
                isinstance(s, str) and re.fullmatch(r"[a-f0-9]{32}", s) for s in slots
            ):
                raise ValueError
        except ValueError as error:
            raise RuntimeError("凭据清理记录损坏。") from error
        live = {e.slot for e in entries.values()}
        for slot in slots:
            if slot not in live and self._credential("get_password", slot) is not None:
                self._credential("delete_password", slot)
        self._journal.unlink()

    def _commit(self, entries, before: _Entry | None, after: _Entry | None, password) -> None:
        slots = [e.slot for e in (before, after) if e is not None]
        _write_json(self._journal, slots)
        try:
            if after is not None:
                self._credential("set_password", after.slot, password)
            updated = entries.copy()
            if before is not None and after is None:
                del updated[before.device.id]
            if after is not None:
                updated[after.device.id] = after
            self._write(updated)
        except Exception:
            self._cleanup(entries)
            raise
        try:
            self._cleanup(updated)
        except (OSError, RuntimeError) as error:
            raise CredentialCleanupError(after.device if after else None) from error

    @staticmethod
    def _entry(entries, device_id: str, expected_device: Device | None = None) -> _Entry:
        if device_id not in entries:
            raise ValueError("该设备已被删除。")
        entry = entries[device_id]
        if expected_device is not None:
            expected = (expected_device.id, expected_device.host, expected_device.port, expected_device.username)
            device = entry.device
            if expected != (device.id, device.host, device.port, device.username):
                raise ValueError("设备连接信息已更改，请重新连接。")
        return entry

    def list(self) -> list[Device]:
        with self._locked():
            return [e.device for e in self._read().values()]

    def save(
        self, *, name: str = "", host: str, username: str, port: int | str = 22,
        password: str | None = None, device_id: str | None = None
    ) -> Device:
        host, port, username = connection_fields(host, port, username)
        name = name.strip() or host
        if len(name) > 120 or not name.isprintable():
            raise ValueError("设备名称须在 120 字以内，且不能包含控制字符。")
        if password == "" or (device_id is None and password is None):
            raise ValueError("请输入设备的 SSH 密码。")
        with self._locked():
            entries = self._read()
            self._cleanup(entries)
            before = self._entry(entries, device_id) if device_id is not None else None
            fingerprint = ""
            if before and (before.device.host, before.device.port) == (host, port):
                fingerprint = before.device.fingerprint
            device = Device(device_id or uuid.uuid4().hex, name, host, port, username, fingerprint)
            if password is None:
                entries[device.id] = _Entry(device, before.slot)
                self._write(entries)
            else:
                self._commit(entries, before, _Entry(device, uuid.uuid4().hex), password)
            return device

    def password(self, device_id: str, *, expected_device: Device | None = None) -> str:
        return self.read_credential(device_id, expected_device=expected_device).password

    def read_credential(self, device_id: str, *, expected_device: Device | None = None,
                        cached: Credential | None = None) -> Credential:
        with self._locked():
            # A poll of N devices shares one parsed index. save/delete/trust
            # still read fresh data; their atomic replace changes the file ID.
            try:
                stat = self.path.stat()
                version = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            except FileNotFoundError:
                version = None
            if self._index_version != version:
                self._credential_index = self._read()
                self._index_version = version
            entry = self._entry(self._credential_index, device_id, expected_device)
            if expected_device is not None and entry.device.fingerprint != expected_device.fingerprint:
                raise ValueError("设备信任的 SSH 主机指纹已更改，请重新连接。")
            # Every password change creates a new slot. Check the latest disk
            # snapshot before reusing a secret, including after other app windows edit it.
            if cached is not None and cached.slot == entry.slot:
                return cached
            password = self._credential("get_password", entry.slot)
            if password is None:
                raise RuntimeError("系统凭据库中没有该设备的密码，请编辑设备并重新输入。")
            return Credential(entry.slot, password)

    def delete(self, device_id: str) -> None:
        with self._locked():
            entries = self._read()
            self._cleanup(entries)
            before = self._entry(entries, device_id)
            # A locked vault should be reported before changing the device list.
            self._credential("get_password", before.slot)
            self._commit(entries, before, None, None)

    def trust(
        self, device_id: str, fingerprint: str, *, expected_device: Device | None = None,
        replace: bool = False
    ) -> Device:
        if not fingerprint or not fingerprint.isprintable():
            raise ValueError("SSH 主机指纹无效。")
        with self._locked():
            entries = self._read()
            entry = self._entry(entries, device_id, expected_device)
            current = entry.device.fingerprint
            if current and current != fingerprint and not (replace and expected_device == entry.device):
                raise ValueError("设备已保存的 SSH 主机指纹与本次连接不匹配。")
            if current == fingerprint:
                return entry.device
            updated = dataclass_replace(entry.device, fingerprint=fingerprint)
            entries[device_id] = _Entry(updated, entry.slot)
            self._write(entries)
            return updated
