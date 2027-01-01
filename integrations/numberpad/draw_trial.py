"""One-shot, injected DRAW trial. No physical syscall binding or service launcher.

The fixture's evidence includes independent suppression and release observations.
Linux has no EVIOCGRAB readback ioctl. A successful write is never that evidence.
"""
from dataclasses import dataclass, replace
from typing import Protocol

from .controlled_driver import SliceRefused
from .draw_guardian import Guardian, PadSnapshot, State
from .gesture_gate import BTN_TOUCH
from .linux_contacts import BorrowedContactReader
from .observation_policy import _finite_time
from .source_identity import DeviceIdentity

# Linux x86_64 _IOW('E', 0x90, int); passed only to an injected mock.
EVIOCGRAB = 0x40044590


class EvdevOps(Protocol):
    def open(self, device: DeviceIdentity) -> object: ...
    def identity(self, handle) -> tuple[DeviceIdentity, str, int, bool]: ...
    def evidence(self, handle) -> tuple[int, bool, bool, bool]:
        """Input revision, queue drained, independent verification, exclusive."""
        ...
    def read(self, handle) -> tuple[int, int, int]: ...
    def ioctl(self, handle, request, arg, mutate=False) -> int: ...
    def close(self, handle) -> None: ...


class EvdevCandidate:
    """Adapt one opaque fake handle to Guardian. Never reopen on identity loss."""

    def __init__(self, ops: EvdevOps, device, lifetime, slots, reports_touch):
        if (type(device) is not DeviceIdentity or not lifetime or type(lifetime) is not str
                or type(reports_touch) is not bool):
            raise ValueError('explicit trial identity and capabilities required')
        self.ops, self.device, self.lifetime = ops, device, lifetime
        self._expected = (device, lifetime, slots, reports_touch)
        self._reader = BorrowedContactReader(slots, ops.ioctl)
        self.handle = self._client = self.slot = None
        self._boundary = True
        self._generation = 0

    @property
    def present(self):
        return self.handle is not None and self.ops.identity(self.handle) == self._expected

    def _evidence(self):
        if not self.present:
            raise SliceRefused('lost trial identity')
        revision, drained, verified, exclusive = self.ops.evidence(self.handle)
        if (type(revision) is not int or revision < 0 or type(drained) is not bool
                or verified is not True or type(exclusive) is not bool):
            raise SliceRefused('unverified device evidence')
        return revision, drained, exclusive

    @property
    def grabbed(self):
        return self._evidence()[2]

    def owns(self, client):
        return self._client is client and self.grabbed

    def snapshot(self):
        first = self._evidence()
        if not first[1] or not self._boundary:
            return None
        handle, reader = self.handle, self._reader
        slots = reader.read_slots(handle)
        slot = reader.read_current_slot(handle)
        keys = reader.read_keys(handle)
        if (slots != reader.read_slots(handle) or slot != reader.read_current_slot(handle)
                or keys != reader.read_keys(handle) or first != self._evidence()):
            return None
        down = frozenset(i for i in range(len(keys) * 8) if keys[i // 8] & (1 << (i % 8)))
        if self._expected[3] and ((BTN_TOUCH in down) != any(i >= 0 for i in slots)):
            return None
        return PadSnapshot(self.lifetime, first[0], slot, slots, down, True)

    def current(self, evidence):
        return self._boundary and self._evidence() == (evidence.revision, True, self._client is not None)

    def _change(self, acquire):
        result = self.ops.ioctl(self.handle, EVIOCGRAB, int(acquire))
        if type(result) is not int or result != 0 or self.grabbed is not acquire:
            raise SliceRefused('unconfirmed exclusive transition')

    def grab(self, client):
        before = self.snapshot()
        if before is None or not before.idle or not self.current(before):
            raise SliceRefused('not at an idle acquisition boundary')
        self._change(True)
        self.acquisition = before
        self.slot = before.slot
        self._client = client
        self._generation += 1
        return self._generation

    def input(self, event, *, protected):
        if not protected or not self.grabbed:
            raise SliceRefused('unprotected trial input')
        self._boundary = event == (0, 0, 0)

    def release(self, client, evidence):
        if not self.owns(client) or not evidence.idle or evidence != self.snapshot():
            return False
        self._change(False)
        self._client = None
        return self.snapshot() == evidence


@dataclass(frozen=True)
class Baseline:
    device: DeviceIdentity
    session: str
    driver: str
    running: bool
    pointer: bool
    tapping: bool
    principal: str
    unit: str
    restart_policy: str
    source: str
    configuration: str
    enabled: bool
    owners: int
    lifetime: str


OUTPUTS = ('motion', 'click', 'gesture', 'numeric', 'activation')
OPERATIONS = frozenset({'mock-stop', 'mock-draw', 'mock-return'})


@dataclass(frozen=True)
class OwnerRevision:
    instance: str
    generation: int

    def valid(self):
        return (type(self.instance) is str and bool(self.instance.strip())
                and type(self.generation) is int and 0 <= self.generation < 2**64)


@dataclass(frozen=True)
class PointerReply:
    challenge: object
    owner: OwnerRevision
    device: DeviceIdentity
    lifetime: str
    session: str
    mode: str
    busy: bool


@dataclass(frozen=True)
class TrialScope:
    """An injected test expectation, never an OS credential or owner consent."""
    expected: Baseline
    original: OwnerRevision
    build: str
    operations: frozenset[str]
    expires: float


class OutputObserver(Protocol):
    def sample(self, challenge: object, *, probe: bool) -> tuple[object, str, tuple[int, ...]]:
        """Cumulative mock counters; probe exercises each synthetic output sink."""
        ...


class ServiceOps(Protocol):
    def quiescent(self) -> bool: ...
    def baseline(self) -> Baseline: ...
    def owner(self) -> OwnerRevision | None: ...
    def relinquish(self, baseline: Baseline, original: OwnerRevision) -> bool: ...
    def restore(self, baseline: Baseline, challenge: object) -> PointerReply: ...


class TrialHandoff:
    """Single serialized fixture transaction. Never undo an uncertain mutation."""

    def __init__(self, service: ServiceOps, pad: EvdevCandidate, *, clock, scope: TrialScope, build: str,
                 outputs: OutputObserver, keeper_pidfd=None):
        self.service, self.pad, self.clock = service, pad, clock
        self.scope, self.build, self.outputs = scope, build, outputs
        self.suppression_failed = False
        self.keeper_pidfd = keeper_pidfd
        self.guardian = None
        self._used = self.unknown = self.restored = False

    def _matches_owner(self, expected: OwnerRevision):
        observed = self.service.owner()
        return type(observed) is OwnerRevision and observed.valid() and observed == expected

    def _sample(self, *, probe=False):
        challenge = object()
        reply = self.outputs.sample(challenge, probe=probe)
        if (type(reply) is not tuple or len(reply) != 3 or reply[0] is not challenge
                or reply[1] != self.pad.lifetime or type(reply[2]) is not tuple
                or len(reply[2]) != len(OUTPUTS)
                or any(type(n) is not int or n < 0 for n in reply[2])):
            raise SliceRefused('unverified output observer')
        return reply[2]

    def _positive_control(self):
        before = self._sample()
        after = self._sample(probe=True)
        if after != tuple(n + 1 for n in before):
            raise SliceRefused('missing positive output control')
        return after

    def _check_outputs(self):
        try:
            clean = self._sample() == self._quiet
        except (OSError, ValueError, TypeError, SliceRefused):
            clean = False
        if not clean:
            # Keep draining the sole handle. A successful handback must never
            # erase a failed suppression verdict.
            self.suppression_failed = True
            self.guardian.revoke()

    def _now(self):
        now = self.clock()
        if not _finite_time(now) or now < self._last:
            raise SliceRefused('invalid trial clock')
        self._last = now
        return now

    def start(self):
        if self._used:
            raise SliceRefused('one-shot trial already consumed')
        self._used = True
        self._last = 0
        self.before = b = self.service.baseline()
        scope = self.scope
        if (type(b) is not Baseline or b.device != self.pad.device or b.lifetime != self.pad.lifetime
                or any(type(v) is not str or not v.strip() for v in
                       (b.session, b.driver, b.principal, b.unit, b.restart_policy,
                        b.source, b.configuration, self.build))
                or b.restart_policy != 'no' or b.running is not True or b.pointer is not True or type(b.tapping) is not bool
                or b.enabled is not True or type(b.owners) is not int or b.owners != 1
                or type(scope) is not TrialScope or scope.expected != b or scope.build != self.build
                or type(scope.original) is not OwnerRevision or not scope.original.valid()
                or not self._matches_owner(scope.original)
                or type(scope.operations) is not frozenset or scope.operations != OPERATIONS
                or not _finite_time(scope.expires) or self._now() + 35 > scope.expires):
            raise SliceRefused('unverified trial scope or baseline')
        self.stopped = replace(b, running=False, owners=0)
        try:
            self._quiet = self._positive_control()
        except (OSError, ValueError, TypeError) as exc:
            raise SliceRefused('unavailable output observer') from exc
        if (self.service.baseline() != b or not self._matches_owner(scope.original)
                or self._now() + 35 > scope.expires):
            raise SliceRefused('preflight evidence expired')
        self._end = self._last + 30
        try:
            if self.service.relinquish(self.before, scope.original) is not True:
                raise SliceRefused('unconfirmed original owner exit')
            self._check_service()
            if self._now() >= self._end:
                raise SliceRefused('admission expired')
            self.pad.handle = self.pad.ops.open(self.pad.device)
            if self.pad.handle is None or isinstance(self.pad.handle, int):
                raise SliceRefused('only opaque test handles are accepted')
            self.guardian = Guardian(self.pad, clock=self.clock, expires=self._end,
                                     keeper_pidfd=self.keeper_pidfd)
            generation = self.guardian.acquire()
            evidence = self.pad.snapshot()
            self._check_outputs()
            if (self.suppression_failed or self._now() >= self._end
                    or evidence != self.pad.acquisition):
                self.guardian.revoke()
                raise SliceRefused('unsafe acquisition; quarantine required')
            return generation
        except (OSError, ValueError, TypeError, SliceRefused) as exc:
            if self.guardian is None or self.guardian.state != State.QUARANTINE:
                self._invalidate()
            raise SliceRefused('trial admission failed') from exc

    def _invalidate(self):
        if self.guardian is not None:
            self.guardian.invalidate()
        self.unknown = True

    def _check_service(self):
        if self.service.baseline() != self.stopped or self.service.owner() is not None:
            raise SliceRefused('trial session or service changed')

    def abort(self):
        if self.guardian is not None and not (self.unknown or self.restored):
            self.guardian.revoke()
            self.poll()

    def poll(self):
        if self.guardian is None or self.unknown or self.restored:
            return None
        try:
            self._check_service()
            if self.pad.handle is None:
                self._return_owner()
                return None
            try:
                event = self.pad.ops.read(self.pad.handle)
            except BlockingIOError:
                event = None
            self._check_outputs()
            if self._now() >= self._end:
                self.guardian.revoke()
            if event is not None:
                generation = self.guardian.route(event)
                if generation is not None:
                    return generation, event
            self.guardian.tick()
            if self.guardian.state == State.UNKNOWN:
                self.unknown = True
            elif self.guardian.state == State.POINTER:
                self._check_outputs()
                self._check_service()
                self.pad.ops.close(self.pad.handle)
                self.pad.handle = None
                self._return_deadline = min(self._now() + 5, self.scope.expires)
                self._return_owner()
        except (OSError, ValueError, TypeError, SliceRefused):
            self._invalidate()
        return None

    def _return_owner(self):
        if self._now() >= self._return_deadline:
            raise SliceRefused('handback evidence expired')
        if self.service.quiescent() is not True:
            return
        self._check_service()
        # Configuration equality alone does not establish that the
        # returning owner acknowledged Pointer for this handoff.
        if self._now() >= self._return_deadline:
            raise SliceRefused('handback evidence expired')
        challenge = object()
        reply = self.service.restore(self.before, challenge)
        if (type(reply) is not PointerReply or reply.challenge is not challenge
                or type(reply.owner) is not OwnerRevision or not reply.owner.valid()
                or reply.owner.instance == self.scope.original.instance
                or reply.device != self.before.device or reply.lifetime != self.before.lifetime
                or reply.session != self.before.session or reply.mode != 'Pointer'
                or reply.busy is not False):
            raise SliceRefused('unconfirmed returned owner')
        self._check_return(reply.owner)
        self._positive_control()
        self._check_return(reply.owner)
        self.restored = True

    def _check_return(self, owner):
        if (self.service.baseline() != self.before or not self._matches_owner(owner)
                or self._now() >= self._return_deadline):
            raise SliceRefused('returned state changed')
