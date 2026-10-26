# SPDX-License-Identifier: GPL-2.0-only
"""Disposable composition boundary for the complete selected runtime."""

from time import monotonic

from .bootstrap import SelectedRuntimeBootstrap
from .configuration import DriverConfiguration
from .controlled_driver import SliceRefused
from .layout_runtime import SelectedLayoutRuntime
from .linux_lifetime import LinuxInputLifetimeMonitor


class IsolatedRuntimeCandidate:
    """Run one selected runtime with injected, owned external resources only.

    This boundary is for fake/private-bus acceptance. It never discovers host
    devices, imports the installed driver, starts a service, or authorizes a
    second writer. The caller owns the injected resource factories and cleanup.
    """

    def __init__(self, bootstrap: SelectedRuntimeBootstrap):
        if type(bootstrap) is not SelectedRuntimeBootstrap:
            raise TypeError("exact selected runtime bootstrap required")
        self._bootstrap = bootstrap
        self._producer = None

    @property
    def ready(self) -> bool:
        """Return derived bootstrap readiness for this candidate lifetime."""
        return self._bootstrap.ready

    @property
    def endpoint(self):
        """Return the owner-bound endpoint; calls still require an admitted runtime."""
        return self._bootstrap.endpoint

    @property
    def producer(self):
        """Return the selected producer after startup, or ``None`` before it."""
        return self._producer

    def start(
        self,
        configuration: DriverConfiguration,
        *,
        contact_provider,
        layout_runtime: SelectedLayoutRuntime,
        observation_reader,
        lifetime_monitor: LinuxInputLifetimeMonitor,
        namespace: dict,
        timeout=1.0,
        interval=0.5,
        read_timeout=0.25,
        max_observation_age=1.0,
    ):
        """Start the complete selected candidate once through the real bootstrap."""
        if self._producer is not None:
            raise SliceRefused("isolated candidate cannot be restarted")
        self._producer = self._bootstrap.start(
            configuration,
            contact_provider=contact_provider,
            layout_runtime=layout_runtime,
            observation_reader=observation_reader,
            lifetime_monitor=lifetime_monitor,
            namespace=namespace,
            timeout=timeout,
            interval=interval,
            read_timeout=read_timeout,
            max_observation_age=max_observation_age,
        )
        return self._producer

    def recover_after_stream_loss(self, drain, provider, *, timeout=1.0):
        """Resynchronize only after the owner confirms a complete stream drain."""
        if not self.ready:
            raise SliceRefused("isolated candidate is not ready for stream recovery")
        return self._bootstrap._driver.recover_contacts_after_stream_loss(
            drain, provider, timeout=timeout)

    def retire_from_hotplug(self):
        """Apply the same nonblocking retirement signal used by the lifetime monitor."""
        return self._bootstrap.lifecycle.begin_retirement()

    def shutdown(self, *, timeout=1.0):
        """Stop admission and advance bounded shutdown without unsafe teardown."""
        if self._producer is None:
            return self._bootstrap.lifecycle.result
        self._bootstrap.lifecycle.begin_retirement()
        deadline = monotonic() + timeout
        result = self._bootstrap.lifecycle.shutdown(timeout=max(0.0, timeout))
        while not result.complete and monotonic() < deadline:
            result = self._bootstrap.lifecycle.shutdown(timeout=max(0.0, deadline - monotonic()))
        return result
