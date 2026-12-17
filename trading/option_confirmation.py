"""Minute-sampled executable quotes for contract-specific confirmation."""
from datetime import datetime, timedelta
from math import isfinite

MINUTE = timedelta(minutes=1)
IDENTITY = ("symbol", "side", "strike", "expiry", "fy_token", "master_sha256")


class PremiumHistory:
    """Keep first receipts per minute and discard discontinuous or expired histories."""

    def __init__(self):
        self.samples = {}

    def observe(self, at, chains):
        minute = at.replace(second=0, microsecond=0)
        self.samples = {k: v for k, v in self.samples.items() if minute - MINUTE <= v[-1][0] <= minute}
        result = {}
        for name, chain in chains.items():
            book = result[name] = dict(chain)
            for field in ("contracts", "exit_marks"):
                book[field] = []
                for row in chain.get(field, []):
                    row = dict(row)
                    row.pop("premium_samples", None)
                    book[field].append(row)
                    identity = tuple(row.get(k) for k in IDENTITY)
                    if not all(identity) or chain.get("is_proxy") or row.get("is_proxy"):
                        continue
                    try:
                        stamp = datetime.fromisoformat(row.get("observed_at_utc") or chain["observed_at_utc"])
                        bid, ask = float(row["bid"]), float(row["ask"])
                        if not (minute <= stamp <= at and 0 < bid <= ask and isfinite(ask)
                                and row["bid_qty"] > 0 and row["ask_qty"] > 0):
                            continue
                    except (KeyError, ValueError, TypeError):
                        continue
                    samples = self.samples.setdefault((name, *identity), [])
                    if not samples or samples[-1][0] != minute:
                        samples.append((minute, bid, ask))
                        del samples[:-5]
                    if samples[-1][1:] == (bid, ask):
                        row["premium_samples"] = [s[1:] for s in samples]
        return result


def confirm(kind, samples, config):
    required = config["warmup_minutes"]
    if len(samples) < required:
        return dict(passed=False, reason="insufficient_option_history", observed=len(samples), required=required)
    bids, asks = zip(*samples[-required:])
    mid = [(a+b)/2 for a, b in zip(asks, bids)]
    spreads = [a-b for a, b in zip(asks, bids)]
    if kind == "momentum":
        checks = dict(executable_gain=bids[-1] > asks[0], premium_rising=mid[-1] > mid[-2] > mid[-3])
    elif kind == "expansion":
        checks = dict(executable_breakout=bids[-1] > max(asks[:-1]),
                      spread_stable=spreads[-1] <= max(spreads[:-1]) + 1e-8)
    elif kind == "reversion":
        checks = dict(prior_decline=min(mid[1:-1]) < mid[0], bid_recovery=bids[-1] > asks[-2],
                      trough_held=mid[-2] >= mid[-3])
    elif kind == "divergence":
        checks = dict(executable_gain=bids[-1] > asks[0], bid_supported=bids[-1] >= bids[-2])
    else:
        raise ValueError("Unknown premium confirmation rule")
    passed = all(checks.values())
    return dict(passed=passed, reason="confirmed" if passed else "option_confirmation_failed", checks=checks, observed=len(samples),
                required=required, midpoint_return=mid[-1]/mid[0]-1, sampled_bids=list(bids), sampled_asks=list(asks))
