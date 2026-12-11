"""Tests for pilot.isbn (task T-006). Synthetic values only."""

import unittest

from pilot.isbn import is_valid_isbn13

# Synthetic ISBN-13 values with correct check digits.
VALID_978 = "9781234567897"
VALID_979 = "9791000000008"


class ValidNumberTests(unittest.TestCase):
    def test_valid_without_hyphens(self):
        for value in (VALID_978, VALID_979, "9780000000002", "9790000001237", "9785550001110"):
            with self.subTest(value=value):
                self.assertIs(is_valid_isbn13(value), True)

    def test_valid_with_single_inner_hyphens(self):
        for value in ("978-1-234-56789-7", "979-10-0000000-8", "978-0000000002", "9-7-8-1-2-3-4-5-6-7-8-9-7"):
            with self.subTest(value=value):
                self.assertIs(is_valid_isbn13(value), True)


class InvalidNumberTests(unittest.TestCase):
    def test_wrong_check_digit(self):
        for value in ("9781234567890", "9781234567898", "978-1-234-56789-6", "9791000000009"):
            with self.subTest(value=value):
                self.assertIs(is_valid_isbn13(value), False)

    def test_wrong_prefix_even_with_valid_checksum(self):
        # 9771234567898 has a correct weighted sum but the prefix 977.
        for value in ("9771234567898", "0000000000000", "977-1-234-56789-8"):
            with self.subTest(value=value):
                self.assertIs(is_valid_isbn13(value), False)

    def test_wrong_lengths(self):
        for value in ("", "978123456789", "97812345678970", "978", "978-1-234-56789", "-"):
            with self.subTest(value=value):
                self.assertIs(is_valid_isbn13(value), False)

    def test_hyphen_placement(self):
        for value in ("-9781234567897", "9781234567897-", "978--1234567897", "-978-1-234-56789-7-", "---"):
            with self.subTest(value=value):
                self.assertIs(is_valid_isbn13(value), False)

    def test_non_ascii_digits(self):
        arabic_indic = VALID_978.translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩"))
        full_width = VALID_978.translate(str.maketrans("0123456789", "０１２３４５６７８９"))
        mixed = "٩" + VALID_978[1:]
        for value in (arabic_indic, full_width, mixed):
            with self.subTest(value=value):
                self.assertIs(is_valid_isbn13(value), False)

    def test_other_characters(self):
        for value in (
            "978 1 234 56789 7",  # spaces
            " 9781234567897",
            "9781234567897\n",
            "978–1–234–56789–7",  # en dash
            "978‐1‐234‐56789‐7",  # Unicode hyphen
            "978123456789X",
            "isbn9781234567897",
            "978.1.234.56789.7",
        ):
            with self.subTest(value=value):
                self.assertIs(is_valid_isbn13(value), False)

    def test_str_input_never_raises(self):
        for value in ("", "\x00", "🙂" * 13, "-" * 100, "9" * 10000):
            with self.subTest(value=value[:20]):
                self.assertIn(is_valid_isbn13(value), (True, False))


class TypeErrorTests(unittest.TestCase):
    def test_non_str_raises_type_error(self):
        for value in (b"9781234567897", bytearray(b"9781234567897"), None, 9781234567897,
                      True, False, 9781234567897.0, ["9781234567897"], ("9781234567897",)):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    is_valid_isbn13(value)


if __name__ == "__main__":
    unittest.main()
