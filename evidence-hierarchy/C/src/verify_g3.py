# -*- coding: utf-8 -*-
"""Plan C verification — invariants + unit-count checks (against QA answers and rulebook measurements) + verbalizer leakage check + BuildMeta presence. Output → C/logs/verify_g3.json"""
import os, sys, json, glob, csv, random
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../../common/src"))); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from meta import ROOT, P
from store import Store
from verbalizer import verbalize
from verbalizer.names import NameBook
import verbalizer_l3  # noqa
C = os.path.join(ROOT, "C")
EXPECTED = {  # (value, source)
    "pair": (8406546, "QA C-T3-02 sandwich_pairs"), "pair_if_address_keyed": (74331902, "QA C-T3-02 sandwich_pairs_if_address_keyed"),
    "swaps": (2157257, "QA C-T3-01"), "swap_txs": (1381295, "QA C-T3-01"), "pools": (23944, "QA C-T3-01"), "contracts": (18157, "QA C-T3-01"),
    "run": (479146, "QA C-T4-09 runs"), "cycle_tx": (328149, "QA evidence/t3.json space.arb_txs (README 328,149); the rulebook §4 figure is 330,428"),
    "liq_qa8": (882, "QA C-T3-16 union_txs (8 topic0 ∪ 5 selector)"), "liq_event_txs": (670, "QA C-T3-14 event_txs"), "liq_selector_txs": (880, "QA C-T3-15 selector_txs"), "liq_failed": (186, "QA C-T3-16 failed_txs"),
    "liq_t38": (1979, "rulebook §4 regex: 38 topics ∪ selectors (broader MEV-detection space)"), "liq_t33": (1592, "rulebook §4/§6.3: 33 topics after semantic audit ∪ selectors"),
    "sweep_star": (245, "W26 labeling methodology B-6 sweep hubs (MIN_FEEDERS=500) — before removing 2 factory duplicates; w26_entities has 243"),
    "t2_sweep_binance": (748, "QA C-T2-02 sweep"), "t2_in_d_binance": (222405, "QA C-T2-02 in_d"), "t2_out_d_binance": (15582, "QA C-T2-02 out_d"),
}
LEAK = ["Dune", "dune", "supported", "contradicted", "anchor_gold", "silver", "flow_gold"]

def main():
    st = Store(plan="C", threads=8, memory="24GB"); nb = NameBook(); out = {"counts": {}, "invariants": {}, "leak": {}, "buildmeta": {}}
    summ = json.load(open(os.path.join(C, "logs", "build_g3_summary_full.json")))
    cnt = {"pair": st.scalar("SELECT count(*) FROM g3_pair"), "pair_if_address_keyed": summ["counts"]["pair_if_address_keyed"],
           **{k: summ["counts"]["swap_surface"][j] for k, j in (("swaps", "swaps"), ("swap_txs", "txs"), ("pools", "pools"), ("contracts", "contracts"))},
           "run": st.scalar("SELECT count(*) FROM g3_run"), "cycle_tx": st.scalar("SELECT count(*) FROM g3_cycle_tx"),
           "liq_qa8": st.scalar("SELECT count(*) FROM g3_liq_bundle WHERE in_space_qa8"), "liq_event_txs": st.scalar("SELECT count(*) FROM g3_liq_bundle WHERE n_events > 0"),
           "liq_selector_txs": st.scalar("SELECT count(*) FROM g3_liq_bundle WHERE n_selector_calls > 0"), "liq_failed": st.scalar("SELECT count(*) FROM g3_liq_bundle WHERE in_space_qa8 AND NOT success"),
           "liq_t38": st.scalar("SELECT count(*) FROM g3_liq_bundle WHERE in_space_t38"), "liq_t33": st.scalar("SELECT count(*) FROM g3_liq_bundle WHERE in_space_t33"),
           "sweep_star": st.scalar("SELECT count(*) FROM g3_sweep_star")}
    bn = st.one("SELECT * FROM g3_sweep_star WHERE hub='0x28c6c06298d514db089934071355e5743bf21d60'") or {}
    cnt.update(t2_sweep_binance=bn.get("n_sweep_senders_min3"), t2_in_d_binance=bn.get("in_d"), t2_out_d_binance=bn.get("out_d"))
    for k, (exp, src) in EXPECTED.items():
        out["counts"][k] = {"built": cnt.get(k), "expected": exp, "match": cnt.get(k) == exp, "source": src}
    # sweep-hub cross-check: intersection with the 243 sweep entities in w26_entities
    ents = st.q(f"SELECT entity_address FROM read_parquet('{P['labeling']}/w26_entities.parquet') WHERE entity_method='sweep'")
    E = {r["entity_address"] for r in ents}; H = {r["hub"] for r in st.q("SELECT hub FROM g3_sweep_star")}
    out["counts"]["sweep_vs_w26_entities"] = {"built": len(H), "w26_entities_sweep": len(E), "intersection": len(H & E), "only_built": sorted(H - E)[:10], "only_w26": sorted(E - H)[:10]}
    fac = {r["entity_address"] for r in st.q(f"SELECT entity_address FROM read_parquet('{P['labeling']}/w26_entities.parquet') WHERE entity_method='factory'")}
    out["counts"]["sweep_hubs_also_factory"] = len(H & fac)
    out["counts"]["run_length_hist"] = {str(r["length"]): r["n"] for r in st.q("SELECT CASE WHEN length>10 THEN 11 ELSE length END length, count(*) n FROM g3_run GROUP BY 1 ORDER BY 1")}
    # invariants
    out["invariants"] = summ["invariants"]; out["invariants"]["tables"] = summ["tables"]; out["invariants"]["edges"] = summ["edges"]
    # dangling edges (are src/dst present in the unit tables?)
    idsql = {"pair": "SELECT CAST(pair_id AS VARCHAR) id FROM g3_pair", "run": "SELECT CAST(run_id AS VARCHAR) FROM g3_run", "cycle_tx": "SELECT tx_hash FROM g3_cycle_tx", "liq_bundle": "SELECT tx_hash FROM g3_liq_bundle", "pool_window": "SELECT pool || '|' || CAST(w0 AS VARCHAR) FROM g3_pool_window"}
    dang = {}
    for e in ("e_contains", "e_precedes", "e_same_initiator", "e_overlaps"):
        n = 0
        for side in ("src", "dst"):
            for t, sql in idsql.items():
                n += st.scalar(f"SELECT count(*) FROM {e} WHERE {side}_type='{t}' AND {side}_id NOT IN ({sql})")
        dang[e] = n
    out["invariants"]["dangling_intra_edges"] = dang
    # leakage check: sampled sentences per unit type + entity names
    names = [r["name"] for r in st.q("SELECT DISTINCT name FROM l4_entity WHERE entity_kind IN ('dune_owner','cex') AND length(name) >= 4")]
    names = [n for n in names if n and n.lower() not in ("uniswap", "curve", "balancer", "aave", "compound", "maker", "morpho", "euler", "weth", "usdc", "usdt", "wrapped ether", "tether", "usd coin", "ethereum")]
    leak = {"sampled": 0, "hits": {}, "examples": []}
    syms = {str(r["s"]).lower() for r in st.q("SELECT symbol s FROM l1_contract_meta WHERE symbol IS NOT NULL UNION ALL SELECT name FROM l1_contract_meta WHERE name IS NOT NULL")}
    import re
    lowered = [(n, re.compile(r"(?<![0-9a-z])" + re.escape(n.lower()) + r"(?![0-9a-z])")) for n in names if len(n) >= 5 and n.lower() not in syms]   # drop entity names that coincide with token symbols/names + match on word boundaries
    for t in ("pair", "run", "cycle_tx", "liq_bundle", "sweep_star", "pool_window", "index", "type_index"):
        rows = st.q(f"SELECT * FROM g3_{t} USING SAMPLE 2000") if t not in ("index", "sweep_star") else st.q(f"SELECT * FROM g3_{t}")
        for r in rows:
            s = verbalize("L3", t, r, nb); leak["sampled"] += 1; sl = s.lower()
            for w in LEAK:
                if w in s: leak["hits"][w] = leak["hits"].get(w, 0) + 1; leak["examples"].append((t, w, s[:120]))
            for n, rx in lowered:
                if rx.search(sl): leak["hits"]["entity:" + n] = leak["hits"].get("entity:" + n, 0) + 1; leak["examples"].append((t, n, s[:120]))
    leak["examples"] = leak["examples"][:20]; out["leak"] = leak
    # BuildMeta
    tables = [f"g3/{os.path.basename(p)[:-8]}" for p in glob.glob(f"{C}/g3/*.parquet")] + [f"membership/{os.path.basename(p)[:-8]}" for p in glob.glob(f"{C}/membership/*.parquet")] + [f"edges/{os.path.basename(p)[:-8]}" for p in glob.glob(f"{C}/edges/*.parquet")] + ["edges/realizes"]
    out["buildmeta"] = {t: os.path.exists(os.path.join(C, "_build_meta", t.replace("/", "__") + ".json")) for t in tables}
    json.dump(out, open(os.path.join(C, "logs", "verify_g3.json"), "w"), ensure_ascii=False, indent=1, default=str)
    print(json.dumps(out["counts"], ensure_ascii=False, indent=1, default=str)); print("invariants:", {k: v for k, v in out["invariants"].items() if k not in ("tables",)}); print("leak:", out["leak"]["hits"], out["leak"]["sampled"]); print("buildmeta missing:", [k for k, v in out["buildmeta"].items() if not v])

if __name__ == "__main__":
    main()
