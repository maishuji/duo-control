"""Offline exclusivity model. No input descriptors, OS grabs or deployed backend.

A single guardian event loop owns the simulated client throughout acquisition,
forwarding and quarantine. Driver processes only receive detached event values.
"""
from dataclasses import dataclass
from enum import Enum, auto
from select import POLLIN, poll
from time import monotonic

from .controlled_driver import SliceRefused
from .gesture_gate import (ABS_MT_SLOT, ABS_MT_TRACKING_ID, EV_ABS, EV_KEY, EV_SYN, SYN_DROPPED,
                           SYN_REPORT)
from .observation_policy import _finite_time


class State(Enum):
    POINTER = auto()
    ACQUIRING = auto()
    DRAW = auto()
    QUARANTINE = auto()
    UNKNOWN = auto()


@dataclass(frozen=True)
class PadSnapshot:
    lifetime: int
    revision: int
    slot: int
    contacts: tuple[int, ...]
    keys: frozenset[int]
    drained: bool

    @property
    def idle(self):
        return (self.drained and self.contacts and all(contact == -1 for contact in self.contacts)
                and not self.keys
                and type(self.slot) is int and 0 <= self.slot < len(self.contacts))


class DeliveredState:
    """Contacts and keys still held according to delivered events.

    Linux updates readable device state before it delivers the matching report.
    Releasing on readback alone would send that last report to another consumer.
    """

    def __init__(self):
        self.known = False

    def rebase(self, snapshot):
        self._slot = snapshot.slot
        self._held = {(EV_ABS, slot) for slot, contact in enumerate(snapshot.contacts) if contact != -1}
        self._held |= {(EV_KEY, key) for key in snapshot.keys}
        self.known = True

    def account(self, event):
        kind, code, value = event
        if (kind, code) == (EV_SYN, SYN_DROPPED):
            self.known = False
        if not self.known:
            return
        if (kind, code) == (EV_ABS, ABS_MT_SLOT):
            self._slot = value
        elif (kind, code) == (EV_ABS, ABS_MT_TRACKING_ID):
            (self._held.discard if value == -1 else self._held.add)((EV_ABS, self._slot))
        elif kind == EV_KEY:
            (self._held.add if value else self._held.discard)((EV_KEY, code))

    @property
    def idle(self):
        return self.known and not self._held


class SimulatedPad:
    """Two-slot fake device. Kernel state is separate from delivered reports."""

    def __init__(self):
        self.lifetime = 1
        self.present = self.readback = True
        self.contacts = [-1, -1]
        self.slot = 1
        self.keys = set()
        self.drained = True
        self.queued = 0
        self.outputs = dict(pointer=0, gesture=0, numeric=0)
        self.leaks = self.releases = 0
        self.fail_release = self.fail_verification = False
        self._client = None
        self._refs = self._revision = self._generation = 0

    @property
    def grabbed(self):
        return self._client is not None

    def owns(self, client):
        return self.present and self._client is client and self._refs == 1

    def duplicate(self):
        if not self.grabbed:
            raise SliceRefused('no simulated grab')
        self._refs += 1

    def close_reference(self):
        if not self._refs:
            raise SliceRefused('no simulated reference')
        self._refs -= 1
        if not self._refs:
            self._client = None

    def empty(self):
        return not self.queued

    def remove(self):
        self.present = False
        self._client = None
        self._refs = 0
        self.lifetime += 1

    def replace_device(self):
        self.remove()
        self.present = True

    def snapshot(self):
        if not self.present or not self.readback:
            return None
        return PadSnapshot(self.lifetime, self._revision, self.slot, tuple(self.contacts),
                         frozenset(self.keys), self.drained)

    def current(self, evidence):
        # Never validate a stale read by repeating the same cached query.
        return (self.present and evidence.lifetime == self.lifetime
                and evidence.revision == self._revision and self.drained and evidence.slot == self.slot
                and tuple(self.contacts) == evidence.contacts and self.keys == evidence.keys)

    def grab(self, client):
        before = self.snapshot()
        if self.grabbed or before is None or not before.idle or not self.current(before):
            raise SliceRefused('exclusive acquisition unavailable')
        self._client = client
        self._refs = 1
        self._generation += 1
        self._revision += 1
        return self._generation

    def release(self, client, evidence):
        # Compare and release in one simulated device operation. This atomicity
        # is NOT assumed for real evdev; no fallback write or automatic retry.
        if not self.owns(client) or not evidence.idle or not self.current(evidence):
            return False
        self.releases += 1
        if self.fail_release:
            return False
        self.close_reference()
        return not self.fail_verification and not self.grabbed and self.snapshot() == evidence

    def input(self, event, *, protected):
        if not self.present:
            return
        self._revision += 1
        if not self.grabbed:
            for consumer in self.outputs:
                self.outputs[consumer] += 1
            self.leaks += int(protected)
        kind, code, value = event
        self.drained = event == (EV_SYN, SYN_REPORT, 0)
        if kind == EV_ABS and code == ABS_MT_SLOT:
            if value not in (0, 1):
                raise SliceRefused('unknown simulated slot')
            self.slot = value
        elif kind == EV_ABS and code == ABS_MT_TRACKING_ID:
            if value < -1:
                raise SliceRefused('invalid simulated tracking ID')
            self.contacts[self.slot] = value
        elif kind == EV_KEY:
            if value:
                self.keys.add(code)
            else:
                self.keys.discard(code)


class Guardian:
    """One serialized simulated owner; a fresh acknowledgement admits each lease."""

    LEASE_SECONDS = 0.5

    def __init__(self, pad, *, clock=monotonic, expires=None,
                 policy_pidfd=None, keeper_pidfd=None):
        if expires is not None and not _finite_time(expires):
            raise SliceRefused('invalid guardian expiry')
        # The launcher keeps these pidfds open for the entire custodian lifetime.
        # The policy owns no copy of the pad. The keeper holds a dormant one, and
        # drawing without it would leave guardian loss uncontained.
        self._peers = poll()
        for pidfd in (policy_pidfd, keeper_pidfd):
            if pidfd is not None:
                self._peers.register(pidfd, POLLIN)
        self._limit = float('inf') if expires is None else expires
        self.pad = pad
        self._clock = clock
        self._lifetime = pad.lifetime
        self._client = object()
        self._delivered = DeliveredState()
        self.boundary_slot = None
        self.release_unverified = False  # The keeper must then not retry it.
        self._last = 0
        self._generation = self._deadline = None
        self.state = State.POINTER if pad.present and not pad.grabbed else State.UNKNOWN

    def _peer_lost(self):
        # Exit, hangup and descriptor errors all end this peer's lifetime.
        return bool(self._peers.poll(0))

    def _valid(self):
        return self.pad.lifetime == self._lifetime and self.pad.owns(self._client)

    def invalidate(self):
        """Permanently fence the generation when ownership cannot be verified."""
        self._generation = self._deadline = None
        self.state = State.UNKNOWN

    def acquire(self):
        now = self._clock()
        if (self.state != State.POINTER or self._peer_lost()
                or self.pad.lifetime != self._lifetime
                or not _finite_time(now) or now < self._last or now >= self._limit):
            raise SliceRefused('guardian not ready')
        self._generation = self.pad.grab(self._client)
        self._acquisition = self.pad.snapshot()
        if self._acquisition is not None:
            self._delivered.rebase(self._acquisition)
        self.boundary_slot = self.pad.slot
        self._last = now
        self._deadline = min(now + self.LEASE_SECONDS, self._limit)
        self.state = State.ACQUIRING
        if not self._valid():
            self.invalidate()
            raise SliceRefused('unverified acquisition')
        return self._generation

    def _check(self):
        now = self._clock()
        if self.state == State.UNKNOWN:
            return
        if not _finite_time(now) or now < self._last or self.pad.lifetime != self._lifetime:
            self.invalidate()
            return
        self._last = now
        if self.state == State.POINTER:
            if self.pad.grabbed or not self.pad.present:
                self.invalidate()
        elif not self._valid():
            self.invalidate()
        elif self._deadline is not None and (now >= self._deadline or self._peer_lost()):
            self.revoke()

    def ack(self, generation):
        self._check()
        if type(generation) is not int or generation != self._generation:
            return False
        if self.state == State.ACQUIRING:
            baseline = self.pad.snapshot()
            if (baseline is None or not baseline.idle or not self.pad.current(baseline)
                    or baseline != self._acquisition or baseline.slot != self.boundary_slot):
                self.revoke()
                return False
            self.state = State.DRAW
        # Acquisition readback may itself have consumed the remaining lease.
        self._check()
        if self.state != State.DRAW:
            return False
        self._deadline = min(self._last + self.LEASE_SECONDS, self._limit)
        return True

    def grant_deadline_ns(self, generation):
        """Export only the current grant, never a new deadline on a read."""
        self._check()
        if type(generation) is not int or generation != self._generation:
            raise SliceRefused('stale guardian generation')
        return int(self._deadline * 1_000_000_000)

    def revoke(self):
        """Fence late responses immediately, retaining the grab until recovery."""
        if self.state in (State.ACQUIRING, State.DRAW):
            self._generation = self._deadline = None
            self.state = State.QUARANTINE

    def route(self, event):
        """Never recover before accounting for the event currently being read."""
        self._check()
        try:
            self.pad.input(event, protected=self.state != State.POINTER)
        except (SliceRefused, ValueError, TypeError):
            self.invalidate()
            return None
        self._delivered.account(event)
        if self.state == State.ACQUIRING or (event[0] == EV_SYN and event != (EV_SYN, SYN_REPORT, 0)):
            self.revoke()
        return self._generation if self.state == State.DRAW else None

    def tick(self):
        self._check()
        if self.state != State.QUARANTINE:
            return
        try:
            self._recover()
        except OSError:  # The device failed or disappeared during the turn.
            self.invalidate()

    def _recover(self):
        evidence = self.pad.snapshot()
        if evidence is None:
            return
        if not self._delivered.known and evidence.drained:
            # After a dropped report, readback is the only remaining evidence.
            self._delivered.rebase(evidence)
        if not (evidence.idle and self._delivered.idle and self.pad.current(evidence)):
            return
        if evidence.lifetime != self._lifetime:
            self.invalidate()
            return
        self.release_unverified = True
        if not self.pad.release(self._client, evidence):
            self.invalidate()
            return
        self.release_unverified = False
        self.boundary_slot = evidence.slot
        self.state = State.POINTER
