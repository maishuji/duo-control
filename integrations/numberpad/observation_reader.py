"""Identity-bound composition for read-only NumberPad source providers.

This module supplies a boundary, not an operating-system provider. Callbacks must
perform bounded reads from the requested selected device and return the identity
that they actually verified. They run synchronously outside the owner's mutation
lock; this wrapper cannot interrupt a callback that violates its timeout.
"""

from collections.abc import Callable
from dataclasses import dataclass

from .observation_policy import Reading, _finite_time
from .observation_producer import SourceReadings, _wait_time
from .source_identity import DeviceIdentity


class IdentityLossError(RuntimeError):
    """A selected source no longer matches its bound physical lifetime."""


@dataclass(frozen=True, slots=True)
class ConflictEvidence:
    """All-keyboard held-key count bound to one exact selected lifetime/inventory."""

    instance: str
    lifetime: str
    devices: tuple[DeviceIdentity, ...]
    keys_down: int
    captured_at: float

    def __post_init__(self):
        if type(self.instance) is not str or not self.instance:
            raise ValueError("nonempty verified driver instance required")
        if type(self.lifetime) is not str or not self.lifetime:
            raise ValueError("nonempty verified selected lifetime required")
        if (type(self.devices) is not tuple or not self.devices
                or any(type(device) is not DeviceIdentity for device in self.devices)
                or len(set(self.devices)) != len(self.devices)):
            raise ValueError("nonempty unique keyboard identity inventory required")
        if type(self.keys_down) is not int or self.keys_down < 0:
            raise ValueError("nonnegative exact held-key count required")
        if not _finite_time(self.captured_at):
            raise ValueError("finite nonnegative evidence timestamp required")


@dataclass(frozen=True, slots=True)
class SourceEvidence:
    """One read-only status value and its verified driver/lifetime identity."""

    instance: str
    lifetime: str
    device: DeviceIdentity
    reading: Reading
    captured_at: float

    def __post_init__(self):
        if type(self.instance) is not str or not self.instance:
            raise ValueError("nonempty verified driver instance required")
        if type(self.lifetime) is not str or not self.lifetime:
            raise ValueError("nonempty verified selected lifetime required")
        if type(self.device) is not DeviceIdentity:
            raise TypeError("verified input DeviceIdentity required")
        if type(self.reading) is not Reading:
            raise TypeError("explicit Reading status required")
        if not _finite_time(self.captured_at):
            raise ValueError("finite nonnegative evidence timestamp required")


class IdentityBoundObservationReader:
    """Compose two bounded providers and reject evidence from another lifetime.

    Each provider receives the per-call timeout and must independently identify
    the source it read. A failed, malformed or mismatched result becomes ERROR
    for that source only; it is never converted to OFF. Successful timestamps
    retain the oldest evidence time for producer freshness checks.
    """

    def __init__(self, identity, keyboard_device: DeviceIdentity,
                 touchpad_device: DeviceIdentity, read_system_numlock: Callable,
                 read_touchpad: Callable, *, clock: Callable[[], float],
                 conflict_devices: tuple[DeviceIdentity, ...] | None = None,
                 read_conflicts: Callable | None = None,
                 on_identity_lost: Callable[[], None] | None = None,
                 lifetime_monitor=None):
        if (type(identity) is not tuple or len(identity) != 2
                or any(type(value) is not str or not value for value in identity)):
            raise ValueError("explicit (instance, selected lifetime) identity required")
        if (type(keyboard_device) is not DeviceIdentity
                or type(touchpad_device) is not DeviceIdentity
                or keyboard_device == touchpad_device):
            raise ValueError("distinct selected keyboard and touchpad identities required")
        if not callable(read_system_numlock) or not callable(read_touchpad) or not callable(clock):
            raise TypeError("two read-only providers and a trusted monotonic clock are required")
        self._identity = identity
        self._devices = (keyboard_device, touchpad_device)
        self._readers = (read_system_numlock, read_touchpad)
        if conflict_devices is not None and (type(conflict_devices) is not tuple or not conflict_devices
                or any(type(device) is not DeviceIdentity for device in conflict_devices)
                or len(set(conflict_devices)) != len(conflict_devices)):
            raise ValueError("exact unique physical keyboard inventory required")
        if read_conflicts is not None and not callable(read_conflicts):
            raise TypeError("conflict reader must be callable")
        if on_identity_lost is not None and not callable(on_identity_lost):
            raise TypeError("identity-loss retirement callback must be callable")
        self._on_identity_lost = on_identity_lost
        self.lifetime_monitor = lifetime_monitor
        self._conflict_devices = conflict_devices
        self._read_conflicts = read_conflicts
        self._clock = clock

    def _error(self):
        captured_at = self._clock()
        if not _finite_time(captured_at):
            raise ValueError("invalid trusted monotonic clock")
        return Reading.ERROR, captured_at

    def _read(self, reader, expected_device, timeout):
        try:
            evidence = reader(timeout=timeout)
            if type(evidence) is not SourceEvidence:
                return self._error()
            if ((evidence.instance, evidence.lifetime) != self._identity
                    or evidence.device != expected_device):
                return self._error()
            return evidence.reading, evidence.captured_at
        except IdentityLossError:
            self._retire_lost_identity()
            return self._error()
        except Exception:  # noqa: BLE001 -- Provider failures become explicit ERROR evidence.
            return self._error()

    def _retire_lost_identity(self):
        if self._on_identity_lost is not None:
            try:
                self._on_identity_lost()
            except Exception:  # noqa: BLE001 -- Retirement notification cannot become status evidence.
                pass

    def __call__(self, *, timeout):
        timeout = _wait_time(timeout, positive=True)
        numlock, numlock_at = self._read(self._readers[0], self._devices[0], timeout)
        touchpad, touchpad_at = self._read(self._readers[1], self._devices[1], timeout)
        conflicts = None
        conflict_at = None
        if self._read_conflicts is not None and self._conflict_devices is not None:
            try:
                evidence = self._read_conflicts(timeout=timeout)
                if (type(evidence) is ConflictEvidence
                        and (evidence.instance, evidence.lifetime) == self._identity
                        and evidence.devices == self._conflict_devices):
                    conflicts, conflict_at = evidence.keys_down, evidence.captured_at
            except IdentityLossError:
                self._retire_lost_identity()
            except Exception:  # noqa: BLE001 -- Missing conflict evidence stays unknown.
                pass
        timestamps = (numlock_at, touchpad_at)
        if conflict_at is not None:
            timestamps += (conflict_at,)
        return SourceReadings(numlock, touchpad, min(timestamps), conflicts)
