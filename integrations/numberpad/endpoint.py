# SPDX-License-Identifier: GPL-2.0-only
"""Typed control endpoint bound to one selected NumberPad runtime."""

from collections.abc import Callable
from dataclasses import dataclass

from .controlled_driver import ControlledDriver, SliceRefused
from .controller import Result, Snapshot
from .lifecycle import LifecycleStatus, SelectedLifecycleOwner


@dataclass(frozen=True, slots=True)
class EndpointSnapshot:
    """Versioned remote snapshot; state is driver bookkeeping, not hardware readback."""

    version: int
    instance: str
    state: str
    busy: bool
    generation: int
    error: str


class NumberPadEndpoint:
    """Expose only status and explicit desired-state requests for one owner."""

    VERSION = 1

    def __init__(self, driver: ControlledDriver, lifecycle: SelectedLifecycleOwner):
        if type(driver) is not ControlledDriver:
            raise TypeError("exact ControlledDriver required")
        if type(lifecycle) is not SelectedLifecycleOwner or lifecycle._driver is not driver:
            raise TypeError("endpoint must use the selected driver's lifecycle")
        self._driver = driver
        self._lifecycle = lifecycle
        self._admitted = False

    @property
    def admitted(self) -> bool:
        """Return whether the completed bootstrap currently admits this endpoint."""
        return self._admitted and self._lifecycle.result.status is LifecycleStatus.ACTIVE

    def admit(self):
        """Admit endpoint calls only after the bootstrap has completed."""
        if self._admitted or self._lifecycle.result.status is not LifecycleStatus.ACTIVE:
            raise SliceRefused("NumberPad endpoint is not admissible")
        self._admitted = True

    def snapshot(self) -> EndpointSnapshot:
        """Return a detached snapshot, refusing absent or retired owners."""
        self._require_admitted()
        value = self._driver.dispatcher.query()
        return self._snapshot(value)

    def set_enabled(
        self,
        enabled: bool,
        instance: str,
        generation: int,
        callback: Callable[[Result], None],
    ) -> Result | None:
        """Submit one typed desired-state request through the sole dispatcher."""
        self._require_admitted()
        return self._driver.dispatcher.submit(enabled, instance, generation, callback)

    def _require_admitted(self):
        if not self.admitted:
            raise SliceRefused("NumberPad endpoint is unavailable")

    def _snapshot(self, value: Snapshot) -> EndpointSnapshot:
        return EndpointSnapshot(
            self.VERSION,
            self._driver.dispatcher.instance,
            value.state.value,
            value.busy,
            value.generation,
            value.error or "",
        )
