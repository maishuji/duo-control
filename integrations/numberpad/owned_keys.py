"""Unwired owned EV_KEY lifecycle for the driver's existing uinput path.

No driver import, libevdev dependency, input discovery, physical-key recording,
thread, or resource destruction lives here. A future source binding must map
libevdev keys/buttons to numeric EV_KEY codes and map these changes back in an
acknowledged sink. ALL producers (including chords, repeats, gesture cleanup,
pollers and shutdown) must use ONE ledger and the SAME existing driver RLock.
Untracked legacy sends, global NumLock synthesis and foreign releases must not
remain. An empty ledger says nothing about physical/foreign held keys.

The owner must coordinate mode/closing/fault gates with the adapter under that
lock; this ledger alone neither admits numeric mode nor proves input readiness.
Its release_owned_keys method can supply Mode3DriverHooks.release_owned_keys.
Close admission, quiesce/join producers OUTSIDE the lock, then recover owned keys.
Hold the shared lock across check_retirement and any actual owner-side resource
retirement. Never replace/destroy the sink's uinput/keymap lifetime beforehand.
A recovered ledger remains faulted; create a new lifetime only after resolving
all owner-side uncertainty. This module claims no installed driver compatibility.
"""

from _thread import RLock
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

# Bound work under the shared lock while allowing all 768 EV_KEY codes to recover.
MAX_BATCH_CHANGES = 1024


class OwnedKeysError(RuntimeError):
    """Admission, ownership or completion contract failed; inspect faulted."""


@dataclass(frozen=True, slots=True)
class KeyChange:
    """Normalized Linux EV_KEY code (including buttons) and up/down/repeat value.

    Values are exactly integer 0 (up), 1 (down), or 2 (repeat). The source binding
    supplies the code, not a libevdev object, event type, physical state or name.
    """

    code: int
    value: int

    def __post_init__(self) -> None:
        KeyChange._validate(self.code, self.value)

    @staticmethod
    def _validate(code: int, value: int) -> None:
        if type(code) is not int or type(value) is not int:
            raise TypeError("key code and value must be integers, not bools")
        if not 0 <= code <= 0x2FF:
            raise ValueError("key code must be in the Linux EV_KEY range 0..0x2ff")
        if value not in (0, 1, 2):
            raise ValueError("key value must be 0 (up), 1 (down), or 2 (repeat)")


@runtime_checkable
class KeySink(Protocol):
    """Synchronous driver-owned emission boundary, called under the shared lock.

    send must preserve batch order and raise on any failure, including a partial
    send. flush must acknowledge completion of ALL preceding changes, not merely
    queue a flush. Both return exactly None on success; no counts, sentinels,
    hidden retries/rollback, swallowed errors, or reentrant ledger mutations.
    Acknowledgment truthfulness remains the source binding's responsibility.
    """

    def send(self, changes: tuple[KeyChange, ...]) -> None:
        """Send normalized changes in order, possibly an empty tuple."""
        ...

    def flush(self) -> None:
        """Acknowledge all preceding changes, including for an empty batch."""
        ...


class OwnedKeyLedger:
    """Conservative potentially-down ownership, serialized by the owner's RLock.

    On any send/flush exception (including interrupts) or invalid acknowledgment,
    retain the union of prior ownership and every press in the attempted batch.
    Normal emission is then terminally gated without retry or rollback. Owner
    recovery may explicitly release that conservative set, even while closing;
    it never clears the terminal fault. No key is learned from physical input.
    """

    def __init__(self, sink: KeySink, *, mutation_lock: RLock) -> None:
        if not isinstance(mutation_lock, RLock):
            raise TypeError("mutation_lock must be the driver's shared threading.RLock")
        if not callable(getattr(sink, "send", None)) or not callable(getattr(sink, "flush", None)):
            raise TypeError("sink must supply acknowledged send and flush callables")
        self._sink = sink
        self._lock = mutation_lock
        self._owned: set[int] = set()
        self._closing = False
        self._faulted = False
        self._active = False
        self._reentered = False

    @property
    def owned_keys(self) -> frozenset[int]:
        """Return an immutable snapshot of unresolved driver-owned keys/buttons."""
        with self._lock:
            return frozenset(self._owned)

    @property
    def faulted(self) -> bool:
        """Return the terminal normal-emission gate, never cleared by recovery."""
        with self._lock:
            return self._faulted

    @property
    def closing(self) -> bool:
        """Return the permanent owner-closing gate."""
        with self._lock:
            return self._closing

    def emit(self, changes: tuple[KeyChange, ...]) -> None:
        """Validate and snapshot a bounded batch, account for presses, send and flush.

        Batches over MAX_BATCH_CHANGES refuse before scanning, without splitting.
        Malformed batches, foreign releases and unknown repeats refuse before
        any I/O or ownership change. A repeat/release requires ownership at that
        point in batch order (a preceding down in this batch is sufficient).
        No arbitrary iterables or implicit event conversions are accepted.
        """
        with self._operation():
            if self._closing or self._faulted:
                raise OwnedKeysError("normal emission is closed or terminally faulted")
            if type(changes) is not tuple:
                raise TypeError("changes must be a tuple of normalized KeyChange values")
            if len(changes) > MAX_BATCH_CHANGES:
                raise OwnedKeysError(f"batch must contain at most {MAX_BATCH_CHANGES} changes")
            normalized = []
            for change in changes:
                if type(change) is not KeyChange:
                    raise TypeError("each change must be a normalized KeyChange")
                # Rebuild through trusted class validation, never an instance's
                # validator. Bookkeeping and delivery use these detached scalars.
                normalized.append(KeyChange(change.code, change.value))
            batch = tuple(normalized)
            down = set(self._owned)
            potential = set(self._owned)
            for change in batch:
                if change.value == 1:
                    down.add(change.code)
                    potential.add(change.code)
                elif change.code not in down:
                    raise OwnedKeysError("release/repeat requires an already-owned key")
                elif change.value == 0:
                    down.remove(change.code)
            # Even a down/up chord may have sent only its down before failure.
            # Publish ALL possible downs before giving control to the sink.
            self._owned = potential
            self._deliver(batch)
            self._owned = down

    def release_keys(self, codes: frozenset[int]) -> None:
        """Release only a selected subset of CURRENT owned keys, then flush.

        Require an exact frozenset of at most 768 exact integer EV_KEY codes;
        malformed or foreign selections refuse before I/O or accounting changes.
        Empty selections still flush. Available while closing or faulted for
        explicit owner recovery, without ever clearing the terminal fault.
        Unselected keys are untouched; retain the entire selected subset unless
        both send and flush acknowledge. No retries or batch splitting occur.
        """
        with self._operation():
            self._release(codes)

    def release_owned_keys(self) -> None:
        """Send only owned keyups and flush, even empty, during normal or recovery.

        Retain the entire unresolved set unless BOTH calls fully acknowledge.
        There is no automatic retry; an explicit owner recovery call may repeat
        keyups for conservative entries whose earlier release was uncertain.
        """
        with self._operation():
            self._release(frozenset(self._owned))

    def _release(self, codes: frozenset[int]) -> None:
        if type(codes) is not frozenset:
            raise TypeError("codes must be an exact frozenset of normalized key codes")
        if len(codes) > 768:
            raise OwnedKeysError("release selection must contain at most 768 key codes")
        for code in codes:
            KeyChange._validate(code, 0)
        if not codes.issubset(self._owned):
            raise OwnedKeysError("release selection must contain only currently owned keys")
        changes = tuple(KeyChange(code, 0) for code in sorted(codes))
        self._deliver(changes)
        self._owned.difference_update(codes)

    def close_admission(self) -> None:
        """Permanently gate normal emission after in-flight work; no cleanup I/O.

        Idempotent and usable while the owner already holds the shared RLock.
        Does not join producers, release keys, flush, or retire input resources.
        """
        with self._operation():
            self._closing = True

    def check_retirement(self) -> None:
        """Require closed admission and no unresolved keys, without retiring I/O.

        This is a check, not a teardown callback or quiescence barrier. The owner
        must hold the shared lock across this check and actual resource retirement
        and separately quiesce all producers. Faulted but fully released lifetimes
        may retire; their terminal fault is not reset or transferred to new I/O.
        """
        with self._operation():
            if not self._closing or self._owned:
                raise OwnedKeysError("input retirement requires closed admission and an empty ledger")

    @contextmanager
    def _operation(self) -> Iterator[None]:
        with self._lock:
            if self._active:
                # Do not let a sink hide a nested-mutation violation by catching
                # the refusal and returning an apparently successful ack.
                self._reentered = True
                self._faulted = True
                raise OwnedKeysError("reentrant ledger operations are not allowed")
            self._active = True
            self._reentered = False
            try:
                yield
            finally:
                self._active = False

    def _deliver(self, changes: tuple[KeyChange, ...]) -> None:
        try:
            self._acknowledged(self._sink.send(changes))
            self._acknowledged(self._sink.flush())
        except BaseException:
            self._faulted = True
            raise

    def _acknowledged(self, result: object) -> None:
        if self._reentered:
            raise OwnedKeysError("sink attempted a reentrant ledger operation")
        if result is not None:
            raise OwnedKeysError("sink must return exactly None only on acknowledged completion")
