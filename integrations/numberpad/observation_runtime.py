"""Selected owner's observation boundary; no source I/O or readiness override.

Only ControlledDriver.bind_observations installs this single lifetime. The reader
and producer are separate: captures/final admission are memory-only and guarded
by the existing mutation RLock; readers never run under it. Selected idle I/O
uses the existing acknowledged auxiliary path. Mode intents use the existing
single worker, with a second atomic freshness/runtime check at reservation.
"""

from contextlib import contextmanager
from dataclasses import replace
from fractions import Fraction

from .controller import State
from .observation_policy import (
    Action,
    Decision,
    Epoch,
    Evaluator,
    Observation,
    Policy,
    Reading,
    _finite_time,
)
from .observation_producer import ObservationProducer, OwnerContext


class SelectedObservationOwner:
    """One evaluator and bounded source sample for the actual selected lifetime.

    A sequence is consumed before checking current runtime compatibility, so
    even scalar ABA cannot revive a refused tick. Runtime revision additionally
    detects activity occurring at the same represented monotonic timestamp.
    This does NOT adopt the original pollers or prove the injected reader's I/O
    contract. The owning candidate must exclude all parallel legacy producers.
    """

    def __init__(self, driver, *, max_observation_age):
        self._driver = driver
        # Validate before installing an owner or acquiring any runtime resource.
        Policy(revision=0, max_observation_age=max_observation_age)
        self._max_age = max_observation_age
        self._evaluator = Evaluator()
        self._sample: Observation | None = None
        self.producer: ObservationProducer | None = None

    @contextmanager
    def _admission(self):
        d = self._driver
        d._check_producer_admission()
        if not d._lock.acquire(blocking=False):
            raise RuntimeError("selected source mutation is busy; observation discarded")
        try:
            d._check_mutation()
            if d._observation_owner is not self or d._configuration is None:
                raise RuntimeError("observation owner/configuration lifetime changed")
            yield
        finally:
            d._lock.release()

    def _now(self):
        now = self._driver._clock()
        if not _finite_time(now):
            raise ValueError("invalid owner monotonic clock")
        return now

    def _policy(self):
        d = self._driver
        c = d._configuration
        return Policy(revision=d._configuration_revision,
            sys_numlock_enables_numpad=c.sys_numlock_enables_numpad,
            touchpad_disables_numpad=c.touchpad_disables_numpad,
            disable_due_inactivity_time=c.disable_due_inactivity_time,
            idle_enabled=c.idle_enabled, idle_time=c.idle_time,
            max_observation_age=self._max_age)

    def _snapshot(self, now):
        d = self._driver
        snapshot = d.dispatcher.query()
        mode = d._memory.get("numlock")
        state = State.ENABLED if mode is True else State.DISABLED if mode is False else State.UNKNOWN
        if state is not snapshot.state:
            state = State.UNKNOWN
        idle = d._memory.get("is_idled")
        return Observation(
            epoch=Epoch(d.dispatcher.instance, d.selection.lifetime,
                        snapshot.generation, d._configuration_revision),
            sequence=0, captured_at=now, mode=state,
            busy=snapshot.busy or d._command_active or d._auxiliary_active,
            awake=(not idle if type(idle) is bool else None),
            active_contacts=d.contacts.active_contacts,
            owned_keys_down=len(d.ledger.owned_keys),
            conflicting_keys_down=d._memory.get("_controlled_conflicting_keys_down"),
            last_activity_at=d._last_activity_at, runtime_revision=d._runtime_revision)

    def capture(self) -> OwnerContext:
        """Detach policy/runtime before provider reads, never wait behind I/O."""
        now = self._now()
        with self._admission():
            return OwnerContext(self._snapshot(now), self._policy())

    @staticmethod
    def _same_runtime(observed, current):
        return all(getattr(observed, name) == getattr(current, name) for name in (
            "epoch", "mode", "busy", "awake", "active_contacts", "owned_keys_down",
            "conflicting_keys_down", "last_activity_at", "runtime_revision"))

    def _fresh(self, observation, now):
        return (now >= observation.captured_at
                and Fraction(now) - Fraction(observation.captured_at) <= Fraction(self._max_age))

    def _revalidate(self, observation, policy, *, not_before):
        """Called by the selected dispatcher UNDER its actual reservation gate."""
        d = self._driver
        d._check_mutation()
        now = self._now()
        return (d._observation_owner is self and now >= not_before
                and self._fresh(observation, now) and policy == self._policy()
                and self._same_runtime(observation, self._snapshot(now)))

    def consume(self, observation: Observation, policy: Policy, now) -> Decision:
        """Consume once; mode reservation and idle recheck the actual owner state.

        Returned Decision is only an intent/discard, never a mode acknowledgment.
        No recipient callback runs while holding the owner lock. An idle failure
        propagates to the producer and preserves existing terminal-fault behavior.
        """
        if type(observation) is not Observation or type(policy) is not Policy:
            raise TypeError("explicit detached Observation and Policy required")
        with self._admission():
            current_time = self._now()
            current = self._snapshot(current_time)
            decision = self._evaluator.evaluate(observation, policy,
                                                current=current.epoch, now=current_time)
            if (not _finite_time(now) or current_time < now or policy != self._policy()
                    or not self._same_runtime(observation, current)):
                return replace(decision, action=Action.NONE, reason="Runtime changed during observation")
            if not self._fresh(observation, current_time):
                return decision  # Evaluator has already consumed and refused time.
            # NONE can publish fresh knowledge, but rejected temporal/replayed
            # evidence cannot. Do not infer validity by parsing diagnostic text.
            if not decision.evidence_valid:
                return decision
            self._sample = observation
            if decision.action is Action.IDLE:
                self._driver.idle_numpad()
                return decision
        if decision.desired_enabled is not None:
            d = self._driver
            d.dispatcher._submit_checked(decision.desired_enabled, decision.epoch.instance,
                decision.epoch.generation, d._discard_result,
                preflight=lambda: self._revalidate(observation, policy, not_before=current_time))
        return decision

    def system_numlock(self):
        """Expose only fresh current-lifetime knowledge, never the legacy Boolean.

        A reserved command may consume the sample captured at its pre-admission
        generation. Completion retires it; a new tick is required for another
        command. This is a bounded observation, not atomic external-state readback.
        Caller holds the owner lock, including from Mode3DriverAdapter.observe.
        """
        d, sample = self._driver, self._sample
        if sample is None or d._producer_closing.is_set() or d._closing or d._faulted:
            return None
        current = d.dispatcher.query()
        if (sample.epoch.instance != d.dispatcher.instance
                or sample.epoch.lifetime != d.selection.lifetime
                or sample.epoch.config_revision != d._configuration_revision
                or not (current.generation == sample.epoch.generation
                        or (current.busy and current.generation == sample.epoch.generation + 1))):
            return None
        try:
            if not self._fresh(sample, self._now()):
                return None
        except (TypeError, ValueError, OverflowError):
            return None
        if sample.system_numlock is Reading.ON:
            return True
        if sample.system_numlock is Reading.OFF:
            return False
        return None
