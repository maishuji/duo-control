"""Static layout metadata tests; no device, source import or runtime keymap access."""

import unittest
from dataclasses import FrozenInstanceError, replace

from integrations.numberpad.layout_profile import (
    GX650RX_GX551_PROFILE,
    LayoutProfileError,
    validate_layout_profile,
)


class LayoutProfileTests(unittest.TestCase):
    def test_gx650rx_profile_matches_pinned_upstream_inventory_and_grid(self):
        profile = GX650RX_GX551_PROFILE
        self.assertEqual((profile.vendor_id, profile.product_id), (0x04F3, 0x31F7))
        self.assertEqual(profile.model_ids, ("GX650RX",))
        self.assertEqual(profile.base_layout, "gx551")
        self.assertEqual((profile.left_offset, profile.right_offset), (20, 20))
        self.assertEqual(profile.row_count, 5)
        self.assertEqual(profile.column_count, 4)
        self.assertEqual(profile.keys[0], ("Num_Lock", "slash", "asterisk", "minus"))
        self.assertEqual(profile.keys[-1], ("0", "0", "period", "Return"))
        self.assertEqual(profile.keys_ignore_offset, ((0, 0),))
        validate_layout_profile(profile)

    def test_profile_is_immutable_and_has_no_implicit_runtime_geometry(self):
        profile = GX650RX_GX551_PROFILE
        with self.assertRaises(FrozenInstanceError):
            profile.__setattr__("left_offset", 0)
        self.assertFalse(hasattr(profile, "min_x"))
        self.assertFalse(hasattr(profile, "max_x"))
        self.assertFalse(hasattr(profile, "keymap"))

    def test_rejects_ambiguous_or_malformed_profile_data(self):
        invalid = (
            {"vendor_id": True},
            {"product_id": -1},
            {"model_ids": ("GX650RX", "GX650RX")},
            {"base_layout": "../gx551"},
            {"left_offset": True},
            {"keys": (("1", "2"), ("3",))},
            {"keys": (("1", "\x00"),)},
            {"keys": tuple(("Num_Lock", "minus", "asterisk", "slash")
                           if index == 0 else row
                           for index, row in enumerate(GX650RX_GX551_PROFILE.keys))},
            {"keys_ignore_offset": ((5, 0),)},
            {"keys_ignore_offset": ((0, True),)},
            {"layout_blob_sha1": "unverified"},
        )
        for change in invalid:
            with self.subTest(change=change), self.assertRaises(LayoutProfileError):
                replace(GX650RX_GX551_PROFILE, **change)

    def test_rejects_profile_subclasses_at_trust_boundary(self):
        class DerivedProfile(type(GX650RX_GX551_PROFILE)):
            pass

        derived = object.__new__(DerivedProfile)
        for field in GX650RX_GX551_PROFILE.__dataclass_fields__:
            object.__setattr__(derived, field, getattr(GX650RX_GX551_PROFILE, field))
        with self.assertRaises(LayoutProfileError):
            validate_layout_profile(derived)


if __name__ == "__main__":
    unittest.main()
