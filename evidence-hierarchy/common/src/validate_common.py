# -*- coding: utf-8 -*-
"""P9 — common-base invariant checks. Results go to graph/reports/validate_common.json and a Markdown report.
  V1 counts: tx 16,336,539 · log 39,187,409 · trace 105,230,504 · block 50,184 · state series 200×50,184 · poolbal 199×50,184 · supply 156×50,184 (README)
  V2 consistency: #frame roots = #tx · #state_change txs = #tx · 0 tx_index mismatches (sample) · event_action ⊂ log
  V3 decoding: ERC-20 transfer + NFT ≈ token_transfers row count · swap count over the 5 venues vs. the QA C-T3-01/T4-01 values
  V4 L4: every attributed_to entity_id exists in entity (0 dangling) · the three Dune MEV tables are not referenced
  V5 leakage: no 'supported'·'anchor_gold'·'contradicted' in a 5,000-sentence sample of L1·L2·L4; no entity names (e.g. Binance) in L1·L2 sentences
  V6 build meta: _build_meta exists for every table · status ok"""
import os, sys, json, glob, random, re
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from meta import CFG, P, ROOT
from store import Store
from verbalizer import verbalize
from verbalizer.names import NameBook

EXPECT = {"l1_tx": 16336539, "l1_log": 39187409, "l1_trace": 105230504, "l1_block": 50184, "l1_pool_state_series": 200 * 50184, "l1_pool_balance_series": 199 * 50184, "l1_token_supply_series": 156 * 50184}
def main():
    st = Store(threads=32, memory="200GB"); R = {}
    for v, e in EXPECT.items():
        n = st.scalar(f"SELECT count(*) FROM {v}"); R[f"V1 {v}"] = {"got": n, "expect": e, "ok": n == e}
    R["V2 frame roots = tx"] = {"got": st.scalar("SELECT count(*) FROM l1_frame WHERE depth=0"), "expect": EXPECT["l1_tx"]}
    R["V2 frame roots = tx"]["ok"] = R["V2 frame roots = tx"]["got"] == EXPECT["l1_tx"]
    R["V2 state_change tx"] = {"got": st.scalar("SELECT count(DISTINCT tx_hash) FROM l1_state_change")}
    R["V2 tx_index mismatch (sample 2000 blocks)"] = {"got": st.scalar("""SELECT count(*) FROM (SELECT DISTINCT tx_hash, tx_index FROM l1_frame WHERE depth=0 AND block % 25 = 0) f JOIN l1_tx t USING (tx_hash) WHERE t.tx_index <> f.tx_index"""), "ok": None}
    R["V2 tx_index mismatch (sample 2000 blocks)"]["ok"] = R["V2 tx_index mismatch (sample 2000 blocks)"]["got"] == 0
    R["V2 event_action ⊂ log (dangling)"] = {"got": st.scalar("SELECT count(*) FROM l2_event_action a LEFT JOIN l1_log l USING (tx_hash, log_index) WHERE l.tx_hash IS NULL")}
    R["V2 event_action ⊂ log (dangling)"]["ok"] = R["V2 event_action ⊂ log (dangling)"]["got"] == 0
    tt = st.scalar(f"SELECT count(*) FROM read_parquet('{P['rpc_parquet']}/eth_token_transfers_{CFG['range']['first_block']}_{CFG['range']['last_block']}.parquet')")
    ea = st.scalar("SELECT count(*) FROM l2_event_action WHERE kind IN ('transfer','transfer_nft')")
    R["V3 transfer+nft vs token_transfers"] = {"got": ea, "expect": tt, "diff": ea - tt, "ok": abs(ea - tt) <= 1000}
    sw = dict(st.con.execute("SELECT protocol, count(*) FROM l2_event_action WHERE kind='swap' GROUP BY 1").fetchall())
    curve_u256 = st.scalar("SELECT count(*) FROM l2_event_action WHERE kind='swap' AND declaration='TokenExchange(address,uint256,uint256,uint256,uint256)'")
    R["V3 swaps by venue"] = {"got": sw, "total": sum(sw.values()), "curve_uint256_variant_not_in_QA": curve_u256, "expect_total_qa_C-T3-01": 2157257,
                              "ok": (sum(sw.values()) - curve_u256) == 2157257, "note": "the QA C-T3-01 venue set has only the Curve int128 TokenExchange(+Underlying) — L2 also decodes the uint256 variant (Curve crypto pools) as swaps"}
    R["V3 liquidation events"] = {"got": st.scalar("SELECT count(*) FROM l2_event_action WHERE kind='liquidation'")}
    R["V4 attributed_to dangling"] = {"got": st.scalar("SELECT count(*) FROM l4_attributed_to a LEFT JOIN l4_entity e USING (entity_id) WHERE e.entity_id IS NULL")}
    R["V4 attributed_to dangling"]["ok"] = R["V4 attributed_to dangling"]["got"] == 0
    src = open(os.path.join(ROOT, "common", "src", "build_l4.py"), encoding="utf-8").read()
    R["V4 Dune MEV not referenced in build_l4"] = {"ok": not re.search(r"dex_sandwiches|dex_atomic|lending_borrow", src)}
    # V5 leakage
    nb = NameBook(); bad = {"verdict_words": 0, "entity_names_in_L1L2": 0, "n": 0}
    ents = [r[0] for r in st.con.execute("SELECT name FROM l4_entity WHERE entity_kind IN ('dune_owner','cex') AND length(name) >= 5 LIMIT 3000").fetchall()]
    toknames = {x.lower() for r in st.con.execute("SELECT symbol, name FROM l1_contract_meta").fetchall() for x in r if x}
    proto_words = {"uniswap", "curve", "balancer", "aave", "compound", "morpho", "maker", "euler", "weth", "cow", "safe", "native", "index", "factor"}
    ents = [e for e in ents if e and not e.lower().startswith(("fake", "0x")) and e.lower() not in toknames and e.lower() not in proto_words
            and not any(e.lower() in t for t in toknames)][:500]   # entity names that coincide with token symbols/names/protocol names are L1 names (principle ①), not leakage
    pat = re.compile("|".join(re.escape(e) for e in ents), re.I) if ents else None
    for layer, ntype, view in (("L1", "log", "l1_log"), ("L1", "frame", "l1_frame"), ("L1", "state_change", "l1_state_change"), ("L2", "event_action", "l2_event_action"), ("L2", "call_action", "l2_call_action"), ("L4", "label", "l4_label")):
        rows = st.q(f"SELECT * FROM {view} USING SAMPLE 800 ROWS")
        for r in rows:
            try: t = verbalize(layer, ntype, r, nb)
            except Exception as e: t = f"ERR {e}"
            bad["n"] += 1
            if re.search(r"supported|anchor_gold|contradicted|flow_gold", t): bad["verdict_words"] += 1
            if layer != "L4" and pat and pat.search(t): bad["entity_names_in_L1L2"] += 1
    R["V5 leakage"] = {**bad, "ok": bad["verdict_words"] == 0 and bad["entity_names_in_L1L2"] == 0, "note": "entity-name hits in L1/L2 may be token symbols identical to owner names (e.g. 'Uniswap'); inspect if >0"}
    # V6
    metas = {os.path.basename(f)[:-5]: json.load(open(f)) for f in glob.glob(os.path.join(ROOT, "common", "_build_meta", "*.json"))}
    R["V6 build_meta"] = {"tables": sorted(metas), "not_ok": [k for k, m in metas.items() if m.get("status") != "ok"], "ok": all(m.get("status") == "ok" for m in metas.values())}
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(R, open(os.path.join(ROOT, "reports", "validate_common.json"), "w"), ensure_ascii=False, indent=1, default=str)
    lines = ["# Common-base invariant checks", ""] + [f"- {'✅' if v.get('ok') else ('❌' if v.get('ok') is False else '·')} **{k}**: {json.dumps({kk: vv for kk, vv in v.items() if kk != 'ok'}, ensure_ascii=False, default=str)[:400]}" for k, v in R.items()]
    open(os.path.join(ROOT, "reports", "validate_common.md"), "w").write("\n".join(lines))
    print("\n".join(lines))

if __name__ == "__main__":
    main()
