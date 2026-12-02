#!/usr/bin/env python3
"""Private-bus smoke for the actual owner-bound D-Bus adapter."""

import importlib.util
import os
from pathlib import Path
import sys
from threading import Event, Thread


MARKER = "DUO_NUMBERPAD_CONTROL_OUTER_BUS"


def require_private():
    address = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    if MARKER not in os.environ or not address or address == os.environ[MARKER]:
        raise RuntimeError("fixture requires a fresh private session bus")
    return address


def main():
    if importlib.util.find_spec("gi") is None:
        print("UNAVAILABLE: Python GI required", file=sys.stderr)
        return 77
    address = require_private()
    import gi
    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib

    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    sys.path.insert(0, str(root / "tests"))
    from integrations.numberpad.bus_endpoint import (
        INTERFACE, OBJECT, SERVICE, NumberPadBusAdapter,
    )
    from test_numberpad_endpoint import NumberPadEndpointTests

    case = NumberPadEndpointTests()
    case.setUp()
    bootstrap, _driver = case.start()
    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    service = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
    client = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
    unique = client.get_unique_name()
    context = GLib.MainContext.new()
    loop = GLib.MainLoop.new(context, False)
    ready = Event()
    errors = []
    registration = None

    def serve():
        nonlocal registration
        context.push_thread_default()
        try:
            adapter = NumberPadBusAdapter(
                bootstrap.endpoint, gio=Gio, glib=GLib,
                authorize_sender=lambda sender: sender == unique,
            )
            registration = adapter.register(service)
            ready.set()
            loop.run()
        except BaseException as error:
            errors.append(error)
            ready.set()
        finally:
            context.pop_thread_default()

    thread = Thread(target=serve, daemon=True)
    try:
        owner = service.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus",
            "org.freedesktop.DBus", "RequestName",
            GLib.Variant("(su)", (SERVICE, 4)),
            GLib.VariantType.new("(u)"), Gio.DBusCallFlags.NONE, 2000, None,
        ).unpack()[0]
        assert owner == 1
        thread.start()
        assert ready.wait(3) and not errors, errors
        snapshot = client.call_sync(
            SERVICE, OBJECT, INTERFACE, "GetSnapshot", None,
            GLib.VariantType.new("((ussbts))"), Gio.DBusCallFlags.NO_AUTO_START,
            2000, None,
        ).unpack()[0]
        assert snapshot[0] == 1 and snapshot[2] == "Disabled"
        result = client.call_sync(
            SERVICE, OBJECT, INTERFACE, "SetEnabled",
            GLib.Variant("(bst)", (False, snapshot[1], snapshot[4])),
            GLib.VariantType.new("(ss(ussbts))"), Gio.DBusCallFlags.NO_AUTO_START,
            2000, None,
        ).unpack()
        assert result[0] == "unchanged", result
        stale = client.call_sync(
            SERVICE, OBJECT, INTERFACE, "SetEnabled",
            GLib.Variant("(bst)", (False, "stale-instance", snapshot[4])),
            GLib.VariantType.new("(ss(ussbts))"), Gio.DBusCallFlags.NO_AUTO_START,
            2000, None,
        ).unpack()
        assert stale[0] == "conflict", stale
        print("PASS: actual owner-bound adapter, peer authorization, no-autostart status and stale request")
        return 0
    finally:
        loop.quit()
        if thread.ident is not None:
            thread.join(3)
        if registration is not None:
            service.unregister_object(registration)
        client.close_sync(None)
        service.close_sync(None)
        bootstrap.lifecycle.begin_retirement()
        case.doCleanups()


if __name__ == "__main__":
    raise SystemExit(main())
