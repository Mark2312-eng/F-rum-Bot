import unittest

from staff_applications import parse_staff_application


class StaffApplicationParsingTests(unittest.TestCase):
    def test_valid_application(self):
        role, body = parse_staff_application("junior_moderator | " + "Хочу помогать сообществу и имею опыт модерации. " * 2)
        self.assertEqual(role, "junior_moderator")
        self.assertTrue(body.startswith("Хочу помогать"))

    def test_unknown_or_default_role_is_rejected(self):
        self.assertIsNone(parse_staff_application("unknown_role | " + "Описание " * 10))
        self.assertIsNone(parse_staff_application("registered_user | " + "Описание " * 10))

    def test_application_text_length_is_bounded(self):
        self.assertIsNone(parse_staff_application("tester | слишком коротко"))
        self.assertIsNone(parse_staff_application("tester | " + "x" * 2001))

    def test_separator_is_required(self):
        self.assertIsNone(parse_staff_application("junior_moderator без разделителя"))


if __name__ == "__main__":
    unittest.main()
