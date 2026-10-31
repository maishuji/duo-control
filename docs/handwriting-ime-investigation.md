# Local handwriting and IBus: preliminary capability check

The proposed DRAW mode prioritizes **Japanese** handwriting, then
**Traditional Chinese**. This page records what is locally observable on the
owner's Debian/KDE session as of 2026-10-31. It does not claim recognition,
IME insertion or support on X11/Wayland. No input method, settings or desktop
configuration was changed.

## Read-only local inventory

- The installed IBus packages include `ibus` 1.5.27, `ibus-libpinyin` 1.15.1,
  `ibus-table` 1.16.14 and `ibus-hangul` 1.5.4. A local package query did not
  list installed Mozc, Anthy, Cangjie or stroke-table packages. This is not a
  search of remotely available packages.
- `ibus list-engine` succeeded in the active session. A filtered inspection
  found Japanese XKB keyboard layouts and `libpinyin - Intelligent Pinyin`.
  It did **not** identify an engine explicitly labelled handwriting or a
  Japanese conversion engine. XKB layouts are keyboard mappings, not
  handwriting recognition. Pinyin is not evidence for handwritten Traditional
  Chinese, nor does installing IBus itself add stroke recognition.
- The [offline stroke model](draw-canvas-prototype.md) produces normalized
  in-memory traces only. It does not output characters or own a text focus.

## Integration decisions still requiring evidence

1. Identify a local handwriting recognizer with documented input/output,
   redistribution rights, candidate quality for Japanese kana/kanji and
   Traditional Chinese, CPU/latency and privacy boundaries. Do not treat an
   engine name or package listing as recognition proof. No cloud fallback or
   trace retention by default.
2. Establish a supported IBus/desktop mechanism to present candidates and
   commit the selected character **only to the intended focused application**.
   Confirm cancellation and focus changes on X11 and Wayland separately;
   never fall back to hidden global keystroke injection.
3. Run a corpus-based evaluation with the owner before claiming useful
   recognition. Japanese acceptance comes first; Traditional Chinese requires
   a separate corpus and approval. A canvas preview can remain available
   without claiming an IME feature.

This investigation is read-only groundwork. No IME engine or candidate UI is
selected, and no end-to-end handwriting functionality has been tested. See the
[NumberPad ownership gates](numberpad-implementation-plan.md) and the
[model-specific support matrix](support-matrix.md).
