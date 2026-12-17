"""Persist both reconciled fills and the resulting closed trade as a single transaction."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid5

from psycopg.types.json import Jsonb

from .archive import json_digest
from .costs import policy_fingerprint
from .validation import qualify_strategy_stage_b


def reserve_entry(conn, intent, authorization):
    saved = conn.execute("""INSERT INTO trading_audit.paper_entry_intent(intent_id, entry_proof)
                            VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING intent_id""",
                         (UUID(intent), Jsonb(authorization))).fetchone()
    if not saved:
        raise ValueError("Paper intent already reserved")


def verify_entry(conn, intent, trade):
    if "execution_class" not in trade:
        return
    saved = conn.execute("SELECT entry_proof FROM trading_audit.paper_entry_intent WHERE intent_id=%s",
                         (intent,)).fetchone()
    if not saved or any(trade.get(k) != v for k, v in saved[0].items()):
        raise ValueError("Paper trade disagrees with entry authorization")
    if (trade["contract"]["symbol"] != trade["option_symbol"] or trade["contract"]["lot_size"] != trade["units"]
            or trade["decision_utc"] != trade["opened_at_utc"]):
        raise ValueError("Paper contract or decision timestamp mismatch")


def execution_class(trade):
    # Rows recorded before explicit classes required a verified Stage A digest.
    kind = trade.get("execution_class", "qualified_paper")
    sha = trade.get("stage_a_sha256")
    if (kind == "qualified_paper" and sha) or (kind == "experimental_paper" and sha is None):
        return kind
    raise ValueError("Invalid entry authorization")


def fill_proof(trade, leg):
    proof = dict(fill_sha256=trade[leg + "_fill_sha256"], trade_sha256=json_digest(trade))
    if "execution_class" in trade:
        proof.update({k: trade[k] for k in ("execution_class", "variant", "policy_sha256", "stage_a_sha256",
                                            "registry_sha256", "decision_utc", "decision_sha256", "contract")})
    return proof


def _verify_fill(conn, trade, leg, side, key, seen):
    sid, version = trade["strategy_id"], trade["strategy_version"]
    order = conn.execute("""SELECT broker_order_id,side,qty,price,payload FROM trading_audit.paper_order_journal
                         WHERE intent_id=%s AND strategy_id=%s AND strategy_version=%s AND option_symbol=%s
                         AND status='COMPLETE'""", (key, sid, version, trade["option_symbol"])).fetchone()
    proof = fill_proof(trade, leg)
    if (not order or order[0] in seen or not proof["fill_sha256"] or order != (
            trade[leg + "_order_id"], side, trade["units"], Decimal(trade[leg + "_price"]), proof)):
        raise ValueError("Paper fill verification failed")
    seen.add(order[0])


def record_close(conn, trade):
    intent = UUID(trade["intent_id"])
    sid, version, symbol = (trade[k] for k in ("strategy_id", "strategy_version", "option_symbol"))
    execution_class(trade)
    verify_entry(conn, intent, trade)
    if not (trade.get("entry_fill_sha256") and trade.get("exit_fill_sha256")
            and trade["entry_order_id"] != trade["exit_order_id"] and trade["units"] > 0):
        raise ValueError("Missing verified paper fills")
    seen = set()
    for leg, side, key in (("entry", "BUY", intent), ("exit", "SELL", uuid5(intent, "exit"))):
        proof = fill_proof(trade, leg)
        conn.execute("""INSERT INTO trading_audit.paper_order_journal
                     (intent_id,broker_order_id,strategy_id,strategy_version,option_symbol,side,qty,price,status,payload)
                     VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'COMPLETE',%s) ON CONFLICT (intent_id) DO NOTHING""",
                     (key, trade[leg + "_order_id"], sid, version, symbol, side, trade["units"],
                      Decimal(trade[leg + "_price"]), Jsonb(proof)))
        _verify_fill(conn, trade, leg, side, key, seen)
    conn.execute("""INSERT INTO trading_audit.paper_trade_ledger
                 (intent_id,strategy_id,strategy_version,option_symbol,net_pnl_inr,gross_pnl_inr,costs_inr,
                  exit_reason,closed_at_utc,payload) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                 ON CONFLICT (intent_id) DO NOTHING""",
                 (intent, sid, version, symbol, trade["net_pnl_inr"], trade["gross_pnl_inr"], trade["costs_inr"],
                  trade["exit_reason"], datetime.fromisoformat(trade["closed_at_utc"]), Jsonb(trade)))
    if conn.execute("SELECT payload FROM trading_audit.paper_trade_ledger WHERE intent_id=%s", (intent,)).fetchone()[0] != trade:
        raise ValueError("Conflicting paper close")


def evaluate_forward(conn, sid, version, stage_a_sha):
    trades = []
    seen = set()
    rows = conn.execute("""SELECT intent_id,closed_at_utc,net_pnl_inr,payload FROM trading_audit.paper_trade_ledger
                         WHERE strategy_id=%s AND strategy_version=%s ORDER BY closed_at_utc,trade_id""",
                        (sid, version)).fetchall()
    for intent, closed, net, trade in rows:
        verify_entry(conn, intent, trade)
        if (trade["intent_id"] != str(intent)
                or (trade["strategy_id"], trade["strategy_version"]) != (sid, version)
                or datetime.fromisoformat(trade["closed_at_utc"]) != closed or Decimal(trade["net_pnl_inr"]) != net):
            raise ValueError("Paper ledger identity mismatch")
        for leg, side, key in (("entry", "BUY", intent), ("exit", "SELL", uuid5(intent, "exit"))):
            _verify_fill(conn, trade, leg, side, key, seen)
        if execution_class(trade) == "qualified_paper" and trade["stage_a_sha256"] == stage_a_sha:
            if "execution_class" in trade and trade["policy_sha256"] != policy_fingerprint():
                raise ValueError("Forward cohort policy mismatch")
            trades.append(trade)
    return qualify_strategy_stage_b(trades, stage_a_eligible=True)
