# -*- coding: utf-8 -*-
"""Plan C L3 verbalizer — sentences for analytical units.
Principle: unit type, pool and structural attributes only (counts, block gaps, sender sets). No Dune labels, entity names, claim outcomes or range net sums.
Registration: importing this module adds ("L3", <unit_type>) entries to the verbalizer registry."""
import os, sys, json
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../../common/src")))
from verbalizer import register, h8, amt
from verbalizer.names import PROTO

UNIT_KOR = {"pair": "sandwich adjudication unit (ordered pair)", "run": "wash-trading adjudication unit (consecutive run)", "cycle_tx": "arbitrage adjudication unit (multi-swap tx)", "liq_bundle": "liquidation adjudication unit",   # variable name kept for compatibility (values are English)
            "sweep_star": "sweep star (hub adjudication unit)", "pool_window": "pool window", "window": "window adjudication unit", "index": "adjudication unit index"}
SEL_NAME = {"0x00a718a9": "liquidationCall", "0xf5e3c462": "liquidateBorrow", "0x6f70e66f": "liquidate", "0xc3cecfd2": "absorb", "0xd8eabcb8": "liquidate(MarketParams)"}

def pool_name(nb, pool, contract=None, protocol=None):
    """pool key = address or address/poolId (UniV4·Balancer). Names come from contract_meta symbols."""
    if pool and "/" in pool:
        c, pid = pool.split("/", 1)
        return f"{PROTO.get(protocol, protocol or '')} pool {h8(pid)} (contract {h8(c)})"
    return nb.pool(pool or contract)

@register("L3", "pair")
def v_pair(r, nb):
    return (f"{UNIT_KOR['pair']}: {pool_name(nb, r['pool'], r.get('contract'), r.get('protocol'))} swap #{r['ord_i']} (block {r['b_i']}, sender {h8(r['sender_i'])}) and "
            f"#{r['ord_j']} (block {r['b_j']}, sender {h8(r['sender_j'])}), {r['n_between']} swaps in between, block gap {r['block_gap']}" + (" (same tx)" if r.get("same_tx") else ""))

@register("L3", "run")
def v_run(r, nb):
    return (f"{UNIT_KOR['run']}: on {nb.pool(r['pool'])} sender {h8(r['initiator'])} made {r['length']} consecutive swaps ({r['n_tx']} txs), "
            f"blocks {r['first_block']}~{r['last_block']} (span {r['span']}), pool order #{r['ord_first']}~#{r['ord_last']}")

@register("L3", "cycle_tx")
def v_cycle(r, nb):
    ven = ", ".join(PROTO.get(v, v) for v in str(r.get("venues") or "").split(",") if v)
    return (f"{UNIT_KOR['cycle_tx']}: block {r['block']} tx {h8(r['tx_hash'])}, {r['n_swaps']} swaps, {r['n_pools']} pools ({ven}), {r.get('n_tokens_moved', 0)} tokens moved, "
            f"sender {h8(r['sender'])} → {nb.contract(r.get('dest'))}, {'success' if r.get('success') else 'failed'}")

@register("L3", "liq_bundle")
def v_liq(r, nb):
    sels = ", ".join(SEL_NAME.get(s, s) for s in str(r.get("selectors") or "").split(",") if s)
    prot = ", ".join(PROTO.get(p, p) for p in str(r.get("protocols") or "").split(",") if p)
    fail = f", {r['n_selector_calls_failed']} failed selector calls" if r.get("n_selector_calls_failed") else ""
    return (f"{UNIT_KOR['liq_bundle']}: block {r['block']} tx {h8(r['tx_hash'])}, {r['n_events']} liquidation events · {r['n_selector_calls']} liquidation selector calls"
            f"{'(' + sels + ')' if sels else ''}{fail}, {'success' if r.get('success') else 'failed'}" + (f", protocols {prot}" if prot else "") + f", {r.get('n_token_transfers', 0)} token transfers")

@register("L3", "sweep_star")
def v_star(r, nb):
    eoa = "all EOA" if r.get("n_feeders_eoa") == r.get("n_feeders") else f"{r.get('n_feeders_eoa')} EOA"
    return f"{UNIT_KOR['sweep_star']}: hub {h8(r['hub'])}, {r['n_feeders']:,} feeders ({eoa}; each feeder sends value only to this hub), {r.get('in_n', 0):,} inbound value txs · {r.get('out_n', 0):,} outbound value txs"

@register("L3", "pool_window")
def v_pool_window(r, nb):
    return f"{UNIT_KOR['pool_window']}: {pool_name(nb, r['pool'], r.get('contract'), r.get('protocol'))} blocks {r['w0']}~{r['w1']}, {r['n_swaps']} swaps ({r['n_tx']} txs, {r['n_senders']} senders)"

@register("L3", "window")
def v_window(r, nb):
    sym = "ETH" if r.get("asset") in (None, "ETH") else nb.token(r["asset"])
    return (f"{UNIT_KOR['window']}: address {h8(r['address'])} {sym} window [{r['b0']}, {r['b1']}], {r['n_transfers']} transfers (received {r['n_in']} · sent {r['n_out']}), {r['n_counterparties']} counterparties"
            + (" — totals are computed from the member actions (G2)" ))

@register("L3", "index")
def v_index(r, nb):
    ex = json.loads(r["extra"]) if isinstance(r.get("extra"), str) and r["extra"] else (r.get("extra") or {})
    base = f"{UNIT_KOR['index']} {r['unit_type']} ({UNIT_KOR.get(r['unit_type'], r['unit_type'])}): {r['n_units']:,} in all of W26 — definition: {r.get('boundary_rule_id')}"
    if r["unit_type"] == "pair" and ex.get("n_if_address_keyed"):
        base += f"; {int(ex['n_if_address_keyed']):,} if pools are keyed by contract address (difference {int(ex['inflation']):,})"
    return base

@register("L3", "type_index")
def v_type_index(r, nb):
    return f"{UNIT_KOR.get(r['unit_type'], r['unit_type'])} units — {pool_name(nb, r['pool'], r.get('contract'), r.get('protocol'))}: {r['n_units']:,} in W26 (blocks {r['first_block']}~{r['last_block']})"
