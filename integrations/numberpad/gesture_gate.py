"""Unwired Linux type-B contact/frame -> one explicit gesture intent, stdlib only.

The owner MUST feed the entire selected device stream, in order, under the SAME
existing RLock used by input producers, OwnedKeyLedger and Mode3DriverAdapter.
slot_count comes from real ABS_MT_SLOT metadata (zero-based slots), reports_touch
from capabilities; neither has a model default. No listener, global key tracking,
legacy slot reset, callback, worker, Dispatcher query or I/O lives here.

After startup, truncation or SYN_DROPPED, ordinary events cannot restore knowledge.
The owner must drain/discard the lost stream through its recovery boundary, obtain
a COMPLETE coherent slot snapshot, current ABS_MT_SLOT and BTN_TOUCH when supported,
then resynchronize before feeding subsequent events. Snapshot acquisition/coherence is NOT provided
here. invalidate() also marks owner-detected truncation or input lifetime changes.

Recognition calls arm with an explicit desired bool, Dispatcher.instance and the
captured generation, NOT a deferred toggle. feed returns that immutable intent at
most once, at an authoritative all-up SYN_REPORT with known zero key counts. The
owner submits it ONCE to the shared Dispatcher; busy/stale/refused is discarded,
never refreshed/retried. Supply the current instance on every feed to cancel old
lifetimes. The chosen OFF-on / ON-off tapping policy remains exclusively in
Controller(DRIVER_MODE3) + Mode3DriverAdapter, not this gate.

The source observer must use active_contacts (int or None, never bool). Hold the
shared lock across owner bookkeeping/recognition/key-count sampling. A returned
intent is NOT an admission lease: the adapter must re-observe contacts and key
conflicts under that same lock at actual admission, including pending frames.
Closing only cancels/gates; it does not release keys or clean up hardware. This
module is not yet fed by the source and claims no installed-driver compatibility.
"""

from _thread import RLock
from dataclasses import dataclass

# Verified against Linux input-event-codes.h; callers normalize evdev objects.
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT, SYN_DROPPED = 0, 3
ABS_MT_SLOT, ABS_MT_TRACKING_ID, BTN_TOUCH = 47, 57, 330
MAX_SLOTS = 256  # Memory bound, not device metadata or a supported-model default.
MAX_GENERATION = (1 << 64) - 1


@dataclass(frozen=True, slots=True)
class GestureIntent:
    """Values to pass unchanged to Dispatcher.submit, with an owner callback."""

    enabled: bool
    instance: str
    generation: int

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise TypeError("enabled must be bool")
        if type(self.instance) is not str or not self.instance:
            raise ValueError("instance must be a nonempty Dispatcher identity string")
        if type(self.generation) is not int or not 0 <= self.generation <= MAX_GENERATION:
            raise ValueError("generation must be a uint64 integer, not bool")


class ContactGestureGate:
    """Bounded pending frame tracking, independent of legacy recognizer slots.

    arm returns True only for the first recognition in an unconsumed episode.
    Dirty-frame arming requires a previously committed active baseline AND pending
    active contacts. All-up must be committed, never an intermediate slot/key up.
    With a committed active baseline, transient all-up/new-down or direct contact
    replacement consumes recognition until authoritative all-up, even before the
    first arm. New episodes from committed all-up are not inhibited. IDs may be
    reused after that boundary. Recovery does not revive consumed intent.
    """

    def __init__(self, *, mutation_lock: RLock, slot_count: int, reports_touch: bool):
        if not isinstance(mutation_lock, RLock):
            raise TypeError("mutation_lock must be the driver's shared threading.RLock")
        if type(slot_count) is not int or not 1 <= slot_count <= MAX_SLOTS:
            raise ValueError("slot_count must be real metadata in 1..256, not bool")
        if type(reports_touch) is not bool:
            raise TypeError("reports_touch must be an explicit capability bool")
        self._lock = mutation_lock
        self._slot_count = slot_count
        self._reports_touch = reports_touch
        self._closing = False
        self._slots = [-1] * slot_count
        self._slot: int | None = None
        self._touch: int | None = None
        self._known = False
        self._dirty = False
        self._count = 0
        self._committed_count = 0
        self._used = False
        self._intent: GestureIntent | None = None
        self._intent_ids: frozenset[int] = frozenset()
        self._retired: set[int] = set()
        self._all_up_seen = False

    @property
    def active_contacts(self) -> int | None:
        """Return committed exact count, or None while dirty, lost or closing."""
        with self._lock:
            return self._count if self._known and not self._dirty and not self._closing else None

    @property
    def requires_resynchronization(self) -> bool:
        """Return whether contact knowledge is lost, not merely a pending frame."""
        with self._lock:
            return not self._known

    @property
    def closing(self) -> bool:
        """Read-only permanent admission gate; no hardware cleanup implied."""
        with self._lock:
            return self._closing

    def close_admission(self) -> None:
        """Permanently close and cancel, without callbacks, key release or I/O."""
        with self._lock:
            self._closing = True
            self._lose()

    def invalidate(self) -> None:
        """Cancel and lose knowledge on owner-detected truncation/lifetime loss."""
        with self._lock:
            self._lose()

    def resynchronize(self, tracking_ids: tuple[int, ...], *, current_slot: int,
                      touch: int | None = None) -> None:
        """Replace knowledge from a complete coherent owner snapshot; cancel intent.

        Exactly slot_count IDs: -1 up, 0..INT_MAX active and unique. Supported
        BTN_TOUCH requires integer 0/1 consistent with ANY active slot; otherwise
        omit touch. current_slot must be the authoritative ABS_MT_SLOT integer in
        0..slot_count-1 from the same coherent snapshot; it is never guessed.
        Malformed snapshots raise and remain lost. This is a trusted recovery
        boundary, not a way to reset recognizer slots.
        """
        with self._lock:
            if self._closing:
                return
            self._cancel()
            self._known = False
            if (type(current_slot) is not int or not 0 <= current_slot < self._slot_count
                    or type(tracking_ids) is not tuple or len(tracking_ids) != self._slot_count
                    or any(not self._valid_id(value) for value in tracking_ids)
                    or not self._coherent(tracking_ids, touch)):
                self._lose()
                raise ValueError("resync requires a valid current slot, complete unique IDs "
                                 "and coherent BTN_TOUCH capability")
            self._slots = list(tracking_ids)
            self._count = sum(value >= 0 for value in tracking_ids)
            self._committed_count = self._count
            self._touch = touch
            self._slot = current_slot
            self._known = True
            self._dirty = False
            self._all_up_seen = self._count == 0
            if self._count == 0:
                self._used = False

    def arm(self, enabled: bool, instance: str, generation: int) -> bool:
        """Capture the first explicit intent while known active; never recompute it.

        A differing dispatcher instance cancels the first intent, not replaces it.
        A malformed request raises; it cannot overwrite an already captured one.
        """
        with self._lock:
            intent = GestureIntent(enabled, instance, generation)
            if self._intent is not None and self._intent.instance != instance:
                self._cancel()
            if (self._closing or not self._known or not self._committed_count
                    or not self._count or self._used):
                return False
            self._intent = intent
            self._intent_ids = frozenset(value for value in self._slots if value >= 0)
            self._used = True
            return True

    def feed(self, event_type: int, code: int, value: int, *, instance: str,
             owned_keys_down: int | None, conflicting_keys_down: int | None) -> GestureIntent | None:
        """Feed ONE normalized event with current owner identity and key counts.

        Counts must be exact nonnegative ints (None/bool/malformed cancels intent);
        positive counts can clear before all-up but block/drop at the all-up
        report. Non-contact events are not recorded; they still dirty the frame.
        Malformed integer envelopes raise after invalidating. Invalid contact
        semantics, unsupported SYN boundaries and SYN_DROPPED silently lose
        knowledge until explicit resync. Only SYN_REPORT can return an intent.
        """
        with self._lock:
            if self._closing:
                return None
            if any(type(item) is not int for item in (event_type, code, value)):
                self._lose()
                raise TypeError("event type/code/value must be normalized integers, not bool")
            if not (0 <= event_type <= 31 and 0 <= code <= 65535 and -(1 << 31) <= value < (1 << 31)):
                self._lose()
                raise ValueError("event fields exceed Linux input_event ranges")
            valid_keys = all(type(count) is int and count >= 0
                             for count in (owned_keys_down, conflicting_keys_down))
            if (not valid_keys or type(instance) is not str or not instance
                    or (self._intent is not None and self._intent.instance != instance)):
                self._cancel()
            if event_type == EV_SYN:
                if code != SYN_REPORT or value != 0:
                    self._lose()
                    return None
                if not self._known:
                    return None
                if not self._coherent(self._slots, self._touch):
                    self._lose()
                    return None
                self._dirty = False
                self._committed_count = self._count
                self._all_up_seen = self._count == 0
                if self._count:
                    return None
                intent = self._intent
                self._cancel()
                self._used = False
                return intent if valid_keys and owned_keys_down == conflicting_keys_down == 0 else None
            if not self._known:
                return None
            self._dirty = True
            if event_type == EV_ABS and code == ABS_MT_SLOT:
                if not 0 <= value < self._slot_count:
                    self._lose()
                else:
                    self._slot = value
            elif event_type == EV_ABS and code == ABS_MT_TRACKING_ID:
                if self._slot is None or not self._valid_id(value):
                    self._lose()
                else:
                    self._tracking(self._slot, value)
            elif event_type == EV_KEY and code == BTN_TOUCH:
                if not self._reports_touch or value not in (0, 1):
                    self._lose()
                else:
                    self._touch = value
            return None

    @staticmethod
    def _valid_id(value: int) -> bool:
        return type(value) is int and -1 <= value < (1 << 31)

    def _coherent(self, slots, touch) -> bool:
        active = [value for value in slots if value >= 0]
        if len(set(active)) != len(active):
            return False
        if not self._reports_touch:
            return touch is None
        return type(touch) is int and touch in (0, 1) and touch == int(bool(active))

    def _tracking(self, slot: int, value: int) -> None:
        old = self._slots[slot]
        if old == value:
            return
        if value >= 0 and (old >= 0 or self._all_up_seen or value in self._retired):
            self._cancel()
            if self._committed_count > 0:
                self._used = True
        if old in self._intent_ids:
            self._retired.add(old)
        self._slots[slot] = value
        self._count += int(value >= 0) - int(old >= 0)
        if self._count == 0:
            self._all_up_seen = True

    def _cancel(self) -> None:
        self._intent = None
        self._intent_ids = frozenset()
        self._retired.clear()

    def _lose(self) -> None:
        self._cancel()
        self._known = False
        self._slot = None
        self._used = True
