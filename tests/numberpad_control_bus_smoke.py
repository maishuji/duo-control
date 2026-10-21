#!/usr/bin/env python3
"""Optional draft NumberPad wire-contract test, ONLY on an owned private bus.

There is no production service, concrete backend, GUI integration or hardware
I/O. The fixture exports a test-only name and uses the in-memory unit-test
backend. Run from the repository root with Python GI and dbus-run-session.
"""

import argparse
import importlib.util
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from threading import Event, Thread
import uuid

import gui_numberpad_smoke as supervisor


MARKER = "DUO_NUMBERPAD_CONTROL_OUTER_BUS"
NAME = "io.github.duo_control.NumberPadContractTest"
INTERFACE = "io.github.duo_control.NumberPad1"
OBJECT = "/io/github/duo_control/NumberPad"
SNAPSHOT = "(ussbts)"  # version, instance, driver state, busy, generation, error
XML = f"""<node><interface name="{INTERFACE}">
  <method name="GetSnapshot"><arg type="{SNAPSHOT}" direction="out"/></method>
  <method name="SetEnabled">
    <arg type="b" direction="in"/><arg type="s" direction="in"/>
    <arg type="t" direction="in"/>
    <arg type="s" direction="out"/><arg type="s" direction="out"/>
    <arg type="{SNAPSHOT}" direction="out"/>
  </method>
</interface></node>"""


def require_private():
    """Reject direct fixture invocation against an inherited desktop bus."""
    address = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    if MARKER not in os.environ or not address or address == os.environ[MARKER]:
        raise RuntimeError("fixture requires the supervisor's fresh private session bus")
    return address


def private_run():
    address = require_private()
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib

    # Import only repository fakes; never import the installed driver.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from integrations.numberpad.controller import Controller, Outcome, Result, State
    from test_numberpad_controller import FakeBackend

    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    service = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
    client = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
    context = GLib.MainContext.new()
    loop = GLib.MainLoop.new(context, False)
    ready = Event()
    entered = Event()
    release = Event()
    backend = FakeBackend()
    controller = Controller(backend)
    instance = uuid.uuid4().hex
    workers = []
    service_errors = []

    def snapshot(value):
        return (1, instance, value.state.value, value.busy, value.generation, value.error or "")

    def response(invocation, result):
        invocation.return_value(GLib.Variant("(ss" + SNAPSHOT + ")", (
            result.outcome.value, result.reason, snapshot(result.snapshot),
        )))

    def request(invocation, enabled, generation):
        try:
            response(invocation, controller.set_enabled(enabled, generation))
        except BaseException as error:
            service_errors.append(type(error).__name__)
            invocation.return_dbus_error(INTERFACE + ".TestFailure", "fixture worker failed")

    def dispatch(connection, sender, path, interface, method, parameters, invocation):
        if method == "GetSnapshot":
            invocation.return_value(GLib.Variant("(" + SNAPSHOT + ")", (snapshot(controller.snapshot()),)))
        elif method == "SetEnabled":
            enabled, expected_instance, generation = parameters.unpack()
            if expected_instance != instance:
                response(invocation, Result(Outcome.CONFLICT, "Driver instance changed; refresh required", controller.snapshot()))
            else:
                # Test-only workers permit queries during a deliberately held I/O
                # call. This fixture is NOT a deployable/rate-limited API adapter.
                worker = Thread(target=request, args=(invocation, enabled, generation), daemon=True)
                workers.append(worker)
                worker.start()
        else:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)

    registration = None

    def serve():
        nonlocal registration
        context.push_thread_default()
        try:
            registration = service.register_object(OBJECT, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], dispatch, None, None)
            ready.set()
            loop.run()
        except BaseException as error:
            service_errors.append(type(error).__name__)
            ready.set()
        finally:
            context.pop_thread_default()

    server_thread = Thread(target=serve, daemon=True)

    def call(method, arguments=None, reply=None):
        return client.call_sync(NAME, OBJECT, INTERFACE, method, arguments,
                                GLib.VariantType.new(reply) if reply else None,
                                Gio.DBusCallFlags.NO_AUTO_START, 2000, None).unpack()

    def get():
        value, = call("GetSnapshot", reply="(" + SNAPSHOT + ")")
        assert value[0] == 1 and value[1] == instance
        return value

    def set_enabled(enabled, observed=None):
        observed = observed if observed is not None else get()
        return call("SetEnabled", GLib.Variant("(bst)", (enabled, observed[1], observed[4])),
                    "(ss" + SNAPSHOT + ")")

    def check(result, outcome, state):
        assert result[0] == outcome and result[1], result
        assert result[2][0:3] == (1, instance, state), result
        assert not result[2][3], result

    try:
        claimed = service.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                                    GLib.Variant("(su)", (NAME, 4)), GLib.VariantType.new("(u)"),
                                    Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
        assert claimed == 1, "test name already owned on private bus"
        server_thread.start()
        assert ready.wait(3) and not service_errors, service_errors
        initial = get()
        assert initial[2:] == ("Unknown", False, 0, "")
        check(set_enabled(True), "refused", "Unknown")
        assert backend.calls == []
        for method, arguments, expected_error in (
            ("SetEnabled", GLib.Variant("(s)", ("not a Boolean request",)), "org.freedesktop.DBus.Error.InvalidArgs"),
            ("Toggle", None, "org.freedesktop.DBus.Error.UnknownMethod"),
        ):
            try:
                call(method, arguments)
                raise AssertionError("invalid method/signature was accepted")
            except GLib.Error as error:
                assert Gio.DBusError.get_remote_error(error) == expected_error, error
        assert backend.calls == []
        print("PASS: invalid signature and blind Toggle are rejected without backend I/O", flush=True)
        controller.reconcile_from_trusted_driver(State.DISABLED, 0)
        before = get()
        check(set_enabled(True, before), "applied-unverified", "Enabled")
        calls = backend.calls.copy()
        check(set_enabled(True), "unchanged", "Enabled")
        check(set_enabled(False, before), "conflict", "Enabled")
        assert backend.calls == calls
        print("PASS: typed snapshot, unknown refusal, activation, no-op and stale generation", flush=True)

        # Simulate controller replacement inside this private fixture. The new
        # object starts at generation zero, but a client of the old instance must
        # be refused even if its generation happens to match.
        previous = get()
        instance = uuid.uuid4().hex
        backend = FakeBackend()
        controller = Controller(backend, State.DISABLED)
        stale_restart = (1, previous[1], "Disabled", False, 0, "")
        check(set_enabled(True, stale_restart), "conflict", "Disabled")
        assert backend.calls == [] and get()[4] == 0
        print("PASS: old instance cannot reuse generation zero after controller replacement", flush=True)

        original_device = backend.set_device_enabled

        def held_device(enabled):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test did not release fake device call")
            original_device(enabled)

        backend.set_device_enabled = held_device
        held_result = []
        held_errors = []

        def held_client():
            try:
                held_result.append(set_enabled(True))
            except BaseException as error:
                held_errors.append(type(error).__name__)

        held_thread = Thread(target=held_client, daemon=True)
        workers.append(held_thread)
        held_thread.start()
        assert entered.wait(1), "fake operation never entered"
        current = get()
        assert current[2:5] == ("Disabled", True, 1), current
        busy = set_enabled(False, current)
        assert busy[0] == "busy" and busy[2][3] is True, busy
        release.set()
        held_thread.join(3)
        assert not held_thread.is_alive() and not held_errors, held_errors
        check(held_result[0], "applied-unverified", "Enabled")
        print("PASS: private-bus queries and busy rejection respond during held backend I/O", flush=True)

        backend.set_device_enabled = original_device
        backend.failures[("device", 2)] = OSError("fake transport failed after mutation")
        check(set_enabled(False), "uncertain", "Unknown")
        uncertain = get()
        assert uncertain[5] and not uncertain[3]
        calls = backend.calls.copy()
        check(set_enabled(False), "refused", "Unknown")
        assert backend.calls == calls
        print("PASS: uncertain result is explicit over D-Bus and is never automatically retried", flush=True)
        assert not service_errors, service_errors
        return 0
    finally:
        release.set()
        for worker in workers:
            worker.join(6)
        loop.quit()
        if server_thread.ident is not None:
            server_thread.join(3)
        if registration is not None:
            service.unregister_object(registration)
        client.close_sync(None)
        service.close_sync(None)


def main():
    if not __debug__:
        raise SystemExit("run without optimization so assertions remain enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.private:
        return private_run()
    if not shutil.which("dbus-run-session") or importlib.util.find_spec("gi") is None:
        print("UNAVAILABLE: existing dbus-run-session and Python GI required", file=sys.stderr)
        return 77
    env = dict(os.environ)
    env[MARKER] = env.get("DBUS_SESSION_BUS_ADDRESS", "")
    child = subprocess.Popen(["dbus-run-session", "--", sys.executable, "-B", str(Path(__file__).resolve()), "--private"],
                             env=env, start_new_session=True)
    def terminated(signum, frame):
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, terminated)
    try:
        return child.wait(timeout=30)
    finally:
        try:
            supervisor.cleanup_group(child)
        finally:
            signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    sys.exit(main())
