"""Pure, unwired OBSERVE/EVALUATE policy for one selected NumberPad lifetime.

No imports of installed source, device reads, callback invocation, hardware
writes, threads or lock acquisition occur here. The parent supplies detached
observations from bounded read-only providers OUTSIDE the mutation lock, plus a
coherent memory snapshot and the current owner-verified epoch. A provider error
is Reading.ERROR, not OFF; unsupported/absent evidence is Reading.UNKNOWN.
Never derive runtime mode/awake state from a saved configuration flag.

The sequential owner calls Evaluator.evaluate once per tick. An action is an
intent, not an acknowledgment: submit ENABLE/DISABLE once with the captured
instance/generation outside the mutation lock. Do not refresh, retry, cache the
requested state or enqueue it. IDLE additionally requires the parent to recheck
this epoch/age and auxiliary admission atomically at consumption; idle_numpad()
currently has no epoch parameter. This module alone does not adopt any producer
or establish ControlledDriver ownership/profile readiness.
"""

import math
from dataclasses import dataclass
from enum import Enum
from fractions import Fraction

from .controller import State

_MAX_REVISION = (1 << 64) - 1


def _finite_time(value) -> bool:
    """Accept nonnegative built-in int/float values whose float conversion is finite."""
    if type(value) not in (int, float):
        return False
    try:
        return value >= 0 and math.isfinite(value)
    except OverflowError:
        return False


def _elapsed_exceeds(later, earlier, duration) -> bool:
    # Inputs have passed _finite_time, bounding integer size and float ratios.
    # Preserve exact int values and represented binary floats: subtraction in
    # float arithmetic can round a positive age to zero or onto a timer boundary.
    return Fraction(later) - Fraction(earlier) > Fraction(duration)


def _revision(value, name):
    if type(value) is not int or not 0 <= value <= _MAX_REVISION:
        raise ValueError(f"{name} must be a uint64 integer")


def _time(value, name):
    if not _finite_time(value):
        raise ValueError(f"{name} must be a finite nonnegative monotonic time/duration")


class Reading(Enum):
    """Detached Boolean knowledge; errors and absence never become known OFF."""

    ON = "on"
    OFF = "off"
    UNKNOWN = "unknown"
    ERROR = "error"


class Action(Enum):
    """At most one desired mode or idle request; NONE means discard this tick."""

    NONE = "none"
    ENABLE = "enable"
    DISABLE = "disable"
    IDLE = "idle"


@dataclass(frozen=True, slots=True)
class Epoch:
    """Owner-verified dispatcher, selected-device and configuration identity.

    generation is dispatcher bookkeeping, NOT a revision of input/activity or
    idle state. The parent must also recapture/revalidate those at consumption.
    Retire the selected lifetime on replacement; never reuse its identifier.
    """

    instance: str
    lifetime: str
    generation: int
    config_revision: int

    def __post_init__(self):
        for name in ("instance", "lifetime"):
            value = getattr(self, name)
            if type(value) is not str or not value:
                raise ValueError(f"{name} must be a nonempty owner-verified string")
        _revision(self.generation, "generation")
        _revision(self.config_revision, "config_revision")


@dataclass(frozen=True, slots=True)
class Policy:
    """Explicit typed configuration inputs; zero disables each inactivity timer.

    No configuration-module dependency or implicit source defaults. Thresholds
    use strictly greater elapsed time, matching the pinned source, but disable
    wins over idle. max_observation_age bounds evidence age, not provider I/O;
    zero here means only a same-time capture is valid. The parent is responsible
    for enforcing read time/output limits and advancing revision on policy edits.
    Times/durations accept built-in int/float values only, nonnegative and with
    finite float conversion. Differences are compared exactly as rational values;
    this preserves supplied integers and binary floats, not precision already
    lost by the caller before supplying a float.
    """

    revision: int
    sys_numlock_enables_numpad: bool = False
    touchpad_disables_numpad: bool = False
    disable_due_inactivity_time: float = 0.0
    idle_enabled: bool = False
    idle_time: float = 0.0
    max_observation_age: float = 1.0

    def __post_init__(self):
        _revision(self.revision, "revision")
        for name in ("sys_numlock_enables_numpad", "touchpad_disables_numpad", "idle_enabled"):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"{name} must be bool")
        for name in ("disable_due_inactivity_time", "idle_time", "max_observation_age"):
            _time(getattr(self, name), name)


@dataclass(frozen=True, slots=True)
class Observation:
    """Detached coherent evidence, never a command result or saved mode flag.

    sequence strictly increases across ticks within (instance, lifetime), even
    across generation/config changes. captured_at is the oldest evidence time,
    NOT a fresh timestamp pasted on cached reads. All times share one trusted
    monotonic clock. last_activity_at comes ONLY from actual admitted activity,
    not polling; None means unknown and zero is a valid event time. awake=True
    means an acknowledged runtime wake, not merely a requested wake.

    Unknown counts are None. In particular capability reports_touch=False is
    is not evidence of zero contacts. The parent must map authoritative all-up
    knowledge, not bool-to-int coercion or an empty legacy coordinate array.
    runtime_revision captures owner memory/activity changes, even at identical
    timestamps; only the parent can compare it at actual mutation admission.
    """

    epoch: Epoch
    sequence: int
    captured_at: float
    mode: State
    busy: bool
    system_numlock: Reading = Reading.UNKNOWN
    touchpad_enabled: Reading = Reading.UNKNOWN
    awake: bool | None = None
    active_contacts: int | None = None
    owned_keys_down: int | None = None
    conflicting_keys_down: int | None = None
    last_activity_at: float | None = None
    runtime_revision: int = 0

    def __post_init__(self):
        if type(self.epoch) is not Epoch or type(self.mode) is not State:
            raise TypeError("explicit Epoch and runtime State required")
        _revision(self.sequence, "sequence")
        _revision(self.runtime_revision, "runtime_revision")
        _time(self.captured_at, "captured_at")
        if self.last_activity_at is not None:
            _time(self.last_activity_at, "last_activity_at")
        if type(self.busy) is not bool:
            raise TypeError("busy must be bool")
        if self.awake is not None and type(self.awake) is not bool:
            raise TypeError("awake must be bool or None")
        for name in ("system_numlock", "touchpad_enabled"):
            if type(getattr(self, name)) is not Reading:
                raise TypeError(f"{name} must be an explicit Reading")
        for name in ("active_contacts", "owned_keys_down", "conflicting_keys_down"):
            value = getattr(self, name)
            if value is not None:
                _revision(value, name)


@dataclass(frozen=True, slots=True)
class Decision:
    """One captured intent; it never advances mode, idle or activity memory.

    evidence_valid means matching epoch/policy/sequence and accepted times, not
    mutation eligibility or source authentication. NONE can carry valid evidence.
    """

    action: Action
    epoch: Epoch
    sequence: int
    captured_at: float
    reason: str
    evidence_valid: bool = False

    @property
    def desired_enabled(self) -> bool | None:
        """Map explicit mode actions to submit(bool, instance, generation, cb)."""
        if self.action is Action.ENABLE:
            return True
        if self.action is Action.DISABLE:
            return False
        return None


class Evaluator:
    """Constant-space, single-owner policy ticks; no queue, worker or I/O.

    Keep one evaluator for the owner's lifetime; do not recreate it each tick
    or call concurrently. Only freshness/sequence watermarks are retained, never
    requested mode, activity, callbacks or pending decisions. New generation or
    policy revision does not reset sequence; a new selected lifetime can do so.
    current is trusted current owner state, never copied blindly from a delayed
    provider result. A matching epoch is not a lease against later changes.
    Matching-epoch/policy ticks consume sequence even when time is rejected;
    only temporally valid ticks advance the separate accepted-clock watermarks.
    Mismatched epochs/policies advance neither watermark.
    """

    def __init__(self):
        self._identity: tuple[str, str] | None = None
        self._sequence = -1
        self._last_now: float | None = None
        self._last_capture: float | None = None

    def evaluate(self, observation: Observation, policy: Policy, *,
                 current: Epoch, now: float) -> Decision:
        """Consume one bounded detached tick, returning exactly one decision.

        Invalid shapes raise at construction (or TypeError here); invalid clock
        readings and stale evidence fail closed with NONE. No callbacks or clock
        functions are called. Timers use captured_at, not a later evaluation time.
        """
        if (type(observation) is not Observation or type(policy) is not Policy
                or type(current) is not Epoch):
            raise TypeError("explicit Observation, Policy and current Epoch required")

        evidence_valid = False

        def decision(action, reason):
            return Decision(action, observation.epoch, observation.sequence,
                            observation.captured_at, reason, evidence_valid)

        def skip(reason):
            return decision(Action.NONE, reason)

        if observation.epoch != current:
            return skip("Stale observation epoch")
        if policy.revision != current.config_revision:
            return skip("Stale policy revision")
        identity = (current.instance, current.lifetime)
        if identity == self._identity and observation.sequence <= self._sequence:
            return skip("Duplicate or out-of-order observation sequence")

        # Matching ticks are single-use, including temporal refusals. Do not let
        # a future capture become actionable later by replaying the same tick.
        self._identity, self._sequence = identity, observation.sequence
        if not _finite_time(now):
            return skip("Invalid monotonic clock")
        if self._last_now is not None and now < self._last_now:
            return skip("Monotonic evaluation clock moved backwards")
        if (now < observation.captured_at
                or _elapsed_exceeds(now, observation.captured_at, policy.max_observation_age)):
            return skip("Future or expired observation capture")
        if self._last_capture is not None and observation.captured_at < self._last_capture:
            return skip("Monotonic capture clock moved backwards")
        activity = observation.last_activity_at
        if activity is not None and activity > observation.captured_at:
            return skip("Activity clock is ahead of the observation capture")

        # Rejected times cannot poison the next capture's clock validation.
        self._last_now, self._last_capture = now, observation.captured_at
        evidence_valid = True
        if observation.busy:
            return skip("Driver is busy; tick discarded")
        if observation.mode is State.UNKNOWN:
            return skip("Unknown runtime mode requires trusted reconciliation")
        if observation.active_contacts != 0 or observation.conflicting_keys_down != 0:
            return skip("Authoritative all-up and conflict-free evidence required")
        if observation.owned_keys_down is None:
            return skip("Owned-key ledger knowledge required")
        if observation.mode is State.DISABLED and observation.owned_keys_down != 0:
            return skip("Disabled runtime has unresolved owned keys")
        if observation.mode is State.ENABLED:
            if observation.system_numlock is Reading.OFF:
                return decision(Action.DISABLE, "System NumLock known OFF")
            if policy.touchpad_disables_numpad and observation.touchpad_enabled is Reading.OFF:
                return decision(Action.DISABLE, "Touchpad known OFF under configured policy")
            if activity is not None:
                if (policy.disable_due_inactivity_time > 0
                        and _elapsed_exceeds(observation.captured_at, activity,
                                             policy.disable_due_inactivity_time)):
                    return decision(Action.DISABLE, "Inactivity disable threshold exceeded")
                if (policy.idle_enabled and policy.idle_time > 0
                        and _elapsed_exceeds(observation.captured_at, activity, policy.idle_time)
                        and observation.awake is True and observation.owned_keys_down == 0):
                    return decision(Action.IDLE, "Idle threshold exceeded while acknowledged awake")
        elif (policy.sys_numlock_enables_numpad
              and observation.system_numlock is Reading.ON
              and (not policy.touchpad_disables_numpad
                   or observation.touchpad_enabled is Reading.ON)):
            return decision(Action.ENABLE, "System NumLock known ON under configured policy")
        return skip("No policy action")
