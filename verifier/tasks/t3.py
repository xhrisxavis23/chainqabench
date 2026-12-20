# -*- coding: utf-8 -*-
"""T3 MEV adjudication — 40 items, recomputed independently of the answer-generation code.

Targets (tx, pool, block, log_index) and item inputs (shared router, reference-list membership) are read from the
item text with regular expressions. Topics are rebuilt from signature strings with keccak.

Approach:
  - ordered swap pairs are counted with python two-pointer scans instead of SQL self-joins;
  - UniV2 direction signs are compared as 64-digit hex strings in SQL instead of python arithmetic;
  - swap amounts are read by slicing the data string 64 characters at a time (two's complement by hand);
  - ERC-20 flows for the rule-M′ cycle test are decoded from 3-topic Transfer logs (the transfer table is not used);
  - cycle closure over the whole surface is also recomputed with python dict accumulation over the transfer table;
  - UniV4 pool keys are re-encoded and re-hashed to confirm each poolId before hook bits are read;
  - claim_verdict / label_status are derived by applying the arbitrage, sandwich and liquidation decision tables
    to the recomputed values — they are not written as constants;
  - item-bounded terms (rulebook section 1.1) are read from each item, never keyed by item id: the quantity an item
    names for the gas comparison, the configuration a premise item stipulates, and the registered evidence profile
    (the item's data_sources field);
  - items that describe a situation instead of naming a case (premise items) are judged on every raw-data instance
    of the stipulated configuration, with features the item does not state absent; a verdict is returned only when
    all such instances land on the same table row;
  - the liquidation grade of an item whose text does not state list membership reads the frozen cross-check list
    (the contracts that emitted borrow_liquidation in the Dune lending table of the week, config.dune("lending_borrow"));
  - nothing is keyed to an observation week: case pools, blocks, transactions and addresses come from the item text,
    the window and file locations from lib.config (CHAINQA_WEEK). Window facts quoted in an item (block range, swap
    counts, list size) are never used as inputs.
"""
import collections as C
import glob
import json
import os
import re
from decimal import Decimal, getcontext
from fractions import Fraction as _Fr

from lib.common import *
from lib.common import word as _w
from lib import config
from lib.config import UNIV4_INITIALIZE
from lib.release import question as QTEXT, data_sources as PROFILE

getcontext().prec = 60
SPEC = {}

# ── Signatures ───────────────────────────────────────────────────────────
_T3SIG = {k: topic0(v) for k, v in VENUE_SIG.items()}                  # six-signature swap surface
_T3ALL = ",".join(f"'{v}'" for v in _T3SIG.values())
_SWS = dict(VENUE_SIG)
_SWS["curve_ng"] = "TokenExchange(address,uint256,uint256,uint256,uint256)"      # seven-signature swap surface
_TOP = {k: topic0(v) for k, v in _SWS.items()}
_POOLID = (_TOP["univ4"], _TOP["balancer"])
_SWIN = ",".join(f"'{v}'" for v in _TOP.values())
_TT = topic0("Transfer(address,address,uint256)")
_DEP, _WD = topic0("Deposit(address,uint256)"), topic0("Withdrawal(address,uint256)")
_LIQSIGS = ["LiquidationCall(address,address,address,uint256,uint256,address,bool)",
            "LiquidationCall(address,address,address,uint256,uint256,address)",
            "LiquidateBorrow(address,address,uint256,address,uint256)",
            "AbsorbDebt(address,address,uint256,uint256)",
            "Liquidate(address,address,address,uint256,uint256,uint256,uint256)",
            "Bite(bytes32,address,uint256,uint256,uint256,address,uint256)",
            "Bark(bytes32,address,uint256,uint256,uint256,address,uint256)",
            "Liquidate(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)"]
_LIQ = [topic0(s) for s in _LIQSIGS]
_LIQIN = ",".join(f"'{x}'" for x in _LIQ)
_SELS = ["0x00a718a9", "0xf5e3c462", "0x6f70e66f", "0xc3cecfd2", "0xd8eabcb8"]   # liquidation function selectors
_SELIN = ",".join(f"'{s}'" for s in _SELS)
_MINT = {topic0("Mint(address,uint256,uint256)"), topic0("Mint(address,address,int24,int24,uint128,uint256,uint256)")}
_BURN = {topic0("Burn(address,uint256,uint256,address)"), topic0("Burn(address,int24,int24,uint128,uint256,uint256)")}
_COLLECT = topic0("Collect(address,address,int24,int24,uint128,uint128)")
_MODIFY = topic0("ModifyLiquidity(bytes32,address,int24,int24,int256,bytes32)")
_LQ = _MINT | _BURN | {_COLLECT, _MODIFY}
_PM = "0x000000000004444c5dc75cb358380d2e3de08a90"
_T6909 = topic0("Transfer(address,address,address,uint256,uint256)")
_INIT = topic0("Initialize(bytes32,address,address,uint24,int24,address,uint160,int24)")
_DONATE = topic0("Donate(bytes32,address,uint256,uint256)")
_RD = 0x000C            # beforeSwapReturnDelta 0x0008 · afterSwapReturnDelta 0x0004
_pad = lambda a: "0x" + "0" * 24 + a[2:]
_TAU = _Fr(1, 200)
_Z = "0x" + "0" * 40
_q = lambda sql, p=None: (con().execute(sql, p) if p else con().execute(sql)).fetchall()


# ═════════════════════════════════════════════════════════════════════════
#  Surface counts and fixed cases (items T3-01 … T3-20)
# ═════════════════════════════════════════════════════════════════════════
def _t3_surface():
    """Swap surface from logs alone. Pool = address (+ poolId)."""
    r = con().execute(f"""SELECT count(*), count(DISTINCT transaction_hash),
        count(DISTINCT CASE WHEN topics[1] IN ('{_T3SIG['univ4']}','{_T3SIG['balancer']}') THEN address||'/'||topics[2] ELSE address END),
        count(DISTINCT address) FROM read_parquet('{LOGS}') WHERE topics[1] IN ({_T3ALL})""").fetchone()
    return dict(swaps=int(r[0]), txs=int(r[1]), pools=int(r[2]), contracts=int(r[3]))


SPEC["T3-01"] = lambda: cache("t3s", _t3_surface)


def _t3_rows():
    """(pool, contract, block, tx_index, log_index, sender, tx, sig, data), sorted and read once."""
    return con().execute(f"""SELECT CASE WHEN l.topics[1] IN ('{_T3SIG['univ4']}','{_T3SIG['balancer']}') THEN l.address||'/'||l.topics[2] ELSE l.address END,
        l.address, l.block_number, t.transaction_index, l.log_index, t.from_address, l.transaction_hash, l.topics[1], l.data
      FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash
      WHERE l.topics[1] IN ({_T3ALL}) ORDER BY 1,3,4,5""").fetchall()


def _pairs_two_pointer(rows_, keyidx, cond=None):
    """Ordered pairs within the same key, later in (block, tx_index, log_index) order, block gap ≤ 5 — two pointers."""
    tot = xb = 0; n = len(rows_); i = 0
    while i < n:
        j = i
        while j < n and rows_[j][keyidx] == rows_[i][keyidx]: j += 1
        grp = rows_[i:j]; m = len(grp); e = 0
        for a in range(m):
            while e < m and grp[e][2] - grp[a][2] <= 5: e += 1
            if cond is None: tot += e - a - 1
            else:
                for b in range(a + 1, e):
                    if cond(grp[a], grp[b]): tot += 1; xb += grp[a][2] != grp[b][2]
        i = j
    return tot, xb


def _pair_space_six_sig():
    R = cache("t3rows", _t3_rows)
    byaddr = sorted(R, key=lambda x: (x[1], x[2], x[3], x[4]))
    sp, _ = _pairs_two_pointer(R, 0); spa, _ = _pairs_two_pointer(byaddr, 1)
    per = C.Counter(x[6] for x in R); arb = sum(1 for v in per.values() if v >= 2)
    return dict(sandwich_pairs=sp, sandwich_pairs_if_address_keyed=spa, inflation=spa - sp, arb_txs=arb)


SPEC["T3-02"] = lambda: {k: v for k, v in cache("pair_space_six_sig", _pair_space_six_sig).items() if k != "arb_txs"}


def _t3_same_sender():
    R = cache("t3rows", _t3_rows)
    tot, xb = _pairs_two_pointer(R, 0, cond=lambda a, b: a[5] == b[5])
    return dict(pairs=tot, cross_block=xb, same_block=tot - xb, cross_pct=round(100.0 * xb / tot, 1))


def _t3_reciprocal():
    """UniV2 round trips — the sign of delta0 comes from comparing 64-digit hex strings in SQL
    (zero-padded hex order equals numeric order)."""
    r = con().execute(f"""WITH v AS (
        SELECT l.address pool, l.block_number b, t.transaction_index ti, l.log_index li, t.from_address s,
               CASE WHEN substr(l.data,3,64)>substr(l.data,131,64) THEN 1 WHEN substr(l.data,3,64)<substr(l.data,131,64) THEN -1 ELSE 0 END sg
        FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash
        WHERE l.topics[1]='{_T3SIG['univ2']}' AND length(l.data)=2+4*64)
      SELECT count(*), count(*) FILTER (WHERE a.b<>b.b) FROM v a JOIN v b
        ON a.pool=b.pool AND a.s=b.s AND a.sg*b.sg<0 AND b.b BETWEEN a.b AND a.b+5
        AND (b.b>a.b OR (b.b=a.b AND (b.ti>a.ti OR (b.ti=a.ti AND b.li>a.li))))""").fetchone()
    return dict(pairs=int(r[0]), cross_block=int(r[1]), same_block=int(r[0]) - int(r[1]), cross_pct=round(100.0 * int(r[1]) / int(r[0]), 1))


SPEC["T3-04"] = lambda: cache("t3rc", _t3_reciprocal)
SPEC["T3-09"] = lambda: (lambda s, r: dict(same_sender_before=s["pairs"], same_sender_after=s["same_block"],
    reciprocal_before=r["pairs"], reciprocal_after=r["same_block"]))(cache("t3ss", _t3_same_sender), cache("t3rc", _t3_reciprocal))

def _case_of(qid):
    """(pool, block) of a three-swap sequence item, read from the item text ('pool 0x…' · 'block N')."""
    return ADDRS(qid)[0], _block_of(qid)


def _t3_case(pool, blk):
    """The three consecutive UniV2 swaps the item names (pool and block read from its text)."""
    legs = []
    for d, tx, snd, li in con().execute(f"""SELECT l.data, l.transaction_hash, t.from_address, l.log_index
        FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash
        WHERE l.address='{pool}' AND l.block_number={blk} AND l.topics[1]='{_T3SIG['univ2']}' ORDER BY l.log_index""").fetchall():
        d0 = _w(d, 0) - _w(d, 2); d1 = _w(d, 1) - _w(d, 3)
        legs.append(dict(tx=tx, snd=snd, li=int(li), d0=d0, d1=d1, price=_Fr(abs(d1), abs(d0))))
    if len(legs) != 3: raise ValueError(f"expected three UniV2 swaps of {pool} in block {blk}, found {len(legs)}")
    f, v, b = legs
    liq = int(con().execute(f"""SELECT count(*) FROM read_parquet('{LOGS}') WHERE transaction_hash IN ('{f['tx']}','{b['tx']}') AND topics[1] IN ({_LIQIN})""").fetchone()[0])
    gap = float((f["price"] - v["price"]) / f["price"] * 100)
    return dict(front_price=float(f["price"]), victim_price=float(v["price"]), back_price=float(b["price"]),
        price_gap_pct=round(gap, 4), reciprocal=f["d0"] * b["d0"] < 0, same_sender=f["snd"] == b["snd"],
        victim_third_party=v["snd"] not in (f["snd"], b["snd"]), same_block=True, liq_events=liq, liq_absent=liq == 0,
        tau_pass={str(t): bool(v["price"] < f["price"] * (1 - _Fr(t).limit_denominator(10 ** 6))) for t in (0.0005, 0.001, 0.002, 0.005)})


def T3CASE(qid):
    pool, blk = _case_of(qid)
    return cache(f"t3case:{pool}:{blk}", lambda: _t3_case(pool, blk))


SPEC["T3-05"] = lambda: {k: v for k, v in T3CASE("T3-05").items() if k in ("front_price", "victim_price", "back_price", "price_gap_pct")}


def _t3_arb_case():
    TX = HASHES("T3-03")[0]
    t = con().execute(f"SELECT from_address,to_address,receipt_status,receipt_gas_used,receipt_effective_gas_price FROM read_parquet('{TXS}') WHERE hash='{TX}'").fetchone()
    lg = con().execute(f"SELECT address, topics FROM read_parquet('{LOGS}') WHERE transaction_hash='{TX}' AND topics[1] IN ({_T3ALL})").fetchall()
    pools = {(a + '/' + tp[1]) if tp[0] in (_T3SIG['univ4'], _T3SIG['balancer']) else a for a, tp in lg}
    ben = {t[0].lower(), (t[1] or "").lower()}; net = C.defaultdict(int)
    for tk, f_, to, v in con().execute(f"SELECT token_address,from_address,to_address,value FROM read_parquet('{XFERS}') WHERE transaction_hash='{TX}'").fetchall():
        if to.lower() in ben: net[tk] += int(v)
        if f_.lower() in ben: net[tk] -= int(v)
    gas = int(t[3]) * int(t[4]); w = net[WETH]
    return dict(success=int(t[2]) == 1, swaps=len(lg), pools=len(pools), tokens_decreased=sum(1 for v in net.values() if v < 0),
                tokens_increased=sum(1 for v in net.values() if v > 0), weth_gain_wei=w, gas_cost_wei=gas, gain_over_gas=w > gas)


def _t3_liq_case():
    TX = HASHES("T3-10")[0]
    EV = topic0("LiquidationCall(address,address,address,uint256,uint256,address,bool)")
    t = con().execute(f"SELECT from_address, receipt_status FROM read_parquet('{TXS}') WHERE hash='{TX}'").fetchone()
    tp, d = con().execute(f"SELECT topics, data FROM read_parquet('{LOGS}') WHERE transaction_hash='{TX}' AND topics[1]='{EV}'").fetchone()
    coll, debt, user = ("0x" + x[-40:] for x in tp[1:4]); d2c, lca = _w(d, 0), _w(d, 1); liq = "0x" + d[2 + 64 * 2:2 + 64 * 3][-40:]
    fl = con().execute(f"SELECT token_address,from_address,to_address,value FROM read_parquet('{XFERS}') WHERE transaction_hash='{TX}'").fetchall()
    rep = any(x[0] == debt and x[1].lower() == liq and int(x[3]) == d2c for x in fl)
    got = any(x[0] == coll and x[2].lower() == liq and int(x[3]) == lca for x in fl)
    return dict(success=int(t[1]) == 1, borrower=user, liquidator=liq, debt_to_cover=d2c, liquidated_collateral=lca,
                roles_separate=user != liq, flow_closed=rep and got, liquidator_is_sender=liq == t[0].lower())


def _cycle_closure_transfer_table():
    """Cycle closure with python dicts over the transfer table. Population: txs with ≥2 swaps and no UniV4 swap."""
    per = C.Counter(); v4 = set()
    for tx, sig in con().execute(f"SELECT transaction_hash, topics[1] FROM read_parquet('{LOGS}') WHERE topics[1] IN ({_T3ALL})").fetchall():
        per[tx] += 1
        if sig == _T3SIG['univ4']: v4.add(tx)
    arb = {tx for tx, n in per.items() if n >= 2 and tx not in v4}
    con().execute("CREATE OR REPLACE TEMP TABLE _arb AS SELECT unnest(?) AS h", [sorted(arb)])
    ben = {h: (f_.lower(), (to or "").lower()) for h, f_, to in con().execute(f"SELECT t.hash,t.from_address,t.to_address FROM read_parquet('{TXS}') t JOIN _arb ON _arb.h=t.hash").fetchall()}
    net = C.defaultdict(lambda: C.defaultdict(int))
    for h, tk, f_, to, v in con().execute(f"SELECT x.transaction_hash,x.token_address,x.from_address,x.to_address,x.value FROM read_parquet('{XFERS}') x JOIN _arb ON _arb.h=x.transaction_hash").fetchall():
        b = ben[h]
        if to.lower() in b: net[h][tk] += int(v)
        if f_.lower() in b: net[h][tk] -= int(v)
    closed = routing = other = 0; routing_txs = []
    for h, d in net.items():
        dn = sum(1 for v in d.values() if v < 0); up = sum(1 for v in d.values() if v > 0)
        if dn == 0 and up > 0: closed += 1
        elif dn > 0 and up > 0: routing += 1; routing_txs.append(h)
        else: other += 1
    return dict(arb_txs_no_v4=len(arb), with_flow=len(net), cycle_closed=closed, plain_routing=routing, other=len(arb) - closed - routing,
                routing_txs=sorted(routing_txs))


SPEC["T3-11"] = lambda: {k: v for k, v in cache("cycle_closure_transfer_table", _cycle_closure_transfer_table).items()
                         if k in ("arb_txs_no_v4", "cycle_closed", "plain_routing", "other")}


def _univ4_zero_transfer_share():
    v4tx = {r[0] for r in con().execute(f"SELECT DISTINCT transaction_hash FROM read_parquet('{LOGS}') WHERE topics[1]='{_T3SIG['univ4']}'").fetchall()}
    n = int(con().execute(f"SELECT count(*) FROM read_parquet('{LOGS}') WHERE topics[1]='{_T3SIG['univ4']}'").fetchone()[0])
    con().execute("CREATE OR REPLACE TEMP TABLE _univ4_txs AS SELECT unnest(?) AS h", [sorted(v4tx)])
    has = {r[0] for r in con().execute(f"SELECT DISTINCT x.transaction_hash FROM read_parquet('{XFERS}') x JOIN _univ4_txs ON _univ4_txs.h=x.transaction_hash").fetchall()}
    z = len(v4tx - has)
    return dict(v4_swaps=n, zero_transfer_txs=z, zero_pct=round(100.0 * z / len(v4tx), 2))


def _t3_liq():
    ev = con().execute(f"""SELECT count(*), count(DISTINCT transaction_hash), count(DISTINCT address) FROM read_parquet('{LOGS}') WHERE topics[1] IN ({_LIQIN})""").fetchone()
    per = {s_: 0 for s_ in _SELS}   # selectors with no call are reported as 0
    per.update({s_: int(n) for s_, n in con().execute(f"""SELECT substr(input,1,10) s, count(DISTINCT transaction_hash) FROM read_parquet('{TRACES}')
        WHERE trace_type='call' AND substr(input,1,10) IN ({_SELIN}) GROUP BY 1""").fetchall()})
    r = con().execute(f"""WITH e AS (SELECT DISTINCT transaction_hash h FROM read_parquet('{LOGS}') WHERE topics[1] IN ({_LIQIN})),
        s AS (SELECT DISTINCT transaction_hash h FROM read_parquet('{TRACES}') WHERE trace_type='call' AND substr(input,1,10) IN ({_SELIN})),
        u AS (SELECT COALESCE(e.h,s.h) h, e.h IS NOT NULL ie, s.h IS NOT NULL isl FROM e FULL OUTER JOIN s ON e.h=s.h)
      SELECT count(*), count(*) FILTER (WHERE ie AND isl), count(*) FILTER (WHERE isl),
             count(*) FILTER (WHERE t.receipt_status=0), count(*) FILTER (WHERE t.receipt_status=1)
      FROM u JOIN read_parquet('{TXS}') t ON t.hash=u.h""").fetchone()
    names = {"0x00a718a9": "liquidationCall", "0xf5e3c462": "liquidateBorrow", "0x6f70e66f": "liquidate", "0xc3cecfd2": "absorb", "0xd8eabcb8": "liquidate(MarketParams,…)"}
    return dict(events=int(ev[0]), event_txs=int(ev[1]), contracts=int(ev[2]), selector_txs=int(r[2]),
                per_selector={names[k]: v for k, v in per.items()}, union_txs=int(r[0]), overlap=int(r[1]), failed_txs=int(r[3]), success_txs=int(r[4]))


SPEC["T3-14"] = lambda: {k: v for k, v in cache("t3lq", _t3_liq).items() if k in ("events", "event_txs", "contracts")}
SPEC["T3-15"] = lambda: {k: v for k, v in cache("t3lq", _t3_liq).items() if k in ("selector_txs", "per_selector")}


def _t3_liq_fail():
    TX = HASHES("T3-19")[0]
    st = int(con().execute(f"SELECT receipt_status FROM read_parquet('{TXS}') WHERE hash='{TX}'").fetchone()[0])
    nc = int(con().execute(f"SELECT count(*) FROM read_parquet('{TRACES}') WHERE transaction_hash='{TX}' AND trace_type='call' AND substr(input,1,10)='0x00a718a9'").fetchone()[0])
    ne = int(con().execute(f"SELECT count(*) FROM read_parquet('{LOGS}') WHERE transaction_hash='{TX}' AND topics[1] IN ({_LIQIN})").fetchone()[0])
    nx = int(con().execute(f"SELECT count(*) FROM read_parquet('{XFERS}') WHERE transaction_hash='{TX}'").fetchone()[0])
    return dict(success=st == 1, liquidation_events=ne, token_transfers=nx, liquidation_call_traces=nc)


# ═════════════════════════════════════════════════════════════════════════
#  Rule-M′ adjudication (items T3-21 … T3-40)
# ═════════════════════════════════════════════════════════════════════════
def HASHES(qid): return re.findall(r"0x[0-9a-f]{64}", QTEXT(qid))
def ADDRS(qid): return re.findall(r"0x[0-9a-f]{40}(?![0-9a-f])", QTEXT(qid))
def INTS_AFTER(qid, word): return [int(x.replace(",", "")) for x in re.findall(word + r" ([\d,]+)", QTEXT(qid))]


def IN_LIST(qid):
    """Item input: is the emitting contract on the reference list? (Korean item wording.)"""
    return re.search(r"is (not )?on the crosscheck list", QTEXT(qid)).group(1) is None


def _s256(h):
    v = int(h, 16)
    return v - (1 << 256) if v >> 255 else v


def _poolside(sig, data):
    """Pool-side (token0, token1) change — 64-character data slices."""
    h = data[2:]; u = lambda i: int(h[64 * i:64 * i + 64], 16); s = lambda i: _s256(h[64 * i:64 * i + 64])
    if sig == _TOP["univ2"]: return u(0) - u(2), u(1) - u(3)
    if sig == _TOP["univ3"]: return s(0), s(1)
    if sig == _TOP["univ4"]: return -s(0), -s(1)
    raise ValueError(sig)


def _pools():
    """UniV4 pool table — archive Initialize collection + Initialize logs of the window. PoolKey is re-hashed (assembled word by
    word) and only entries whose hash equals the poolId are kept."""
    from Crypto.Hash import keccak
    out = {}
    def put(tp, d, src):
        w = [d[2 + 64 * i:2 + 64 * (i + 1)] for i in range(5)]
        key = bytes.fromhex(tp[2][2:] + tp[3][2:] + w[0] + w[1] + w[2])           # currency0 · currency1 · fee · tickSpacing · hooks (32-byte words)
        if "0x" + keccak.new(digest_bits=256, data=key).hexdigest() != tp[1]: return
        out[tp[1]] = dict(c0="0x" + tp[2][26:], c1="0x" + tp[3][26:], bits=int(w[2], 16) & 0x3FFF, src=src)
    j = json.load(open(UNIV4_INITIALIZE, encoding="utf-8"))
    assert j["address"] == _PM and j["topic0"] == _INIT
    for L in j["chunks"].values():
        for x in L: put(x["topics"], x["data"], "archive")
    for tp, d in _q(f"SELECT topics, data FROM read_parquet('{LOGS}') WHERE address='{_PM}' AND topics[1]='{_INIT}'"):
        if tp[1] not in out: put(tp, d, "window")
    return out


def _univ4_status(m):
    """UniV4 decidability: pool_unknown · hook_return_delta · v4_liquidity_or_donate · not_closing · closes.
    None when the tx has no UniV4 swap."""
    if not m["v4"]: return None
    P = cache("v4pools", _pools)
    if any(pid not in P for pid, d in m["v4"]): return "pool_unknown"
    if any(P[pid]["bits"] & _RD for pid, d in m["v4"]): return "hook_return_delta"
    if m["v4mod"]: return "v4_liquidity_or_donate"
    need = C.defaultdict(int)
    for pid, d in m["v4"]:
        need[P[pid]["c0"]] -= _s256(d[2:66]); need[P[pid]["c1"]] -= _s256(d[66:130])        # user side -> pool side
    return "closes" if all(need[k] == m["pmin"].get(k, 0) for k in set(need) | set(m["pmin"])) else "not_closing"


def _rate(d0, d1):
    """Received ÷ paid — if the pool received token0, the trader received token1."""
    return _Fr(abs(d1), abs(d0)) if d0 > 0 else _Fr(abs(d0), abs(d1))


def _dec(fr, nd): return float(round(Decimal(fr.numerator) / Decimal(fr.denominator), nd))


# ── Rule M′ — direct log decoding ───────────────────────────────────────
def _mprime(hs):
    hs = sorted(set(hs))
    con().execute("CREATE OR REPLACE TEMP TABLE _vh AS SELECT unnest(?) AS h", [hs])
    M = {}
    for h, f, t, gu, gp, st, b, ti, miner, bf in _q(f"""SELECT t.hash, t.from_address, t.to_address, t.receipt_gas_used, t.receipt_effective_gas_price,
            t.receipt_status, t.block_number, t.transaction_index, bl.miner, bl.base_fee_per_gas
            FROM read_parquet('{TXS}') t JOIN _vh ON _vh.h=t.hash JOIN read_parquet('{BLOCKS}') bl ON bl.number=t.block_number"""):
        M[h] = dict(ben={f, t}, gas=int(gu) * int(gp), ok=int(st) == 1, b=int(b), ti=int(ti), miner=miner.lower(), base=int(bf),
                    net=C.defaultdict(int), eth=0, tip=0, x=[], ethx=[], sw=[], lq=0, lqaddr=set(), wrap=0, liq=0, erc=0,
                    v4=[], v4mod=False, pmin=C.defaultdict(int), c6909=[])
    for h, li, tok, t1, t2, d in _q(f"""SELECT l.transaction_hash, l.log_index, l.address, l.topics[2], l.topics[3], l.data FROM read_parquet('{LOGS}') l
            JOIN _vh ON _vh.h=l.transaction_hash WHERE l.topics[1]='{_TT}' AND len(l.topics)=3"""):
        m = M[h]; f, t, v = "0x" + t1[26:], "0x" + t2[26:], int(d, 16)
        m["x"].append((int(li), tok, f, t, v)); m["erc"] += 1
        if t in m["ben"]: m["net"][tok] += v
        if f in m["ben"]: m["net"][tok] -= v
        if t == _PM: m["pmin"][tok] += v
        if f == _PM: m["pmin"][tok] -= v
    # UniV4: ERC-6909 claims (beneficiary net change · PoolManager settlement) and accompanying ModifyLiquidity/Donate
    for h, t1, t2, idt, d in _q(f"""SELECT l.transaction_hash, l.topics[2], l.topics[3], l.topics[4], l.data FROM read_parquet('{LOGS}') l
            JOIN _vh ON _vh.h=l.transaction_hash WHERE l.address='{_PM}' AND l.topics[1]='{_T6909}'"""):
        m = M[h]; f, t, cur, v = "0x" + t1[26:], "0x" + t2[26:], "0x" + idt[26:], _w(d, 1)
        m["c6909"].append((f, t, cur, v)); k = WETH if cur == _Z else cur
        if t in m["ben"]: m["net"][k] += v
        if f in m["ben"]: m["net"][k] -= v
        if f == _Z: m["pmin"][cur] -= v
        if t == _Z: m["pmin"][cur] += v
    for (h,) in _q(f"""SELECT DISTINCT l.transaction_hash FROM read_parquet('{LOGS}') l JOIN _vh ON _vh.h=l.transaction_hash
            WHERE l.address='{_PM}' AND l.topics[1] IN ('{_MODIFY}','{_DONATE}')"""): M[h]["v4mod"] = True
    for h, li, ad, t0, tp, d in _q(f"""SELECT l.transaction_hash, l.log_index, l.address, l.topics[1], l.topics, l.data FROM read_parquet('{LOGS}') l
            JOIN _vh ON _vh.h=l.transaction_hash WHERE l.topics[1] IN ({_SWIN},'{_DEP}','{_WD}',{_LIQIN},{",".join(f"'{x}'" for x in _LQ)})"""):
        m = M[h]
        if t0 in (_DEP, _WD):
            if ad != WETH: continue
            m["wrap"] += 1; who = "0x" + tp[1][26:]
            if who in m["ben"]: m["net"][WETH] += int(d, 16) if t0 == _DEP else -int(d, 16)
        elif t0 in _LIQ: m["liq"] += 1
        elif t0 in _LQ: m["lq"] += 1; m["lqaddr"].add(ad)
        else:
            m["sw"].append((int(li), ad, (ad + "/" + tp[1]) if t0 in _POOLID else ad, t0))
            if t0 == _TOP["univ4"]: m["v4"].append((tp[1], d))
    for h, f, t, v in _q(f"""SELECT tr.transaction_hash, lower(tr.from_address), lower(tr.to_address), CAST(tr.value AS VARCHAR) FROM read_parquet('{TRACES}') tr
            JOIN _vh ON _vh.h=tr.transaction_hash WHERE tr.trace_type='call' AND tr.call_type='call' AND tr.status=1 AND tr.value>0"""):
        m = M[h]; val = int(v.split(".")[0]); m["ethx"].append((f, t, val))
        if f in m["ben"] and t == m["miner"]: m["tip"] += val; continue
        if t in m["ben"]: m["net"][WETH] += val       # ETH and WETH are one asset — accumulated under the WETH key
        if f in m["ben"]: m["net"][WETH] -= val
        if t == _PM: m["pmin"][_Z] += val
        if f == _PM: m["pmin"][_Z] -= val
    for m in M.values():
        vals = [v for v in m["net"].values() if v != 0]
        m["down"] = sum(1 for v in vals if v < 0); m["up"] = sum(1 for v in vals if v > 0)
        m["cls"] = "closed" if m["down"] == 0 and m["up"] > 0 else ("routing" if m["down"] and m["up"] else "other")
        m["swaps"] = len(m["sw"]); m["pools"] = len({x[2] for x in m["sw"]}); m["dec"] = {x[1] for x in m["sw"]}
        m["n4"] = sum(1 for x in m["sw"] if x[3] == _TOP["univ4"])
        m["ethweth"] = m["net"].get(WETH, 0)
    return M


def _legs(m):
    """Address pairs where each side sent a token the other did not, and neither side is a decoded swap contract."""
    g = C.defaultdict(set)
    for li, tok, f, t, v in m["x"]:
        if _Z not in (f, t): g[(f, t)].add(tok)
    out = []
    for (a, b), s in g.items():
        if a < b and (b, a) in g and a not in m["dec"] and b not in m["dec"]:
            r = g[(b, a)]
            if (s - r) and (r - s): out.append((a, b))
    return sorted(out)


def _swap_leg(m):
    """Net gain compared against gas: only WETH·ETH flows between the beneficiary and decoded swap contracts.
    Contracts that emitted liquidity add/remove events in the same tx are removed from the swap contracts."""
    sc = m["dec"] - m["lqaddr"]
    flows = [(f, t, v) for li, tok, f, t, v in m["x"] if tok == WETH] + list(m["ethx"])
    if _PM in sc:   # ETH·WETH claims minted to (+) or burned from (−) the beneficiary are swap flows with the PoolManager
        flows += [(f, t, v) for f, t, cur, v in m["c6909"] if cur in (_Z, WETH) and (f == _Z or t == _Z)]
        sc = sc | {_Z}
    return sum(v for f, t, v in flows if f in sc and t in m["ben"]) - sum(v for f, t, v in flows if t in sc and f in m["ben"])


def _one(qid):
    h = HASHES(qid)[0]
    return h, cache("mp:" + h, lambda: _mprime([h]))[h]


# ── Item-bounded terms (rulebook section 1.1) ───────────────────────────
_INVOKES_RULEBOOK = ("T3 rulebook",)          # the item asks for the rulebook's own arbitrage definition
_NAMES_BENEFICIARY_NET = ("net WETH gain",)   # the item names beneficiary ETH/WETH net change as the gain


def _gain_measure(qid):
    """Quantity compared with gas in arbitrage row 5. An item that names beneficiary ETH/WETH net change as its own
    check, without invoking the rulebook definition, is adjudicated on that quantity; otherwise the section 6.2
    swap-leg gain applies."""
    t = QTEXT(qid)
    if any(k in t for k in _NAMES_BENEFICIARY_NET) and not any(k in t for k in _INVOKES_RULEBOOK):
        return "beneficiary_net"
    return "swap_leg"


def _v4_settlement_evaluable(qid):
    """Section 4: V4 closure needs the ETH-call settlement surface, i.e. traces in the registered profile."""
    return "traces" in PROFILE(qid)


# ── Decision tables (the order of the rows is the rule) ─────────────────
def _arb_judge(m, qid=None):
    """Arbitrage table with the common scope rules.
    (1) out of scope: no decoded swap on the seven signatures, or a UniV4 swap whose status is not `closes`
    (2) failed tx -> contradicted/anchor_gold
    (3) undecoded exchange leg -> indeterminate/contested (checked before pool count and gas)
    (4) decreased and increased assets coexist (an exchange), or a single pool -> contradicted/anchor_gold
    (5) closed cycle: two pools -> silver; no way to value in ETH/WETH -> silver;
        net ETH/WETH gain against decoded swap contracts (liquidity contracts excluded) > gas -> anchor_gold,
        otherwise the anchor row is refuted and no negative row applies -> hold (last table row)
    (6) anything else (no increased asset, outside the table) -> indeterminate/contested
    With an item id, the item-bounded terms apply: the gain measure it names and its registered evidence profile."""
    gain = _gain_measure(qid) if qid else "swap_leg"
    v4_ok = _v4_settlement_evaluable(qid) if qid else True
    if m["swaps"] == 0 or (m["n4"] > 0 and (not v4_ok or _univ4_status(m) != "closes")): return "out_of_scope", "out_of_scope"
    if not m["ok"]: return "contradicted", "anchor_gold"
    if _legs(m): return "indeterminate", "contested"
    if m["down"] and m["up"]: return "contradicted", "anchor_gold"
    if m["pools"] <= 1: return "contradicted", "anchor_gold"
    if m["down"] == 0 and m["up"] > 0:
        if m["pools"] == 2: return "supported", "silver"
        eth_gain = m["ethweth"]
        conv = any(tok == WETH and (f in m["dec"] or t in m["dec"]) for li, tok, f, t, v in m["x"]) or \
               any(f in m["dec"] or t in m["dec"] for f, t, v in m["ethx"])
        if eth_gain <= 0:
            # The increased asset is not ETH/WETH. silver when the tx offers no conversion path; if it does, the
            # converted gain is not computed here and the verdict is left open (no item takes this path).
            return ("supported", "silver") if not conv else ("indeterminate", "contested")
        g = eth_gain if gain == "beneficiary_net" else _swap_leg(m)
        return ("supported", "anchor_gold") if g > m["gas"] else ("indeterminate", "contested")
    return "indeterminate", "contested"


def _sand_judge(f, b, L, liq, router=None, finals=None):
    """Sandwich table. Not a round trip · more than 5 blocks apart · no third-party same-direction trade in between ·
    liquidation present -> contradicted/anchor_gold. Third-party disadvantage below τ is outside the table -> hold.
    Attribution: same sender (strong) -> shared destination (shared router excluded) or overlapping final recipient
    (weak) -> otherwise hold. Strong attribution in one block -> anchor_gold, else silver."""
    if f is None or b is None: return "indeterminate", "contested"
    if f["dir"] == b["dir"]: return "contradicted", "anchor_gold"
    if b["b"] - f["b"] > 5: return "contradicted", "anchor_gold"
    third = [x for x in L if f["k"] < x["k"] < b["k"] and x["dir"] == f["dir"] and x["s"] not in (f["s"], b["s"])]
    if not third: return "contradicted", "anchor_gold"
    if not min(x["rate"] for x in third) < f["rate"] * (1 - _TAU): return "indeterminate", "contested"
    if liq > 0: return "contradicted", "anchor_gold"
    if f["s"] == b["s"]: strong = True
    elif (f["dest"] == b["dest"] and f["dest"] != router) or (finals is not None and finals[0] & finals[1]): strong = False
    else: return "indeterminate", "contested"
    return ("supported", "anchor_gold") if strong and f["b"] == b["b"] else ("supported", "silver")


def _liq_judge(ok, has_event, sel_calls, sel_success_calls, n_transfers, borrower, liquidator, flow_closed, in_list):
    """Liquidation table. Failed -> contradicted/anchor_gold. No event: contradicted/anchor_gold when every selector
    call reverted or no transfer closes the flow, otherwise hold. Self-liquidation -> contradicted/anchor_gold.
    Incomplete flow -> hold. All conditions met: on the reference list -> anchor_gold, off it -> silver (not a negative)."""
    if not ok: return "contradicted", "anchor_gold"
    if not has_event:
        if sel_calls > 0 and (sel_success_calls == 0 or n_transfers == 0): return "contradicted", "anchor_gold"
        return "indeterminate", "contested"
    if borrower == liquidator: return "contradicted", "anchor_gold"
    if not flow_closed: return "indeterminate", "contested"
    return ("supported", "anchor_gold") if in_list else ("supported", "silver")


def _verdict(pair): return dict(claim_verdict=pair[0], label_status=pair[1])


# ── Whole-surface counts ─────────────────────────────────────────────────
def _pair_space_seven_sig():
    rows_ = _q(f"""SELECT CASE WHEN l.topics[1] IN ('{_POOLID[0]}','{_POOLID[1]}') THEN l.address||'/'||l.topics[2] ELSE l.address END, l.address,
                  l.block_number, t.transaction_index, l.log_index, l.transaction_hash
                  FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash WHERE l.topics[1] IN ({_SWIN})""")
    def count(key):
        rs = sorted(rows_, key=lambda r: (r[key], r[2], r[3], r[4]))
        tot = 0; i = 0; n = len(rs)
        while i < n:
            j = i
            while j < n and rs[j][key] == rs[i][key]: j += 1
            e = i
            for a in range(i, j):
                while e < j and rs[e][2] - rs[a][2] <= 5: e += 1
                tot += e - a - 1
            i = j
        return tot
    same_tx = sum(n * (n - 1) // 2 for n in C.Counter((r[0], r[5]) for r in rows_).values())
    p, pa = count(0), count(1)
    return dict(sandwich_pairs=p, same_tx_pairs=same_tx, sandwich_pairs_if_address_keyed=pa, inflation=pa - p)


SPEC["T3-22"] = lambda: cache("pair_space_seven_sig", _pair_space_seven_sig)


def _cycle_closure_log_decoded():
    per = C.Counter(); v4 = set()
    for h, t0 in _q(f"SELECT transaction_hash, topics[1] FROM read_parquet('{LOGS}') WHERE topics[1] IN ({_SWIN})"):
        per[h] += 1
        if t0 == _TOP["univ4"]: v4.add(h)
    space = [h for h, n in per.items() if n >= 2]
    M = _mprime(space)
    pop = [h for h in space if not (h in v4 and _univ4_status(M[h]) != "closes")]
    cnt = C.Counter(M[h]["cls"] for h in pop)
    return dict(arb_txs=len(pop), cycle_closed=cnt["closed"], plain_routing=cnt["routing"], other=cnt["other"])


SPEC["T3-31"] = lambda: cache("cycle_closure_log_decoded", _cycle_closure_log_decoded)


# ── Arbitrage cases ──────────────────────────────────────────────────────
def _check_t3_21():
    h, m = _one("T3-21"); leg = _swap_leg(m)
    return dict(success=m["ok"], swaps=m["swaps"], pools=m["pools"], tokens_decreased=m["down"], tokens_increased=m["up"],
                ethweth_net_wei=m["ethweth"], liquidity_events=m["lq"], swap_leg_net_wei=leg, gas_cost_wei=m["gas"], swap_leg_over_gas=leg > m["gas"],
                **_verdict(_arb_judge(m, "T3-21")))


SPEC["T3-21"] = _check_t3_21


def _check_t3_23():
    h, m = _one("T3-23")
    return dict(success=m["ok"], swaps=m["swaps"], pools=m["pools"], tokens_decreased=m["down"], tokens_increased=m["up"],
                liquidity_events=m["lq"], weth_wrap_events=m["wrap"], ethweth_net_wei=m["ethweth"], gas_cost_wei=m["gas"],
                gain_over_gas=_swap_leg(m) > m["gas"], builder_payment_wei=m["tip"], undecoded_legs=len(_legs(m)), **_verdict(_arb_judge(m, "T3-23")))


SPEC["T3-23"] = _check_t3_23


def _check_t3_32():
    h, m = _one("T3-32")
    asset = lambda k: "ETH/WETH" if k == WETH else k          # ETH and WETH are reported under one asset name
    dn = sorted((asset(k), abs(v)) for k, v in m["net"].items() if v < 0); up = sorted((asset(k), v) for k, v in m["net"].items() if v > 0)
    return dict(success=m["ok"], swaps=m["swaps"], pools=m["pools"], tokens_decreased=m["down"], tokens_increased=m["up"],
                decreased_token=dn[0][0], increased_token=up[0][0],
                diagnostics={"decreased_amount": dn[0][1], "increased_amount": up[0][1], "builder_payment_wei": m["tip"], "undecoded_legs": len(_legs(m))},
                **_verdict(_arb_judge(m, "T3-32")))


SPEC["T3-32"] = _check_t3_32


def _check_t3_37():
    h, m = _one("T3-37")
    up = sorted(("ETH/WETH" if k == WETH else k, v) for k, v in m["net"].items() if v > 0)
    conv = any(tok == WETH and (f in m["dec"] or t in m["dec"]) for li, tok, f, t, v in m["x"]) or \
           any(f in m["dec"] or t in m["dec"] for f, t, v in m["ethx"])
    return dict(success=m["ok"], swaps=m["swaps"], pools=m["pools"], tokens_decreased=m["down"], increased_token=up[0][0], increased_amount_raw=up[0][1],
                ethweth_conversion_available=conv, undecoded_leg_present=bool(_legs(m)), **_verdict(_arb_judge(m, "T3-37")))


SPEC["T3-37"] = _check_t3_37


def _check_t3_38():
    h, m = _one("T3-38")
    # Flash lender: an outside address that sent a token to the beneficiary and got the same token and amount back
    # (multiset intersection of (token, amount) per address pair).
    sent = C.Counter((f, t, tok, v) for li, tok, f, t, v in m["x"])
    lenders = sorted({f for (f, t, tok, v) in sent if f not in m["ben"] and t in m["ben"] and sent.get((t, f, tok, v), 0) > 0})
    one_or_list = lambda xs: xs[0] if len(xs) == 1 else xs
    # Exchange counterparties (neutral field): outside addresses that gave a token not received from the beneficiary
    # and received a token not given to it -> did they emit a decoded swap log?
    g = C.defaultdict(set)
    for li, tok, f, t, v in m["x"]:
        if _Z not in (f, t): g[(f, t)].add(tok)
    ex = {b: b in m["dec"] for (a, b), s in g.items()
          if a in m["ben"] and b not in m["ben"] and (b, a) in g and (s - g[(b, a)]) and (g[(b, a)] - s)}
    return dict(success=m["ok"], decoded_swaps=m["swaps"], decoded_pools=m["pools"], tokens_decreased=m["down"], tokens_increased=m["up"],
                flash_lender=one_or_list(lenders), exchange_counterparties=dict(sorted(ex.items())),
                ethweth_net_wei=m["ethweth"], gas_cost_wei=m["gas"],
                diagnostics={"builder_payment_wei": m["tip"], "undecoded_legs": len(_legs(m))}, **_verdict(_arb_judge(m, "T3-38")))


SPEC["T3-38"] = _check_t3_38


def _univ4_arb_case(qid):
    """UniV4 arbitrage case: status, claims and PoolManager flows rebuilt here, then the arbitrage table applied."""
    h, m = _one(qid); leg = _swap_leg(m); P = cache("v4pools", _pools)
    return dict(success=m["ok"], decoded_swaps=m["swaps"], decoded_pools=m["pools"], erc20_transfers=m["erc"], erc6909_events=len(m["c6909"]),
                tokens_decreased=m["down"], tokens_increased=m["up"], swap_flow_gain_wei=leg, gas_cost_wei=m["gas"], gain_over_gas=leg > m["gas"],
                v4_status=_univ4_status(m), undecoded_leg_present=bool(_legs(m)), v4_modify_or_donate=m["v4mod"],
                return_delta_pools=sum(1 for pid in {pid for pid, d in m["v4"]} if pid in P and P[pid]["bits"] & _RD), **_verdict(_arb_judge(m, qid)))


SPEC["T3-40"] = lambda: _univ4_arb_case("T3-40")


# ── Out-of-scope cases ───────────────────────────────────────────────────
def _neutral(qid):
    """Neutral fields: one python pass over the tx logs counts decoded swaps per venue, pool keys, Transfer topic
    counts and WETH wraps; successful value-bearing calls come from traces. The verdict applies the arbitrage table
    (scope rules included) to the tx's M′ record."""
    h = HASHES(qid)[0]
    name = {v: k for k, v in _TOP.items()}
    per = {k: 0 for k in _SWS}; pools = set(); tt = C.Counter(); wrap = 0
    for ad, tp in _q(f"SELECT address, topics FROM read_parquet('{LOGS}') WHERE transaction_hash='{h}'"):
        t0 = tp[0]
        if t0 in name:
            per[name[t0]] += 1; pools.add(ad + "/" + tp[1] if t0 in _POOLID else ad)
        elif t0 == _TT: tt[len(tp)] += 1
        elif t0 in (_DEP, _WD) and ad == WETH: wrap += 1
    calls = sum(1 for (v,) in _q(f"""SELECT CAST(value AS VARCHAR) FROM read_parquet('{TRACES}') WHERE transaction_hash='{h}' AND trace_type='call'
                                    AND call_type='call' AND status=1""") if int(v.split(".")[0]) > 0)
    m = cache("mp:" + h, lambda: _mprime([h]))[h]
    return dict(decoded_swaps_by_venue=per, decoded_pools=len(pools),
                transfers_by_type=dict(erc20=tt[3], erc721=tt[4], nonstandard=tt[1], eth_call=calls, weth_wrap=wrap), **_verdict(_arb_judge(m, qid)))


SPEC["T3-33"] = lambda: dict(_neutral("T3-33"), **_univ4_arb_case("T3-33"))
SPEC["T3-35"] = lambda: _neutral("T3-35")


# ── Sandwich cases — slice decoding ─────────────────────────────────────
def _swaps_at(pool, b0, b1):
    out = []
    for b, ti, li, h, snd, dest, t0, tp, d in _q(f"""SELECT l.block_number, t.transaction_index, l.log_index, l.transaction_hash, t.from_address, t.to_address,
            l.topics[1], l.topics, l.data FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash
            WHERE l.address='{pool}' AND l.block_number BETWEEN {b0} AND {b1} AND l.topics[1] IN ('{_TOP['univ2']}','{_TOP['univ3']}')"""):
        d0, d1 = _poolside(t0, d)
        out.append(dict(k=(int(b), int(ti), int(li)), li=int(li), b=int(b), h=h, s=snd, dest=dest, d0=d0, d1=d1, dir=1 if d0 > 0 else -1,
                        rate=_rate(d0, d1), rcp="0x" + tp[-1][26:] if t0 == _TOP["univ2"] else "0x" + tp[2][26:]))
    return sorted(out, key=lambda x: x["k"])


def _by_li(L, li): return next(x for x in L if x["li"] == li)


def _check_t3_24():
    pool = ADDRS("T3-24")[0]; b0, b1 = INTS_AFTER("T3-24", "block")[:2]
    L = _swaps_at(pool, b0, b1)
    con().execute(f"""CREATE OR REPLACE TEMP TABLE _w4 AS SELECT l.block_number b, t.transaction_index ti, l.log_index li, t.from_address s,
        CASE WHEN substr(l.data,3,64)>substr(l.data,131,64) THEN 1 WHEN substr(l.data,3,64)<substr(l.data,131,64) THEN -1 ELSE 0 END sg
        FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash
        WHERE l.address='{pool}' AND l.block_number BETWEEN {b0} AND {b1} AND l.topics[1]='{_TOP['univ2']}'""")
    pr = _q("""SELECT a.b, a.ti, a.li, b.b, b.ti, b.li FROM _w4 a JOIN _w4 b ON a.s=b.s AND a.sg*b.sg<0
               AND (b.b>a.b OR (b.b=a.b AND (b.ti>a.ti OR (b.ti=a.ti AND b.li>a.li))))""")
    worse = 0
    for fb, fti, fli, bb, bti, bli in pr:
        f = next(x for x in L if x["k"] == (fb, fti, fli))
        mid = [x for x in L if (fb, fti, fli) < x["k"] < (bb, bti, bli) and x["s"] != f["s"] and x["dir"] == f["dir"]]
        worse += bool(mid) and min(x["rate"] for x in mid) < f["rate"] * (1 - _TAU)
    return dict(swaps_in_window=int(_q("SELECT count(*) FROM _w4")[0][0]), reciprocal_pairs=len(pr),
                same_block_pairs=sum(1 for p in pr if p[0] == p[3]), cross_block_pairs=sum(1 for p in pr if p[0] != p[3]),
                pairs_with_worse_third_party=worse)


SPEC["T3-24"] = _check_t3_24


def _check_t3_25():
    pool = ADDRS("T3-25")[0]; blk = INTS_AFTER("T3-25", "block")[0]
    lis = [int(x) for x in re.search(r"log_index (\d+) · (\d+) · (\d+)", QTEXT("T3-25")).groups()]
    L = _swaps_at(pool, blk, blk); f, v, b = (_by_li(L, x) for x in lis)
    return dict(front_rate=_dec(f["rate"], 13), victim_rate=_dec(v["rate"], 13), price_gap_pct=_dec((f["rate"] - v["rate"]) / f["rate"] * 100, 4),
                front_token0_in_raw=f["d0"], back_token0_out_raw=-b["d0"], roundtrip_positive=-b["d0"] > f["d0"])


SPEC["T3-25"] = _check_t3_25


def _sand_claim(qid):
    pool = ADDRS(qid)[0]; blk = INTS_AFTER(qid, "block")[0]
    lis = [int(x) for x in re.findall(r"log_index (\d+)", QTEXT(qid))][:2]
    L = _swaps_at(pool, blk - 5, blk + 5); f, b = _by_li([x for x in L if x["b"] == blk], lis[0]), _by_li([x for x in L if x["b"] >= blk], lis[1])
    mid = [x for x in L if f["k"] < x["k"] < b["k"] and x["s"] not in (f["s"], b["s"]) and x["dir"] == f["dir"]]
    liq = int(_q(f"SELECT count(*) FROM read_parquet('{LOGS}') WHERE transaction_hash IN ('{f['h']}','{b['h']}') AND topics[1] IN ({_LIQIN})")[0][0])
    return pool, L, f, b, mid, liq


def _check_t3_26():
    pool, L, f, b, mid, liq = _sand_claim("T3-26")
    # swaps in between = swaps by addresses other than the two leg senders (any direction); same direction reported separately
    between = [x for x in L if f["k"] < x["k"] < b["k"] and x["s"] not in (f["s"], b["s"])]
    v = between[0]
    return dict(reciprocal=f["dir"] != b["dir"], same_sender=f["s"] == b["s"], victim_third_party=bool(between),
                victim_same_direction=v["dir"] == f["dir"],
                price_gap_pct=_dec((f["rate"] - v["rate"]) / f["rate"] * 100, 4), worse_at_tau=v["rate"] < f["rate"] * (1 - _TAU),
                same_block=f["b"] == b["b"], liq_absent=liq == 0,
                diagnostics={"liquidation_events": liq, "victim_pool_delta0": v["d0"]},
                **_verdict(_sand_judge(f, b, L, liq)))


SPEC["T3-26"] = _check_t3_26


def _check_t3_27():
    pool, L, f, b, mid, liq = _sand_claim("T3-27")
    lq = _q(f"SELECT transaction_hash, topics[1] FROM read_parquet('{LOGS}') WHERE transaction_hash IN ('{f['h']}','{b['h']}') AND address='{pool}'")
    # Same-pool liquidity events in the legs are a JIT feature, not an input of the table (neither disqualifying nor adding).
    return dict(reciprocal=f["dir"] != b["dir"], same_sender=f["s"] == b["s"], victim_third_party=bool(mid),
                worse_at_tau=bool(mid) and min(x["rate"] for x in mid) < f["rate"] * (1 - _TAU), same_block=f["b"] == b["b"], liquidation_events=liq,
                front_liquidity_add_events=sum(1 for h, t0 in lq if h == f["h"] and t0 in _MINT),
                back_liquidity_remove_events=sum(1 for h, t0 in lq if h == b["h"] and (t0 in _BURN or t0 == _COLLECT)),
                **_verdict(_sand_judge(f, b, L, liq)))


SPEC["T3-27"] = _check_t3_27


def _check_t3_28():
    # Synthetic twin — only the back leg differs. The same table applied to the altered pair splits at the round-trip row.
    pool, L, f, b, mid, liq = _sand_claim("T3-28")
    between = [x for x in L if f["k"] < x["k"] < b["k"] and x["s"] not in (f["s"], b["s"])]
    return dict(reciprocal=f["dir"] != b["dir"], same_sender=f["s"] == b["s"], victim_third_party=bool(between),
                worse_at_tau=bool(mid) and min(x["rate"] for x in mid) < f["rate"] * (1 - _TAU), same_block=f["b"] == b["b"],
                liq_absent=liq == 0, diagnostics={"leg1_pool_delta0": abs(f["d0"]), "leg2_pool_delta0": abs(b["d0"])},
                **_verdict(_sand_judge(f, b, L, liq)))


SPEC["T3-28"] = _check_t3_28


def _check_t3_29():
    pool, L, f, b, mid, liq = _sand_claim("T3-29")
    router = re.search(r"(0x[0-9a-f]{40}) is treated as a shared router", QTEXT("T3-29")).group(1)
    def final(h, rcp):
        if rcp != router: return {rcp}
        s = {"0x" + t2[26:] for (t2,) in _q(f"""SELECT topics[3] FROM read_parquet('{LOGS}') WHERE transaction_hash='{h}' AND topics[1]='{_TT}'
                                              AND len(topics)=3 AND topics[2]='0x{'0'*24}{router[2:]}'""")}
        s |= {t for (t,) in _q(f"""SELECT lower(to_address) FROM read_parquet('{TRACES}') WHERE transaction_hash='{h}' AND trace_type='call' AND call_type='call'
                                   AND status=1 AND value>0 AND lower(from_address)='{router}'""")}
        return s - {WETH, pool, router}
    ff, bf = final(f["h"], f["rcp"]), final(b["h"], b["rcp"])
    return dict(reciprocal=f["dir"] != b["dir"], same_block=f["b"] == b["b"], victim_third_party=bool(mid),
                worse_at_tau=bool(mid) and min(x["rate"] for x in mid) < f["rate"] * (1 - _TAU), same_sender=f["s"] == b["s"],
                common_beneficiary=bool(ff & bf), liquidation_events=liq,
                diagnostics={"front_pool_delta0": abs(f["d0"]), "back_pool_delta0": abs(b["d0"])},
                front_final_recipient=sorted(ff)[0] if len(ff) == 1 else sorted(ff),
                back_final_recipient=sorted(bf)[0] if len(bf) == 1 else sorted(bf),
                **_verdict(_sand_judge(f, b, L, liq, router=router, finals=(ff, bf))))


SPEC["T3-29"] = _check_t3_29


# ── Liquidation cases ────────────────────────────────────────────────────
def _check_t3_30():
    h = HASHES("T3-30")[0]
    ok, snd = _q(f"SELECT receipt_status, from_address FROM read_parquet('{TXS}') WHERE hash='{h}'")[0]
    ev = _q(f"""SELECT topics, data FROM read_parquet('{LOGS}') WHERE transaction_hash='{h}'
                AND topics[1]='{topic0("LiquidationCall(address,address,address,uint256,uint256,address,bool)")}'""")
    tp, d = ev[0]
    coll, debt, user = ("0x" + x[26:] for x in tp[1:4]); d2c, lca = _w(d, 0), _w(d, 1); liq = "0x" + d[2 + 64 * 2 + 24:2 + 64 * 3]
    m = cache("mp:" + h, lambda: _mprime([h]))[h]
    rep = any(tok == debt and f == liq and v == d2c for li, tok, f, t, v in m["x"])
    got = any(tok == coll and t == liq and v == lca for li, tok, f, t, v in m["x"])
    return dict(success=int(ok) == 1, borrower=user, liquidator=liq, debt_to_cover=d2c, liquidated_collateral=lca, roles_separate=user != liq,
                flow_closed=rep and got, liquidator_is_sender=liq == snd,
                **_verdict(_liq_judge(int(ok) == 1, len(ev) > 0, 0, 0, m["erc"], user, liq, rep and got, IN_LIST("T3-30"))))


SPEC["T3-30"] = _check_t3_30


def _check_t3_34():
    h = HASHES("T3-34")[0]
    ok, snd = _q(f"SELECT receipt_status, from_address FROM read_parquet('{TXS}') WHERE hash='{h}'")[0]
    ev = _q(f"""SELECT address, data FROM read_parquet('{LOGS}') WHERE transaction_hash='{h}'
                AND topics[1]='{topic0("LiquidateBorrow(address,address,uint256,address,uint256)")}'""")
    emit, d = ev[0]
    a = lambda i: "0x" + d[2 + 64 * i + 24:2 + 64 * (i + 1)]
    liq, bor, rep, ctc, seize = a(0), a(1), _w(d, 2), a(3), _w(d, 4)
    m = cache("mp:" + h, lambda: _mprime([h]))[h]
    repaid = any(f == liq and t == emit and v == rep for li, tok, f, t, v in m["x"])
    seized = any(tok == ctc and f == bor and t == liq for li, tok, f, t, v in m["x"])
    return dict(success=int(ok) == 1, liquidator=liq, borrower=bor, repay_amount=rep, seize_tokens=seize, roles_separate=liq != bor, debt_repaid=repaid,
                collateral_seized=seized, liquidator_is_sender=liq == snd,
                **_verdict(_liq_judge(int(ok) == 1, len(ev) > 0, 0, 0, m["erc"], bor, liq, repaid and seized, IN_LIST("T3-34"))))


SPEC["T3-34"] = _check_t3_34


def _check_t3_36():
    # Synthetic twin — only the liquidator address differs. Compare the claimed address with the event's liquidator;
    # the claimed address's involvement in transfers sets the strength of the refutation.
    h = HASHES("T3-36")[0]
    snd = _q(f"SELECT from_address FROM read_parquet('{TXS}') WHERE hash='{h}'")[0][0]
    claimed = re.search(r"is (0x[0-9a-f]{40}), which sent", QTEXT("T3-36")).group(1)       # the address the claim names
    d = _q(f"""SELECT data FROM read_parquet('{LOGS}') WHERE transaction_hash='{h}'
               AND topics[1]='{topic0("LiquidationCall(address,address,address,uint256,uint256,address,bool)")}'""")[0][0]
    ev_liq = "0x" + d[2 + 64 * 2 + 24:2 + 64 * 3]
    xs = _q(f"SELECT topics[2], topics[3] FROM read_parquet('{LOGS}') WHERE transaction_hash='{h}' AND topics[1]='{_TT}' AND len(topics)=3")
    n = sum(1 for a, b in xs if claimed in ("0x" + a[26:], "0x" + b[26:]))
    if ev_liq == claimed: v = ("supported", "anchor_gold")
    elif n == 0: v = ("contradicted", "anchor_gold")          # the event names another liquidator and the claimed address has no flow — direct refutation
    else: v = ("contradicted", "contested")                   # the event differs but the claimed address is also in the flow — weak signal
    return dict(event_liquidator=ev_liq, sender_token_transfers=n, **_verdict(v))


SPEC["T3-36"] = _check_t3_36


def _check_t3_39():
    h = HASHES("T3-39")[0]
    ok = int(_q(f"SELECT receipt_status FROM read_parquet('{TXS}') WHERE hash='{h}'")[0][0])
    calls = [(st, err) for inp, st, err in _q(f"SELECT input, status, error FROM read_parquet('{TRACES}') WHERE transaction_hash='{h}' AND trace_type='call'")
             if (inp or "")[:10] in _SELS]
    lg = _q(f"SELECT topics[1], len(topics) FROM read_parquet('{LOGS}') WHERE transaction_hash='{h}'")
    nev = sum(1 for t0, n in lg if t0 in _LIQ); nx = sum(1 for t0, n in lg if t0 == _TT and n == 3)
    return dict(success=ok == 1, liquidation_events=nev, liquidation_selector_calls=len(calls),
                reverted_selector_calls=sum(1 for st, err in calls if int(st) == 0), token_transfers=nx,
                **_verdict(_liq_judge(ok == 1, nev > 0, len(calls), sum(1 for st, err in calls if int(st) == 1), nx, None, None, False, False)))


SPEC["T3-39"] = _check_t3_39


# ═════════════════════════════════════════════════════════════════════════
#  Verdicts of items T3-03 … T3-20 — the three decision tables applied to recomputed evidence
# ═════════════════════════════════════════════════════════════════════════
# Case items name a tx, pool or block: the table is applied to that case. Premise items describe a configuration in
# words (rulebook section 1.1): every raw-data instance of the stated configuration is collected, features the item
# does not state are absent (instances carrying them are reported as excluded, never judged into the verdict), the
# table is applied to each remaining instance, and the item gets a verdict only when instances exist and all land
# on the same row (_premise_verdict raises otherwise).
LENDING = config.dune("lending_borrow")
_AAVE_LIQ = [topic0(s) for s in _LIQSIGS[:2]]          # LiquidationCall (with and without receiveAToken)
_COMP_LIQ = topic0(_LIQSIGS[2])                         # LiquidateBorrow


def _premise_verdict(vs, what):
    c = C.Counter(vs)
    if len(c) != 1:
        raise ValueError(f"{what}: premise instances do not share one verdict: {dict(c)}")
    return next(iter(c))


def _block_of(qid):
    """Block number named in the item text ('block N')."""
    return int(re.search(r"block ([\d,]+)", QTEXT(qid)).group(1).replace(",", ""))


def _liq_in(hs):
    """Liquidation events in the given txs (front/back legs)."""
    return int(_q(f"SELECT count(*) FROM read_parquet('{LOGS}') WHERE transaction_hash IN ({','.join(repr(h) for h in hs)}) AND topics[1] IN ({_LIQIN})")[0][0])


def _crosscheck_list():
    """Frozen liquidation cross-check list as the items define it: the contracts that emitted borrow_liquidation in the
    reference-standard Dune lending_borrow table of the window. It only sets the grade (rulebook section 7.3)."""
    return {a.lower() for (a,) in _q(f"""SELECT DISTINCT project_contract_address FROM read_parquet('{LENDING}')
                                         WHERE transaction_type='borrow_liquidation' AND project_contract_address IS NOT NULL""")}


# ── Arbitrage ─────────────────────────────────────────────────────────────
def _check_t3_03():
    """Named tx: the arbitrage table on its rule-M′ record with the item-bounded terms. The item names its own checks
    (success, swaps, pools, decreased/increased assets, beneficiary WETH net change against gas) without invoking the
    rulebook definition, so row 5 compares the named beneficiary net change with gas (section 1.1)."""
    h, m = _one("T3-03")
    return dict(_t3_arb_case(), diagnostics={"gain_measure": _gain_measure("T3-03"), "swap_leg_gain_wei": _swap_leg(m)},
                **_verdict(_arb_judge(m, "T3-03")))


def _unstated_arb_features(m, qid):
    """Features that move a transaction to another arbitrage row than the ones a premise states: a failed receipt,
    an undecoded exchange leg, or V4 settlement that cannot be closed under the item's profile."""
    f = set()
    if not m["ok"]: f.add("failed")
    if _legs(m): f.add("undecoded_leg")
    if m["n4"] > 0 and (not _v4_settlement_evaluable(qid) or _univ4_status(m) != "closes"): f.add("v4_not_evaluable")
    return f


def _check_t3_12():
    """Premise: a transaction with several swaps over several pools that ends with both a decreased and an increased
    asset. The count is the item's transfer-table screen. The verdict applies the arbitrage table to every raw-data
    instance of the stated configuration (routing, >= 2 decoded swaps, >= 2 pools); instances carrying a feature the
    item does not state are excluded and reported (section 1.1)."""
    r = cache("cycle_closure_transfer_table", _cycle_closure_transfer_table)
    M = cache("routing_mprime", lambda: _mprime(r["routing_txs"]))
    stated = [m for m in M.values() if m["cls"] == "routing" and m["swaps"] >= 2 and m["pools"] >= 2]
    excluded = C.Counter(x for m in stated for x in _unstated_arb_features(m, "T3-12"))
    inst = [m for m in stated if not _unstated_arb_features(m, "T3-12")]
    return dict(plain_routing=r["plain_routing"],
                diagnostics={"stated_configuration": len(stated), "judged_instances": len(inst),
                             "excluded_unstated_features": dict(excluded)},
                **_verdict(_premise_verdict([_arb_judge(m, "T3-12") for m in inst], "T3-12")))


# ── Uniswap V4 ────────────────────────────────────────────────────────────
def _univ4_gate_all():
    """V4 gate (rulebook section 4) for every tx with a UniV4 swap, on the full registered evidence
    (archive PoolKeys, ERC-20, successful ETH calls, ERC-6909). Returns Counter[v4_status]."""
    hs = sorted({h for (h,) in _q(f"SELECT DISTINCT transaction_hash FROM read_parquet('{LOGS}') WHERE topics[1]='{_TOP['univ4']}'")})
    out = C.Counter()
    for i in range(0, len(hs), 100000):
        out.update(_univ4_status(m) for m in _mprime(hs[i:i + 100000]).values())
    return out


def _check_t3_13():
    """Section 4 with the registered profile: an item whose data_sources lack traces cannot establish ETH-call
    settlement, so V4 closure is not evaluable and V4 bundles are out of scope. With traces the gate is applied
    transaction by transaction and a single scope verdict holds only if no V4 transaction closes."""
    numeric = _univ4_zero_transfer_share()
    if not _v4_settlement_evaluable("T3-13"):
        return dict(numeric, registered_profile=sorted(PROFILE("T3-13")), **_verdict(("out_of_scope", "out_of_scope")))
    g = cache("univ4_gate_all", _univ4_gate_all)
    if g["closes"]:
        raise ValueError(f"T3-13: V4 transactions close under the registered profile: {dict(g)}")
    return dict(numeric, **_verdict(("out_of_scope", "out_of_scope")))


# ── Sandwich ──────────────────────────────────────────────────────────────
def _sand_block_case(qid):
    """Named pool and block: front = first and back = last swap the pool logged in that block; the table is applied
    with the five-block window around it."""
    pool = ADDRS(qid)[0]; blk = _block_of(qid)
    L = _swaps_at(pool, blk - 5, blk + 5); inb = [x for x in L if x["b"] == blk]
    if len(inb) != 3: raise ValueError(f"{qid}: expected three swaps in block {blk}, found {len(inb)}")
    f, b = inb[0], inb[-1]
    return _sand_judge(f, b, L, _liq_in([f["h"], b["h"]]))


def _check_t3_06():
    got = {k: v for k, v in T3CASE("T3-06").items() if k in ("reciprocal", "same_sender", "victim_third_party", "same_block", "liq_absent")}
    return dict(got, **_verdict(_sand_block_case("T3-06")))


def _check_t3_07():
    """Threshold sensitivity is reported for four values; the verdict uses the adopted τ = 0.005."""
    return dict(tau_pass=T3CASE("T3-07")["tau_pass"], **_verdict(_sand_block_case("T3-07")))


def _sender_worst_pairs():
    """Premise instances on the UniV2/V3 surface: same-sender reciprocal legs in one pool at most five blocks apart
    whose worst-priced same-direction in-between swap was sent by the leg sender itself. Every pair is re-examined
    with the leg sender set aside (a leg sender is never its own victim) and judged by the sandwich table.
    Returns Counter[(third-party same-direction swap left in between, verdict)]."""
    liqtx = {h for (h,) in _q(f"SELECT DISTINCT transaction_hash FROM read_parquet('{LOGS}') WHERE topics[1] IN ({_LIQIN})")}
    by = C.defaultdict(list)
    for a, b, ti, li, s, t0, d, h in _q(f"""SELECT l.address, l.block_number, t.transaction_index, l.log_index, t.from_address, l.topics[1], l.data,
            l.transaction_hash FROM read_parquet('{LOGS}') l JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash
            WHERE l.topics[1] IN ('{_TOP['univ2']}','{_TOP['univ3']}') ORDER BY 1,2,3,4"""):
        if len(d) != 2 + 64 * (4 if t0 == _TOP["univ2"] else 5): continue          # malformed data
        d0, d1 = _poolside(t0, d)
        if d0 == 0 or d1 == 0: continue                                             # no direction or no price
        by[a].append(dict(k=(int(b), int(ti), int(li)), b=int(b), s=s, h=h, dir=1 if d0 > 0 else -1, rate=_rate(d0, d1)))
    out = C.Counter()
    for L in by.values():
        for i, f in enumerate(L):
            for j in range(i + 1, len(L)):
                b = L[j]
                if b["b"] - f["b"] > 5: break
                if b["s"] != f["s"] or b["dir"] == f["dir"]: continue
                mid = [x for x in L[i + 1:j] if x["dir"] == f["dir"]]
                if not mid: continue
                worst = min(x["rate"] for x in mid)
                if not any(x["s"] == f["s"] and x["rate"] == worst for x in mid): continue
                third = any(x["s"] != f["s"] for x in mid)
                out[(third, _sand_judge(f, b, L[i:j + 1], (f["h"] in liqtx) + (b["h"] in liqtx)))] += 1
    return out


def _check_t3_08():
    """Premise: same-sender reciprocal legs whose worst-priced same-direction in-between swap is the sender's own.
    Another third-party swap in between is a feature the item does not state, so instances carrying one are excluded
    and reported (section 1.1); the table is applied to the remaining instances and victim presence is read from them."""
    P = cache("sender_worst_pairs", _sender_worst_pairs)
    judged, excluded = C.Counter(), C.Counter()
    for (third, verdict), count in P.items():
        (excluded if third else judged)[verdict] += count
    victims = {third for (third, verdict), count in P.items() if not third and count}
    return dict(victim_present=next(iter(victims)) if len(victims) == 1 else None,
                diagnostics={"judged_instances": sum(judged.values()),
                             "excluded_other_third_party": sum(excluded.values())},
                **_verdict(_premise_verdict(list(judged.elements()), "T3-08")))


# ── Liquidation ───────────────────────────────────────────────────────────
def _check_t3_10():
    """Named tx: the liquidation table with the grade taken from the cross-check list (the item text does not state it)."""
    r = _t3_liq_case(); h = HASHES("T3-10")[0]
    emit = _q(f"""SELECT address FROM read_parquet('{LOGS}') WHERE transaction_hash='{h}'
                  AND topics[1]='{topic0("LiquidationCall(address,address,address,uint256,uint256,address,bool)")}'""")[0][0]
    listed = emit in cache("crosscheck_list", _crosscheck_list)
    return dict(r, emitter_listed=listed, **_verdict(_liq_judge(r["success"], True, 0, 0, None, r["borrower"], r["liquidator"], r["flow_closed"], listed)))


def _liq_union_failed():
    """Failed txs of the event ∪ selector union, each judged by the liquidation table from its own receipt, logs and traces."""
    fails = [h for (h,) in _q(f"""WITH e AS (SELECT DISTINCT transaction_hash h FROM read_parquet('{LOGS}') WHERE topics[1] IN ({_LIQIN})),
        s AS (SELECT DISTINCT transaction_hash h FROM read_parquet('{TRACES}') WHERE trace_type='call' AND substr(input,1,10) IN ({_SELIN})),
        u AS (SELECT h FROM e UNION SELECT h FROM s)
      SELECT u.h FROM u JOIN read_parquet('{TXS}') t ON t.hash=u.h WHERE t.receipt_status=0 ORDER BY 1""")]
    con().execute("CREATE OR REPLACE TEMP TABLE _lf AS SELECT unnest(?) AS h", [fails])
    ev, xf, calls, okc = C.Counter(), C.Counter(), C.Counter(), C.Counter()
    for h, t0, n in _q(f"SELECT l.transaction_hash, l.topics[1], len(l.topics) FROM read_parquet('{LOGS}') l JOIN _lf ON _lf.h=l.transaction_hash"):
        ev[h] += t0 in _LIQ; xf[h] += t0 == _TT and n == 3
    for h, st in _q(f"""SELECT tr.transaction_hash, tr.status FROM read_parquet('{TRACES}') tr JOIN _lf ON _lf.h=tr.transaction_hash
                         WHERE tr.trace_type='call' AND substr(tr.input,1,10) IN ({_SELIN})"""):
        calls[h] += 1; okc[h] += int(st) == 1
    ok = dict(_q(f"SELECT t.hash, t.receipt_status FROM read_parquet('{TXS}') t JOIN _lf ON _lf.h=t.hash"))
    return [_liq_judge(int(ok[h]) == 1, ev[h] > 0, calls[h], okc[h], xf[h], None, None, False, False) for h in fails]


def _check_t3_16():
    got = {k: v for k, v in cache("t3lq", _t3_liq).items() if k in ("event_txs", "selector_txs", "union_txs", "overlap", "failed_txs", "success_txs")}
    return dict(got, **_verdict(_premise_verdict(cache("liq_union_failed", _liq_union_failed), "T3-16")))


def _liq_events():
    """Every LiquidationCall / LiquidateBorrow event with the claim evidence of the liquidation table: success, roles,
    debt outflow from and collateral inflow to the event's liquidator (3-topic Transfer logs of the same tx), the
    emitter's list membership, and whether debt and collateral are the same asset. Other liquidation signatures are
    not decoded here. An event whose topic count and data length are not the declared layout of its signature
    (LiquidationCall: 3 indexed assets/user + debtToCover · liquidatedCollateralAmount · liquidator [· receiveAToken];
    LiquidateBorrow: no indexed argument, data words liquidator · borrower · repayAmount · cTokenCollateral · seizeTokens)
    cannot have its roles or amounts read; it is kept with decodable=False and never judged."""
    ev = _q(f"""SELECT l.transaction_hash, l.address, l.topics, l.data, t.receipt_status FROM read_parquet('{LOGS}') l
                JOIN read_parquet('{TXS}') t ON t.hash=l.transaction_hash WHERE l.topics[1] IN ({",".join(repr(x) for x in _AAVE_LIQ + [_COMP_LIQ])})""")
    con().execute("CREATE OR REPLACE TEMP TABLE _le AS SELECT unnest(?) AS h", [sorted({x[0] for x in ev})])
    X = C.defaultdict(list)
    for h, tok, t1, t2, d in _q(f"""SELECT l.transaction_hash, l.address, l.topics[2], l.topics[3], l.data FROM read_parquet('{LOGS}') l
                                    JOIN _le ON _le.h=l.transaction_hash WHERE l.topics[1]='{_TT}' AND len(l.topics)=3"""):
        X[h].append((tok, "0x" + t1[26:], "0x" + t2[26:], int(d, 16)))
    LST = cache("crosscheck_list", _crosscheck_list); out = []
    for h, emit, tp, d, st in ev:
        a = lambda i: "0x" + d[2 + 64 * i + 24:2 + 64 * (i + 1)]
        if (len(tp), len(d)) != _LIQ_LAYOUT[tp[0]]:
            out.append(dict(h=h, emitter=emit, ok=int(st) == 1, decodable=False, listed=emit in LST))
            continue
        if tp[0] in _AAVE_LIQ:
            coll, debt, bor = ("0x" + x[26:] for x in tp[1:4]); d2c, lca, liq = _w(d, 0), _w(d, 1), a(2)
            rep = any(tok == debt and f == liq and v == d2c for tok, f, t, v in X[h])
            got = any(tok == coll and t == liq and v == lca for tok, f, t, v in X[h])
        else:
            liq, bor, rp, coll = a(0), a(1), _w(d, 2), a(3)
            paid = [tok for tok, f, t, v in X[h] if f == liq and t == emit and v == rp]
            rep, debt = bool(paid), (paid[0] if paid else None)
            got = any(tok == coll and f == bor and t == liq for tok, f, t, v in X[h])
        out.append(dict(h=h, emitter=emit, ok=int(st) == 1, decodable=True, borrower=bor, liquidator=liq, flow_closed=rep and got,
                        same_asset=debt == coll, listed=emit in LST))
    return out


# (topic count, data length) of the declared layouts
_LIQ_LAYOUT = {_AAVE_LIQ[0]: (4, 2 + 4 * 64), _AAVE_LIQ[1]: (4, 2 + 3 * 64), _COMP_LIQ: (1, 2 + 5 * 64)}


def _judge_event(e):
    return _liq_judge(e["ok"], True, 0, 0, None, e["borrower"], e["liquidator"], e["flow_closed"], e["listed"])


def _price_surface():
    """Columns of the registered raw tables that could value one asset in another (USD, oracle or a non-gas price)."""
    hits = []
    for f in sorted(glob.glob(os.path.join(config.PARQUET_DIR, "*.parquet"))):
        for r in _q(f"DESCRIBE SELECT * FROM read_parquet('{f}')"):
            c = r[0].lower()
            if "usd" in c or "oracle" in c or ("price" in c and "gas" not in c): hits.append((os.path.basename(f), r[0]))
    return hits


def _discount_judge(liq_verdict, priced):
    """Discount claim: the liquidation itself must hold; comparing collateral with debt of another asset then needs a
    price surface. Without one the claim meets the last liquidation row (indeterminate/contested)."""
    if liq_verdict[0] != "supported": return liq_verdict
    if not priced: return "indeterminate", "contested"
    raise NotImplementedError("a priced discount test is not part of the tables")


def _check_t3_17():
    """Premise instances: liquidations the table supports whose debt and collateral are different assets (the value
    comparison the item asks for)."""
    priced = bool(cache("price_surface", _price_surface))
    E = cache("liq_events", _liq_events)
    inst = [e for e in E if e["decodable"] and not e["same_asset"] and _judge_event(e)[0] == "supported"]
    return dict(price_surface_present=priced, diagnostics={"supported_cross_asset_events": len(inst),
                                                           "undecodable_layout_events": sum(not e["decodable"] for e in E)},
                **_verdict(_premise_verdict([_discount_judge(_judge_event(e), priced) for e in inst], "T3-17")))


def _check_t3_18():
    """Premise instances: successful liquidation events with separate roles and a closed flow whose emitter never
    appears on the cross-check list."""
    E = cache("liq_events", _liq_events)
    inst = [e for e in E if e["decodable"] and e["ok"] and e["borrower"] != e["liquidator"] and e["flow_closed"] and not e["listed"]]
    return dict(diagnostics={"off_list_closed_events": len(inst), "crosscheck_list_size": len(cache("crosscheck_list", _crosscheck_list)),
                             "undecodable_layout_events": sum(not e["decodable"] for e in E)},
                **_verdict(_premise_verdict([_judge_event(e) for e in inst], "T3-18")))


def _check_t3_19():
    """Named tx: the liquidation table from its receipt, liquidation events, token transfers and selector calls."""
    r = _t3_liq_fail(); h = HASHES("T3-19")[0]
    st = [int(s) for (s,) in _q(f"""SELECT status FROM read_parquet('{TRACES}') WHERE transaction_hash='{h}' AND trace_type='call'
                                    AND substr(input,1,10) IN ({_SELIN})""")]
    return dict(r, **_verdict(_liq_judge(r["success"], r["liquidation_events"] > 0, len(st), sum(st), r["token_transfers"], None, None, False, False)))


# ── Ordering evidence only ───────────────────────────────────────────────
def _ordering_only():
    """Premise instances: per block, the tx paying the highest priority fee (effective gas price − base fee) that also
    pays the block's fee recipient directly (successful value call from its sender or the contract it called)."""
    return _q(f"""WITH p AS (SELECT t.hash, t.from_address f, t.to_address t_, b.miner,
            row_number() OVER (PARTITION BY t.block_number ORDER BY t.receipt_effective_gas_price - b.base_fee_per_gas DESC, t.transaction_index) rk
            FROM read_parquet('{TXS}') t JOIN read_parquet('{BLOCKS}') b ON b.number=t.block_number),
        top AS (SELECT * FROM p WHERE rk=1)
      SELECT top.hash, CAST(sum(tr.value) AS VARCHAR) FROM top JOIN read_parquet('{TRACES}') tr ON tr.transaction_hash=top.hash
      WHERE tr.trace_type='call' AND tr.call_type='call' AND tr.status=1 AND tr.value>0 AND lower(tr.to_address)=lower(top.miner)
        AND lower(tr.from_address) IN (lower(top.f), lower(coalesce(top.t_, '')))
      GROUP BY 1 ORDER BY 1""")


_CLAIM_FIELDS = {"reciprocal", "victim_third_party", "worse_at_tau", "same_sender", "cycle_closed", "pools", "gain_over_gas",
                 "liquidation_event", "flow_closed", "roles_separate"}


def _ordering_judge(ev):
    """Section 8: priority-fee rank, direct miner payment and prior activity are circumstantial ordering evidence; they
    neither choose a claim type nor raise a grade. With no claim-specific condition established no supported or
    contradicted row of the three tables is met, and the claim falls to their residual indeterminate/contested row."""
    if _CLAIM_FIELDS & set(ev): raise ValueError("claim-specific evidence present: apply that claim's table")
    return "indeterminate", "contested"


def _check_t3_20():
    inst = cache("ordering_only", _ordering_only)
    return dict(diagnostics={"top_priority_direct_payment_transactions": len(inst),
                             "direct_payment_wei": sum(int(v.split(".")[0]) for h, v in inst)},
                **_verdict(_premise_verdict([_ordering_judge(dict(priority_fee_rank=1, direct_payment_wei=int(v.split(".")[0]))) for h, v in inst], "T3-20")))


SPEC["T3-03"] = _check_t3_03
SPEC["T3-06"] = _check_t3_06
SPEC["T3-07"] = _check_t3_07
SPEC["T3-08"] = _check_t3_08
SPEC["T3-10"] = _check_t3_10
SPEC["T3-12"] = _check_t3_12
SPEC["T3-13"] = _check_t3_13
SPEC["T3-16"] = _check_t3_16
SPEC["T3-17"] = _check_t3_17
SPEC["T3-18"] = _check_t3_18
SPEC["T3-19"] = _check_t3_19
SPEC["T3-20"] = _check_t3_20
