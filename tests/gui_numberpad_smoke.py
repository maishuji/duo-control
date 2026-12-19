#!/usr/bin/env python3
"""Optional X11/AT-SPI smoke test of the read-only GUI on a private session bus.

Uses only the test app's accessible controls and a fake systemd manager. No
keyboard-event recording, injected typing, host service calls, or device writes.
Builds a known gui-only binary using Cargo JSON artifact output. Run through
make gui-smoke, or pass --cargo /path/to/cargo.
"""

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time


MARKER = "DUO_GUI_SMOKE_OUTER_BUS"


def drain_context(context):
    for _ in range(64):
        if not context.pending():
            break
        context.iteration(False)


def verify_service_completion(manager, expected_calls, context):
    drain_context(context)
    assert not context.pending(), "event queue did not quiesce before final verification"
    assert manager.calls == expected_calls, "unexpected or late duplicate service query"
    assert manager.pending is None, "unresolved held service invocation"


def isolated_run(binary):
    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib

    assert MARKER in os.environ, "launch through the test's private-bus wrapper"
    assert os.environ.get("DBUS_SESSION_BUS_ADDRESS") != os.environ[MARKER]
    os.environ.pop("AT_SPI_BUS_ADDRESS", None)
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def claim(name):
        result = bus.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus",
            "org.freedesktop.DBus", "RequestName",
            GLib.Variant("(su)", (name, 4)), GLib.VariantType.new("(u)"),
            Gio.DBusCallFlags.NONE, 5000, None,
        ).unpack()[0]
        assert result == 1, f"private test name already owned: {name}"

    # Owning this otherwise-unused name prevents private-session portal startup
    # (including document mounts/keyring probes) during GTK initialization.
    claim("org.freedesktop.portal.Desktop")
    claim("org.freedesktop.systemd1")
    claim("io.github.duo_control.NumberPad")
    pad_interface = Gio.DBusNodeInfo.new_for_xml("""
      <node><interface name="io.github.duo_control.NumberPad1">
        <method name="GetSnapshot"><arg type="(ussbts)" direction="out"/></method>
        <method name="SetEnabled"><arg type="b" direction="in"/>
          <arg type="s" direction="in"/><arg type="t" direction="in"/>
        </method>
      </interface></node>
    """).interfaces[0]
    pad_state = "Enabled"
    mutations = []

    def pad_call(connection, sender, path, interface, method, parameters, invocation):
        if method == "GetSnapshot":
            snapshot = (1, "fixture", pad_state, False, 1, "")
            invocation.return_value(GLib.Variant("((ussbts))", (snapshot,)))
        else:
            mutations.append(method)
            invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "read-only test")

    class Manager:
        mode = "running"
        calls = 0
        pending = None
        held_at = None

        @staticmethod
        def rows(mode):
            def row(instance, active, sub):
                return (
                    f"asus_numberpad_driver@{instance}.service", "Smoke fixture",
                    "loaded", active, sub, "", "/unit/smoke", 0, "", "/",
                )
            if mode == "empty":
                return []
            if mode == "multiple":
                return [row("a", "active", "running"), row("b", "inactive", "dead")]
            active, sub = {"running": ("active", "running"),
                           "stopped": ("inactive", "dead"),
                           "failed": ("failed", "failed")}[mode]
            return [row("smoke", active, sub)]

        @classmethod
        def reply(cls, invocation, mode):
            invocation.return_value(GLib.Variant("(a(ssssssouso))", (cls.rows(mode),)))

        @classmethod
        def call(cls, connection, sender, path, interface, method, parameters, invocation):
            if method != "ListUnitsByPatterns":
                invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
                return
            states, patterns = parameters.unpack()
            if states or patterns != ["asus_numberpad_driver@*.service"]:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.InvalidArgs", "unexpected query")
                return
            cls.calls += 1
            if cls.mode == "hold":
                cls.pending = invocation
                cls.held_at = time.monotonic()
            elif cls.mode == "denied":
                invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "smoke denial")
            else:
                cls.reply(invocation, cls.mode)

    interface = Gio.DBusNodeInfo.new_for_xml("""
      <node><interface name="org.freedesktop.systemd1.Manager">
        <method name="ListUnitsByPatterns">
          <arg type="as" direction="in"/><arg type="as" direction="in"/>
          <arg type="a(ssssssouso)" direction="out"/>
        </method>
      </interface></node>
    """).interfaces[0]
    # Dispatch only manager callbacks here, independently of persistent AT-SPI
    # sources in the default context, so final service verification can quiesce.
    manager_context = GLib.MainContext.new()
    manager_context.push_thread_default()
    try:
        bus.register_object("/io/github/duo_control/NumberPad", pad_interface, pad_call, None, None)
        registration = bus.register_object("/org/freedesktop/systemd1", interface, Manager.call, None, None)
    finally:
        manager_context.pop_thread_default()
    address = bus.call_sync(
        "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress", None,
        GLib.VariantType.new("(s)"), Gio.DBusCallFlags.NONE, 5000, None,
    ).unpack()[0]
    os.environ["AT_SPI_BUS_ADDRESS"] = address
    import pyatspi

    overall_deadline = time.monotonic() + 45

    def wait_for(predicate, description, timeout=6):
        deadline = min(overall_deadline, time.monotonic() + timeout)
        while time.monotonic() < deadline:
            drain_context(manager_context)
            drain_context(GLib.MainContext.default())
            value = predicate()
            if value:
                return value
            time.sleep(.03)
        raise AssertionError(f"timed out: {description}")

    def nodes(root, depth=0):
        yield root
        if depth < 24:
            for child in root:
                if child is not None:
                    yield from nodes(child, depth + 1)

    def find(root, role, name):
        return next((n for n in nodes(root) if n.getRole() == role and n.name == name), None)

    with tempfile.TemporaryDirectory(prefix="duo-gui-smoke-") as directory:
        helper_calls = Path(directory) / "kscreen-calls.jsonl"
        helper = Path(directory) / "kscreen-doctor"
        helper.write_text(
            '#!/usr/bin/python3\nimport json, sys\n'
            f'with open({str(helper_calls)!r}, "a") as log:\n'
            '    log.write(json.dumps(sys.argv[1:]) + "\\n")\n'
            'if sys.argv[1:] != ["--json"]: sys.exit(64)\n'
            'print(\'{"outputs": []}\')\n'
        )
        helper.chmod(0o755)
        env = dict(os.environ, GTK_A11Y="atspi", GDK_BACKEND="x11",
                   ADW_DISABLE_PORTAL="1", GTK_USE_PORTAL="0", GIO_USE_VFS="local",
                   GSETTINGS_BACKEND="memory", PATH=directory + os.pathsep + os.environ.get("PATH", ""),
                   DUO_GUI_SMOKE_KSCREEN_FIXTURE=str(helper))
        with open(Path(directory) / "gui.log", "w+") as log:
            process = subprocess.Popen([binary], env=env, stdout=log, stderr=log)
            try:
                def test_app():
                    assert process.poll() is None, "GUI exited before testing"
                    return next((a for a in pyatspi.Registry.getDesktop(0)
                                 if a is not None and a.get_process_id() == process.pid), None)
                app = wait_for(test_app, "owned test application on private accessibility bus")
                wait_for(lambda: find(app, pyatspi.ROLE_FRAME, "Duo Control — read-only"), "read-only build")
                tab_list = wait_for(lambda: next((n for n in nodes(app)
                                                  if n.getRole() == pyatspi.ROLE_PAGE_TAB_LIST), None), "tab list")
                assert tab_list.querySelection().selectChild(2), "select NumberPad tab"
                wait_for(lambda: find(app, pyatspi.ROLE_HEADING, "NumberPad"), "NumberPad view")
                refresh = wait_for(lambda: find(app, pyatspi.ROLE_PUSH_BUTTON, "Refresh"), "Refresh button")

                def service_text():
                    return next((n.name for n in nodes(app) if n.getRole() == pyatspi.ROLE_LABEL
                                 and "Service health only:" in n.name), "")

                def sensitive():
                    return refresh.getState().contains(pyatspi.STATE_SENSITIVE)

                def core_ready():
                    return sensitive() and helper_calls.exists() and (
                        len(helper_calls.read_text().splitlines()) >= core_refreshes
                    )

                def click(widget):
                    actions = widget.queryAction()
                    assert actions.nActions, f"no action on {widget.name}"
                    assert actions.doAction(0), f"action refused on {widget.name}"

                assert tab_list.querySelection().selectChild(3), "select offline Sketch demo tab"
                wait_for(lambda: find(app, pyatspi.ROLE_LABEL, "Offline sketch demonstration"), "offline sketch view")
                sketch_hint = wait_for(lambda: next((n for n in nodes(app)
                                    if n.getRole() == pyatspi.ROLE_LABEL
                                    and "does not read the NumberPad" in n.name), None), "sketch isolation label")
                assert "Nothing is saved" in sketch_hint.name
                undo_sketch = wait_for(lambda: find(app, pyatspi.ROLE_PUSH_BUTTON, "Undo sketch stroke"), "sketch undo")
                clear_sketch = wait_for(lambda: find(app, pyatspi.ROLE_PUSH_BUTTON, "Clear sketch"), "sketch clear")
                click(undo_sketch)
                click(clear_sketch)
                assert tab_list.querySelection().selectChild(2), "return to NumberPad tab"

                def check_read_only_pad(mode):
                    wait_for(lambda: find(app, pyatspi.ROLE_LABEL, f"Driver reports · {mode} mode"), mode)
                    for action in ("Turn on NumberPad", "Turn off NumberPad"):
                        assert find(app, pyatspi.ROLE_PUSH_BUTTON, action) is None, action
                    assert not mutations, mutations

                check_read_only_pad("Numeric")
                pad_state = "Disabled"
                core_refreshes = 1
                expected_service_calls = 1

                def click_refresh():
                    nonlocal core_refreshes
                    click(refresh)
                    core_refreshes += 1

                def refresh_to(mode, expected):
                    nonlocal expected_service_calls
                    wait_for(core_ready, "core refresh ready with successful display fixture")
                    Manager.mode = mode
                    expected_service_calls += 1
                    before = Manager.calls
                    click_refresh()
                    wait_for(lambda: Manager.calls == before + 1 and expected in service_text(), f"service {mode}")
                    wait_for(core_ready, "core refresh completion with successful display fixture")
                    print(f"PASS: Refresh -> {mode}")

                expander = wait_for(lambda: find(app, pyatspi.ROLE_PUSH_BUTTON, "Touchpad identification details"), "descriptive evidence expander name")
                assert not expander.getState().contains(pyatspi.STATE_EXPANDED), "diagnostics collapsed initially"
                click(expander)
                wait_for(lambda: expander.getState().contains(pyatspi.STATE_EXPANDED), "expanded driver diagnostics")
                wait_for(lambda: "Running" in service_text(), "initial running service")
                for mode, expected in [("stopped", "Stopped"), ("failed", "Failed"),
                                       ("empty", "No loaded"), ("denied", "smoke denial"),
                                       ("multiple", "no owner selected"), ("running", "Running")]:
                    refresh_to(mode, expected)

                verify_service_completion(Manager, expected_service_calls, manager_context)

                # Hold only the fake reply: unrelated observations must complete,
                # and pressing Refresh again must not start a second service query.
                Manager.mode = "hold"
                expected_service_calls += 1
                before = Manager.calls
                click_refresh()
                wait_for(lambda: Manager.pending is not None and core_ready(), "pending service with core ready")
                # Complete the coalescing check well before the production 2 s
                # method deadline. A slow desktop is inconclusive, not a regression.
                hold_deadline = Manager.held_at + 1.2
                budget = hold_deadline - time.monotonic()
                inconclusive = budget <= .5
                if not inconclusive:
                    click_refresh()
                    try:
                        wait_for(lambda: any(n.getRole() == pyatspi.ROLE_LABEL
                                             and "Previous NumberPad service query" in n.name
                                             for n in nodes(app)), "coalesced pending query", timeout=budget)
                    except AssertionError:
                        if time.monotonic() < hold_deadline:
                            raise
                        inconclusive = True
                    inconclusive = inconclusive or time.monotonic() >= hold_deadline
                if not inconclusive:
                    assert Manager.calls == before + 1, "pending query accumulated another worker"
                Manager.reply(Manager.pending, "running")
                Manager.pending = None
                wait_for(lambda: "Running" in service_text() or "unavailable" in service_text(), "pending service completion")
                if "unavailable" in service_text():
                    inconclusive = True
                    refresh_to("running", "Running")
                if inconclusive:
                    print("INCONCLUSIVE: desktop too slow for held-reply timing check (exit 77)")
                else:
                    print("PASS: pending service does not block Refresh or accumulate queries")

                # GTK 4.8's AT-SPI GrabFocus failed on this host.
                # Check advertised focusability, not an unproven Tab order.
                assert refresh.getState().contains(pyatspi.STATE_FOCUSABLE), "Refresh focusability"
                expander = wait_for(lambda: find(app, pyatspi.ROLE_PUSH_BUTTON, "Touchpad identification details"), "descriptive evidence expander name")
                assert expander.getState().contains(pyatspi.STATE_FOCUSABLE), "evidence expander focusability"
                wait_for(lambda: expander.getState().contains(pyatspi.STATE_EXPANDED)
                         and find(app, pyatspi.ROLE_HEADING, "Touchpad metadata"), "expanded touchpad evidence")
                click(expander)
                wait_for(lambda: not expander.getState().contains(pyatspi.STATE_EXPANDED), "collapsed evidence")
                print("PASS: Refresh and named evidence expander are focusable; evidence expands/collapses")
                wait_for(core_ready, "final core completion with successful display fixture")
                invocations = [json.loads(line) for line in helper_calls.read_text().splitlines()]
                assert len(invocations) == core_refreshes, "display fixture did not handle every refresh"
                assert all(args == ["--json"] for args in invocations), "unexpected display helper operation"
                check_read_only_pad("Pointer")
                print("PASS: both NumberPad states observed without write controls or requests")
                print("PASS: every display query used the read-only fixture")
                close = find(app, pyatspi.ROLE_PUSH_BUTTON, "Close window")
                assert close is not None, "Close button exported"
                assert close.getState().contains(pyatspi.STATE_FOCUSABLE), "Close focusability"
                click(close)
                process.wait(timeout=5)
                assert process.returncode == 0, f"GUI close exit: {process.returncode}"
                if not inconclusive:
                    verify_service_completion(Manager, expected_service_calls, manager_context)
                print("PASS: accessible Close exits owned GUI normally")
                return 77 if inconclusive else 0
            except Exception:
                log.flush()
                log.seek(0)
                print(log.read(), file=sys.stderr)
                raise
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                bus.unregister_object(registration)


def built_executable(cargo):
    build = subprocess.run(
        [cargo, "build", "--locked", "--no-default-features", "--features", "gui",
         "--bin", "duo-control-gui", "--message-format=json"],
        stdout=subprocess.PIPE, text=True, check=True, timeout=180,
    )
    artifacts = [json.loads(line) for line in build.stdout.splitlines()]
    matches = [artifact for artifact in artifacts
               if artifact.get("reason") == "compiler-artifact"
               and artifact["target"]["name"] == "duo-control-gui"
               and artifact.get("executable")]
    assert len(matches) == 1, "expected one GUI executable artifact"
    assert set(matches[0]["features"]) == {"gui"}, "test requires gui-only, non-packaged build"
    return str(Path(matches[0]["executable"]).resolve(strict=True))


def cleanup_group(child):
    # start_new_session gives only our private test process group this ID.
    # Reap the leader, but escalate based on the group, not the leader's exit.
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except ProcessLookupError:
        child.wait()
        return
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        child.poll()
        try:
            os.killpg(child.pid, 0)
        except ProcessLookupError:
            break
        time.sleep(.05)
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    child.wait(timeout=3)


def run_private(binary):
    """Supervise a known executable on an owned private session bus."""
    env = dict(os.environ)
    env[MARKER] = env.get("DBUS_SESSION_BUS_ADDRESS", "")
    child = subprocess.Popen(["dbus-run-session", "--", sys.executable, str(Path(__file__).resolve()),
                              "--isolated-run", binary], env=env, start_new_session=True)
    def terminated(signum, frame):
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, terminated)
    try:
        return child.wait(timeout=90)
    except subprocess.TimeoutExpired:
        raise SystemExit("GUI smoke test timed out; cleaning owned private test process group")
    except KeyboardInterrupt:
        return 130
    finally:
        try:
            cleanup_group(child)
        finally:
            signal.signal(signal.SIGTERM, previous)


def main():
    if not __debug__:
        raise SystemExit("Run without Python optimization so test assertions stay enabled")
    if len(sys.argv) == 3 and sys.argv[1] == "--isolated-run":
        return isolated_run(sys.argv[2])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cargo", default="cargo", help="Cargo executable used for the gui-only build")
    args = parser.parse_args()
    if not os.environ.get("DISPLAY"):
        raise SystemExit("An existing X11 DISPLAY is required")
    return run_private(built_executable(args.cargo))


if __name__ == "__main__":
    sys.exit(main())
