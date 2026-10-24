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
                 read_touchpad: Callable, *, clock: Callable[[], float]):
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
        except Exception:  # noqa: BLE001 -- Provider failures become explicit ERROR evidence.
            return self._error()

    def __call__(self, *, timeout):
        timeout = _wait_time(timeout, positive=True)
        numlock, numlock_at = self._read(self._readers[0], self._devices[0], timeout)
        touchpad, touchpad_at = self._read(self._readers[1], self._devices[1], timeout)
        return SourceReadings(numlock, touchpad, min(numlock_at, touchpad_at))
