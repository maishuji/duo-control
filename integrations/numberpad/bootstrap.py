# SPDX-License-Identifier: GPL-2.0-only
"""Dependency-ordered bootstrap for one selected NumberPad runtime."""

from threading import Lock

from .configuration import DriverConfiguration
from .configuration_reload import ConfigurationReloadOwner
from .controlled_driver import ControlledDriver, SliceRefused
from .endpoint import NumberPadEndpoint
from .layout_runtime import SelectedLayoutRuntime
from .lifecycle import SelectedLifecycleOwner
from .linux_lifetime import LinuxInputLifetimeMonitor


class SelectedRuntimeBootstrap:
    """Compose already-selected resources and publish readiness only at completion."""

    def __init__(self, driver: ControlledDriver, *, retire_input):
        if type(driver) is not ControlledDriver:
            raise TypeError("exact ControlledDriver required")
        self._driver = driver
        self.lifecycle = SelectedLifecycleOwner(driver, retire_input=retire_input)
        self.configuration_reload = ConfigurationReloadOwner(driver, self.lifecycle)
        self.endpoint = NumberPadEndpoint(driver, self.lifecycle)
        self._lock = Lock()
        self._started = self._ready = self._failed = False

    @property
    def ready(self) -> bool:
        return self._ready and not self._failed and self.lifecycle.result.status.value == "active"

    def bind_synthetic_drawing(self):
        """Attach the offline policy once, without changing the public endpoint."""
        from .draw_owner import DrawOwner

        if not self.ready:
            raise SliceRefused('drawing requires completed bootstrap')
        return DrawOwner(self._driver, bootstrap=self)

    def start(self, configuration: DriverConfiguration, *, contact_provider,
              layout_runtime: SelectedLayoutRuntime, observation_reader,
              lifetime_monitor: LinuxInputLifetimeMonitor, namespace: dict,
              timeout=1.0, interval=0.5, read_timeout=0.25,
              max_observation_age=1.0):
        """Start once in dependency order; any failure permanently retires the lifetime."""
        if type(configuration) is not DriverConfiguration:
            raise TypeError("exact DriverConfiguration required")
        if type(layout_runtime) is not SelectedLayoutRuntime:
            raise TypeError("exact SelectedLayoutRuntime required")
        if type(lifetime_monitor) is not LinuxInputLifetimeMonitor:
            raise TypeError("exact selected lifetime monitor required")
        if type(namespace) is not dict:
            raise TypeError("isolated rewritten source namespace required")
        with self._lock:
            if self._started or self._failed:
                raise SliceRefused("selected runtime bootstrap cannot be restarted")
            self._started = True
            try:
                self._driver.apply_configuration(configuration, expected_revision=0)
                snapshot = self._driver.recover_contacts(contact_provider, timeout=timeout)
                if snapshot.tracking_ids != tuple([-1] * self._driver.selection.slot_count):
                    raise SliceRefused("startup requires authoritative all-up contact snapshot")
                self._driver.establish_disabled_startup()
                self._driver.bind_layout_runtime(layout_runtime, timeout=timeout)
                producer = self._driver.bind_observations(
                    observation_reader, interval=interval, read_timeout=read_timeout,
                    max_observation_age=max_observation_age,
                    lifetime_monitor=lifetime_monitor,
                )
                self._driver.install_observation_poller_hook(namespace)
                self._driver._bootstrap_owner = self
                if not self._driver.start_observations():
                    raise SliceRefused("selected observation producer did not start")
                self.configuration_reload.admit()
                self.endpoint.admit()
                self._ready = True
                return producer
            except BaseException:
                self._ready = False
                self._failed = True
                self._driver._bootstrap_owner = None
                self.lifecycle.begin_retirement()
                self.lifecycle.shutdown(timeout=timeout)
                raise
