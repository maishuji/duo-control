# SPDX-License-Identifier: GPL-2.0-only
"""Ordered retirement owner for one selected NumberPad runtime lifetime."""

from dataclasses import dataclass
from enum import Enum
from threading import Lock

from .controlled_driver import ControlledDriver
from .owned_keys import OwnedKeysError


class LifecycleStatus(Enum):
    """Observable selected-runtime retirement phase."""

    ACTIVE = "active"
    QUIESCING = "quiescing"
    KEYS_UNRESOLVED = "keys-unresolved"
    FAILED = "failed"
    COMPLETE = "complete"


@dataclass(frozen=True, slots=True)
class LifecycleResult:
    """Detached retirement progress; errors are diagnostic text, not exceptions."""

    status: LifecycleStatus
    error: str | None = None

    @property
    def complete(self) -> bool:
        return self.status is LifecycleStatus.COMPLETE


class SelectedLifecycleOwner:
    """Stop admission, quiesce, release owned keys, then retire uinput.

    A failed owned-key release is never retried by ``shutdown``. The caller must
    explicitly invoke ``recover_owned_keys`` while the still-live uinput resource
    remains retained. Hotplug callbacks call only ``begin_retirement``; bounded
    shutdown progress belongs to an owner thread outside the monitor callback.
    """

    def __init__(self, driver: ControlledDriver, *, retire_input):
        if type(driver) is not ControlledDriver:
            raise TypeError("exact ControlledDriver lifetime required")
        if not callable(retire_input):
            raise TypeError("explicit input-resource retirement callback required")
        self._driver = driver
        self._retire_input = retire_input
        self._lock = Lock()
        self._status = LifecycleStatus.ACTIVE
        self._error = None
        self._release_attempted = False

    @property
    def result(self) -> LifecycleResult:
        with self._lock:
            return LifecycleResult(self._status, self._error)

    def begin_retirement(self) -> bool:
        """Permanently stop producer admission without waiting or resource teardown."""
        with self._lock:
            if self._status is not LifecycleStatus.ACTIVE:
                return False
            self._driver.retire_observations()
            self._status = LifecycleStatus.QUIESCING
            return True

    def shutdown(self, *, timeout=0.0) -> LifecycleResult:
        """Advance bounded retirement without automatic release recovery."""
        with self._lock:
            if self._status is LifecycleStatus.COMPLETE:
                return LifecycleResult(self._status)
            if self._status is LifecycleStatus.FAILED:
                return LifecycleResult(self._status, self._error)
            if self._status is LifecycleStatus.ACTIVE:
                self._driver.retire_observations()
                self._status = LifecycleStatus.QUIESCING
            if self._status is LifecycleStatus.KEYS_UNRESOLVED:
                return LifecycleResult(self._status, self._error)
            if not self._driver.close(timeout):
                return LifecycleResult(self._status)

            if self._driver.ledger.owned_keys:
                if self._release_attempted:
                    self._status = LifecycleStatus.KEYS_UNRESOLVED
                    return LifecycleResult(self._status, self._error)
                self._release_attempted = True
                try:
                    self._driver.ledger.release_owned_keys()
                except Exception as error:  # noqa: BLE001 -- Retain resource for explicit recovery.
                    self._status = LifecycleStatus.KEYS_UNRESOLVED
                    self._error = self._detail(error)
                    return LifecycleResult(self._status, self._error)
            try:
                self._driver.ledger.check_retirement()
                acknowledged = self._retire_input(self._driver._uinput)
                if acknowledged is not None:
                    raise OwnedKeysError("input retirement callback must return exactly None")
            except Exception as error:  # noqa: BLE001 -- External retirement failures are terminal.
                self._status = LifecycleStatus.FAILED
                self._error = self._detail(error)
                return LifecycleResult(self._status, self._error)
            self._status = LifecycleStatus.COMPLETE
            self._error = None
            return LifecycleResult(self._status)

    def recover_owned_keys(self) -> bool:
        """Explicitly retry unresolved keyups while retaining the input resource."""
        with self._lock:
            if self._status is not LifecycleStatus.KEYS_UNRESOLVED:
                return False
            try:
                self._driver.ledger.release_owned_keys()
            except Exception as error:  # noqa: BLE001 -- Preserve diagnostic and retained resource.
                self._error = self._detail(error)
                return False
            self._status = LifecycleStatus.QUIESCING
            self._error = None
            return True

    @staticmethod
    def _detail(error: Exception) -> str:
        try:
            text = str(error)
        except Exception:  # noqa: BLE001 -- Error formatting must not hide lifecycle state.
            text = ""
        return text if text else type(error).__name__
