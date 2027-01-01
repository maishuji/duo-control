"""Offline containment for guardian loss. Opens no device and forwards nothing.

An evdev grab belongs to an open file description, not to a process. A keeper
inherits the guardian's own description, so the grab outlives the guardian. It
must never read while the guardian lives: both would consume the same queue.
"""
from enum import Enum, auto
from select import POLLERR, POLLIN, POLLNVAL, poll

from .controlled_driver import SliceRefused
from .gesture_gate import EV_SYN, SYN_REPORT


class KeeperState(Enum):
    STANDBY = auto()
    DRAINING = auto()
    RELEASED = auto()
    UNKNOWN = auto()


class Keeper:
    """Dormant until the guardian exits, then discards input until a full lift."""

    def __init__(self, pad, client, guardian_pidfd):
        self.pad = pad
        self._client = client
        self._lifetime = pad.lifetime
        self._guardian = poll()
        self._guardian.register(guardian_pidfd, POLLIN)
        self._reported = False
        self.state = KeeperState.STANDBY

    def may_read(self):
        """Permit reads only after proven guardian exit, never on a poll error."""
        if self.state == KeeperState.STANDBY:
            for _, events in self._guardian.poll(0):
                proven = events & POLLIN and not events & (POLLERR | POLLNVAL)
                self.state = KeeperState.DRAINING if proven else KeeperState.UNKNOWN
        if self.state == KeeperState.DRAINING and self.pad.lifetime != self._lifetime:
            self.state = KeeperState.UNKNOWN
        return self.state == KeeperState.DRAINING

    def discard(self, event):
        """Account for one inherited event without passing it to anyone."""
        if not self.may_read():
            raise SliceRefused('keeper may not read')
        try:
            self.pad.input(event, protected=True)
        except (SliceRefused, ValueError, TypeError):
            self.state = KeeperState.UNKNOWN
            return
        self._reported |= event == (EV_SYN, SYN_REPORT, 0)

    def tick(self):
        # The guardian may have died inside a frame it had already read. Only a
        # report consumed here proves a boundary, even if every contact is up.
        if not self.may_read() or not self._reported:
            return
        evidence = self.pad.snapshot()
        if evidence is None or not evidence.idle or not self.pad.current(evidence):
            return
        released = (evidence.lifetime == self._lifetime
                    and self.pad.release(self._client, evidence))
        # Uncertain release is terminal. Keep the reference; never retry.
        self.state = KeeperState.RELEASED if released else KeeperState.UNKNOWN
