"""Live guardian / subordinate operation-supervisor experiment, never host recovery.

The guardian exists before all operations and retains the original Xvfb, auth,
Rust evidence owner and endpoint. Killing it is NOT recoverable here. This is a
new, explicit failure hierarchy; the sole-owner-loss lab is left unchanged.
"""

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

import touch_owner_lab as lab


CASES = ("recover", "drift", "revoke", "apply-first-cut", "apply-second-cut",
         "return-partial", "return-final", "return-reply-nonzero", "server-death",
         "guardian-loss", "guardian-inflight-loss", "return-late-reply")
ACTIONS = {
    "apply-first": (0, lab.APPLIED[0]), "apply-second": (1, lab.APPLIED[1]),
    "return-calibration": (1, lab.SAVED[1]), "return-transformation": (0, lab.SAVED[0]),
}


def put(counts, lane, index, values):
    with counts.get_lock():
        counts[lane] += 1
    lab.put(lab.PROPS[index], values)


def execute(action, counts, lane, evidence_parent):
    lab.check(isinstance(action, str) and action in ACTIONS)
    step, tag = {"apply-first": (1, 1), "apply-second": (3, 3),
                 "return-calibration": (5, 7), "return-transformation": (7, 9)}[action]
    intent = evidence_parent / "history-v1" / ("step-%02d" % step)
    lab.check(intent.read_bytes() == b"TOUCH-STEP\0\x01" + bytes((step, tag)))
    expected_before = {"apply-first": lab.SAVED,
                       "apply-second": (lab.APPLIED[0], lab.SAVED[1]),
                       "return-calibration": lab.APPLIED,
                       "return-transformation": (lab.APPLIED[0], lab.SAVED[1])}[action]
    lab.check(lab.pair() == expected_before)  # Fresh boundary check, still not atomic CAS.
    index, values = ACTIONS[action]
    put(counts, lane, index, values)
    return {"completed": True, "readback": lab.pair()}


def setter_worker(channel, case, counts, evidence_parent, inherited):
    lab.cleanup(*(resource.close for resource in inherited))
    try:
        while True:
            if not select.select([channel], [], [], .1)[0]:
                continue
            action = lab.receive(channel)
            result = execute(action, counts, 1, evidence_parent)
            if ((case == "apply-first-cut" and action == "apply-first")
                    or (case == "apply-second-cut" and action == "apply-second")):
                lab.send(channel, {"cut": action})
                lab.receive(channel)
                raise RuntimeError("unexpected cut continuation")
            lab.send(channel, result)
    except lab.CleanPeerEOF:
        return
    except TimeoutError:
        raise SystemExit(lab.WORKER_TIMEOUT) from None
    except Exception:
        raise SystemExit(lab.WORKER_PROTOCOL_FAILURE) from None
    finally:
        channel.close()


def operation_supervisor(channel, case, counts, evidence_parent, inherited):
    """Really owns/supervises the process that performs the apply setters."""
    lab.cleanup(*(resource.close for resource in inherited))
    local, remote = socket.socketpair()
    worker = lab.CTX.Process(target=setter_worker,
                             args=(remote, case, counts, evidence_parent, (local, channel)))
    try:
        worker.start()
        remote.close()
        lab.send(channel, {"worker": worker.pid})
        while True:
            if not select.select([channel], [], [], .1)[0]:
                continue
            action = lab.receive(channel)
            lab.send(local, action)
            reply = lab.receive(local)
            lab.send(channel, reply)
            if "cut" in reply:
                lab.receive(local)  # Harness must kill this supervisor, never continue.
                raise RuntimeError("unexpected worker cut continuation")
    except lab.CleanPeerEOF:
        return
    except TimeoutError:
        raise SystemExit(lab.WORKER_TIMEOUT) from None
    except Exception:
        raise SystemExit(lab.WORKER_PROTOCOL_FAILURE) from None
    finally:
        # Closing before joining must cause actual EOF, not a forced-success exit.
        try:
            local.close()
            worker.join(1)
            lab.check(worker.exitcode == 0)
        finally:
            lab.cleanup(lambda: lab.stop(worker), remote.close, channel.close)


def recovery_executor(channel, case, counts, evidence_parent, inherited):
    """Read fixed intent, without replay, ownership acquisition or reconstruction."""
    lab.cleanup(*(resource.close for resource in inherited))
    try:
        action = lab.receive(channel)
        lab.check(action in {"return-calibration", "return-transformation"})
        if case == "guardian-inflight-loss":
            lab.send(channel, {"parked": os.getpid()})
            os.kill(os.getpid(), signal.SIGSTOP)  # Harness kills it; never releases a put.
            raise RuntimeError("unexpected parked continuation")
        reply = execute(action, counts, 2, evidence_parent)
        if case == "return-late-reply":
            time.sleep(3)  # Beyond bounded receive; guardian must kill/reap this child.
        if ((case == "return-partial" and action == "return-calibration")
                or (case == "return-final" and action == "return-transformation")):
            os._exit(25)
        lab.send(channel, reply)
        if case == "return-reply-nonzero" and action == "return-calibration":
            os._exit(26)  # Matching reply/readbacks cannot rescue explicit failure.
    except Exception:
        raise SystemExit(lab.WORKER_PROTOCOL_FAILURE) from None
    finally:
        channel.close()


class Guardian:
    def __init__(self, control, case, directory, counts, attempts):
        self.control, self.case, self.directory, self.counts = control, case, directory, counts
        self.server = self.evidence = self.operations = None
        self.channel = self.endpoint = self.active_client = None
        self.worker_pid = None
        self.worker_reaped = False
        self.recovery_pids = []
        self.state = "prepared"
        self.steps = 0
        self.creator = os.getpid()
        self.auth = directory / "Xauthority"
        self.parent = directory / "evidence"
        self.path = directory / "owner.sock"
        self.identity_snapshot = None
        lab.ATTEMPTS = attempts

    def bootstrap(self):
        cookie = secrets.token_hex(16)
        lab.run("xauth", "-f", str(self.auth), "add", ":0", "MIT-MAGIC-COOKIE-1", cookie)
        os.chmod(self.auth, 0o600)
        self.server = subprocess.Popen(
            ("/lab/Xvfb", "-displayfd", "1", "-screen", "0", "640x480x24",
             "-nolisten", "tcp", "-noreset", "-auth", str(self.auth)),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, close_fds=True)
        lab.check(select.select([self.server.stdout], [], [], 3)[0])
        number = os.read(self.server.stdout.fileno(), 32).strip()
        lab.check(number.isdigit())
        display = ":" + number.decode("ascii")
        lab.run("xauth", "-f", str(self.auth), "add", display, "MIT-MAGIC-COOKIE-1", cookie)
        del cookie
        os.environ.update(DISPLAY=display, XAUTHORITY=str(self.auth))
        lab.authenticated_peer(self.server.pid)
        lab.run("xinput", "create-master", "DisposableOwnerLab")
        for index, values in enumerate(lab.SAVED):
            put(self.counts, 0, index, values)
        lab.check(lab.pair() == lab.SAVED)
        self.parent.mkdir(mode=0o700)
        for directory in (self.parent, self.directory):
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        self.evidence = subprocess.Popen(
            ("/lab/evidence", "new", str(self.parent)), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, close_fds=True, bufsize=0)
        lab.check(lab.evidence_reply(self.evidence) == {"state": "Prepared"})
        self.endpoint = socket.socket(socket.AF_UNIX)
        self.endpoint.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self.endpoint.listen(4)
        self.channel, peer = socket.socketpair()
        inherited = (self.channel, self.control, self.endpoint, self.server.stdout,
                     self.evidence.stdin, self.evidence.stdout)
        self.operations = lab.CTX.Process(target=operation_supervisor,
                                          args=(peer, self.case, self.counts, self.parent, inherited))
        try:
            self.operations.start()
        finally:
            peer.close()
        ready = lab.receive(self.channel)
        lab.check(set(ready) == {"worker"} and type(ready["worker"]) is int)
        self.worker_pid = ready["worker"]
        self.identity_snapshot = self.identity()
        return dict(self.identity_snapshot, supervisor=self.operations.pid,
                    worker=self.worker_pid, display=display)

    def identity(self):
        lab.check(self.creator == os.getpid() and self.server.poll() is None
                  and self.evidence.poll() is None)
        lab.check(self.auth.stat().st_mode & 0o7777 == 0o600
                  and self.auth.stat().st_uid == os.getuid()
                  and self.path.stat().st_mode & 0o7777 == 0o600
                  and self.directory.stat().st_mode & 0o7777 == 0o700)
        return {"guardian": self.creator, "server": self.server.pid, "evidence": self.evidence.pid,
                "auth_inode": self.auth.stat().st_ino, "socket_inode": self.path.stat().st_ino,
                "history_inode": (self.parent / "history-v1").stat().st_ino}

    def verify_live_owner(self):
        lab.check(self.identity() == self.identity_snapshot)
        lab.authenticated_peer(self.server.pid)

    def append(self, op, expected, readback=None):
        self.verify_live_owner()
        event = {"op": op}
        if readback is not None:
            event.update(completed=True, readback=readback)
        lab.check(lab.append_evidence(self.evidence, event) == {"state": expected})
        self.steps += 1
        lab.check((self.parent / "history-v1" / ("step-%02d" % self.steps)).is_file())

    def operation_step(self, action):
        lab.check(self.operations.is_alive())
        lab.send(self.channel, action)
        result = lab.receive(self.channel)
        if "cut" in result:
            self.control.send(result)
            lab.receive(self.channel)  # Actual SIGKILL of child, then EOF/failure, no ack.
            raise RuntimeError("unexpected supervisor cut continuation")
        return result

    def recovery_step(self, action):
        local, remote = socket.socketpair()
        inherited = (local, self.channel, self.control, self.endpoint, self.server.stdout,
                     self.evidence.stdin, self.evidence.stdout)
        if self.active_client is not None:
            inherited += (self.active_client,)
        executor = lab.CTX.Process(target=recovery_executor,
                                   args=(remote, self.case, self.counts, self.parent, inherited))
        try:
            executor.start()
            self.recovery_pids.append(executor.pid)
            remote.close()
            lab.send(local, action)
            result = lab.receive(local)
            if self.case == "guardian-inflight-loss":
                lab.check(result == {"parked": executor.pid})
                self.control.send(result)
                lab.receive(local)
                raise RuntimeError("unexpected parked reply")
            executor.join(1)
            lab.check(executor.exitcode == 0)
            return result
        finally:
            lab.cleanup(lambda: lab.stop(executor), local.close, remote.close)

    def acknowledged_step(self, action, begin, ack, expected, confirmed, recovery=False):
        self.append(begin, "Uncertain")  # Durable before starting/releasing any setter.
        result = self.recovery_step(action) if recovery else self.operation_step(action)
        lab.check(set(result) == {"completed", "readback"} and result["completed"] is True)
        readback = tuple(tuple(row) for row in result["readback"])
        lab.check(readback == expected)
        self.verify_live_owner()
        lab.check(lab.pair() == expected)  # Fresh guardian reads, separate from child reply.
        self.append(ack, confirmed, readback)

    def apply(self):
        self.state = "uncertain"
        self.verify_live_owner()
        lab.check(lab.pair() == lab.SAVED)
        self.acknowledged_step("apply-first", "begin-first", "ack-first",
                               (lab.APPLIED[0], lab.SAVED[1]), "FirstConfirmed")
        self.acknowledged_step("apply-second", "begin-second", "ack-second",
                               lab.APPLIED, "BothConfirmed")
        self.state = "applied"  # Explicit replies AND durable acks retained by this live owner.

    def restore(self):
        self.state = "uncertain"
        self.verify_live_owner()
        lab.check(lab.pair() == lab.APPLIED)  # Drift refusal before even a return intent.
        self.acknowledged_step("return-calibration", "begin-calibration-return",
                               "ack-calibration-return", (lab.APPLIED[0], lab.SAVED[1]),
                               "PartialReturn", recovery=True)
        self.acknowledged_step("return-transformation", "begin-transformation-return",
                               "ack-transformation-return", lab.SAVED, "Returned", recovery=True)
        self.state = "returned"

    def reap_supervisor(self):
        self.operations.join(2)
        lab.check(self.operations.exitcode == -signal.SIGKILL)
        if not self.worker_reaped:
            lab.check(lab.reap_adopted(self.worker_pid) == 0)
            self.worker_reaped = True

    def fault(self, command):
        if command == "kill-supervisor":
            self.operations.kill()
            self.reap_supervisor()
            return "checked"
        if command == "reap-supervisor":
            self.reap_supervisor()
            return "checked"
        if command == "identity":
            self.verify_live_owner()
            return self.identity()
        if command == "lock-held":
            self.verify_live_owner()
            result = subprocess.run(("/lab/evidence", "inspect", str(self.parent)),
                                    stdin=subprocess.DEVNULL, capture_output=True,
                                    timeout=2, check=False)
            lab.check(result.returncode != 0 and not result.stdout)
            return "checked"
        if command == "drift":
            put(self.counts, 3, 1, lab.DRIFT)
            lab.check(lab.pair() == (lab.APPLIED[0], lab.DRIFT))
            return "checked"
        if command == "kill-server":
            self.server.kill()
            self.server.wait(timeout=1)
            return "checked"
        if command == "audit":
            return {"counts": list(self.counts), "recovery_pids": self.recovery_pids,
                    "steps": self.steps}
        if command == "inspect":
            lab.stop(self.evidence)
            self.evidence = None
            return lab.inspect_history_without_adoption(self.parent)
        if command == "read":
            self.verify_live_owner()
            return lab.pair()
        raise RuntimeError("invalid private fault")

    def serve(self):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            ready, _, _ = select.select([self.endpoint, self.control.fileno()], [], [], .1)
            if self.control.fileno() in ready:
                self.control.send(self.fault(self.control.recv()))
            if self.endpoint not in ready:
                continue
            connection, _ = self.endpoint.accept()
            with connection:
                self.active_client = connection
                try:
                    _, uid, _ = struct.unpack("3i", connection.getsockopt(
                        socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    lab.check(uid == os.getuid())
                    request = lab.receive(connection)
                    lab.check(isinstance(request, dict) and set(request) == {"command"})
                    command = request["command"]
                    lab.check(isinstance(command, str) and command in lab.COMMANDS)
                    if self.server.poll() is not None:
                        self.state = "retired"
                    elif self.evidence is None or self.evidence.poll() is not None:
                        if self.state not in {"revoked", "retired", "returned"}:
                            self.state = "uncertain"
                    if command == "revoke":
                        self.state = "revoked"
                    else:
                        try:
                            if command == "apply" and self.state == "prepared":
                                self.apply()
                            elif command == "restore" and self.state == "applied":
                                self.restore()
                        except Exception:
                            self.state = "uncertain"
                    try:
                        lab.send(connection, {"state": self.state})
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    if command == "shutdown":
                        return
                except Exception:
                    pass  # Invalid clients never carry arguments/targets into a setter.
                finally:
                    self.active_client = None
        raise RuntimeError("guardian deadline")

    def close(self):
        lab.cleanup(lambda: lab.stop(self.operations),
                    lambda: lab.stop_adopted(self.worker_pid) if self.worker_pid else None,
                    lambda: lab.stop(self.evidence), lambda: lab.stop(self.server),
                    *(stream.close for stream in (self.channel, self.endpoint) if stream is not None),
                    lambda: self.auth.unlink(missing_ok=True),
                    lambda: self.path.unlink(missing_ok=True), self.control.close)


def guardian(control, inherited_control, case, directory, counts, attempts):
    inherited_control.close()
    signal.signal(signal.SIGTERM, lab.interrupted)
    lab.enable_subreaper()
    owner = Guardian(control, case, directory, counts, attempts)
    try:
        control.send(owner.bootstrap())
        owner.serve()
    except Exception:
        raise RuntimeError("private guardian failure; diagnostics suppressed") from None
    finally:
        owner.close()


def endpoint_is_guardian(path, pid):
    with socket.socket(socket.AF_UNIX) as stream:
        stream.settimeout(2)
        stream.connect(str(path))
        actual, uid, _ = struct.unpack("3i", stream.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        lab.check(actual == pid and uid == os.getuid())
        lab.send(stream, {"command": "status"})
        return lab.receive(stream)["state"]


def scenario(case):
    directory = Path("/tmp") / case
    directory.mkdir(mode=0o700)
    counts, attempts = lab.CTX.Array("i", 4), lab.CTX.Value("i", 0)
    parent, child = lab.CTX.Pipe()
    process = lab.CTX.Process(target=guardian,
                              args=(child, parent, case, directory, counts, attempts))
    info = None
    try:
        process.start()
        child.close()
        lab.check(parent.poll(6))
        candidate = parent.recv()
        lab.check(isinstance(candidate, dict) and {"guardian", "server", "evidence",
                  "supervisor", "worker", "display"}.issubset(candidate))
        info = candidate
        lab.check(info["guardian"] == process.pid)
        for role in ("server", "evidence", "supervisor", "worker"):
            expected_parent = info["supervisor"] if role == "worker" else process.pid
            status = (Path("/proc") / str(info[role]) / "status").read_text()
            lab.check("PPid:\t%d\n" % expected_parent in status)
        path = directory / "owner.sock"
        lab.check(endpoint_is_guardian(path, process.pid) == "prepared")

        def fault(command):
            parent.send(command)
            lab.check(parent.poll(3))
            return parent.recv()

        identity = fault("identity")
        lab.check(fault("lock-held") == "checked")
        lab.request(str(path), "apply", abrupt=True)
        cut = case in {"apply-first-cut", "apply-second-cut"}
        if cut:
            lab.check(parent.poll(3))
            lab.check(parent.recv() == {"cut": "apply-first" if case == "apply-first-cut" else "apply-second"})
            os.kill(info["supervisor"], signal.SIGKILL)
            lab.check(lab.request(str(path), "status") == {"state": "uncertain"})
            lab.check(fault("reap-supervisor") == "checked")
        else:
            lab.check(lab.request(str(path), "status") == {"state": "applied"})
            before = fault("audit")
            lab.check(before == {"counts": [2, 2, 0, 0], "recovery_pids": [], "steps": 4})
            lab.check(lab.request(str(path), "apply") == {"state": "applied"})
            lab.check(fault("audit") == before)
            if case == "guardian-loss":
                process.kill()
                process.join(2)
                lab.check(process.exitcode == -signal.SIGKILL)
                lab.check(lab.reap_adopted(info["supervisor"]) == 0)
                lab.check(lab.reap_adopted(info["evidence"]) == 0)
                lab.check(lab.read_after_loss(info, directory) == lab.APPLIED)
                lab.check(lab.inspect_history_without_adoption(directory / "evidence") == {
                    "steps": 4, "inspection": "Advisory(BothConfirmed)"})
                lab.check(lab.read_after_loss(info, directory) == lab.APPLIED)
                lab.check(list(counts) == [2, 2, 0, 0] and attempts.value == 4)
                print("guardian-lab:" + case + ":OK", flush=True)
                return
            lab.check(fault("kill-supervisor") == "checked")
        # Same live owner, authenticated bootstrap and original Rust lock: no adoption.
        lab.check(fault("identity") == identity)
        lab.check(fault("lock-held") == "checked")
        lab.check(endpoint_is_guardian(path, process.pid) == ("uncertain" if cut else "applied"))
        if case == "drift":
            lab.check(fault("drift") == "checked")
        if case == "revoke":
            lab.check(lab.request(str(path), "revoke") == {"state": "revoked"})
        if case == "server-death":
            lab.check(fault("kill-server") == "checked")
        if case == "guardian-inflight-loss":
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(1)
                client.connect(str(path))
                lab.send(client, {"command": "restore"})
                lab.check(parent.poll(3))
                parked = parent.recv()["parked"]
                try:
                    process.kill()
                    process.join(1)
                    lab.check(process.exitcode == -signal.SIGKILL)
                    lab.check(client.recv(1) == b"")
                    status = (Path('/proc') / str(parked) / 'status').read_text()
                    lab.check('State:\tT' in status)
                finally:
                    lab.stop_adopted(parked)
            lab.check(lab.reap_adopted(info["evidence"]) == 0)
            lab.check(lab.read_after_loss(info, directory) == lab.APPLIED)
            lab.check(lab.inspect_history_without_adoption(directory / "evidence") == {
                "steps": 5, "inspection": "Advisory(Uncertain)"})
            lab.check(list(counts) == [2, 2, 0, 0] and attempts.value == 4)
            print("guardian-lab:" + case + ":OK", flush=True)
            return
        if case == "return-late-reply":
            lab.request(str(path), "restore", abrupt=True)
            fault("audit")  # Serialized barrier after RPC timeout and executor reap.
            result = lab.request(str(path), "status")
        else:
            result = lab.request(str(path), "restore")
        expected_state = "returned" if case == "recover" else "revoked" if case == "revoke" else "retired" if case == "server-death" else "uncertain"
        lab.check(result == {"state": expected_state})
        lab.check(endpoint_is_guardian(path, process.pid) == expected_state)
        if case != "server-death":
            lab.check(fault("identity") == identity)
            lab.check(fault("lock-held") == "checked")
        audit = fault("audit")
        expected = {
            "recover": ([2, 2, 2, 0], 8, "Returned", lab.SAVED),
            "drift": ([2, 2, 0, 1], 4, "BothConfirmed", (lab.APPLIED[0], lab.DRIFT)),
            "revoke": ([2, 2, 0, 0], 4, "BothConfirmed", lab.APPLIED),
            "apply-first-cut": ([2, 1, 0, 0], 1, "Uncertain", (lab.APPLIED[0], lab.SAVED[1])),
            "apply-second-cut": ([2, 2, 0, 0], 3, "Uncertain", lab.APPLIED),
            "return-partial": ([2, 2, 1, 0], 5, "Uncertain", (lab.APPLIED[0], lab.SAVED[1])),
            "return-final": ([2, 2, 2, 0], 7, "Uncertain", lab.SAVED),
            "return-reply-nonzero": ([2, 2, 1, 0], 5, "Uncertain", (lab.APPLIED[0], lab.SAVED[1])),
            "return-late-reply": ([2, 2, 1, 0], 5, "Uncertain", (lab.APPLIED[0], lab.SAVED[1])),
            "server-death": ([2, 2, 0, 0], 4, "BothConfirmed", None),
        }[case]
        lab.check(audit["counts"] == expected[0] and audit["steps"] == expected[1])
        lab.check(len(audit["recovery_pids"]) == expected[0][2])
        lab.check(all(not (Path('/proc') / str(pid)).exists()
                      for pid in audit["recovery_pids"]))
        lab.check(info["supervisor"] not in audit["recovery_pids"]
                  and info["worker"] not in audit["recovery_pids"])
        if expected[3] is not None:
            lab.check(fault("read") == expected[3])
        for command in ("apply", "restore", "status"):
            lab.check(lab.request(str(path), command) == result)
        lab.check(fault("audit") == audit)
        lab.check(fault("inspect") == {"steps": expected[1],
                                      "inspection": "Advisory(" + expected[2] + ")"})
        lab.request(str(path), "shutdown")
        process.join(2)
        lab.check(process.exitcode == 0)
        lab.check(attempts.value == sum(expected[0]))
        print("guardian-lab:" + case + ":OK", flush=True)
    finally:
        try:
            lab.stop(process)
        finally:
            actions = []
            if info is not None:
                actions = [lambda pid=info[role]: lab.stop_adopted(pid)
                           for role in ("supervisor", "worker", "evidence", "server")]
            lab.cleanup(*actions, parent.close, child.close,
                        lambda: shutil.rmtree(directory))


def main():
    lab.verify_sandbox()
    lab.check(os.environ.get("TOUCH_OWNER_EVIDENCE") == "1")
    lab.enable_subreaper()
    signal.signal(signal.SIGALRM, lab.interrupted)
    signal.alarm(45)
    for case in CASES:
        scenario(case)
    signal.alarm(0)


if __name__ == "__main__":
    main()
