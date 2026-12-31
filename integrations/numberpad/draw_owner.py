"""Offline selected-listener adapter. Never opens a device or grabs a pointer.

Only synthetic owners supply suppression, drain and restoration acknowledgements.
The lease token is an in-process identity, not peer authentication. A fixture must
call watchdog independently of input. There is deliberately no runtime factory.
"""

from .controlled_driver import ControlledDriver, SliceRefused, _normalized
from .controller import Outcome, State
from .dispatcher import MAX_GENERATION
from .draw_guardian import Guardian
from .gesture_gate import ABS_MT_SLOT, ABS_MT_TRACKING_ID, EV_ABS, EV_SYN
from .linux_contacts import TypeBContactSnapshot
from .observation_policy import _finite_time

_POSITION_X, _POSITION_Y = 53, 54
_DRAW_CODES = (ABS_MT_SLOT, ABS_MT_TRACKING_ID, _POSITION_X, _POSITION_Y)


class _SingleContact:
    """Reject ambiguous Type-B deltas before releasing a report to the client."""

    def __init__(self, slot):
        self.slot = slot
        self.contact_slot = None
        self.axes = set()
        self.lifting = False

    def accept(self, code, value):
        if code == ABS_MT_SLOT:
            self.slot = value
        elif code == ABS_MT_TRACKING_ID and value >= 0:
            if self.contact_slot is not None:
                return False
            self.contact_slot = self.slot
        elif self.lifting or self.contact_slot != self.slot:
            return False
        elif code == ABS_MT_TRACKING_ID:
            self.lifting = True
        else:
            self.axes.add(code)
        return True

    def report(self):
        if self.contact_slot is not None and len(self.axes) != 2:
            return False
        if self.lifting:
            self.contact_slot = None
            self.axes.clear()
            self.lifting = False
        return True


class DrawOwner:
    """Use the selected driver's one lock, event source and contact gate."""

    LEASE_SECONDS = 1.0
    MAX_FRAMES = 64
    MAX_FIELDS = 128

    def __init__(self, driver: ControlledDriver, *, bootstrap=None):
        if type(driver) is not ControlledDriver:
            raise TypeError('exact ControlledDriver required')
        self._driver = driver
        self._lock = driver._lock
        self._bootstrap = bootstrap
        self._token = None
        self._grant = None
        self._last_generation = 0
        self._deadline = None
        self._frames = []
        self._partial = []
        self._contact = None
        self._last_input = float('-inf')
        with self._lock:
            driver._check_mutation()
            if (driver._drawing is not None or driver._bootstrap_owner is not bootstrap
                    or (bootstrap is not None and not bootstrap._ready)
                    or driver.dispatcher.query().state is not State.DISABLED):
                raise SliceRefused('drawing requires one idle selected driver')
            driver._drawing = self

    def _owns_lock(self):
        return self._driver._owns_lock()

    @property
    def recovering(self):
        with self._lock:
            return self._driver._legacy_blocked and self._deadline is None

    def _check_snapshot(self, snapshot):
        driver = self._driver
        driver._check_producer_admission()
        current = driver.dispatcher.query()
        conflicts = driver._memory.get('_controlled_conflicting_keys_down')
        slots = driver._memory.get('abs_mt_slot_numpad_key')
        now = driver._clock()
        if (type(snapshot) is not TypeBContactSnapshot
                or (snapshot.instance, snapshot.lifetime, snapshot.device) != (
                    driver.dispatcher.instance, driver.selection.lifetime, driver.selection.touchpad_device)
                or not _finite_time(now) or not self._last_input < snapshot.captured_at <= now
                or now - snapshot.captured_at > self.LEASE_SECONDS
                or snapshot.tracking_ids != (-1,) * driver.selection.slot_count
                or snapshot.touch != (0 if driver.selection.reports_touch else None)
                or driver.contacts.closing or driver._closing or driver._faulted or not driver._identity_valid()
                or driver.adapter.uncertain or driver.adapter.closing or driver.ledger.faulted
                or driver.ledger.closing or driver.ledger.owned_keys or driver._command_active
                or driver._pending is not None or current.busy or current.state is not State.DISABLED
                or driver._memory.get('numlock') is not False or driver._memory.get('is_idled') is not False
                or type(conflicts) is not int or conflicts != 0 or slots is None
                or len(slots) != driver.selection.slot_count or any(key is not None for key in slots)):
            raise SliceRefused('DRAW requires a fresh, clean selected owner snapshot')

    def _sync(self, snapshot):
        self._driver.contacts.resynchronize(snapshot.tracking_ids, current_slot=snapshot.current_slot,
                                    touch=snapshot.touch)
        self._driver._baseline = 0
        self._driver._dirty = False

    def _valid_grant(self, generation, deadline):
        now = int(self._driver._clock() * 1_000_000_000)
        return (type(generation) is int and generation > 0 and type(deadline) is int
                and now < deadline <= now + int(Guardian.LEASE_SECONDS * 1_000_000_000))

    def extend_grant(self, token, generation, deadline):
        """Only a live guardian may extend its bound, independently of client ACKs."""
        with self._lock:
            self._require(token)
            if (self.recovering or self._grant is None or not self._valid_grant(generation, deadline)
                    or generation != self._grant[0] or deadline <= self._grant[1]):
                self._interrupt()
                raise SliceRefused('invalid guardian renewal')
            self._grant = (generation, deadline)

    def _fence_numeric_requests(self, *, entering):
        driver = self._driver
        # Numeric remains disabled across Draw. Invalidate commands and poller
        # observations even though their visible before/after state is identical.
        current = driver.dispatcher.query()
        required = 2 if entering else 1  # Reserve room for the return to Pointer.
        if max(current.generation, driver._runtime_revision, driver._configuration_revision) > MAX_GENERATION - required:
            raise SliceRefused('insufficient revision capacity for DRAW transition')
        result = driver.dispatcher.reconcile_from_trusted_driver(State.DISABLED, current.generation)
        if result.outcome is not Outcome.APPLIED_UNVERIFIED:
            raise SliceRefused('cannot invalidate numeric requests')
        # A detached preference read carries only configuration_revision, not
        # the dispatcher generation. Expire that token without changing values.
        driver._configuration_revision += 1
        driver._advance_runtime()

    def start_draw(self, snapshot, *, suppressed, grant=None):
        """Enter only from idle Pointer, never by implicitly disabling Numeric."""
        with self._lock:
            self._driver._check_mutation()
            if self._driver._bootstrap_owner is not self._bootstrap or (
                    self._bootstrap is not None and grant is None):
                raise SliceRefused('bootstrapped drawing requires a guardian grant')
            self._check_snapshot(snapshot)
            if (suppressed is not True or self._driver._dirty or self._driver._baseline != 0
                    or self._driver.contacts.active_contacts != 0):
                raise SliceRefused('unconfirmed suppression or busy input')
            if grant is not None and (type(grant) is not tuple or len(grant) != 2
                                      or not self._valid_grant(*grant)
                                      or grant[0] <= self._last_generation):
                raise SliceRefused('invalid initial guardian grant')
            self._fence_numeric_requests(entering=True)
            if grant is not None:
                self._last_generation = grant[0]
            self._grant = grant
            self._sync(snapshot)
            self._driver._legacy_blocked = True
            self._token = object()
            self._deadline = self._driver._clock() + self.LEASE_SECONDS
            self._contact = _SingleContact(snapshot.current_slot)
            self._partial.append((ABS_MT_SLOT, snapshot.current_slot))
            return self._token

    def _interrupt(self):
        self._deadline = None
        self._partial.clear()
        self._frames.clear()
        self._contact = None
        self._driver.contacts.invalidate()
        self._driver._baseline = None
        self._last_input = self._driver._clock()

    def suppression_lost(self):
        """Owner-side revocation, independent of client messages or contact input."""
        with self._lock:
            if self._driver._legacy_blocked:
                self._interrupt()

    def watchdog(self):
        """Owner tick: expiry cannot be reversed by a late heartbeat."""
        with self._lock:
            if self._deadline is None:
                return
            try:
                self._driver._check_producer_admission()
            except SliceRefused:
                self._interrupt()
                return
            now = self._driver._clock()
            if (not _finite_time(now) or now >= self._deadline or not self._driver._identity_valid()
                    or (self._grant is not None and int(now * 1_000_000_000) >= self._grant[1])
                    or self._driver.contacts.requires_resynchronization or self._driver.contacts.closing):
                self._interrupt()

    def _require(self, token):
        if token is None or token is not self._token:
            raise SliceRefused('stale DRAW session')
        self.watchdog()

    def deadline_ns(self, token):
        """The current lease boundary, not a fresh lease based on delivery time."""
        with self._lock:
            self._require(token)
            if self.recovering:
                raise SliceRefused('DRAW recovery required')
            local = int(self._deadline * 1_000_000_000)
            return local if self._grant is None else min(local, self._grant[1])

    def renew(self, token):
        with self._lock:
            self._require(token)
            if self.recovering:
                raise SliceRefused('DRAW recovery required')
            self._deadline = self._driver._clock() + self.LEASE_SECONDS

    def stop_draw(self, token):
        with self._lock:
            self._require(token)
            self._interrupt()

    def restore_pointer(self, token, snapshot, *, drained, restored):
        """Synthetic acknowledgements only; never retry or replay held input."""
        with self._lock:
            self._require(token)
            if not self.recovering or drained is not True or restored is not True:
                raise SliceRefused('unconfirmed DRAW recovery')
            self._check_snapshot(snapshot)
            self._fence_numeric_requests(entering=False)
            self._sync(snapshot)
            self._driver._memory['abs_mt_slot_value'] = snapshot.current_slot
            self._token = None
            self._driver._legacy_blocked = False

    def take_frames(self, token):
        """Detach bounded ABS fields. Each tuple ends at one implicit SYN_REPORT."""
        with self._lock:
            self._require(token)
            if self.recovering:
                raise SliceRefused('discard unfinished ink')
            frames = tuple(self._frames)
            self._frames.clear()
            return frames

    def _capture(self, fields):
        kind, code, value = fields
        self._driver._feed(fields)
        if self._driver.contacts.requires_resynchronization:
            self._interrupt()
        elif kind == EV_ABS and code in _DRAW_CODES:
            if len(self._partial) >= self.MAX_FIELDS or not self._contact.accept(code, value):
                self._interrupt()
            else:
                self._partial.append((code, value))
        elif kind == EV_SYN:
            if (not self._contact.report() or self._driver.contacts.active_contacts not in (0, 1)
                    or len(self._frames) >= self.MAX_FRAMES):
                self._interrupt()
            else:
                self._frames.append(tuple(self._partial))
                self._partial.clear()

    def _consume_locked(self, event):
        """Return true when Draw or recovery owns this event, before legacy effects."""
        self._last_input = self._driver._clock()
        if not self._driver._legacy_blocked:
            return False
        self.watchdog()
        try:
            if not self.recovering:
                self._capture(_normalized(event))
        except BaseException:
            self._interrupt()
            raise
        return True
