"""Tests for source profile loading and validation.

A bad profile must fail at load time with a message that says what to fix, never halfway
through a client's migration.
"""

import json
import tempfile
import unittest
from pathlib import Path

from src.schema import NameFrequency, ProfileError, load_profile

BASE = {
    "name": "test-profile",
    "source": {"kind": "local", "path": "data/x.csv"},
    "columns": {"id": "id", "legal_name": "org_name"},
}


def write(overrides=None):
    data = {**BASE, **(overrides or {})}
    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    json.dump(data, handle)
    handle.close()
    return Path(handle.name)


class TestProfileLoading(unittest.TestCase):
    def test_minimal_profile_loads(self):
        profile = load_profile(write())
        self.assertEqual(profile.name, "test-profile")
        self.assertEqual(profile.id_column, "id")

    def test_name_frequency_defaults_to_disabled(self):
        self.assertFalse(load_profile(write()).name_frequency.enabled)

    def test_underscore_annotation_keys_are_allowed(self):
        # A profile should be able to record *why* a setting is where it is.
        profile = load_profile(write({
            "name_frequency": {"enabled": True, "_why": "measured; see README"}
        }))
        self.assertTrue(profile.name_frequency.enabled)

    def test_typo_in_a_setting_is_an_error_not_a_silent_default(self):
        with self.assertRaises(ProfileError) as ctx:
            load_profile(write({"name_frequency": {"enabld": True}}))
        self.assertIn("enabld", str(ctx.exception))

    def test_missing_id_column_rejected(self):
        with self.assertRaises(ProfileError):
            load_profile(write({"columns": {"legal_name": "org_name"}}))

    def test_two_id_columns_rejected(self):
        with self.assertRaises(ProfileError):
            load_profile(write({"columns": {"a": "id", "b": "id", "legal_name": "org_name"}}))

    def test_no_name_column_rejected(self):
        with self.assertRaises(ProfileError):
            load_profile(write({"columns": {"id": "id"}}))

    def test_unknown_role_rejected(self):
        with self.assertRaises(ProfileError):
            load_profile(write({"columns": {"id": "id", "n": "org_name", "x": "vibes"}}))

    def test_inverted_thresholds_rejected(self):
        with self.assertRaises(ProfileError):
            load_profile(write({"merge_threshold": 0.5, "review_threshold": 0.9}))

    def test_bad_name_frequency_floor_rejected(self):
        with self.assertRaises(ProfileError):
            load_profile(write({"name_frequency": {"floor": 1.5}}))

    def test_local_source_requires_path(self):
        with self.assertRaises(ProfileError):
            load_profile(write({"source": {"kind": "local"}}))


class TestNameFrequencyDefaults(unittest.TestCase):
    def test_shipped_default_is_off(self):
        self.assertFalse(NameFrequency().enabled)


if __name__ == "__main__":
    unittest.main(verbosity=2)
