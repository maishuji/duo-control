# NumberPad drawing mode (J13)

**Status: proposed interaction; J13a is simulation only.** No physical switch, input capture, handwriting recognition or text insertion is available. The [existing Sketch demo](../draw-canvas-prototype.md) uses pointer drags, not the physical NumberPad protocol.

## User goal

Draw a multi-stroke character on the physical touchpad and see it on the lower display without holding a mouse button. Lift between strokes, pause as long as needed, correct a mistake and recover the pointer without relying on the pad. Recognition of Japanese and Traditional Chinese is a later, independent step.

## J13a — offline behavior

| ID | Requirement | Acceptance example |
| --- | --- | --- |
| D1 | Require a deliberate transition from Pointer or Numeric and a clean, exclusive owner snapshot. | Held contact, owned key, pending gesture, partial frame or unconfirmed suppression refuses entry without changing mode. |
| D2 | Use one absolute contact. Draw on touch, finish on lift. | A stationary tap makes one dot. Split X/Y changes appear together on frame completion. A pause never ends a stroke. |
| D3 | Never join unrelated contacts. | Second finger, slot replacement, invalid coordinates or missing synchronization discard unfinished ink. Completed strokes survive. Ordinary frames cannot rearm drawing after loss. |
| D4 | Ordinary switching waits for lift. Emergency exit cancels ink immediately, even mid-frame. | Esc, lost focus, display loss or disconnect request recovery. Do not claim Pointer until the owner confirms all-up and restoration. Never replay a suppressed contact. |
| D5 | Keep ink in bounded process memory. | Undo removes one completed stroke. No device, service, network, disk, keyboard injection or IME access. Report capacity refusal rather than silently truncating. |

## J13b — workspace acceptance, not implemented here

- Label the prototype **Simulation only — physical NumberPad unchanged**. Show the selected mode in text and a persistent **Exit Draw — Esc** control. Keep Undo (`Ctrl+Z`) and confirmed or reversible Clear outside the ink area. No hidden command corners.
- Show a live contact indicator and ink immediately. Do not snap, straighten or discard dots. Fit the calibrated physical surface uniformly inside the canvas; raw axis ranges alone do not establish its proportions. Offer a centered square guide, not a stretched square mapping. Check circles and squares across resize with synthetic geometries (target: within 1% before rasterization).
- Test `十`, `口`, `あ`, `が`, `永`, `學` and `體` for stroke separation, fine marks and dense components, not recognition. Preserve the ink when moving the window to another display; stop accepting input if its display disappears.
- Support keyboard-only navigation, visible focus, named controls, theme-aware high contrast and 200% text. Announce mode and actionable errors, not every point. Example: “Lift your finger to switch modes.” Test screen-reader output and keyboard escape from every state.

## J13c — physical acceptance, separately authorized

Require the [owner and recovery guarantees](../architecture/decisions/0006-numberpad-draw.md) first. Demonstrate that no pointer movement, clicks, numeric keys or activation gestures leak while drawing. Verify safe recovery on crash, held contact, unplug and session loss. Measure finger-to-visible-ink latency (proposed p95 ≤ 50 ms), comfort and accuracy with the owner. Never treat synthetic results as hardware acceptance.

## Design references

An independent ergonomics review recommended this direction for simulation only. The [GNOME keyboard guidance](https://developer.gnome.org/hig/guidelines/keyboard.html) and [accessibility guidance](https://developer.gnome.org/hig/guidelines/accessibility.html) inform the control layout. [W3C guidance on dragging](https://www.w3.org/WAI/WCAG22/Understanding/dragging-movements.html) helps distinguish freehand paths from commands that should not require dragging. These are design references, not a conformance claim.
