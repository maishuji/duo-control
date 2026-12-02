"""Unwired, fake-tested control core intended to live inside the existing driver.

There is no concrete backend, config persistence, gesture integration, input
emission, or D-Bus service here. The driver must remain the sole device writer
and route its other transitions through the same serialization/bookkeeping.
Backend calls are synchronous and their I/O bounds are not enforced here; a
stalled call keeps the operation busy, but does not hold the snapshot lock.
Successful calls report driver bookkeeping, never physical device readback.
"""

from dataclasses import dataclass
from enum import Enum
from threading import Lock
from typing import Protocol, cast


class State(Enum):
    """Driver-reported state, never physical device readback."""

    DISABLED = "Disabled"
    ENABLED = "Enabled"
    UNKNOWN = "Unknown"


class TappingPolicy(Enum):
    """Explicit lifetime policy for controller-managed or delegated tapping."""

    MANAGED = "managed"
    PRESERVE = "preserve"
    DRIVER_MODE3 = "driver-mode3"


class Outcome(Enum):
    """Desired-state request disposition."""

    UNCHANGED = "unchanged"
    APPLIED_UNVERIFIED = "applied-unverified"
    REFUSED = "refused"
    BUSY = "busy"
    CONFLICT = "conflict"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class Snapshot:
    """Immutable driver bookkeeping, not hardware confirmation."""

    state: State
    busy: bool
    generation: int
    error: str | None


@dataclass(frozen=True)
class Result:
    """A reason and the snapshot at the request's decision point."""

    outcome: Outcome
    reason: str
    snapshot: Snapshot


@dataclass(frozen=True)
class TappingObservation:
    """Coherent preference value and revision in one backend's revision stream.

    Revisions must never reset or be reused during the backend/controller lifetime.
    Every write, including external and same-value writes, advances the revision.
    A matching Boolean alone cannot establish ownership or detect ABA changes.
    """

    enabled: bool
    revision: int

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise TypeError("TappingObservation.enabled must be bool")
        if type(self.revision) is not int:
            raise TypeError("TappingObservation.revision must be int")
        if self.revision < 0:
            raise ValueError("TappingObservation.revision must be nonnegative")


class DeviceRequestRefused(RuntimeError):
    """A device request was refused without attempting ANY mutation.

    Backend guarantee: no transport, input release, bookkeeping, preference or
    other mutation was attempted, and no preexisting unresolved uncertainty is
    hidden by this refusal. Use ordinary errors if either guarantee is absent.
    PRESERVE and DRIVER_MODE3 delegated device calls recognize this contract.
    MANAGED stays conservative because earlier preference/device work may apply.
    """


class DeviceBackend(Protocol):
    """Full delegated transition contract for PRESERVE and DRIVER_MODE3.

    PRESERVE never observes or writes tapping. DRIVER_MODE3 deliberately forces
    tapping OFF before enable transport and ON after disable transport, even if
    initially False; it provides no initial/external preference restoration or CAS
    ownership guarantee. The driver owns the entire serialized workflow.

    Failures must propagate even when a request may have applied. An explicit
    DeviceRequestRefused guarantees no mutation attempt or preexisting unresolved
    uncertainty; delegated policies retain known state only for that exception.
    All other request errors remain conservative. No method may synthesize NumLock
    or key presses. An owning driver may acknowledge releases of its already-owned keys
    before disabling; it must not release foreign keys. Success does not establish
    physical state.
    """

    def set_device_enabled(self, enabled: bool) -> None:
        """Request a device state; success is not physical readback."""
        ...


class Backend(DeviceBackend, Protocol):
    """Managed-policy driver operations; no concrete backend is provided.

    Capture/read are non-mutating, coherent observations. ALL preference writers,
    including external and same-value writes, must be revisioned and serialized
    with compare_and_write_tapping. A Boolean CAS, or a counter updated later by
    an asynchronous watcher, does not meet this contract. Revision continuity
    must hold throughout this backend/controller lifetime.

    Writes propagate transport/setting failures even when a mutation may have
    applied. No method may emit NumLock or numeric input. Successful device
    requests do not establish physical state. Atomicity and complete revision
    participation are backend obligations, not guarantees this core can enforce
    on arbitrary adapters or uncoordinated desktop preference writers.
    """

    def capture_tapping(self) -> TappingObservation:
        """Capture the current preference and revision before activation."""
        ...

    def read_tapping(self) -> TappingObservation:
        """Read the current preference/revision, not physical pad state."""
        ...

    def compare_and_write_tapping(
        self, expected: TappingObservation, enabled: bool
    ) -> TappingObservation | None:
        """Atomically compare value AND revision, write, and return a fresh token.

        Success returns the written value and a strictly greater revision. None
        means a comparison conflict and guarantees this call made no mutation.
        An exception may follow a mutation and grants no acknowledged ownership.
        No retry, Boolean-only fallback, or separate check/write is permitted.
        """
        ...


class Controller:
    """Serialize explicit desired-state requests without competing with a driver.

    Initial state must come from trusted in-memory driver bookkeeping, not saved
    configuration or device presence. Initial Enabled grants no tapping ownership.
    Every operation admission and completion advances generation; reconciliation
    advances it once. Busy/conflict/unknown refusals and no-ops do not advance it.
    No-op detection is subordinate to busy and generation checks. The tapping
    policy is fixed at construction: MANAGED requires a full Backend. PRESERVE
    and DRIVER_MODE3 require only DeviceBackend; the controller performs no tapping
    I/O or CAS in either case. The delegated driver must implement the selected
    policy: no tapping writes for PRESERVE, forced OFF-on / ON-off for MODE3.
    """

    def __init__(
        self, backend: DeviceBackend, initial_state: State = State.UNKNOWN,
        *, tapping_policy: TappingPolicy = TappingPolicy.MANAGED,
    ) -> None:
        if not isinstance(initial_state, State):
            raise TypeError("initial_state must be a State")
        if not isinstance(tapping_policy, TappingPolicy):
            raise TypeError("tapping_policy must be a TappingPolicy")
        self._tapping_policy = tapping_policy
        self._backend = backend
        self._lock = Lock()
        self._snapshot = Snapshot(initial_state, False, 0, None)
        self._tapping_owner: TappingObservation | None = None

    @property
    def tapping_policy(self) -> TappingPolicy:
        """Return the construction-time policy; changing it is not supported."""
        return self._tapping_policy

    def snapshot(self) -> Snapshot:
        """Return immutable driver state without waiting for backend I/O."""
        with self._lock:
            return self._snapshot

    def set_enabled(self, enabled: bool, expected_generation: int) -> Result:
        """Request a desired state; never retry or roll back a failed mutation.

        Preflight read failures retain state. A conditional activation conflict
        guarantees no mutation and is refused. PRESERVE and DRIVER_MODE3 device
        calls also accept DeviceRequestRefused as a no-mutation refusal retaining
        prior state. Admitted refusals still advance admission/completion generation.
        Other failures after a mutating call is attempted make state Unknown and
        require trusted reconciliation, including device refusals in MANAGED.
        Backend interrupts also publish this conservative state, then propagate.
        The executing caller waits for the backend; this is not a completion or
        cancellation deadline. Competing requests are rejected, not queued.
        """
        if type(enabled) is not bool:
            raise TypeError("enabled must be bool")
        self._validate_generation(expected_generation)
        desired = State.ENABLED if enabled else State.DISABLED
        with self._lock:
            rejected = self._reject_locked(expected_generation)
            if rejected is not None:
                return rejected
            before = self._snapshot
            if before.state is State.UNKNOWN:
                return Result(
                    Outcome.REFUSED,
                    "Unknown state requires reconcile_from_trusted_driver first",
                    before,
                )
            if before.state is desired:
                return Result(Outcome.UNCHANGED, "Desired driver state already reported", before)
            self._snapshot = Snapshot(before.state, True, before.generation + 1, None)

        # Only the admitted operation accesses preference ownership. Reconciliation
        # cannot change it while busy, and no backend call holds the state lock.
        mutation_attempted = False
        phase = "capture tapping"
        preference_note = ""
        try:
            if self._tapping_policy in (TappingPolicy.PRESERVE, TappingPolicy.DRIVER_MODE3):
                phase = "enable device request" if enabled else "disable device request"
                mutation_attempted = True
                try:
                    self._backend.set_device_enabled(enabled)
                except DeviceRequestRefused as error:
                    detail = self._error_detail(phase, error)
                    return self._complete(
                        before.state, Outcome.REFUSED,
                        f"Device request refused without mutation: {detail}", detail,
                    )
            elif enabled:
                backend = cast(Backend, self._backend)
                original = self._checked_tapping(backend.capture_tapping())
                self._tapping_owner = None
                if original.enabled:
                    phase = "disable tapping"
                    mutation_attempted = True
                    written = backend.compare_and_write_tapping(original, False)
                    if written is None:
                        return self._complete(
                            before.state, Outcome.REFUSED,
                            "Tapping preference changed; activation refused without mutation",
                        )
                    self._tapping_owner = self._checked_write(written, original, False)
                    phase = "verify disabled tapping preference"
                    self._verify_tapping(self._tapping_owner)
                phase = "enable device request"
                mutation_attempted = True
                self._backend.set_device_enabled(True)
            else:
                backend = cast(Backend, self._backend)
                # Only an acknowledged disable-tapping write grants ownership.
                # Captured False and initially Enabled never grant a token.
                owner = self._tapping_owner
                if owner is not None:
                    phase = "preflight tapping ownership"
                    if self._checked_tapping(backend.read_tapping()) != owner:
                        # Relinquish immediately, even if the device call fails.
                        self._tapping_owner = None
                        owner = None
                        preference_note = "; external tapping preference preserved"
                phase = "disable device request"
                mutation_attempted = True
                self._backend.set_device_enabled(False)
                if owner is not None:
                    phase = "recheck tapping ownership"
                    if self._checked_tapping(backend.read_tapping()) == owner:
                        phase = "restore tapping"
                        # A failed/unacknowledged restore must not resurrect this
                        # token through enabled reconciliation and retry later.
                        self._tapping_owner = None
                        written = backend.compare_and_write_tapping(owner, True)
                        if written is None:
                            preference_note = "; external tapping preference preserved"
                        else:
                            restored = self._checked_write(written, owner, True)
                            phase = "verify restored tapping preference"
                            self._verify_tapping(restored)
                    else:
                        self._tapping_owner = None
                        preference_note = "; external tapping preference preserved"
        except BaseException as error:
            detail = self._error_detail(phase, error)
            state = State.UNKNOWN if mutation_attempted else before.state
            outcome = Outcome.UNCERTAIN if mutation_attempted else Outcome.REFUSED
            reason = (
                "Mutation may have applied; trusted driver reconciliation required"
                if mutation_attempted else "Preflight failed without mutation"
            )
            result = self._complete(state, outcome, f"{reason}: {detail}", detail)
            if not isinstance(error, Exception):
                raise
            return result

        return self._complete(
            desired,
            Outcome.APPLIED_UNVERIFIED,
            f"Driver reports {desired.value}; physical device state is unverified{preference_note}",
        )

    def reconcile_from_trusted_driver(
        self, state: State, expected_generation: int
    ) -> Result:
        """Accept explicit trusted driver bookkeeping, NOT physical readback.

        Caller must first resolve the uncertain request in the sole owning
        driver. This method performs no backend I/O and cannot discover state.
        Enabled retains only acknowledged, not-yet-relinquished ownership; it
        never invents or revives a token. Disabled relinquishes ownership. The
        trusted driver must first resolve preference handling for unacknowledged
        writes/restores; this core cannot recover a lost token or discover their
        outcome. Neither path retries/rolls back or reads backend state.
        """
        if not isinstance(state, State):
            raise TypeError("state must be a State")
        self._validate_generation(expected_generation)
        with self._lock:
            rejected = self._reject_locked(expected_generation)
            if rejected is not None:
                return rejected
            if state is State.UNKNOWN:
                return Result(
                    Outcome.REFUSED, "Reconciliation requires a known trusted driver state", self._snapshot
                )
            if state is State.DISABLED:
                self._tapping_owner = None
            self._snapshot = Snapshot(state, False, self._snapshot.generation + 1, None)
            return Result(
                Outcome.APPLIED_UNVERIFIED,
                "Trusted driver bookkeeping reconciled; no physical readback or backend I/O",
                self._snapshot,
            )

    @staticmethod
    def _validate_generation(generation: int) -> None:
        if type(generation) is not int:
            raise TypeError("expected_generation must be int")
        if generation < 0:
            raise ValueError("expected_generation must be nonnegative")

    def _reject_locked(self, expected_generation: int) -> Result | None:
        current = self._snapshot
        if current.busy:
            return Result(Outcome.BUSY, "Another driver operation is in progress", current)
        if expected_generation != current.generation:
            return Result(
                Outcome.CONFLICT,
                f"Stale generation {expected_generation}; current is {current.generation}",
                current,
            )
        return None

    def _complete(
        self, state: State, outcome: Outcome, reason: str, error: str | None = None
    ) -> Result:
        with self._lock:
            self._snapshot = Snapshot(state, False, self._snapshot.generation + 1, error)
            return Result(outcome, reason, self._snapshot)

    @staticmethod
    def _checked_tapping(value: TappingObservation) -> TappingObservation:
        if type(value) is not TappingObservation:
            raise TypeError("Backend tapping preference must be a TappingObservation")
        return value

    def _checked_write(
        self, value: TappingObservation, expected: TappingObservation, enabled: bool
    ) -> TappingObservation:
        written = self._checked_tapping(value)
        if written.enabled is not enabled or written.revision <= expected.revision:
            raise ValueError("Invalid conditional tapping write token")
        return written

    def _verify_tapping(self, expected: TappingObservation) -> None:
        backend = cast(Backend, self._backend)
        if self._checked_tapping(backend.read_tapping()) != expected:
            self._tapping_owner = None
            raise ValueError("Tapping preference value/revision readback mismatch")

    @staticmethod
    def _error_detail(phase: str, error: BaseException) -> str:
        # Diagnostic conversion is untrusted too. It must not strand busy state
        # or replace the original BaseException interrupt with a formatting error.
        name = type.__getattribute__(type(error), "__name__")
        try:
            return f"{phase}: {name}: {str(error)}"
        except BaseException:
            return f"{phase}: {name}: <exception message unavailable>"
