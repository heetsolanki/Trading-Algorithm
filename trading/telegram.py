"""Optional local Telegram Bot API supervision, alerts, commands, and EOD delivery.

Uses HTTPS long polling via `requests` (no webhook, cloud server, or extra framework).
Telegram failures never block or destabilize trading or risk controls.
"""

from __future__ import annotations

import html
import os
import queue
import re
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable

import requests

from .history import IST, SYMBOLS
from .policy import APPROVED_POLICY
from .reporting import export_eod_evidence_json, export_eod_trades_csv


TELEGRAM_API_BASE = "https://api.telegram.org"
MAX_MESSAGE_LEN = 3900
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z0-9]+(?:\s+[^>]*)?>")


def _h(val: Any) -> str:
    """Escape dynamic text for Telegram HTML parse_mode."""
    return html.escape(str(val), quote=False)


def _strip_html(text: str) -> str:
    """Fallback plain-text normalizer if Telegram rejects HTML entities."""
    return html.unescape(_HTML_TAG_RE.sub("", text))


def _pnl_badge(val: Any) -> str:
    try:
        num = Decimal(str(val))
    except Exception:
        return "⚪"
    if num > 0:
        return "🟢"
    if num < 0:
        return "🔴"
    return "⚪"


def _parse_bool(val: str | None) -> bool:
    return (val or "").strip().lower() in ("1", "true", "yes", "on")


def _parse_positive_int(val: str | None) -> int | None:
    text = (val or "").strip()
    if not text:
        return None
    try:
        num = int(text)
    except ValueError:
        return None
    return num if num > 0 else None


@dataclass(frozen=True)
class TelegramConfig:
    enabled: bool
    valid: bool
    bot_token: str = ""
    chat_id: int | None = None
    allowed_user_id: int | None = None
    error: str | None = None

    @classmethod
    def from_env(cls, env: dict[str, str] | os._Environ[str] | None = None) -> "TelegramConfig":
        source = os.environ if env is None else env
        enabled = _parse_bool(source.get("TELEGRAM_ENABLED"))
        token = (source.get("TELEGRAM_BOT_TOKEN") or "").strip()
        raw_chat = (source.get("TELEGRAM_CHAT_ID") or "").strip()
        raw_user = (source.get("TELEGRAM_ALLOWED_USER_ID") or "").strip()

        if not enabled:
            return cls(enabled=False, valid=True)

        if not token or ":" not in token or not token.isascii() or any(c.isspace() for c in token):
            return cls(enabled=True, valid=False, error="Invalid or missing TELEGRAM_BOT_TOKEN")

        chat_id = _parse_positive_int(raw_chat)
        if chat_id is None:
            return cls(
                enabled=True,
                valid=False,
                error="TELEGRAM_CHAT_ID must be a positive private chat ID (run `python -m trading telegram-setup`)",
            )

        user_id = _parse_positive_int(raw_user)
        if user_id is None:
            return cls(
                enabled=True,
                valid=False,
                error="TELEGRAM_ALLOWED_USER_ID must be a positive Telegram user ID",
            )

        return cls(
            enabled=True,
            valid=True,
            bot_token=token,
            chat_id=chat_id,
            allowed_user_id=user_id,
        )

    def safe_summary(self) -> dict:
        return {
            "enabled": self.enabled,
            "configured": bool(self.bot_token and self.chat_id and self.allowed_user_id),
            "valid": self.valid,
            "error": self.error,
        }


class TelegramClientError(RuntimeError):
    """Sanitized Telegram API error (never contains bot token)."""


class TelegramBotClient:
    """Lightweight HTTPS client for the official Telegram Bot API."""

    def __init__(self, bot_token: str, *, session: requests.Session | None = None):
        if not bot_token or ":" not in bot_token:
            raise ValueError("Invalid Telegram bot token")
        self._token = bot_token
        self._session = session or requests.Session()
        self._base = f"{TELEGRAM_API_BASE}/bot{bot_token}"

    def _sanitize(self, text: str) -> str:
        return text.replace(self._token, "<REDACTED>")

    def _request(
        self,
        method: str,
        *,
        json_body: dict | None = None,
        data: dict | None = None,
        files: dict | None = None,
        timeout: tuple[float, float] = (5.0, 12.0),
        max_attempts: int = 3,
    ) -> Any:
        url = f"{self._base}/{method}"
        last_err = "unknown error"
        for attempt in range(1, max_attempts + 1):
            try:
                resp = self._session.post(
                    url,
                    json=json_body,
                    data=data,
                    files=files,
                    timeout=timeout,
                )
            except requests.RequestException as exc:
                last_err = self._sanitize(f"Telegram {method} transport error: {type(exc).__name__}")
                if attempt < max_attempts:
                    time.sleep(min(4.0, 0.8 * (2 ** (attempt - 1))))
                    continue
                raise TelegramClientError(last_err) from None

            if resp.status_code == 429:
                retry_after = 2.0
                try:
                    body = resp.json()
                    retry_after = float((body.get("parameters") or {}).get("retry_after", 2.0))
                except Exception:
                    pass
                if attempt < max_attempts:
                    time.sleep(min(15.0, max(0.5, retry_after)))
                    continue
                raise TelegramClientError(f"Telegram {method} rate-limited (HTTP 429)")

            if resp.status_code >= 500:
                last_err = f"Telegram {method} HTTP {resp.status_code}"
                if attempt < max_attempts:
                    time.sleep(min(4.0, 0.8 * (2 ** (attempt - 1))))
                    continue
                raise TelegramClientError(last_err)

            try:
                payload = resp.json()
            except ValueError:
                raise TelegramClientError(f"Telegram {method} returned invalid JSON (HTTP {resp.status_code})") from None

            if not isinstance(payload, dict) or not payload.get("ok"):
                desc = self._sanitize(str((payload or {}).get("description", "unknown error")))
                code = (payload or {}).get("error_code", resp.status_code)
                raise TelegramClientError(f"Telegram {method} rejected (code={code}): {desc}")
            return payload.get("result")

        raise TelegramClientError(last_err)

    def get_me(self) -> dict:
        return self._request("getMe", json_body={}, max_attempts=2)

    def get_updates(self, *, offset: int | None = None, timeout: int = 20) -> list[dict]:
        body: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message"]}
        if offset is not None:
            body["offset"] = offset
        res = self._request("getUpdates", json_body=body, timeout=(5.0, float(timeout) + 8.0), max_attempts=1)
        return res if isinstance(res, list) else []

    def send_message(self, chat_id: int, text: str, *, parse_mode: str | None = "HTML") -> list[dict]:
        chunks = _chunk_text(text, MAX_MESSAGE_LEN)
        results = []
        for chunk in chunks:
            payload: dict[str, Any] = {
                "chat_id": chat_id,
                "text": chunk,
                "disable_web_page_preview": True,
            }
            if parse_mode:
                payload["parse_mode"] = parse_mode
            try:
                results.append(self._request("sendMessage", json_body=payload))
            except TelegramClientError as exc:
                if parse_mode and "parse entities" in str(exc).lower():
                    results.append(
                        self._request(
                            "sendMessage",
                            json_body={
                                "chat_id": chat_id,
                                "text": _strip_html(chunk),
                                "disable_web_page_preview": True,
                            },
                        )
                    )
                else:
                    raise
        return results

    def send_document(self, chat_id: int, filename: str, content: bytes, *, caption: str = "") -> dict:
        return self._request(
            "sendDocument",
            data={"chat_id": str(chat_id), "caption": f"📎 {caption}"[:1000] if caption else ""},
            files={"document": (filename, content)},
            timeout=(5.0, 20.0),
        )


def _chunk_text(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    lines = text.splitlines(keepends=True)
    chunks: list[str] = []
    buf = ""
    for line in lines:
        if len(line) > limit:
            if buf:
                chunks.append(buf)
                buf = ""
            for i in range(0, len(line), limit):
                chunks.append(line[i:i + limit])
            continue
        if len(buf) + len(line) > limit:
            chunks.append(buf)
            buf = line
        else:
            buf += line
    if buf:
        chunks.append(buf)
    return chunks


def format_research(status):
    """Render the read-only Strategy Lab snapshot, keeping every line independently HTML-safe."""
    p, c, inv = status["policy"], status["criteria"], status["inventory"]
    cap, base = p["planned_trade_risk_inr"], p["starting_capital_inr"]
    lines = ["<b>Research status · read only</b>",
             f"₹{base:,} capital · up to ₹{cap:,} per trade ({100*cap/base:g}%) · net reward/risk ≥ {p['initial_min_net_reward_per_risk']}×"]
    lines += [f"Daily ₹{p['daily_loss_limit_inr']:,} ({100*p['daily_loss_limit_inr']/base:g}%) · "
              f"baseline drawdown ₹{p['baseline_drawdown_limit_inr']:,} ({100*p['baseline_drawdown_limit_inr']/base:g}%) · "
              f"aggregate ₹{p['aggregate_open_risk_limit_inr']:,}",
              f"Policy <code>{_h(status['policy_sha256'])}</code>"]
    remaining = status["remaining_inr"]
    if remaining:
        lines.append(f"Remaining ₹ · daily {remaining['daily']} · aggregate {remaining['aggregate']} · drawdown {remaining['drawdown']}")
    else:
        lines.append("Remaining account allowances unavailable")
    if inv["status"] == "verified":
        day = inv["current"]
        coverage = (f"{day['captured_minutes']}/{day['expected_minutes']} paired minutes"
                    if day["expected_minutes"] else "no scheduled session")
        lines += [f"{inv['session']} IST · {coverage}",
                  f"{inv['total']} verified total · {inv['historical']} prior · {inv['rejected']} rejected snapshots",
                  f"{len(inv['complete'])} complete · {len(inv['incomplete'])} incomplete ended sessions",
                  f"Inventory as of {_h(inv['as_of'])}"]
    else:
        lines.append("Evidence inventory unavailable. Check archive access.")
    lines.append(f"Paper ({_h(status['mode'])}) · " + ("ready for entry checks" if status["paper_ready"]
                 else "blocked · " + _h(", ".join(status["paper_blockers"]))))
    if status["pre_market_blockers"]:
        lines.append(_h(" · ".join(status["pre_market_blockers"])))
    if status["last_decision_blockers"]:
        lines.append("Last decision · " + _h(", ".join(status["last_decision_blockers"])))
    if status["experiment_error"]:
        lines.append("Operational status · " + _h(status["experiment_error"]))

    def show(number):
        return "unavailable" if number is None else str(number)

    for item in status["strategies"]:
        ev, grid = item["evaluation"], item["feasibility"]
        forward = item["stage_b"] or {}
        sizes = ", ".join(map(str, grid["feasible_sizes"])) or ("none" if grid["lot_sizes"] else "unknown")
        tested = ", ".join(map(str, grid["lot_sizes"])) or "unknown"
        lines += ["", f"<b>{_h(item['strategy_id'])} · {_h(item['version'])}</b>",
                  (f"{ev['evaluated']} evaluations · {ev['signals']} signals · {ev['selected']} hypothetical selections"
                   if ev["status"] == "observed" else "No current session evaluation records"),
                  f"Screened eligible options {show(ev['eligible_options'])} · gross {grid['gross_target']:g}×",
                  f"Grid {_h(grid['status'])} · lot sizes {tested} · passing {sizes}"]
        if ev.get("confirmation_checks"):
            lines.append(f"Option checks · {ev['confirmation_passes']} passed / {ev['confirmation_checks']} candidates")
        for label, sample in item.get("paper_results", {}).items():
            lines.append(f"{_h(label)} · {sample['completed']} closes · net INR {_h(sample['net_pnl_inr'])}")
        for book in item.get("independent_portfolios", []):
            sample = book["performance"]
            lines.append(f"Independent simulation · {sample['completed']} closes · net INR {_h(sample['net_pnl_inr'])}")
        if ev["prior_or_unknown_policy"]:
            lines.append(f"{ev['prior_or_unknown_policy']} evaluations under previous or unknown settings")
        if ev["rejection_reasons"]:
            lines.append("Rejections · " + _h(", ".join(f"{k} {v}" for k, v in ev["rejection_reasons"].items())))
        plan = ev["latest_plan"]
        if plan and plan.get("risk_screen"):
            r = plan["risk_screen"]
            lines.append(f"Latest hypothetical · risk ₹{r['planned_loss_inr']} · reward ₹{r['net_reward_inr']} · "
                         f"net {plan['net_reward_to_risk']}× · costs ₹{r['loss_cost_inr']} loss / ₹{r['win_cost_inr']} win")
        assessed = item["assessed_at"] or "unavailable"
        lines.append(f"Stage A · {_h(item['stage_a'])} · assessed {_h(assessed)}")
        if item["stale"]:
            lines.append("Stale assessment · cannot authorize entry")
        if item.get("reassessment_running"):
            lines.append("Reassessment in progress")
        if item.get("experimental_authorized"):
            lines.append("Experimental paper authorized")
        if item["qualification"]:
            q = item["qualification"]
            lines.append(f"{item['passed_checks']}/{len(q['checks'])} checks passed · adjusted t ≥ {q['adjusted_t_threshold']}")
            if item["insufficient"]:
                lines.append("Insufficient evidence · " + _h(", ".join(item["insufficient"])))
            if item["failed"]:
                lines.append("Failed checks · " + _h(", ".join(item["failed"])))
        lines.append(f"Folds {show(item['folds'])}/{c['min_walk_forward_folds']} · OOS trades "
                     f"{show(item['oos'])}/{c['min_oos_trades_stage_a']}")
        lines.append(f"Stage B · {_h(forward.get('status', 'unavailable'))} · "
                     f"{show(forward.get('observed_paper_trades'))}/{c['min_paper_trades_stage_b']} paper trades")
        if forward.get("checks"):
            failed = [k for k, passed in forward["checks"].items() if not passed]
            if failed:
                lines.append("Failed forward checks · " + _h(", ".join(failed)))
        lines.append("Paper authorization · " + ("verified" if item["paper_authorized"] else "blocked"))
    lines += ["", "<b>Requirements</b>",
              f"Minimum complete sessions · {_h(status.get('theoretical_minimum_sessions'))}",
              f"A · Complete observed sessions, {c['min_walk_forward_folds']} folds, {c['min_oos_trades_stage_a']} OOS trades, "
              f"expectancy ≥ ₹{c['min_oos_expectancy_inr']:g}, positive folds ≥ {100*c['min_positive_fold_ratio']:g}%, "
              "adjusted t, profitable traded holdout and stable sensitivity.",
              f"B · {c['min_paper_trades_stage_b']} verified forward trades, expectancy ≥ ₹{c['min_paper_expectancy_inr']:g}, "
              f"t ≥ {c['min_t_stat_base']}. Both require PF ≥ {c['min_profit_factor']} and drawdown &lt; ₹{c['max_drawdown_inr']:g}."]
    return "\n".join(lines)


class TelegramService:
    """Thread-safe, non-blocking Telegram notification worker & secure command supervisor."""

    def __init__(
        self,
        dashboard_state: Any,
        *,
        config: TelegramConfig | None = None,
        client: TelegramBotClient | None = None,
        stale_command_seconds: int = 120,
        confirmation_ttl_seconds: int = 60,
        poll_timeout_seconds: int = 20,
    ):
        self.dashboard_state = dashboard_state
        self.config = config or TelegramConfig.from_env()
        self.client = client
        if self.client is None and self.config.enabled and self.config.valid:
            self.client = TelegramBotClient(self.config.bot_token)

        self.stale_command_seconds = stale_command_seconds
        self.confirmation_ttl_seconds = confirmation_ttl_seconds
        self.poll_timeout_seconds = poll_timeout_seconds

        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._critical_q: queue.Queue[dict] = queue.Queue(maxsize=128)
        self._routine_q: queue.Queue[dict] = queue.Queue(maxsize=128)
        self._dedup_order: deque[str] = deque(maxlen=512)
        self._dedup_set: set[str] = set()
        self._dedup_lock = threading.Lock()

        self._seen_updates: deque[int] = deque(maxlen=1024)
        self._seen_update_set: set[int] = set()
        self._last_offset: int | None = None
        self._pending_confirmations: dict[str, dict] = {}
        self._state_lock = threading.Lock()

        # Transition tracking for stateful alerts (avoid repetitive spam).
        self._last_market_phase: str | None = None
        self._last_risk_flags: dict[str, bool] = {}
        self._last_eod_status: dict[str, str] = {}

        self._sender_thread: threading.Thread | None = None
        self._poller_thread: threading.Thread | None = None
        self.errors: deque[str] = deque(maxlen=50)

    @property
    def active(self) -> bool:
        return bool(self.config.enabled and self.config.valid and self.client is not None)

    def start(self, *, send_startup: bool = True) -> bool:
        if not self.config.enabled:
            return False
        if not self.config.valid or self.client is None:
            self._record_error(self.config.error or "Telegram configuration invalid")
            return False
        self._stop_event.clear()
        self._sender_thread = threading.Thread(target=self._sender_loop, name="tg-sender", daemon=True)
        self._poller_thread = threading.Thread(target=self._poller_loop, name="tg-poller", daemon=True)
        self._sender_thread.start()
        self._poller_thread.start()
        if send_startup:
            self.notify_startup()
        return True

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        for t in (self._sender_thread, self._poller_thread):
            if t is not None and t.is_alive():
                t.join(timeout=timeout)

    def _record_error(self, msg: str) -> None:
        safe = self.client._sanitize(msg) if self.client else msg
        self.errors.append(f"{datetime.now(IST).isoformat()} {safe}")

    def _enqueue(
        self,
        *,
        text: str,
        critical: bool = False,
        dedup_key: str | None = None,
        attachments: list[tuple[str, bytes, str]] | None = None,
    ) -> bool:
        if not self.active or self.config.chat_id is None:
            return False
        if dedup_key is not None:
            with self._dedup_lock:
                if dedup_key in self._dedup_set:
                    return False
                if len(self._dedup_order) == self._dedup_order.maxlen:
                    oldest = self._dedup_order.popleft()
                    self._dedup_set.discard(oldest)
                self._dedup_order.append(dedup_key)
                self._dedup_set.add(dedup_key)

        item = {"text": text, "attachments": attachments or []}
        target_q = self._critical_q if critical else self._routine_q
        try:
            target_q.put_nowait(item)
        except queue.Full:
            # Drop oldest routine item to preserve bounded memory without blocking trading.
            try:
                target_q.get_nowait()
                target_q.put_nowait(item)
            except queue.Empty:
                return False
        self._wake_event.set()
        return True

    def flush_once(self) -> int:
        """Drain queued outbound items synchronously (useful for tests & shutdown)."""
        if not self.active or self.client is None or self.config.chat_id is None:
            return 0
        sent = 0
        while True:
            item = None
            try:
                item = self._critical_q.get_nowait()
            except queue.Empty:
                try:
                    item = self._routine_q.get_nowait()
                except queue.Empty:
                    break
            try:
                self.client.send_message(self.config.chat_id, item["text"])
                for fname, content, caption in item["attachments"]:
                    self.client.send_document(self.config.chat_id, fname, content, caption=caption)
                sent += 1
            except TelegramClientError as exc:
                self._record_error(str(exc))
        return sent

    def _sender_loop(self) -> None:
        while not self._stop_event.is_set():
            self.flush_once()
            self._wake_event.wait(timeout=1.0)
            self._wake_event.clear()
        self.flush_once()

    def _poller_loop(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            if not self.active or self.client is None:
                break
            try:
                updates = self.client.get_updates(offset=self._last_offset, timeout=self.poll_timeout_seconds)
                backoff = 1.0
                for upd in updates:
                    if isinstance(upd, dict) and isinstance(upd.get("update_id"), int):
                        self._last_offset = upd["update_id"] + 1
                    self.handle_update(upd)
            except TelegramClientError as exc:
                self._record_error(str(exc))
                self._stop_event.wait(timeout=backoff)
                backoff = min(30.0, backoff * 2.0)
            except Exception as exc:
                self._record_error(f"Poller error: {type(exc).__name__}")
                self._stop_event.wait(timeout=backoff)
                backoff = min(30.0, backoff * 2.0)

    # ------------------------------------------------------------------
    # Event-Driven Notifications (A - I + EOD Report)
    # ------------------------------------------------------------------

    def notify_startup(self) -> bool:
        ov = self.dashboard_state.overview()
        dat = self.dashboard_state.data_centre()
        conn = ov.get("connectivity") or {}
        fy = conn.get("fyers") or {}
        mb = conn.get("megabull") or {}
        mkt = ov.get("market_status") or {}

        from .doctor import run_diagnostics
        diag = run_diagnostics(archive_root=self.dashboard_state.archive_root, var_root=self.dashboard_state.runtime.var_root)
        pg = diag["checks"].get("postgres", {})

        ready = bool(ov.get("paper_ready"))

        restrictions = []
        if ov.get("mode") == "shadow":
            restrictions.append("shadow_mode_orders_disabled")
        if not self.dashboard_state.runtime.paper_strategy_ids:
            restrictions.append("no_verified_paper_strategies")
        if ov.get("crash_uncertain"):
            restrictions.append("crash_uncertain_latch")
        if ov.get("emergency_stop"):
            restrictions.append("emergency_stop")
        if ov.get("paused"):
            restrictions.append("paused")
        if not fy.get("connected"):
            restrictions.append(f"fyers:{fy.get('status', 'offline')}")
        if ov.get("mode") == "paper" and not mb.get("connected"):
            restrictions.append(f"megabull:{mb.get('status', 'offline')}")

        now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        fy_badge = "🟢" if fy.get("connected") else "🔴"
        mb_badge = "🟢" if mb.get("connected") else "🔴"
        pg_badge = "🟢" if pg.get("ok") else "🔴"
        lines = [
            "🚀 <b>[APPLICATION STARTUP]</b>",
            "",
            f"<b>Time (IST):</b> <code>{_h(now_ist)}</code>",
            f"<b>Operating Mode:</b> <b>{_h(str(ov.get('mode', 'unknown')).upper())}</b>",
            "",
            "<b>System Health</b>",
            f"{fy_badge} <b>FYERS API:</b> {_h(fy.get('status', 'unknown').upper())} ({_h('OK' if fy.get('connected') else (fy.get('error') or 'offline'))})",
            f"{mb_badge} <b>MegaBull API:</b> {_h(mb.get('status', 'unknown').upper())} ({_h('OK' if mb.get('connected') else (mb.get('error') or 'offline'))})",
            f"{pg_badge} <b>PostgreSQL:</b> {_h('OK (migration v' + str(pg.get('migration_version')) + ')' if pg.get('ok') else 'UNAVAILABLE/UNCONFIGURED')}",
            f"<b>Archive Data:</b> <b>{_h(dat.get('sessions_count', 0))}</b> verified series ({_h(len(dat.get('archive_issues', [])))} issues)",
            "",
            "<b>Session Readiness</b>",
            f"<b>Market Phase:</b> <b>{_h(mkt.get('phase', 'unknown'))}</b> ({_h(mkt.get('reason', '-'))})",
            f"<b>Trading Readiness:</b> <b>{'READY FOR ENTRIES' if ready else 'NOT READY / RESTRICTED'}</b>",
            f"<b>Active Restrictions:</b> {_h(', '.join(restrictions) if restrictions else 'None')}",
        ]
        return self._enqueue(text="\n".join(lines), critical=True)

    def observe_market_phase(self, at: datetime | None = None) -> None:
        """Emit Market Opening (B) or Market Closing (I) when session phase transitions."""
        from .schedule import market_phase
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        mkt = market_phase(now)
        phase = mkt["phase"]
        with self._state_lock:
            prev = self._last_market_phase
            self._last_market_phase = phase
        if prev is None:
            return
        if prev != "open" and phase == "open":
            self.notify_market_open(mkt, now)
        elif prev in ("open", "late_session", "square_off_window") and phase == "closed":
            self.notify_market_close(mkt, now)

    def notify_market_open(self, mkt: dict, at: datetime) -> bool:
        ov = self.dashboard_state.overview()
        intel = self.dashboard_state.intelligence()
        rt = self.dashboard_state.runtime
        idx_lines = []
        for name, sym in SYMBOLS.items():
            v = (intel.get("indices") or {}).get(sym) or {}
            idx_lines.append(f"  • <b>{_h(name)}:</b> <code>{_h(v.get('latest_close', 'unavailable'))}</code>")

        entries_ok = bool(ov.get("paper_ready"))
        restrictions = []
        if ov.get("mode") != "paper":
            restrictions.append(f"mode={ov.get('mode')}")
        if not rt.paper_strategy_ids:
            restrictions.append("no_verified_paper_strategies")
        if ov.get("paused"):
            restrictions.append("paused")

        lines = [
            "🔔 <b>[MARKET OPENING]</b>",
            "",
            f"<b>Session Date:</b> <code>{_h(mkt.get('session'))}</code>",
            f"<b>Opening Time:</b> <code>{_h(mkt.get('open_ist', at.astimezone(IST).isoformat()))}</code>",
            f"<b>Operating Mode:</b> <b>{_h(str(ov.get('mode', 'unknown')).upper())}</b>",
            f"<b>Market Data:</b> <b>{'LIVE/RECENT' if intel.get('indices') else 'AWAITING LIVE TICKS'}</b>",
            *idx_lines,
            "",
            f"<b>Strategies Loaded:</b> <b>{len(rt.strategies)}</b> ({len(rt.qualified_strategy_ids)} Stage-A eligible, {len(rt.experimental_reports)} experimental)",
            f"<b>Entries Permitted:</b> <b>{'YES' if entries_ok else 'NO'}</b>",
            f"<b>Restrictions:</b> {_h(', '.join(restrictions) if restrictions else 'None')}",
        ]
        return self._enqueue(text="\n".join(lines), critical=True)

    def notify_market_close(self, mkt: dict, at: datetime) -> bool:
        pap = self.dashboard_state.paper_trading()
        mgr = self.dashboard_state.runtime.exec_mgr
        day = mkt.get("session")
        trades_today = [
            t for t in pap.get("completed_trades", [])
            if t.get("closed_at_utc") and datetime.fromisoformat(t["closed_at_utc"]).astimezone(IST).date().isoformat() == str(day)
        ]
        open_pos = pap.get("active_position")
        rec_status = "pending_eod_reconciliation"
        pending_orders = 0
        if mgr is not None and mgr.active_position is not None and mgr.active_position.status in ("PENDING_ENTRY", "PENDING_EXIT"):
            pending_orders = 1
        lines = [
            "🏁 <b>[MARKET CLOSING]</b>",
            "",
            f"<b>Session Date:</b> <code>{_h(day)}</code>",
            f"<b>Closing Time:</b> <code>{_h(mkt.get('close_ist', at.astimezone(IST).isoformat()))}</code>",
            "",
            f"<b>Trades Executed Today:</b> <b>{len(trades_today)}</b>",
            f"<b>Remaining Open Positions:</b> <b>{1 if open_pos else 0}</b>" + (f" (<code>{_h(open_pos.get('option_symbol'))}</code>)" if open_pos else ""),
            f"<b>Pending/Unresolved Orders:</b> <b>{pending_orders}</b>",
            "",
            f"<b>Reconciliation Status:</b> <b>{_h(rec_status)}</b>\n<i>(Not settled until EOD reconciliation completes)</i>",
            "<b>Final Daily Report:</b> <b>PENDING</b>",
        ]
        return self._enqueue(text="\n".join(lines), critical=True)

    def notify_tick_events(self, audit_entry: dict) -> None:
        """Emit deduplicated Strategy Conditions Met (C) and Trade Rejection (D) alerts."""
        if not self.active:
            return
        signals = audit_entry.get("signals_considered") or []
        sel = audit_entry.get("selected_opportunity")
        blockers = audit_entry.get("blockers") or []
        rejects = audit_entry.get("rejected_alternatives") or []
        ts = audit_entry.get("as_of_utc")
        mode = audit_entry.get("mode", "shadow")
        rt = self.dashboard_state.runtime

        for sig in signals:
            sid = sig.get("strategy_id")
            und = sig.get("underlying")
            side = sig.get("side")
            reg = sig.get("regime")
            is_selected = bool(sel and sel.get("strategy_id") == sid and sel.get("underlying") == und)
            qual = ("Stage A Eligible" if sid in rt.qualified_strategy_ids else
                    "Experimental paper candidate" if sid in rt.experimental_reports else "No verified paper authorization")
            exec_elig = (mode == "paper" and sid in rt.paper_strategy_ids and not blockers)

            dedup_key = f"sig:{str(ts)[:13]}:{sid}:{und}:{side}:{reg}:{is_selected}"
            lines = [
                "📊 <b>[STRATEGY CONDITIONS MET]</b>",
                "",
                f"<b>1. Conditions Satisfied:</b> <code>{_h(sid)}</code> v{_h(sig.get('strategy_version'))} (<b>{_h(und)} BUY {_h(side)}</b>)",
                f"<b>2. Strategy Selected:</b> <b>{_h('YES (score ' + str(sel.get('opportunity_score')) + ')' if is_selected else 'NO')}</b>",
                f"<b>3. Risk Approval:</b> <b>{'PENDING ENTRY' if (is_selected and exec_elig) else 'NOT APPROVED / BLOCKED'}</b>",
                "",
                f"<b>Regime:</b> <b>{_h(reg)}</b>",
                f"<b>Confidence / Uncertainty:</b> <code>{_h(sig.get('confidence'))}</code> / <code>{_h(sig.get('uncertainty'))}</code>",
                f"<b>Indicators/Features:</b> <code>{_h(sig.get('features', 'unavailable'))}</code>",
                f"<b>Parameters/Thresholds:</b> <code>{_h(sig.get('parameters', 'unavailable'))}</code>",
                f"<b>Reasoning:</b> {_h(sig.get('rationale', '-'))}",
                "",
                f"<b>Qualification:</b> <b>{_h(qual)}</b>",
                f"<b>Execution Eligible:</b> <b>{'YES' if exec_elig else 'NO'}</b>",
                f"<b>Signal Time (UTC):</b> <code>{_h(ts)}</code>",
            ]
            self._enqueue(text="\n".join(lines), critical=False, dedup_key=dedup_key)

        # Notification D: Trade rejection (only when a signal occurred or non-routine blocker fired).
        if signals and audit_entry.get("decision") == "NO TRADE":
            reasons = list(dict.fromkeys([*blockers, *(r.get("reason") for r in rejects if r.get("reason"))]))
            if reasons:
                rej_key = f"rej:{str(ts)[:13]}:{','.join(sorted(reasons))}"
                text = (
                    "🚫 <b>[TRADE REJECTION]</b>\n\n"
                    f"<b>Timestamp (UTC):</b> <code>{_h(ts)}</code>\n"
                    f"<b>Signals Considered:</b> <b>{len(signals)}</b>\n"
                    f"<b>Rejection Reasons:</b> <b>{_h(', '.join(reasons))}</b>"
                )
                self._enqueue(text=text, critical=False, dedup_key=rej_key)

    def notify_trade_event(self, event: dict) -> bool:
        """Emit Trade Entry (E), Order State, or Trade Exit (F) alerts from PaperExecutionManager."""
        if not self.active:
            return False
        kind = event.get("event_type")
        if kind == "ORDER_SUBMITTED":
            text = (
                "⏳ <b>[PAPER ORDER SUBMITTED — NOT YET FILLED]</b>\n\n"
                f"<b>Instrument:</b> <b>{_h(event.get('option_symbol'))}</b> ({_h(event.get('underlying'))} {_h(event.get('side'))})\n"
                f"<b>Strategy:</b> <code>{_h(event.get('strategy_id'))}</code> v{_h(event.get('strategy_version'))}\n\n"
                f"<b>Units:</b> <b>{_h(event.get('units'))}</b>\n"
                f"{_h(event.get('execution_class'))} · {_h(event.get('variant'))} · {_h(event.get('rationale'))}\n"
                f"Option checks · {_h((event.get('confirmation') or {}).get('checks', 'baseline'))}\n"
                f"<b>Limit Price:</b> <b>₹{_h(event.get('price'))}</b>\n"
                f"<b>Status:</b> <b>PENDING_ENTRY</b> (awaiting MegaBull fill confirmation)\n\n"
                f"<b>Intent ID:</b> <code>{_h(event.get('intent_id'))}</code>\n"
                f"<b>Order ID:</b> <code>{_h(event.get('order_id'))}</code>"
            )
            return self._enqueue(text=text, critical=True, dedup_key=f"ord:{event.get('intent_id')}")

        if kind == "ORDER_REJECTED":
            text = (
                "❌ <b>[PAPER ORDER REJECTED / CANCELLED]</b>\n\n"
                f"<b>Instrument:</b> <b>{_h(event.get('option_symbol'))}</b>\n"
                f"<b>Broker Status:</b> <b>{_h(event.get('broker_status'))}</b>\n\n"
                f"<b>Intent ID:</b> <code>{_h(event.get('intent_id'))}</code>\n"
                f"<b>Order ID:</b> <code>{_h(event.get('order_id'))}</code>"
            )
            return self._enqueue(text=text, critical=True)

        if kind == "PARTIAL_OR_UNCERTAIN_FILL":
            text = (
                "⚠️ <b>[EXECUTION WARNING — PARTIAL OR UNCERTAIN FILL]</b>\n\n"
                f"<b>Expected Qty:</b> <b>{_h(event.get('expected_qty'))}</b> | <b>Reported Filled Qty:</b> <b>{_h(event.get('filled_qty'))}</b>\n"
                f"Broker positions {_h(event.get('positions'))} · outstanding {_h(event.get('outstanding_ids'))}\n"
                "<b>Action:</b> New entries halted (<code>uncertain=true</code>) pending reconciliation.\n\n"
                f"<b>Intent ID:</b> <code>{_h(event.get('intent_id'))}</code>\n"
                f"<b>Order ID:</b> <code>{_h(event.get('order_id'))}</code>"
            )
            return self._enqueue(text=text, critical=True)

        if kind == "ENTRY_CONFIRMED":
            p = Decimal(str(event.get("entry_price", "0")))
            units = int(event.get("units", 0))
            stop = Decimal(str(event.get("stop_price", "0")))
            target = Decimal(str(event.get("target_price", "0")))
            rr = ((target - p) / (p - stop)) if p > stop else None
            text = (
                "🟢 <b>[PAPER TRADE ENTRY CONFIRMED]</b>\n"
                "<i>Mode: PAPER (MegaBull Simulator — Not Real Money)</i>\n\n"
                f"<b>Instrument:</b> <b>{_h(event.get('option_symbol'))}</b> ({_h(event.get('underlying'))} {_h(event.get('side'))})\n"
                f"<b>Strategy:</b> <code>{_h(event.get('strategy_id'))}</code> v{_h(event.get('strategy_version'))}\n"
                f"{_h(event.get('execution_class'))} / {_h(event.get('variant'))} / planned risk INR {_h(event.get('planned_loss_inr'))}\n"
                f"<b>Entry Time (UTC):</b> <code>{_h(event.get('opened_at_utc'))}</code>\n\n"
                f"<b>Confirmed Price:</b> <b>₹{_h(p)}</b>\n"
                f"<b>Qty / Lot Size:</b> <b>{units}</b> (lot {_h(event.get('lot_size', units))})\n"
                f"<b>Capital Deployed:</b> <b>₹{_h((p * units).quantize(Decimal('0.01')))}</b>\n\n"
                f"<b>Stop-Loss:</b> <b>₹{_h(stop)}</b>\n"
                f"<b>Target:</b> <b>₹{_h(target)}</b>\n"
                f"<b>Planned R:R:</b> <b>{_h(f'1:{rr:.2f}' if rr else 'N/A')}</b>\n\n"
                f"<b>Trade ID:</b> <code>{_h(event.get('intent_id'))}</code> (Order <code>#{_h(event.get('order_id'))}</code>)\n"
                "<b>Status:</b> <b>OPEN</b>"
            )
            return self._enqueue(text=text, critical=True, dedup_key=f"entry:{event.get('intent_id')}")

        if kind == "EXIT_CONFIRMED":
            t = event.get("trade", {})
            hold = "unavailable"
            try:
                t0 = datetime.fromisoformat(t["opened_at_utc"])
                t1 = datetime.fromisoformat(t["closed_at_utc"])
                secs = int((t1 - t0).total_seconds())
                hold = f"{secs // 60}m {secs % 60}s"
            except Exception:
                pass
            pnl_badge = _pnl_badge(t.get("net_pnl_inr"))
            text = (
                f"{pnl_badge} <b>[PAPER TRADE EXIT CONFIRMED]</b> · {_h(t.get('execution_class'))}\n"
                "<i>Mode: PAPER (MegaBull Simulator)</i>\n\n"
                f"<b>Instrument:</b> <b>{_h(t.get('option_symbol'))}</b>\n"
                f"<b>Strategy:</b> <code>{_h(t.get('strategy_id'))}</code> v{_h(t.get('strategy_version'))}\n"
                f"<b>Exit Reason:</b> <b>{_h(t.get('exit_reason'))}</b>\n\n"
                f"<b>Entry:</b> <b>₹{_h(t.get('entry_price'))}</b> @ <code>{_h(t.get('opened_at_utc'))}</code>\n"
                f"<b>Exit:</b> <b>₹{_h(t.get('exit_price'))}</b> @ <code>{_h(t.get('closed_at_utc'))}</code>\n"
                f"<b>Holding Duration:</b> <b>{_h(hold)}</b> | <b>Qty:</b> <b>{_h(t.get('units'))}</b>\n\n"
                f"<b>Gross P&amp;L:</b> ₹{_h(t.get('gross_pnl_inr'))}\n"
                f"<b>Costs (est/calc):</b> ₹{_h(t.get('costs_inr'))}\n"
                f"<b>Net Realized P&amp;L:</b> <b>₹{_h(t.get('net_pnl_inr'))}</b>\n"
                f"<b>Running Daily P&amp;L:</b> <b>₹{_h(event.get('daily_realized_pnl_inr', '0.00'))}</b>\n\n"
                f"<b>Trade ID:</b> <code>{_h(t.get('intent_id'))}</code>"
            )
            return self._enqueue(text=text, critical=True, dedup_key=f"exit:{t.get('intent_id')}")
        return False

    def observe_connectivity(self, conn: dict, events=None) -> None:
        """Notify from the same durable transitions used by the dashboard and EOD."""
        if events is None:
            events = self.dashboard_state.runtime.record_connectivity(conn)
        if not self.active:
            return
        for event in events:
            if event["kind"] in ("baseline", "retry_recovered"):
                continue
            comp = event["provider"]
            info = conn.get(comp) or {}
            status = event["status"]
            now = datetime.fromisoformat(event["at_utc"])
            if event["kind"] == "recovery":
                dt_str = f"{event['downtime_seconds']:.1f}s"
                text = (
                    f"🟢 <b>[CONNECTION RESTORED: {_h(comp.upper())}]</b>\n\n"
                    f"<b>Time (IST):</b> <code>{_h(now.astimezone(IST).strftime('%H:%M:%S IST'))}</code>\n"
                    f"<b>Status:</b> <b>CONNECTED</b>\n"
                    f"<b>Downtime:</b> <code>{_h(dt_str)}</code>\n"
                    "<b>Provider check:</b> recovered. Entry authorization requires current pre-market and qualification checks."
                )
            else:
                text = (
                    f"🔴 <b>[CONNECTION / AUTH ALERT: {_h(comp.upper())}]</b>\n\n"
                    f"<b>Time (IST):</b> <code>{_h(now.astimezone(IST).strftime('%H:%M:%S IST'))}</code>\n"
                    f"<b>Status:</b> <b>{_h(status.upper())}</b>\n"
                    f"<b>Impact:</b> {_h(info.get('error') or 'Provider unavailable')}\n\n"
                    "<b>New Entries Blocked:</b> <b>YES</b>\n"
                    f"<b>Action Required:</b> <b>{'Manual Connect-Fyers.ps1 re-authentication required' if info.get('token_expired') else 'Monitor recovery'}</b>"
                )
            self._enqueue(text=text, critical=True)

    def observe_risk_state(self, rt_state: dict, exec_mgr: Any) -> None:
        """Emit Risk & Critical Events (H) when thresholds or interventions trigger."""
        if not self.active:
            return
        flags = {
            "emergency_stop": bool(rt_state.get("emergency_stop")),
            "crash_uncertain": bool(rt_state.get("crash_uncertain")),
            "daily_stop": bool(exec_mgr.daily_stop) if exec_mgr else False,
            "intervention_required": bool(exec_mgr.intervention_required) if exec_mgr else False,
            "exec_uncertain": bool(exec_mgr.uncertain) if exec_mgr else False,
        }
        triggered: list[str] = []
        with self._state_lock:
            for k, val in flags.items():
                if val and not self._last_risk_flags.get(k, False):
                    triggered.append(k)
                self._last_risk_flags[k] = val
        if triggered:
            text = (
                "🚨 <b>[RISK / CRITICAL INTERVENTION TRIGGERED]</b>\n\n"
                f"<b>Time (IST):</b> <code>{_h(datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S IST'))}</code>\n"
                f"<b>Triggered Controls:</b> <code>{_h(', '.join(triggered))}</code>\n\n"
                "<b>Action Taken:</b> New trade entries blocked. Existing risk/exit protections remain active."
            )
            self._enqueue(text=text, critical=True)

    def notify_closing_assessment(self, supplement):
        lines = [f"Closing Stage A assessment · {_h(supplement['session'])}"]
        for sid, result in supplement["assessments"].items():
            lines.append(f"{_h(sid)}@{_h(result['version'])} · {_h(result['status'])} · {_h(result['stage_a'])} · {_h(result['assessed_at'])}")
        return self._enqueue(text="\n".join(lines), dedup_key=f"assessment:{supplement['report_sha256']}")

    def notify_eod_report(
        self,
        report: dict,
        *,
        decision_log: list[dict] | None = None,
        operational_events: list[dict] | None = None,
    ) -> bool:
        """Deliver EOD summary + JSON & CSV evidence attachments (Section 6 & 7)."""
        if not self.active:
            return False
        day = str(report.get("session_date", "unknown"))
        status = report.get("report_status", "PROVISIONAL_RECONCILIATION_INCOMPLETE")
        with self._state_lock:
            prev_status = self._last_eod_status.get(day)
            if prev_status == "FINAL_RECONCILED" and status == "FINAL_RECONCILED":
                return False
            self._last_eod_status[day] = status

        if status == "FINAL_RECONCILED" and prev_status == "PROVISIONAL_RECONCILIATION_INCOMPLETE":
            header = f"✅ <b>[CORRECTED FINAL EOD REPORT — {_h(day)}]</b>"
        elif status == "FINAL_RECONCILED":
            header = f"📊 <b>[FINAL EOD REPORT (RECONCILED) — {_h(day)}]</b>"
        else:
            header = f"⚠️ <b>[PROVISIONAL EOD REPORT — RECONCILIATION INCOMPLETE — {_h(day)}]</b>"

        fin = report.get("financial_performance", {})
        trd = report.get("trading_performance", {})
        ops = report.get("operational_performance", {})

        net_pnl = fin.get("net_realized_pnl_inr", "0.00")
        net_badge = _pnl_badge(net_pnl)
        lines = [
            header,
            "",
            f"<b>Mode:</b> <b>{_h(str(report.get('mode', 'unknown')).upper())}</b>",
            f"Policy <code>{_h(report.get('policy_sha256', 'unavailable'))}</code>",
            f"<b>Reconciliation:</b> <code>{_h(ops.get('reconciliation_status'))}</code>\n<i>(Paper simulator only, not exchange settlement)</i>",
        ]
        if report.get("unresolved_issues"):
            lines.append(f"<b>Unresolved Issues:</b> {_h(', '.join(report['unresolved_issues']))}")
        win_rate_txt = f"{trd['win_rate'] * 100:.1f}%" if trd.get("win_rate") is not None else "unavailable"
        pf_txt = str(trd["profit_factor"]) if trd.get("profit_factor") is not None else "unavailable"
        ret_txt = f"{fin['daily_return_pct']}%" if fin.get("daily_return_pct") is not None else "unavailable"
        lines.extend([
            "",
            "<b>Financial Performance</b>",
            f"• Planned risk cap ₹{_h((report.get('policy') or {}).get('planned_trade_risk_inr', 'unknown'))} · "
            f"net reward/risk ≥ {_h((report.get('policy') or {}).get('initial_min_net_reward_per_risk', 'unknown'))}×",
            f"• <b>Starting Capital:</b> ₹{_h(fin.get('starting_capital_inr', 'unavailable'))}",
            f"• <b>Ending Equity:</b> <b>₹{_h(fin.get('ending_equity_inr', 'unavailable'))}</b>",
            f"• <b>Gross P&amp;L:</b> ₹{_h(fin.get('gross_realized_pnl_inr', '0.00'))} | <b>Costs:</b> ₹{_h(fin.get('recorded_costs_inr', '0.00'))}",
            f"• {net_badge} <b>Net Realized P&amp;L:</b> <b>₹{_h(net_pnl)}</b> (<code>{_h(ret_txt)}</code>)",
            f"• <b>Cumulative P&amp;L:</b> <b>₹{_h(fin.get('cumulative_realized_pnl_inr', '0.00'))}</b>",
            "",
            "<b>Trading Performance</b>",
            f"• <b>Trades:</b> <b>{_h(trd.get('total_trades', 0))}</b> (W: {_h(trd.get('winning_trades', 0))}, L: {_h(trd.get('losing_trades', 0))}, BE: {_h(trd.get('breakeven_trades', 0))})",
            f"• <b>Win Rate:</b> <b>{_h(win_rate_txt)}</b> | <b>Profit Factor:</b> <b>{_h(pf_txt)}</b>",
            f"• <b>Max Drawdown:</b> ₹{_h(trd.get('max_drawdown_inr', '0.00'))} | <b>Avg Hold:</b> {_h(trd.get('avg_holding_duration', 'unavailable'))}",
            "",
            "<b>Operational Summary</b>",
            f"• <b>Decisions Evaluated:</b> <b>{_h(ops.get('decisions_evaluated', 0))}</b> | <b>Conn Failures:</b> <b>{_h(ops.get('connection_failures', 0))}</b>",
            f"• Recorded downtime {_h(ops.get('recorded_downtime_seconds', 'unavailable'))}s | "
            f"Provider entry blocks {_h(report.get('provider_operations', {}).get('provider_entry_block_seconds', 'unavailable'))}s",
            f"• <b>Risk Interventions:</b> <b>{_h(ops.get('risk_interventions', 0))}</b> | <b>Open Positions:</b> <b>{_h(ops.get('remaining_open_positions', 0))}</b>",
            f"• <b>Backup:</b> {_h(ops.get('backup_status'))}",
        ])
        policy = report.get("policy")
        if policy:
            lines.append(f"Daily cap ₹{policy['daily_loss_limit_inr']:,} · drawdown ₹{policy['baseline_drawdown_limit_inr']:,} "
                         f"· aggregate ₹{policy['aggregate_open_risk_limit_inr']:,}")
        remaining = report.get("remaining_inr")
        if remaining:
            lines.append(f"Remaining ₹ · daily {remaining['daily']} · aggregate {remaining['aggregate']} "
                         f"· drawdown {remaining['drawdown']}")
        for kind, sample in report.get("paper_execution_samples", {}).items():
            lines.append(f"{_h(kind)} · {sample['completed']} closes · net INR {_h(sample['net_pnl_inr'])}")
        progress = report.get("qualification_progress") or {}
        if report.get("assessment_delivery"):
            lines.append(f"Closing assessment · {_h(report['assessment_delivery'])}")
        if progress.get("inventory"):
            inv = progress["inventory"]
            lines.append(f"Verified {inv['total']} · complete {len(inv['complete'])} · incomplete {len(inv['incomplete'])}")
            lines.append("Paper blocked · " + _h(", ".join(progress["paper_blockers"])))
            for item in progress["strategies"]:
                counts = item["evaluation"]
                lines.append(f"{_h(item['strategy_id'])} · {counts['evaluated']} evaluations · {counts['signals']} signals "
                             f"· {counts['selected']} hypothetical · {_h(item['feasibility']['status'])}")
                lines.append(f"A {_h(item['stage_a'])} · {_h(item['assessed_at'] or 'unassessed')} · "
                             f"OOS {_h(item['oos'] if item['oos'] is not None else 'unknown')} · "
                             f"B {_h((item['stage_b'] or {}).get('observed_paper_trades', 'unknown'))} forward")
        elif progress:
            lines.append("Qualification progress unavailable")
        for detail in report.get("evidence_coverage", {}).get("sessions", []):
            lines.append(f"• Verified minutes {_h(detail['captured_minutes'])}/{_h(detail['expected_minutes'])} "
                         f"| Rejected {_h(detail['rejected_observations'])}")
        if report.get("strategy_performance"):
            lines.append("")
            lines.append("<b>Strategy Breakdown</b>")
            for sp in report["strategy_performance"]:
                sp_badge = _pnl_badge(sp.get("net_pnl_inr"))
                lines.append(
                    f"  {sp_badge} <code>{_h(sp['strategy_id'])}@{_h(sp['strategy_version'])}</code>\n"
                    f"      sig=<b>{_h(sp['signals_generated'])}</b> | sel=<b>{_h(sp['times_selected'])}</b> | "
                    f"trades=<b>{_h(sp['trades_executed'])}</b> | net=<b>₹{_h(sp['net_pnl_inr'])}</b> | rej=<b>{_h(sp['rejected_opportunities'])}</b>"
                )

        json_bytes = export_eod_evidence_json(
            report,
            decision_log=decision_log if decision_log is not None else self.dashboard_state.runtime.state.decision_log,
            operational_events=operational_events or [],
        )
        csv_bytes = export_eod_trades_csv(report.get("trades", []))
        attachments = [
            (f"eod_evidence_{day}.json", json_bytes, f"EOD structured audit evidence ({day})"),
            (f"eod_trades_{day}.csv", csv_bytes, f"EOD trade records CSV ({day})"),
        ]
        return self._enqueue(text="\n".join(lines), critical=True, attachments=attachments)

    # ------------------------------------------------------------------
    # Inbound Command Authorization, Replay/Expiry & Handlers
    # ------------------------------------------------------------------

    def handle_update(self, update: dict, *, now: datetime | None = None) -> str | None:
        """Validate update authenticity, replay/expiry protection, and dispatch command."""
        if not isinstance(update, dict):
            return None
        upd_id = update.get("update_id")
        if type(upd_id) is not int:
            return None
        with self._state_lock:
            if upd_id in self._seen_update_set:
                return None  # Duplicate / replayed update
            if len(self._seen_updates) == self._seen_updates.maxlen:
                old = self._seen_updates.popleft()
                self._seen_update_set.discard(old)
            self._seen_updates.append(upd_id)
            self._seen_update_set.add(upd_id)

        msg = update.get("message")
        if not isinstance(msg, dict):
            return None
        chat = msg.get("chat") or {}
        sender = msg.get("from") or {}
        chat_id = chat.get("id")
        chat_type = chat.get("type")
        user_id = sender.get("id")

        # Strict authorization: private chat + matching chat_id + matching allowed_user_id.
        if (
            chat_type != "private"
            or chat_id != self.config.chat_id
            or user_id != self.config.allowed_user_id
        ):
            self._record_error(f"Rejected unauthorized Telegram command (chat_type={chat_type})")
            return None

        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            return None

        # Reject stale or expired commands.
        msg_ts = msg.get("date")
        ref_now = (now or datetime.now(timezone.utc)).timestamp()
        if type(msg_ts) is int and (ref_now - msg_ts) > self.stale_command_seconds:
            reply = "Command rejected: message expired (stale command)."
            self._enqueue(text=reply, critical=True)
            return reply

        reply = self._dispatch_command(text, user_id=user_id, chat_id=chat_id, now_ts=ref_now)
        if reply:
            self._enqueue(text=reply, critical=True)
        return reply

    def _dispatch_command(self, text: str, *, user_id: int, chat_id: int, now_ts: float) -> str:
        parts = text.split()
        cmd = parts[0].split("@")[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "/start":
            ov = self.dashboard_state.overview()
            is_ready = bool(ov.get("paper_ready"))
            return (
                "🤖 <b>Trading-Algorithm Supervisor Connected</b>\n\n"
                f"<b>Mode:</b> <b>{_h(str(ov.get('mode', 'unknown')).upper())}</b>\n"
                f"<b>Ready:</b> <b>{'YES' if is_ready else 'NO (Safe/Restricted)'}</b>\n\n"
                "Use /help to list monitoring and control commands."
            )

        if cmd == "/help":
            return (
                "📘 <b>Available Commands</b>\n\n"
                "<b>Monitoring</b>\n"
                "• /status — System health, mode, heartbeat &amp; connectivity\n"
                "• /market — Market intelligence &amp; regime\n"
                "• /strategy — Strategy status, signals &amp; reasoning\n"
                "• /positions — Open paper positions\n"
                "• /pnl — Daily &amp; cumulative realized P&amp;L\n"
                "• /trades — Today's executed paper trades\n"
                "• /risk — Risk utilization, limits &amp; latches\n"
                "• /research — Research &amp; qualification status (read-only)\n"
                "• /report — Latest daily report (read-only)\n\n"
                "<b>Remote Controls (2-Step Confirmation)</b>\n"
                "• /reconciliation — Inspect the last account read\n• /recover — Verify flat account and return to paused\n"
                "• /pause — Pause new entries\n"
                "• /resume — Resume eligible entries\n"
                "• /emergency — Invoke emergency stop\n"
                "• <code>/confirm &lt;CODE&gt;</code> | /cancel — Confirm or cancel pending control"
            )

        if cmd == "/status":
            ov = self.dashboard_state.overview()
            conn = ov.get("connectivity") or {}
            fy = conn.get("fyers") or {}
            mb = conn.get("megabull") or {}
            mkt = ov.get("market_status") or {}
            fy_badge = "🟢" if fy.get("connected") else "🔴"
            mb_badge = "🟢" if mb.get("connected") else "🔴"
            return (
                "📡 <b>[SYSTEM STATUS]</b>\n\n"
                f"<b>Mode:</b> <b>{_h(str(ov.get('mode')).upper())}</b>\n"
                f"<b>Session Active:</b> <b>{_h(ov.get('session_active'))}</b>\n"
                f"<b>Heartbeat fresh:</b> {_h(ov.get('heartbeat_fresh'))} | <b>Pre-market passed:</b> {_h(ov.get('pre_market_passed'))}\\n"
                f"<b>Heartbeat (UTC):</b> <code>{_h(ov.get('last_heartbeat_utc') or 'none yet')}</code>\n\n"
                "<b>Safety Latches</b>\n"
                f"• <b>Paused:</b> <b>{_h(ov.get('paused'))}</b> | <b>Emergency Stop:</b> <b>{_h(ov.get('emergency_stop'))}</b> | <b>Uncertain:</b> <b>{_h(ov.get('crash_uncertain'))}</b>\n\n"
                "<b>Market &amp; Providers</b>\n"
                f"• <b>Market Phase:</b> <b>{_h(mkt.get('phase'))}</b> ({_h(mkt.get('reason'))})\n"
                f"• {fy_badge} <b>FYERS:</b> <b>{_h(fy.get('status'))}</b> ({_h('OK' if fy.get('connected') else fy.get('error'))})\n"
                f"Last paired minute {_h(fy.get('last_paired_minute'))} · {_h(fy.get('transport'))}\n"
                f"• {mb_badge} <b>MegaBull:</b> <b>{_h(mb.get('status'))}</b> ({_h('OK' if mb.get('connected') else mb.get('error'))})"
            )

        if cmd == "/market":
            intel = self.dashboard_state.intelligence()
            if not intel or intel.get("status") == "INSUFFICIENT DATA":
                return "📈 <b>[MARKET INTELLIGENCE]</b>\n\n<b>Status:</b> INSUFFICIENT DATA (no market ticks processed yet)."
            lines = [
                "📈 <b>[MARKET INTELLIGENCE]</b>",
                "",
                f"<b>As Of (UTC):</b> <code>{_h(intel.get('as_of_utc'))}</code>",
                f"<b>Shock Halt:</b> <b>{_h(intel.get('halt_entries'))}</b>",
                "",
                "<b>Indices</b>",
            ]
            for sym, v in (intel.get("indices") or {}).items():
                reg = v.get("regime") or {}
                lines.append(
                    f"• <b>{_h(sym)}:</b> close=<code>{_h(v.get('latest_close'))}</code>\n"
                    f"   regime=<b>{_h(reg.get('primary_regime'))}</b> | score=<b>{_h(v.get('composite_score'))}</b> | unc=<code>{_h(v.get('uncertainty'))}</code>"
                )
            cross = intel.get("cross_index") or {}
            lines.extend([
                "",
                f"<b>Cross-Index:</b> corr=<code>{_h(cross.get('correlation'))}</code> | div=<code>{_h(cross.get('divergence'))}</code>",
            ])
            return "\n".join(lines)

        if cmd == "/strategy":
            strats = self.dashboard_state.strategies().get("strategies", [])
            aud = self.dashboard_state.audit_logs().get("decisions", [])
            latest = aud[0] if aud else None
            lines = ["🧠 <b>[STRATEGY STATUS]</b>", ""]
            for s in strats:
                q = s.get("qualification") or {}
                elig = bool(q.get("stage_a_eligible"))
                authorization = ("Experimental paper" if s.get("experimental_authorized") else
                                 "Qualified paper" if s.get("qualified_authorized") else "Paper blocked")
                lines.append(f"• <code>{_h(s['strategy_id'])}@{_h(s['version'])}</code>: <b>{_h(q.get('status', 'candidate'))}</b> (StageA=<b>{elig}</b>) · {authorization}")
            lines.append("")
            if latest:
                lines.append(f"<b>Latest Decision</b> (<code>{_h(latest.get('as_of_utc'))}</code>): <b>{_h(latest.get('decision'))}</b>")
                if latest.get("selected_opportunity"):
                    sel = latest["selected_opportunity"]
                    lines.append(f"<b>Selected:</b> <code>{_h(sel.get('strategy_id'))}</code> → <b>{_h(sel.get('option_symbol'))}</b>\n{_h(sel.get('rationale'))}")
                elif latest.get("blockers"):
                    lines.append(f"<b>Blockers:</b> {_h(', '.join(latest['blockers']))}")
            else:
                lines.append("<b>Latest Decision:</b> none recorded yet.")
            return "\n".join(lines)

        if cmd == "/positions":
            pap = self.dashboard_state.paper_trading()
            if not pap.get("configured"):
                return "💼 <b>[POSITIONS]</b>\n\nMegaBull execution manager not configured."
            pos = pap.get("active_position")
            if not pos:
                return "💼 <b>[POSITIONS]</b>\n\n<b>FLAT</b> — No open paper positions."
            return (
                "💼 <b>[OPEN PAPER POSITION]</b>\n\n"
                f"<b>Instrument:</b> <b>{_h(pos.get('option_symbol'))}</b> ({_h(pos.get('side'))})\n"
                f"<b>Units:</b> <b>{_h(pos.get('units'))}</b> | <b>Status:</b> <b>{_h(pos.get('status'))}</b>\n\n"
                f"<b>Entry:</b> <b>₹{_h(pos.get('entry_price'))}</b>\n"
                f"<b>Stop-Loss:</b> <b>₹{_h(pos.get('stop_price'))}</b>\n"
                f"<b>Target:</b> <b>₹{_h(pos.get('target_price'))}</b>"
            )

        if cmd == "/pnl":
            pf = self.dashboard_state.portfolio()
            today_pnl = pf.get("realized_pnl_today_inr")
            tot_pnl = pf.get("total_realized_pnl_inr")
            return (
                "💰 <b>[P&amp;L SUMMARY (PAPER)]</b>\n\n"
                f"<b>Starting Baseline:</b> ₹{_h(pf.get('starting_capital_inr'))}\n"
                f"<b>Current Equity:</b> <b>₹{_h(pf.get('current_equity_inr'))}</b>\n\n"
                f"{_pnl_badge(today_pnl)} <b>Realized P&amp;L Today:</b> <b>₹{_h(today_pnl)}</b>\n"
                f"{_pnl_badge(tot_pnl)} <b>Total Realized P&amp;L:</b> <b>₹{_h(tot_pnl)}</b>\n\n"
                f"<b>Baseline Drawdown:</b> <b>₹{_h(pf.get('drawdown_from_baseline_inr'))}</b>"
            )

        if cmd == "/trades":
            trades = self.dashboard_state.paper_trading().get("completed_trades", [])
            if not trades:
                return "🧾 <b>[TRADES TODAY]</b>\n\nNo completed paper trades recorded."
            lines = [f"🧾 <b>[COMPLETED PAPER TRADES ({len(trades)})]</b>", ""]
            for t in trades[-10:]:
                badge = _pnl_badge(t.get("net_pnl_inr"))
                lines.append(
                    f"{badge} <b>{_h(t.get('option_symbol'))}</b> (<code>{_h(t.get('strategy_id'))}</code>)\n"
                    f"    ₹{_h(t.get('entry_price'))} → ₹{_h(t.get('exit_price'))} | "
                    f"<b>Net ₹{_h(t.get('net_pnl_inr'))}</b> (<i>{_h(t.get('exit_reason'))}</i>)"
                )
            return "\n".join(lines)

        if cmd == "/risk":
            pf = self.dashboard_state.portfolio()
            limits = pf.get("remaining_inr") or {}
            return (
                "🛡️ <b>[RISK &amp; LIMITS]</b>\n\n"
                f"<b>Capital Baseline:</b> ₹{_h(APPROVED_POLICY.starting_capital_inr)}\n"
                f"<b>Max Risk / Trade:</b> ₹{_h(APPROVED_POLICY.planned_trade_risk_inr)}\n\n"
                f"Aggregate open risk limit ₹{APPROVED_POLICY.aggregate_open_risk_limit_inr:,}\n"
                f"Minimum net reward/risk ≥ {APPROVED_POLICY.initial_min_net_reward_per_risk}×\n"
                f"Remaining ₹ · daily {limits.get('daily', 'unknown')} · aggregate {limits.get('aggregate', 'unknown')} · drawdown {limits.get('drawdown', 'unknown')}\n"
                f"<b>Daily Loss Limit:</b> ₹{_h(APPROVED_POLICY.daily_loss_limit_inr)}\n"
                f"<b>Daily Stop Latched:</b> <b>{_h(pf.get('daily_stop'))}</b>\n\n"
                f"<b>Max Drawdown:</b> ₹{_h(APPROVED_POLICY.baseline_drawdown_limit_inr)}\n"
                f"<b>Current Drawdown:</b> <b>₹{_h(pf.get('drawdown_from_baseline_inr'))}</b>\n"
                f"<b>Intervention Req:</b> <b>{_h(pf.get('intervention_required'))}</b>\n\n"
                f"<b>Trades Today:</b> <b>{_h(pf.get('completed_today'))}/{_h(pf.get('max_trades_per_day'))}</b>\n"
                f"<b>Uncertain:</b> <b>{_h(pf.get('uncertain'))}</b>"
            )

        if cmd == "/research":
            return format_research(self.dashboard_state.strategies())

        if cmd == "/report":
            aud = self.dashboard_state.audit_logs()
            reports = aud.get("daily_reports") or {}
            if not reports:
                return "📄 <b>[DAILY REPORT (READ-ONLY)]</b>\n\nNo end-of-day report generated yet."
            latest_day = sorted(reports)[-1]
            rep = reports[latest_day]
            fin = rep.get("financial_performance", {})
            trd = rep.get("trading_performance", {})
            net_pnl = fin.get("net_realized_pnl_inr", rep.get("net_pnl_inr", "0.00"))
            return (
                f"📄 <b>[LATEST DAILY REPORT — {_h(latest_day)}]</b>\n\n"
                f"<b>Status:</b> <b>{_h(rep.get('report_status', 'generated'))}</b>\n"
                f"<b>Trades:</b> <b>{_h(trd.get('total_trades', rep.get('trades_completed', 0)))}</b>\n"
                f"{_pnl_badge(net_pnl)} <b>Net P&amp;L:</b> <b>₹{_h(net_pnl)}</b>"
            )

        if cmd == "/reconciliation":
            data = self.dashboard_state.paper_trading()
            account = data.get("last_account_observation", {})
            pos = data.get("active_position") or {}
            return (f"Tracked {_h(pos.get('status', 'flat'))} · {_h(pos.get('option_symbol'))} · {_h(pos.get('units'))} units\n"
                    f"Broker observation {_h(account.get('checked_utc'))} · positions {_h(account.get('positions'))}\n"
                    f"Outstanding {_h(account.get('outstanding_ids'))} · unattributed {_h(account.get('unattributed_order_ids'))}\n"
                    f"Execution uncertainty {_h(data.get('exec_uncertain'))} · daily stop {_h(data.get('daily_stop'))}")
        if cmd in ("/pause", "/resume", "/emergency", "/recover"):
            action_map = {"/pause": "pause", "/resume": "resume", "/emergency": "emergency_stop", "/recover": "clear_intervention"}
            action = action_map[cmd]
            code = secrets.token_hex(3).upper()
            with self._state_lock:
                self._pending_confirmations[code] = {
                    "action": action,
                    "user_id": user_id,
                    "chat_id": chat_id,
                    "expires_at": now_ts + self.confirmation_ttl_seconds,
                }
            extra = "\n<i>(Disables entries &amp; requests cancellation of the tracked pending entry; does NOT auto-liquidate open positions)</i>" if action == "emergency_stop" else ""
            icon = "🚨" if action == "emergency_stop" else "⚠️"
            return (
                f"{icon} <b>Confirm {_h(action)}</b>{extra}\n\n"
                f"Reply within <b>{self.confirmation_ttl_seconds}s</b>:\n"
                f"/confirm {code} \n\n"
                "Or reply /cancel."
            )

        if cmd == "/cancel":
            with self._state_lock:
                self._pending_confirmations.clear()
            return "Pending control confirmation cancelled."

        if cmd == "/confirm":
            if not arg:
                return "Usage: <code>/confirm &lt;CODE&gt;</code>"
            code = arg.upper()
            with self._state_lock:
                pending = self._pending_confirmations.pop(code, None)
            if not pending:
                return "❌ Invalid or already used confirmation code."
            if now_ts > pending["expires_at"]:
                return "⏳ Confirmation code expired. Re-issue command."
            if pending["user_id"] != user_id or pending["chat_id"] != chat_id:
                return "Unauthorized confirmation."
            action = pending["action"]
            try:
                res = self.dashboard_state.handle_control(action, {})
            except Exception as exc:
                return f"❌ Control '<b>{_h(action)}</b>' rejected: {_h(exc)}"
            if action == "emergency_stop":
                pap = self.dashboard_state.paper_trading()
                pos = pap.get("active_position")
                pos_note = f"Open position <b>REMAINS OPEN (not liquidated)</b>: <code>{_h(pos.get('option_symbol'))}</code>" if pos else "Account is flat."
                return f"🚨 <b>[EMERGENCY STOP ACTIVATED]</b>\n\n<b>Actions:</b> {_h(', '.join(res.get('actions', [])))}\n\n{pos_note}"
            return f"✅ Control '<b>{_h(action)}</b>' succeeded.\n<b>Paused:</b> <b>{_h(res.get('state', {}).get('paused'))}</b>"

        return "Unknown command. Send /help for supported commands."


def discover_telegram_ids(*, timeout_seconds: int = 30) -> dict:
    """Safely discover user_id and private chat_id after sending /start to your bot locally."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or ":" not in token:
        raise ValueError("Set TELEGRAM_BOT_TOKEN in .env before running telegram-setup")
    client = TelegramBotClient(token)
    bot_info = client.get_me()
    updates = client.get_updates(timeout=min(timeout_seconds, 25))
    matches = []
    for upd in updates:
        msg = upd.get("message") if isinstance(upd, dict) else None
        if not isinstance(msg, dict):
            continue
        chat = msg.get("chat") or {}
        sender = msg.get("from") or {}
        if chat.get("type") == "private" and isinstance(chat.get("id"), int) and isinstance(sender.get("id"), int):
            matches.append({
                "chat_id": chat["id"],
                "allowed_user_id": sender["id"],
                "text": msg.get("text", ""),
            })
    return {
        "bot_username": bot_info.get("username"),
        "private_messages_found": len(matches),
        "latest_match": matches[-1] if matches else None,
        "instructions": (
            "Copy chat_id -> TELEGRAM_CHAT_ID and allowed_user_id -> TELEGRAM_ALLOWED_USER_ID in .env, "
            "then set TELEGRAM_ENABLED=true."
            if matches
            else "Send /start to your bot in Telegram private chat, then re-run `python -m trading telegram-setup`."
        ),
    }


def send_connectivity_test() -> dict:
    """Send an explicit connectivity test message without touching trading or portfolio state."""
    cfg = TelegramConfig.from_env()
    if not cfg.enabled:
        raise ValueError("Set TELEGRAM_ENABLED=true in .env before running telegram-test")
    if not cfg.valid or cfg.chat_id is None:
        raise ValueError(cfg.error or "Invalid Telegram configuration")
    client = TelegramBotClient(cfg.bot_token)
    now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    client.send_message(
        cfg.chat_id,
        (
            "🧪 <b>[CONNECTIVITY TEST]</b>\n\n"
            f"Trading-Algorithm Telegram link verified at <code>{_h(now_ist)}</code>.\n\n"
            "<i>No trades or portfolio changes made.</i>"
        ),
    )
    return {"sent": True, "label": "CONNECTIVITY TEST", "chat_id": cfg.chat_id, "sent_at_ist": now_ist}
