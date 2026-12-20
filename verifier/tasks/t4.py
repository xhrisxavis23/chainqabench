# -*- coding: utf-8 -*-
"""T4 AMM wash trading — 40 items, recomputed independently of the answer-generation code.

Targets (pool, log-id lists, records) are read from the item text.
Approach:
  - venue totals are counted per signature and summed;
  - pool ordering uses SQL row_number, maximal same-initiator runs use SQL gaps-and-islands (rn − rn_per_sender),
    and the per-pool condition tally re-splits runs in python;
  - swap data is decoded by hex string slicing;
  - MEV exclusions are queried per transaction; actor net flows decode 3-topic Transfer logs directly;
  - ETH links: neighbours from SQL, breadth-first search in python, service addresses looked up in the week's label table (config.L4_LABELS);
  - sub-window counts use prefix-sum arrays;
  - the three statistical screens (Benford, roundness, Hill) are rewritten from the fixed definitions in the items.

Observation week (2026-11-12, W31 build): no case constant of either week is kept here. Every pool, block, transaction,
address and log id is parsed from the item text (release.question), so the same code serves W26 and W31. Week-dependent
inputs (parquet files, label table) come from lib.config through lib.common.
Verdicts of the 20_QA items (T4-02 · T4-05 · T4-06) follow the legacy v1 rule of prompts/T4_system.md (source_dataset
20_QA); the 30_QA items follow the verdict order of rulebook/T4_rulebook.md §4–§7 (same as the v2.1 prompt).
Where an answer field has a name in the question text or in the rulebook output contract (§9: ratio_token0, adjacent,
sandwich, lp_linked, …), the value is also returned under that name.
"""
import collections as C
import json
import math
import os
import re
from fractions import Fraction as _Fr

from Crypto.Hash import keccak as _kk

from lib.common import *
from lib import config
from lib.common import word as _w
from lib.release import question as _q

SPEC = {}
_MAXR = _Fr(5, 100)
_V2T, _V3T, _V4T = (topic0(VENUE_SIG[k]) for k in ("univ2", "univ3", "univ4"))


# ── Item text (the only source of case inputs) ───────────────────────────
_NUMW = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())}


def _addr_after(txt, lead):
    """The first address that follows the phrase `lead` in the item text."""
    return re.search(lead + r"\s*=?\s*(0x[0-9a-f]{40})\b", txt).group(1)


def _run_ref(qid):
    """20_QA run items: '<pool 0x…> … run beginning at block N … ten trades' -> (pool, N, swap count or None)."""
    txt = _q(qid)
    pool = _addr_after(txt, r"pool")
    b0 = int(re.search(r"beginning at block (\d+)", txt).group(1))
    m = (re.search(r"\b(\w+)[- ](?:trade|transaction) run", txt) or re.search(r"contains (\w+) trades", txt))
    n = _NUMW.get(m.group(1).lower()) if m else None
    return pool, b0, n


# ═════════════════════════════════════════════════════════════════════════
#  Statistical screens (shared by T4-07, T4-08, T4-10, T4-11, T4-27, T4-28, T4-31)
# ═════════════════════════════════════════════════════════════════════════
def _screen_all_pools(min_swaps=300):
    """The three screens as fixed by the items; decoding by string slicing.

    Two readings are produced: spec (one input-asset amount per swap) and delta (pool net changes d0 · d1)."""
    amt, dlt = {}, {}
    for r in rows(f"""SELECT address p, data d FROM read_parquet('{LOGS}')
                      WHERE topics[1]='{_V2T}' AND length(data)=2+4*64"""):
        d = r["d"]; a0i, a1i, a0o, a1o = (_w(d, k) for k in range(4))
        amt.setdefault(r["p"], []).append(a0i if a0i else a1i)
        q = dlt.setdefault(r["p"], [])
        if a0i - a0o: q.append(a0i - a0o)
        if a1i - a1o: q.append(a1i - a1o)

    def _benford(vals):
        n = len(vals); fd = C.Counter()
        for v in vals:
            t = str(abs(v)).lstrip("0")
            if t: fd[int(t[0])] += 1
        if sum(fd.values()) < 100: return None
        chi = sum((fd[d_] - n * math.log10(1 + 1 / d_)) ** 2 / (n * math.log10(1 + 1 / d_)) for d_ in range(1, 10))
        return dict(n=n, chi2=round(chi, 3), df=8, reject_5pct=chi > 15.507,
                    observed={d_: fd[d_] for d_ in range(1, 10)})

    def _round(vals):
        n = len(vals)
        if n < 100: return None
        rnd = 0
        for v in vals:
            a = abs(v)
            if a == 0: continue
            k = max(len(str(a)) - 3, 1)
            if a % (10 ** k) == 0: rnd += 1
        pr = rnd / n; se = math.sqrt(0.10 * 0.90 / n)
        z = (pr - 0.10) / se if se else 0.0
        return dict(n=n, rounded=rnd, p=round(pr, 6), z=round(z, 3), wash_signature=z <= 1.96)

    def _hill(vals):
        xs = sorted((abs(v) for v in vals if v != 0), reverse=True)
        if len(xs) < 50: return None
        k = max(int(len(xs) * 0.10), 20)
        if k > len(xs): return None
        xmin = xs[k - 1]
        if xmin <= 0: return None
        sm = sum(math.log(x / xmin) for x in xs[:k] if x > 0)
        if sm == 0: return None
        a = k / sm
        return dict(k=k, x_min=str(xmin), alpha=round(a, 4), in_range=bool(1 < a < 2))

    out = {}
    for var, src in (("spec", amt), ("delta", dlt)):
        res = []
        for pool, vals in src.items():
            if len(amt.get(pool, [])) < min_swaps: continue
            b, rr, h = _benford(vals), _round(vals), _hill(vals)
            if not (b and rr and h): continue
            f = sum([b["reject_5pct"], rr["wash_signature"], not h["in_range"]])
            res.append(dict(pool=pool, n_swaps=len(amt[pool]), variant=var,
                            benford=b, roundness=rr, hill=h, fails=f, flagged=f >= 2))
        fl = [x for x in res if x["flagged"]]
        top = max(res, key=lambda x: x["benford"]["chi2"]) if res else None
        out[var] = dict(n_tested=len(res), n_flagged=len(fl),
                        pct=round(100.0 * len(fl) / len(res), 1) if res else None,
                        top=dict(pool=top["pool"], chi2=top["benford"]["chi2"],
                                 z=top["roundness"]["z"], alpha=top["hill"]["alpha"]) if top else None,
                        fail_dist={k: sum(1 for x in res if x["fails"] == k) for k in range(4)},
                        pools=res)
    return out


def _stats():
    """Screen results. Slow, so they are cached in the verifier's own cache directory (CHAINQA_CACHE)."""
    p = os.path.join(CACHE_DIR, "t4_stats.json")
    if os.path.exists(p): return json.load(open(p))
    r = _screen_all_pools(300); os.makedirs(CACHE_DIR, exist_ok=True); json.dump(r, open(p, "w"), default=str); return r


# ═════════════════════════════════════════════════════════════════════════
#  Episode and surface recomputation (items T4-01 … T4-20)
# ═════════════════════════════════════════════════════════════════════════
def _vi_venue_counts():
    """Counted separately per signature and summed."""
    cnt = {k: int(one(f"SELECT count(*) n FROM read_parquet('{LOGS}') WHERE topics[1]='{topic0(v)}'")["n"])
           for k, v in VENUE_SIG.items()}
    cnt["curve_total"] = cnt["curve"] + cnt["curve_und"]
    tot = cnt["univ2"] + cnt["univ3"] + cnt["univ4"] + cnt["curve_total"] + cnt["balancer"]
    return dict(counts=cnt, total=tot)


def _vi_pool_runs(pool):
    """Swaps of one pool split into runs. Decoding by string slices, run split by a SQL window (rn − rn_per_sender)."""
    out = []
    for r in rows(f"""WITH s AS (
        SELECT l.block_number b, t.transaction_index ti, l.log_index li, l.transaction_hash tx,
               t.from_address tf, l.data d,
               row_number() OVER (ORDER BY l.block_number, t.transaction_index, l.log_index) rn,
               row_number() OVER (PARTITION BY t.from_address
                                  ORDER BY l.block_number, t.transaction_index, l.log_index) rs
        FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash
        WHERE l.address='{pool.lower()}' AND l.topics[1]='{_V2T}' AND length(l.data)=2+4*64)
      SELECT b, ti, li, tx, tf, d, rn - rs AS grp FROM s ORDER BY rn"""):
        out.append(dict(block=int(r["b"]), tx_index=int(r["ti"]), log_index=int(r["li"]), tx=r["tx"],
                        tx_from=r["tf"], grp=int(r["grp"]),
                        d0=_w(r["d"], 0) - _w(r["d"], 2), d1=_w(r["d"], 1) - _w(r["d"], 3)))
    runs, cur = [], []
    for s in out:
        if cur and s["grp"] == cur[-1]["grp"] and s["tx_from"] == cur[-1]["tx_from"]: cur.append(s)
        else:
            if cur: runs.append(cur)
            cur = [s]
    if cur: runs.append(cur)
    return out, runs


def _vi_judge(g):
    n = len(g); span = g[-1]["block"] - g[0]["block"]
    g0 = sum(abs(s["d0"]) for s in g); g1 = sum(abs(s["d1"]) for s in g)
    r0 = abs(sum(s["d0"] for s in g)); r1 = abs(sum(s["d1"] for s in g))
    f0 = _Fr(r0, g0) if g0 else None; f1 = _Fr(r1, g1) if g1 else None
    mn = min(x for x in (f0, f1) if x is not None)
    return dict(swap_count=n, ntx=len({s["tx"] for s in g}),
                first_block=g[0]["block"], last_block=g[-1]["block"], span=span,
                initiators=sorted({s["tx_from"] for s in g}),
                gross0=g0, gross1=g1, resid0=r0, resid1=r1,
                ratio0=str(f0), ratio1=str(f1),
                ratio0_f=float(f0) if f0 is not None else None,
                ratio1_f=float(f1) if f1 is not None else None,
                min_ratio_f=float(mn),
                c_6_1_count=2 <= n <= 10, c_6_2_span=span <= 200,
                c_6_3_closure=mn <= _Fr(5, 100),
                c_6_4_single_initiator=len({s["tx_from"] for s in g}) == 1)


def _vi_mev_checks(g, pool, sw):
    """Multi-pool arbitrage counted with one query per transaction, combined in python.
    Swaps of a different initiator between the run's first and last swap are counted on the pool's ordered swap list
    (a maximal same-sender run has none by definition; it is counted, not assumed)."""
    multi = 0
    for tx in sorted({s["tx"] for s in g}):
        k = int(one(f"""SELECT count(DISTINCT address) n FROM read_parquet('{LOGS}')
            WHERE transaction_hash='{tx}'
              AND topics[1] IN ('{_V2T}','{topic0(VENUE_SIG["univ3"])}')""")["n"])
        if k > 1: multi += 1
    per = {}
    for s in g: per.setdefault(s["tx"], []).append(s["d0"])
    rt = sum(1 for v in per.values() if len(v) > 1 and any(x > 0 for x in v) and any(x < 0 for x in v))
    key = lambda s: (s["block"], s["tx_index"], s["log_index"])
    lo, hi = key(g[0]), key(g[-1]); inis = {s["tx_from"] for s in g}
    vic = sum(1 for s in sw if lo < key(s) < hi and s["tx_from"] not in inis)
    return dict(sandwich_victims=vic, multi_pool_arb_tx=multi, same_tx_roundtrip=rt,
                passes=(vic == 0 and multi == 0 and rt == 0))


def _ep_of(pool, b0, n):
    """The maximal same-sender run of `pool` that begins at block b0 (and, if several begin there, has n swaps)."""
    def load():
        sw, runs = cache(("viruns", pool), lambda: _vi_pool_runs(pool))
        cand = [r for r in runs if r[0]["block"] == b0]
        if len(cand) > 1 and n is not None:
            cand = [r for r in cand if len(r) == n] or [r for r in cand if len({s["tx"] for s in r}) == n]
        if len(cand) != 1: raise LookupError(f"run at block {b0} in {pool}: {len(cand)} candidates")
        g = cand[0]
        j = _vi_judge(g); j["mev"] = _vi_mev_checks(g, pool, sw); j["runs"] = runs; j["sw"] = sw; j["g"] = g
        j["pool"] = pool
        return j
    return cache(("ep", pool, b0, n), load)


def _ep(qid):
    return _ep_of(*_run_ref(qid))


def _v1_verdict(j):
    """Legacy v1 (source_dataset 20_QA, prompts/T4_system.md). Run = maximal same-sender segment; conditions
    (1) 2–10 adjacent swaps with both directions, (2) span ≤ 200, (3) min ratio ≤ 0.05 (exact fractions),
    (4) one initiator or an ETH-linked entity, (5) not sandwich · cross-pool arbitrage · in-tx buy-and-resell.
    Scope: V4 / Curve / Balancer are out of scope under v1 (the runs here are UniV2); a group outside 2–10 swaps
    cannot be formed -> out_of_scope. A ledger-confirmed violation of (1)–(3) or confirmed MEV (5) ->
    contradicted/anchor_gold; unresolved linkage -> indeterminate/contested; all five with one initiator ->
    supported/anchor_gold (two-hop ETH linkage -> supported/silver)."""
    g = j["g"]; n = len(g)
    both = any({1, -1} <= {(s[k] > 0) - (s[k] < 0) for s in g} for k in ("d0", "d1"))
    c1 = 2 <= n <= 10 and both
    c2 = j["span"] <= 200
    c3 = j["c_6_3_closure"]                              # exact Fraction comparison in _vi_judge
    c4 = len(j["initiators"]) == 1
    m = j["mev"]; c5 = m["sandwich_victims"] == 0 and m["multi_pool_arb_tx"] == 0 and m["same_tx_roundtrip"] == 0
    cond = dict(c1=c1, c2=c2, c3=c3, c4=c4, c5=c5)
    if not 2 <= n <= 10: return ("out_of_scope", "out_of_scope", cond)
    if not (c1 and c2 and c3): return ("contradicted", "anchor_gold", cond)
    if not c5: return ("contradicted", "anchor_gold", cond)
    if not c4:
        inis = j["initiators"]; lk = [_link(*sorted((inis[0], b)), g[-1]["block"])["hops"] for b in inis[1:]]
        if all(h in (1, 2) for h in lk): return ("supported", "silver", cond)
        return ("indeterminate", "contested", cond)
    return ("supported", "anchor_gold", cond)


BALT = topic0(VENUE_SIG["balancer"])
CURT = topic0(VENUE_SIG["curve"])


def _curve_assets():
    """TokenExchange data words 0 (sold_id) and 2 (bought_id) read as python ints -> number of assets per pool."""
    mx = C.defaultdict(int)
    for r in rows(f"""SELECT address a, substr(data,3,64) w0, substr(data,3+128,64) w2
                      FROM read_parquet('{LOGS}') WHERE topics[1]='{CURT}'"""):
        m = max(int(r["w0"], 16), int(r["w2"], 16))
        if m > mx[r["a"]]: mx[r["a"]] = m
    na = [v + 1 for v in mx.values()]
    return dict(te_pools=len(na), two=sum(1 for x in na if x <= 2),
                multi=sum(1 for x in na if x >= 3), maxa=max(na))


SPEC["T4-01"] = lambda: (lambda v: dict(**{k: v["counts"][k] for k in ("univ2", "univ3", "univ4", "curve", "curve_und", "curve_total", "balancer")},
                         total=v["total"],
                         **{f"pct_{k}": round(100.0 * v["counts"][k] / v["total"], 1)
                            for k in ("univ2", "univ3", "univ4", "balancer")},
                         pct_curve=round(100.0 * v["counts"]["curve_total"] / v["total"], 1)))(
    cache("vc", _vi_venue_counts))
SPEC["T4-03"] = lambda: (lambda e: dict({k: e[k] for k in ("gross0", "gross1", "resid0", "resid1", "ratio0_f", "ratio1_f")},
                                        ratio_token0=e["ratio0_f"], ratio_token1=e["ratio1_f"]))(_ep("T4-03"))
SPEC["T4-04"] = lambda: _ep("T4-04")["mev"]
SPEC["T4-07"] = lambda: dict(**{k: _stats()["spec"][k] for k in ("n_tested", "n_flagged", "pct")},
    **{f"f{k}": v for k, v in _stats()["spec"]["fail_dist"].items()})
SPEC["T4-11"] = lambda: (lambda a, b, t: dict(a=a, b=b, d=b - a, t=t,
    pct=_stats()["delta"]["pct"]))(
    _stats()["spec"]["n_flagged"], _stats()["delta"]["n_flagged"], _stats()["spec"]["n_tested"])
def _pool_runs_q(qid):
    pool = _pool_in(_q(qid))
    sw, runs = cache(("viruns", pool), lambda: _vi_pool_runs(pool))
    return dict(sw=sw, runs=runs)


SPEC["T4-12"] = lambda: (lambda e: dict(tot=len(e["sw"]), runs=len(e["runs"]),
    r210=sum(1 for r in e["runs"] if 2 <= len(r) <= 10), r1=sum(1 for r in e["runs"] if len(r) == 1),
    mx=max(len(r) for r in e["runs"])))(_pool_runs_q("T4-12"))


def _check_t4_14():
    """The swap is named in the item by pool, block, log_index and transaction hash."""
    txt = _q("T4-14"); pool = _pool_in(txt)
    b, li = (int(x) for x in re.search(r"block (\d+), log_index (\d+)", txt).groups())
    tx = re.search(r"transaction (0x[0-9a-f]{64})", txt).group(1)
    sw, _ = cache(("viruns", pool), lambda: _vi_pool_runs(pool))
    s = [x for x in sw if x["tx"] == tx and x["log_index"] == li and x["block"] == b]
    if len(s) != 1: raise LookupError(f"swap {tx}:{li} not found in {pool}")
    return dict(d0=int(s[0]["d0"]), d1=int(s[0]["d1"]))


SPEC["T4-14"] = _check_t4_14
SPEC["T4-16"] = lambda: (lambda i: dict(
    s=int(one(f"""SELECT count(*) n FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash
        WHERE l.topics[1]='{topic0(VENUE_SIG["univ2"])}' AND t.from_address='{i}'""")["n"]),
    p=int(one(f"""SELECT count(DISTINCT l.address) n FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash
        WHERE l.topics[1]='{topic0(VENUE_SIG["univ2"])}' AND t.from_address='{i}'""")["n"])))(
    _addr_after(_q("T4-16"), r"transaction\.from is"))
def _check_t4_17():
    d = {k: int(one(f"SELECT count(DISTINCT address) n FROM read_parquet('{LOGS}') WHERE topics[1]='{topic0(VENUE_SIG[k])}'")["n"])
         for k in ("univ2", "univ3", "curve", "balancer")}
    d["bal_logs"] = int(one(f"SELECT count(*) n FROM read_parquet('{LOGS}') WHERE topics[1]='{BALT}'")["n"])
    d["bal_pools"] = len({r["p"] for r in rows(f"SELECT topics[2] p FROM read_parquet('{LOGS}') WHERE topics[1]='{BALT}'")})
    d["aux"] = dict(bal_diff=d["bal_pools"] - d["balancer"])   # poolIds minus emitting addresses — not stated in the W31 prose
    return d


SPEC["T4-17"] = _check_t4_17
SPEC["T4-19"] = lambda: {"n": int(one(f"""SELECT count(*) n FROM (SELECT transaction_hash FROM read_parquet('{LOGS}')
    WHERE topics[1] IN ('{topic0(VENUE_SIG["univ2"])}','{topic0(VENUE_SIG["univ3"])}')
    GROUP BY 1 HAVING count(DISTINCT address)>1)""")["n"])}
SPEC["T4-20"] = lambda: dict(te=cache("vc", _vi_venue_counts)["counts"]["curve"],
                             un=cache("vc", _vi_venue_counts)["counts"]["curve_und"],
                             tt=cache("vc", _vi_venue_counts)["counts"]["curve_total"],
                             p=int(one(f"""SELECT count(DISTINCT address) n FROM read_parquet('{LOGS}')
       WHERE topics[1] IN ('{topic0(VENUE_SIG["curve"])}','{topic0(VENUE_SIG["curve_und"])}')""")["n"]),
                             **cache("cvas", _curve_assets))


def _univ2_pool_sizes():
    """Swap count per pool, counted in python and split into 1 vs ≥2."""
    cnt = C.Counter()
    for r in rows(f"""SELECT address a FROM read_parquet('{LOGS}')
                      WHERE topics[1]='{topic0(VENUE_SIG["univ2"])}'"""):
        cnt[r["a"]] += 1
    one_ = sum(1 for v in cnt.values() if v == 1)
    return dict(pools=len(cnt), one=one_, ge2=sum(1 for v in cnt.values() if v >= 2),
                ge300=sum(1 for v in cnt.values() if v >= 300), one_logs=one_,
                pct=round(100.0 * one_ / len(cnt), 1))


def _check_t4_06():
    """v1 rule (20_QA): 'A pool with only one Swap cannot form a 2–10-swap group and is out_of_scope/out_of_scope,
    not negative.' The label is the same whatever the count, so it is stated as a rule result next to the counts."""
    d = dict(cache("v2sz", _univ2_pool_sizes))
    return dict(d, claim_verdict="out_of_scope", label_status="out_of_scope")


SPEC["T4-06"] = _check_t4_06


def _check_t4_08():
    """'Among UniV2 pools failing all three tests, which has the most trades?'"""
    three = [x for x in _stats()["spec"]["pools"] if x["fails"] == 3]
    p = max(three, key=lambda x: x["n_swaps"])
    assert sum(1 for x in three if x["n_swaps"] == p["n_swaps"]) == 1, "tie on trade count"
    return dict(n=p["n_swaps"], chi2=p["benford"]["chi2"], z=p["roundness"]["z"], alpha=p["hill"]["alpha"],
                pool=p["pool"], address=p["pool"], pool_address=p["pool"])


SPEC["T4-08"] = _check_t4_08

SYNCSIG = "Sync(uint112,uint112)"


def _univ2_sync():
    """Pools that emitted Swap minus pools that emitted Sync; whether a Sync immediately precedes each swap, as python sets."""
    sw = C.Counter(); pairs = set()
    for r in rows(f"""SELECT address a, block_number b, log_index li FROM read_parquet('{LOGS}')
                      WHERE topics[1]='{topic0(VENUE_SIG["univ2"])}'"""):
        sw[r["a"]] += 1; pairs.add((r["a"], int(r["b"]), int(r["li"])))
    sy = set(); syn = 0
    for r in rows(f"""SELECT address a, block_number b, log_index li FROM read_parquet('{LOGS}')
                      WHERE topics[1]='{topic0(SYNCSIG)}'"""):
        sy.add((r["a"], int(r["b"]), int(r["li"]))); syn += 1
    sy_addr = {x[0] for x in sy}
    nos = [a for a in sw if a not in sy_addr]
    prev = sum(1 for (a, b, li) in pairs if (a, b, li - 1) in sy)
    return dict(pools=len(sw), no_sync_pools=len(nos), no_sync_swaps=sum(sw[a] for a in nos),
                swaps=sum(sw.values()), with_prev=prev, without_prev=sum(sw.values()) - prev,
                sync_logs=syn)


SPEC["T4-18"] = lambda: cache("v2sync", _univ2_sync)

V3SIG = "Swap(address,address,int256,int256,uint160,uint128,int24)"
V2SIG = "Swap(address,uint256,uint256,uint256,uint256,address)"


def _univ3_signs():
    """The first data word read as a two's-complement int256, converted with python integers."""
    ws = [int(r["w"], 16) for r in rows(f"""SELECT substr(data,3,64) w FROM read_parquet('{LOGS}')
        WHERE topics[1]='{topic0(V3SIG)}'""")]
    H = 1 << 255
    d = dict(n=len(ws), neg=sum(1 for w in ws if w >= H), pos=sum(1 for w in ws if 0 < w < H),
             zero=sum(1 for w in ws if w == 0))
    d["neg_pct"] = round(100.0 * d["neg"] / d["n"], 1)
    w = one(f"""SELECT count(DISTINCT address) p, any_value(length(data)) dl FROM read_parquet('{LOGS}')
        WHERE topics[1]='{topic0(V3SIG)}'""")
    d["pools"] = int(w["p"]); d["v3w"] = (int(w["dl"]) - 2) // 64
    w2 = one(f"""SELECT count(*) n, any_value(length(data)) dl FROM read_parquet('{LOGS}')
        WHERE topics[1]='{topic0(V2SIG)}'""")
    d["v2_n"] = int(w2["n"]); d["v2w"] = (int(w2["dl"]) - 2) // 64
    return d


SPEC["T4-15"] = lambda: cache("v3sign", _univ3_signs)


def _univ2_runs_by_condition():
    """Runs of every UniV2 pool and how many pass each structural condition, re-split in python."""
    SWP = {}
    for r in rows(f"""SELECT l.address p, l.block_number b, t.transaction_index ti, l.log_index li,
                             t.from_address tf, l.data d, l.transaction_hash tx
                      FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash
                      WHERE l.topics[1]='{topic0(VENUE_SIG["univ2"])}' AND length(l.data)=2+4*64"""):
        w = words(r["d"]); a0i, a1i, a0o, a1o = (u256(w[i]) for i in range(4))
        SWP.setdefault(r["p"], []).append((int(r["b"]), int(r["ti"]), int(r["li"]), r["tf"], a0i - a0o, a1i - a1o, r["tx"]))
    agg = C.Counter(); pools = set(); per = {}; pos_runs = []
    for p_, sw in SWP.items():
        sw.sort(key=lambda x: (x[0], x[1], x[2]))
        runs = []; cur = []
        for x in sw:
            if cur and x[3] == cur[-1][3]: cur.append(x)
            else:
                if cur: runs.append(cur)
                cur = [x]
        if cur: runs.append(cur)
        loc = C.Counter(); loc["runs"] = len(runs)
        for g in runs:
            n = len(g)
            if not (2 <= n <= 10): continue
            # condition 1 — 2 to 10 swaps and opposite directions in at least one asset (both assets are checked)
            _sg = lambda j: {(v > 0) - (v < 0) for v in (x[j] for x in g)}
            if not ({1, -1} <= _sg(4) or {1, -1} <= _sg(5)): continue
            loc["c1"] += 1
            ok2 = g[-1][0] - g[0][0] <= 200
            g0 = sum(abs(x[4]) for x in g); g1 = sum(abs(x[5]) for x in g)
            r0 = abs(sum(x[4] for x in g)); r1 = abs(sum(x[5] for x in g))
            cd = [v for v in ((_Fr(r0, g0) if g0 else None), (_Fr(r1, g1) if g1 else None)) if v is not None]
            ok3 = bool(cd) and min(cd) <= _MAXR
            ok4 = len({x[3] for x in g}) == 1
            loc["c2"] += ok2; loc["c3"] += ok3; loc["c4"] += ok4
            if ok2 and ok3 and ok4:
                loc["all4"] += 1; pools.add(p_)
                _bt = {}
                for x in g: _bt.setdefault(x[6], set()).add((x[4] > 0) - (x[4] < 0))
                pos_runs.append(dict(txs=sorted({x[6] for x in g}), rt=any({1, -1} <= v for v in _bt.values())))
        for k, v in loc.items(): agg[k] += v
        per[p_] = dict(loc)
    # condition 5 on-chain — multi-pool in SQL (run number attached, one query), same-tx round trip in python
    _c = con()
    _c.execute("CREATE OR REPLACE TEMP TABLE _pr AS SELECT unnest(?) AS i, unnest(?) AS h",
               [[i for i, g in enumerate(pos_runs) for _ in g["txs"]], [h for g in pos_runs for h in g["txs"]]])
    multi_runs = {r[0] for r in _c.execute(f"""SELECT DISTINCT p.i FROM _pr p JOIN read_parquet('{LOGS}') l ON l.transaction_hash=p.h
        WHERE l.topics[1] IN ('{topic0(VENUE_SIG["univ2"])}','{topic0(VENUE_SIG["univ3"])}')
        GROUP BY p.i, p.h HAVING count(DISTINCT l.address)>1""").fetchall()}
    c5_fail = sum(1 for i, g in enumerate(pos_runs) if i in multi_runs or g["rt"])
    return dict(pools=len(SWP), agg=dict(agg), positive_pools=len(pools),
                pool_set=pools, per=per, c5_fail=c5_fail, c5_pass=len(pos_runs) - c5_fail)


SPEC["T4-09"] = lambda: (lambda a: dict(pools=a["pools"], runs=a["agg"]["runs"], c1=a["agg"]["c1"],
    c2=a["agg"]["c2"], c3=a["agg"]["c3"], c4=a["agg"]["c4"], all4=a["agg"]["all4"],
    ppools=a["positive_pools"], c5_fail=a["c5_fail"], c5_pass=a["c5_pass"]))(cache("ar", _univ2_runs_by_condition))
SPEC["T4-13"] = lambda: (lambda a: {k: v for k, v in a["per"][_pool_in(_q("T4-13"))].items()
    if k in ("runs", "c1", "c2", "c3", "c4", "all4")})(cache("ar", _univ2_runs_by_condition))
SPEC["T4-10"] = lambda: (lambda a, st: (lambda fl, te: dict(tested=len(te), flagged=len(fl),
    sp=a["positive_pools"], inter=len(fl & a["pool_set"]), clean=len((te - fl) & a["pool_set"]),
    outside=len(a["pool_set"] - te)))(
    {x["pool"] for x in st["pools"] if x["flagged"]}, {x["pool"] for x in st["pools"]}))(
    cache("ar", _univ2_runs_by_condition), _stats()["spec"])
def _check_t4_02():
    e = _ep("T4-02"); cv, ls, cond = _v1_verdict(e)
    return dict(span=e["span"], ratio0=e["ratio0_f"], ratio1=e["ratio1_f"],
                n=e["swap_count"], multi=e["mev"]["multi_pool_arb_tx"], rt=e["mev"]["same_tx_roundtrip"],
                ratio_token0=e["ratio0_f"], ratio_token1=e["ratio1_f"], block_span=e["span"], swap_count=e["swap_count"],
                claim_verdict=cv, label_status=ls, single_initiator=len(e["initiators"]) == 1,
                **{f"condition_{i}": cond[f"c{i}"] for i in range(1, 6)}, conditions={f"c{i}": cond[f"c{i}"] for i in range(1, 6)})


SPEC["T4-02"] = _check_t4_02


def _bound2(pool, b0, b1):
    """The maximal same-sender run of `pool` with first block b0 and last block b1 (as named in the item)."""
    sw, runs = cache(("viruns", pool), lambda: _vi_pool_runs(pool))
    hit = [g for g in runs if g[0]["block"] == b0 and g[-1]["block"] == b1]
    if len(hit) != 1: raise LookupError(f"{pool} {b0}-{b1}: {len(hit)} runs")
    g = hit[0]; j = _vi_judge(g); j["mev"] = _vi_mev_checks(g, pool, sw); j["g"] = g
    return j


def _check_t4_05():
    """Two runs named by pool and block range; the first is reported as `below`, the second as `above` (item order).
    Verdicts by the v1 rule (source_dataset 20_QA), given as a list in item order ('give each final adjudication')."""
    refs = re.findall(r"pool (0x[0-9a-f]{40}), blocks (\d+)\D(\d+)", _q("T4-05"))
    assert len(refs) == 2, refs
    js = {k: _bound2(p, int(b0), int(b1)) for k, (p, b0, b1) in zip(("below", "above"), refs)}
    vs = {k: _v1_verdict(j) for k, j in js.items()}
    return dict(below=js["below"]["min_ratio_f"], above=js["above"]["min_ratio_f"],
                min_ratio=dict(below=js["below"]["min_ratio_f"], above=js["above"]["min_ratio_f"]),
                claim_verdict=[vs["below"][0], vs["above"][0]], label_status=[vs["below"][1], vs["above"][1]])


SPEC["T4-05"] = _check_t4_05


# ═════════════════════════════════════════════════════════════════════════
#  Episode adjudication (items T4-21 … T4-40)
# ═════════════════════════════════════════════════════════════════════════
_TRT = topic0("Transfer(address,address,uint256)")
_MINT2, _BURN2 = topic0("Mint(address,uint256,uint256)"), topic0("Burn(address,uint256,uint256,address)")
_V3MINT, _V3BURN = topic0("Mint(address,address,int24,int24,uint128,uint256,uint256)"), topic0("Burn(address,int24,int24,uint128,uint256,uint256)")
_SYNC = topic0("Sync(uint112,uint112)"); _SYNC256 = topic0("Sync(uint256,uint256)")
_PM = "0x000000000004444c5dc75cb358380d2e3de08a90"
_V4INIT = topic0("Initialize(bytes32,address,address,uint24,int24,address,uint160,int24)")
_MLQ = topic0("ModifyLiquidity(bytes32,address,int24,int24,int256,bytes32)")
_E6909 = topic0("Transfer(address,address,address,uint256,uint256)")


def _v4init_archive(pid):
    """Initialize log of a pool initialized before the observation week: the archive eth_getLogs collection
    (config.UNIV4_INITIALIZE, PoolManager Initialize logs from block 21,688,329 to the week's last block)."""
    def load():
        idx = {}
        if os.path.exists(config.UNIV4_INITIALIZE):
            d = json.load(open(config.UNIV4_INITIALIZE))
            if d.get("address", _PM).lower() == _PM and d.get("topic0", _V4INIT) == _V4INIT:
                for lst in d["chunks"].values():
                    for e in lst:
                        if e["topics"][0] == _V4INIT: idx.setdefault(e["topics"][1], e)
        return idx
    e = cache("v4init_archive", load).get(pid)
    return (dict(tp=e["topics"], d=e["data"]), "archive_eth_getLogs") if e else None


def _univ4_hook(pid):
    """Read the hook of a poolId from its Initialize log (week logs first, then the archive collection).
    PoolKey is re-abi-encoded and used only when keccak equals the poolId."""
    def load():
        r = rows(f"""SELECT topics tp, data d FROM read_parquet('{LOGS}') WHERE address='{_PM}' AND topics[1]='{_V4INIT}' AND topics[2]='{pid}'""")
        src = (r[0], f"{config.WK}_logs") if r else _v4init_archive(pid)
        if not src: return None
        (tp, d), source = (src[0]["tp"], src[0]["d"]), src[1]
        enc = bytes.fromhex(tp[2][2:] + tp[3][2:] + d[2:2 + 64 * 3]); k = _kk.new(digest_bits=256); k.update(enc)
        hook = "0x" + d[2 + 64 * 2 + 24:2 + 64 * 3]; bits = int(hook, 16) % (1 << 14)
        fee = int(d[2:2 + 64], 16)
        return dict(hook=hook, bits=bits, before_rd=bits // 8 % 2 == 1, after_rd=bits // 4 % 2 == 1, ok="0x" + k.hexdigest() == pid,
                    source=source, dynamic_fee=fee == 0x800000)
    return cache(("v4hook", pid), load)


_H = 1 << 255; _MAX = _Fr(1, 20)
def _sg(x): return x - (1 << 256) if x >= _H else x
def _sgn(x): return (x > 0) - (x < 0)


# ── Item text ────────────────────────────────────────────────────────────
def _ids(txt): return [(h, int(li)) for h, li in re.findall(r"\((0x[0-9a-f]{64}), (\d+)\)", txt)]
def _pool_in(txt): return re.search(r"(?:pool|contract)=? ?(0x[0-9a-f]{40})\b", txt).group(1)


# ── Pool swap lists ──────────────────────────────────────────────────────
def _pool(pool, venue="univ2"):
    def load():
        t = {"univ2": _V2T, "univ3": _V3T, "univ4": _V4T}[venue]
        cond = f"topics[1]='{t}' AND topics[2]='{pool}'" if venue == "univ4" else f"address='{pool}' AND topics[1]='{t}'"
        out = []
        for r in rows(f"""WITH s AS (SELECT block_number b, transaction_index ti, log_index li, transaction_hash tx, data d,
                            row_number() OVER (ORDER BY block_number, transaction_index, log_index) pos
                          FROM read_parquet('{LOGS}') WHERE {cond})
                          SELECT s.*, t.from_address tf, t.to_address tt FROM s JOIN read_parquet('{TXS}') t ON t.hash=s.tx ORDER BY pos"""):
            d = r["d"]
            if venue == "univ2":
                if len(d) != 258: continue
                raw = tuple(_w(d, k) for k in range(4)); d0, d1 = raw[0] - raw[2], raw[1] - raw[3]
            else:
                raw = None; d0, d1 = _sg(_w(d, 0)), _sg(_w(d, 1))
                if venue == "univ4": d0, d1 = -d0, -d1
            out.append(dict(pos=int(r["pos"]), b=int(r["b"]), ti=int(r["ti"]), li=int(r["li"]), tx=r["tx"], tf=r["tf"], tt=r["tt"],
                            d0=d0, d1=d1, raw=raw))
        return out
    return cache(("pool", pool, venue), load)


def _group(pool, ids, venue="univ2"):
    by = {(s["tx"], s["li"]): s for s in _pool(pool, venue)}
    return sorted((by[x] for x in ids), key=lambda s: s["pos"])


def _ratios(g):
    out = {}
    for k in ("d0", "d1"):
        gross = sum(abs(s[k]) for s in g); res = abs(sum(s[k] for s in g))
        out[k] = (gross, res, _Fr(res, gross) if gross else None)
    return out


def _minr(r): return min(x[2] for x in r.values() if x[2] is not None)


def _between(pool, g, venue="univ2"):
    """Swaps outside the group between its first and last swap — counted in SQL."""
    a, z = g[0], g[-1]
    base = (f"topics[1]='{_V2T}' AND address='{pool}' AND length(data)=258" if venue == "univ2" else
            f"topics[1]='{_V3T}' AND address='{pool}'" if venue == "univ3" else f"topics[1]='{_V4T}' AND topics[2]='{pool}'")
    gt = (f"(block_number > {a['b']} OR (block_number = {a['b']} AND (transaction_index > {a['ti']} OR "
          f"(transaction_index = {a['ti']} AND log_index > {a['li']}))))")
    lt = (f"(block_number < {z['b']} OR (block_number = {z['b']} AND (transaction_index < {z['ti']} OR "
          f"(transaction_index = {z['ti']} AND log_index < {z['li']}))))")
    n = int(one(f"""SELECT count(*) n FROM read_parquet('{LOGS}') WHERE {base} AND {gt} AND {lt}""")["n"])
    return n - (len(g) - 2)


def _dir(s):
    """0: token0 into the pool and token1 out · 1: the reverse · None: neither."""
    return 0 if s["d0"] > 0 > s["d1"] else 1 if s["d1"] > 0 > s["d0"] else None


def _sandwich_pairs(pool, g, venue="univ2"):
    """Candidate legs of rulebook §6.1: two group swaps of different transactions in the same block with the same
    transaction.from or transaction.to and opposite directions (front before back in pool order). For each pair:
    X = the asset the front leg removed from the pool, sold = X the back leg put in, bought = X the front leg took out,
    victims = same-direction swaps of a different initiator between the two legs (they may lie outside the group)."""
    sw = _pool(pool, venue); out = []
    for z in g:
        dz = _dir(z)
        if dz is None: continue
        for a in g:
            if a["pos"] >= z["pos"] or a["b"] != z["b"] or a["tx"] == z["tx"]: continue
            da = _dir(a)
            if da is None or da == dz or not (a["tf"] == z["tf"] or (a["tt"] and a["tt"] == z["tt"])): continue
            vic = [s for s in sw if a["pos"] < s["pos"] < z["pos"] and s["tf"] != a["tf"] and _dir(s) == da]
            bought = -a["d1"] if da == 0 else -a["d0"]; sold = z["d1"] if da == 0 else z["d0"]
            qok = bought > 0 and 9 * bought <= 10 * sold <= 11 * bought
            out.append(dict(front=a, back=z, sold=sold, bought=bought, victims=len(vic), qty_ok=qok, hit=bool(vic) and qok))
    return out


def _sandwich(pool, g, venue="univ2"):
    """Search from the back swap for a matching front swap. Returns (sold, bought, victims) of pairs within 90–110 %."""
    return [(p["sold"], p["bought"], p["victims"]) for p in _sandwich_pairs(pool, g, venue) if p["hit"]]


def _ppt(txs):
    lst = ",".join(f"'{h}'" for h in txs)
    seen = C.defaultdict(set)     # pool = UniV2/V3 log address · UniV4 poolId — counted as python sets
    for r in rows(f"""SELECT transaction_hash h, address a, topics[1] t0, topics[2] t1 FROM read_parquet('{LOGS}')
          WHERE transaction_hash IN ({lst}) AND topics[1] IN ('{_V2T}','{_V3T}','{_V4T}')"""):
        seen[r["h"]].add(("v4", r["t1"]) if r["t0"] == _V4T else ("a", r["a"]))
    d = {h: len(v) for h, v in seen.items()}
    return {h: d.get(h, 0) for h in txs}


def _net(txs):
    """Actor {from, to} net flows from directly decoded Transfer logs (3 topics, one data word)."""
    if not txs: return {}
    lst = ",".join(f"'{h}'" for h in txs)
    tx = {r["h"]: (r["f"], r["t"], int(r["v"])) for r in rows(f"SELECT hash h, from_address f, to_address t, value v FROM read_parquet('{TXS}') WHERE hash IN ({lst})")}
    net = {h: C.Counter() for h in txs}
    for r in rows(f"""SELECT transaction_hash h, address a, topics tp, data d FROM read_parquet('{LOGS}')
                      WHERE transaction_hash IN ({lst}) AND topics[1]='{_TRT}' AND len(topics)=3 AND length(data)=66"""):
        f, t, v = "0x" + r["tp"][1][26:], "0x" + r["tp"][2][26:], int(r["d"], 16)
        act = {tx[r["h"]][0], tx[r["h"]][1]}
        if f in act and t in act: continue
        if t in act: net[r["h"]][r["a"]] += v
        if f in act: net[r["h"]][r["a"]] -= v
    for r in rows(f"""SELECT transaction_hash h, topics tp, data d FROM read_parquet('{LOGS}')
                      WHERE transaction_hash IN ({lst}) AND address='{_PM}' AND topics[1]='{_E6909}'"""):
        f, t, v = "0x" + r["tp"][1][26:], "0x" + r["tp"][2][26:], int(r["d"][66:130], 16)
        act = {tx[r["h"]][0], tx[r["h"]][1]}; tok = "erc6909:0x" + r["tp"][3][26:]
        if f in act and t in act: continue
        if t in act: net[r["h"]][tok] += v
        if f in act: net[r["h"]][tok] -= v
    # native ETH — successful traces including the top-level one (rule text). A top-level call tx.from -> tx.to is between
    # actors and drops out; a contract-creation transaction (tx.to empty) sends its value to a non-actor and does count.
    for r in rows(f"""SELECT transaction_hash h, from_address f, to_address t, value v FROM read_parquet('{TRACES}')
                      WHERE transaction_hash IN ({lst}) AND status=1 AND value>0
                        AND coalesce(call_type, 'call') NOT IN ('delegatecall','staticcall','callcode')"""):
        act = {tx[r["h"]][0], tx[r["h"]][1]}; v = int(r["v"])
        if r["f"] in act and r["t"] in act: continue
        if r["t"] in act: net[r["h"]]["ETH"] += v
        if r["f"] in act: net[r["h"]]["ETH"] -= v
    return {h: dict(neg=sorted(k for k, x in n.items() if x < 0), pos=sorted(k for k, x in n.items() if x > 0), net=n) for h, n in net.items()}


def _lp(pool, inis, b0, b1):
    il = ",".join(f"'{a}'" for a in inis)
    return sorted(int(r["b"]) for r in rows(f"""SELECT l.block_number b FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash
        WHERE ((l.address='{pool}' AND l.topics[1] IN ('{_MINT2}','{_BURN2}','{_V3MINT}','{_V3BURN}'))
               OR (l.address='{_PM}' AND l.topics[1]='{_MLQ}' AND l.topics[2]='{pool}')) AND t.from_address IN ({il})
          AND l.block_number BETWEEN {b0 - 200} AND {b1 + 200}"""))


# ── ETH links ────────────────────────────────────────────────────────────
_ETH = "value>0 AND receipt_status=1 AND to_address IS NOT NULL AND from_address<>to_address"


def _nbrs(a, end):
    d = {}
    for r in rows(f"""SELECT to_address o, block_number b FROM read_parquet('{TXS}') WHERE from_address='{a}' AND {_ETH} AND block_number<={end}
                      UNION ALL SELECT from_address, block_number FROM read_parquet('{TXS}') WHERE to_address='{a}' AND {_ETH} AND block_number<={end}"""):
        d[r["o"]] = min(d.get(r["o"], 1 << 62), int(r["b"]))
    return d


def _deg(addrs):
    out = {}
    for a in addrs:
        out[a] = int(one(f"""SELECT count(DISTINCT o) n FROM (SELECT to_address o FROM read_parquet('{TXS}') WHERE from_address='{a}' AND {_ETH}
                             UNION ALL SELECT from_address FROM read_parquet('{TXS}') WHERE to_address='{a}' AND {_ETH})""")["n"])
    return out


def _svc(addrs):
    """Service addresses = addresses with has_dune_label in the label table of the observation week (config.L4_LABELS)."""
    lst = ",".join(f"'{a}'" for a in addrs)
    return {r["a"] for r in rows(f"SELECT address a FROM read_parquet('{L4_LABELS}') WHERE has_dune_label AND address IN ({lst})")}


def _link(A, B, end): return cache(("link", A, B, end), lambda: _link_(A, B, end))


def _link_(A, B, end):
    na, nb = _nbrs(A, end), _nbrs(B, end)
    if B in na: return dict(hops=1, raw=1, edge_block=na[B], mids={})
    mids = sorted(set(na) & set(nb) - {A, B})
    dg = _deg(mids) if mids else {}; sv = _svc(mids) if mids else set()
    ok = [m for m in mids if m not in sv and dg[m] < 100]
    return dict(hops=2 if ok else -1, raw=2 if mids else -1, mids=dg)


# ── Verdict derivation — the verdict order applied to recomputed values ──
def _gkey(g): return tuple((s["tx"], s["li"]) for s in g)


def _verdict(pool, g, venue="univ2"):
    return cache(("verdict", pool, _gkey(g), venue), lambda: _verdict_(pool, g, venue))


def _verdict_(pool, g, venue="univ2"):
    """Scope (official pair) -> structure (1)(2)(3) -> MEV (sandwich · cycle arbitrage · rebase) -> initiator links
    (service and hub addresses removed) -> benign explanations (multi-pool route · LP-linked · mixed signs in one tx)
    -> all pass. Returns (claim_verdict, label_status, step)."""
    n = len(g); inis = sorted({s["tf"] for s in g}); txs = sorted({s["tx"] for s in g})
    if venue == "univ4":
        hk = _univ4_hook(pool)
        if hk is None or not hk["ok"]: return ("indeterminate", "contested", "v4_hook_unconfirmed")
        if hk["before_rd"] or hk["after_rd"]: return ("out_of_scope", "out_of_scope", "v4_swap_return_delta_hook")
    if venue not in ("univ2", "univ3", "univ4") or not 2 <= n <= 10:
        return ("out_of_scope", "out_of_scope", "scope")
    if venue == "univ2" and int(one(f"SELECT count(*) n FROM read_parquet('{LOGS}') WHERE address='{pool}' AND topics[1]='{_SYNC}'")["n"]) == 0:
        return ("out_of_scope", "out_of_scope", "scope_not_official_pair")
    r = _ratios(g)
    rev = any({1, -1} <= {_sgn(s[k]) for s in g} for k in ("d0", "d1"))
    if _between(pool, g, venue) != 0 or not rev or g[-1]["b"] - g[0]["b"] > 200 or _minr(r) > _MAX:
        return ("contradicted", "anchor_gold", "structure")
    ppt = _ppt(txs); mpt = [h for h in txs if ppt[h] > 1]; nf = _net(mpt)
    cyc = [h for h in mpt if not nf[h]["neg"] and nf[h]["pos"]]
    io = lambda s: s["raw"] if s["raw"] is not None else (max(s["d0"], 0), max(s["d1"], 0), max(-s["d0"], 0), max(-s["d1"], 0))
    per = C.defaultdict(list)
    for s in g: per[s["tx"]].append(s)
    reb = any(a is not b and ((io(a)[0] > 0 and io(b)[2] == io(a)[0]) or (io(a)[1] > 0 and io(b)[3] == io(a)[1]))
              for v in per.values() for a in v for b in v)
    if _sandwich(pool, g, venue) or cyc or reb:
        return ("contradicted", "anchor_gold", "mev")
    if len(inis) > 1:
        comp, grown = {inis[0]}, True
        while grown:
            grown = False
            for a in inis:
                if a not in comp and any(_link(*sorted((a, b)), g[-1]["b"])["hops"] in (1, 2) for b in comp):
                    comp.add(a); grown = True
        if len(comp) < len(inis): return ("indeterminate", "contested", "initiator_link")
    mix = any({1, -1} <= {_sgn(s["d0"]) for s in v} for v in per.values())
    if [h for h in mpt if h not in cyc] or _lp(pool, inis, g[0]["b"], g[-1]["b"]) or mix:
        return ("indeterminate", "contested", "normal_explanation")
    return ("supported", "anchor_gold" if len(inis) == 1 else "silver", "all_pass")


def _facts(pool, g, venue="univ2"):
    return cache(("facts", pool, _gkey(g), venue), lambda: _facts_(pool, g, venue))


def _facts_(pool, g, venue="univ2"):
    """Non-numeric evidence fields under the answer-field names (adjacency · two-asset closure · three MEV checks ·
    two benign explanations)."""
    r = _ratios(g); txs = sorted({s["tx"] for s in g}); inis = sorted({s["tf"] for s in g})
    ppt = _ppt(txs)
    mpt = [h for h in txs if ppt[h] > 1]; nf = _net(mpt)
    cyc = [h for h in mpt if not nf[h]["neg"] and nf[h]["pos"]]
    io = lambda s: s["raw"] if s["raw"] is not None else (max(s["d0"], 0), max(s["d1"], 0), max(-s["d0"], 0), max(-s["d1"], 0))
    per = C.defaultdict(list)
    for s in g: per[s["tx"]].append(s)
    reb = any(a is not b and ((io(a)[0] > 0 and io(b)[2] == io(a)[0]) or (io(a)[1] > 0 and io(b)[3] == io(a)[1]))
              for v in per.values() for a in v for b in v)
    qs = [x[2] for x in r.values()]
    lp = _lp(pool, inis, g[0]["b"], g[-1]["b"])
    mproute = [h for h in mpt if h not in cyc]
    mix = any({1, -1} <= {_sgn(s["d0"]) for s in v} for v in per.values())
    return dict(adjacent=_between(pool, g, venue) == 0,
                closure_both_assets_pass=all(x is not None and x <= _MAX for x in qs),
                closure_either_pass=any(x is not None and x <= _MAX for x in qs),
                direction_reversal=any({1, -1} <= {_sgn(s[k]) for s in g} for k in ("d0", "d1")),
                mev_checks=dict(sandwich=bool(_sandwich(pool, g, venue)), cycle_arbitrage=bool(cyc), rebase=bool(reb)),
                alt_checks=dict(lp_linked=bool(lp), multi_pool_route=bool(mproute)),
                mixed_signs_within_tx=bool(mix and not reb),
                initiators=inis, initiator_relation=_relation(inis, g[-1]["b"]),
                alternative_explanation="lp_linked" if lp else "multi_pool_route" if mproute else "none")


def _relation(inis, end):
    """Rulebook §9 initiator_relation: single · direct · two_hop · service_or_hub_only · none (all initiators must join)."""
    if len(inis) == 1: return "single"
    worst = 0
    for b in inis[1:]:
        lk = _link(*sorted((inis[0], b)), end)
        if lk["hops"] == 1: h = 1
        elif lk["hops"] == 2: h = 2
        elif lk["raw"] == 2: h = 3
        else: h = 4
        worst = max(worst, h)
    return {1: "direct", 2: "two_hop", 3: "service_or_hub_only", 4: "none"}[worst]


def _contract(f):
    """Non-numeric evidence of an episode under the rulebook §9 output-contract names."""
    return dict(adjacent=f["adjacent"], direction_reversal=f["direction_reversal"],
                closure_both_assets_pass=f["closure_both_assets_pass"], initiators=f["initiators"],
                initiator_relation=f["initiator_relation"], mixed_signs_within_tx=f["mixed_signs_within_tx"],
                **f["mev_checks"], **f["alt_checks"])


def _pick(f, *names): return {n: f[n] for n in names}


def _ev(f, *names, alt=True):
    """Evidence fields of an episode, merged without duplicates: rulebook §9 names, the picked facts, and the three MEV
    checks plus (alt=True) the two benign explanations as flat booleans."""
    return {**_contract(f), **_pick(f, *names), **_flat(f, alt)}


def _flat(f, alt=True):
    """The three MEV checks and two benign explanations as flat boolean fields (same names as the answer fields)."""
    return dict(f["mev_checks"], **(f["alt_checks"] if alt else {}))


def _vd(pool, g, venue="univ2"):
    v = _verdict(pool, g, venue); return dict(claim_verdict=v[0], label_status=v[1])


def _stats_verdict(flagged, structural_episode):
    """Statistical results are not verdict evidence. Being flagged or not, statistics are not a supporting family;
    only a separate structural (episode) basis could raise the grade, and a pool-volume claim is not an episode verdict."""
    support = [f for f, ok in (("structure", structural_episode),) if ok]   # statistics are not counted as a family
    if not support and flagged: return ("indeterminate", "contested")       # statistics only
    if not support: return ("indeterminate", "contested")                   # no evidence — not forced to a negative
    return ("indeterminate", "contested")                                   # an episode exists but cannot settle a pool-volume claim


# ── Fixed-group checks ───────────────────────────────────────────────────
def _judge(qid, pool=None, ids=None, venue="univ2"):
    txt = _q(qid); pool = pool or _pool_in(txt); ids = ids or _ids(txt)
    g = _group(pool, ids, venue); r = _ratios(g)
    return dict(g=g, pool=pool, r=r, span=g[-1]["b"] - g[0]["b"], inis=sorted({s["tf"] for s in g}),
                ratio0=float(r["d0"][2]), ratio1=float(r["d1"][2]), min=float(_minr(r)))


def _rt(j):
    """The two closure ratios under the rulebook §9 names (exact fractions converted once)."""
    return dict(ratio_token0=j["ratio0"], ratio_token1=j["ratio1"])


def _check_t4_21():
    """Record adjudication. The question fixes the quantity ratio as token0 the back swap put into the pool ÷ token0 the
    front swap took out of the pool; it is computed for the record's two swaps whether or not they are a sandwich."""
    txt = _q("T4-21"); pool = _addr_after(txt, r"pool")
    j = _judge("T4-21", pool); g = j["g"]
    full = _pool(pool); inner = [s for s in full if g[0]["pos"] < s["pos"] < g[-1]["pos"]]
    pairs = _sandwich_pairs(pool, g); sw = [p for p in pairs if p["hit"]]
    a, z = g[0], g[-1]
    # Record-field check: if the record's ratio string differs from the ledger value rounded to 10 digits, the record
    # is incompatible with the ledger.
    rec = [re.search(rf"ratio_token{k}=([0-9.]+)", txt).group(1) for k in (0, 1)]
    led = [f"{float(j['r'][k][2]):.10f}" for k in ("d0", "d1")]
    v = (dict(claim_verdict="contradicted", label_status="anchor_gold") if rec != led else _vd(pool, g))
    out = dict(intervening=_between(pool, g), intervening_py=len(inner), block=g[0]["b"], **v,
               adjacent=_between(pool, g) == 0, sandwich_detected=bool(sw), sandwich=bool(sw))
    if a["d0"] < 0:
        out.update(sold=z["d0"], bought=-a["d0"], q=float(_Fr(z["d0"], -a["d0"])))
    return out


SPEC["T4-21"] = _check_t4_21


def _check_t4_22():
    j = _judge("T4-22"); g = j["g"]; full = _pool(j["pool"]); f = _facts(j["pool"], g)
    out = dict(span=j["span"], min=j["min"], ratio0=j["ratio0"], inis=len(j["inis"]), inter=_between(j["pool"], g),
               gross0=j["r"]["d0"][0], resid0=j["r"]["d0"][1],
               max_pools=max(_ppt(sorted({s["tx"] for s in g})).values()), lp=len(_lp(j["pool"], j["inis"], g[0]["b"], g[-1]["b"])),
               sandwich_n=len(_sandwich(j["pool"], g)), **_vd(j["pool"], g),
               **_ev(f, "adjacent", "closure_both_assets_pass"))
    if g[0]["pos"] >= 2: out["prev_block"] = full[g[0]["pos"] - 2]["b"]      # the pool's swap just before the group
    return out


SPEC["T4-22"] = _check_t4_22


def _check_t4_24():
    """Sandwich check of §6.1 on the group; the quantity ratio is that of the first candidate leg pair (same block,
    same sender or destination, opposite directions), reported whether or not the pair is a sandwich."""
    j = _judge("T4-24"); pairs = _sandwich_pairs(j["pool"], j["g"]); sw = [p for p in pairs if p["hit"]]
    f = _facts(j["pool"], j["g"])
    out = dict(ratio0=j["ratio0"], ratio1=j["ratio1"], inis=len(j["inis"]), **_rt(j),
               **_vd(j["pool"], j["g"]), sandwich_detected=bool(sw), sandwich=bool(sw),
               **_pick(f, "closure_either_pass", "closure_both_assets_pass"))
    p = (sw or pairs or [None])[0]
    if p: out.update(q=float(_Fr(p["sold"], p["bought"])), sold=p["sold"], bought=p["bought"])
    return out


SPEC["T4-24"] = _check_t4_24


def _check_t4_25():
    txt = _q("T4-25"); pb, pa = re.findall(r"pool (0x[0-9a-f]{40})", txt)
    ib = _ids(txt.split("Back group")[0]); ia = _ids(txt.split("Back group")[1])
    b, a = _judge("T4-25", pb, ib), _judge("T4-25", pa, ia)
    vb, va = _verdict(pb, b["g"]), _verdict(pa, a["g"])
    fb, fa = _facts(pb, b["g"]), _facts(pa, a["g"])
    lpb, lpa = _lp(pb, b["inis"], b["g"][0]["b"], b["g"][-1]["b"]), _lp(pa, a["inis"], a["g"][0]["b"], a["g"][-1]["b"])
    out = dict(below=round(b["min"], 8), above=round(a["min"], 8), span_b=b["span"], span_a=a["span"],
               min_ratio=dict(below=round(b["min"], 8), above=round(a["min"], 8)),
               claim_verdict=dict(below=vb[0], above=va[0]), label_status=dict(below=vb[1], above=va[1]),
               closure_both_assets_pass=dict(below=fb["closure_both_assets_pass"], above=fa["closure_both_assets_pass"]),
               alternative_explanation=dict(below=fb["alternative_explanation"], above=fa["alternative_explanation"]))
    # LP evidence: the first LP block of a group that has one, the count of one that has none
    out["lp_below"] = lpb[0] if lpb else 0
    out["lp_above"] = lpa[0] if lpa else 0
    return out


SPEC["T4-25"] = _check_t4_25


def _venue_case(qid):
    """The item gives log ids only — the venue comes from the first log's topic0 and, for UniV4, the poolId from its
    first indexed argument; then the verdict order is applied."""
    txt = _q(qid); h0, l0 = _ids(txt)[0]
    lg = one(f"SELECT address a, topics tp FROM read_parquet('{LOGS}') WHERE transaction_hash='{h0}' AND log_index={l0}")
    venue = {topic0(sig): k for k, sig in VENUE_SIG.items()}.get(lg["tp"][0], "other")
    venue = "curve" if venue in ("curve", "curve_und") else venue
    if venue not in ("univ2", "univ3", "univ4"):          # §4.1: venue outside scope — no pool-side delta is defined
        return dict(venue=venue, hook_address=ZERO, v4_hook_address=ZERO, claim_verdict="out_of_scope", label_status="out_of_scope")
    pool = lg["tp"][1] if venue == "univ4" else lg["a"]
    j = _judge(qid, pool, None, venue); f = _facts(pool, j["g"], venue); v = _verdict(pool, j["g"], venue)
    hk = _univ4_hook(pool) if venue == "univ4" else None
    hook = hk["hook"] if hk else ZERO
    out = dict(venue=venue, hook_address=hook, v4_hook_address=hook,
               deltas=[[x["d0"], x["d1"]] for x in j["g"]], **{f"d{i}{k}": x[f"d{k}"] for i, x in enumerate(j["g"]) for k in (0, 1)},
               delta_token0_raw=[x["d0"] for x in j["g"]], delta_token1_raw=[x["d1"] for x in j["g"]],
               span=j["span"], ratio0=j["ratio0"], ratio1=j["ratio1"], **_rt(j),
               initiator_count=len(j["inis"]), **_ev(f, "adjacent", "closure_both_assets_pass"),
               claim_verdict=v[0], label_status=v[1], pool_swaps=len(_pool(pool, venue)),
               pools_max=max(_ppt(sorted({x["tx"] for x in j["g"]})).values()))
    if hk:
        out.update(v4_pool_id_verified=hk["ok"], v4_dynamic_fee=hk["dynamic_fee"], v4_hook_source=hk["source"],
                   pool_id=pool)
    return out


SPEC["T4-23"] = lambda: _venue_case("T4-23")
SPEC["T4-26"] = lambda: _venue_case("T4-26")

SPEC["T4-27"] = lambda: dict(**{k: _stats()["spec"][k] for k in ("n_tested", "n_flagged", "pct")},
                             **{f"f{k}": v for k, v in _stats()["spec"]["fail_dist"].items()})


def _check_t4_28():
    """The pool is the one named in the claim; its three screens and the §8 rule 'statistics alone always yield
    indeterminate/contested'."""
    st = _stats()["spec"]; sp = cache("allruns", _univ2_runs_by_explanation)["struct_pools"]
    pool = _pool_in(_q("T4-28"))
    hit = [x for x in st["pools"] if x["pool"] == pool]
    if len(hit) != 1: raise LookupError(f"{pool} is not among the tested pools")
    p = hit[0]
    cv, ls = _stats_verdict(p["flagged"], p["pool"] in sp)
    return dict(chi2=p["benford"]["chi2"], z=p["roundness"]["z"], alpha=p["hill"]["alpha"], fails=p["fails"], n=p["n_swaps"],
                benford_chi2=p["benford"]["chi2"], roundness_z=p["roundness"]["z"], hill_alpha=p["hill"]["alpha"],
                statistical_failures=p["fails"], combined_tests_failed=p["fails"] >= 2,
                roundness_clustering_present=not p["roundness"]["wash_signature"], tail_in_pareto_levy=p["hill"]["in_range"],
                claim_verdict=cv, label_status=ls)


SPEC["T4-28"] = _check_t4_28


def _check_t4_31():
    st = _stats(); n, g = st["delta"]["n_flagged"], st["spec"]["n_flagged"]
    cv, ls = _stats_verdict(n > 0, False)      # the claim rests on the screening results of the two input arrays only
    return dict(n=n, pct=st["delta"]["pct"], d=n - g, given=g, claim_verdict=cv, label_status=ls)


SPEC["T4-31"] = _check_t4_31


# ── Maximal runs over all pools — SQL gaps-and-islands ───────────────────
def _univ2_runs_by_explanation():
    """Maximal same-initiator runs of every UniV2 pool, and the explanation class of each run that passes the structure."""
    c = con()
    c.execute(f"""CREATE OR REPLACE TEMP TABLE _univ2_runs AS
        SELECT l.address p, l.block_number b, l.transaction_index ti, l.log_index li, l.transaction_hash tx, t.from_address tf, l.data d,
               row_number() OVER (PARTITION BY l.address ORDER BY l.block_number, l.transaction_index, l.log_index)
             - row_number() OVER (PARTITION BY l.address, t.from_address ORDER BY l.block_number, l.transaction_index, l.log_index) g
        FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash
        WHERE l.topics[1]='{_V2T}' AND length(l.data)=258""")
    runs = c.execute("SELECT count(*) FROM (SELECT DISTINCT p, tf, g FROM _univ2_runs)").fetchone()[0]
    cand = c.execute("""SELECT p, tf, min(b) b0, max(b) b1, list(d ORDER BY b, ti, li) ds, list(tx ORDER BY b, ti, li) txs
                        FROM _univ2_runs GROUP BY p, tf, g HAVING count(*) BETWEEN 2 AND 10""").fetchall()
    cnt = C.Counter(); pos = []
    for p, tf, b0, b1, ds, txs in cand:
        raw = [tuple(_w(d, k) for k in range(4)) for d in ds]
        d0 = [x[0] - x[2] for x in raw]; d1 = [x[1] - x[3] for x in raw]
        if not ({1, -1} <= {_sgn(x) for x in d0} or {1, -1} <= {_sgn(x) for x in d1}): continue
        cnt["c1"] += 1
        ok2 = b1 - b0 <= 200
        ok3 = any(sum(map(abs, v)) and 20 * abs(sum(v)) <= sum(map(abs, v)) for v in (d0, d1))
        cnt["c2"] += ok2; cnt["c3"] += ok3
        if ok2 and ok3: pos.append((p, tf, b0, b1, raw, d0, list(txs)))
    alltx = sorted({h for x in pos for h in x[6]})
    c.execute("CREATE OR REPLACE TEMP TABLE _candidate_txs AS SELECT unnest(?) h", [alltx])
    mp = {h for h, n in _ppt(alltx).items() if n > 1} if alltx else set()
    nf = {}
    mpl = sorted(mp)
    for i in range(0, len(mpl), 500): nf.update(_net(mpl[i:i + 500]))
    lp = C.defaultdict(list)
    for p, b, tf in c.execute(f"""SELECT l.address, l.block_number, t.from_address FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t
            ON t.hash=l.transaction_hash WHERE l.topics[1] IN ('{_MINT2}','{_BURN2}')""").fetchall():
        lp[(p, tf)].append(b)
    box = C.Counter(); clean_pools = set()
    for p, tf, b0, b1, raw, d0, txs in pos:
        byt = C.defaultdict(list)
        for x, s, h in zip(raw, d0, txs): byt[h].append((x, s))
        m = [h for h in dict.fromkeys(txs) if h in mp]
        if any(not nf[h]["neg"] and nf[h]["pos"] for h in m): k = "cycle"
        elif any(a[0][0] > 0 and b[0][2] == a[0][0] or a[0][1] > 0 and b[0][3] == a[0][1]
                 for v in byt.values() for i, a in enumerate(v) for j, b in enumerate(v) if i != j): k = "rebase"
        elif m: k = "mp"
        elif any({1, -1} <= {_sgn(s) for _, s in v} for v in byt.values()): k = "mix"
        elif any(b0 - 200 <= b <= b1 + 200 for b in lp.get((p, tf), [])): k = "lp"
        else: k = "clean"; clean_pools.add(p)
        box[k] += 1
    return dict(runs=runs, **cnt, c123=len(pos), box=dict(box), clean_pools=len(clean_pools), struct_pools={x[0] for x in pos})


SPEC["T4-29"] = lambda: (lambda a: dict(runs=a["runs"], c1=a["c1"], c2=a["c2"], c3=a["c3"], c123=a["c123"],
    cycle=a["box"].get("cycle", 0), rebase=a["box"].get("rebase", 0), mp=a["box"].get("mp", 0), mix=a["box"].get("mix", 0),
    lp=a["box"].get("lp", 0), clean=a["box"].get("clean", 0), clean_pools=a["clean_pools"]))(cache("allruns", _univ2_runs_by_explanation))


# ── Single-pool runs and sub-windows ─────────────────────────────────────
def _runs_of(sw):
    out = []
    for s in sw:
        if out and out[-1][-1]["tf"] == s["tf"]: out[-1].append(s)
        else: out.append([s])
    return out


def _windows(sw):
    """Prefix-sum count of consecutive 2–10 swap sub-windows passing reversal, span and ratio.
    Returns (start, length, single initiator)."""
    n = len(sw); P0 = [0]; P1 = [0]; A0 = [0]; A1 = [0]
    for s in sw:
        P0.append(P0[-1] + s["d0"]); P1.append(P1[-1] + s["d1"]); A0.append(A0[-1] + abs(s["d0"])); A1.append(A1[-1] + abs(s["d1"]))
    out = []
    for i in range(n):
        for L in range(2, 11):
            j = i + L
            if j > n or sw[j - 1]["b"] - sw[i]["b"] > 200: break
            h = sw[i:j]
            if not ({1, -1} <= {_sgn(s["d0"]) for s in h} or {1, -1} <= {_sgn(s["d1"]) for s in h}): continue
            g0, g1, r0, r1 = A0[j] - A0[i], A1[j] - A1[i], abs(P0[j] - P0[i]), abs(P1[j] - P1[i])
            if (g0 and 20 * r0 <= g0) or (g1 and 20 * r1 <= g1): out.append((i, L, len({s["tf"] for s in h}) == 1))
    return out


def _check_t4_30():
    sw = _pool(_pool_in(_q("T4-30"))); rs = _runs_of(sw); w = _windows(sw)
    r210 = [r for r in rs if 2 <= len(r) <= 10]
    return dict(runs=len(rs), r210=len(r210), c1=sum(1 for r in r210 if {1, -1} <= {_sgn(s["d0"]) for s in r} or {1, -1} <= {_sgn(s["d1"]) for s in r}),
                w=len(w), single=sum(1 for x in w if x[2]), swaps=len(sw))


SPEC["T4-30"] = _check_t4_30


def _check_t4_32():
    sw = _pool(_pool_in(_q("T4-32"))); rs = _runs_of(sw); L = C.Counter(len(r) for r in rs)
    c1 = [r for r in rs if 2 <= len(r) <= 10 and ({1, -1} <= {_sgn(s["d0"]) for s in r} or {1, -1} <= {_sgn(s["d1"]) for s in r})]
    ok3 = lambda r: _minr(_ratios(r)) <= _MAX
    wl = 0
    for r in rs:
        if len(r) > 10: wl += len(_windows(r))
    return dict(tot=len(sw), runs=len(rs), r210=sum(v for k, v in L.items() if 2 <= k <= 10), r1=L[1], mx=max(L), over=sum(v for k, v in L.items() if k > 10),
                c1=len(c1), c2=sum(1 for r in c1 if r[-1]["b"] - r[0]["b"] <= 200), c3=sum(1 for r in c1 if ok3(r)),
                c123=sum(1 for r in c1 if r[-1]["b"] - r[0]["b"] <= 200 and ok3(r)), wl=wl)


SPEC["T4-32"] = _check_t4_32


def _check_t4_33():
    """The group's containing maximal same-sender run is found on the pool's ordered swap list."""
    j = _judge("T4-33"); g = j["g"]; sw = _pool(j["pool"]); f = _facts(j["pool"], g)
    run = [r for r in _runs_of(sw) if any(s["pos"] == g[0]["pos"] for s in r)][0]
    out = dict(span=j["span"], ratio0=j["ratio0"], ratio1=j["ratio1"], **_rt(j), run_len=len(run), inis=len(j["inis"]),
               inter=_between(j["pool"], g), **_vd(j["pool"], g),
               **_ev(f, "adjacent", "closure_both_assets_pass"))
    gp = {s["pos"] for s in g}
    rest = [s["b"] for s in run if s["pos"] not in gp]
    if rest: out["excluded_block"] = rest[0]          # first run swap left out of the group
    return out


SPEC["T4-33"] = _check_t4_33


# ── Multiple initiators ──────────────────────────────────────────────────
def _edge_value(A, B, blk):
    return int(one(f"""SELECT value v FROM read_parquet('{TXS}') WHERE {_ETH} AND block_number={blk}
                    AND ((from_address='{A}' AND to_address='{B}') OR (from_address='{B}' AND to_address='{A}')) ORDER BY hash LIMIT 1""")["v"])


def _check_t4_34():
    j = _judge("T4-34"); g = j["g"]; f = _facts(j["pool"], g)
    out = dict(span=j["span"], ratio0=j["ratio0"], ratio1=j["ratio1"], **_rt(j), inis=len(j["inis"]), **_vd(j["pool"], g),
               **_ev(f, "adjacent"))
    if len(j["inis"]) == 2:
        A, B = j["inis"]; lk = _link(A, B, g[-1]["b"]); dg = _deg([A, B])
        out.update(hops=lk["hops"], deg_a=dg[A], deg_b=dg[B], svc_endpoints=len(_svc([A, B])),
                   service_on_path=lk["raw"] in (1, 2) and lk["hops"] != lk["raw"])
        if lk["hops"] == 1: out.update(edge_block=lk["edge_block"], value=_edge_value(A, B, lk["edge_block"]))
    return out


SPEC["T4-34"] = _check_t4_34


def _check_t4_36():
    txt = _q("T4-36"); pa, pb = re.findall(r"pool (0x[0-9a-f]{40})", txt)[:2]
    out = {}; cv = {}; ls = {}; mn = {}; hp = {}; rw = {}; ni = {}
    for k, p, part in (("a", pa, txt.split("(b)")[0]), ("b", pb, txt.split("(b)")[1])):
        j = _judge("T4-36", p, _ids(part)); mn[k] = j["min"]; ni[k] = len(j["inis"])
        out.update({f"min_{k}": j["min"], f"inis_{k}": len(j["inis"])})
        if len(j["inis"]) == 2:
            lk = _link(j["inis"][0], j["inis"][1], j["g"][-1]["b"]); hp[k], rw[k] = lk["hops"], lk["raw"]
            out.update({f"hops_{k}": lk["hops"], f"raw_{k}": lk["raw"]})
            if lk["mids"]: out[f"middeg_{k}"] = max(lk["mids"].values())
        v = _verdict(p, j["g"]); cv[k], ls[k] = v[0], v[1]
    return dict(out, min_ratio=mn, claim_verdict=cv, label_status=ls)


SPEC["T4-36"] = _check_t4_36


def _check_t4_35():
    j = _judge("T4-35", None, None, "univ3"); f = _facts(j["pool"], j["g"], "univ3")
    return dict(**{f"d{i}{k}": s[f"d{k}"] for i, s in enumerate(j["g"]) for k in (0, 1)}, ratio0=j["ratio0"], ratio1=j["ratio1"], span=j["span"],
                **_rt(j), delta_token0_raw=[s["d0"] for s in j["g"]], delta_token1_raw=[s["d1"] for s in j["g"]],
                inis=len(j["inis"]), mp=max(_ppt(sorted({s["tx"] for s in j["g"]})).values()), **_vd(j["pool"], j["g"], "univ3"),
                **_ev(f, "closure_both_assets_pass"))


SPEC["T4-35"] = _check_t4_35


def _check_t4_37():
    j = _judge("T4-37"); lp = _lp(j["pool"], j["inis"], j["g"][0]["b"], j["g"][-1]["b"]); f = _facts(j["pool"], j["g"])
    out = dict(ratio1=j["ratio1"], ratio0=j["ratio0"], **_rt(j), n_lp=len(lp), lp_blocks=lp, inis=len(j["inis"]), **_vd(j["pool"], j["g"]),
               **_flat(f, alt=False), lp_linked=f["alt_checks"]["lp_linked"])
    if lp: out.update(lp=lp[0], gap=j["g"][0]["b"] - lp[0])
    return out


SPEC["T4-37"] = _check_t4_37


def _check_t4_38():
    txt = _q("T4-38"); p = _addr_after(txt, r"contract"); j = _judge("T4-38", p)
    n = lambda t: int(one(f"SELECT count(*) n FROM read_parquet('{LOGS}') WHERE address='{p}' AND topics[1]='{t}'")["n"])
    return dict(sync=n(_SYNC), sync256=n(_SYNC256), swaps=n(_V2T), span=j["span"], min=j["min"], ratio0=j["ratio0"], **_vd(p, j["g"]))


SPEC["T4-38"] = _check_t4_38


def _check_t4_39():
    j = _judge("T4-39"); txs = sorted({s["tx"] for s in j["g"]}); pp = _ppt(txs); nf = _net(txs)
    out = dict(ratio1=j["ratio1"], ratio0=j["ratio0"], **_rt(j), **{f"pools_{i}": pp[h] for i, h in enumerate(txs)})
    for i, h in enumerate(txs):
        for tok, v in nf[h]["net"].items(): out[f"net_{i}_{tok[:8]}"] = v
    f = _facts(j["pool"], j["g"])
    return dict(out, **_vd(j["pool"], j["g"]), net_negative_tokens={h: nf[h]["neg"] for h in txs},
                net_positive_tokens={h: nf[h]["pos"] for h in txs}, pools_per_tx={h: pp[h] for h in txs},
                cycle_arbitrage=f["mev_checks"]["cycle_arbitrage"], multi_pool_route=f["alt_checks"]["multi_pool_route"])


SPEC["T4-39"] = _check_t4_39


def _check_t4_40():
    """Rebuild every field of the record (pool · id list · swap_count · first_block · last_block · initiator · two
    ratios) from the ledger and compare field by field. Which field was altered is not read — everything is recomputed."""
    txt = _q("T4-40"); p = _addr_after(txt, r"pool")
    j = _judge("T4-40", p); g = j["g"]
    rec = {k: int(re.search(rf"{k}=(\d+)", txt).group(1)) for k in ("swap_count", "first_block", "last_block")}
    rec["initiator_addresses"] = sorted(re.search(r"initiator_addresses=\[([^\]]*)\]", txt).group(1).split(", "))
    for k in (0, 1): rec[f"ratio_token{k}"] = re.search(rf"ratio_token{k}=([0-9.]+)", txt).group(1)
    led = dict(swap_count=len(g), first_block=g[0]["b"], last_block=g[-1]["b"], initiator_addresses=j["inis"],
               ratio_token0=f"{float(j['r']['d0'][2]):.10f}", ratio_token1=f"{float(j['r']['d1'][2]):.10f}")
    bad = [k for k in led if led[k] != rec[k]]
    span = g[-1]["b"] - g[0]["b"]
    # If any record field differs from the ledger there is counter-evidence to the record's conclusion (synthetic
    # falsehood). If all agree, the group itself is judged.
    v = dict(claim_verdict="contradicted", label_status="anchor_gold") if bad else _vd(p, g)
    ledger_verdict = _verdict(p, g)      # verdict of the group as it is on the ledger (structure when step 2 fails) — reported as evidence
    f = _facts(p, g)
    out = dict(span=span, span_within_200=span <= 200, block_span=span,
               inis=len(j["inis"]), ratio0=j["ratio0"], ratio1=j["ratio1"], group_step=ledger_verdict[2], inter=_between(p, g), **v,
               **_ev(f, "adjacent", "closure_both_assets_pass"))
    if bad:
        out.update(mismatched_field=bad[0], ledger_value=led[bad[0]], recorded=rec[bad[0]], mismatched_fields=bad)
    else:
        out.update(mismatched_field="none")
    return out


SPEC["T4-40"] = _check_t4_40


# ── Auxiliary numbers ────────────────────────────────────────────────────
# Numbers below are recomputed as cross-checks but are not asked for by the item text (and are not stated in the W31
# generated answer prose); they are returned in a nested `aux` dict so the prose check does not read them.
_AUX = {"T4-06": ("ge300",), "T4-10": ("outside",), "T4-15": ("neg_pct",), "T4-18": ("with_prev", "sync_logs"),
        "T4-20": ("p",), "T4-31": ("given",), "T4-37": ("gap",)}


def _with_aux(fn, names):
    def run():
        d = dict(fn()); d["aux"] = {k: d.pop(k) for k in names if k in d}
        return d
    return run


for _qid, _names in _AUX.items():
    SPEC[_qid] = _with_aux(SPEC[_qid], _names)
