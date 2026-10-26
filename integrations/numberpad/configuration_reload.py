# SPDX-License-Identifier: GPL-2.0-only
"""Explicit configuration reload ownership for one selected runtime."""

from .configuration import read_configuration
from .controlled_driver import ControlledDriver, SliceRefused
from .lifecycle import LifecycleStatus, SelectedLifecycleOwner


class ConfigurationReloadOwner:
    """Read and apply preferences only for one active selected runtime.

    This owner deliberately exposes no watcher, persistence, or save operation.
    File changes are caller-triggered and are applied by the selected driver only
    after the runtime identity and lifecycle are checked again after the read.
    """

    def __init__(self, driver: ControlledDriver, lifecycle: SelectedLifecycleOwner):
        if type(driver) is not ControlledDriver:
            raise TypeError("exact ControlledDriver required")
        if type(lifecycle) is not SelectedLifecycleOwner:
            raise TypeError("exact SelectedLifecycleOwner required")
        if lifecycle._driver is not driver:
            raise TypeError("reload owner and lifecycle must share the driver")
        self._driver = driver
        self._lifecycle = lifecycle
        self._admitted = False
        self._binding = None

    @property
    def admitted(self) -> bool:
        """Whether bootstrap has admitted this owner for explicit reloads."""
        return self._admitted and self._lifecycle.result.status is LifecycleStatus.ACTIVE

    @property
    def binding(self):
        """Return the admitted runtime instance/lifetime, or ``None``."""
        return self._binding

    def admit(self):
        """Admit reloads after the complete selected bootstrap succeeds."""
        if self._admitted or self._lifecycle.result.status is not LifecycleStatus.ACTIVE:
            raise SliceRefused("configuration reload owner is not admissible")
        self._binding = (self._driver.dispatcher.instance, self._driver.selection.lifetime)
        self._admitted = True

    def reload(self, path, *, model_backlight_levels=()):
        """Read and apply one explicit file, refusing stale or retired runtimes."""
        if not self.admitted:
            raise SliceRefused("configuration reload owner is not active")
        binding = self._binding
        revision = self._driver.configuration_revision
        snapshot = read_configuration(path, model_backlight_levels=model_backlight_levels)
        if (not self.admitted or self._binding != binding
                or (self._driver.dispatcher.instance, self._driver.selection.lifetime) != binding):
            raise SliceRefused("configuration reload crossed a retired runtime")
        return self._driver.apply_configuration(snapshot, expected_revision=revision)
