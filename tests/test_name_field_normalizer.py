import unittest

from core.name_field_normalizer import parse_name, normalize_explicit_fields


class NameFieldNormalizerTests(unittest.TestCase):
    def test_first_last(self):
        item = parse_name("Jane Ann Doe")
        self.assertEqual((item.given_name, item.family_name), ("Jane", "Doe"))

    def test_comma_format(self):
        item = parse_name("Doe, Jane Ann")
        self.assertEqual((item.given_name, item.family_name), ("Jane", "Doe"))

    def test_missing(self):
        self.assertEqual(parse_name("N/A").status, "姓名缺失")

    def test_explicit_fields_only(self):
        row = normalize_explicit_fields({"姓名": "John Smith", "年龄": 42})
        self.assertEqual(row["age_explicit"], 42)
        self.assertEqual(row["gender_explicit"], "")
        self.assertEqual(row["occupation_explicit"], "")


if __name__ == "__main__":
    unittest.main()
