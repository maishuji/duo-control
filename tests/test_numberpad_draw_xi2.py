"""Pointer-only XI2 positive controls on the disposable Xvfb server, never DISPLAY."""
import os
import re
import select
import subprocess
import sys
import time
import unittest
from pathlib import Path

from draw_x11_rescue import owned_display


POINTER = 'Virtual core XTEST pointer'


def pointer_events(data, expected):
    """Check only this fixture's xinput format. Silence is never a pass."""
    result = []
    for block in data.split(b'EVENT type ')[1:]:
        header, _, fields = block.partition(b'\n')
        event = re.fullmatch(rb'\d+ \((RawMotion|RawButtonPress|RawButtonRelease)\)', header)
        origins = re.findall(rb'^\s*device: (.*)$', fields, re.MULTILINE)
        if (not event or not block.endswith(b'\n\n')
                or origins != [f'{expected} ({expected})'.encode()]):
            raise ValueError('incomplete event or ambiguous XI2 source')
        if event[1] != b'RawMotion' and not fields.endswith(b'    valuators:\n\n'):
            raise ValueError('incomplete button event')
        if event[1] != b'RawMotion' and not re.search(rb'\bdetail: 1\n', fields):
            raise ValueError('unexpected button')
        result.append(event[1])
    return result


class PointerEvidence(unittest.TestCase):
    def test_unknown_or_unrelated_source_is_not_confirmation(self):
        for origin in (b'4 (0)', b'4 (6)', b'2 (4)', b'4', b'4 (4)\n    device: 4 (6)'):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                pointer_events(b'EVENT type 17 (RawMotion)\n    device: ' + origin + b'\n\n', 4)
        with self.assertRaises(ValueError):
            pointer_events(b'EVENT type 16 (RawButtonRelease)\n    device: 4 (4)\n    detail: 1\n', 4)

    @unittest.skipUnless(os.environ.get('DUO_DRAW_X11_LAB') == '1', 'opt-in owned Xvfb')
    def test_xtest_pointer_source(self):
        with owned_display() as (env, server, xdo, start):
            # Run authentication in a child so the parent never changes DISPLAY.
            subprocess.run([sys.executable, '-B', '-c',
                            'import sys; from fixtures.touch_owner_lab import authenticated_peer; '
                            'authenticated_peer(int(sys.argv[1]))', str(server.pid)],
                           cwd=Path(__file__).resolve().parent, env=env, check=True, timeout=3)
            source = int(subprocess.check_output(['xinput', '--list', '--id-only', POINTER],
                                                 env=env, timeout=2))
            self.assertGreater(source, 1)
            observer = start('stdbuf', '-oL', 'xinput', 'test-xi2', '--root', str(source))
            data = bytearray()
            end = time.monotonic() + 3
            # A positive motion barrier avoids a startup sleep or a blind click.
            clicked = False
            while time.monotonic() < end and len(data) < 32768:
                self.assertIsNone(observer.poll())
                if not clicked:
                    xdo('mousemove_relative', '1', '1')
                if not select.select([observer.stdout], [], [], 0.05)[0]:
                    continue
                chunk = os.read(observer.stdout.fileno(), 4096)
                self.assertTrue(chunk)
                data.extend(chunk)
                if not clicked and b'(RawMotion)' in data:
                    xdo('click', '1')
                    clicked = True
                if b'(RawButtonRelease)' in data and data.endswith(b'valuators:\n\n'):
                    break
            else:
                self.fail('missing complete XI2 release before the collection limit')
            self.assertTrue(clicked)
            events = pointer_events(bytes(data), source)
            self.assertEqual(events[-2:], [b'RawButtonPress', b'RawButtonRelease'])
            self.assertIn(b'RawMotion', events[:-2])
            self.assertIsNone(observer.poll())
            self.assertIsNone(server.poll())
