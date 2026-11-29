import unittest

from vip_promocodes import normalize_vip_promo_code, parse_vip_promo_create


class VipPromoCodeTests(unittest.TestCase):
    def test_valid_code_and_optional_validity(self):
        self.assertEqual(
            parse_vip_promo_create("winter_2026 gold 30 100 14"),
            ("WINTER_2026", "gold", 30, 100, 14),
        )

    def test_no_expiry_is_supported(self):
        self.assertEqual(
            parse_vip_promo_create("WELCOME silver 7 5"),
            ("WELCOME", "silver", 7, 5, 0),
        )

    def test_rejects_invalid_code(self):
        with self.assertRaises(ValueError):
            normalize_vip_promo_code("bad code!")

    def test_rejects_unknown_tier_and_out_of_range_values(self):
        for value in (
            "CODE platinum 30 5",
            "CODE gold 0 5",
            "CODE gold 3651 5",
            "CODE gold 30 0",
            "CODE gold 30 5 3651",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_vip_promo_create(value)

    def test_rejects_malformed_input(self):
        for value in ("", "CODE gold 30", "CODE gold thirty 5", "CODE gold 30 5 extra"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_vip_promo_create(value)


if __name__ == "__main__":
    unittest.main()
