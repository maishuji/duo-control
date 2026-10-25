"""Unwired explicit-policy transition boundaries for adoption INSIDE the driver.

This module neither imports the external driver nor supplies transport/input or
preference writers. The current three-function candidate is NOT sufficient to
supply these hooks. In particular, do not bind local_numlock_pressed or legacy
activate/deactivate functions: their pointer, tapping, NumLock and configuration
side effects must first be split out. No installed compatibility is claimed.

Required owner-side integration (obligations, not capabilities inferred here):

* Inject the driver's ONE threading.RLock. Gestures, NumLock/touchpad pollers,
  saved-state reloads, idle/wake/brightness, input emission, held-key accounting,
  keymap/uinput replacement and shutdown must all participate in that lock and
  lifecycle. No competing driver, writer, or unchecked legacy transition may
  remain. Mode transitions use this adapter; non-mode producers honor its
  closing/fault gates under the same lock. Do not join producers while holding
  the lock they need to exit. No hook may wait for a thread needing this lock.
* Establish an explicitly accepted, controlled pointer/numeric input profile
  BEFORE admission. PRESERVE paths must preserve tapping; MODE3 paths explicitly
  force tapping OFF-on / ON-off through the supplied setting hooks. Neither
  profile may add pointer grabs, other preference writes, global NumLock synthesis
  or mode persistence as a transition side effect. Observations use driver-owned memory, not saved config or I/O probes.
  Known-on system NumLock is required for activation; it is never turned on here.
  Its observation is driver knowledge, not a lease on external desktop state.
* Supply working owned-key release/flush and stable input lifetime bookkeeping.
  Release only already-owned keys (no presses, NumLock, or foreign key releases).
  Acknowledge each release before dropping its ledger entry; a failure must keep
  unresolved entries available to owner-side recovery. Do not destroy or replace
  input resources during a transition. Contacts/foreign held keys block changes.

DriverHooks documents the required split. DriverObservation exposes current
readiness, with unknown values refusing admission. Readiness assertions cannot
prove that arbitrary callbacks or unmodified legacy producers obey the contract;
source integration and independent acceptance remain mandatory.

Use DriverAdapter only with Controller(..., tapping_policy=TappingPolicy.PRESERVE)
and Mode3DriverAdapter only with TappingPolicy.DRIVER_MODE3. Neither adapter has
managed-preference/CAS methods. MODE3 deliberately forces tapping ON at successful
exit even when initially False; it does not promise initial/external preference
preservation. Mutation-free admission failures with valid, consistent known-mode
evidence use DeviceRequestRefused (also an AdapterRefused), retaining known state
in either delegated policy. Unknown/malformed
observations, inconsistent bookkeeping, observation errors, reentrancy and
preexisting uncertainty remain conservative; no hook may supply its own
harmless-refusal classification.
preflight is a non-reserving owner-side diagnostic, not a way around rechecking
or generation bookkeeping. Keep Controller/Dispatcher ownership and generations synchronized
for every driver transition; do not mix direct mode calls with a live runtime
without the driver's trusted bookkeeping coordination.

Shutdown: close command admission, close this adapter's gate, quiesce/join all
producers OUTSIDE the mutation lock, then perform owner-only cleanup under that
lock. close waits for an in-flight adapter operation; it does not cancel I/O,
release keys, disable hardware, join threads, or destroy input resources. There
is no transport deadline. A failed mutation terminally latches uncertainty in
this adapter. The owner must resolve transport AND input uncertainty and retire
this adapter/runtime before constructing a new lifetime from trusted state; a
stale bookkeeping read or Controller reconciliation alone cannot clear it.
"""

from _thread import RLock
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import cast

from .controller import DeviceRequestRefused, State


class AdapterRefused(RuntimeError):
    """Admission or an invariant failed; not necessarily mutation-free.

    If raised after a mutating hook was attempted, uncertain remains latched.
    Original hook exceptions/interrupts propagate unchanged except for misplaced
    DeviceRequestRefused, which is chained into a conservative HookContractError.
    """


class _AdmissionRefused(AdapterRefused, DeviceRequestRefused):
    """Mutation-free adapter decision; preserve AdapterRefused catch compatibility."""


class HookContractError(RuntimeError):
    """A hook violated completion/refusal semantics; mutation may have applied."""


@dataclass(frozen=True)
class DriverObservation:
    """Coherent driver memory sampled under the injected mutation lock.

    ownership_ready: sole hardware owner; ALL mutation/input producers share the
        injected lock, honor closing/fault gates, and use coordinated bookkeeping.
    preserve_profile_ready: ALL paths have split out preference/config/NumLock
        writes, and the controlled pointer/numeric interaction is accepted.
    mode3_profile_ready: ALL paths adopt the explicit OFF-on / ON-off tapping
        policy, with no competing tapping writer, new pointer grabs, config or
        NumLock side effects. Not evidence of preserve-profile readiness.
    input_ready: stable controlled uinput/keymap lifetime with complete owned-key
        release/flush accounting, no replacement/teardown or untracked releases.
    system_numlock: latest trusted driver observation; None means not known.
    active_contacts: tracked contact count, including pending gesture input.
    owned_keys_down: unresolved driver-owned key/button downs (not just keymap
        entries); releases are allowed on disable only, never on activation.
    conflicting_keys_down: other held-key/button conflicts for this transition;
        zero must be established, never inferred from an empty owned-key list.

    Readiness must be exactly True, counts known nonnegative integers. State is
    trusted in-memory driver bookkeeping, never hardware readback. Defaults
    intentionally admit nothing. Readiness includes current lifecycle health,
    not merely a one-time startup attestation.
    """

    state: State = State.UNKNOWN
    ownership_ready: bool | None = None
    preserve_profile_ready: bool | None = None
    input_ready: bool | None = None
    system_numlock: bool | None = None
    active_contacts: int | None = None
    owned_keys_down: int | None = None
    conflicting_keys_down: int | None = None
    mode3_profile_ready: bool | None = None


@dataclass(frozen=True)
class DriverHooks:
    """Mandatory explicit driver-owned callbacks; none has a fallback.

    Every callback runs synchronously under the SAME injected reentrant lock.
    It may reacquire that lock, but must not recursively call adapter operations.
    All errors, including partial transport/input and close/flush failures, MUST
    propagate. Mutating hooks return None only on acknowledged completion; False
    and other sentinel results are contract errors, not successful completion.

    observe() -> DriverObservation:
        Read coherent current memory only; no mutation, input or preference I/O.
    enable_transport() / disable_transport() -> None:
        Perform only the split device transition. No pointer setup, keymap
        replacement, key emission, tapping/global NumLock/config writes, or mode
        bookkeeping. Validate transport parameters before writes; no swallowed
        errors, hidden alternate writers, rollback, or retry after uncertainty.
    release_owned_keys() -> None:
        Emit only releases for already-owned keys/buttons and flush them before
        returning; retain unresolved ledger entries on failure. Update release
        accounting only on acknowledgment. Even an empty ledger must be valid.
        Do not change mode, preferences, configuration or input resource lifetime.
    commit_enabled(enabled: bool) -> None:
        Update driver IN-MEMORY mode bookkeeping only, AFTER successful transport.
        Never use a watched config writer here. Completion is checked by observe;
        a commit failure is uncertain even if transport already succeeded.
    """

    observe: Callable[[], DriverObservation]
    enable_transport: Callable[[], None]
    disable_transport: Callable[[], None]
    release_owned_keys: Callable[[], None]
    commit_enabled: Callable[[bool], None]

    def __post_init__(self) -> None:
        for name, hook in (
            ("observe", self.observe), ("enable_transport", self.enable_transport),
            ("disable_transport", self.disable_transport),
            ("release_owned_keys", self.release_owned_keys),
            ("commit_enabled", self.commit_enabled),
        ):
            if not callable(hook):
                raise TypeError(f"{name} must be an explicit callable")


@dataclass(frozen=True)
class Mode3DriverHooks(DriverHooks):
    """Split MODE3 setting hooks in addition to the ordinary driver hooks.

    set_tapping_enabled(bool) must perform the explicit setting write and return
    None only on acknowledgment. read_tapping_enabled() must actually read the
    setting and return a strict bool, not echo a cached/requested value. Both run
    under the same injected lock as transport, releases, observations and commit.
    There is no revision/token requirement or initial/external preference capture.
    Errors must propagate without retry, rollback or on-error tapping re-enable.
    All producers still need owner-side adoption; these hooks prove no installed
    compatibility. Neither hook may change pointer grabs, NumLock or config.
    """

    set_tapping_enabled: Callable[[bool], None]
    read_tapping_enabled: Callable[[], bool]

    def __post_init__(self) -> None:
        super().__post_init__()
        for name, hook in (
            ("set_tapping_enabled", self.set_tapping_enabled),
            ("read_tapping_enabled", self.read_tapping_enabled),
        ):
            if not callable(hook):
                raise TypeError(f"{name} must be an explicit callable")


class _DriverAdapter:
    """Shared serialized admission, release and checked-completion lifecycle."""

    _hooks_type: type[DriverHooks] = DriverHooks
    _profile_field = "preserve_profile_ready"

    def __init__(self, hooks: DriverHooks, *, mutation_lock: RLock) -> None:
        if type(hooks) is not self._hooks_type:
            raise TypeError(f"hooks must be {self._hooks_type.__name__} with every split callback supplied")
        if not isinstance(mutation_lock, RLock):
            raise TypeError("mutation_lock must be the driver's shared threading.RLock")
        self._hooks = hooks
        self._lock = mutation_lock
        self._closing = False
        self._active = False
        self._uncertain = False

    @property
    def uncertain(self) -> bool:
        """Return the terminal fault gate, waiting for any active operation."""
        with self._lock:
            return self._uncertain

    @property
    def closing(self) -> bool:
        """Return the admission gate; producers must check it under the same lock."""
        with self._lock:
            return self._closing

    def preflight(self, enabled: bool) -> DriverObservation:
        """Check admission without mutation or reservation; set rechecks everything."""
        self._check_enabled(enabled)
        with self._operation():
            return self._observe_checked(enabled)

    def set_device_enabled(self, enabled: bool) -> None:
        """Request explicit state under the owner's lock; never retry or roll back.

        Admission refusals with validated known-mode evidence before mutation use
        DeviceRequestRefused. Invalid/unknown observations, inconsistent bookkeeping
        and observation errors remain conservative. Neither latches new uncertainty.
        Once any setting/release/transport hook is attempted, ALL failures (including
        interrupts and completion checks) latch uncertainty and propagate. A hook's
        misplaced DeviceRequestRefused becomes HookContractError with its cause
        preserved. No later command, even a no-op, may use stale driver state.
        """
        self._check_enabled(enabled)
        with self._operation():
            before = self._observe_checked(enabled)
            desired = State.ENABLED if enabled else State.DISABLED
            if before.state is desired:
                return

            # Latch BEFORE calling out: a hook may partially apply then raise any
            # BaseException. Only a fully checked completion clears this gate.
            self._uncertain = True
            if enabled:
                self._enable_transport()
            else:
                self._completed(self._hooks.release_owned_keys())
                released = self._observe_checked(False)
                if released.state is not before.state:
                    raise AdapterRefused("Key release unexpectedly changed mode bookkeeping")
                if released.owned_keys_down != 0:
                    raise AdapterRefused("Owned key releases are not fully acknowledged")
                self._disable_transport()

            self._completed(self._hooks.commit_enabled(enabled))
            completed = self._observe_checked(enabled)
            if completed.state is not desired:
                raise HookContractError("Commit did not publish the requested driver state")
            if completed.owned_keys_down != 0:
                raise AdapterRefused("Completion contains unresolved owned keys")
            self._uncertain = False

    def _enable_transport(self) -> None:
        self._completed(self._hooks.enable_transport())

    def _disable_transport(self) -> None:
        self._completed(self._hooks.disable_transport())

    def close(self) -> None:
        """Permanently gate changes after any in-flight operation, not device cleanup.

        Idempotent; may be called while the owner holds the shared lock. Calling
        from inside a hook is refused: a reentrant call is not a teardown barrier.
        No new operation can enter once this method acquires the lock and gates
        admission. Concurrent operations that win the lock first can still run.
        """
        with self._lock:
            if self._active:
                raise AdapterRefused("Cannot close from inside an adapter operation")
            self._closing = True

    @contextmanager
    def _operation(self) -> Iterator[None]:
        with self._lock:
            if self._active:
                raise AdapterRefused("Reentrant adapter operation is not allowed")
            if self._uncertain:
                raise AdapterRefused("Uncertain transition requires owner recovery and a new lifetime")
            if self._closing:
                raise _AdmissionRefused("Driver is closing; state changes are gated")
            self._active = True
            try:
                yield
            except DeviceRequestRefused as error:
                # Only our own pre-mutation validation can assert harmlessness.
                # A callback may raise this type after partial work; never let it
                # bypass Controller's conservative handling or hide a fault gate.
                if self._uncertain or not isinstance(error, _AdmissionRefused):
                    raise HookContractError("Hook cannot assert mutation-free admission refusal") from error
                raise
            finally:
                self._active = False

    def _observe_checked(self, enabled: bool) -> DriverObservation:
        observation = self._hooks.observe()
        # No-mutation admission is not evidence that prior state is trustworthy.
        # Validate all evidence first so a readiness blocker cannot mask corruption.
        self._validate_observation(observation)
        try:
            self._check_admission(observation, enabled)
        except AdapterRefused as error:
            if self._uncertain:
                raise
            raise _AdmissionRefused(*error.args) from error
        return observation

    @classmethod
    def _readiness(cls, observation: DriverObservation) -> tuple[tuple[str, bool | None], ...]:
        return (
            ("ownership", observation.ownership_ready),
            (cls._profile_field.removesuffix("_ready").replace("_", " "),
             getattr(observation, cls._profile_field)),
            ("input lifecycle", observation.input_ready),
        )

    @classmethod
    def _validate_observation(cls, observation: DriverObservation) -> None:
        if type(observation) is not DriverObservation:
            raise AdapterRefused("observe must return a DriverObservation")
        if not isinstance(observation.state, State) or observation.state is State.UNKNOWN:
            raise AdapterRefused("Known trusted driver mode bookkeeping is required")
        for name, ready in cls._readiness(observation):
            if ready is not None and type(ready) is not bool:
                raise AdapterRefused(f"Driver {name} readiness must be bool or unknown")
        for name, count in (
            ("active contacts", observation.active_contacts),
            ("owned keys", observation.owned_keys_down),
            ("conflicting keys", observation.conflicting_keys_down),
        ):
            if type(count) is not int or count < 0:
                raise AdapterRefused(f"Known nonnegative {name} count is required")
        numlock = observation.system_numlock
        if numlock is not None and type(numlock) is not bool:
            raise AdapterRefused("System NumLock observation must be bool or unknown")
        if observation.state is State.DISABLED and observation.owned_keys_down != 0:
            raise AdapterRefused("Disabled bookkeeping contains unresolved owned keys")

    @classmethod
    def _check_admission(cls, observation: DriverObservation, enabled: bool) -> None:
        for name, ready in cls._readiness(observation):
            if ready is not True:
                raise AdapterRefused(f"Driver {name} prerequisites are not established")
        if observation.active_contacts != 0 or observation.conflicting_keys_down != 0:
            raise AdapterRefused("Active contacts or held-key conflicts prevent a transition")
        if enabled and observation.owned_keys_down != 0:
            raise AdapterRefused("Owned held keys conflict with activation")
        if enabled and observation.system_numlock is not True:
            raise AdapterRefused("Activation requires system NumLock known on; it will not be changed")

    @staticmethod
    def _completed(value: object) -> None:
        if value is not None:
            raise HookContractError("Mutating hooks must return None on success or raise")

    @staticmethod
    def _check_enabled(enabled: bool) -> None:
        if type(enabled) is not bool:
            raise TypeError("enabled must be bool")


class DriverAdapter(_DriverAdapter):
    """DeviceBackend for PRESERVE only; no preference or NumLock writer.

    Success is driver bookkeeping, not confirmed hardware state. Inject the
    owner's standard threading.RLock, not a new API-only lock. Construction is
    inert and requires exactly DriverHooks, never MODE3 hooks.
    """


class Mode3DriverAdapter(_DriverAdapter):
    """Delegated DRIVER_MODE3 workflow: force OFF-on / ON-off under one RLock.

    Enable writes/reads tapping False before transport; disable releases/checks
    owned keys and completes transport before writing/reading tapping True.
    Both then commit and check bookkeeping. Originally False is deliberately ON
    at successful exit, not restored. No-op bookkeeping is not settings repair.
    Any failure after a mutation attempt terminally faults this lifetime, without
    retries, rollback or hidden tapping restoration. Adoption by every producer
    remains the owning driver's obligation, not installed compatibility evidence.
    """

    _hooks_type = Mode3DriverHooks
    _profile_field = "mode3_profile_ready"

    def establish_disabled_startup(self) -> None:
        """Establish disabled MODE3 bookkeeping through acknowledged real hooks.

        This owner-only bootstrap path deliberately bypasses ordinary readiness,
        which cannot exist before startup. Any attempted hook failure leaves the
        adapter terminally uncertain and requires retirement/new lifetime.
        """
        with self._operation():
            self._uncertain = True
            self._completed(self._hooks.release_owned_keys())
            self._disable_transport()
            self._completed(self._hooks.commit_enabled(False))
            completed = self._hooks.observe()
            self._validate_observation(completed)
            if completed.state is not State.DISABLED or completed.owned_keys_down != 0:
                raise HookContractError("startup disable did not publish empty disabled bookkeeping")
            self._uncertain = False

    def _set_tapping(self, enabled: bool) -> None:
        # Construction enforces the exact hook type; no CAS/capture fallback.
        hooks = cast(Mode3DriverHooks, self._hooks)
        self._completed(hooks.set_tapping_enabled(enabled))
        actual = hooks.read_tapping_enabled()
        if type(actual) is not bool or actual is not enabled:
            raise HookContractError("Tapping readback must be a strict bool matching the requested value")

    def _enable_transport(self) -> None:
        self._set_tapping(False)
        super()._enable_transport()

    def _disable_transport(self) -> None:
        super()._disable_transport()
        self._set_tapping(True)
