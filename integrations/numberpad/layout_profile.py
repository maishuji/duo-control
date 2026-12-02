# SPDX-License-Identifier: GPL-2.0-only
"""Reviewed, inert NumberPad key-grid metadata for the GX650RX.

The static data is derived from the upstream GPL-2.0-only ``gx551.py`` layout at
``asus-linux-drivers/asus-numberpad-driver`` commit
``0f3a17beb3f96a24fb5b4b56005d0b7d8313f3b2`` (Git blob
``4ea1f243647f44647ec9919c93d4debbd3ba2a32``). The upstream device inventory
maps touchpad ID ``04F3:31F7`` to the GX650RX and ``gx551`` layout.

This does not import or execute upstream Python. It stores only the key grid,
edge offsets and ignored-offset cells. It does NOT provide live ABS axis ranges,
active XKB/Wayland keymap resolution, input-device ownership or lifecycle, and it
is not permission to use this profile in a running driver.
"""

import re
from dataclasses import dataclass

UPSTREAM_COMMIT = "0f3a17beb3f96a24fb5b4b56005d0b7d8313f3b2"
UPSTREAM_LAYOUT_BLOB_SHA1 = "4ea1f243647f44647ec9919c93d4debbd3ba2a32"
UPSTREAM_INVENTORY_BLOB_SHA1 = "e786451fe3cbb5a4d7d1c030da31c5516138aa86"

_MAX_DIMENSION = 16
_MAX_OFFSET = 65535
_MODEL_ID = re.compile(r"[A-Z0-9]{4,16}\Z")
_LAYOUT_NAME = re.compile(r"[a-z0-9_]{1,32}\Z")
_PINNED_KEYS = (
    ("Num_Lock", "slash", "asterisk", "minus"),
    ("7", "8", "9", "plus"),
    ("4", "5", "6", "plus"),
    ("1", "2", "3", "Return"),
    ("0", "0", "period", "Return"),
)


class LayoutProfileError(ValueError):
    """A static layout profile is malformed or outside the reviewed bounds."""


@dataclass(frozen=True, slots=True)
class LayoutProfile:
    """Immutable static key-grid metadata; runtime geometry is deliberately absent."""

    vendor_id: int
    product_id: int
    model_ids: tuple[str, ...]
    base_layout: str
    left_offset: int
    right_offset: int
    keys: tuple[tuple[str | None, ...], ...]
    keys_ignore_offset: tuple[tuple[int, int], ...]
    source_commit: str
    layout_blob_sha1: str
    inventory_blob_sha1: str

    def __post_init__(self):
        validate_layout_profile(self)

    @property
    def row_count(self) -> int:
        """Number of rows in the static grid."""
        return len(self.keys)

    @property
    def column_count(self) -> int:
        """Number of columns in the rectangular static grid."""
        return len(self.keys[0])


def validate_layout_profile(profile: LayoutProfile) -> None:
    """Validate exact immutable data before it is admitted by an owner."""
    if type(profile) is not LayoutProfile:
        raise LayoutProfileError("an exact LayoutProfile is required")
    if (type(profile.vendor_id) is not int or not 0 <= profile.vendor_id <= 0xFFFF
            or type(profile.product_id) is not int or not 0 <= profile.product_id <= 0xFFFF):
        raise LayoutProfileError("vendor_id and product_id must be 16-bit integers")
    if (type(profile.model_ids) is not tuple or not profile.model_ids
            or len(profile.model_ids) > 16
            or any(type(value) is not str or not _MODEL_ID.fullmatch(value)
                   for value in profile.model_ids)
            or len(set(profile.model_ids)) != len(profile.model_ids)):
        raise LayoutProfileError("model_ids must be a bounded tuple of unique model identifiers")
    if type(profile.base_layout) is not str or not _LAYOUT_NAME.fullmatch(profile.base_layout):
        raise LayoutProfileError("base_layout must be a simple lowercase layout identifier")
    for name in ("left_offset", "right_offset"):
        value = getattr(profile, name)
        if type(value) is not int or not 0 <= value <= _MAX_OFFSET:
            raise LayoutProfileError(f"{name} must be an integer in 0..{_MAX_OFFSET}")
    rows = profile.keys
    if (type(rows) is not tuple or not 1 <= len(rows) <= _MAX_DIMENSION
            or any(type(row) is not tuple or not 1 <= len(row) <= _MAX_DIMENSION for row in rows)
            or len({len(row) for row in rows}) != 1):
        raise LayoutProfileError("keys must be a bounded, nonempty rectangular tuple grid")
    for row in rows:
        for key in row:
            if key is not None and (type(key) is not str or not key or len(key) > 64
                                    or any(char in key for char in "\x00\r\n")):
                raise LayoutProfileError("key entries must be None or bounded nonempty strings")
    ignored = profile.keys_ignore_offset
    if (type(ignored) is not tuple or len(ignored) > len(rows) * len(rows[0])
            or any(type(cell) is not tuple or len(cell) != 2
                   or any(type(index) is not int for index in cell)
                   or not 0 <= cell[0] < len(rows) or not 0 <= cell[1] < len(rows[0])
                   for cell in ignored)
            or len(set(ignored)) != len(ignored)):
        raise LayoutProfileError("keys_ignore_offset must contain unique in-grid row/column pairs")
    for name in ("source_commit", "layout_blob_sha1", "inventory_blob_sha1"):
        value = getattr(profile, name)
        if type(value) is not str or re.fullmatch(r"[0-9a-f]{40}", value) is None:
            raise LayoutProfileError(f"{name} must be a full lowercase Git SHA-1")
    expected = (
        0x04F3, 0x31F7, ("GX650RX",), "gx551", 20, 20, _PINNED_KEYS, ((0, 0),),
        UPSTREAM_COMMIT, UPSTREAM_LAYOUT_BLOB_SHA1, UPSTREAM_INVENTORY_BLOB_SHA1,
    )
    actual = tuple(getattr(profile, name) for name in (
        "vendor_id", "product_id", "model_ids", "base_layout", "left_offset",
        "right_offset", "keys", "keys_ignore_offset", "source_commit",
        "layout_blob_sha1", "inventory_blob_sha1",
    ))
    if actual != expected:
        raise LayoutProfileError("profile data do not match the reviewed GX650RX source pin")


GX650RX_GX551_PROFILE = LayoutProfile(
    vendor_id=0x04F3,
    product_id=0x31F7,
    model_ids=("GX650RX",),
    base_layout="gx551",
    left_offset=20,
    right_offset=20,
    keys=_PINNED_KEYS,
    keys_ignore_offset=((0, 0),),
    source_commit=UPSTREAM_COMMIT,
    layout_blob_sha1=UPSTREAM_LAYOUT_BLOB_SHA1,
    inventory_blob_sha1=UPSTREAM_INVENTORY_BLOB_SHA1,
)
