"""Opt-in, unwired observation producer; not production readiness or a poller adoption.

One explicit (instance, selected lifetime), one tick slot and at most one owned
worker. No hardware readers/writers, discovery, settings, logging, retries or
per-read threads are provided. Import/construction does not perform I/O.

capture() is a bounded memory-only owner callback, BEFORE read-only source I/O.
The injected reader MUST enforce its supplied timeout and bounded output itself;
this producer cannot interrupt arbitrary Python/kernel work. stop(False) means
callbacks/resources may still be in use, not cancellation. Never destroy them
until stop returns True. All owner/reader/clock callbacks execute without the
producer mutex. The owner must not hold its hardware mutation lock around
run_once, start or stop; only its short capture/final consume boundary may lock.

consume() owns evaluation and one-shot consumption, including current epoch,
config, lifecycle and auxiliary admission checks. A detached pre-read snapshot
is not a lease. stop closes NEW callback admission; an already admitted callback
may finish. In particular no consume is admitted after a stopped reader returns.
An owner requiring atomic shutdown versus device mutation must gate that inside
consume as well. No successful tick asserts any ControlledDriver readiness.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
from fractions import Fraction
from threading import TIMEOUT_MAX, Event, Lock, Thread, current_thread
from typing import Protocol

from .observation_policy import Decision, Epoch, Observation, Policy, Reading

MAX_SEQUENCE = (1 << 64) - 1


def _time(value: float) -> float:
    if type(value) not in (int, float):
        raise TypeError("finite nonnegative built-in int/float required")
    try:
        valid = value >= 0 and math.isfinite(value)
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError("finite nonnegative monotonic time required")
    return value


def _wait_time(value: float, *, positive=False) -> float:
    value = _time(value)
    if value > TIMEOUT_MAX or (positive and value == 0):
        raise ValueError("duration must fit threading waits and be positive when required")
    return value


@dataclass(frozen=True, slots=True)
class OwnerContext:
    """Coherent immutable runtime/policy captured before reading any source.

    seed carries actual runtime mode, busy, acknowledged awake, authoritative
    counts and the detached last actual activity timestamp on the trusted clock.
    Its sequence and source readings are ignored. Its captured_at is the oldest
    runtime evidence time. Never load runtime mode/awake from a saved flag.
    """

    seed: Observation
    policy: Policy

    def __post_init__(self):
        if type(self.seed) is not Observation or type(self.policy) is not Policy:
            raise TypeError("explicit detached Observation seed and Policy required")
        if self.seed.epoch.config_revision != self.policy.revision:
            raise ValueError("captured policy must match the seed configuration revision")


@dataclass(frozen=True, slots=True)
class SourceReadings:
    """Detached read-only pair with its OLDEST actual evidence timestamp.

    A cached pair MUST retain its original timestamp, never the current poll
    time. Unknown/unsupported is UNKNOWN, failed read is ERROR, never OFF.
    All times use the same injected trusted monotonic clock as the owner.
    """

    system_numlock: Reading
    touchpad_enabled: Reading
    captured_at: float
    conflicting_keys_down: int | None = None

    def __post_init__(self):
        if type(self.system_numlock) is not Reading or type(self.touchpad_enabled) is not Reading:
            raise TypeError("explicit Reading pair required")
        if (self.conflicting_keys_down is not None
                and (type(self.conflicting_keys_down) is not int or self.conflicting_keys_down < 0)):
            raise ValueError("conflicting key count must be unknown or a nonnegative exact integer")
        _time(self.captured_at)


class Owner(Protocol):
    """Bounded trusted owner boundary; the parent supplies the implementation."""

    def capture(self) -> OwnerContext:
        """Detach coherent memory and policy; no source reads or hardware I/O."""
        ...

    def consume(self, observation: Observation, policy: Policy, now: float) -> Decision | None:
        """Revalidate, evaluate and consume once, without retry or cached intent."""
        ...


class Reader(Protocol):
    """Trusted bounded read-only callback, bound to the exact selected identity.

    Check epoch.instance/lifetime against the owner-selected source binding;
    never rediscover/fallback by device name. Enforce timeout and resource/output
    bounds synchronously. No lock, NumLock synthesis, mode writes or source-module
    import is authorized. The producer cannot prove/enforce this contract for an
    arbitrary callback. Actual source capability knowledge is not assumed.
    """

    def __call__(self, epoch: Epoch, *, timeout: float) -> SourceReadings:
        """Return detached knowledge once; partial knowledge can retain ERROR."""
        ...


class TickResult(Enum):
    """Producer scheduling disposition, never a device-effect acknowledgment."""

    CONSUMED = "consumed"
    BUSY = "busy"
    CLOSED = "closed"
    FAILED = "failed"
    EXHAUSTED = "exhausted"


@dataclass(frozen=True, slots=True)
class Metrics:
    """Saturating counters only; no exceptions, readings or secret-bearing logs."""

    ticks_started: int = 0
    ticks_consumed: int = 0
    busy_ticks: int = 0
    capture_errors: int = 0
    lifetime_errors: int = 0
    read_errors: int = 0
    clock_errors: int = 0
    consume_errors: int = 0
    exhaustions: int = 0


class ObservationProducer:
    """One non-restartable selected lifetime with no queued/parallel ticks.

    run_once works without a worker. Once started, only the unique worker may
    run ticks, including between intervals. The interval starts AFTER a completed
    tick (Event.wait), never catch-up/backlog. initial_sequence is owner-supplied
    continuity; never create producers repeatedly to reset a sequence stream.
    """

    def __init__(self, owner: Owner, reader: Reader, *, instance: str, lifetime: str,
                 clock: Callable[[], float], interval: float, read_timeout: float, initial_sequence: int = 0):
        if not callable(getattr(owner, "capture", None)) or not callable(getattr(owner, "consume", None)):
            raise TypeError("explicit owner capture/consume callbacks required")
        if not callable(reader) or not callable(clock):
            raise TypeError("explicit bounded reader and trusted monotonic clock required")
        for value in (instance, lifetime):
            if type(value) is not str or not value:
                raise ValueError("explicit nonempty instance and selected lifetime required")
        if type(initial_sequence) is not int or not 0 <= initial_sequence <= MAX_SEQUENCE:
            raise ValueError("initial_sequence must be a uint64 integer")
        self._interval = _wait_time(interval, positive=True)
        self._read_timeout = _wait_time(read_timeout, positive=True)
        self._owner, self._reader, self._clock = owner, reader, clock
        self._identity = (instance, lifetime)
        self._next_sequence = initial_sequence
        self._last_clock: float | None = None
        self._mutex = Lock()
        self._stop = Event()
        self._quiescent = Event()
        self._quiescent.set()
        self._active_thread = None
        self._worker: Thread | None = None
        self._worker_running = False
        self._counts = {name: 0 for name in Metrics.__dataclass_fields__}

    @property
    def started(self) -> bool:
        """Whether the worker's one-time start was attempted for this lifetime."""
        with self._mutex:
            return self._worker is not None

    @property
    def metrics(self) -> Metrics:
        """Return a detached immutable counter snapshot."""
        with self._mutex:
            return Metrics(**self._counts)

    def _increment_locked(self, name):
        self._counts[name] = min(MAX_SEQUENCE, self._counts[name] + 1)

    def _increment(self, name):
        with self._mutex:
            self._increment_locked(name)

    def _refresh_quiescence_locked(self):
        if self._active_thread is None and not self._worker_running:
            self._quiescent.set()
        else:
            self._quiescent.clear()

    def start(self) -> bool:
        """Start the sole owned worker once; False means busy/already started/closed.

        A startup exception closes admission. If thread creation was interrupted,
        quiescence is not asserted on behalf of a potentially starting worker.
        """
        with self._mutex:
            if self._stop.is_set() or self._worker is not None or self._active_thread is not None:
                return False
            self._worker = Thread(target=self._run, name="numberpad-observation-worker", daemon=True)
            self._worker_running = True
            self._refresh_quiescence_locked()
            try:
                self._worker.start()
            except BaseException:
                self._stop.set()
                raise
            return True

    def stop(self, timeout: float = 0) -> bool:
        """Permanently close admission; True only when worker and tick are quiescent.

        False means an admitted callback or worker still owns resources; no
        cancellation, hardware rollback or thread termination is implied. Closing
        precedes timeout validation/wait, and survives invalid timeouts or an
        interrupted wait. Calls from this tick/worker close but never self-wait.
        Already admitted consume callbacks cannot be revoked. No new consume is
        admitted after closure, including on a late reader/error return.
        """
        caller = current_thread()
        with self._mutex:
            self._stop.set()
            self_call = caller is self._active_thread or caller is self._worker
        timeout = _wait_time(timeout)
        if self_call:
            return self._quiescent.is_set()
        # Unlike Thread.join, interrupted Event waits do not misreport liveness.
        return self._quiescent.wait(timeout)

    def _run(self):
        try:
            while not self._stop.is_set():
                self.run_once()
                if self._stop.wait(self._interval):
                    break
        finally:
            with self._mutex:
                self._stop.set()
                self._worker_running = False
                self._refresh_quiescence_locked()

    def run_once(self) -> TickResult:
        """Try one tick synchronously without creating any thread or waiting for a slot.

        Every admitted attempt consumes a sequence, even capture/read/clock errors.
        CONSUMED means owner.consume returned, not that policy requested/applied an
        action. BaseExceptions from injected callbacks are counted and contained;
        no exception object, traceback or returned decision is stored.
        """
        caller = current_thread()
        with self._mutex:
            if self._stop.is_set():
                return TickResult.CLOSED
            if (self._active_thread is not None
                    or (self._worker_running and caller is not self._worker)):
                self._increment_locked("busy_ticks")
                return TickResult.BUSY
            if self._next_sequence > MAX_SEQUENCE:
                self._increment_locked("exhaustions")
                self._stop.set()
                return TickResult.EXHAUSTED
            sequence = self._next_sequence
            self._next_sequence += 1
            self._increment_locked("ticks_started")
            self._active_thread = caller
            self._refresh_quiescence_locked()
        try:
            return self._tick(sequence)
        finally:
            with self._mutex:
                self._active_thread = None
                self._refresh_quiescence_locked()

    def _clock_value(self):
        try:
            value = _time(self._clock())
        except BaseException:  # noqa: BLE001 -- Contain injected clock interrupts; never retain tracebacks.
            self._increment("clock_errors")
            return None
        with self._mutex:
            if self._last_clock is not None and value < self._last_clock:
                self._increment_locked("clock_errors")
                return None
            self._last_clock = value
        return value

    def _tick(self, sequence):
        try:
            context = self._owner.capture()
            if type(context) is not OwnerContext:
                raise TypeError("capture must return an immutable OwnerContext")
        except BaseException:  # noqa: BLE001 -- Owner errors cannot kill the sole producer worker.
            self._increment("capture_errors")
            return TickResult.FAILED
        if self._stop.is_set():
            return TickResult.CLOSED
        seed = context.seed
        if (seed.epoch.instance, seed.epoch.lifetime) != self._identity:
            self._increment("lifetime_errors")
            return TickResult.FAILED
        started = self._clock_value()
        if self._stop.is_set():
            return TickResult.CLOSED
        if started is None:
            return TickResult.FAILED
        if seed.captured_at > started:
            self._increment("capture_errors")
            return TickResult.FAILED
        failed_read = False
        try:
            sample = self._reader(seed.epoch, timeout=self._read_timeout)
            if type(sample) is not SourceReadings:
                raise TypeError("reader must return detached SourceReadings")
        except BaseException:  # noqa: BLE001 -- Failed knowledge stays ERROR, including reader interruption.
            self._increment("read_errors")
            failed_read = True
            sample = SourceReadings(Reading.ERROR, Reading.ERROR, started)
        if self._stop.is_set():
            return TickResult.CLOSED
        now = self._clock_value()
        if self._stop.is_set():
            return TickResult.CLOSED
        if now is None:
            return TickResult.FAILED
        # This detects a late return, but cannot enforce a deadline or kill a
        # reader. Failed-read evidence uses attempt start, NEVER fresh end time.
        # Validate each timestamp before taking min: an older runtime timestamp
        # must not disguise an impossible future source observation (or vice versa).
        if (sample.captured_at > now
                or Fraction(now) - Fraction(started) > Fraction(self._read_timeout)):
            if not failed_read:
                self._increment("read_errors")
            sample = SourceReadings(Reading.ERROR, Reading.ERROR, started)
        observation = replace(seed, sequence=sequence,
                              captured_at=min(seed.captured_at, sample.captured_at),
                              system_numlock=sample.system_numlock,
                              touchpad_enabled=sample.touchpad_enabled,
                              conflicting_keys_down=sample.conflicting_keys_down)
        with self._mutex:
            if self._stop.is_set():
                return TickResult.CLOSED
            # Linearization point for consume admission. Keep this tick active
            # until callback completion, but NEVER run owner code under our lock.
        try:
            self._owner.consume(observation, context.policy, now)
        except BaseException:  # noqa: BLE001 -- Do not retry or kill the worker after an uncertain mutation.
            self._increment("consume_errors")
            return TickResult.FAILED
        self._increment("ticks_consumed")
        return TickResult.CONSUMED
