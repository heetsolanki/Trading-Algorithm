"""Market Intelligence Engine: multi-timeframe indicators, regimes, cross-index signals, and shock detection."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Sequence

from .history import IST
from .schedule import REGULAR_OPEN


SUPPORTED_TIMEFRAMES = (1, 3, 5, 15, 30)


@dataclass(frozen=True, slots=True)
class Bar:
    start_utc: datetime
    available_at_utc: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int = 0


def parse_bars(events: Sequence[dict], symbol: str | None = None) -> list[Bar]:
    """Convert replay or archived candle dicts into sorted Bar objects."""
    bars: list[Bar] = []
    for ev in events:
        if symbol is not None and ev.get("symbol") != symbol:
            continue
        start = ev["start_utc"] if isinstance(ev["start_utc"], datetime) else datetime.fromisoformat(ev["start_utc"])
        avail = (
            ev["available_at_utc"]
            if isinstance(ev["available_at_utc"], datetime)
            else datetime.fromisoformat(ev["available_at_utc"])
        )
        bars.append(
            Bar(
                start_utc=start.astimezone(timezone.utc),
                available_at_utc=avail.astimezone(timezone.utc),
                open=float(ev["open"]),
                high=float(ev["high"]),
                low=float(ev["low"]),
                close=float(ev["close"]),
                volume=int(ev.get("volume", 0) or 0),
            )
        )
    bars.sort(key=lambda b: b.start_utc)
    return bars


def aggregate_bars(bars_1m: Sequence[Bar], bar_minutes: int) -> list[Bar]:
    """Aggregate consecutive 1-minute bars within each IST session into complete N-minute bars."""
    if bar_minutes not in SUPPORTED_TIMEFRAMES:
        raise ValueError(f"Unsupported timeframe: {bar_minutes}")
    if bar_minutes == 1:
        return list(bars_1m)
    by_session: dict[str, list[Bar]] = {}
    for bar in bars_1m:
        day = bar.start_utc.astimezone(IST).date().isoformat()
        by_session.setdefault(day, []).append(bar)

    width_sec = bar_minutes * 60
    result: list[Bar] = []
    for _, day_bars in sorted(by_session.items()):
        day_bars.sort(key=lambda b: b.start_utc)
        day = day_bars[0].start_utc.astimezone(IST).date()
        open_ts = int(datetime.combine(day, REGULAR_OPEN, IST).timestamp())
        buckets: dict[int, list[Bar]] = {}
        for bar in day_bars:
            ts = int(bar.start_utc.timestamp())
            bucket = ts - ((ts - open_ts) % width_sec)
            buckets.setdefault(bucket, []).append(bar)
        for bucket in sorted(buckets):
            group = buckets[bucket]
            if len(group) != bar_minutes:
                continue
            # Verify consecutive 1-minute spacing so gaps never silently merge across time.
            expected = [bucket + i * 60 for i in range(bar_minutes)]
            if [int(b.start_utc.timestamp()) for b in group] != expected:
                continue
            start_dt = datetime.fromtimestamp(bucket, timezone.utc)
            avail_dt = max(start_dt + timedelta(minutes=bar_minutes), group[-1].available_at_utc)
            result.append(
                Bar(
                    start_utc=start_dt,
                    available_at_utc=avail_dt,
                    open=group[0].open,
                    high=max(b.high for b in group),
                    low=min(b.low for b in group),
                    close=group[-1].close,
                    volume=sum(b.volume for b in group),
                )
            )
    return result


def sma(values: Sequence[float], period: int) -> float | None:
    if period <= 0 or len(values) < period:
        return None
    return sum(values[-period:]) / period


def ema_series(values: Sequence[float], period: int) -> list[float]:
    if period <= 0 or not values:
        return []
    alpha = 2.0 / (period + 1)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(alpha * float(v) + (1.0 - alpha) * out[-1])
    return out


def rsi(closes: Sequence[float], period: int = 14) -> float | None:
    if period <= 0 or len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas[:period]]
    losses = [max(-d, 0.0) for d in deltas[:period]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    for d in deltas[period:]:
        gain = max(d, 0.0)
        loss = max(-d, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0.0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def atr(bars: Sequence[Bar], period: int = 14) -> float | None:
    if period <= 0 or len(bars) < period + 1:
        return None
    trs: list[float] = []
    for i in range(1, len(bars)):
        prev_close = bars[i - 1].close
        b = bars[i]
        tr = max(b.high - b.low, abs(b.high - prev_close), abs(b.low - prev_close))
        trs.append(tr)
    val = sum(trs[:period]) / period
    for tr in trs[period:]:
        val = (val * (period - 1) + tr) / period
    return val


def bollinger_bands(closes: Sequence[float], period: int = 20, num_std: float = 2.0) -> dict | None:
    if period <= 1 or len(closes) < period:
        return None
    window = closes[-period:]
    mid = sum(window) / period
    var = sum((x - mid) ** 2 for x in window) / (period - 1)
    sd = math.sqrt(var)
    upper = mid + num_std * sd
    lower = mid - num_std * sd
    width_pct = ((upper - lower) / mid) if mid > 0 else 0.0
    zscore = ((closes[-1] - mid) / sd) if sd > 0 else 0.0
    return {
        "middle": round(mid, 4),
        "upper": round(upper, 4),
        "lower": round(lower, 4),
        "std": round(sd, 6),
        "width_pct": round(width_pct, 6),
        "zscore": round(zscore, 4),
    }


def realized_vol(closes: Sequence[float], window: int = 15) -> float | None:
    if len(closes) < window + 1:
        return None
    sub = closes[-(window + 1):]
    log_rets = [math.log(sub[i] / sub[i - 1]) for i in range(1, len(sub)) if sub[i - 1] > 0 and sub[i] > 0]
    if len(log_rets) < 2:
        return None
    mean = sum(log_rets) / len(log_rets)
    var = sum((r - mean) ** 2 for r in log_rets) / (len(log_rets) - 1)
    return math.sqrt(var)


def analyze_timeframe(bars: Sequence[Bar], timeframe_minutes: int) -> dict:
    """Compute indicators and directional bias for a single timeframe."""
    if len(bars) < 5:
        return {
            "timeframe_minutes": timeframe_minutes,
            "status": "INSUFFICIENT DATA",
            "bar_count": len(bars),
            "direction": "neutral",
            "score": 0.0,
        }
    closes = [b.close for b in bars]
    last_close = closes[-1]
    fast_ema = ema_series(closes, min(9, len(closes)))[-1]
    slow_ema = ema_series(closes, min(21, len(closes)))[-1]
    rsi_val = rsi(closes, period=min(14, len(closes) - 1))
    atr_val = atr(bars, period=min(14, len(bars) - 1))
    bb = bollinger_bands(closes, period=min(20, len(closes)))
    roc_5 = (closes[-1] / closes[-min(6, len(closes))] - 1.0) if closes[-min(6, len(closes))] > 0 else 0.0

    # Trend score in [-1, 1] from EMA separation normalized by ATR (or close) and recent ROC.
    scale = atr_val if (atr_val and atr_val > 0) else max(last_close * 0.001, 1e-6)
    ema_diff_norm = (fast_ema - slow_ema) / scale
    trend_component = math.tanh(ema_diff_norm * 0.6)
    mom_component = math.tanh(roc_5 / 0.003)
    rsi_component = ((rsi_val - 50.0) / 50.0) if rsi_val is not None else 0.0
    score = max(-1.0, min(1.0, 0.5 * trend_component + 0.3 * mom_component + 0.2 * rsi_component))

    if score >= 0.20:
        direction = "bullish"
    elif score <= -0.20:
        direction = "bearish"
    else:
        direction = "neutral"

    return {
        "timeframe_minutes": timeframe_minutes,
        "status": "OK",
        "bar_count": len(bars),
        "last_available_at_utc": bars[-1].available_at_utc.isoformat(),
        "close": round(last_close, 4),
        "ema_fast": round(fast_ema, 4),
        "ema_slow": round(slow_ema, 4),
        "rsi_14": round(rsi_val, 2) if rsi_val is not None else None,
        "atr_14": round(atr_val, 4) if atr_val is not None else None,
        "atr_pct": round(atr_val / last_close, 6) if (atr_val is not None and last_close > 0) else None,
        "roc_5": round(roc_5, 6),
        "bollinger": bb,
        "direction": direction,
        "score": round(score, 4),
    }


def classify_regime(bars_1m: Sequence[Bar], tf_views: dict[int, dict]) -> dict:
    """Classify market regime from completed bars and multi-timeframe views."""
    if len(bars_1m) < 31:
        return {
            "status": "INSUFFICIENT DATA",
            "primary_regime": "unknown",
            "volatility_state": "unknown",
            "trend_state": "unknown",
            "required_bars": 31,
            "observed_bars": len(bars_1m),
        }
    closes = [b.close for b in bars_1m]
    rets = [(closes[i] / closes[i - 1] - 1.0) for i in range(1, len(closes)) if closes[i - 1] > 0]
    prev_rv = realized_vol(closes[:-15], window=15) if len(closes) >= 31 else None
    curr_rv = realized_vol(closes, window=15)
    atr_1m = atr(bars_1m, period=14)
    atr_pct = (atr_1m / closes[-1]) if (atr_1m is not None and closes[-1] > 0) else 0.0

    if prev_rv is not None and curr_rv is not None and prev_rv > 0:
        rv_ratio = curr_rv / prev_rv
        if rv_ratio > 1.20:
            vol_change = "expanding"
        elif rv_ratio < 0.80:
            vol_change = "contracting"
        else:
            vol_change = "unchanged"
    else:
        rv_ratio = None
        vol_change = "unknown"

    # Typical NSE index 1m ATR% is ~0.04%–0.08%; >0.12% is elevated, <0.035% is low.
    if atr_pct >= 0.0012 or (curr_rv is not None and curr_rv >= 0.0015):
        vol_level = "high_volatility"
    elif atr_pct <= 0.00035 and (curr_rv is not None and curr_rv <= 0.00045):
        vol_level = "low_volatility"
    else:
        vol_level = "normal_volatility"

    view_5m = tf_views.get(5, {})
    view_15m = tf_views.get(15, {})
    s5 = float(view_5m.get("score", 0.0)) if view_5m.get("status") == "OK" else 0.0
    s15 = float(view_15m.get("score", 0.0)) if view_15m.get("status") == "OK" else 0.0
    s1 = float(tf_views.get(1, {}).get("score", 0.0))

    avg_score = (s1 + s5 + s15) / (1 + int(view_5m.get("status") == "OK") + int(view_15m.get("status") == "OK"))
    # Detect conflicting higher vs lower timeframe signals as transitional.
    if view_5m.get("status") == "OK" and view_15m.get("status") == "OK" and s5 * s15 < -0.06:
        trend_state = "transitional"
    elif avg_score >= 0.25:
        trend_state = "trending_up"
    elif avg_score <= -0.25:
        trend_state = "trending_down"
    else:
        trend_state = "range_bound"

    if vol_level == "high_volatility" and trend_state == "transitional":
        primary = "unstable_transitional"
    elif trend_state in ("trending_up", "trending_down"):
        primary = trend_state
    elif vol_level in ("high_volatility", "low_volatility"):
        primary = vol_level
    else:
        primary = "range_bound"

    return {
        "status": "OK",
        "primary_regime": primary,
        "trend_state": trend_state,
        "volatility_level": vol_level,
        "volatility_change": vol_change,
        "realized_vol_15m": round(curr_rv, 6) if curr_rv is not None else None,
        "realized_vol_ratio": round(rv_ratio, 4) if rv_ratio is not None else None,
        "atr_1m_pct": round(atr_pct, 6),
        "recent_1m_return": round(rets[-1], 6) if rets else None,
    }


def detect_market_shock(
    bars_1m: Sequence[Bar],
    *,
    as_of: datetime | None = None,
    max_stale_seconds: int = 120,
    quote: dict | None = None,
    max_spread_pct: float = 0.025,
) -> dict:
    """Detect sudden price spikes, extreme volatility, stale feeds, or abnormal spreads."""
    reasons: list[str] = []
    severity = "none"

    if not bars_1m:
        return {"severity": "critical", "halt_entries": True, "reasons": ["no_market_bars"]}

    last = bars_1m[-1]
    if as_of is not None:
        age = (as_of.astimezone(timezone.utc) - last.available_at_utc).total_seconds()
        if age > max_stale_seconds:
            reasons.append(f"stale_index_data ({int(age)}s > {max_stale_seconds}s)")
            severity = "critical"

    if len(bars_1m) >= 16:
        atr_val = atr(bars_1m[:-1], period=14)
        bar_range = last.high - last.low
        body_move = abs(last.close - bars_1m[-2].close)
        if atr_val and atr_val > 0:
            spike_ratio = max(bar_range, body_move) / atr_val
            if spike_ratio >= 4.5:
                reasons.append(f"extreme_price_spike ({spike_ratio:.2f}x ATR)")
                severity = "critical"
            elif spike_ratio >= 3.0:
                reasons.append(f"elevated_price_spike ({spike_ratio:.2f}x ATR)")
                if severity == "none":
                    severity = "elevated"

    # Check consecutive gap / missing minute discontinuity in last 10 bars.
    recent = bars_1m[-10:]
    for i in range(1, len(recent)):
        gap_sec = int((recent[i].start_utc - recent[i - 1].start_utc).total_seconds())
        same_day = recent[i].start_utc.astimezone(IST).date() == recent[i - 1].start_utc.astimezone(IST).date()
        if same_day and gap_sec > 60:
            reasons.append(f"intraday_bar_gap ({gap_sec}s)")
            if severity == "none":
                severity = "elevated"

    if quote is not None:
        bid = quote.get("bid")
        ask = quote.get("ask")
        if bid is None or ask is None or bid <= 0 or ask < bid:
            reasons.append("invalid_or_crossed_option_quote")
            severity = "critical"
        else:
            mid = 0.5 * (bid + ask)
            spread_pct = (ask - bid) / mid if mid > 0 else 1.0
            if spread_pct > max_spread_pct:
                reasons.append(f"abnormal_spread ({spread_pct:.2%} > {max_spread_pct:.2%})")
                severity = "critical"

    return {
        "severity": severity,
        "halt_entries": severity == "critical",
        "reasons": reasons,
    }


def analyze_cross_index(nifty_1m: Sequence[Bar], banknifty_1m: Sequence[Bar], window: int = 15) -> dict:
    """Analyze correlation, relative strength, and divergence between NIFTY and BANKNIFTY."""
    n_map = {b.available_at_utc: b for b in nifty_1m}
    b_map = {b.available_at_utc: b for b in banknifty_1m}
    common = sorted(n_map.keys() & b_map.keys())
    if len(common) < window + 1:
        return {
            "status": "INSUFFICIENT DATA",
            "aligned_bars": len(common),
            "correlation": None,
            "relative_strength_diff": None,
            "divergence": "unknown",
        }
    times = common[-(window + 1):]
    n_rets = [n_map[times[i]].close / n_map[times[i - 1]].close - 1.0 for i in range(1, len(times))]
    b_rets = [b_map[times[i]].close / b_map[times[i - 1]].close - 1.0 for i in range(1, len(times))]
    mn = sum(n_rets) / len(n_rets)
    mb = sum(b_rets) / len(b_rets)
    var_n = sum((x - mn) ** 2 for x in n_rets)
    var_b = sum((y - mb) ** 2 for y in b_rets)
    corr = None
    if var_n > 0 and var_b > 0:
        cov = sum((x - mn) * (y - mb) for x, y in zip(n_rets, b_rets))
        corr = cov / math.sqrt(var_n * var_b)

    n_cum = n_map[times[-1]].close / n_map[times[0]].close - 1.0
    b_cum = b_map[times[-1]].close / b_map[times[0]].close - 1.0
    rel_diff = b_cum - n_cum

    if n_cum * b_cum < 0 and abs(rel_diff) >= 0.002:
        divergence = "opposite_direction"
    elif rel_diff >= 0.0025:
        divergence = "banknifty_leading_up"
    elif rel_diff <= -0.0025:
        divergence = "nifty_leading_up"
    else:
        divergence = "aligned"

    return {
        "status": "OK",
        "window_bars": window,
        "aligned_bars": len(common),
        "correlation": round(corr, 4) if corr is not None else None,
        "nifty_window_return": round(n_cum, 6),
        "banknifty_window_return": round(b_cum, 6),
        "relative_strength_diff": round(rel_diff, 6),
        "divergence": divergence,
    }


def _index_intelligence(bars_1m: Sequence[Bar], as_of: datetime, quote: dict | None = None) -> dict:
    visible = [b for b in bars_1m if b.available_at_utc <= as_of.astimezone(timezone.utc)]
    tf_views: dict[int, dict] = {}
    for tf in SUPPORTED_TIMEFRAMES:
        tf_bars = aggregate_bars(visible, tf)
        tf_views[tf] = analyze_timeframe(tf_bars, tf)

    regime = classify_regime(visible, tf_views)
    shock = detect_market_shock(visible, as_of=as_of, quote=quote)

    # Weighted multi-timeframe composite score using available timeframes.
    weights = {1: 0.10, 3: 0.20, 5: 0.30, 15: 0.25, 30: 0.15}
    active = [(weights[tf], tf_views[tf]["score"], tf_views[tf]["direction"])
              for tf in SUPPORTED_TIMEFRAMES if tf_views[tf]["status"] == "OK"]
    if active:
        w_sum = sum(w for w, _, _ in active)
        composite = sum(w * s for w, s, _ in active) / w_sum
        signs = [1 if s > 0.15 else -1 if s < -0.15 else 0 for _, s, _ in active]
        non_zero = [s for s in signs if s != 0]
        if not non_zero:
            agreement = 0.5
        else:
            majority = 1 if sum(non_zero) >= 0 else -1
            agreement = sum(1 for s in signs if s == majority) / len(signs)
    else:
        composite = 0.0
        agreement = 0.0

    # Uncertainty rises when timeframes disagree, regime is transitional, or shock is elevated/critical.
    uncertainty = 1.0 - agreement
    if regime.get("trend_state") == "transitional":
        uncertainty = min(1.0, uncertainty + 0.25)
    if shock["severity"] == "elevated":
        uncertainty = min(1.0, uncertainty + 0.25)
    elif shock["severity"] == "critical":
        uncertainty = 1.0

    directional_prob = max(0.05, min(0.95, 0.5 + 0.35 * composite * (1.0 - 0.5 * uncertainty)))

    return {
        "bar_count_1m": len(visible),
        "latest_close": visible[-1].close if visible else None,
        "latest_available_at_utc": visible[-1].available_at_utc.isoformat() if visible else None,
        "timeframes": {str(tf): tf_views[tf] for tf in SUPPORTED_TIMEFRAMES},
        "regime": regime,
        "shock": shock,
        "composite_score": round(composite, 4),
        "timeframe_agreement": round(agreement, 4),
        "uncertainty": round(uncertainty, 4),
        "bullish_probability": round(directional_prob, 4),
        "bearish_probability": round(1.0 - directional_prob, 4),
        "volume_trust": "excluded_unverified_for_index",
    }


def build_market_intelligence(
    nifty_1m: Sequence[Bar],
    banknifty_1m: Sequence[Bar],
    as_of: datetime,
    *,
    quotes: dict[str, dict] | None = None,
    options_summary: dict | None = None,
) -> dict:
    """Build complete, point-in-time NIFTY & BANKNIFTY Market Intelligence snapshot."""
    if as_of.utcoffset() is None:
        raise ValueError("Market intelligence timestamp must include a UTC offset")
    as_of_utc = as_of.astimezone(timezone.utc)
    n_vis = [b for b in nifty_1m if b.available_at_utc <= as_of_utc]
    b_vis = [b for b in banknifty_1m if b.available_at_utc <= as_of_utc]

    q_map = quotes or {}
    nifty_intel = _index_intelligence(n_vis, as_of_utc, q_map.get("NSE:NIFTY50-INDEX"))
    bank_intel = _index_intelligence(b_vis, as_of_utc, q_map.get("NSE:NIFTYBANK-INDEX"))
    cross = analyze_cross_index(n_vis, b_vis, window=15)

    return {
        "as_of_utc": as_of_utc.isoformat(),
        "indices": {
            "NSE:NIFTY50-INDEX": nifty_intel,
            "NSE:NIFTYBANK-INDEX": bank_intel,
        },
        "cross_index": cross,
        "options_summary": options_summary,
        "halt_entries": nifty_intel["shock"]["halt_entries"] or bank_intel["shock"]["halt_entries"],
    }
