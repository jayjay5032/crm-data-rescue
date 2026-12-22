"""Tests for the normalizers.

These exist because the audit report states numbers derived from them. A report that claims
"12% of phone numbers are unusable" is only as trustworthy as the function that decided what
"unusable" means, and a client will occasionally ask.
"""

import unittest

from src import normalize as n


class TestBasicClean(unittest.TestCase):
    def test_null_tokens_become_empty(self):
        for token in ("N/A", "n/a", "NULL", "none", "-", "unknown", "#N/A", "TBD"):
            self.assertEqual(n.basic_clean(token), "", token)

    def test_whitespace_and_nbsp(self):
        self.assertEqual(n.basic_clean("  Acme  Widgets  "), "Acme Widgets")

    def test_none_and_numbers(self):
        self.assertEqual(n.basic_clean(None), "")
        self.assertEqual(n.basic_clean(60171), "60171")

    def test_real_value_survives(self):
        self.assertEqual(n.basic_clean("Nanotech"), "Nanotech")


class TestNameKey(unittest.TestCase):
    def test_suffixes_and_stopwords_dropped(self):
        self.assertEqual(
            n.name_key("NORTHWEST TOWING AND RECOVERY INC."),
            "northwest towing recovery",
        )

    def test_ampersand_expanded(self):
        self.assertEqual(n.name_key("Smith & Sons, LLC"), "smith sons")

    def test_accents_folded(self):
        self.assertEqual(n.name_key("Muñoz Bakery"), "munoz bakery")

    def test_casing_preserved_in_display_form(self):
        self.assertEqual(n.normalize_name("IBM"), "IBM")
        self.assertEqual(n.normalize_name("MacDonald Farms"), "MacDonald Farms")

    def test_suffix_only_name_does_not_vanish_silently(self):
        # Degenerate but real: a record whose name is just "LLC". Key is empty, which the
        # blocker must treat as unmatchable rather than matching it to everything.
        self.assertEqual(n.name_key("LLC"), "")


class TestAddress(unittest.TestCase):
    def test_abbreviations_and_directions(self):
        self.assertEqual(
            n.normalize_address("2643 N. Haymond Street, Suite 4"),
            "2643 n haymond st ste 4",
        )

    def test_equivalent_spellings_converge(self):
        self.assertEqual(
            n.normalize_address("100 West Adams Blvd"),
            n.normalize_address("100 w adams boulevard"),
        )

    def test_missing_is_empty(self):
        self.assertEqual(n.normalize_address("N/A"), "")


class TestPhone(unittest.TestCase):
    def test_common_shapes_converge(self):
        expected = "+13125550100"
        for raw in (
            "(312) 555-0100",
            "312.555.0100",
            "3125550100",
            "+1 312 555 0100",
            "1-312-555-0100",
        ):
            value, flag = n.normalize_phone(raw)
            self.assertEqual(value, expected, raw)
            self.assertEqual(flag, "ok", raw)

    def test_extension_preserved(self):
        value, flag = n.normalize_phone("312-555-0100 x12")
        self.assertEqual(value, "+13125550100x12")
        self.assertEqual(flag, "ok")

    def test_placeholder_detected(self):
        _, flag = n.normalize_phone("(000) 000-0000")
        self.assertEqual(flag, "placeholder")

    def test_invalid_area_code_flagged_not_dropped(self):
        value, flag = n.normalize_phone("(012) 555-0100")
        self.assertEqual(flag, "invalid_nanp")
        self.assertTrue(value, "value must be preserved even when flagged")

    def test_short_number_kept_and_flagged(self):
        value, flag = n.normalize_phone("555-0100")
        self.assertEqual(flag, "unexpected_length")
        self.assertIn("5550100", value)

    def test_missing_vs_unparseable_are_distinct(self):
        self.assertEqual(n.normalize_phone("")[1], "missing")
        self.assertEqual(n.normalize_phone("call the office")[1], "unparseable")


class TestEmail(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(n.normalize_email("Jane@Example.COM"), ("jane@example.com", "ok"))

    def test_display_name_stripped(self):
        self.assertEqual(
            n.normalize_email("Jane Doe <jane@example.com>"), ("jane@example.com", "ok")
        )

    def test_multiple_addresses_takes_first(self):
        value, flag = n.normalize_email("jane@example.com; jane2@example.com")
        self.assertEqual(value, "jane@example.com")
        self.assertEqual(flag, "ok")

    def test_role_address_flagged(self):
        self.assertEqual(n.normalize_email("info@example.com")[1], "role")

    def test_invalid_preserved_and_flagged(self):
        value, flag = n.normalize_email("jane at example dot com")
        self.assertEqual(flag, "invalid")
        self.assertTrue(value)


class TestStateAndPostcode(unittest.TestCase):
    def test_code_and_full_name_converge(self):
        self.assertEqual(n.normalize_state("IL"), ("IL", "ok"))
        self.assertEqual(n.normalize_state("illinois"), ("IL", "expanded"))

    def test_unrecognized_state_is_preserved_verbatim(self):
        # Do not guess and do not mangle. 'Ill.' is returned untouched so a human can see
        # exactly what was in the source; the flag is what the audit counts.
        self.assertEqual(n.normalize_state("Ill."), ("Ill.", "unrecognized"))

    def test_zip_plus_four_accepted_with_or_without_dash(self):
        self.assertEqual(n.normalize_postcode("60171-1234"), ("60171", "ok"))
        self.assertEqual(n.normalize_postcode("601711234"), ("60171", "ok"))

    def test_overlong_digits_truncated_and_flagged(self):
        self.assertEqual(n.normalize_postcode("6017112345"), ("60171", "truncated"))

    def test_excel_eaten_leading_zero_restored(self):
        self.assertEqual(n.normalize_postcode("1234"), ("01234", "leading_zero_restored"))

    def test_foreign_postcode_is_not_turned_into_a_zip(self):
        self.assertEqual(n.normalize_postcode("H3P 3C"), ("H3P 3C", "unparseable"))
        self.assertEqual(n.normalize_postcode("SW1A 1AA"), ("SW1A 1AA", "unparseable"))

    def test_missing(self):
        self.assertEqual(n.normalize_postcode("")[1], "missing")


class TestDate(unittest.TestCase):
    def test_iso_and_timestamp(self):
        self.assertEqual(n.normalize_date("2026-09-05"), ("2026-09-05", "ok"))
        self.assertEqual(n.normalize_date("2026-09-05T00:00:00.000"), ("2026-09-05", "ok"))

    def test_month_name_shapes(self):
        self.assertEqual(n.normalize_date("5 Mar 2026"), ("2026-03-05", "ok"))
        self.assertEqual(n.normalize_date("March 5, 2026"), ("2026-03-05", "ok"))
        self.assertEqual(n.normalize_date("05 OCT 2026"), ("2026-10-05", "ok"))

    def test_unambiguous_us_date(self):
        self.assertEqual(n.normalize_date("09/25/2026"), ("2026-09-25", "ok"))

    def test_ambiguous_flagged(self):
        value, flag = n.normalize_date("03/04/2026")
        self.assertEqual(value, "2026-03-04")
        self.assertEqual(flag, "ambiguous")

    def test_dayfirst_respects_profile(self):
        value, _ = n.normalize_date("03/04/2026", dayfirst=True)
        self.assertEqual(value, "2026-04-03")

    def test_implausible_flagged(self):
        self.assertEqual(n.normalize_date("01/01/1850")[1], "implausible")

    def test_unparseable(self):
        self.assertEqual(n.normalize_date("sometime in spring")[1], "unparseable")


class TestDispatch(unittest.TestCase):
    def test_roles_route_correctly(self):
        self.assertEqual(n.normalize_field("postcode", "1234")[0], "01234")
        self.assertEqual(n.normalize_field("state", "illinois")[0], "IL")
        self.assertEqual(n.normalize_field("phone", "(312) 555-0100")[0], "+13125550100")

    def test_unknown_role_passes_through_cleaned(self):
        self.assertEqual(n.normalize_field("license_status", "  AAI  "), ("AAI", "ok"))

    def test_dayfirst_option_threaded(self):
        value, _ = n.normalize_field("date", "03/04/2026", {"dayfirst": True})
        self.assertEqual(value, "2026-04-03")


if __name__ == "__main__":
    unittest.main(verbosity=2)
