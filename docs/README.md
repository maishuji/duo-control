# Project planning

This directory describes the proposed evolution of the Rust practice project
into a Debian-first ASUS ROG Zephyrus Duo keyboard-backlight application.
The plan and agent team are proposals, not implemented functionality or a
hardware compatibility guarantee. The inventory records read-only observations.

- [Product and implementation plan](zephyrus-duo-plan.md): scope, architecture,
  hardware and security constraints, milestones, testing, and release gates.
- [Recommended agent team](agent-team.md): architecture, TDD/validation, and
  ASUS/Linux integration roles; optional GUI specialization; how to create
  reusable profiles in `portable-agent-kit`.
- [Target hardware inventory](hardware-inventory.md): sanitized, read-only
  GX650RX evidence and the remaining acceptance gates.

Start with the environment and read-only hardware discovery in phase 0. Do not
begin privileged hardware writes or the GUI before their prerequisite gates.
