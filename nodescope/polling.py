"""Run independent ping and SSH checks without blocking the Tk event loop."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from queue import Empty, SimpleQueue
from time import time

from .monitor import ProbeResult, ping_host, probe_device
from .storage import Credential


@dataclass
class LiveState:
    ping: bool | None = None
    ping_time: float | None = None
    probe: ProbeResult | None = None
    probe_time: float | None = None
    credential: Credential | None = field(default=None, repr=False)


class Polling:
    def __init__(self, store):
        self.store = store
        self.devices = {}
        self.states = {}
        self._versions = {}
        self._pending = {}
        self._events = SimpleQueue()
        self._ping_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ping")
        self._ssh_pool = ThreadPoolExecutor(max_workers=5, thread_name_prefix="ssh")
        self._credential_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vault")

    def set_device(self, device):
        previous = self.devices.get(device.id)
        old_state = self.states.get(device.id)
        self._invalidate(device.id)
        self.devices[device.id] = device
        self.states[device.id] = (LiveState(ping=old_state.ping, ping_time=old_state.ping_time)
                                  if previous and previous.host == device.host else LiveState())

    def forget(self, device_id):
        self._invalidate(device_id)
        self.devices.pop(device_id, None)
        self.states.pop(device_id, None)

    def _invalidate(self, device_id):
        self._versions[device_id] = self._versions.get(device_id, 0) + 1
        for kind in ("ping", "ssh", "credential"):
            future = self._pending.pop((device_id, kind), None)
            if future:
                future.cancel()

    def refresh(self, device_ids=None, manual=False):
        for device_id in self.devices if device_ids is None else device_ids:
            device = self.devices[device_id]
            self._submit(device, "ping", self._ping_pool, ping_host, device.host)
            state = self.states[device_id]
            if state.probe and state.probe.status == "credential_error" and not manual:
                continue
            if (device_id, "ssh") not in self._pending:
                self._submit(device, "credential", self._credential_pool, self._read, device,
                             state.credential, manual)

    def _read(self, device, previous, manual):
        value = self.store.read_credential(device.id, expected_device=device,
                                           cached=None if manual else previous)
        return value, manual

    def _credential_ready(self, device, state, future):
        try:
            credential, manual = future.result()
        except (RuntimeError, ValueError, OSError) as error:
            state.credential = None
            state.probe = ProbeResult(status="credential_error", message=str(error))
            return
        rotated = state.credential != credential
        state.credential = credential
        status = state.probe.status if state.probe else None
        if status in {"untrusted", "host_key_changed"}:
            return
        if status in {"auth_error", "dependency_error"} and not manual and not rotated:
            return
        self._submit(device, "ssh", self._ssh_pool, probe_device, device,
                     credential.password, device.fingerprint or None)

    def _submit(self, device, kind, pool, operation, *args):
        key = (device.id, kind)
        if key in self._pending:
            return
        version = self._versions[device.id]
        future = pool.submit(operation, *args)
        self._pending[key] = future
        future.add_done_callback(lambda result: self._events.put((key, version, result)))

    def collect(self):
        changed = set()
        while True:
            try:
                (device_id, kind), version, future = self._events.get_nowait()
            except Empty:
                return changed
            if version != self._versions.get(device_id):
                continue
            self._pending.pop((device_id, kind), None)
            state = self.states[device_id]
            if kind == "credential":
                self._credential_ready(self.devices[device_id], state, future)
                changed.add(device_id)
                continue
            try:
                result = future.result()
            except Exception:
                result = None if kind == "ping" else ProbeResult(
                    status="connection_error", message="采集失败，请检查设备连接后刷新。"
                )
            if kind == "ping":
                state.ping, state.ping_time = result, time()
            else:
                state.probe, state.probe_time = result, time()
            changed.add(device_id)

    @property
    def busy(self):
        return bool(self._pending)

    def close(self):
        for pool in (self._ping_pool, self._ssh_pool, self._credential_pool):
            pool.shutdown(wait=False, cancel_futures=True)
        self.states.clear()
