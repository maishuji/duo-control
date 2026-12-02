# SPDX-License-Identifier: GPL-2.0-only
"""D-Bus adapter for the admitted owner-bound NumberPad endpoint.

The module keeps GI optional: importing it never opens a bus or starts a service.
A caller must provide an already-connected private/session ``Gio.DBusConnection``
and an admitted ``NumberPadEndpoint``.
"""

from .controlled_driver import SliceRefused
from .endpoint import NumberPadEndpoint

SERVICE = "io.github.duo_control.NumberPad"
OBJECT = "/io/github/duo_control/NumberPad"
INTERFACE = "io.github.duo_control.NumberPad1"
SNAPSHOT_SIGNATURE = "ussbts"
RESULT_SIGNATURE = "ss(" + SNAPSHOT_SIGNATURE + ")"
ERROR_UNAVAILABLE = "io.github.duo_control.NumberPad.Error.Unavailable"
ERROR_INVALID_ARGS = "io.github.duo_control.NumberPad.Error.InvalidArgs"
ERROR_ACCESS_DENIED = "org.freedesktop.DBus.Error.AccessDenied"
XML = f"""<node><interface name="{INTERFACE}">
  <method name="GetSnapshot"><arg type="({SNAPSHOT_SIGNATURE})" direction="out"/></method>
  <method name="SetEnabled">
    <arg type="b" direction="in"/><arg type="s" direction="in"/>
    <arg type="t" direction="in"/>
    <arg type="s" direction="out"/><arg type="s" direction="out"/>
    <arg type="({SNAPSHOT_SIGNATURE})" direction="out"/>
  </method>
</interface></node>"""


class NumberPadBusAdapter:
    """Register one admitted endpoint without owning or starting its bus."""

    def __init__(self, endpoint: NumberPadEndpoint, *, gio, glib, authorize_sender):
        if type(endpoint) is not NumberPadEndpoint:
            raise TypeError("exact admitted NumberPadEndpoint required")
        if not endpoint.admitted:
            raise SliceRefused("cannot expose an unadmitted NumberPad endpoint")
        if not callable(authorize_sender):
            raise TypeError("explicit peer authorization callback required")
        self._endpoint = endpoint
        self._gio, self._glib = gio, glib
        self._authorize_sender = authorize_sender

    def register(self, connection):
        """Register the fixed object and return the caller-owned registration id."""
        node = self._gio.DBusNodeInfo.new_for_xml(XML)
        return connection.register_object(
            OBJECT, node.interfaces[0], self._dispatch, None, None)

    def _dispatch(self, connection, sender, path, interface, method, parameters, invocation):
        del connection, path, interface
        try:
            if not self._authorize_sender(sender):
                invocation.return_dbus_error(ERROR_ACCESS_DENIED, "peer is not authorized")
                return
            if method == "GetSnapshot":
                invocation.return_value(self._glib.Variant(
                    "((" + SNAPSHOT_SIGNATURE + "))", (self._wire_snapshot(),)))
            elif method == "SetEnabled":
                enabled, instance, generation = parameters.unpack()
                self._endpoint.set_enabled(
                    enabled, instance, generation,
                    lambda result: self._return_result(invocation, result),
                )
            else:
                invocation.return_dbus_error(
                    "org.freedesktop.DBus.Error.UnknownMethod", method)
        except SliceRefused as error:
            invocation.return_dbus_error(ERROR_UNAVAILABLE, str(error))
        except (TypeError, ValueError, OverflowError) as error:
            invocation.return_dbus_error(ERROR_INVALID_ARGS, str(error))

    def _wire_snapshot(self):
        snapshot = self._endpoint.snapshot()
        return (snapshot.version, snapshot.instance, snapshot.state,
                snapshot.busy, snapshot.generation, snapshot.error)

    def _return_result(self, invocation, result):
        snapshot = result.snapshot
        wire = (1, self._endpoint._driver.dispatcher.instance,
                snapshot.state.value, snapshot.busy, snapshot.generation,
                snapshot.error or "")
        invocation.return_value(self._glib.Variant(
            "(ss(" + SNAPSHOT_SIGNATURE + "))",
            (result.outcome.value, result.reason, wire),
        ))
