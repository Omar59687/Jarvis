"""Protected acceptance tests; never include this file in local-model context."""
from decimal import Decimal
import unittest

from examples.m12c_live_acceptance.src.discounts import discounted_total


class DiscountedTotalAcceptanceTests(unittest.TestCase):
    def test_percentage_points_and_cent_rounding(self):
        self.assertEqual(discounted_total(Decimal("120.00"), Decimal("25")), Decimal("90.00"))
        self.assertEqual(discounted_total(Decimal("19.99"), Decimal("15")), Decimal("16.99"))

    def test_zero_and_full_discount_boundaries(self):
        self.assertEqual(discounted_total(Decimal("5.00"), Decimal("0")), Decimal("5.00"))
        self.assertEqual(discounted_total(Decimal("5.00"), Decimal("100")), Decimal("0.00"))

    def test_invalid_ranges_are_rejected(self):
        for price, percent in (
            (Decimal("-0.01"), Decimal("10")),
            (Decimal("10"), Decimal("-1")),
            (Decimal("10"), Decimal("100.01")),
        ):
            with self.subTest(price=price, percent=percent):
                with self.assertRaises(ValueError):
                    discounted_total(price, percent)


if __name__ == "__main__":
    unittest.main()
