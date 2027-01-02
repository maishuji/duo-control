"""Offline containment for guardian loss. Opens no device and forwards nothing.

An evdev grab belongs to an open file description, not to a process. A keeper
inherits the guardian's own description, so the grab outlives the guardian. It
must never read while the guardian lives: both would consume the same queue.
"""
from enum import Enum, auto
from select import POLLERR, POLLIN, POLLNVAL, poll

from .controlled_driver import SliceRefused
from .draw_guardian import DeliveredState
from .gesture_gate import EV_SYN, SYN_REPORT


class KeeperState(Enum):
    STANDBY = auto()
    DRAINING = auto()
    RELEASED = auto()
    REMOVED = auto()
    UNKNOWN = auto()


class Keeper:
    """Dormant until the guardian exits, then discards input until a full lift."""

    def __init__(self, pad, client, guardian_pidfd):
        self.pad = pad
        self._client = client
        self._lifetime = pad.lifetime
        self._guardian = poll()
        self._guardian.register(guardian_pidfd, POLLIN)
        self._delivered = DeliveredState()
        self._reported = False
        self.state = KeeperState.STANDBY

    @property
    def ready(self):
        """True once inherited events are gone and a later lift can be recognized."""
        return self._delivered.known

    def may_read(self):
        """Permit reads only after proven guardian exit, never on a poll error."""
        if self.state not in (KeeperState.RELEASED, KeeperState.REMOVED) and not self.pad.present:
            self.state = KeeperState.REMOVED  # Its grab went with it.
        if self.state == KeeperState.STANDBY:
            for _, events in self._guardian.poll(0):
                proven = events & POLLIN and not events & (POLLERR | POLLNVAL)
                self.state = KeeperState.DRAINING if proven else KeeperState.UNKNOWN
        if self.state == KeeperState.DRAINING and self.pad.lifetime != self._lifetime:
            self.state = KeeperState.UNKNOWN
        return self.state == KeeperState.DRAINING

    def give_up(self):
        """End without a verified release: never read or try to release again."""
        self.state = KeeperState.UNKNOWN if self.pad.present else KeeperState.REMOVED

    def discard(self, event):
        """Account for one inherited event without passing it to anyone."""
        if not self.may_read():
            raise SliceRefused('keeper may not read')
        try:
            self.pad.input(event, protected=True)
        except (SliceRefused, ValueError, TypeError):
            self.state = KeeperState.UNKNOWN
            return
        self._delivered.account(event)
        self._reported |= event == (EV_SYN, SYN_REPORT, 0)

    def tick(self):
        if not self.may_read():
            return
        try:
            self._drain()
        except OSError:  # The device failed or disappeared during the turn.
            self.give_up()

    def _drain(self):
        evidence = self.pad.snapshot()
        if evidence is None:
            return
        if not self._delivered.known:
            # History is missing after takeover or a dropped report. Start from
            # readback once the backlog is gone. Readback may already include an
            # undelivered lift, so only a later report proves a boundary.
            if self.pad.empty():
                self._delivered.rebase(evidence)
                self._reported = False
            return
        if not (self._reported and evidence.idle and self._delivered.idle
                and self.pad.current(evidence)):
            return
        released = (evidence.lifetime == self._lifetime
                    and self.pad.release(self._client, evidence))
        # Uncertain release is terminal. Keep the reference; never retry.
        self.state = KeeperState.RELEASED if released else KeeperState.UNKNOWN
