"""Unit tests for the small helper functions in app.py.

test_playcourt.py checks the whole website (sign up, booking, payment...).
This file checks the little building blocks on their own: money formatting,
hour labels, input parsing, fee splitting, GPS parsing and so on.
Each test gives a function an input and checks the exact output we expect.

Run:  python -m unittest test_helpers
  or: python -m unittest        (runs every test file)
"""
import os, re, tempfile, unittest
from unittest import mock

# app.py creates its database when it is imported, so point it at a throw-away file first.
# setdefault keeps these values identical to test_playcourt.py when both files run together.
os.environ.setdefault("PLAYCOURT_DB", os.path.join(tempfile.mkdtemp(), "helpers.db"))
os.environ.setdefault("PLAYCOURT_ADMIN_PASSWORD", "AdminPass!1")
import app as A


class MoneyTests(unittest.TestCase):
    def test_peso_formats_centavos(self):
        self.assertEqual(A.peso(30000), "\u20b1300.00")
        self.assertEqual(A.peso(123456), "\u20b11,234.56")   # thousands separator
        self.assertEqual(A.peso(5), "\u20b10.05")

    def test_peso_handles_missing_value(self):
        self.assertEqual(A.peso(0), "\u20b10.00")
        self.assertEqual(A.peso(None), "\u20b10.00")

    def test_cents_converts_pesos_to_centavos(self):
        self.assertEqual(A.cents("600"), 60000)
        self.assertEqual(A.cents("1,000"), 100000)      # commas are allowed
        self.assertEqual(A.cents(" 12.50 "), 1250)      # spaces are trimmed

    def test_cents_enforces_the_1_to_100000_peso_range(self):
        self.assertEqual(A.cents("1"), 100)             # smallest allowed
        self.assertEqual(A.cents("100000"), 10_000_000) # largest allowed
        self.assertIsNone(A.cents("0.50"))
        self.assertIsNone(A.cents("100001"))

    def test_cents_rejects_junk(self):
        for bad in ("abc", "", "NaN", "Infinity", "-5", "9" * 25):
            with self.subTest(bad=bad):
                self.assertIsNone(A.cents(bad))

    def test_split_fee_takes_4_percent(self):
        with mock.patch.object(A, "FEE_PCT", 4.0):
            self.assertEqual(A.split_fee(30000), (1200, 28800))   # P300 deposit -> P12 fee

    def test_split_fee_rounds_half_up_and_loses_no_centavo(self):
        with mock.patch.object(A, "FEE_PCT", 5.0):
            self.assertEqual(A.split_fee(10), (1, 9))             # 0.5 rounds up to 1
            for dep in (1, 99, 12345, 30000):
                fee, rest = A.split_fee(dep)
                self.assertEqual(fee + rest, dep)                 # fee + owner share = deposit

    def test_fee_percentage_is_kept_between_3_and_5(self):
        cases = {"4": 4.0, "10": 5.0, "1": 3.0, "abc": 4.0, "nan": 4.0}
        for text, expected in cases.items():
            with self.subTest(env=text), mock.patch.dict(os.environ, {"PLAYCOURT_FEE_PCT": text}):
                self.assertEqual(A._pct(), expected)
        with mock.patch.dict(os.environ):
            os.environ.pop("PLAYCOURT_FEE_PCT", None)
            self.assertEqual(A._pct(), 4.0)                       # default when not set


class HourLabelTests(unittest.TestCase):
    def test_hl_uses_12_hour_clock(self):
        expected = {0: "12:00 AM", 8: "8:00 AM", 12: "12:00 PM", 13: "1:00 PM", 23: "11:00 PM", 24: "12:00 AM"}
        for hour, label in expected.items():
            with self.subTest(hour=hour):
                self.assertEqual(A.hl(hour), label)

    def test_hlabel_names_midnight_and_noon(self):
        self.assertEqual(A.hlabel(0), "12:00 AM (midnight)")
        self.assertEqual(A.hlabel(12), "12:00 PM (noon)")
        self.assertEqual(A.hlabel(24), "12:00 AM (midnight, end of day)")
        self.assertEqual(A.hlabel(9), "9:00 AM")

    def test_dropdown_choices_cover_the_whole_day(self):
        self.assertEqual([h for h, _ in A.HOURS_OPEN], list(range(0, 24)))
        self.assertEqual([h for h, _ in A.HOURS_CLOSE], list(range(1, 25)))

    def test_hrs_describes_opening_hours(self):
        self.assertEqual(A.hrs(0, 24), "Open 24 hours")
        self.assertEqual(A.hrs(8, 22), "Open 8:00 AM to 10:00 PM")
        self.assertEqual(A.hrs(13, 23), "Open 1:00 PM to 11:00 PM")

    def test_past_compares_with_the_current_time(self):
        self.assertTrue(A.past("2000-01-01", 8))
        self.assertFalse(A.past("2999-01-01", 8))


class NumberParsingTests(unittest.TestCase):
    def test_toint(self):
        self.assertEqual(A.toint("5"), 5)
        self.assertEqual(A.toint(" 7 "), 7)
        self.assertEqual(A.toint("-3"), -3)
        self.assertEqual(A.toint(12), 12)

    def test_toint_rejects_junk_and_huge_numbers(self):
        for bad in ("abc", "", None, "1.5", str(2 ** 31), "9" * 30):
            with self.subTest(bad=bad):
                self.assertIsNone(A.toint(bad))

    def test_tofloat_accepts_values_inside_the_range(self):
        self.assertEqual(A.tofloat("7.5", 0, 10), 7.5)
        self.assertEqual(A.tofloat("0", 0, 10), 0.0)

    def test_tofloat_rejects_out_of_range_and_junk(self):
        for bad in ("11", "-1", "abc", "nan", "inf", None):
            with self.subTest(bad=bad):
                self.assertIsNone(A.tofloat(bad, 0, 10))


class LocationTests(unittest.TestCase):
    def test_km_is_zero_for_the_same_point(self):
        self.assertAlmostEqual(A.km(7.4478, 125.8078, 7.4478, 125.8078), 0.0)

    def test_km_one_degree_of_latitude_is_about_111_km(self):
        self.assertAlmostEqual(A.km(0, 0, 1, 0), 111.19, delta=0.1)

    def test_km_is_the_same_in_both_directions(self):
        tagum, davao = (7.4478, 125.8078), (7.0731, 125.6128)
        self.assertAlmostEqual(A.km(*tagum, *davao), A.km(*davao, *tagum))
        self.assertAlmostEqual(A.km(*tagum, *davao), 47, delta=2)   # Tagum -> Davao is roughly 47 km

    def test_parse_coords_plain_text(self):
        self.assertEqual(A.parse_coords("7.4478, 125.8078"), (7.4478, 125.8078))
        self.assertEqual(A.parse_coords("7.4478 125.8078"), (7.4478, 125.8078))

    def test_parse_coords_google_maps_links(self):
        links = [
            "https://www.google.com/maps/place/Tagum/@7.4478,125.8078,17z",
            "https://www.google.com/maps/place/Tagum/data=!3d7.4478!4d125.8078",
            "https://maps.google.com/?q=7.4478,125.8078",
        ]
        for link in links:
            with self.subTest(link=link):
                self.assertEqual(A.parse_coords(link), (7.4478, 125.8078))

    def test_parse_coords_rejects_bad_input(self):
        for bad in ("not a location", "", None, "95.0, 10.0", "10.0, 190.0"):   # latitude max 90, longitude max 180
            with self.subTest(bad=bad):
                self.assertIsNone(A.parse_coords(bad))


class TextHelperTests(unittest.TestCase):
    def test_initials(self):
        self.assertEqual(A.initials("Olive Owner"), "OO")
        self.assertEqual(A.initials("madonna"), "M")
        self.assertEqual(A.initials("  jean   luc  picard "), "JP")   # first and last word only

    def test_initials_fallback(self):
        self.assertEqual(A.initials(""), "?")
        self.assertEqual(A.initials(None), "?")

    def test_mask_email_hides_most_of_the_name(self):
        self.assertEqual(A.mask_email("olive@x.ph"), "o***@x.ph")

    def test_like_escapes_sql_wildcards(self):
        self.assertEqual(A.like("court"), "%court%")
        self.assertEqual(A.like("50%"), "%50\\%%")
        self.assertEqual(A.like("a_b"), "%a\\_b%")
        self.assertEqual(A.like("a\\b"), "%a\\\\b%")

    def test_pw_err(self):
        self.assertIsNone(A.pw_err("password1", "password1"))
        self.assertIn("8-100", A.pw_err("short", "short"))
        self.assertIn("8-100", A.pw_err("x" * 101, "x" * 101))
        self.assertIn("do not match", A.pw_err("password1", "password2"))


class CodeTests(unittest.TestCase):
    def test_new_code_looks_like_XXXX_XXXX_XXXX(self):
        for _ in range(50):
            code = A.new_code()
            self.assertRegex(code, r"^[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}$")
            self.assertTrue(set(code.replace("-", "")) <= set(A.CODE_ABC))
            self.assertFalse(set(code) & set("01IO"))      # look-alike characters are never used

    def test_new_vcode_is_six_digits(self):
        for _ in range(50):
            self.assertRegex(A.new_vcode(), r"^\d{6}$")

    def test_norm_code_ignores_case_dashes_and_spaces(self):
        self.assertEqual(A.norm_code(" abcd-efgh-jkmn "), "ABCDEFGHJKMN")
        self.assertEqual(A.norm_code(None), "")
        self.assertEqual(len(A.norm_code("A" * 50)), 24)   # capped at 24 characters

    def test_tok_hash_is_a_stable_sha256(self):
        self.assertEqual(A.tok_hash("abc"), A.tok_hash("abc"))
        self.assertNotEqual(A.tok_hash("abc"), A.tok_hash("abd"))
        self.assertRegex(A.tok_hash("abc"), r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main(verbosity=2)
