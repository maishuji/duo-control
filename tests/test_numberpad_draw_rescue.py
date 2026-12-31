"""Synthetic keyboard input only; no desktop or hardware dependencies."""
import os
import select
import termios
import time
import unittest

from draw_rescue import rescue_console
import test_numberpad_draw_process as process


class RescueTests(unittest.TestCase):
    def pipe(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        os.set_blocking(reader, False)
        return reader, os.fdopen(writer, 'wb', buffering=0)

    def test_terminal_message_behind_heartbeat_wins_before_socket_work(self):
        for token, reason in ((b'F', 'focus'), (b'B', 'button'), (process.ESCAPE, 'escape')):
            with self.subTest(reason=reason):
                reader, writer = self.pipe()
                watch = process.RescuePipe(reader, True)
                with writer:
                    writer.write(b'H' + time.monotonic_ns().to_bytes(8, 'big') + token)
                    self.assertEqual(watch.check(), reason)

    def test_invalid_or_stale_heartbeat_refuses_admission(self):
        for payload in (b'H', b'H' + bytes(8), b'H' + bytes([255]) * 8):
            reader, writer = self.pipe()
            watch = process.RescuePipe(reader, True)
            with writer:
                writer.write(payload)
                self.assertIn(watch.check(), ('failure', 'stalled'))
                self.assertIsNone(watch.deadline)

    def test_raw_one_shot_and_restore(self):
        reader, writer = self.pipe()
        with rescue_console(writer) as (keys, child, saved):
            self.assertTrue(writer.closed)
            self.assertFalse(termios.tcgetattr(keys)[3] & (termios.ICANON | termios.ECHO))
            keys.write(b'abc\r\x03')
            self.assertFalse(select.select([reader], [], [], 0.05)[0])
            keys.write(b'x\x1b[A\x1b')
            self.assertEqual(child.wait(timeout=2), 0)
            self.assertEqual(os.read(reader, 16), process.ESCAPE)
            self.assertEqual(os.read(reader, 1), b'')
            self.assertEqual(termios.tcgetattr(keys), saved)

    def test_deadline_closes_without_token(self):
        reader, writer = self.pipe()
        with rescue_console(writer, seconds=0.1) as (keys, child, saved):
            self.assertEqual(child.wait(timeout=2), 0)
            self.assertEqual(os.read(reader, 1), b'')
            self.assertEqual(termios.tcgetattr(keys), saved)

    def test_guardian_loss(self):
        reader, writer = self.pipe()
        with rescue_console(writer) as (keys, child, saved):
            self.doCleanups()
            self.assertEqual(child.wait(timeout=2), 0)
            self.assertEqual(termios.tcgetattr(keys), saved)

    def test_forced_cleanup_restores_and_signals_eof(self):
        reader, writer = self.pipe()
        with rescue_console(writer) as (keys, child, saved):
            observer = os.dup(keys.fileno())
            self.addCleanup(os.close, observer)
        self.assertIsNotNone(child.poll())
        self.assertEqual(termios.tcgetattr(observer), saved)
        self.assertEqual(os.read(reader, 1), b'')

    def held_draw(self):
        fixture = process.DrawProcessTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.hold()
        return fixture

    def test_escape_with_stopped_driver(self):
        draw = self.held_draw()
        with rescue_console(draw.keyboard) as (keys, child, saved):
            draw.stop_driver()
            keys.write(process.ESCAPE)
            draw.check_abort('escape')
            self.assertEqual(child.wait(timeout=2), 0)

    def test_console_disconnect_fails_closed(self):
        draw = self.held_draw()
        with rescue_console(draw.keyboard) as (keys, child, saved):
            keys.close()
            draw.check_abort('failure')
            self.assertEqual(child.wait(timeout=2), 0)
