# Offline drawing canvas model (proposed NumberPad DRAW mode)

`src/draw.rs` is a **pure, in-memory stroke model**. The optional GTK GUI now
has a separate **Sketch demo** tab: its rectangle accepts on-screen pointer
drags, with Undo/Clear, using this model. The rectangle uses demonstration-only axes; it
is **not** calibrated to the NumberPad. It is not connected to the ASUS
NumberPad, the installed external driver or IBus. The application has no
physical DRAW switch or handwriting insertion from this module.
Supplying coordinates to `Canvas` does not authorize reading `/dev/input`,
grabbing the pad, generating clicks or changing driver modes.

A caller supplies explicit raw X/Y axis bounds. The Sketch demo supplies its
own placeholder bounds and receives only normal pointer events inside its
window; it never opens an input node or switches the driver's mode. Only a nonzero range is
accepted; points outside it are refused rather than clamped. The model maps
the bounds to a normalized rectangle: minimum axes become `(0, 0)`, maximum
axes become `(1, 1)`. These are renderer coordinates, **not** a verified
GX650RX pad calibration. A trace belongs to exactly one nonnegative contact
ID; a second contact, stale release or a move outside the bounds cannot
complete it. `interrupt()` drops an unfinished trace after contact/session
loss. `undo()` affects only completed traces, and `clear()` erases both
completed and active traces. No trace is written to disk. Storage is bounded
to 256 completed strokes and 8,192 points per stroke.

Run isolated tests with an installed Rust 1.89-compatible toolchain:

```sh
cargo +1.89.0 test --locked --lib draw
```

The optional [GUI smoke](gui-smoke-tests.md) uses a private bus and a fake
KScreen helper. It checks that the Sketch demo tab, explicit isolation label,
Undo and Clear buttons are accessible and that the window closes normally.
This does **not** exercise pointer strokes, actual pad contacts, visible
calibration or speech output.

**Next gates:** authenticate the selected pad and its actual axes; ensure the
existing driver remains the sole reader/writer; introduce explicit
Pointer/NumberPad/DRAW transitions that refuse held contacts and disable
numeric keys and accidental tapping in DRAW; render a proportionally
calibrated local canvas with accessible erase/undo/exit controls. Then perform
bounded owner-observed latency, focus, contact-loss and mode-restoration tests.
Handwriting recognition and IBus insertion belong to a separate milestone;
neither follows from normalized stroke data alone. See the [NumberPad
implementation plan](numberpad-implementation-plan.md) and the [support
matrix](support-matrix.md).
