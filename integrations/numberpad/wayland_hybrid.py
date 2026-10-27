"""Hybrid Wayland keymap/Linux-contact runtime boundary.

Wayland supplies compositor-owned keymap evidence; the selected Linux type-B
provider supplies identity-bound contacts. This module composes those sources
without creating a surface, reading global pointer events, or becoming a second
NumberPad writer.
"""

from __future__ import annotations

from dataclasses import dataclass
from threading import Lock

from .controlled_driver import SliceRefused
from .linux_contacts import TypeBContactSnapshot
from .wayland_backend import WaylandKeymapError, WaylandKeymapMonitor, WaylandKeymapSnapshot


@dataclass(frozen=True, slots=True)
class WaylandHybridSnapshot:
    """One coherent published keymap/contact generation."""

    epoch: int
    keymap: WaylandKeymapSnapshot
    contacts: TypeBContactSnapshot


class WaylandHybridRuntime:
    """Compose selected Wayland keymap and Linux contact owners safely."""

    def __init__(self, keymap_monitor: WaylandKeymapMonitor, *, contact_provider,
                 quiescence_gate, monitor_factory=None):
        if type(keymap_monitor) is not WaylandKeymapMonitor:
            raise TypeError("selected Wayland keymap monitor required")
        if not callable(contact_provider) or not callable(quiescence_gate):
            raise TypeError("contact provider and quiescence gate required")
        if monitor_factory is not None and not callable(monitor_factory):
            raise TypeError("Wayland monitor factory must be callable")
        self._monitor = keymap_monitor
        self._contact_provider = contact_provider
        self._quiescence_gate = quiescence_gate
        self._monitor_factory = monitor_factory
        self._lock = Lock()
        self._started = False
        self._retired = False
        self._epoch = 0
        self._current: WaylandHybridSnapshot | None = None
        self._pending_keymap: WaylandKeymapSnapshot | None = None
        self._retirement_reason: str | None = None

    @property
    def current(self) -> WaylandHybridSnapshot:
        with self._lock:
            if not self._started or self._retired or self._current is None:
                raise SliceRefused("Wayland hybrid runtime is unavailable")
            return self._current

    @property
    def retired(self) -> bool:
        with self._lock:
            return self._retired

    @property
    def retirement_reason(self) -> str | None:
        with self._lock:
            return self._retirement_reason

    def start(self, *, timeout: float = 1.0) -> WaylandHybridSnapshot:
        with self._lock:
            if self._started:
                raise SliceRefused("Wayland hybrid runtime cannot be restarted")
        try:
            keymap = self._monitor.start(timeout=timeout)
            contacts = self._read_contacts(timeout)
            self._require_all_up(contacts)
            if not self._quiescence_gate():
                raise SliceRefused("Wayland hybrid startup crossed a non-quiescent owner")
            with self._lock:
                if self._retired:
                    raise SliceRefused("Wayland hybrid runtime retired during startup")
                self._epoch = 1
                self._current = WaylandHybridSnapshot(self._epoch, keymap, contacts)
                self._started = True
                return self._current
        except BaseException:
            self._retire("Wayland hybrid startup failed")
            raise

    def refresh(self, *, timeout: float = 0.25) -> WaylandHybridSnapshot | None:
        with self._lock:
            if not self._started or self._retired or self._current is None:
                raise SliceRefused("Wayland hybrid runtime is unavailable")
        try:
            keymap = self._monitor.next_snapshot(timeout=timeout)
            if keymap is not None:
                with self._lock:
                    if self._retired:
                        raise SliceRefused("Wayland hybrid runtime retired during keymap change")
                    self._pending_keymap = keymap
            with self._lock:
                keymap = self._pending_keymap
            if keymap is None:
                return None
            contacts = self._read_contacts(timeout)
            self._require_all_up(contacts)
            if not self._quiescence_gate():
                raise SliceRefused("Wayland layout publication requires a quiescent owner")
            with self._lock:
                if self._retired or self._current is None:
                    raise SliceRefused("Wayland hybrid runtime retired during refresh")
                self._epoch += 1
                self._current = WaylandHybridSnapshot(self._epoch, keymap, contacts)
                self._pending_keymap = None
                return self._current
        except WaylandKeymapError:
            self._retire("Wayland keymap evidence failed")
            raise

    def session_lost(self, reason: str = "Wayland session lost") -> None:
        """Stop publication admission before the compositor source is closed."""
        self._monitor.session_lost(reason)
        self._retire(reason)

    def recover_after_session_loss(self, drain, *, timeout: float = 1.0):
        """Recover only with a complete owner-confirmed drain and fresh monitor."""
        with self._lock:
            if not self._retired:
                raise SliceRefused("Wayland hybrid runtime has no lost session to recover")
        if not callable(drain) or drain() is not True:
            raise SliceRefused("Wayland session recovery requires a complete drain")
        if self._monitor_factory is None:
            raise SliceRefused("Wayland session recovery requires a fresh monitor factory")
        monitor = self._monitor_factory()
        if type(monitor) is not WaylandKeymapMonitor:
            raise SliceRefused("Wayland monitor factory returned the wrong owner")
        try:
            keymap = monitor.start(timeout=timeout)
            contacts = self._read_contacts(timeout)
            self._require_all_up(contacts)
            if not self._quiescence_gate():
                raise SliceRefused("Wayland recovery crossed a non-quiescent owner")
            with self._lock:
                self._monitor = monitor
                self._pending_keymap = None
                self._epoch += 1
                self._current = WaylandHybridSnapshot(self._epoch, keymap, contacts)
                self._retired = False
                self._retirement_reason = None
                return self._current
        except BaseException:
            monitor.close("Wayland recovery failed")
            raise

    def close(self, reason: str = "Wayland hybrid runtime closed") -> None:
        self._retire(reason)

    def _read_contacts(self, timeout):
        contacts = self._contact_provider(timeout=timeout)
        if type(contacts) is not TypeBContactSnapshot:
            raise SliceRefused("Wayland contact provider returned malformed evidence")
        binding = self._monitor.binding
        if (contacts.instance, contacts.lifetime) != (binding.instance, binding.lifetime):
            raise SliceRefused("Wayland contact evidence crossed selected runtime lifetime")
        return contacts

    @staticmethod
    def _require_all_up(contacts):
        if any(value >= 0 for value in contacts.tracking_ids):
            raise SliceRefused("Wayland publication requires an authoritative all-up contact snapshot")

    def _retire(self, reason):
        with self._lock:
            if self._retired:
                return
            self._retired = True
            self._pending_keymap = None
            self._retirement_reason = reason
        self._monitor.close(reason)
