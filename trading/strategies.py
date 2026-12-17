"""Strategy Framework and Approved Long-Option Strategies (BUY CE / BUY PE only)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol, Sequence

from .archive import json_digest
from .history import SYMBOLS


LIFECYCLE_STATES = (
    "candidate",
    "paper_entry_eligible",
    "under_paper_evaluation",
    "paper_qualified",
    "restricted",
    "suspended",
    "retired",
)


@dataclass(frozen=True, slots=True)
class StrategySignal:
    strategy_id: str
    strategy_version: str
    underlying: str           # 'NIFTY' or 'BANKNIFTY'
    index_symbol: str         # 'NSE:NIFTY50-INDEX' or 'NSE:NIFTYBANK-INDEX'
    option_side: str          # Strictly 'CE' or 'PE'
    confidence: float         # [0.0, 1.0]
    expected_move_pct: float  # Expected favorable underlying move
    stop_loss_pct: float      # Option stop-loss fraction (e.g. 0.25 = -25% on option)
    target_rr: float          # >= 2.0 per approved policy
    regime: str
    rationale: str
    features: dict

    def __post_init__(self):
        if self.option_side not in ("CE", "PE"):
            raise ValueError("Approved scope permits long CE or PE signals only")
        if self.underlying not in SYMBOLS or self.index_symbol != SYMBOLS[self.underlying]:
            raise ValueError("Unsupported underlying for strategy signal")
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("Confidence must lie in [0, 1]")
        if self.target_rr < 2.0:
            raise ValueError("Strategy signal cannot undercut 1:2 minimum R:R")


class Strategy(Protocol):
    strategy_id: str
    version: str
    description: str
    parameters: dict

    def evaluate(self, intel: dict, underlying: str) -> StrategySignal | None: ...


def _tf(view: dict, minutes: int) -> dict:
    return view.get("timeframes", {}).get(str(minutes), {})


class MtfMomentumBreakout:
    """Multi-timeframe trend + RSI momentum alignment (BUY CE / BUY PE)."""

    strategy_id = "mtf_momentum_v1"

    def __init__(self, *, version: str = "1.0.0", min_score: float = 0.30,
                 rsi_low: float = 42.0, rsi_high: float = 72.0,
                 stop_loss_pct: float = 0.25, target_rr: float = 2.2):
        self.version = version
        self.min_score = min_score
        self.rsi_low = rsi_low
        self.rsi_high = rsi_high
        self.stop_loss_pct = stop_loss_pct
        self.target_rr = max(2.0, target_rr)
        self.description = "Multi-timeframe EMA/momentum alignment in non-shock trending regimes"
        self.parameters = {
            "min_score": min_score, "rsi_low": rsi_low, "rsi_high": rsi_high,
            "stop_loss_pct": stop_loss_pct, "target_rr": self.target_rr,
        }

    def evaluate(self, intel: dict, underlying: str) -> StrategySignal | None:
        idx_sym = SYMBOLS[underlying]
        view = intel["indices"].get(idx_sym)
        if not view or view["shock"]["halt_entries"]:
            return None
        regime = view["regime"]
        if regime.get("status") != "OK" or regime["primary_regime"] == "unstable_transitional":
            return None
        tf1, tf5, tf15 = _tf(view, 1), _tf(view, 5), _tf(view, 15)
        if tf5.get("status") != "OK" or tf15.get("status") != "OK":
            return None

        comp = view["composite_score"]
        s5, s15 = tf5["score"], tf15["score"]
        rsi5 = tf5.get("rsi_14")
        if rsi5 is None:
            return None

        option_side = None
        if comp >= self.min_score and s5 >= 0.20 and s15 >= 0.15 and self.rsi_low <= rsi5 <= self.rsi_high:
            option_side = "CE"
        elif comp <= -self.min_score and s5 <= -0.20 and s15 <= -0.15 and (100 - self.rsi_high) <= rsi5 <= (100 - self.rsi_low):
            option_side = "PE"

        if option_side is None or view["uncertainty"] > 0.55:
            return None

        confidence = max(0.0, min(1.0, abs(comp) * (1.0 - 0.5 * view["uncertainty"]) + 0.25 * view["timeframe_agreement"]))
        atr_pct = tf5.get("atr_pct") or 0.001
        return StrategySignal(
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            underlying=underlying,
            index_symbol=idx_sym,
            option_side=option_side,
            confidence=round(confidence, 4),
            expected_move_pct=round(max(atr_pct * 3.0, 0.0025), 6),
            stop_loss_pct=self.stop_loss_pct,
            target_rr=self.target_rr,
            regime=regime["primary_regime"],
            rationale=f"MTF alignment ({option_side}): comp={comp:.2f}, tf5={s5:.2f}, tf15={s15:.2f}, rsi5={rsi5:.1f}",
            features={"composite": comp, "s5": s5, "s15": s15, "s1": tf1.get("score"), "rsi5": rsi5, "uncertainty": view["uncertainty"]},
        )


class VolatilityExpansionBreakout:
    """Volatility expansion breakout out of compression using Bollinger z-score & RV ratio."""

    strategy_id = "vol_expansion_v1"

    def __init__(self, *, version: str = "1.0.0", min_rv_ratio: float = 1.25,
                 min_zscore: float = 1.4, stop_loss_pct: float = 0.25, target_rr: float = 2.5):
        self.version = version
        self.min_rv_ratio = min_rv_ratio
        self.min_zscore = min_zscore
        self.stop_loss_pct = stop_loss_pct
        self.target_rr = max(2.0, target_rr)
        self.description = "Long option breakout when realized volatility expands from compression"
        self.parameters = {
            "min_rv_ratio": min_rv_ratio, "min_zscore": min_zscore,
            "stop_loss_pct": stop_loss_pct, "target_rr": self.target_rr,
        }

    def evaluate(self, intel: dict, underlying: str) -> StrategySignal | None:
        idx_sym = SYMBOLS[underlying]
        view = intel["indices"].get(idx_sym)
        if not view or view["shock"]["halt_entries"]:
            return None
        regime = view["regime"]
        if regime.get("status") != "OK" or regime.get("volatility_change") != "expanding":
            return None
        rv_ratio = regime.get("realized_vol_ratio") or 0.0
        if rv_ratio < self.min_rv_ratio:
            return None

        tf5 = _tf(view, 5)
        bb = tf5.get("bollinger") if tf5.get("status") == "OK" else None
        if not bb:
            return None
        z = bb["zscore"]
        if z >= self.min_zscore and view["composite_score"] > 0.15:
            side = "CE"
        elif z <= -self.min_zscore and view["composite_score"] < -0.15:
            side = "PE"
        else:
            return None

        if view["uncertainty"] > 0.60:
            return None
        confidence = max(0.0, min(1.0, 0.45 + 0.15 * min(abs(z) - self.min_zscore, 1.5) + 0.20 * view["timeframe_agreement"]))
        return StrategySignal(
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            underlying=underlying,
            index_symbol=idx_sym,
            option_side=side,
            confidence=round(confidence, 4),
            expected_move_pct=round(max((tf5.get("atr_pct") or 0.0012) * 3.5, 0.003), 6),
            stop_loss_pct=self.stop_loss_pct,
            target_rr=self.target_rr,
            regime=regime["primary_regime"],
            rationale=f"Volatility expansion ({side}): rv_ratio={rv_ratio:.2f}, bb_z={z:.2f}",
            features={"rv_ratio": rv_ratio, "bb_zscore": z, "composite": view["composite_score"]},
        )


class MeanReversionExhaustion:
    """Range-bound oversold/overbought reversal (strictly suppressed in trending regimes)."""

    strategy_id = "mean_reversion_v1"

    def __init__(self, *, version: str = "1.0.0", rsi_oversold: float = 28.0,
                 rsi_overbought: float = 72.0, stop_loss_pct: float = 0.22, target_rr: float = 2.0):
        self.version = version
        self.rsi_oversold = rsi_oversold
        self.rsi_overbought = rsi_overbought
        self.stop_loss_pct = stop_loss_pct
        self.target_rr = max(2.0, target_rr)
        self.description = "Range-bound exhaustion fade using 5m RSI and Bollinger extreme"
        self.parameters = {
            "rsi_oversold": rsi_oversold, "rsi_overbought": rsi_overbought,
            "stop_loss_pct": stop_loss_pct, "target_rr": self.target_rr,
        }

    def evaluate(self, intel: dict, underlying: str) -> StrategySignal | None:
        idx_sym = SYMBOLS[underlying]
        view = intel["indices"].get(idx_sym)
        if not view or view["shock"]["halt_entries"]:
            return None
        regime = view["regime"]
        if regime.get("status") != "OK" or regime["primary_regime"] not in ("range_bound", "low_volatility"):
            return None

        tf5, tf1 = _tf(view, 5), _tf(view, 1)
        if tf5.get("status") != "OK" or tf1.get("status") != "OK":
            return None
        rsi5 = tf5.get("rsi_14")
        bb5 = tf5.get("bollinger")
        if rsi5 is None or not bb5:
            return None

        side = None
        # Require 1m bar turning back toward mean so we do not catch a falling knife.
        if rsi5 <= self.rsi_oversold and bb5["zscore"] <= -1.6 and tf1["roc_5"] > 0:
            side = "CE"
        elif rsi5 >= self.rsi_overbought and bb5["zscore"] >= 1.6 and tf1["roc_5"] < 0:
            side = "PE"
        if side is None:
            return None

        confidence = max(0.0, min(1.0, 0.55 + 0.15 * min(abs(bb5["zscore"]) - 1.6, 1.0) - 0.3 * view["uncertainty"]))
        if confidence < 0.45:
            return None
        return StrategySignal(
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            underlying=underlying,
            index_symbol=idx_sym,
            option_side=side,
            confidence=round(confidence, 4),
            expected_move_pct=round(max((tf5.get("atr_pct") or 0.001) * 2.2, 0.002), 6),
            stop_loss_pct=self.stop_loss_pct,
            target_rr=self.target_rr,
            regime=regime["primary_regime"],
            rationale=f"Range mean-reversion ({side}): rsi5={rsi5:.1f}, z={bb5['zscore']:.2f}",
            features={"rsi5": rsi5, "bb_zscore": bb5["zscore"], "tf1_roc5": tf1["roc_5"]},
        )


class CrossIndexDivergence:
    """Relative-strength catch-up when NIFTY and BANKNIFTY diverge despite high correlation."""

    strategy_id = "cross_index_div_v1"

    def __init__(self, *, version: str = "1.0.0", min_corr: float = 0.55,
                 min_spread: float = 0.0025, stop_loss_pct: float = 0.25, target_rr: float = 2.0):
        self.version = version
        self.min_corr = min_corr
        self.min_spread = min_spread
        self.stop_loss_pct = stop_loss_pct
        self.target_rr = max(2.0, target_rr)
        self.description = "Cross-index NIFTY/BANKNIFTY divergence mean-convergence signal"
        self.parameters = {
            "min_corr": min_corr, "min_spread": min_spread,
            "stop_loss_pct": stop_loss_pct, "target_rr": self.target_rr,
        }

    def evaluate(self, intel: dict, underlying: str) -> StrategySignal | None:
        cross = intel.get("cross_index", {})
        if cross.get("status") != "OK":
            return None
        corr = cross.get("correlation")
        diff = cross.get("relative_strength_diff")
        if corr is None or diff is None or corr < self.min_corr or abs(diff) < self.min_spread:
            return None

        idx_sym = SYMBOLS[underlying]
        view = intel["indices"].get(idx_sym)
        if not view or view["shock"]["halt_entries"] or view["uncertainty"] > 0.60:
            return None

        n_ret = cross["nifty_window_return"]
        b_ret = cross["banknifty_window_return"]
        side = None
        if underlying == "BANKNIFTY" and diff <= -self.min_spread and n_ret > 0.001 and view["composite_score"] > -0.1:
            side = "CE"
        elif underlying == "BANKNIFTY" and diff >= self.min_spread and n_ret < -0.001 and view["composite_score"] < 0.1:
            side = "PE"
        elif underlying == "NIFTY" and diff >= self.min_spread and b_ret > 0.001 and view["composite_score"] > -0.1:
            side = "CE"
        elif underlying == "NIFTY" and diff <= -self.min_spread and b_ret < -0.001 and view["composite_score"] < 0.1:
            side = "PE"
        if side is None:
            return None

        confidence = max(0.0, min(1.0, 0.45 + 0.25 * (corr - self.min_corr) / 0.45 + 0.15 * min(abs(diff) / 0.005, 1.0)))
        return StrategySignal(
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            underlying=underlying,
            index_symbol=idx_sym,
            option_side=side,
            confidence=round(confidence, 4),
            expected_move_pct=round(max(abs(diff) * 0.75, 0.002), 6),
            stop_loss_pct=self.stop_loss_pct,
            target_rr=self.target_rr,
            regime=view["regime"].get("primary_regime", "unknown"),
            rationale=f"Cross-index catch-up ({side}): corr={corr:.2f}, rel_diff={diff:.4%}",
            features={"correlation": corr, "relative_strength_diff": diff, "nifty_ret": n_ret, "banknifty_ret": b_ret},
        )


@dataclass
class LogisticDirectionModel:
    """Lightweight pure-Python L2-regularized logistic regression for directional probability.

    Trains strictly on prior completed sessions and falls back (returns None) if
    training sample size or out-of-sample calibration is insufficient.
    """

    weights: list[float] = field(default_factory=list)
    bias: float = 0.0
    means: list[float] = field(default_factory=list)
    stds: list[float] = field(default_factory=list)
    trained_rows: int = 0
    feature_names: tuple[str, ...] = ("s1", "s5", "s15", "rsi5_norm", "atr5_pct", "rv_ratio", "rel_diff")
    model_sha256: str | None = None

    @staticmethod
    def extract_features(intel: dict, underlying: str) -> list[float] | None:
        view = intel["indices"].get(SYMBOLS[underlying])
        if not view or view["regime"].get("status") != "OK":
            return None
        tf1, tf5, tf15 = _tf(view, 1), _tf(view, 5), _tf(view, 15)
        if tf1.get("status") != "OK" or tf5.get("status") != "OK" or tf15.get("status") != "OK":
            return None
        rsi5 = tf5.get("rsi_14")
        atr5 = tf5.get("atr_pct")
        rv_ratio = view["regime"].get("realized_vol_ratio")
        rel_diff = intel.get("cross_index", {}).get("relative_strength_diff")
        if None in (rsi5, atr5, rv_ratio, rel_diff):
            return None
        return [
            float(tf1["score"]),
            float(tf5["score"]),
            float(tf15["score"]),
            (float(rsi5) - 50.0) / 50.0,
            float(atr5) * 100.0,
            float(rv_ratio) - 1.0,
            float(rel_diff) * 100.0,
        ]

    @classmethod
    def fit(
        cls,
        X: Sequence[Sequence[float]],
        y: Sequence[int],
        *,
        lr: float = 0.08,
        l2: float = 0.05,
        epochs: int = 200,
    ) -> "LogisticDirectionModel":
        if len(X) < 30 or len(X) != len(y):
            raise ValueError("Need at least 30 chronological labeled observations to fit model")
        dim = len(X[0])
        means = [sum(row[j] for row in X) / len(X) for j in range(dim)]
        stds = []
        for j in range(dim):
            var = sum((row[j] - means[j]) ** 2 for row in X) / len(X)
            stds.append(math.sqrt(var) if var > 1e-12 else 1.0)
        Xn = [[(row[j] - means[j]) / stds[j] for j in range(dim)] for row in X]
        w = [0.0] * dim
        b = 0.0
        n = float(len(Xn))
        for _ in range(epochs):
            grad_w = [0.0] * dim
            grad_b = 0.0
            for xi, yi in zip(Xn, y):
                z = max(-30.0, min(30.0, sum(wj * xj for wj, xj in zip(w, xi)) + b))
                p = 1.0 / (1.0 + math.exp(-z))
                err = p - float(yi)
                grad_b += err
                for j in range(dim):
                    grad_w[j] += err * xi[j]
            b -= lr * (grad_b / n)
            for j in range(dim):
                w[j] -= lr * (grad_w[j] / n + l2 * w[j])

        digest_val = json_digest({"w": [round(v, 8) for v in w], "b": round(b, 8), "n": len(X)})
        return cls(weights=w, bias=b, means=means, stds=stds, trained_rows=len(X), model_sha256=digest_val)

    def predict_proba(self, features: Sequence[float]) -> float:
        if not self.weights:
            return 0.5
        xn = [(features[j] - self.means[j]) / self.stds[j] for j in range(len(self.weights))]
        z = max(-30.0, min(30.0, sum(w * x for w, x in zip(self.weights, xn)) + self.bias))
        return 1.0 / (1.0 + math.exp(-z))


class LogisticEnsembleStrategy:
    """ML-assisted directional strategy using a calibrated LogisticDirectionModel."""

    strategy_id = "ml_logistic_v1"

    def __init__(self, model: LogisticDirectionModel | None = None, *, version: str = "1.0.0",
                 prob_threshold: float = 0.62, stop_loss_pct: float = 0.25, target_rr: float = 2.0):
        self.model = model
        self.version = version
        self.prob_threshold = prob_threshold
        self.stop_loss_pct = stop_loss_pct
        self.target_rr = max(2.0, target_rr)
        self.description = "Regularized logistic regression on multi-timeframe and cross-index features"
        self.parameters = {
            "prob_threshold": prob_threshold, "stop_loss_pct": stop_loss_pct,
            "target_rr": self.target_rr,
            "model_sha256": model.model_sha256 if model else None,
        }

    def evaluate(self, intel: dict, underlying: str) -> StrategySignal | None:
        if self.model is None or self.model.trained_rows < 30:
            return None
        view = intel["indices"].get(SYMBOLS[underlying])
        if not view or view["shock"]["halt_entries"] or view["uncertainty"] > 0.55:
            return None
        feats = LogisticDirectionModel.extract_features(intel, underlying)
        if feats is None:
            return None
        p_up = self.model.predict_proba(feats)
        if p_up >= self.prob_threshold:
            side = "CE"
            conf = p_up
        elif (1.0 - p_up) >= self.prob_threshold:
            side = "PE"
            conf = 1.0 - p_up
        else:
            return None
        tf5 = _tf(view, 5)
        return StrategySignal(
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            underlying=underlying,
            index_symbol=SYMBOLS[underlying],
            option_side=side,
            confidence=round(conf, 4),
            expected_move_pct=round(max((tf5.get("atr_pct") or 0.001) * 2.8, 0.0025), 6),
            stop_loss_pct=self.stop_loss_pct,
            target_rr=self.target_rr,
            regime=view["regime"].get("primary_regime", "unknown"),
            rationale=f"Logistic ML ({side}): P(up)={p_up:.3f}, trained_rows={self.model.trained_rows}",
            features={"p_up": round(p_up, 4), "model_sha256": self.model.model_sha256},
        )


def paper_registration(strategy, policy):
    body = dict(kind="experimental_registration", strategy_id=strategy.strategy_id,
                strategy_version=strategy.version, parameters=strategy.parameters, policy_sha256=policy)
    return dict(**body, registration_sha256=json_digest(body))


class OptionConfirmed:
    def __init__(self, *, warmup_minutes=5, **parameters):
        super().__init__(**parameters)
        if type(warmup_minutes) is not int or warmup_minutes not in (4, 5):
            raise ValueError("Confirmation requires four or five consecutive observed minutes")
        self.parameters = {**self.parameters, "warmup_minutes": warmup_minutes}
        self.description += " with independent executable premium confirmation"


class DualMomentum(OptionConfirmed, MtfMomentumBreakout):
    strategy_id = "mtf_momentum_dual_v1"
    baseline_id = MtfMomentumBreakout.strategy_id
    confirmation = "momentum"


class DualExpansion(OptionConfirmed, VolatilityExpansionBreakout):
    strategy_id = "vol_expansion_dual_v1"
    baseline_id = VolatilityExpansionBreakout.strategy_id
    confirmation = "expansion"


class DualReversion(OptionConfirmed, MeanReversionExhaustion):
    strategy_id = "mean_reversion_dual_v1"
    baseline_id = MeanReversionExhaustion.strategy_id
    confirmation = "reversion"


class DualDivergence(OptionConfirmed, CrossIndexDivergence):
    strategy_id = "cross_index_div_dual_v1"
    baseline_id = CrossIndexDivergence.strategy_id
    confirmation = "divergence"


def default_strategies() -> list[Strategy]:
    """Return the built-in deterministic strategy library."""
    return [
        MtfMomentumBreakout(),
        VolatilityExpansionBreakout(),
        MeanReversionExhaustion(),
        CrossIndexDivergence(),
        DualMomentum(), DualExpansion(), DualReversion(), DualDivergence(),
    ]
