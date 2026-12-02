"""Fake-backed Wayland keymap/session boundary for the optional backend.

This module defines the compositor-owned evidence contract only. It does not
load libwayland, connect to a compositor, read global input, or synthesize
keys. A future native adapter must supply the same bounded source callbacks.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from threading import Lock

from .dispatcher import MAX_GENERATION
from .x11_tapping import XINPUT_QUERY_TIMEOUT_MAX


class WaylandKeymapError(ValueError):
    """Raised when compositor-owned keymap evidence is malformed or stale."""


@dataclass(frozen=True, slots=True)
class WaylandSeatBinding:
    """One explicitly selected compositor client, seat and runtime lifetime."""

    instance: str
    lifetime: str
    client: str
    seat: str


@dataclass(frozen=True, slots=True)
class WaylandKeymapSnapshot:
    """Immutable keymap evidence delivered for one selected Wayland seat."""

    instance: str
    lifetime: str
    client: str
    seat: str
    generation: int
    fingerprint: str
    evdev_codes: tuple[tuple[str, tuple[int, ...]], ...]
    captured_at: float


class WaylandKeymapMonitor:
    """Own one compositor-provided keymap stream without global input access.

    ``source`` is intentionally injected. It must expose ``start(timeout)``
    returning a snapshot, ``wait_for_change(timeout)`` returning a snapshot or
    ``None``, and ``close()``. A native Wayland adapter is not part of this
    boundary; tests use a private fake source.
    """

    def __init__(self, binding: WaylandSeatBinding, *, source):
        if type(binding) is not WaylandSeatBinding:
            raise TypeError("selected Wayland seat binding required")
        self._validate_text(binding.instance, "runtime instance")
        self._validate_text(binding.lifetime, "runtime lifetime")
        self._validate_text(binding.client, "Wayland client identity")
        self._validate_text(binding.seat, "Wayland seat identity")
        if not all(callable(getattr(source, method, None))
                   for method in ("start", "wait_for_change", "close")):
            raise TypeError("startable Wayland keymap source required")
        self._binding = binding
        self._source = source
        self._lock = Lock()
        self._started = False
        self._closed = False
        self._current: WaylandKeymapSnapshot | None = None
        self._retirement_reason: str | None = None

    @property
    def binding(self) -> WaylandSeatBinding:
        return self._binding

    @property
    def current(self) -> WaylandKeymapSnapshot:
        with self._lock:
            if not self._started or self._closed or self._current is None:
                raise WaylandKeymapError("Wayland keymap monitor is unavailable")
            return self._current

    @property
    def retirement_reason(self) -> str | None:
        with self._lock:
            return self._retirement_reason

    def start(self, *, timeout: float = 1.0) -> WaylandKeymapSnapshot:
        self._validate_timeout(timeout)
        with self._lock:
            if self._started or self._closed:
                raise WaylandKeymapError("Wayland keymap monitor cannot be restarted")
        try:
            snapshot = self._validate_snapshot(self._source.start(timeout=timeout), first=True)
            with self._lock:
                if self._closed:
                    raise WaylandKeymapError("Wayland session retired during startup")
                self._current = snapshot
                self._started = True
                return snapshot
        except BaseException:
            self.close("Wayland keymap startup failed")
            raise

    def next_snapshot(self, *, timeout: float = 0.25) -> WaylandKeymapSnapshot | None:
        self._validate_timeout(timeout)
        with self._lock:
            if not self._started or self._closed or self._current is None:
                raise WaylandKeymapError("Wayland keymap monitor is unavailable")
        try:
            candidate = self._source.wait_for_change(timeout=timeout)
            if candidate is None:
                return None
            validated = self._validate_snapshot(candidate, first=False)
            with self._lock:
                if self._closed or self._current is None:
                    raise WaylandKeymapError("Wayland session retired during keymap change")
                if validated.generation <= self._current.generation:
                    raise WaylandKeymapError("Wayland keymap generation did not advance")
                self._current = validated
                return validated
        except BaseException:
            self.close("Wayland keymap change failed")
            raise

    def session_lost(self, reason: str = "Wayland session lost") -> None:
        """Retire the selected seat before any later snapshot can be consumed."""
        self.close(reason)

    def close(self, reason: str = "Wayland keymap monitor closed") -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._retirement_reason = reason
        try:
            self._source.close()
        except BaseException:
            # The selected lifetime is already retired; never reopen or retry it.
            pass

    def _validate_snapshot(self, snapshot, *, first: bool) -> WaylandKeymapSnapshot:
        if type(snapshot) is not WaylandKeymapSnapshot:
            raise WaylandKeymapError("Wayland source returned malformed keymap evidence")
        expected = (self._binding.instance, self._binding.lifetime,
                    self._binding.client, self._binding.seat)
        if (snapshot.instance, snapshot.lifetime, snapshot.client, snapshot.seat) != expected:
            raise WaylandKeymapError("Wayland keymap evidence crossed selected seat binding")
        if type(snapshot.generation) is not int or snapshot.generation < 1:
            raise WaylandKeymapError("Wayland keymap generation is invalid")
        if first and snapshot.generation != 1:
            raise WaylandKeymapError("Wayland keymap must start at generation one")
        if (type(snapshot.fingerprint) is not str or len(snapshot.fingerprint) != 64
                or any(char not in "0123456789abcdef" for char in snapshot.fingerprint)):
            raise WaylandKeymapError("Wayland keymap fingerprint is invalid")
        if type(snapshot.captured_at) not in (int, float) or not math.isfinite(snapshot.captured_at):
            raise WaylandKeymapError("Wayland keymap capture time is invalid")
        if type(snapshot.evdev_codes) is not tuple or not snapshot.evdev_codes:
            raise WaylandKeymapError("Wayland keymap has no resolved symbols")
        for symbol, codes in snapshot.evdev_codes:
            if (type(symbol) is not str or not symbol or len(symbol) > 64
                    or type(codes) is not tuple or not codes
                    or any(type(code) is not int or code < 0 for code in codes)):
                raise WaylandKeymapError("Wayland keymap contains malformed symbol codes")
        return snapshot

    @staticmethod
    def _validate_text(value: str, description: str) -> None:
        if (type(value) is not str or not value or len(value) > 256
                or not value.isprintable() or any(char.isspace() for char in value)):
            raise ValueError(f"bounded {description} required")

    @staticmethod
    def _validate_timeout(timeout) -> None:
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or not 0 < timeout <= XINPUT_QUERY_TIMEOUT_MAX):
            raise ValueError("bounded Wayland timeout required")
