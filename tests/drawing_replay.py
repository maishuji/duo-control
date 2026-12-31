"""Emit synthetic selected-listener output for the Rust replay tests only."""
import json
from types import SimpleNamespace

from drawing_paths import PATHS
from test_numberpad_controlled_driver import event
from test_numberpad_draw_owner import DrawingTests


def events(strokes, flush=None):
    for index, stroke in enumerate(strokes):
        if index:
            yield event(3, 47, (index + 1) % 2)
        yield event(3, 57, index + 10)
        previous = (None, None)
        for point in stroke:
            for code, old, new in zip((53, 54), previous, point):
                if new != old:
                    yield event(3, code, new)
            yield event(0, 0, 0)
            previous = point
        yield event(3, 57, -1)
        yield event(0, 0, 0)
        # Pull only between events, outside the selected listener lock.
        if flush is not None:
            flush()


def replay(strokes):
    case = DrawingTests()
    try:
        case.setUp()
        token = case.start()
        frames = []

        def flush():
            frames.extend(case.draw.take_frames(token))

        case.ns['d_t'] = SimpleNamespace(events=lambda: events(strokes, flush))
        case.ns['listen_touchpad_events']()
        case.assertEqual(case.ns['last_event_time'], 0)
        case.assertFalse(case.commands or case.bus.events)
        return frames
    finally:
        case.doCleanups()


if __name__ == '__main__':
    print(json.dumps({name: (strokes, replay(strokes)) for name, strokes in PATHS.items()}))
