"""Persist both reconciled fills and the resulting closed trade as a single transaction."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid5

from psycopg.types.json import Jsonb

from .archive import json_digest
from .validation import qualify_strategy_stage_b


def record_close(conn, trade):
    intent = UUID(trade["intent_id"])
    sid, version, symbol = (trade[k] for k in ("strategy_id", "strategy_version", "option_symbol"))
    if not (trade.get("stage_a_sha256") and trade.get("entry_fill_sha256") and trade.get("exit_fill_sha256")
            and trade["entry_order_id"] != trade["exit_order_id"] and trade["units"] > 0):
        raise ValueError("Missing verified paper fills")
    for leg, side, key in (("entry", "BUY", intent), ("exit", "SELL", uuid5(intent, "exit"))):
        proof = dict(fill_sha256=trade[leg + "_fill_sha256"], trade_sha256=json_digest(trade))
        conn.execute("""INSERT INTO trading_audit.paper_order_journal
                     (intent_id,broker_order_id,strategy_id,strategy_version,option_symbol,side,qty,price,status,payload)
                     VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'COMPLETE',%s) ON CONFLICT (intent_id) DO NOTHING""",
                     (key, trade[leg + "_order_id"], sid, version, symbol, side, trade["units"],
                      Decimal(trade[leg + "_price"]), Jsonb(proof)))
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
        if (trade["intent_id"] != str(intent) or trade["stage_a_sha256"] != stage_a_sha
                or (trade["strategy_id"], trade["strategy_version"]) != (sid, version)
                or datetime.fromisoformat(trade["closed_at_utc"]) != closed or Decimal(trade["net_pnl_inr"]) != net):
            raise ValueError("Paper ledger identity mismatch")
        for leg, side, key in (("entry", "BUY", intent), ("exit", "SELL", uuid5(intent, "exit"))):
            order = conn.execute("""SELECT broker_order_id,side,qty,price,payload FROM trading_audit.paper_order_journal
                                 WHERE intent_id=%s AND strategy_id=%s AND strategy_version=%s AND option_symbol=%s
                                 AND status='COMPLETE'""", (key, sid, version, trade["option_symbol"])).fetchone()
            proof = dict(fill_sha256=trade[leg + "_fill_sha256"], trade_sha256=json_digest(trade))
            if (not order or order[0] in seen or not proof["fill_sha256"] or order != (
                    trade[leg + "_order_id"], side, trade["units"], Decimal(trade[leg + "_price"]), proof)):
                raise ValueError("Paper fill verification failed")
            seen.add(order[0])
        trades.append(trade)
    return qualify_strategy_stage_b(trades, stage_a_eligible=True)
