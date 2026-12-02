"""Disposable owned-Xvfb acceptance lab; no host/session recovery authority.

Only the outer sandbox test may launch this runner. The second float property is
synthetic, NOT libinput calibration. Optional Rust journal integration is
new-trial-only; no service or durable recovery is implemented. Two-property
reads/writes are deliberately not claimed atomic.
"""

import ctypes
import ctypes.util
import json
import multiprocessing
import os
from pathlib import Path
import secrets
import select
import signal
import shutil
import socket
import struct
import subprocess
import time


CTX = multiprocessing.get_context("fork")
POINTER = "DisposableOwnerLab pointer"
PROPS = ("Coordinate Transformation Matrix", "Disposable Owner Synthetic Matrix")
SAVED = ((1., 0., 0., 0., 1., 0., 0., 0., 1.),) * 2
APPLIED = ((1., 0., 0., 0., .5, 0., 0., 0., 1.),
           (.75, 0., 0., 0., 1., 0., 0., 0., 1.))
DRIFT = (.5, 0., 0., 0., 1., 0., 0., 0., 1.)
COMMANDS = {"status", "apply", "restore", "revoke", "shutdown"}
LIMIT = 1024
ATTEMPTS = None
WORKER_TIMEOUT = 41
WORKER_PROTOCOL_FAILURE = 42
RETURN_CUTS = ("return-pre-ack", "return-post-ack", "return-final-pre-ack", "return-command-loss")
SUPERVISOR_CUTS = ("supervisor-after-apply", "supervisor-first-write", "supervisor-return-write",
                   "supervisor-held-peer")


def check(condition):
    if not condition:
        raise RuntimeError("acceptance invariant failed")


def run(*args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, check=True, timeout=1.5).stdout


def put(prop, values):
    # Count attempts before subprocess launch, including failures, bootstrap and
    # deliberate harness drift. This survives a worker's missing acknowledgement.
    with ATTEMPTS.get_lock():
        ATTEMPTS.value += 1
    run("xinput", "set-prop", POINTER, "--type=float", "--format=32", prop,
        *(str(value) for value in values))


def read(prop):
    lines = [line.strip() for line in run("xinput", "list-props", POINTER).splitlines()
             if line.strip().startswith(prop + " (")]
    check(len(lines) == 1)
    values = tuple(float(value) for value in lines[0].split(":", 1)[1].split(","))
    check(len(values) == 9)
    return values


def pair():
    # Independent subprocesses, not a cached setter result.
    return tuple(read(prop) for prop in PROPS)


def cleanup(*actions):
    """Attempt every cleanup even if a preceding resource release fails."""
    if actions:
        try:
            actions[0]()
        finally:
            cleanup(*actions[1:])


def stop(child):
    if child is None:
        return
    if isinstance(child, subprocess.Popen):
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=.5)
            except subprocess.TimeoutExpired:
                child.kill()
        try:
            child.wait(timeout=1)
        finally:
            cleanup(*(stream.close for stream in (child.stdout, child.stdin)
                      if stream is not None))
    else:
        child.join(.2)
        if child.is_alive():
            child.terminate()
            child.join(2)
        if child.is_alive():
            child.kill()
            child.join(1)
        check(not child.is_alive())
        child.close()


def send(stream, value):
    data = json.dumps(value, separators=(",", ":")).encode() + b"\n"
    check(len(data) <= LIMIT)
    stream.sendall(data)


class CleanPeerEOF(EOFError):
    """Observed peer EOF at a frame boundary, never a timeout or truncated frame."""


def receive(stream):
    deadline = time.monotonic() + 2
    data = bytearray()
    while b"\n" not in data:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("frame deadline")
        stream.settimeout(remaining)
        chunk = stream.recv(min(128, LIMIT + 1 - len(data)))
        if not chunk:
            check(not data)  # EOF after partial bytes is a protocol failure.
            raise CleanPeerEOF()
        data.extend(chunk)
        check(len(data) <= LIMIT)
    check(data.count(b"\n") == 1 and data.endswith(b"\n"))
    return json.loads(data)


def authenticated_peer(server_pid):
    library = ctypes.util.find_library("X11")
    check(library is not None)
    xlib = ctypes.CDLL(library)
    xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    xlib.XOpenDisplay.restype = ctypes.c_void_p
    xlib.XConnectionNumber.argtypes = [ctypes.c_void_p]
    xlib.XConnectionNumber.restype = ctypes.c_int
    xlib.XCloseDisplay.argtypes = [ctypes.c_void_p]
    xlib.XCloseDisplay.restype = ctypes.c_int
    display = xlib.XOpenDisplay(None)
    check(bool(display))
    try:
        stream = socket.socket(fileno=xlib.XConnectionNumber(display))
        try:
            check(stream.family == socket.AF_UNIX)
            pid, uid, _ = struct.unpack("3i", stream.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            check(pid == server_pid and uid == os.getuid())
            os.kill(server_pid, 0)  # The harness retains this child lifetime unreaped.
        finally:
            stream.detach()
    finally:
        xlib.XCloseDisplay(display)


def evidence_reply(child):
    deadline = time.monotonic() + 2
    data = bytearray()
    while b"\n" not in data:
        remaining = deadline - time.monotonic()
        check(remaining > 0 and select.select([child.stdout], [], [], remaining)[0])
        chunk = os.read(child.stdout.fileno(), LIMIT + 1 - len(data))
        check(bool(chunk))
        data.extend(chunk)
        check(len(data) <= LIMIT)
    check(data.count(b"\n") == 1 and data.endswith(b"\n"))
    return json.loads(data)


def append_evidence(child, event):
    data = json.dumps(event, separators=(",", ":")).encode() + b"\n"
    check(len(data) <= LIMIT and child.poll() is None)
    check(child.stdin.write(data) == len(data))
    child.stdin.flush()
    return evidence_reply(child)


def inspect_history_without_adoption(parent):
    """Fresh Rust processes inspect/refuse new ownership; no XInput call here."""
    before = {str(p.relative_to(parent)): p.read_bytes()
              for p in parent.rglob("*") if p.is_file()}
    result = json.loads(run("/lab/evidence", "inspect", str(parent)))
    refused = subprocess.run(
        ("/lab/evidence", "new", str(parent)),
        stdin=subprocess.DEVNULL, capture_output=True, timeout=2, check=False)
    check(refused.returncode != 0 and not refused.stdout)
    after = {str(p.relative_to(parent)): p.read_bytes()
             for p in parent.rglob("*") if p.is_file()}
    check(before == after)
    result["steps"] = len(list((parent / "history-v1").glob("step-*")))
    return result


def supervisor_cut(channel, label):
    send(channel, {"cut": label})
    receive(channel)  # Only CleanPeerEOF may retire this barrier successfully.
    raise RuntimeError("unexpected cut continuation")


def worker(channel, crash, evidence_parent, inherited=()):
    # Fork must not retain the supervisor's end of our channel or the Rust
    # writer's stdin. Otherwise owner death never delivers EOF to either child.
    # Negative regression deliberately retains only our channel's peer. It must
    # time out with a nonzero exit, never be accepted as a clean-EOF retirement.
    retained_peer = inherited[0] if crash == "supervisor-held-peer" else None
    cleanup(*(resource.close for resource in inherited if resource is not retained_peer))
    writes = 0
    state = "saved"
    sequence = 0

    def boundary(op, readback=None):
        nonlocal sequence
        if evidence_parent is None:
            return
        event = {"event": op}
        if readback is not None:
            event.update(completed=True, readback=readback)
        send(channel, event)
        check(receive(channel) == {"continue": op})
        sequence += 1
        # This is the actual Rust persisted entry, not a Python shadow journal.
        data = (evidence_parent / "history-v1" / ("step-%02d" % sequence)).read_bytes()
        tags = {"begin-first": 1, "ack-first": 2, "begin-second": 3, "ack-second": 4,
                "begin-calibration-return": 7, "ack-calibration-return": 8,
                "begin-transformation-return": 9, "ack-transformation-return": 10}
        check(data.startswith(b"TOUCH-STEP\0\x01" + bytes((sequence, tags[op]))))


    try:
        while True:
            # Idle time is not a stalled frame. The supervisor bounds the session.
            if not select.select([channel], [], [], .1)[0]:
                continue
            command = receive(channel)
            check(isinstance(command, str) and command in {"apply", "restore"})
            if command == "apply" and state == "saved":
                state = "uncertain"
                check(pair() == SAVED)
                expected = list(SAVED)
                for index, step in enumerate(("first", "second")):
                    boundary("begin-" + step)
                    put(PROPS[index], APPLIED[index])
                    writes += 1
                    expected[index] = APPLIED[index]
                    readback = pair()
                    check(readback == tuple(expected))
                    if crash in {"supervisor-first-write", "supervisor-held-peer"} and index == 0:
                        supervisor_cut(channel, "first-write")
                    if (crash == "first-crash" and index == 0
                            or crash == "crash" and index == 1):
                        os._exit(23)  # Actual writes/reads, no completion acknowledgement.
                    boundary("ack-" + step, readback)
                if crash == "ack-crash":
                    os._exit(24)  # Durable full evidence cannot replace the worker reply.
                state = "applied"
            elif command == "restore" and state == "applied":
                state = "uncertain"
                if pair() == APPLIED:
                    expected = list(APPLIED)
                    # Existing Rust history schema restores calibration first.
                    for index, step in ((1, "calibration-return"), (0, "transformation-return")):
                        boundary("begin-" + step)
                        put(PROPS[index], SAVED[index])
                        writes += 1
                        expected[index] = SAVED[index]
                        readback = pair()
                        check(readback == tuple(expected))
                        if crash == "supervisor-return-write" and index == 1:
                            supervisor_cut(channel, "return-write")
                        if (crash == "return-pre-ack" and index == 1
                                or crash == "return-final-pre-ack" and index == 0):
                            os._exit(25)
                        boundary("ack-" + step, readback)
                        if crash == "return-post-ack" and index == 1:
                            os._exit(26)
                    if crash == "return-command-loss":
                        os._exit(27)
                    state = "saved"
            send(channel, {"state": state, "writes": writes})
    except CleanPeerEOF:
        return  # Explicitly observed EOF, not evidence that any operation completed.
    except TimeoutError:
        raise SystemExit(WORKER_TIMEOUT) from None
    except Exception:
        # Invalid frames, unexpected cut data and all other errors must fail the
        # exit-status acceptance check instead of masquerading as an EOF exit.
        raise SystemExit(WORKER_PROTOCOL_FAILURE) from None
    finally:
        cleanup(channel.close, *([retained_peer.close] if retained_peer is not None else []))


def interrupted(*_):
    raise RuntimeError("private lab interrupted")


def supervisor(control, scenario, directory, attempts=None, inherited_control=None):
    global ATTEMPTS
    ATTEMPTS = attempts if attempts is not None else CTX.Value("i", 0)
    if inherited_control is not None:
        inherited_control.close()
    # SIGTERM from the harness must unwind owned children, not bypass finally.
    signal.signal(signal.SIGTERM, interrupted)
    server = owner = evidence = None
    evidence_parent = None
    endpoint = local = remote = None
    path = str(directory / "owner.sock")
    auth = str(directory / "Xauthority")
    stage = "auth"
    try:
        cookie = secrets.token_hex(16)
        run("xauth", "-f", auth, "add", ":0", "MIT-MAGIC-COOKIE-1", cookie)
        os.chmod(auth, 0o600)
        stage = "server-start"
        server = subprocess.Popen(
            (os.environ["DUO_TEST_XVFB"], "-displayfd", "1", "-screen", "0", "640x480x24",
             "-nolisten", "tcp", "-noreset", "-auth", auth),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, close_fds=True)
        stage = "display-allocation"
        check(bool(select.select([server.stdout], [], [], 3)[0]))
        number = os.read(server.stdout.fileno(), 32).strip()
        check(number.isdigit())
        display = ":" + number.decode("ascii")
        run("xauth", "-f", auth, "add", display, "MIT-MAGIC-COOKIE-1", cookie)
        del cookie
        os.environ.update(DISPLAY=display, XAUTHORITY=auth)
        stage = "authenticated-peer"
        check(server.poll() is None)
        authenticated_peer(server.pid)
        check(server.poll() is None)
        stage = "virtual-properties"
        inventory = run("xinput", "--list", "--short")
        check("Virtual core pointer" in inventory)
        run("xinput", "create-master", "DisposableOwnerLab")
        for prop, values in zip(PROPS, SAVED):
            put(prop, values)
        check(pair() == SAVED)
        if os.environ.get("TOUCH_OWNER_EVIDENCE") == "1":
            stage = "new-rust-evidence"
            evidence_parent = directory / "evidence"
            evidence_parent.mkdir(mode=0o700)
            for parent in (evidence_parent, directory):
                fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            evidence = subprocess.Popen(
                ("/lab/evidence", "new", str(evidence_parent)),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                close_fds=True, bufsize=0)
            check(evidence_reply(evidence) == {"state": "Prepared"})
        stage = "worker-endpoint"
        local, remote = socket.socketpair()
        inherited = [local, control, server.stdout]
        if evidence is not None:
            inherited += [evidence.stdin, evidence.stdout]
        owner = CTX.Process(target=worker, args=(remote, scenario, evidence_parent, inherited))
        owner.start()
        remote.close()
        endpoint = socket.socket(socket.AF_UNIX)
        endpoint.bind(path)
        os.chmod(path, 0o600)
        endpoint.listen(4)
        if scenario.startswith("supervisor-"):
            control.send({"server": server.pid, "worker": owner.pid,
                          "evidence": evidence.pid, "display": display})
        else:
            control.send("ready")
        stage = "requests"
        state, writes = "saved", 0
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            ready, _, _ = select.select([endpoint, control.fileno()], [], [], .1)
            if control.fileno() in ready:
                fault = control.recv()
                if fault == "inspect-history":
                    check(evidence_parent is not None)
                    stop(evidence)
                    evidence = None
                    control.send(inspect_history_without_adoption(evidence_parent))
                    continue
                if fault == "kill-evidence":
                    check(evidence is not None)
                    evidence.kill()
                    evidence.wait(timeout=1)
                elif fault == "attempts":
                    with ATTEMPTS.get_lock():
                        control.send(ATTEMPTS.value)
                    continue
                elif fault == "drift":
                    put(PROPS[1], DRIFT)
                    check(pair() == (APPLIED[0], DRIFT))
                elif fault == "inspect-mixed-return":
                    check(pair() == (APPLIED[0], SAVED[1]))
                elif fault == "inspect-first":
                    check(pair() == (APPLIED[0], SAVED[1]))
                elif fault == "inspect-applied":
                    check(pair() == APPLIED)
                elif fault == "inspect-drift":
                    check(pair() == (APPLIED[0], DRIFT))
                elif fault == "inspect-saved":
                    check(pair() == SAVED)
                elif fault == "kill-server":
                    server.kill()
                    server.wait(timeout=1)
                else:
                    raise RuntimeError("invalid private fault")
                control.send("checked")
            if endpoint not in ready:
                continue
            connection, _ = endpoint.accept()
            with connection:
                try:
                    _, uid, _ = struct.unpack("3i", connection.getsockopt(
                        socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    check(uid == os.getuid())
                    request = receive(connection)
                    check(isinstance(request, dict) and set(request) == {"command"})
                    command = request["command"]
                    check(isinstance(command, str) and command in COMMANDS)
                    if server.poll() is not None:
                        state = "retired"
                    elif not owner.is_alive() and state not in {"revoked", "retired"}:
                        state = "uncertain"
                    if command == "revoke":
                        state = "revoked"
                    elif command in {"apply", "restore"} and state not in {
                            "uncertain", "revoked", "retired"}:
                        # Mark uncertain BEFORE sending work; only a complete,
                        # bounded acknowledgement can clear this supervisor state.
                        state = "uncertain"
                        try:
                            send(local, command)
                            while True:
                                reply = receive(local)
                                if "cut" in reply:
                                    check(scenario.startswith("supervisor-"))
                                    control.send(reply)
                                    receive(local)  # Private harness must SIGKILL before timeout.
                                    raise RuntimeError("cut did not kill supervisor")
                                if "event" not in reply:
                                    break
                                check(evidence is not None)
                                op = reply.pop("event")
                                reply["op"] = op
                                persisted = append_evidence(evidence, reply)
                                expected = {"ack-first": "FirstConfirmed", "ack-second": "BothConfirmed",
                                            "ack-calibration-return": "PartialReturn",
                                            "ack-transformation-return": "Returned"}.get(op, "Uncertain")
                                check(persisted == {"state": expected})
                                send(local, {"continue": op})
                            check(set(reply) == {"state", "writes"})
                            check(reply["state"] in {"saved", "applied", "uncertain"})
                            state, writes = reply["state"], reply["writes"]
                        except Exception:
                            pass
                    try:
                        send(connection, {"state": state, "writes": writes})
                    except (BrokenPipeError, ConnectionResetError):
                        pass  # A GUI disappearing must not kill the owner endpoint.
                    if command == "shutdown":
                        return
                except Exception:
                    # Malformed/slow clients have no authority and no log payload.
                    pass
        raise RuntimeError("supervisor deadline")
    except Exception:
        try:
            control.send("failed")
        except (BrokenPipeError, EOFError):
            pass
        # Only a fixed stage label is exposed, never exception text/argv/cookies.
        raise RuntimeError("private supervisor failure at " + stage) from None
    finally:
        try:
            stop(owner)
        finally:
            try:
                stop(evidence)
            finally:
                try:
                    stop(server)
                finally:
                    cleanup(*(stream.close for stream in (endpoint, local, remote)
                              if stream is not None),
                            lambda: Path(path).unlink(missing_ok=True),
                            lambda: Path(auth).unlink(missing_ok=True), control.close)


def client(path, command, output, abrupt=False):
    try:
        with socket.socket(socket.AF_UNIX) as stream:
            stream.settimeout(2)
            stream.connect(path)
            send(stream, {"command": command})
            if abrupt:
                os._exit(0)
            output.send(receive(stream))
    finally:
        output.close()


def request(path, command, abrupt=False):
    parent, child = CTX.Pipe(duplex=False)
    process = CTX.Process(target=client, args=(path, command, child, abrupt))
    try:
        process.start()
        child.close()
        if abrupt:
            process.join(2)
            check(process.exitcode == 0)
            return None
        check(parent.poll(3))
        reply = parent.recv()
        process.join(1)
        check(process.exitcode == 0)
        return reply
    finally:
        try:
            stop(process)
        finally:
            cleanup(parent.close, child.close)


def scenario(name):
    directory = Path("/tmp") / name
    directory.mkdir(mode=0o700)
    parent, child = CTX.Pipe()
    process = CTX.Process(target=supervisor, args=(child, name, directory))
    path = str(directory / "owner.sock")
    try:
        process.start()
        child.close()
        check(parent.poll(6) and parent.recv() == "ready")

        def fault(value):
            parent.send(value)
            check(parent.poll(3))
            result = parent.recv()
            if value == "attempts":
                check(isinstance(result, int))
                return result
            if value == "inspect-history":
                check(isinstance(result, dict))
                return result
            check(result == "checked")

        if name == "evidence-loss":
            fault("kill-evidence")
        request(path, "apply", abrupt=True)
        # Accept order of connections is not a completion barrier: poll using
        # fresh independent clients until the disconnected apply is acknowledged.
        end = time.monotonic() + 3
        while True:
            status = request(path, "status")
            if status["state"] != "saved" or time.monotonic() >= end:
                break
            time.sleep(.02)
        attempts = 2 if name == "evidence-loss" else 3 if name == "first-crash" else 4
        check(fault("attempts") == attempts)  # includes the two bootstrap puts
        if name in {"crash", "first-crash", "ack-crash", "evidence-loss"}:
            check(status["state"] == "uncertain")
            inspect = {"first-crash": "inspect-first", "evidence-loss": "inspect-saved"}.get(
                name, "inspect-applied")
            fault(inspect)
            for command in ("restore", "apply", "status"):
                check(request(path, command)["state"] == "uncertain")
            fault(inspect)
            check(fault("attempts") == attempts)
        else:
            check(status == {"state": "applied", "writes": 2})
            if name == "restore":
                # Regression: no work for longer than receive()'s frame timeout
                # must not kill the worker or invalidate confirmed ownership.
                time.sleep(2.2)
                check(request(path, "status") == status)
            fault("inspect-applied")
            check(request(path, "apply") == status)
            check(fault("attempts") == 4)  # no additional put attempt
            if name == "restore":
                check(request(path, "restore") == {"state": "saved", "writes": 4})
                fault("inspect-saved")
                check(fault("attempts") == 6)
            elif name in RETURN_CUTS:
                check(request(path, "restore")["state"] == "uncertain")
                mixed = name in {"return-pre-ack", "return-post-ack"}
                inspect = "inspect-mixed-return" if mixed else "inspect-saved"
                fault(inspect)
                attempts = 5 if mixed else 6
                for command in ("restore", "apply", "status"):
                    check(request(path, command)["state"] == "uncertain")
                fault(inspect)
                check(fault("attempts") == attempts)
            elif name == "drift":
                fault("drift")
                check(request(path, "restore") == {"state": "uncertain", "writes": 2})
                fault("inspect-drift")
                check(fault("attempts") == 5)  # includes injected drift only
            elif name == "death":
                fault("kill-server")
                for command in ("status", "restore", "apply"):
                    check(request(path, command) == {"state": "retired", "writes": 2})
                check(fault("attempts") == 4)
            elif name == "revoke":
                for command in ("revoke", "restore", "apply", "status"):
                    check(request(path, command) == {"state": "revoked", "writes": 2})
                fault("inspect-applied")
                check(fault("attempts") == 4)
        if os.environ.get("TOUCH_OWNER_EVIDENCE") == "1":
            expected = {"restore": (8, "Returned"), "first-crash": (1, "Uncertain"),
                        "crash": (3, "Uncertain"), "ack-crash": (4, "BothConfirmed"),
                        "evidence-loss": (0, "Prepared"), "return-pre-ack": (5, "Uncertain"),
                        "return-post-ack": (6, "PartialReturn"),
                        "return-final-pre-ack": (7, "Uncertain"),
                        "return-command-loss": (8, "Returned")}.get(name, (4, "BothConfirmed"))
            check(fault("inspect-history") == {
                "steps": expected[0], "inspection": "Advisory(" + expected[1] + ")"})
            # A new inspector saw complete or pending evidence but never revived
            # the endpoint or issued a put; even complete bytes grant no authority.
            if name != "restore":
                check(request(path, "restore")["state"] in {"uncertain", "retired", "revoked"})
            check(fault("attempts") == (6 if name == "restore" else 5 if name == "drift" else attempts))
        request(path, "shutdown")
        process.join(2)
        check(process.exitcode == 0)
        print("owner-lab:" + name + ":OK", flush=True)
    finally:
        try:
            stop(process)
        finally:
            cleanup(parent.close, child.close,
                    lambda: shutil.rmtree(directory / "evidence")
                    if (directory / "evidence").exists() else None, directory.rmdir)


def enable_subreaper():
    """Adopt crash-orphaned lab children inside this disposable PID namespace."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
    libc.prctl.restype = ctypes.c_int
    check(libc.prctl(36, 1, 0, 0, 0) == 0)  # PR_SET_CHILD_SUBREAPER, no privilege needed.


def reap_adopted(pid, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        child, status = os.waitpid(pid, os.WNOHANG)
        if child == pid:
            return os.waitstatus_to_exitcode(status)
        time.sleep(.01)
    raise RuntimeError("adopted child failed to exit on supervisor loss")


def stop_adopted(pid):
    try:
        exited = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return  # Already reaped, or not our child: never signal a reused PID.
    if exited is None:
        os.kill(pid, signal.SIGKILL)
    reap_adopted(pid)


def loss_observer(display, auth, server_pid, path, output):
    """Fresh read-only X11 connection; never a replacement recovery owner."""
    try:
        os.environ.update(DISPLAY=display, XAUTHORITY=str(auth))
        authenticated_peer(server_pid)
        properties = pair()
        with socket.socket(socket.AF_UNIX) as stream:
            stream.settimeout(1)
            try:
                stream.connect(path)
            except (FileNotFoundError, ConnectionRefusedError):
                output.send(properties)
            else:
                raise RuntimeError("lost supervisor endpoint still accepts connections")
    finally:
        output.close()


def read_after_loss(info, directory):
    parent, child = CTX.Pipe(duplex=False)
    observer = CTX.Process(target=loss_observer, args=(
        info["display"], directory / "Xauthority", info["server"],
        str(directory / "owner.sock"), child))
    try:
        # Child lifetime is pinned by the subreaper until every observation ends.
        check(os.waitid(os.P_PID, info["server"],
                        os.WEXITED | os.WNOHANG | os.WNOWAIT) is None)
        observer.start()
        child.close()
        check(parent.poll(3))
        result = parent.recv()
        observer.join(1)
        check(observer.exitcode == 0)
        check(os.waitid(os.P_PID, info["server"],
                        os.WEXITED | os.WNOHANG | os.WNOWAIT) is None)
        return result
    finally:
        try:
            stop(observer)
        finally:
            cleanup(parent.close, child.close)


def supervisor_loss_scenario(name):
    directory = Path("/tmp") / name
    directory.mkdir(mode=0o700)
    attempts = CTX.Value("i", 0)
    parent, child = CTX.Pipe()
    process = CTX.Process(target=supervisor, args=(child, name, directory, attempts, parent))
    info = None
    try:
        process.start()
        child.close()
        check(parent.poll(6))
        candidate = parent.recv()
        check(isinstance(candidate, dict)
              and set(candidate) == {"display", "server", "worker", "evidence"})
        check(all(type(candidate[role]) is int and candidate[role] > 1
                  for role in ("server", "worker", "evidence")))
        check(len({candidate[role] for role in ("server", "worker", "evidence")}) == 3)
        info = candidate
        for role in ("server", "worker", "evidence"):
            # Only the supervisor's actual children are eligible for orphan cleanup.
            status = (Path("/proc") / str(info[role]) / "status").read_text()
            check("PPid:\t%d\n" % process.pid in status)
        path = str(directory / "owner.sock")
        expected = (APPLIED[0], SAVED[1])
        steps, evidence_state, count = 1, "Uncertain", 3
        first_write = name in {"supervisor-first-write", "supervisor-held-peer"}
        if not first_write:
            check(request(path, "apply") == {"state": "applied", "writes": 2})
            if name == "supervisor-after-apply":
                expected, steps, evidence_state, count = APPLIED, 4, "BothConfirmed", 4
            else:
                request(path, "restore", abrupt=True)
                steps, count = 5, 5
        else:
            request(path, "apply", abrupt=True)
        if name != "supervisor-after-apply":
            check(parent.poll(3))
            check(parent.recv() == {"cut": "first-write" if first_write else "return-write"})
        process.kill()  # Actual SIGKILL: supervisor finally cannot perform recovery.
        process.join(2)
        check(process.exitcode == -signal.SIGKILL)
        # Only the deliberately held-peer regression may terminate on a timeout.
        # It must return exactly the nonzero timeout code, not an EOF success.
        worker_exit = reap_adopted(info["worker"])
        expected_exit = WORKER_TIMEOUT if name == "supervisor-held-peer" else 0
        if worker_exit != expected_exit:
            raise RuntimeError("worker retirement exit %d, expected %d" % (worker_exit, expected_exit))
        check(reap_adopted(info["evidence"]) == 0)
        with attempts.get_lock():
            check(attempts.value == count)
        check(read_after_loss(info, directory) == expected)
        check(inspect_history_without_adoption(directory / "evidence") == {
            "steps": steps, "inspection": "Advisory(" + evidence_state + ")"})
        check(read_after_loss(info, directory) == expected)
        with attempts.get_lock():
            check(attempts.value == count)
        print("owner-lab:" + name + ":OK", flush=True)
    finally:
        try:
            stop(process)
        finally:
            actions = []
            if info is not None:
                actions = [lambda pid=info[role]: stop_adopted(pid)
                           for role in ("worker", "evidence", "server")]
            cleanup(*actions, parent.close, child.close,
                    lambda: shutil.rmtree(directory))


def verify_sandbox():
    """Check the initial process before it creates any intentional lab socket."""
    check(os.environ.get("TOUCH_OWNER_SANDBOX") == "1")
    check(not any(os.environ.get(key) for key in
                  ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")))
    check(not any(Path(path).exists() for path in
                  ("/home", "/root", "/dev/input", "/dev/dri",
                   "/sys/class/input", "/run/user")))
    check(bool(os.statvfs("/").f_flag & os.ST_RDONLY))
    for entry in Path("/proc/self/fd").iterdir():
        try:
            target = os.readlink(entry)
        except FileNotFoundError:  # transient directory enumeration descriptor
            continue
        check(not target.startswith("socket:"))


def main():
    verify_sandbox()
    # One global monotonic wall budget in addition to outer subprocess timeout.
    signal.signal(signal.SIGALRM, interrupted)
    signal.alarm(45)
    names = ["restore", "drift", "crash", "death", "revoke"]
    if os.environ.get("TOUCH_OWNER_EVIDENCE") == "1":
        enable_subreaper()
        names += ["first-crash", "ack-crash", "evidence-loss", *RETURN_CUTS]
    for name in names:
        scenario(name)
    if os.environ.get("TOUCH_OWNER_EVIDENCE") == "1":
        for name in SUPERVISOR_CUTS:
            supervisor_loss_scenario(name)
    signal.alarm(0)


if __name__ == "__main__":
    main()
