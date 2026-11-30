"""The acceptance contract of the quote API. Its exact messages are only here, so a first attempt usually misses one
and Dridh hands the failure back for repair."""

import unittest
from decimal import Decimal

import quote


class QuoteContract(unittest.TestCase):
    def test_total_is_rounded_to_cents(self):
        items = [{"name": "pen", "unit_price": "0.335", "quantity": 3}]
        self.assertEqual(quote.quote_total(items), Decimal("1.01"))

    def test_empty_basket_message(self):
        with self.assertRaisesRegex(ValueError, "^basket is empty$"):
            quote.quote_total([])
