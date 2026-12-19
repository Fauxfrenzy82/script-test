import unittest
from decimal import Decimal
from unittest.mock import patch

import morpho_opportunity_planner as planner


class MorphoPlannerPriceTests(unittest.TestCase):
    def test_jpyc_price_uses_live_onchain_usdc_quote_when_primary_price_missing(self):
        def primary_price(address):
            if address.lower() == planner.JPYC.lower():
                raise RuntimeError("unpriced token")
            return Decimal("1")

        with patch.object(planner, "_price_usd", side_effect=primary_price), patch.object(
            planner, "_best_route_quote",
            return_value=(6200, b"\x01", [3000], 100000, [planner.JPYC, planner.USDC]),
        ) as quote:
            price = planner._debt_price_usd(None, None, planner.JPYC, 18)

        self.assertEqual(price, Decimal("0.0062"))
        quote.assert_called_once()

    def test_unknown_token_without_primary_price_fails_closed(self):
        with patch.object(planner, "_price_usd", side_effect=RuntimeError("no price")), patch.object(
            planner, "_best_route_quote"
        ) as quote:
            with self.assertRaises(RuntimeError):
                planner._debt_price_usd(None, None, planner.WMATIC, 18)
        quote.assert_not_called()


if __name__ == "__main__":
    unittest.main()
