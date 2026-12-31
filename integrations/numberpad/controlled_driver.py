"""Opt-in, NONDEPLOYABLE binding for controlled_source's selected definitions.

Construction does not read source/settings/devices or run XInput. Callers supply
actual owner-verified selection metadata, the existing driver RLock, memory,
uinput lifetime and libevdev constructors/codes. Never obtain that memory by
importing/executing the original module. No global keyboard listener exists.

This slice really binds selected sends, contacts, gestures, MODE3 hooks and
bookkeeping and owner-supplied runtime preferences. Ownership/profile readiness is
derived only from a completed SelectedRuntimeBootstrap and terminal lifecycle gates;
there is no caller-supplied readiness switch. Selected
idle/wake/brightness updates are runtime-only, never persistence acknowledgments. Commands require
completed bootstrap and current admission evidence. Known-on system NumLock remains an activation prerequisite;
this API never synthesizes it. No exclusive grab or pointer-profile change.

The uinput contract is libevdev's synchronous send_events: return None only after
all writes complete, raise on partial failure. A final SYN_REPORT is the flush;
there is no invented asynchronous acknowledgment or physical delivery claim.
"""

import math
from _thread import RLock
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, fields
from threading import Event, current_thread
from time import monotonic
from typing import Protocol

from .configuration import DriverConfiguration, validate_configuration
from .controller import Controller, Outcome, Result, State, TappingPolicy
from .dispatcher import MAX_GENERATION, Callback, Dispatcher
from .driver_adapter import DriverObservation, Mode3DriverAdapter, Mode3DriverHooks
from .gesture_gate import EV_SYN, SYN_DROPPED, SYN_REPORT, ContactGestureGate
from .layout_profile import GX650RX_GX551_PROFILE
from .layout_runtime import SelectedLayoutRuntime, SelectedLayoutSnapshot
from .linux_contacts import TypeBContactSnapshot
from .linux_lifetime import LinuxInputLifetimeMonitor
from .linux_observation import InputIdentityResolver, Runner, make_linux_observation_reader
from .observation_policy import _finite_time
from .observation_poller_gate import OWNER_HOOK_NAME
from .observation_producer import ObservationProducer
from .observation_reader import IdentityBoundObservationReader
from .observation_runtime import SelectedObservationOwner
from .owned_keys import MAX_BATCH_CHANGES, KeyChange, OwnedKeyLedger, OwnedKeysError
from .source_identity import DeviceIdentity
from .x11_tapping import X11TappingAdapter


class SliceRefused(RuntimeError):
    """Selected source path is unavailable; never retry a possibly partial send."""


class _AuxiliaryRefused(SliceRefused):
    """Owner-side auxiliary admission/parameter refusal before a transport attempt."""


class _SelectedDispatcher(Dispatcher):
    """Make command reservation atomic with selected auxiliary/input admission.

    A busy mutation lock means an immediate BUSY decision, not a queued command.
    Only the nonblocking reservation runs under the owner RLock. Immediate user
    delivery is deferred until unlock; an accepted worker also waits for unlock
    before delivering. No hardware I/O, recipient callback or join holds this gate.
    """

    def __init__(self, controller, owner):
        self._owner = owner
        super().__init__(controller)

    def submit(self, enabled, instance, generation, callback: Callback):
        return self._submit_checked(enabled, instance, generation, callback)

    def _submit_checked(self, enabled, instance, generation, callback: Callback, *, preflight=None):
        # The observation owner supplies a bounded memory-only check, evaluated
        # under the actual reservation gate, not on an earlier admission lease.
        if not callable(callback):
            raise TypeError("callback must be callable")
        owner = self._owner
        if owner._owns_lock():
            raise SliceRefused("submit outside the driver mutation lock")
        if owner._producer_closing.is_set():
            result = Result(Outcome.REFUSED, "Selected producer lifetime is closing", self.query())
            self._deliver(callback, result)
            return result
        if not owner._lock.acquire(blocking=False):
            result = Result(Outcome.BUSY, "Selected source mutation is in progress", self.query())
            self._deliver(callback, result)
            return result
        unlocked, caller = Event(), current_thread()
        def deliver_after_unlock(result):
            if current_thread() is not caller:
                unlocked.wait()
                callback(result)
        try:
            if owner._legacy_blocked or owner._auxiliary_active:
                result = Result(Outcome.BUSY, "Selected producer is unavailable", self.query())
            elif preflight is not None and not preflight():
                result = Result(Outcome.REFUSED, "Observation changed before command reservation", self.query())
            else:
                result = super().submit(enabled, instance, generation, deliver_after_unlock)
        finally:
            owner._lock.release()
            unlocked.set()
        if result is not None:
            self._deliver(callback, result)
        return result


@dataclass(frozen=True, slots=True)
class Selection:
    """Owner-verified selected device/capabilities and current-keymap NumLock codes.

    This is input evidence, not discovery/authentication. slot_count must be the
    real zero-based ABS_MT_SLOT maximum + 1, reports_touch the actual capability.
    numlock_codes must include Linux KEY_NUMLOCK and every current mapped Num_Lock
    code. DeviceIdentity records the selected keyboard/touchpad event node and
    canonical sysfs parent; xinput_device_node must match the touchpad event node.
    These values are evidence, not authentication: the owner must revalidate them
    and retire this binding on hotplug or any selection/lifetime change.
    """

    xinput_id: int
    name: str
    lifetime: str
    slot_count: int
    reports_touch: bool
    numlock_codes: frozenset[int]
    keyboard_device: DeviceIdentity
    touchpad_device: DeviceIdentity
    xinput_device_node: str

    def __post_init__(self):
        if type(self.slot_count) is not int or not 1 <= self.slot_count <= 256:
            raise ValueError("real zero-based slot metadata required")
        if type(self.reports_touch) is not bool:
            raise TypeError("actual BTN_TOUCH capability required")
        if (type(self.keyboard_device) is not DeviceIdentity
                or type(self.touchpad_device) is not DeviceIdentity):
            raise TypeError("verified keyboard and touchpad device identities required")
        if (type(self.xinput_device_node) is not str
                or self.xinput_device_node != self.touchpad_device.event_path):
            raise ValueError("XInput Device Node must match the selected touchpad event node")
        if self.keyboard_device == self.touchpad_device:
            raise ValueError("keyboard and touchpad must be distinct physical devices")
        if (type(self.numlock_codes) is not frozenset or 69 not in self.numlock_codes
                or any(type(n) is not int or not 0 <= n <= 767 for n in self.numlock_codes)):
            raise ValueError("explicit current Num_Lock codes including KEY_NUMLOCK required")


def _normalized(event):
    """libevdev InputEvent -> detached integers, not EventCode.__int__ guesses."""
    event_type, code, value = event.type.value, event.code.value, event.value
    if (any(type(n) is not int for n in (event_type, code, value))
            or type(event.code.type.value) is not int or event.code.type.value != event_type
            or not 0 <= event_type <= 31 or not 0 <= code <= 65535
            or not -(1 << 31) <= value < (1 << 31)):
        raise SliceRefused("invalid libevdev event envelope")
    return event_type, code, value


class _UinputSink:
    def __init__(self, owner):
        self.owner = owner

    def send(self, changes):
        owner = self.owner
        if owner._pending is not None:
            events = owner._pending
        else:
            # Recovery/release comes from the ledger, never legacy slot arrays.
            events = tuple(owner._input_event(owner._codes[c.code], c.value) for c in changes)
            events += (owner._input_event(owner._syn, 0),)
        result = owner._uinput.send_events(events)
        if result is not None:
            raise OwnedKeysError("uinput did not acknowledge synchronous completion")

    def flush(self):
        # send() already synchronously wrote the final SYN_REPORT. Any exception
        # propagated before acknowledgment; do not issue another send/retry here.
        return None


class _BootstrapOwner(Protocol):
    @property
    def ready(self) -> bool: ...


class ControlledDriver:
    """One selected source/input lifetime and real MODE3 command runtime.

    Only selected definitions participate. Exposing dispatcher does not authorize
    direct adapter/hook calls or concurrent legacy mode writers. hooks() is an
    owner-only split interface for acceptance/composition, NOT a control API.
    Snapshot clients use dispatcher.query(), which never waits for the driver
    mutation lock or I/O. observe() is memory-only but serialized with mutations.
    """

    missing_owners = (
        "external preference persistence (not adopted by design)",
        "complete selected source/event-stream execution and drain recovery",
        "restart/reselection ownership after retired lifetimes",
        "remaining unsupported recognizer helpers and non-selected uinput producers",
    )

    def __init__(self, memory, *, mutation_lock, selection: Selection, key_codes,
                 syn_report, input_event, xinput_runner, clock: Callable[[], float] = monotonic):
        if not isinstance(mutation_lock, RLock):
            raise TypeError("use the existing driver RLock")
        if type(memory) is not dict or type(selection) is not Selection:
            raise TypeError("explicit driver memory and owner-verified Selection required")
        self._memory, self._lock, self.selection = memory, mutation_lock, selection
        self._input_event, self._syn = input_event, syn_report
        if not callable(input_event) or (syn_report.type.value, syn_report.value) != (0, 0):
            raise ValueError("libevdev InputEvent and SYN_REPORT code required")
        self._codes = self._validate_codes(key_codes)
        self._uinput = memory["udev"]
        if not callable(getattr(self._uinput, "send_events", None)):
            raise TypeError("driver-owned synchronous uinput required")
        self._pending = None
        self._drawing = None
        self._legacy_blocked = False
        self._producer_closing = Event()
        self._slot_keys = [set() for _ in range(selection.slot_count)]
        self._closing = self._faulted = self._command_active = False
        self._auxiliary_active = self._auxiliary_attempted = False
        self._baseline = None
        self._dirty = False
        self._configuration = None
        self._configuration_revision = 0
        if not callable(clock):
            raise TypeError("explicit trusted monotonic clock required")
        self._clock: Callable[[], float] = clock
        self._last_activity_at: float | None = None
        self._runtime_revision = 0
        self._observation_owner = None
        self._lifetime_monitor: LinuxInputLifetimeMonitor | None = None
        self._layout_runtime: SelectedLayoutRuntime | None = None
        self._layout_snapshot: SelectedLayoutSnapshot | None = None
        self._layout_retired = Event()
        self._bootstrap_owner: _BootstrapOwner | None = None
        self.contacts = ContactGestureGate(mutation_lock=mutation_lock,
            slot_count=selection.slot_count, reports_touch=selection.reports_touch)
        self.ledger = OwnedKeyLedger(_UinputSink(self), mutation_lock=mutation_lock)
        self._tapping = X11TappingAdapter(selection.xinput_id, device_name=selection.name,
                                         lifetime_id=selection.lifetime, runner=xinput_runner)
        self.adapter = Mode3DriverAdapter(self.hooks(), mutation_lock=mutation_lock)
        controller = Controller(self, State.UNKNOWN, tapping_policy=TappingPolicy.DRIVER_MODE3)
        self.dispatcher = _SelectedDispatcher(controller, self)

    def bind_observations(self, reader, *, interval=0.5, read_timeout=0.25,
                          max_observation_age=1.0, lifetime_monitor=None):
        """Install one read-only producer lifetime, without starting it or I/O.

        The selected source's time helper must use this same monotonic clock.
        No installed poller is replaced here; a complete candidate must exclude
        legacy producers and supply actual bounded, identity-bound source reads.
        Once bound, stale source knowledge never falls back to legacy Booleans.
        """
        self._check_producer_admission()
        if not self._lock.acquire(blocking=False):
            raise SliceRefused("selected source mutation is busy")
        try:
            self._check_mutation()
            if self._configuration is None or self._observation_owner is not None:
                raise SliceRefused("configuration and a single observation owner are required")
            if (lifetime_monitor is not None
                    and (type(lifetime_monitor) is not LinuxInputLifetimeMonitor
                         or self.selection.keyboard_device not in lifetime_monitor.devices
                         or self.selection.touchpad_device not in lifetime_monitor.devices)):
                raise SliceRefused("lifetime monitor must cover selected keyboard and touchpad")
            owner = SelectedObservationOwner(self, max_observation_age=max_observation_age)
            producer = ObservationProducer(owner, reader, instance=self.dispatcher.instance,
                lifetime=self.selection.lifetime, clock=self._clock, interval=interval,
                read_timeout=read_timeout)
            owner.producer = producer
            self._lifetime_monitor = lifetime_monitor
            self._observation_owner = owner
            return producer
        finally:
            self._lock.release()

    def bind_linux_observations(self, *, interval=0.5, read_timeout=0.25,
                                max_observation_age=1.0, resolver: InputIdentityResolver | None = None,
                                runner: Runner | None = None, keyboard_inventory=None,
                                lifetime_monitor_factory=None):
        """Discover and bind real read-only Linux sources plus a hotplug monitor.

        This explicit operation subscribes to kernel input hotplug before sysfs
        discovery to close the discovery-to-monitor race. It starts no periodic
        observation producer; `start_observations` does that only after binding.
        The installed driver remains untouched.
        """
        self._check_producer_admission()
        if self._configuration is None or self._observation_owner is not None:
            raise SliceRefused("configuration and one unbound observation lifetime required")
        identity = (self.dispatcher.instance, self.selection.lifetime)
        monitor_factory = LinuxInputLifetimeMonitor if lifetime_monitor_factory is None else lifetime_monitor_factory
        if not callable(monitor_factory):
            raise TypeError("lifetime monitor factory must be callable")
        monitor = monitor_factory(
            (self.selection.keyboard_device, self.selection.touchpad_device),
            self.retire_observations, watch_all_input=True)
        if type(monitor) is not LinuxInputLifetimeMonitor:
            raise SliceRefused("lifetime monitor factory returned an unsupported monitor")
        if not monitor.start():
            raise SliceRefused("could not establish a fresh input lifetime monitor")
        try:
            reader = make_linux_observation_reader(
                identity, self.selection.keyboard_device, self.selection.touchpad_device,
                xinput_id=self.selection.xinput_id, xinput_name=self.selection.name,
                clock=self._clock, on_identity_lost=self.retire_observations,
                resolver=resolver, runner=runner, keyboard_inventory=keyboard_inventory,
                lifetime_monitor=monitor)
            return self.bind_observations(reader, interval=interval, read_timeout=read_timeout,
                max_observation_age=max_observation_age, lifetime_monitor=monitor)
        except BaseException:
            monitor.stop(0)
            raise

    def make_observation_reader(self, read_system_numlock, read_touchpad, *,
                                conflict_devices, read_conflicts):
        """Bind injected providers to this driver's instance and selected devices.

        Constructing the adapter performs no reads. Providers must verify the
        actual kernel identity on every bounded read and return SourceEvidence;
        the composition boundary rejects stale instance/lifetime/device evidence.
        """
        return IdentityBoundObservationReader(
            (self.dispatcher.instance, self.selection.lifetime),
            self.selection.keyboard_device, self.selection.touchpad_device,
            read_system_numlock, read_touchpad, clock=self._clock,
            conflict_devices=conflict_devices, read_conflicts=read_conflicts,
            on_identity_lost=self.retire_observations)

    def _require_layout_quiescence_locked(self):
        current = self.dispatcher.query()
        if (self._configuration is None or self._command_active or current.busy
                or current.state is not State.DISABLED or self._pending is not None
                or self._memory.get("numlock") is not False or self._dirty
                or self._baseline != 0 or self.contacts.requires_resynchronization
                or self.contacts.active_contacts != 0 or self.ledger.owned_keys):
            raise SliceRefused(
                "layout generation publication requires disabled, authoritative all-up "
                "state and acknowledged owned-key release")

    def _valid_layout_snapshot(self, snapshot):
        return (type(snapshot) is SelectedLayoutSnapshot
                and (snapshot.instance, snapshot.lifetime, snapshot.keyboard,
                     snapshot.geometry.device, snapshot.keymap.display)
                == (self.dispatcher.instance, self.selection.lifetime,
                    self.selection.keyboard_device, self.selection.touchpad_device,
                    snapshot.display)
                and snapshot.geometry.profile is GX650RX_GX551_PROFILE)

    @property
    def layout_snapshot(self):
        """Return the driver's latest published layout evidence, never staged data."""
        with self._lock:
            if self._layout_retired.is_set() or self._layout_snapshot is None:
                raise SliceRefused("selected layout evidence is unavailable or retired")
            return self._layout_snapshot

    def resolve_layout_key(self, symbol, *, generation=None):
        """Resolve one published layout symbol into an owned evdev event object.

        The snapshot is the sole source for symbolic layout resolution. Every
        resulting code must belong to this driver's validated selected keymap and
        must not be a NumLock code; stale or retired layout evidence is refused.
        A multi-code mapping is returned as a list to preserve recognizer chord
        semantics.
        """
        with self._lock:
            if self._layout_retired.is_set() or self._layout_snapshot is None:
                raise SliceRefused("selected layout evidence is unavailable or retired")
            snapshot = self._layout_snapshot
            if generation is not None and generation != snapshot.generation:
                raise SliceRefused("stale selected layout generation")
            if type(symbol) is not str or not symbol:
                raise SliceRefused("layout symbol must be a nonempty string")
            codes = next((values for name, values in snapshot.evdev_codes if name == symbol), None)
            if not codes:
                raise SliceRefused("layout symbol is not published")
            if any(type(code) is not int or code in self.selection.numlock_codes
                   or code not in self._codes for code in codes):
                raise SliceRefused("layout symbol resolves outside owned selected keymap")
            events = [self._codes[code] for code in codes]
            return events[0] if len(events) == 1 else events

    def resolve_layout_key_if_published(self, symbol):
        """Resolve a symbol when layout evidence is bound, else return ``None``.

        This compatibility boundary lets inert recognizer artifacts run without a
        layout owner while making an active published layout authoritative.
        """
        with self._lock:
            if self._layout_snapshot is None and not self._layout_retired.is_set():
                return None
        return self.resolve_layout_key(symbol)

    def bind_layout_runtime(self, runtime, *, timeout=1.0):
        """Bind one composed read-only layout owner while the driver is disabled/all-up."""
        if self._owns_lock():
            raise SliceRefused("layout startup must run outside the driver mutation lock")
        if type(runtime) is not SelectedLayoutRuntime:
            raise TypeError("exact SelectedLayoutRuntime owner required")
        expected_binding = (self.dispatcher.instance, self.selection.lifetime)
        if runtime.binding[:4] != (expected_binding, self.selection.keyboard_device,
                                  self.selection.touchpad_device, GX650RX_GX551_PROFILE):
            raise SliceRefused("layout runtime does not match selected driver identities/profile")
        self._check_producer_admission()
        if not self._lock.acquire(blocking=False):
            raise SliceRefused("selected driver mutation is busy")
        try:
            self._check_mutation()
            self._require_layout_quiescence_locked()
            if self._layout_runtime is not None:
                raise SliceRefused("one layout runtime is already bound")
        finally:
            self._lock.release()

        snapshot = runtime.start(timeout=timeout)
        if not self._valid_layout_snapshot(snapshot):
            runtime.close()
            raise SliceRefused("initial layout snapshot does not match selected driver")
        if not self._lock.acquire(blocking=False):
            runtime.close()
            raise SliceRefused("selected driver mutation is busy after layout startup")
        try:
            self._check_mutation()
            self._require_layout_quiescence_locked()
            if self._layout_runtime is not None or self._layout_retired.is_set():
                raise SliceRefused("layout binding changed during startup")
            self._layout_runtime = runtime
            self._layout_snapshot = snapshot
        except BaseException:
            self._lock.release()
            runtime.close()
            raise
        else:
            self._lock.release()
        return snapshot

    def refresh_layout_runtime(self, *, timeout=1.0, wait_timeout=0.25):
        """Stage a layout update, publish only when this driver's quiescence gate passes."""
        self._check_producer_admission()
        if self._layout_retired.is_set():
            raise SliceRefused("selected layout lifetime has been retired")
        runtime = self._layout_runtime
        if runtime is None:
            raise SliceRefused("selected layout runtime is not bound")
        try:
            candidate = runtime.prepare_refresh(timeout=timeout, wait_timeout=wait_timeout)
        except BaseException:
            self._layout_retired.set()
            raise
        if candidate is None:
            return None
        if not self._valid_layout_snapshot(candidate):
            self._layout_retired.set()
            runtime.close()
            raise SliceRefused("staged layout candidate crossed selected driver identities")
        if not self._lock.acquire(blocking=False):
            raise SliceRefused("selected driver mutation is busy; layout update remains staged")
        try:
            self._check_mutation()
            if self._layout_runtime is not runtime or self._layout_retired.is_set():
                raise SliceRefused("selected layout owner changed before publication")
            self._require_layout_quiescence_locked()
            if self._runtime_revision == MAX_GENERATION:
                raise SliceRefused("runtime generation exhausted before layout publication")
            published = runtime._publish_staged(candidate)
            self._advance_runtime()
            self._layout_snapshot = published
            return published
        finally:
            self._lock.release()

    def retire_observations(self):
        """Permanently stop admission when a bound provider detects identity loss.

        This is a nonblocking retirement signal, not resource teardown or hotplug
        recovery. The caller must still run close after the pending read unwinds.
        """
        self._producer_closing.set()
        self._layout_retired.set()
        owner = self._observation_owner
        producer = owner.producer if owner is not None else None
        if producer is not None:
            producer.stop(0)
        monitor = self._lifetime_monitor
        if monitor is not None:
            monitor.stop(0)

    def install_observation_poller_hook(self, namespace: dict):
        """Install this bound driver's startup callback before executing gated source.

        The target namespace must be the isolated rewritten module's globals and
        must not already define the hook. This only binds a callback; it never
        executes source or marks the owner ready.
        """
        if type(namespace) is not dict:
            raise TypeError("isolated source globals dictionary required")
        if OWNER_HOOK_NAME in namespace:
            raise SliceRefused("refusing to replace an existing observation startup hook")
        namespace[OWNER_HOOK_NAME] = self._start_selected_observation_owner

    def _start_selected_observation_owner(self):
        """Hook for the pinned poller rewrite; True only for a monitored owner.

        No bound monitored owner means False and preserves original pollers. Once
        this owner has attempted startup or its lifetime has retired, return True
        so legacy pollers cannot take over after an uncertain selected startup.
        """
        owner = self._observation_owner
        if owner is None or self._lifetime_monitor is None or owner.producer is None:
            return False
        producer = owner.producer
        started = self.start_observations()
        return started or producer.started or self._producer_closing.is_set()

    def start_observations(self):
        """Start the bound read-only producer once, without holding the driver lock.

        Returns False when no producer is bound, the lifetime is closing, or the
        producer has already started/stopped. Close races are serialized by the
        producer's permanent admission gate: either startup is refused or close
        stops the newly started worker before it can run another tick.
        """
        owner = self._observation_owner
        producer = owner.producer if owner is not None else None
        if producer is None:
            return False
        try:
            self._check_producer_admission()
        except SliceRefused:
            return False
        monitor = self._lifetime_monitor
        if monitor is not None and not monitor.active and not monitor.start():
            return False
        return producer.start()

    def _advance_runtime(self, *, activity=False):
        # An event can return all scalar state to its previous values at the same
        # clock tick; a distinct revision still invalidates pre-read observations.
        if self._runtime_revision == MAX_GENERATION:
            self._faulted = True
            raise SliceRefused("runtime observation revision exhausted")
        if activity:
            now = self._clock()
            if (not _finite_time(now) or (self._last_activity_at is not None
                                         and now < self._last_activity_at)):
                self._faulted = True
                raise SliceRefused("invalid or backwards activity clock")
            self._last_activity_at = now
        self._runtime_revision += 1

    @property
    def configuration_revision(self):
        """Return the uint64 runtime preference revision, initially zero."""
        with self._lock:
            return self._configuration_revision

    @property
    def configuration(self):
        """Return the last detached preference snapshot, or None before apply."""
        with self._lock:
            return self._configuration

    def apply_configuration(self, snapshot, *, expected_revision):
        """Install preferences only while coherently disabled, without any I/O.

        Parsing/reading belongs to the caller. Validate, detach dataclass fields
        and revalidate outside the owner lock: frozen/exact types alone do not
        prevent a caller using object.__setattr__ during this handoff. Only the
        detached snapshot supplies the source mapping used for publication.

        Ignore the mapping's legacy 1/5 support_for_maximum_abs_mt_slots policy:
        the existing memory field and slot arrays describe physical capacity and
        remain unchanged. Multitouch requires at least two real selected slots,
        not five fabricated slots; it never changes the hardware/array lifetime.

        The disabled-only table/brightness replacement installs a REQUESTED index
        (possibly None), not an acknowledged brightness or physical readback.
        Auxiliary writes remain the only runtime brightness acknowledgments.
        Saved mode/idle metadata never overrides numlock/is_idled/last_event_time.
        Generation invalidation precedes publication under the same gate used by
        command reservation. Reload cancels contact/gesture knowledge; recognizer
        and timer producers must obtain explicit resynchronization before use.
        """
        if type(expected_revision) is not int or not 0 <= expected_revision <= MAX_GENERATION:
            raise SliceRefused("expected configuration revision must be an exact uint64 integer")
        validate_configuration(snapshot)
        detached = DriverConfiguration(**{field.name: getattr(snapshot, field.name)
                                          for field in fields(DriverConfiguration)})
        validate_configuration(detached)
        namespace = detached.source_namespace()
        del namespace["support_for_maximum_abs_mt_slots"]

        self._check_producer_admission()
        if not self._lock.acquire(blocking=False):
            raise SliceRefused("selected source mutation is busy")
        try:
            self._check_mutation()
            current = self.dispatcher.query()
            initial_unknown = (current.state is State.UNKNOWN
                               and self._configuration is None
                               and self._configuration_revision == 0
                               and expected_revision == 0)
            known_disabled = (current.state is State.DISABLED
                              and self._memory.get("numlock") is False)
            if (self._command_active or current.busy or self._pending is not None
                    or not (initial_unknown or known_disabled)
                    or self._dirty or self._baseline != 0
                    or self.contacts.active_contacts != 0 or self.ledger.owned_keys):
                raise SliceRefused("configuration requires initial unknown or idle disabled mode, healthy empty ledger and authoritative all-up")
            if expected_revision != self._configuration_revision:
                raise SliceRefused("stale configuration revision; refresh required")
            if self._configuration_revision == MAX_GENERATION or self._runtime_revision == MAX_GENERATION:
                raise SliceRefused("configuration/runtime revision exhausted")
            if detached.multitouch and self.selection.slot_count < 2:
                raise SliceRefused("multitouch requires at least two physical selected slots")
            if current.generation == MAX_GENERATION:
                raise SliceRefused("dispatcher generation exhausted")
            revision = self._configuration_revision + 1
            if not initial_unknown:
                result = self.dispatcher.reconcile_from_trusted_driver(
                    State.DISABLED, current.generation)
                if result.outcome is not Outcome.APPLIED_UNVERIFIED:
                    raise SliceRefused("configuration generation invalidation refused")
            self._memory.update(namespace)
            self._configuration = detached
            self._configuration_revision = revision
            self._advance_runtime()
            self.contacts.invalidate()
            self._baseline = None
            return revision
        finally:
            self._lock.release()

    def _validate_codes(self, codes):
        if type(codes) is not dict or not codes:
            raise ValueError("explicit selected keymap codes required")
        result = {}
        for number, code in codes.items():
            KeyChange(number, 1)
            if (number in self.selection.numlock_codes
                    or type(code.value) is not int or type(code.type.value) is not int
                    or (code.type.value, code.value) != (1, number)):
                raise ValueError("keymap must contain selected numeric keys, never NumLock")
            result[number] = code
        return result

    def _identity_valid(self):
        m = self._memory
        return (m.get("_controlled_selection") is self.selection
                and m.get("udev") is self._uinput
                and type(m.get("enabled_touchpad_pointer")) is int
                and m["enabled_touchpad_pointer"] == 3)

    def _check_producer_admission(self):
        monitor = self._lifetime_monitor
        if monitor is not None and monitor.retired:
            self._producer_closing.set()
        if self._producer_closing.is_set():
            raise SliceRefused("selected source producer admission is closing")

    def _check_mutation(self):
        self._check_producer_admission()
        if (self._legacy_blocked or self._closing or self._faulted or self._auxiliary_active
                or self.ledger.faulted or self.ledger.closing
                or not self._identity_valid() or self.adapter.uncertain or self.adapter.closing):
            raise SliceRefused("selected source lifetime is closed, faulted or changed")

    @contextmanager
    def mutation(self, *, require_contacts=False):
        """Gate before AND after acquiring the SAME owner lock, then mutate.

        Contact-loss refusals occur before entering source code, without terminally
        faulting a recoverable contact stream. Dirty but known frames remain usable.
        In-flight I/O is not cancelled; later nested producer entries still gate.
        """
        self._check_producer_admission()
        with self._lock:
            self._check_mutation()
            if require_contacts and (self.contacts.requires_resynchronization or self._baseline is None):
                raise SliceRefused("numeric emission requires coherent contact resynchronization")
            if require_contacts and self._memory.get("is_idled") is True:
                raise _AuxiliaryRefused("numeric processing requires an acknowledged wake")
            try:
                yield
            except _AuxiliaryRefused:
                # A failed wake admission must abort this listener, not continue
                # numeric processing or pretend zero-effect refusal lost hardware.
                # Attempted auxiliary I/O already latches its own terminal fault.
                raise
            except BaseException:
                self._faulted = True
                self.contacts.invalidate()
                self._baseline = None
                raise

    def observe(self):
        """Read actual source mode/profile/lifetime and ledger/contact memory only.

        Dirty frames retain a valid baseline count but input_ready=False; that is
        a harmless admission refusal, not device loss. Lost/resync-required frames
        expose unknown counts. No count, NumLock knowledge or conflict-free state
        is invented from empty legacy coordinates or an empty key ledger.
        """
        with self._lock:
            value = self._memory.get("numlock")
            state = State.ENABLED if value is True else State.DISABLED if value is False else State.UNKNOWN
            committed = self.contacts.active_contacts
            # A producer stop is not an interruption of an already admitted
            # transition. Internal gates cannot finalize until its lock is free.
            input_ready = (not self._legacy_blocked and self._identity_valid()
                           and (not self._producer_closing.is_set() or self._command_active)
                           and not self._closing and not self._faulted
                           and not self.ledger.closing and not self.ledger.faulted
                           and committed is not None)
            bootstrap = self._bootstrap_owner
            # Retirement sets the producer gate before teardown. Do not take
            # the lifecycle lock here: shutdown can be waiting for this lock.
            # The adapter latches uncertainty during its own completion checks;
            # its operation gate rejects any previously latched failure.
            ready = (bootstrap is not None and bootstrap._ready
                     and not self._producer_closing.is_set() and not self._closing
                     and not self._faulted and (self._command_active or not self.adapter.uncertain))
            return DriverObservation(state=state, ownership_ready=ready,
                mode3_profile_ready=ready, input_ready=input_ready,
                system_numlock=(self._observation_owner.system_numlock() if self._observation_owner is not None
                                else self._memory.get("_controlled_system_numlock")),
                active_contacts=(None if self.contacts.requires_resynchronization else
                                                 self._baseline if committed is None else committed),
                owned_keys_down=len(self.ledger.owned_keys),
                conflicting_keys_down=self._memory.get("_controlled_conflicting_keys_down"))

    def hooks(self):
        """Owner-only concrete split hooks, never legacy activate/local_numlock."""
        return Mode3DriverHooks(observe=self.observe, enable_transport=self._enable,
            disable_transport=self._disable, release_owned_keys=self._release,
            commit_enabled=self._commit, set_tapping_enabled=self._set_tapping,
            read_tapping_enabled=self._read_tapping)

    def _check_hook(self):
        if self._legacy_blocked or self._closing or self._faulted or self.ledger.faulted or not self._identity_valid():
            raise SliceRefused("MODE3 hook lifetime is closed, faulted or changed")

    def _enable(self):
        with self._lock:
            self._check_hook()
            if self._observation_owner is not None and self._observation_owner.system_numlock() is not True:
                raise SliceRefused("NumLock observation expired before enable transport")
            return self._memory["enable_transport"]()

    def _disable(self):
        with self._lock:
            self._check_hook()
            return self._memory["disable_transport"]()

    def _release(self):
        with self._lock:
            self._check_hook()
            self.ledger.release_owned_keys()
            self._prune_slot_keys()

    def _commit(self, enabled):
        with self._lock:
            self._check_hook()
            if type(enabled) is not bool:
                raise TypeError("enabled must be bool")
            self._memory["numlock"] = enabled  # Memory only; never config_set.
            self._memory["is_idled"] = False
            self._advance_runtime()

    def _set_tapping(self, enabled):
        with self._lock:
            self._check_hook()
            return self._tapping.set_tapping_enabled(enabled)

    def _read_tapping(self):
        with self._lock:
            self._check_hook()
            return self._tapping.read_tapping_enabled()

    def establish_disabled_startup(self):
        """Establish known disabled MODE3 state before opening normal readiness."""
        self._check_producer_admission()
        with self._lock:
            self._check_mutation()
            current = self.dispatcher.query()
            if (self._configuration is None or current.busy or current.state is not State.UNKNOWN
                    or self._command_active or self._auxiliary_active or self._pending is not None
                    or self._dirty or self._baseline != 0
                    or self.contacts.requires_resynchronization
                    or self.contacts.active_contacts != 0 or self.ledger.owned_keys):
                raise SliceRefused(
                    "startup mode establishment requires configured authoritative all-up unknown state")
            self._command_active = True
            try:
                self.adapter.establish_disabled_startup()
                reconciled = self.dispatcher.reconcile_from_trusted_driver(
                    State.DISABLED, current.generation)
                if reconciled.outcome is not Outcome.APPLIED_UNVERIFIED:
                    self._faulted = True
                    raise SliceRefused("startup mode reconciliation failed after acknowledged disable")
                return reconciled
            except BaseException:
                self.contacts.invalidate()
                self._baseline = None
                raise
            finally:
                self._command_active = False

    def set_device_enabled(self, enabled):
        """Dispatcher-owned backend; the adapter validates admission and completion."""
        with self._lock:
            self._command_active = True
            try:
                return self.adapter.set_device_enabled(enabled)
            finally:
                self._command_active = False

    def _owns_lock(self) -> bool:
        # CPython RLock exposes this owner check, but its type stub omits it.
        return getattr(self._lock, "_is_owned")()  # noqa: B009

    def submit(self, enabled, instance, generation, callback):
        """Submit once outside the owner lock, with no refresh/retry or synthesis."""
        if self._owns_lock():
            raise SliceRefused("submit outside the driver mutation lock")
        self._check_producer_admission()
        return self.dispatcher.submit(enabled, instance, generation, callback)

    @staticmethod
    def _validate_auxiliary_byte(value):
        if type(value) is not str or not 0 <= int(value, 16) <= 255:
            raise ValueError("brightness must be a hexadecimal byte string")

    def _validate_auxiliary_parameters(self, name):
        m = self._memory
        if m.get("numlock") is not True or type(m.get("is_idled")) is not bool:
            raise ValueError("auxiliary writes require enabled mode and known runtime idle state")
        levels = m.get("backlight_levels")
        if not isinstance(levels, (list, tuple)) or type(levels) not in (list, tuple) or len(levels) > 256:
            raise ValueError("backlight_levels must be a bounded explicit list/tuple")
        for value in levels:
            self._validate_auxiliary_byte(value)
        if name != "idle_numpad":
            index = m.get("brightness")
            if name == "cancel_idle_numpad" and not levels:
                # Preserve prep's PRE-I/O 0x01 selection for hardware without a
                # level table. Missing/None/exact ints safely fail that lookup;
                # reject objects/subclasses before Python can invoke __index__.
                if index is not None and type(index) is not int:
                    raise ValueError("empty-table wake requires an absent/None or exact integer index")
            elif type(index) is not int or not 0 <= index < len(levels):
                raise ValueError("brightness must be a valid explicit runtime index")
        else:
            # Idle must not create a wake prerequisite while a release is still
            # owed. None includes both pending frames and lost contact knowledge;
            # only the gate's authoritative all-up count permits this write.
            if self.contacts.active_contacts != 0 or self.ledger.owned_keys:
                raise ValueError("idle requires authoritative all-up contacts and an empty owned-key ledger")
            percent = m.get("idle_brightness")
            if (not isinstance(percent, (int, float)) or type(percent) not in (int, float)
                    or not 0 <= percent <= 100 or not math.isfinite(percent)):
                raise ValueError("idle_brightness must be a finite percentage in 0..100")
        if name == "increase_brightness" and m["is_idled"]:
            raise ValueError("wake before changing runtime brightness")

    def _run_auxiliary(self, name):
        # No backlog behind hardware/input/commands. Listener calls are reentrant
        # on the SAME RLock, while independent callers get a harmless busy refusal.
        try:
            self._check_producer_admission()
        except SliceRefused as error:
            raise _AuxiliaryRefused(str(error)) from error
        if not self._lock.acquire(blocking=False):
            raise _AuxiliaryRefused("selected source mutation is busy")
        try:
            try:
                self._check_mutation()
            except SliceRefused as error:
                raise _AuxiliaryRefused(str(error)) from error
            if self._command_active or self.dispatcher.query().busy:
                raise _AuxiliaryRefused("command is reserved/running; auxiliary request discarded")
            self._auxiliary_active, self._auxiliary_attempted = True, False
            try:
                self._validate_auxiliary_parameters(name)
                result = self._memory[f"_{name}_transport"]()
                if name == "increase_brightness":
                    if type(result) is not int or not 0 <= result < len(self._memory["backlight_levels"]):
                        raise RuntimeError("auxiliary brightness selection did not acknowledge its index")
                    self._memory["brightness"] = result
                else:
                    if result is not None:
                        raise RuntimeError("auxiliary transport did not acknowledge completion")
                    self._memory["is_idled"] = name == "idle_numpad"
                self._advance_runtime()
                # These are solely runtime commits AFTER acknowledged transport.
                # No config persistence/reload writer has been adopted or invoked.
            except BaseException as error:
                if self._auxiliary_attempted:
                    self._faulted = True
                    self.contacts.invalidate()
                    self._baseline = None
                    raise
                if isinstance(error, (SliceRefused, ValueError, TypeError, LookupError, NameError)):
                    raise _AuxiliaryRefused(f"auxiliary refused before transport: {error}") from error
                raise
            finally:
                self._auxiliary_active = self._auxiliary_attempted = False
        finally:
            self._lock.release()

    def auxiliary_send(self, value):
        """One concrete source-derived send, with an explicit mutation boundary.

        Called only by the selected transport definitions under _run_auxiliary.
        Errors after attempting transport are terminal, never fallback candidates.
        """
        if not self._owns_lock() or not self._auxiliary_active or self._auxiliary_attempted:
            raise SliceRefused("auxiliary send requires one active serialized operation")
        self._check_producer_admission()
        self._validate_auxiliary_byte(value)
        self._auxiliary_attempted = True
        result = self._memory["_send_transport"](value)
        if result is not None:
            raise RuntimeError("source transport did not acknowledge completion")

    def increase_brightness(self):
        """Cycle the pinned brightness policy; commit its index after one write."""
        return self._run_auxiliary("increase_brightness")

    def cancel_idle_numpad(self):
        """Restore a table level or preselect 0x01 for an empty table, then publish awake."""
        return self._run_auxiliary("cancel_idle_numpad")

    def idle_numpad(self):
        """Idle only at authoritative all-up with no owned keys; commit after acknowledgment."""
        return self._run_auxiliary("idle_numpad")

    def _prune_slot_keys(self):
        # Explicit ledger recovery may acknowledge releases while this source
        # lifetime remains closed/faulted. Never retire an unacknowledged key.
        owned = self.ledger.owned_keys
        for keys in self._slot_keys:
            keys.intersection_update(owned)

    @property
    def slot_owned_keys(self):
        """Snapshot potential ownership by actual selected emission slot.

        Reflects acknowledged owner-only ledger recovery too. This is not inferred
        from current layout assignments, legacy coordinates or physical input.
        """
        with self._lock:
            owned = self.ledger.owned_keys
            return tuple(frozenset(keys & owned) for keys in self._slot_keys)

    def _slot(self, slot):
        if (type(slot) is not int or not 0 <= slot < self.selection.slot_count
                or slot >= len(self._memory["abs_mt_slot_numpad_key"])):
            raise SliceRefused("actual selected emission/reset slot is invalid")
        return slot

    def send_events(self, events, slot):
        """Selected udev.send_events replacement, preserving original event order.

        Detach/validate the bounded batch before ledger admission. MSC_SCAN is
        permitted metadata, not ownership; only mapped selected EV_KEY is emitted.
        slot is captured from abs_mt_slot_value at the actual source send site.
        Both ledgers retain every possible press on partial writes. Ambiguous
        shared key ownership across slots is refused before any emission; this
        slice does not claim a reference-counted shared-key multitouch policy.
        """
        with self.mutation(require_contacts=True):
            slot = self._slot(slot)
            if self._memory.get("numlock") is not True:
                raise SliceRefused("numeric emission requires enabled bookkeeping")
            if type(events) not in (list, tuple) or not 1 <= len(events) <= 4096:
                raise SliceRefused("bounded concrete input batch required")
            if self._pending is not None:
                raise SliceRefused("reentrant selected send")
            changes, detached = [], []
            for e in events:
                event_type, code, value = _normalized(e)
                if event_type == 1:
                    if code not in self._codes or code in self.selection.numlock_codes:
                        raise SliceRefused("unmapped/NumLock key emission refused")
                    changes.append(KeyChange(code, value))
                    event_code = self._codes[code]
                elif (event_type, code, value) == (0, 0, 0):
                    event_code = self._syn
                elif (event_type, code) == (4, 4) and 0 <= value <= 767:
                    event_code = e.code  # Selected source MSC_SCAN, not a key.
                else:
                    raise SliceRefused("only selected EV_KEY, MSC_SCAN and SYN_REPORT allowed")
                detached.append(self._input_event(event_code, value))
            if len(changes) > MAX_BATCH_CHANGES or _normalized(detached[-1]) != (0, 0, 0):
                raise SliceRefused("bounded key batch must finish with SYN_REPORT")
            self._prune_slot_keys()
            down = set(self._slot_keys[slot])
            potential = set(down)
            others = set().union(*(keys for index, keys in enumerate(self._slot_keys) if index != slot))
            for change in changes:
                if change.code in others:
                    # No reference-counted/shared-key multitouch policy has been
                    # adopted. Refuse BEFORE I/O, including foreign slot keyups.
                    raise OwnedKeysError("ambiguous cross-slot key ownership is unsupported")
                if change.value == 1:
                    down.add(change.code)
                    potential.add(change.code)
                elif change.code not in down:
                    raise OwnedKeysError("release/repeat requires ownership in the emitting slot")
                elif change.value == 0:
                    down.remove(change.code)
            self._advance_runtime(activity=True)
            # Publish every possible press BEFORE the sink can write. Keep this
            # conservative set on partial send/flush failure, just like the ledger.
            self._slot_keys[slot] = potential
            self._pending = tuple(detached)
            try:
                self.ledger.emit(tuple(changes))
                self._slot_keys[slot] = down
            finally:
                self._pending = None

    @staticmethod
    def _layout_identity(value):
        if value is None or type(value) is str:
            return value
        if type(value) in (list, tuple):
            return tuple(ControlledDriver._layout_identity(item) for item in value)
        event_type, code = value.type.value, value.value
        if type(event_type) is not int or type(code) is not int or event_type != 1:
            raise SliceRefused("unsupported selected key assignment")
        return event_type, code

    def assign_slot_key(self, value, slot):
        """Release only the slot ownership actually forgotten, then assign once.

        Same mapped key/chord reassignment on finger-up preserves its ownership for
        the original unpressed_numpad_key call. Emission accounting, not the layout
        label, determines which key codes must be released for real replacement.
        """
        with self.mutation():
            slot = self._slot(slot)
            fields = self._memory["abs_mt_slot_numpad_key"]
            if value is None or self._layout_identity(fields[slot]) != self._layout_identity(value):
                self._prune_slot_keys()
                keys = frozenset(self._slot_keys[slot])
                if keys:
                    self.ledger.release_keys(keys)
                    self._slot_keys[slot].clear()
            fields[slot] = value

    def release_all_slots(self):
        """Acknowledge ALL owned releases before any reset-all bookkeeping changes."""
        with self.mutation():
            if self.ledger.owned_keys:
                self.ledger.release_owned_keys()
            self._prune_slot_keys()

    def assign_all_slot_keys(self, value):
        """Implement only the reviewed full slice reset, after complete release."""
        with self.mutation():
            if value is not None:
                raise SliceRefused("only a full selected-slot clear is reviewed")
            self.release_all_slots()
            self._memory["abs_mt_slot_numpad_key"][:] = value

    def capture_intent(self, enabled):
        """Capture desired state/generation now; legacy gesture calls never toggle."""
        with self.mutation():
            snapshot = self.dispatcher.query()
            if snapshot.busy:
                return False
            return self.contacts.arm(enabled, self.dispatcher.instance, snapshot.generation)

    def _feed(self, normalized):
        intent = self.contacts.feed(*normalized, instance=self.dispatcher.instance,
            owned_keys_down=len(self.ledger.owned_keys),
            conflicting_keys_down=self._memory.get("_controlled_conflicting_keys_down"))
        committed = self.contacts.active_contacts
        if self.contacts.requires_resynchronization:
            # Semantic loss can occur on ABS_MT_SLOT/TRACKING_ID, not just SYN.
            # Never run even one more legacy body using the old baseline.
            self._baseline = None
        elif normalized[0] == EV_SYN:
            self._baseline = committed
        self._dirty = normalized[0] != EV_SYN
        return intent

    @contextmanager
    def _route_input(self, event):
        self._check_producer_admission()
        with self._lock:
            self._check_producer_admission()
            if self._drawing is not None and self._drawing._consume_locked(event):
                yield None
                return
            with self.mutation():
                yield _normalized(event)

    @contextmanager
    def event(self, event):
        """Lock ONE event; finalize SYN even on continue; submit after unlocking."""
        intent = None
        with self._route_input(event) as normalized:
            if normalized is None:
                yield False
                return
            self._advance_runtime(activity=normalized[0] in (1, 3, 4))
            report = normalized == (EV_SYN, SYN_REPORT, 0)
            if not report:
                self._feed(normalized)
            if normalized[0] == EV_SYN and normalized[1] == SYN_DROPPED:
                self._baseline = None
            try:
                # Lost data is never passed to legacy recognition or bookkeeping.
                yield self._baseline is not None
            finally:
                if report:
                    intent = self._feed(normalized)
        if intent is not None:
            self.submit(intent.enabled, intent.instance, intent.generation, self._discard_result)

    @staticmethod
    def _discard_result(result):
        # Busy/stale/refused intent is consumed, never recomputed or retried.
        return None

    def stream(self, events):
        """Iterate OUTSIDE RLock; any termination/loss needs owner resynchronization."""
        self._check_producer_admission()
        try:
            for event in events:
                self._check_producer_admission()
                yield event
        finally:
            if not self._producer_closing.is_set():
                with self._lock:
                    if not self._producer_closing.is_set():
                        if self._drawing is not None:
                            self._drawing.suppression_lost()
                        self.contacts.invalidate()
                        self._baseline = None
                        self._dirty = False

    def recover_contacts_after_stream_loss(self, drain, provider, *, timeout=1.0):
        """Require owner-confirmed lost-stream drain before contact resync."""
        self._check_producer_admission()
        if not callable(drain) or not callable(provider):
            raise TypeError("callable stream drain and type-B snapshot provider required")
        drained = drain(timeout=timeout)
        if drained is not True:
            raise SliceRefused("lost input stream was not completely drained")
        return self.recover_contacts(provider, timeout=timeout)

    def recover_contacts(self, provider, *, timeout=1.0):
        """Acquire a coherent selected-device snapshot outside the mutation lock."""
        self._check_producer_admission()
        if not callable(provider):
            raise TypeError("callable type-B contact snapshot provider required")
        snapshot = provider(timeout=timeout)
        if (type(snapshot) is not TypeBContactSnapshot
                or (snapshot.instance, snapshot.lifetime, snapshot.device)
                != (self.dispatcher.instance, self.selection.lifetime,
                    self.selection.touchpad_device)
                or len(snapshot.tracking_ids) != self.selection.slot_count
                or (snapshot.touch is None) == self.selection.reports_touch):
            raise SliceRefused("contact snapshot does not match selected driver lifetime/capabilities")
        with self._lock:
            self._check_mutation()
            self._baseline = None
            self.contacts.resynchronize(
                snapshot.tracking_ids, current_slot=snapshot.current_slot,
                touch=snapshot.touch,
            )
            self._baseline = self.contacts.active_contacts
            self._dirty = False
            self._advance_runtime()
        return snapshot

    def resynchronize(self, tracking_ids, *, current_slot, touch=None):
        """Consume actual coherent owner ioctl metadata; no guessed slot/zero IDs.

        Acquisition/drain/coherence is deliberately not implemented by this slice.
        After SYN_DROPPED, discard the lost stream through its recovery boundary
        BEFORE passing that snapshot here. Ordinary events cannot recover it.
        """
        self._check_producer_admission()
        with self._lock:
            self._check_mutation()
            self._baseline = None
            self.contacts.resynchronize(tracking_ids, current_slot=current_slot, touch=touch)
            self._baseline = self.contacts.active_contacts
            self._dirty = False
            self._advance_runtime()

    def replace_keymap(self, uinput, key_codes):
        """Rebind selected input only after closed/empty old ledger and no command.

        Does not close/destroy the old resource, quiesce unadopted producers, change
        device selection or claim readiness. Owner must separately quiesce/join
        all producers outside the RLock. New device lifetimes need a NEW runtime.
        """
        self._check_producer_admission()
        with self._lock:
            self._check_producer_admission()
            if (self._legacy_blocked or self._closing or self._faulted or self._command_active
                    or self.dispatcher.query().busy or self.adapter.uncertain or self.ledger.faulted
                    or self.contacts.active_contacts != 0 or not self._identity_valid()):
                raise SliceRefused("input replacement conflicts with lifecycle/command")
            try:
                self.ledger.check_retirement()
            except OwnedKeysError as error:
                raise SliceRefused(str(error)) from error
            codes = self._validate_codes(key_codes)
            if not callable(getattr(uinput, "send_events", None)):
                raise TypeError("synchronous uinput required")
            self._uinput, self._codes = uinput, codes
            self._memory["udev"] = uinput
            self.ledger = OwnedKeyLedger(_UinputSink(self), mutation_lock=self._lock)
            self._slot_keys = [set() for _ in range(self.selection.slot_count)]
            self._advance_runtime()
            self.contacts.invalidate()
            self._baseline = None

    def refuse_path(self, name):
        """Stop rather than execute an unadopted legacy side-effect branch."""
        raise SliceRefused(f"unadopted source path: {name}")

    def _finalize_close(self, *, layout_closed):
        # Never turn a bounded dispatcher wait into an unbounded hardware-lock
        # wait. The Event already refuses new producers while a holder progresses.
        if not self._lock.acquire(blocking=False):
            return False
        try:
            self._closing = True
            if self._drawing is not None:
                self._drawing.suppression_lost()
            self._baseline = None
            if layout_closed:
                self._layout_runtime = None
                self._layout_snapshot = None
            self._layout_retired.set()
            failure = None
            for gate in (self.adapter.close, self.contacts.close_admission, self.ledger.close_admission):
                try:
                    gate()
                except BaseException as error:  # noqa: BLE001 -- Still attempt every closing gate.
                    if failure is None:
                        failure = error
            if failure is not None:
                raise failure
            return True
        finally:
            self._lock.release()

    def close(self, timeout=0.0):
        """Immediately stop producers; bound worker wait; finalize without waiting.

        The thread-safe producer Event is checked before and after each selected
        producer lock acquisition. It does NOT abort accepted transition hooks or
        cancel in-flight I/O. timeout bounds only the dispatcher wait;
        internal gates are then attempted with NONBLOCKING lock acquisition.
        A bound observation producer is stopped with zero additional wait; its
        pending reader/consumer also makes this return False. False
        means worker/producer completion and/or gate finalization is pending; repeat
        close after progress. The selected layout observer is closed only after all
        bounded producer/dispatcher waits report quiescence; a timeout preserves it.
        No extra waiter thread, input/uinput release or tapping cleanup is performed.
        Explicit ledger release-only recovery remains
        available after quiescence, including after interrupted/partial closure.
        """
        if self._owns_lock():
            raise SliceRefused("close/join must occur outside driver mutation lock")
        self._producer_closing.set()
        self._layout_retired.set()
        layout_runtime = self._layout_runtime
        primary = None
        finalized = False
        observations_stopped = True
        lifetime_stopped = True
        stopped = False
        layout_closed = layout_runtime is None
        try:
            if self._lifetime_monitor is not None:
                lifetime_stopped = self._lifetime_monitor.stop(0)
            if self._observation_owner is not None:
                producer = self._observation_owner.producer
                observations_stopped = producer is None or producer.stop(0)
        except BaseException as error:  # noqa: BLE001 -- Continue bounded shutdown attempts.
            if primary is None:
                primary = error
        try:
            stopped = self.dispatcher.close(timeout)
        except BaseException as error:  # noqa: BLE001 -- Finalize all remaining gates.
            if primary is None:
                primary = error
        if primary is None and stopped and observations_stopped and lifetime_stopped:
            try:
                if layout_runtime is not None:
                    layout_runtime.close()
                layout_closed = True
            except BaseException as error:  # noqa: BLE001 -- Preserve resources on failed close.
                primary = error
        try:
            finalized = self._finalize_close(layout_closed=layout_closed)
        except BaseException as error:  # noqa: BLE001 -- Finalize despite interrupts.
            if primary is None:
                primary = error
            else:
                try:
                    primary.add_note("Internal close gate finalization also failed; retry close")
                except BaseException:  # noqa: BLE001, S110 -- Never mask the primary interruption.
                    pass
        if primary is not None:
            raise primary
        return stopped and finalized and observations_stopped and lifetime_stopped
