"""Unit tests for the North Pier signal and sizing logic (no network)."""

import math
import unittest

import bot


def ramp(start: float, hourly: float, hours: int = 72) -> list[float]:
    return [start * (1.0 + hourly) ** i for i in range(hours)]


class ScoreTests(unittest.TestCase):
    def test_uptrend_scores_positive(self):
        s = bot.score_coin(ramp(100.0, 0.001))
        self.assertGreater(s["drift24"], 0.02)
        self.assertGreater(s["score"], 0)

    def test_downtrend_scores_negative(self):
        s = bot.score_coin(ramp(100.0, -0.001))
        self.assertLess(s["drift24"], -0.02)
        self.assertLess(s["score"], 0)

    def test_flat_market_has_zero_drift(self):
        s = bot.score_coin([50.0] * 72)
        self.assertAlmostEqual(s["drift24"], 0.0)
        self.assertGreater(s["vol"], 0)


class BasketTests(unittest.TestCase):
    def scores(self, **drifts):
        out = {}
        for coin, drift in drifts.items():
            hourly = (1.0 + drift) ** (1.0 / 24.0) - 1.0
            out[coin] = bot.score_coin(ramp(100.0, hourly))
        return out

    def test_clear_uptrend_goes_long(self):
        picks = bot.choose_basket(self.scores(BTC=0.03, ETH=0.01, SOL=-0.005))
        self.assertTrue(picks)
        self.assertTrue(all(p["side"] == 1 for p in picks))
        self.assertIn("BTC", [p["coin"] for p in picks])

    def test_deep_slide_shorts_small(self):
        picks = bot.choose_basket(self.scores(BTC=-0.04, ETH=-0.03, SOL=0.0))
        self.assertTrue(picks)
        self.assertTrue(all(p["side"] == -1 for p in picks))
        self.assertLessEqual(len(picks), 2)

    def test_quiet_market_holds_strongest_tiny_long(self):
        picks = bot.choose_basket(self.scores(BTC=0.001, ETH=-0.001, SOL=0.0))
        self.assertEqual(len(picks), 2)
        self.assertTrue(all(p["side"] == 1 for p in picks))
        self.assertTrue(all(p["factor"] < 1.0 for p in picks))

    def test_weights_sum_to_one(self):
        picks = bot.choose_basket(
            self.scores(BTC=0.03, ETH=0.02, SOL=0.015, HYPE=0.01))
        self.assertAlmostEqual(sum(p["weight"] for p in picks), 1.0)

    def test_gross_cap_is_small_fraction_of_equity(self):
        self.assertLessEqual(bot.GROSS_CAP_USD, 8000.0)
        self.assertLessEqual(bot.GROSS_FRACTION, 0.08)
        self.assertGreaterEqual(
            bot.CHUNKS_PER_NAME * 4, bot.MIN_ENTER_ORDERS)


class SymbolTests(unittest.TestCase):
    def test_only_perp_symbols(self):
        for coin in bot.COINS:
            self.assertTrue(bot.symbol_of(coin).endswith("-PERP.HYPERLIQUID"))

    def test_exit_bands_are_tight(self):
        self.assertEqual(bot.TAKE_PROFIT, 0.02)
        self.assertEqual(bot.STOP_LOSS, -0.015)
        self.assertLess(abs(bot.DAY_FLOOR), abs(bot.DAY_CEILING))
        self.assertTrue(math.isfinite(bot.DAY_FLOOR))


if __name__ == "__main__":
    unittest.main()
