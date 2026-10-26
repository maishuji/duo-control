"""D-Bus adapter contract tests without GI, a bus, or hardware."""

import unittest

import test_numberpad_endpoint as endpoint_fixtures

from integrations.numberpad.bus_endpoint import (
    ERROR_UNAVAILABLE,
    INTERFACE,
    OBJECT,
    SERVICE,
    SNAPSHOT_SIGNATURE,
    XML,
    NumberPadBusAdapter,
)
from integrations.numberpad.controlled_driver import SliceRefused


class FakeVariant:
    def __init__(self, signature, value):
        self.signature, self.value = signature, value


class FakeGio:
    class DBusNodeInfo:
        def __init__(self, xml):
            self.interfaces = (xml,)

        @staticmethod
        def new_for_xml(xml):
            return FakeGio.DBusNodeInfo(xml)


class FakeGLib:
    Variant = FakeVariant


class FakeConnection:
    def register_object(self, path, interface, callback, user_data, vtable):
        self.registration = (path, interface, callback)
        return 17


class FakeInvocation:
    def __init__(self):
        self.reply = None
        self.error = None

    def return_value(self, value):
        self.reply = value

    def return_dbus_error(self, name, message):
        self.error = (name, message)


class NumberPadBusAdapterTests(endpoint_fixtures.NumberPadEndpointTests):
    def test_schema_is_fixed_and_registration_is_caller_owned(self):
        bootstrap, _ = self.start()
        adapter = NumberPadBusAdapter(
            bootstrap.endpoint, gio=FakeGio, glib=FakeGLib,
            authorize_sender=lambda sender: sender == "sender")
        connection = FakeConnection()
        self.assertEqual(adapter.register(connection), 17)
        path, _, callback = connection.registration
        self.assertEqual(path, OBJECT)
        self.assertIn(INTERFACE, XML)
        self.assertIn("GetSnapshot", XML)
        self.assertIn("SetEnabled", XML)
        invocation = FakeInvocation()
        callback(connection, "sender", OBJECT, INTERFACE, "GetSnapshot", None, invocation)
        self.assertEqual(invocation.reply.signature, "((" + SNAPSHOT_SIGNATURE + "))")
        self.assertEqual(invocation.reply.value[0][0], 1)
        bootstrap.lifecycle.begin_retirement()

    def test_retired_endpoint_is_not_exposed_and_requests_are_unavailable(self):
        bootstrap, _ = self.start()
        bootstrap.lifecycle.begin_retirement()
        with self.assertRaisesRegex(SliceRefused, "unadmitted|unavailable"):
            NumberPadBusAdapter(
                bootstrap.endpoint, gio=FakeGio, glib=FakeGLib,
                authorize_sender=lambda sender: True)
        self.assertEqual(SERVICE, "io.github.duo_control.NumberPad")
        self.assertEqual(ERROR_UNAVAILABLE.endswith("Unavailable"), True)

    def test_unauthorized_sender_is_rejected_before_endpoint_dispatch(self):
        bootstrap, _ = self.start()
        adapter = NumberPadBusAdapter(
            bootstrap.endpoint, gio=FakeGio, glib=FakeGLib,
            authorize_sender=lambda sender: sender == "allowed")
        connection = FakeConnection()
        adapter.register(connection)
        invocation = FakeInvocation()
        connection.registration[2](
            connection, "denied", OBJECT, INTERFACE, "GetSnapshot", None, invocation)
        self.assertEqual(invocation.error[0], "org.freedesktop.DBus.Error.AccessDenied")
        self.assertIsNone(invocation.reply)
        bootstrap.lifecycle.begin_retirement()


if __name__ == "__main__":
    unittest.main()
