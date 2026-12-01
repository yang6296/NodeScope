"""Run independent ping and SSH checks without blocking the Tk event loop."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from queue import Empty, SimpleQueue
from time import time

from .monitor import ProbeResult, ping_host, probe_device


@dataclass
class LiveState:
    ping: bool | None = None
    ping_time: float | None = None
    probe: ProbeResult | None = None
    probe_time: float | None = None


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
        for kind in ("ping", "ssh"):
            future = self._pending.pop((device_id, kind), None)
            if future:
                future.cancel()

    def refresh(self, device_ids=None, manual=False):
        for device_id in self.devices if device_ids is None else device_ids:
            device = self.devices[device_id]
            self._submit(device, "ping", self._ping_pool, ping_host, device.host)
            previous = self.states[device_id].probe
            # A bad saved password must never trigger repeated login attempts.
            if previous and previous.status in {"untrusted", "host_key_changed"}:
                continue
            if previous and previous.status in {"auth_error", "credential_error", "dependency_error"} and not manual:
                continue
            self._submit(device, "ssh", self._ssh_pool, self._probe, device)

    def _probe(self, device):
        try:
            password = self.store.password(device.id, expected_device=device)
        except (ValueError, RuntimeError) as error:
            return ProbeResult(status="credential_error", message=str(error))
        return probe_device(device, password, trusted_fingerprint=device.fingerprint or None)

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
        for pool in (self._ping_pool, self._ssh_pool):
            pool.shutdown(wait=False, cancel_futures=True)
