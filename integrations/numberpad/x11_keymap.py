# SPDX-License-Identifier: GPL-2.0-only
"""Strict, inert parsing of the X11 xmodmap key and modifier tables.

The parser does not connect to a display, execute xmodmap, inspect key events,
or authorize use by an input writer. X11 keycodes remain distinct from Linux
EV_KEY codes; the owner must apply and validate the X11-to-evdev conversion.
"""

from dataclasses import dataclass
import re

_MAX_OUTPUT_BYTES = 65536
_MAX_KEYCODES = 256
_MAX_LEVELS = 8
_SYMBOL = re.compile(r"(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]+|0x[0-9A-Fa-f]{1,8})\Z")
_KEY_ROW = re.compile(r"keycode[ \t]+([0-9]{1,3})[ \t]*=[ \t]*(.*?)\Z")
_MODIFIER_ROW = re.compile(r"(shift|lock|control|mod[1-5])(?:[ \t]+(.*))?\Z")
_MODIFIER_KEY = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)[ \t]+\(0x([0-9A-Fa-f]{1,2})\)\Z")
_MODIFIER_NAMES = ("shift", "lock", "control", "mod1", "mod2", "mod3", "mod4", "mod5")


class X11KeymapError(ValueError):
    """An xmodmap keymap or modifier snapshot is malformed or out of bounds."""


@dataclass(frozen=True, slots=True)
class X11KeymapSnapshot:
    """Detached keysyms, X11 keycodes and modifier keycodes; no runtime identity."""

    _symbols: tuple[tuple[str, tuple[tuple[int, int], ...]], ...]
    _modifiers: tuple[tuple[str, tuple[int, ...]], ...]

    def keycodes_for(self, keysym: str) -> tuple[tuple[int, int], ...]:
        """Return sorted (X11 keycode, first matching level 0..3) candidates."""
        if type(keysym) is not str or not _SYMBOL.fullmatch(keysym):
            raise ValueError("keysym must be a bounded X11 keysym name")
        return next((values for name, values in self._symbols if name == keysym), ())

    def modifier_keycodes(self, modifier: str) -> tuple[int, ...]:
        """Return X11 keycodes listed for one core modifier class."""
        if type(modifier) is not str or modifier not in _MODIFIER_NAMES:
            raise ValueError("modifier must be one of the eight X11 core classes")
        return next((values for name, values in self._modifiers if name == modifier), ())

    def evdev_codes_for(self, keysym: str) -> tuple[int, ...] | None:
        """Resolve an X11 keysym to Linux EV_KEY codes using the pinned X11 rules.

        X11 keycodes are translated with the same `keycode - 8` convention as the
        pinned driver's X11 loader. Levels 1, 2 and 3 add its Shift_L, Alt_R, and
        Shift_L+Alt_R chords respectively. This is an inert mapping result, not
        proof that a selected driver lifetime owns the display or this map.
        """
        return self._resolve(keysym, ())

    def _resolve(self, keysym: str, resolving: tuple[str, ...]) -> tuple[int, ...] | None:
        if keysym in resolving:
            raise X11KeymapError("cyclic modifier mapping")
        candidates = self.keycodes_for(keysym)
        if not candidates:
            return None
        keycode, level = candidates[0]
        event_code = keycode - 8
        if not 1 <= event_code <= 767:
            raise X11KeymapError("X11 keycode does not map to a usable Linux EV_KEY")
        if level == 0:
            return (event_code,)

        modifiers = []
        if level in (1, 3):
            shift_codes = self.modifier_keycodes("shift")
            if not shift_codes:
                raise X11KeymapError("shift-level keysym has no core Shift modifier")
            shift_symbol = self._level_zero_symbol(shift_codes[0])
            shift = self._resolve(shift_symbol, resolving + (keysym,))
            if shift is None:
                raise X11KeymapError("core Shift modifier has no resolvable level-zero keysym")
            modifiers.extend(shift)
        if level in (2, 3):
            alt_gr = self._resolve("Alt_R", resolving + (keysym,))
            if alt_gr is None:
                raise X11KeymapError("level-three keysym has no resolvable Alt_R key")
            modifiers.extend(alt_gr)
        return (*modifiers, event_code)

    def _level_zero_symbol(self, keycode: int) -> str:
        names = [name for name, values in self._symbols
                 if any(candidate == keycode and level == 0 for candidate, level in values)]
        if len(names) != 1:
            raise X11KeymapError("modifier keycode must resolve to one level-zero keysym")
        return names[0]


def _decode_output(value: bytes, name: str) -> str:
    if type(value) is not bytes or len(value) > _MAX_OUTPUT_BYTES:
        raise X11KeymapError(f"{name} must be bounded bytes")
    try:
        text = value.decode("ascii", errors="strict")
    except UnicodeDecodeError as error:
        raise X11KeymapError(f"{name} must be ASCII") from error
    if any(ord(char) < 32 and char not in "\n\t" or ord(char) == 127 for char in text):
        raise X11KeymapError(f"{name} contains control characters")
    return text


def parse_xmodmap_snapshot(keymap_output: bytes, modifier_output: bytes) -> X11KeymapSnapshot:
    """Parse bounded ``xmodmap -pke`` and ``xmodmap -pm`` outputs.

    Each keycode contributes only the first occurrence of a keysym among levels
    zero through three, matching the pinned X11 loader's keycode-level lookup.
    Candidate order is ascending X11 keycode. Values are X11 keycodes, not evdev.
    """
    keymap_text = _decode_output(keymap_output, "keymap output")
    modifier_text = _decode_output(modifier_output, "modifier output")
    by_symbol: dict[str, list[tuple[int, int]]] = {}
    seen_keycodes = set()
    rows = 0
    for line in keymap_text.splitlines():
        if not line:
            continue
        match = _KEY_ROW.fullmatch(line)
        if match is None:
            raise X11KeymapError("malformed xmodmap keycode row")
        keycode = int(match.group(1))
        if not 8 <= keycode <= 255 or keycode in seen_keycodes:
            raise X11KeymapError("keycode must be unique and in 8..255")
        seen_keycodes.add(keycode)
        rows += 1
        symbols_text = match.group(2)
        symbols = symbols_text.split() if symbols_text else []
        if len(symbols) > _MAX_LEVELS or any(not _SYMBOL.fullmatch(symbol) for symbol in symbols):
            raise X11KeymapError("keysyms must be bounded valid names")
        for level, symbol in enumerate(symbols[:4]):
            if symbol == "NoSymbol":
                continue
            candidates = by_symbol.setdefault(symbol, [])
            if not any(code == keycode for code, _ in candidates):
                candidates.append((keycode, level))
        if rows > _MAX_KEYCODES:
            raise X11KeymapError("keymap contains too many keycode rows")
    if not rows:
        raise X11KeymapError("keymap contains no keycode rows")

    modifiers: dict[str, tuple[int, ...]] = {}
    for line in modifier_text.splitlines():
        if not line:
            continue
        if "up to 4 keys per modifier, (keycodes in parentheses):" in line:
            continue
        match = _MODIFIER_ROW.fullmatch(line)
        if match is None:
            raise X11KeymapError("malformed xmodmap modifier row")
        name, entries_text = match.groups()
        if name in modifiers:
            raise X11KeymapError("duplicate modifier class")
        codes = []
        if entries_text:
            for entry in entries_text.split(","):
                parsed = _MODIFIER_KEY.fullmatch(entry.strip())
                if parsed is None:
                    raise X11KeymapError("malformed modifier keycode entry")
                code = int(parsed.group(2), 16)
                if not 8 <= code <= 255 or code in codes:
                    raise X11KeymapError("modifier keycodes must be unique and in 8..255")
                codes.append(code)
            if len(codes) > 4:
                raise X11KeymapError("modifier class has more than four keycodes")
        modifiers[name] = tuple(codes)
    if set(modifiers) != set(_MODIFIER_NAMES):
        raise X11KeymapError("all eight X11 core modifier classes are required")

    symbols = tuple((name, tuple(sorted(values))) for name, values in sorted(by_symbol.items()))
    modifier_rows = tuple((name, modifiers[name]) for name in _MODIFIER_NAMES)
    return X11KeymapSnapshot(symbols, modifier_rows)
