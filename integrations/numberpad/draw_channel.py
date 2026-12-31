"""Linux offline DRAW capability. No listener, discovery, device or service startup."""
import contextlib
import json
import os
import select
import socket
import struct
import threading
import time

from .controlled_driver import SliceRefused


class DrawChannel:
    """One trusted launch, one socketpair, one outstanding packet. Never reconnect."""

    _CREDENTIALS = struct.Struct('3i')
    _ACK = struct.Struct('!QQ')
    _LIMIT = 4096
    _TICK = 0.02

    def __init__(self, owner, token, endpoint, child_pid):
        self.owner = owner
        self.token = token
        self.socket = endpoint
        self.child_pid = child_pid
        self.generation = time.monotonic_ns()
        self.sequence = 0
        self._stop = threading.Event()
        self.expired = threading.Event()
        self._finish = threading.Event()
        self._complete = threading.Event()
        self._worker = threading.Thread(target=self._consume, name='synthetic-draw-delivery')
        self._timer = threading.Thread(target=self._watch, name='synthetic-draw-watchdog')

    def _watch(self):
        while not self._stop.wait(self._TICK):
            self.owner.watchdog()
            if self.owner.recovering:
                self._shutdown()
                self.expired.set()
                return

    def __enter__(self):
        try:
            if (self.socket.family != socket.AF_UNIX or self.socket.type != socket.SOCK_SEQPACKET
                    or type(self.child_pid) is not int or self.child_pid <= 0):
                raise SliceRefused('expected private selected client')
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            self.socket.setblocking(False)
            self._timer.start()
            self._exchange(0)
            self._worker.start()
            return self
        except BaseException:
            self.close()
            raise

    def _shutdown(self):
        self._stop.set()
        with contextlib.suppress(OSError):
            self.socket.shutdown(socket.SHUT_RDWR)

    def close(self):
        self._shutdown()
        self.owner.stop_draw(self.token)
        for task in (self._timer, self._worker):
            if task.is_alive():
                task.join(timeout=0.5)
        self.socket.close()
        if self._timer.is_alive() or self._worker.is_alive():
            raise SliceRefused('drawing worker did not stop')

    def __exit__(self, *_):
        self.close()

    def _acknowledge(self):
        # SO_PEERCRED on a pre-fork pair identifies the creator, not the child.
        # Check the kernel-supplied credentials of each actual reply instead.
        while not self._stop.is_set():
            if not select.select([self.socket], [], [], self._TICK)[0]:
                continue
            data, control, flags, _ = self.socket.recvmsg(
                self._ACK.size, socket.CMSG_SPACE(self._CREDENTIALS.size))
            if (flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or len(control) != 1
                    or control[0][:2] != (socket.SOL_SOCKET, socket.SCM_CREDENTIALS)
                    or self._CREDENTIALS.unpack(control[0][2])[:2] != (self.child_pid, os.getuid())
                    or data != self._ACK.pack(self.generation, self.sequence)):
                raise SliceRefused('missing or invalid drawing acknowledgement')
            self.owner.renew(self.token)
            self.sequence += 1
            return
        raise SliceRefused('drawing lease expired')

    def _exchange(self, kind, fields=()):
        if self.owner._owns_lock():
            raise SliceRefused('transport cannot run under the input lock')
        try:
            self.owner.watchdog()
            if self.owner.recovering or self._stop.is_set():
                raise SliceRefused('drawing session revoked')
            packet = json.dumps((1, self.generation, self.sequence, self.owner.deadline_ns(self.token), kind, fields),
                                separators=(',', ':')).encode('ascii')
            if len(packet) > self._LIMIT or self.socket.send(packet) != len(packet):
                raise SliceRefused('drawing packet unavailable')
            self._acknowledge()
        except BaseException:
            self.owner.stop_draw(self.token)
            raise

    def _consume(self):
        # Never wait for the client on the producer thread. Only this worker
        # drains the bounded owner queue; it has no unbounded staging queue.
        heartbeat = time.monotonic() + 0.25
        try:
            while not self._stop.wait(0.005):
                finishing = self._finish.is_set()
                frames = self.owner.take_frames(self.token)
                for fields in frames:
                    self._exchange(1, fields)
                if finishing:
                    self._exchange(3)
                    self._complete.set()
                    return
                if not frames and time.monotonic() < heartbeat:
                    continue
                if not frames:
                    self._exchange(2)
                heartbeat = time.monotonic() + 0.25
        except (OSError, SliceRefused):
            return
        finally:
            if not self._complete.is_set():
                self.owner.stop_draw(self.token)
                self._shutdown()
                self.expired.set()

    def finish(self):
        """Join after the synthetic producer has ended, never during input."""
        self._finish.set()
        self._worker.join(timeout=2)
        if not self._complete.is_set():
            raise SliceRefused('drawing delivery incomplete')
