"""Isolated Linux process trials. Only stop/kill the Rust child we launched."""
from contextlib import contextmanager
from dataclasses import replace
import os
import signal
import socket
import subprocess
import sys
import time
import unittest

from drawing_paths import PATHS
from drawing_replay import events
from integrations.numberpad.controlled_driver import SliceRefused
from integrations.numberpad.draw_channel import DrawChannel
import test_numberpad_draw_owner as fixtures


@contextmanager
def client(binary, sample, kind=socket.SOCK_SEQPACKET, *, rescue_fd=None):
    env = dict(os.environ, DUO_FIXTURE_SAMPLE=sample)
    for key in ('DUO_RESCUE_FD', 'DUO_XVFB_PID', 'DUO_WORKSPACE_LAB'):
        env.pop(key, None)
    if rescue_fd is not None:
        env.update(DUO_WORKSPACE_LAB='owned-xvfb', DUO_RESCUE_FD=str(rescue_fd))
    owner, peer = socket.socketpair(socket.AF_UNIX, kind)
    with owner, peer:
        child = subprocess.Popen(
            [binary, '--exact', 'gui_drawing::ipc::inherited_client', '--ignored'],
            stdin=peer, stdout=subprocess.DEVNULL if rescue_fd is None else 2, close_fds=True,
            pass_fds=() if rescue_fd is None else (rescue_fd,),
            env=env)
        if rescue_fd is not None:
            os.close(rescue_fd)
        peer.close()
        try:
            yield owner, child
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=3)


class ProcessTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.DrawingTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.owner = self.case.draw
        self.case.owner._clock = time.monotonic

    def snapshot(self):
        self.case.now = time.monotonic()
        return self.case.snapshot()

    def channel(self, sock, pid):
        token = self.owner.start_draw(self.snapshot(), suppressed=True)
        return DrawChannel(self.owner, token, sock, pid)

    def restore(self, link, held=False):
        self.assertTrue(self.owner.recovering)
        if held:
            with self.assertRaises(SliceRefused):
                self.owner.restore_pointer(link.token, replace(self.snapshot(), tracking_ids=(-1, 10)),
                                           drained=True, restored=True)
            self.case.feed((3, 57, -1), (0, 0, 0))
        self.owner.restore_pointer(link.token, self.snapshot(), drained=True, restored=True)
        self.assertFalse(self.owner.recovering)
        self.assertFalse(self.case.commands or self.case.bus.events)

    def produce(self, strokes):
        for item in events(strokes):
            with self.case.owner.event(item) as legacy:
                self.assertFalse(legacy)
            if item.type.value == 0:
                time.sleep(0.002)  # Simulated input cadence, independent of delivery.

    def begin_stroke(self, link):
        self.case.feed((3, 57, 10), (3, 53, 400), (3, 54, 300), (0, 0, 0))
        end = time.monotonic() + 0.5
        while link.sequence < 2 and time.monotonic() < end:
            time.sleep(0.001)
        self.assertEqual(link.sequence, 2)

    def suspend(self, child):
        child.send_signal(signal.SIGSTOP)
        self.assertEqual(os.waitid(os.P_PID, child.pid, os.WSTOPPED).si_status, signal.SIGSTOP)

    def test_all_paths(self):
        for name, strokes in PATHS.items():
            with self.subTest(sample=name), client(BINARY, name) as (sock, child):
                with self.channel(sock, child.pid) as link:
                    self.produce(strokes)
                    link.finish()
                self.restore(link)
                self.assertEqual(child.wait(timeout=6), 0)

    def test_stopped_child_expires_without_input_or_poll(self):
        with client(BINARY, 'expired') as (sock, child):
            with self.channel(sock, child.pid) as link:
                self.begin_stroke(link)
                self.suspend(child)
                self.assertTrue(link.expired.wait(2))
                self.assertIsNone(child.poll())
                self.assertTrue(self.owner.recovering)
                with self.assertRaises(SliceRefused):
                    self.owner.renew(link.token)
                child.send_signal(signal.SIGCONT)
                self.assertEqual(child.wait(timeout=3), 0)
            self.restore(link, held=True)

    def test_queued_lift_cannot_commit_on_resume(self):
        with client(BINARY, 'expired') as (sock, child):
            with self.channel(sock, child.pid) as link:
                self.begin_stroke(link)
                self.suspend(child)
                self.case.feed((3, 57, -1), (0, 0, 0))
                self.assertTrue(link.expired.wait(2))
                child.send_signal(signal.SIGCONT)
                self.assertEqual(child.wait(timeout=3), 0)
            self.restore(link)

    def test_stalled_reader_does_not_block_producer(self):
        with client(BINARY, 'expired') as (sock, child):
            with self.channel(sock, child.pid) as link:
                self.begin_stroke(link)
                self.suspend(child)
                deadline = self.owner.deadline_ns(link.token)
                for x in range(2 * self.owner.MAX_FRAMES + 1):
                    self.case.feed((3, 53, 401 + x), (0, 0, 0))
                self.assertTrue(self.owner.recovering)
                self.assertLess(time.monotonic_ns(), deadline)
                self.assertTrue(link.expired.wait(1))
                child.send_signal(signal.SIGCONT)
                self.assertEqual(child.wait(timeout=3), 0)
            self.restore(link, held=True)

    def test_killed_child_revokes_on_disconnect(self):
        with client(BINARY, '十') as (sock, child):
            with self.channel(sock, child.pid) as link:
                self.begin_stroke(link)
                child.kill()
                child.wait(timeout=3)
                self.assertTrue(link.expired.wait(1))
                self.assertTrue(self.owner.recovering)
            self.restore(link, held=True)

    def test_healthy_idle_client_can_pause_longer_than_lease(self):
        with client(BINARY, '十') as (sock, child):
            with self.channel(sock, child.pid) as link:
                time.sleep(1.25)
                self.assertFalse(self.owner.recovering)
                self.produce(PATHS['十'])
                link.finish()
            self.restore(link)
            self.assertEqual(child.wait(timeout=6), 0)

    def test_wrong_child_cannot_receive_ink(self):
        with client(BINARY, 'reject') as (sock, child):
            with self.assertRaises(SliceRefused):
                with self.channel(sock, os.getpid()):
                    self.fail('unexpected client admitted')
            self.assertTrue(self.owner.recovering)
            self.assertEqual(child.wait(timeout=3), 0)

    def test_wrong_descriptor_and_oversized_packet(self):
        for kind in (socket.SOCK_STREAM, socket.SOCK_SEQPACKET):
            with client(BINARY, 'reject', kind) as (sock, child):
                if kind == socket.SOCK_SEQPACKET:
                    sock.send(b'x' * 4097)
                self.assertEqual(child.wait(timeout=3), 0)


if __name__ == '__main__':
    BINARY = sys.argv.pop()
    unittest.main()
