from datetime import datetime, timedelta, timezone
from unittest import TestCase

from trading.option_confirmation import PremiumHistory, confirm
from trading.strategies import default_strategies


class PremiumTests(TestCase):
    def setUp(self):
        self.start = datetime(2026, 12, 17, 5, tzinfo=timezone.utc)
        self.history = PremiumHistory()

    def quote(self, i, value, **changes):
        at = self.start + timedelta(minutes=i)
        row = dict(symbol="NSE:NIFTYTESTCE", side="CE", strike=20000, expiry="2026-12-24", fy_token="123",
                   master_sha256="a"*64, bid=value, ask=value+.05, bid_qty=65, ask_qty=65,
                   observed_at_utc=at.isoformat()) | changes
        return self.history.observe(at, {"NIFTY": dict(contracts=[row])})["NIFTY"]["contracts"][0]

    def test_variants_preserve_baseline_parameters_and_confirm_independently(self):
        library = default_strategies()
        self.assertEqual(len({s.strategy_id for s in library}), 8)
        for baseline, dual in zip(library[:4], library[4:]):
            self.assertEqual(dual.baseline_id, baseline.strategy_id)
            self.assertEqual(dual.parameters, baseline.parameters | dict(warmup_minutes=5))
            prices = [42, 39, 38, 38, 39] if dual.confirmation == "reversion" else [38, 39, 40, 41, 42]
            samples = [(p, p+.05) for p in prices]
            self.assertTrue(confirm(dual.confirmation, samples, dual.parameters)["passed"])
            self.assertFalse(confirm(dual.confirmation, [(p,p+.05) for p in range(45,40,-1)], dual.parameters)["passed"])
            self.assertFalse(confirm(dual.confirmation, samples[:-1], dual.parameters)["passed"])

    def test_isolation_continuity_and_future_receipts(self):
        for i in range(5):
            observed = self.quote(i, 38+i)
        for key, value in (("expiry", "2026-12-31"), ("strike", 20100), ("fy_token", "124"),
                           ("symbol", "NSE:NIFTYOTHERCE"), ("master_sha256", "b"*64)):
            self.assertEqual(len(self.quote(4, 42, **{key:value})["premium_samples"]), 1)
        self.assertEqual(len(self.quote(4, 42)["premium_samples"]), 5)
        self.assertNotIn("premium_samples", self.quote(5, 43, observed_at_utc=(self.start+timedelta(minutes=6)).isoformat()))
        self.assertEqual(len(self.quote(6, 44)["premium_samples"]), 1)
        self.assertEqual(observed["premium_samples"][-1][0], 42)

    def test_isolated_portfolio_completed_limit_and_unresolved_exit(self):
        from decimal import Decimal
        from trading.history import SYMBOLS
        from trading.shadow_research import portfolio_tick

        quote = dict(symbol="CE", fy_token="f", master_sha256="m", bid=24.95, ask=25, bid_qty=65)
        plan = dict(option_symbol="CE", underlying="NIFTY", lot_size=65, lots=1, stop_bid="20",
                    target_bid="40", planned_loss_inr="410")
        intel = dict(indices={SYMBOLS["NIFTY"]: dict(regime=dict(primary_regime="trend"))})
        books, quotes = {"NIFTY": {}}, {"CE": quote}
        book = {}
        def tick(minute, q):
            return portfolio_tick(self.start + timedelta(minutes=minute), book, default_strategies()[0],
                                  intel, books, q, {"selected_opportunity": plan})
        for minute in (0, 3, 6):
            tick(minute, quotes)
            self.assertIsNotNone(book["position"])
            tick(minute+1, {})
            self.assertEqual(book["status"], "unresolved_exit_evidence")
            tick(minute+2, {"CE": quote | dict(bid=40, ask=40.05)})
        tick(9, quotes)
        self.assertIsNone(book["position"])
        self.assertEqual(book["completed_today"], 3)
        self.assertGreater(Decimal(book["net"]), 0)
        self.assertTrue(all(Decimal(t["costs_inr"]) > 0 for t in book["trades"]))

    def test_replay_uses_same_confirmed_alternative_as_forward(self):
        from trading.backtester import run_backtest
        from trading.indicators import build_market_intelligence
        from trading.opportunity import score_opportunities
        from trading.strategies import DualExpansion, VolatilityExpansionBreakout
        from test_resilience import simulated

        nifty, bank, _ = simulated()
        baseline, dual = VolatilityExpansionBreakout(), DualExpansion()
        series = {}
        result = []
        # Quotes expand only on the farther strike at the first underlying signal.
        for i, bar in enumerate(nifty):
            at = bar.available_at_utc
            rows = []
            for symbol, strike in (("NSE:NIFTYNEARCE", 24050), ("NSE:NIFTYFARCE", 24200)):
                ask = 25 if strike == 24050 else 25 + (i % 12) * .2
                q = dict(symbol=symbol, strike=strike, side="CE", bid=round(ask-.05, 2), ask=round(ask,2),
                         fy_token=str(strike), master_sha256="a"*64, expiry="2026-03-31", lot_size=65,
                         ask_qty=130, bid_qty=130, observed_at_utc=at.isoformat())
                rows.append(q)
                series.setdefault(symbol, {})[at] = q
            chains = self.history.observe(at, {"NIFTY": dict(contracts=rows)})
            intel = build_market_intelligence(nifty[:i+1], bank[:i+1], at)
            def score(s):
                return score_opportunities(as_of=at, intel=intel, strategies=[s], option_chains=chains)["selected_opportunity"]
            sel = score(dual)
            if sel:
                result.append((at, sel))
                self.assertEqual(score(baseline)["option_symbol"], "NSE:NIFTYNEARCE")
                # Both variants can select the farther strike when it is the only offer.
                shared = chains["NIFTY"]["contracts"][1]
                for ordering in ([dual, baseline], [baseline, dual]):
                    decision = score_opportunities(as_of=at, intel=intel, strategies=ordering,
                                                   option_chains={"NIFTY": dict(contracts=[shared])})
                    self.assertEqual(decision["selected_opportunity"]["strategy_id"], dual.strategy_id)
                    self.assertIn("stable_identity_tiebreak", [r["reason"] for r in decision["rejected_alternatives"]])
        self.assertTrue(result)
        at, sel = result[0]
        self.assertEqual(sel["option_symbol"], "NSE:NIFTYFARCE")
        later = next(k for k in series[sel["option_symbol"]] if k > at)
        series[sel["option_symbol"]][later].update(bid=80, ask=80.05)
        replay = run_backtest(dual, nifty, bank, option_series=series)
        self.assertEqual(replay["trades"][0]["entry_time_utc"], at.isoformat())
        self.assertEqual(replay["trades"][0]["option_symbol"], sel["option_symbol"])
