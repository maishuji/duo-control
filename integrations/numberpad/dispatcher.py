"""Bounded, unwired command runtime for an already trusted in-driver Controller.

No backend, bus connection, device discovery, driver startup or authentication is
provided. The caller transfers exclusive command/bookkeeping ownership of its
idle Controller: do not also call that controller directly. Its construction-time
tapping policy is unchanged. Only the owning driver may use trusted reconciliation;
it is deliberately separate from submit and must not be exported to clients.
"""

import math
import uuid
from collections.abc import Callable
from threading import TIMEOUT_MAX, Condition, Thread, current_thread
from time import monotonic

from .controller import Controller, Outcome, Result, Snapshot, State

MAX_GENERATION = (1 << 64) - 1
Callback = Callable[[Result], None]


class Dispatcher:
    """Own one lifetime UUID, one worker and one reserved command slot.

    There is no request queue. A reservation is visible to query before the worker
    enters Controller, and lasts through callback delivery (even a slow callback).
    Queries only copy immutable cached bookkeeping; they never wait for backend
    I/O or callbacks. Generation advances come from Controller; the pending
    reservation projects its admission increment until Controller catches up.

    The worker is daemonized so an irrecoverably stuck backend cannot prevent
    process exit. This is not cancellation: callers must use close and resolve any
    still-running operation in the owning driver before releasing its resources.
    """

    def __init__(self, controller: Controller) -> None:
        if not isinstance(controller, Controller):
            raise TypeError("controller must be a Controller")
        initial = controller.snapshot()
        if initial.busy or not self._wire_generation(initial.generation):
            raise ValueError("controller must be idle with a uint64 generation")
        self._controller = controller
        self._instance = uuid.uuid4().hex
        self._condition = Condition()
        self._snapshot = initial
        self._closing = False
        self._job: tuple[bool, int, Callback] | None = None
        self._callback_failures = 0
        self._worker = Thread(target=self._run, name="numberpad-command-worker", daemon=True)
        self._worker.start()

    @property
    def instance(self) -> str:
        """Return the immutable runtime-lifetime identifier, independent of generation."""
        return self._instance

    @property
    def callback_failures(self) -> int:
        """Return a saturating failure count; no callbacks/errors are retained."""
        with self._condition:
            return self._callback_failures

    def query(self) -> Snapshot:
        """Return driver bookkeeping, including a not-yet-executing reservation."""
        with self._condition:
            return self._snapshot

    def submit(
        self, enabled: bool, instance: str, generation: int, callback: Callback,
    ) -> Result | None:
        """Request explicit state without blocking on device I/O.

        Every well-formed callback is invoked exactly once. Immediate decisions
        invoke it on the submitting thread and also return that same Result.
        Admission returns None and delivers its Result on the sole worker. Neither
        callback is called under the state lock. Callbacks must return promptly;
        all their exceptions, including interrupts/disconnects, are contained.
        A non-callable callback raises TypeError before admission.

        A client ceasing to wait has no effect on execution, busy or delivery.
        Closing and wire-range errors are refusals; instance/stale-generation
        mismatches are conflicts. Busy takes precedence over stale generation.
        """
        if not callable(callback):
            raise TypeError("callback must be callable")
        with self._condition:
            result = self._reject_locked(generation)
            if type(enabled) is not bool or type(instance) is not str:
                result = self._result(Outcome.REFUSED, "enabled must be bool and instance must be str")
            elif instance != self._instance:
                result = self._result(Outcome.CONFLICT, "Driver instance changed; refresh required")
            if result is None:
                before = self._snapshot
                desired = State.ENABLED if enabled else State.DISABLED
                if before.state is State.UNKNOWN:
                    result = self._result(Outcome.REFUSED, "Unknown state requires trusted driver reconciliation")
                elif before.state is desired:
                    result = self._result(Outcome.UNCHANGED, "Desired driver state already reported")
                elif before.generation > MAX_GENERATION - 2:
                    result = self._result(Outcome.REFUSED, "Generation exhausted; admission and completion require two increments")
                else:
                    self._snapshot = Snapshot(before.state, True, before.generation + 1, None)
                    self._job = (enabled, generation, callback)
                    self._condition.notify()
                    return None
        self._deliver(callback, result)
        return result

    def reconcile_from_trusted_driver(self, state: State, generation: int) -> Result:
        """Accept only owning-driver bookkeeping; never expose this as remote API.

        This performs no backend I/O, changes no tapping policy, and cannot resolve
        device uncertainty itself. The caller has the same obligations as for
        Controller.reconcile_from_trusted_driver. Reservation/closing and uint64
        capacity checks are shared with normal commands.
        """
        with self._condition:
            rejected = self._reject_locked(generation)
            if rejected is not None:
                return rejected
            if not isinstance(state, State) or state is State.UNKNOWN:
                return self._result(Outcome.REFUSED, "Reconciliation requires a known trusted driver state")
            if self._snapshot.generation == MAX_GENERATION:
                return self._result(Outcome.REFUSED, "Generation exhausted; reconciliation requires one increment")
            result = self._controller.reconcile_from_trusted_driver(state, generation)
            self._snapshot = result.snapshot
            return result

    def close(self, timeout: float = 0.0) -> bool:
        """Close admission and wait at most timeout seconds; True means stopped.

        False means the owned worker is still running, NOT cancelled. Already
        accepted work and its callback complete even after close/disconnection.
        Repeated calls can wait again. An interrupted wait leaves admission closed
        and accepted work running. Calling from the worker closes admission but
        returns False rather than trying to join itself. No thread is killed.
        """
        if type(timeout) not in (int, float):
            raise TypeError("timeout must be a finite nonnegative number")
        if not 0 <= timeout <= TIMEOUT_MAX or not math.isfinite(timeout):
            raise ValueError("timeout must be finite and within the threading wait range")
        deadline = monotonic() + timeout
        with self._condition:
            self._closing = True
            self._condition.notify()
            if current_thread() is self._worker:
                return False
            # On affected Python versions an interrupted join can mark a live
            # thread stopped. Wait for I/O AND delivery first, without touching
            # Thread's liveness bookkeeping; no new job can enter after closing.
            if not self._condition.wait_for(lambda: self._job is None, timeout):
                return False
        self._worker.join(max(0.0, deadline - monotonic()))
        return not self._worker.is_alive()

    @staticmethod
    def _wire_generation(generation: int) -> bool:
        return type(generation) is int and 0 <= generation <= MAX_GENERATION

    def _result(self, outcome: Outcome, reason: str) -> Result:
        return Result(outcome, reason, self._snapshot)

    def _reject_locked(self, generation: int) -> Result | None:
        if self._closing:
            return self._result(Outcome.REFUSED, "Command runtime is closing; admission closed")
        if not self._wire_generation(generation):
            return self._result(Outcome.REFUSED, "Generation must be a uint64 integer")
        if self._job is not None:
            return self._result(Outcome.BUSY, "Another driver command or its callback is in progress")
        if generation != self._snapshot.generation:
            return self._result(Outcome.CONFLICT, "Stale generation; refresh required")
        return None

    def _deliver(self, callback: Callback, result: Result) -> None:
        try:
            callback(result)
        except BaseException:  # noqa: BLE001 - recipient interrupts are contained
            # No traceback, callback or exception object is retained. A failed
            # recipient must not kill the worker or reopen/cancel a device call.
            with self._condition:
                self._callback_failures = min(MAX_GENERATION, self._callback_failures + 1)

    def _run(self) -> None:
        while True:
            with self._condition:
                while self._job is None and not self._closing:
                    self._condition.wait()
                if self._job is None:
                    return
                enabled, generation, callback = self._job
            try:
                result = self._controller.set_enabled(enabled, generation)
            except BaseException as error:  # noqa: BLE001 - Controller re-raises interrupts
                # Controller publishes its conservative completion before
                # re-raising backend interrupts. Turn that into a callback result
                # without formatting an untrusted exception or losing the worker.
                snapshot = self._controller.snapshot()
                outcome = Outcome.UNCERTAIN if snapshot.state is State.UNKNOWN else Outcome.REFUSED
                name = type.__getattribute__(type(error), "__name__")
                result = Result(outcome, f"Controller request interrupted: {name}", snapshot)
            with self._condition:
                completed = result.snapshot
                self._snapshot = Snapshot(completed.state, True, completed.generation, completed.error)
            try:
                self._deliver(callback, result)
            finally:
                with self._condition:
                    self._snapshot = completed
                    self._job = None
                    self._condition.notify_all()
            # Do not retain the last recipient/result while idle (or during the
            # next request). Storage stays constant even after many failures.
            del callback, result, completed
