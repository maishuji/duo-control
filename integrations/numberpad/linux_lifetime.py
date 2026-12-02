"""Read-only Linux kobject-uevent lifetime watcher for selected input devices.

The watcher subscribes to kernel uevents and permanently retires the selected
lifetime on matching add/remove events or monitor failure. It never discovers a
replacement, reopens an event node, or attempts hardware recovery. Stop reports
pending while the owned receive worker has not quiesced.
"""

import socket
from collections.abc import Callable
from threading import Event, Lock, Thread, current_thread

from .observation_producer import _wait_time
from .source_identity import DeviceIdentity

NETLINK_KOBJECT_UEVENT = 15
_UEVENT_GROUP = 1
_MAX_UEVENT_BYTES = 65536
_MAX_PATH_BYTES = 4096


class LinuxInputLifetimeMonitor:
    """Watch one immutable device identity set and retire it on hotplug evidence."""

    def __init__(self, devices: tuple[DeviceIdentity, ...], on_identity_lost: Callable[[], None], *,
                 watch_all_input: bool = False, socket_factory: Callable = socket.socket,
                 thread_factory: Callable = Thread):
        if (type(devices) is not tuple or not devices
                or any(type(device) is not DeviceIdentity for device in devices)
                or len(set(devices)) != len(devices)):
            raise ValueError("nonempty unique selected device identities required")
        if type(watch_all_input) is not bool:
            raise TypeError("watch_all_input must be bool")
        if not callable(on_identity_lost) or not callable(socket_factory) or not callable(thread_factory):
            raise TypeError("identity-loss callback and socket/thread factories required")
        self._devices = devices
        self._watch_all_input = watch_all_input
        self._on_identity_lost = on_identity_lost
        self._socket_factory, self._thread_factory = socket_factory, thread_factory
        self._mutex = Lock()
        self._stop = Event()
        self._quiescent = Event()
        self._quiescent.set()
        self._socket = None
        self._thread = None
        self._started = False
        self._retired = False

    @property
    def devices(self):
        """Return the immutable selected identity tuple monitored by this worker."""
        return self._devices

    @property
    def watch_all_input(self):
        """Whether any input-device add/remove event retires this owner."""
        return self._watch_all_input

    @property
    def active(self):
        """Whether the receive worker is live and has not retired this lifetime."""
        with self._mutex:
            return self._started and not self._retired and not self._stop.is_set()

    @property
    def retired(self):
        """Whether a relevant hotplug event or monitor failure was observed."""
        with self._mutex:
            return self._retired

    def start(self) -> bool:
        """Subscribe once; bind failure raises before any selected producer starts."""
        with self._mutex:
            if self._started or self._retired or self._stop.is_set():
                return False
            listener = self._socket_factory(socket.AF_NETLINK, socket.SOCK_DGRAM,
                                            NETLINK_KOBJECT_UEVENT)
            try:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 262144)
                listener.bind((0, _UEVENT_GROUP))
                listener.settimeout(0.2)
                worker = self._thread_factory(target=self._run, name="numberpad-input-lifetime",
                                              daemon=True)
                self._socket, self._thread, self._started = listener, worker, True
                self._quiescent.clear()
                worker.start()
            except BaseException:
                self._stop.set()
                self._socket = None
                self._quiescent.set()
                listener.close()
                raise
            return True

    @staticmethod
    def _fields(message: bytes):
        if type(message) is not bytes or not message or len(message) > _MAX_UEVENT_BYTES:
            raise ValueError("invalid bounded kernel uevent")
        try:
            fields = [part.decode("utf-8", "strict") for part in message.split(b"\x00") if part]
        except UnicodeDecodeError as error:
            raise ValueError("malformed kernel uevent encoding") from error
        parsed = {}
        for field in fields:
            if "=" not in field:
                continue
            key, value = field.split("=", 1)
            if key in {"ACTION", "DEVPATH", "SUBSYSTEM"}:
                if key in parsed:
                    raise ValueError("duplicate kernel uevent identity field")
                parsed[key] = value
        devpath = parsed.get("DEVPATH", "")
        if (not devpath.startswith("/devices/") or len(devpath) > _MAX_PATH_BYTES
                or ".." in devpath.split("/") or "\x00" in devpath):
            raise ValueError("invalid kernel uevent device path")
        return parsed

    def _matches(self, devpath):
        if self._watch_all_input:
            return True
        for device in self._devices:
            expected = device.sysfs_path.removeprefix("/sys")
            if devpath == expected or devpath.startswith(expected.rstrip("/") + "/"):
                return True
        return False

    def _retire_once(self):
        with self._mutex:
            if self._retired:
                return
            self._retired = True
            self._stop.set()
        try:
            self._on_identity_lost()
        except Exception:  # noqa: BLE001 -- Lifetime stays retired even if notification fails.
            pass

    def _run(self):
        try:
            while not self._stop.is_set():
                try:
                    listener = self._socket
                    if listener is None:
                        raise OSError("lifetime monitor socket is unavailable")
                    message = listener.recv(_MAX_UEVENT_BYTES)
                except TimeoutError:
                    continue
                except OSError:
                    if not self._stop.is_set():
                        self._retire_once()
                    return
                fields = self._fields(message)
                if (fields.get("SUBSYSTEM") == "input"
                        and fields.get("ACTION") in {"add", "remove"}
                        and self._matches(fields["DEVPATH"])):
                    self._retire_once()
                    return
        except Exception:  # noqa: BLE001 -- Unparseable monitor input retires rather than assumes stability.
            self._retire_once()
        finally:
            with self._mutex:
                listener = self._socket
                self._socket = None
            if listener is not None:
                try:
                    listener.close()
                except OSError:
                    pass
            self._quiescent.set()

    def stop(self, timeout: float = 0) -> bool:
        """Close the monitor and wait only for its worker; never claims cancellation."""
        timeout = _wait_time(timeout)
        self._stop.set()
        with self._mutex:
            listener, worker = self._socket, self._thread
        if listener is not None:
            try:
                listener.close()
            except OSError:
                pass
        if current_thread() is worker:
            return self._quiescent.is_set()
        return self._quiescent.wait(timeout)
