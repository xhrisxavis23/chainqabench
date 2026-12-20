# -*- coding: utf-8 -*-
"""T1 net holding change — 40 items, recomputed independently of the answer-generation code.

Approach, deliberately different from the generation path:
  - transfer-table sums are recomputed as python integer loops (no SQL HUGEINT, which overflows int128);
  - Transfer / WETH Deposit·Withdrawal / ERC-6909 claim logs are decoded directly from topics and data slices;
  - WETH wrap amounts are read by slicing the data string (not words()/u256());
  - SQL semi-joins are replaced by python set intersections;
  - absolute balance anchors are read from archive nodes (lib.archive_rpc);
  - privilege-capability selectors are rescanned from the end-of-window contract code in accounts.jsonl.gz;
  - verdicts (claim_verdict · label_status · reason_code) are derived by an ordered rule table evaluated
    lazily over the recomputed signals.
Claim values, archive permission and claim wording are inputs given by the item text and are kept as case constants.
"""
import collections as C
import gzip
import json

from lib.common import *
from lib.common import word as _w
from lib import archive_rpc as _rpc
from lib.config import ACCOUNTS

A1 = "0x1ab4973a48dc892cd9971ece8e01dcc7688f8f23"; WH = "0xba47cbfdd61029833841fcaa2ec2591ddfa87e51"
SET = ["0x90ccf9fd06e07593ce037cc9f76679e5e9cccbd7", "0xd4c0b9d9781af0148aca7a825fc4f66cea361b3f"]
DEAD = "0x000000000000000000000000000000000000dead"
SPEC = {}


# ═════════════════════════════════════════════════════════════════════════
#  Transfer-table recomputation (items T1-01 … T1-20)
# ═════════════════════════════════════════════════════════════════════════
def py_flow(token, addrs, b0, b1):
    """Inflow / outflow / internal volume of an address set over the transfer table, as a python integer loop."""
    U = {a.lower() for a in addrs}; i = o = intl = n = 0
    for r in rows(f"""SELECT from_address f, to_address t, value v FROM read_parquet('{XFERS}')
                      WHERE token_address='{token}' AND block_number BETWEEN {b0} AND {b1}"""):
        fi, ti = r["f"] in U, r["t"] in U
        if not (fi or ti): continue
        v = int(r["v"])
        if ti and not fi: i += v
        elif fi and not ti: o += v
        else: intl += v; n += 1
    return dict(I=i, O=o, D=i - o, internal=intl, n_internal=n)


_VZERO = "0x0000000000000000000000000000000000000000"
_V4PM = "0x000000000004444c5dc75cb358380d2e3de08a90"


def _vi_weth_wrap(addrs, b0, b1):
    U = {"0x" + "0" * 24 + a.lower()[2:] for a in addrs}; out = {}
    for k, sig in (("deposit", "Deposit(address,uint256)"), ("withdrawal", "Withdrawal(address,uint256)")):
        tot = 0
        for r in rows(f"""SELECT topics[2] t2, data d FROM read_parquet('{LOGS}')
            WHERE address='{WETH}' AND topics[1]='{topic0(sig)}' AND block_number BETWEEN {b0} AND {b1}"""):
            if r["t2"] in U: tot += _w(r["d"], 0)
        out[k] = tot
    return out


def _vi_supply_change(token):
    m = b = nm = nb = 0
    for r in rows(f"""SELECT from_address f, to_address t, value v FROM read_parquet('{XFERS}')
        WHERE token_address='{token.lower()}' AND (from_address='{_VZERO}' OR to_address='{_VZERO}')"""):
        v = int(r["v"])
        if r["f"] == _VZERO: m += v; nm += 1
        if r["t"] == _VZERO: b += v; nb += 1
    return dict(minted=m, burned=b, net=m - b, n_mint=nm, n_burn=nb)


def _vi_univ4_flash():
    sig = "Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)"
    t = topic0(sig)
    swaps = int(one(f"SELECT count(*) n FROM read_parquet('{LOGS}') WHERE address='{_V4PM}' AND topics[1]='{t}'")["n"])
    v4 = {r["h"] for r in rows(f"SELECT DISTINCT transaction_hash h FROM read_parquet('{LOGS}') WHERE address='{_V4PM}' AND topics[1]='{t}'")}
    has = {r["h"] for r in rows(f"SELECT DISTINCT transaction_hash h FROM read_parquet('{XFERS}')")}
    z = len(v4 - has)
    return dict(pool_manager=_V4PM, v4_swap_logs=swaps, v4_tx=len(v4),
                zero_transfer_tx=z, pct=round(100.0 * z / len(v4), 2) if v4 else None)


def _vi_priv_tokens():
    """Privilege events emitted by tokens that appear in the transfer table (python set intersection)."""
    toks = {r["a"] for r in rows(f"SELECT DISTINCT token_address a FROM read_parquet('{XFERS}')")}
    allt = [topic0(s) for g in PRIV.values() for s in g]
    inl = ",".join(f"'{t}'" for t in allt)
    ev = 0; hit = set(); first = None
    ptop = {topic0(s) for s in PRIV["paused"]}
    for r in rows(f"""SELECT address a, block_number b, log_index li, transaction_hash tx, topics[1] t
                      FROM read_parquet('{LOGS}') WHERE topics[1] IN ({inl})"""):
        if r["a"] not in toks: continue
        ev += 1; hit.add(r["a"])
        if r["t"] in ptop:
            k = (int(r["b"]), int(r["li"]))
            if first is None or k < first[0]: first = (k, r)
    nt = {}
    if first:
        a = first[1]["a"]
        nt = dict(token=a, block=int(first[1]["b"]), log_index=int(first[1]["li"]), tx=first[1]["tx"],
                  n_transfers=int(one(f"SELECT count(*) n FROM read_parquet('{XFERS}') WHERE token_address='{a}'")["n"]))
    return dict(events=ev, tokens=len(hit), token_set=hit, paused_first=nt)


_CAPSEL = ["0x40c10f19", "0x9dc29fac", "0x42966c68", "0x8456cb59", "0x3f4ba83a", "0x3659cfe6", "0x4f1ef286", "0xf2fde38b"]


def _vi_priv_capability():
    """Static capability: selector lists of W26-deployed ERC-20 contracts, intersected as python sets."""
    S = set(_CAPSEL); n = c = 0
    for r in rows(f"SELECT function_sighashes fs FROM read_parquet('{CONTRACTS}') WHERE is_erc20"):
        n += 1
        if S & set(r["fs"] or []): c += 1
    return dict(w26_deployed_erc20=n, with_capability=c, without=n - c,
                pct=round(100.0 * c / n, 1), pct_without=round(100.0 * (n - c) / n, 1))


def _priv_sets():
    tok = set()
    for sigs in PRIV.values():
        for sg in sigs:
            tok |= {r["a"] for r in rows(f"SELECT DISTINCT address a FROM read_parquet('{LOGS}') WHERE topics[1]='{topic0(sg)}'")}
    cap = {r["a"] for r in rows(f"""SELECT address a FROM read_parquet('{CONTRACTS}') WHERE is_erc20
         AND list_has_any(function_sighashes, [{','.join(f"'{x}'" for x in CAP_SEL)}])""")}
    return tok, cap


SPEC["T1-01"] = lambda: {k: v for k, v in cache("f1", lambda: py_flow(USDC, [A1], 25369414, 25369513)).items()
                         if k in ("I", "O", "D")}
SPEC["T1-02"] = lambda: cache("f2", lambda: py_flow(USDC, SET, 25369414, 25369913))
SPEC["T1-03"] = lambda: (lambda f, w: dict(D=f["D"], dep=w["deposit"], wd=w["withdrawal"], tot=f["D"] + w["deposit"] - w["withdrawal"]))(
    py_flow(WETH, [WH], 25369414, 25369414), _vi_weth_wrap([WH], 25369414, 25369414))
SPEC["T1-04"] = lambda: _vi_supply_change(USDC)
SPEC["T1-13"] = lambda: {k: cache("univ4_flash", _vi_univ4_flash)[k] for k in ("v4_swap_logs", "v4_tx", "zero_transfer_tx", "pct")}
SPEC["T1-14"] = lambda: dict(
    t=int(one(f"SELECT count(*) n FROM read_parquet('{XFERS}')")["n"]),
    d=int(one(f"SELECT count(DISTINCT token_address) n FROM read_parquet('{XFERS}')")["n"]),
    e20=int(one(f"SELECT count(*) n FROM read_parquet('{CONTRACTS}') WHERE is_erc20")["n"]),
    e721=int(one(f"SELECT count(*) n FROM read_parquet('{CONTRACTS}') WHERE is_erc721")["n"]))

TRSIG = "Transfer(address,address,uint256)"


def _tr_std():
    """Transfer-topic0 logs counted by number of topics, in python."""
    cnt = C.Counter()
    for r in rows(f"""SELECT len(topics) k FROM read_parquet('{LOGS}')
                      WHERE topics[1]='{topic0(TRSIG)}'"""):
        cnt[int(r["k"])] += 1
    return dict(log_rows=sum(cnt.values()), erc20=cnt[3], erc721=cnt[4], nonstd=cnt[1],
                table_rows=int(one(f"SELECT count(*) n FROM read_parquet('{XFERS}')")["n"]))


SPEC["T1-05"] = lambda: cache("trstd", _tr_std)
SPEC["T1-07"] = lambda: (lambda r, a: dict(
    n=int(r["n"]), total=int(r["v"]), addrs=int(r["ad"]), all_n=int(a["n"]), all_t=int(a["t"])))(
    one(f"""SELECT count(*) n, COALESCE(SUM(CAST(value AS HUGEINT)),0) v,
        count(DISTINCT from_address) ad FROM read_parquet('{XFERS}')
        WHERE token_address='{USDC}' AND from_address=to_address"""),
    one(f"""SELECT count(*) n, count(DISTINCT token_address) t FROM read_parquet('{XFERS}')
        WHERE from_address=to_address"""))

SPEC["T1-15"] = lambda: dict(
    **{f"m{i}": int(r["n"]) for i, r in enumerate(rows(
        f"""SELECT token_address t, count(*) n FROM read_parquet('{XFERS}')
            WHERE from_address='{ZERO}' GROUP BY 1 ORDER BY n DESC LIMIT 3"""))},
    tot=int(one(f"SELECT count(*) n FROM read_parquet('{XFERS}') WHERE from_address='{ZERO}'")["n"]),
    ov=int(one(f"SELECT count(*) n FROM read_parquet('{XFERS}') WHERE TRY_CAST(value AS HUGEINT) IS NULL")["n"]))


def _ledger_identity():
    """Per-address net change accumulated as python integers; sum over non-zero addresses and minted − burned."""
    net = C.defaultdict(int); mint = burn = 0
    for r in rows(f"""SELECT from_address f, to_address t, value v FROM read_parquet('{XFERS}')
                      WHERE token_address='{USDC}'"""):
        v = int(r["v"]); net[r["t"]] += v; net[r["f"]] -= v
        if r["f"] == ZERO: mint += v
        if r["t"] == ZERO: burn += v
    nz = sum(x for a, x in net.items() if a != ZERO)
    return dict(nz=nz, z=net[ZERO], addrs=len(net) - (1 if ZERO in net else 0), allad=len(net),
                minted=mint, burned=burn, change=mint - burn)


SPEC["T1-17"] = lambda: cache("ledid", _ledger_identity)
SPEC["T1-18"] = lambda: (lambda r: dict(f=int(r["f"]), t=int(r["t"])))(one(
    f"""SELECT count(DISTINCT from_address) f, count(DISTINCT to_address) t FROM read_parquet('{XFERS}')
        WHERE token_address='{USDC}' AND (from_address='{A1}' OR to_address='{A1}')"""))


# ── Absolute balance anchors (archive eth_call; None when no endpoint answers) ──
def _bal_indep(token, holder, block):
    v = _rpc.eth_call(token.lower(), _rpc.BALANCEOF + "0" * 24 + holder.lower()[2:], block)
    return int(v, 16) if v else None


def _anchor_indep(token, holders, b0, b1):
    pre = post = 0
    for h in holders:
        x = _bal_indep(token, h, b0 - 1); y = _bal_indep(token, h, b1)
        if x is None or y is None: return None
        pre += x; post += y
    return post - pre


SPEC["T1-19"] = lambda: dict(
    balance_at_block=_bal_indep("0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
                                "0x1ab4973a48dc892cd9971ece8e01dcc7688f8f23", 25369413),
    delta_outside_window=(lambda a, b: None if None in (a, b) else a - b)(
        _bal_indep("0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48", "0x1ab4973a48dc892cd9971ece8e01dcc7688f8f23", 25369413),
        _bal_indep("0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48", "0x1ab4973a48dc892cd9971ece8e01dcc7688f8f23", 24999999)),
    min_block=int(one(f"SELECT min(block_number) n FROM read_parquet('{XFERS}')")["n"]),
    rows_before=int(one(f"SELECT count(*) n FROM read_parquet('{XFERS}') WHERE block_number<25369414")["n"]),
    rows_in_w26=int(one(f"""SELECT count(*) n FROM read_parquet('{XFERS}') WHERE
        token_address='0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48'
        AND '0x1ab4973a48dc892cd9971ece8e01dcc7688f8f23' IN (lower(from_address), lower(to_address))""")["n"]))

SPEC["T1-06"] = lambda: {f"{p_}{i}": v for i, r in enumerate(rows(
    f"""WITH i AS (SELECT to_address a, SUM(TRY_CAST(value AS HUGEINT)) v FROM read_parquet('{XFERS}')
                   WHERE token_address='{USDC}' GROUP BY 1),
             o AS (SELECT from_address a, SUM(TRY_CAST(value AS HUGEINT)) v FROM read_parquet('{XFERS}')
                   WHERE token_address='{USDC}' GROUP BY 1)
        SELECT COALESCE(i.v,0) i, COALESCE(o.v,0) o FROM i FULL JOIN o ON i.a=o.a
        ORDER BY (COALESCE(i.v,0)-COALESCE(o.v,0)) DESC LIMIT 5"""))
    for p_, v in (("in", int(r["i"])), ("out", int(r["o"])), ("net", int(r["i"]) - int(r["o"])))}

SPEC["T1-16"] = lambda: (lambda i, o, z: dict(
    to_dead=int(i["n"]), tokens=int(i["t"]), senders=int(i["f"]),
    from_dead=int(o["n"]), from_tokens=int(o["t"]), to_zero=int(z["n"])))(
    one(f"""SELECT count(*) n, count(DISTINCT token_address) t, count(DISTINCT from_address) f
        FROM read_parquet('{XFERS}') WHERE to_address='{DEAD}'"""),
    one(f"""SELECT count(*) n, count(DISTINCT token_address) t FROM read_parquet('{XFERS}')
        WHERE from_address='{DEAD}'"""),
    one(f"SELECT count(*) n FROM read_parquet('{XFERS}') WHERE to_address='{ZERO}'"))

SPEC["T1-20"] = lambda: (lambda r: dict(addresses=int(r["tot"]), positive=int(r["pos"]),
    negative=int(r["neg"]), zero=int(r["zero"])))(one(f"""
  WITH i AS (SELECT to_address a, SUM(TRY_CAST(value AS HUGEINT)) v FROM read_parquet('{XFERS}')
             WHERE token_address='{USDC}' GROUP BY 1),
       o AS (SELECT from_address a, SUM(TRY_CAST(value AS HUGEINT)) v FROM read_parquet('{XFERS}')
             WHERE token_address='{USDC}' GROUP BY 1),
       d AS (SELECT COALESCE(i.a,o.a) a, COALESCE(i.v,0)-COALESCE(o.v,0) n FROM i FULL JOIN o ON i.a=o.a)
  SELECT count(*) tot, count(*) FILTER (WHERE n>0) pos, count(*) FILTER (WHERE n<0) neg,
         count(*) FILTER (WHERE n=0) zero FROM d"""))

SPEC["T1-10"] = lambda: (lambda pv: dict(
    events=cache("pe2", _vi_priv_tokens)["events"],
    tokens=cache("pe2", _vi_priv_tokens)["tokens"],
    all_tokens=int(one(f"SELECT count(DISTINCT token_address) n FROM read_parquet('{XFERS}')")["n"])))(
    cache("pv", _priv_sets))
SPEC["T1-11"] = lambda: (lambda pc, pv: dict(
    deployed=pc["w26_deployed_erc20"], cap=pc["with_capability"], pct=pc["pct"],
    fg=len({r["a"] for r in rows(f"SELECT address a FROM read_parquet('{CONTRACTS}') WHERE is_erc20")}
           - pv[1] - pv[0])))(cache("pc", _vi_priv_capability), cache("pv", _priv_sets))
SPEC["T1-12"] = lambda: (lambda e: dict(block=e["block"], log_index=e["log_index"], n=e["n_transfers"]))(
    cache("pe2", _vi_priv_tokens)["paused_first"])

SHARES_SIG = "TransferShares(address,address,uint256)"
SPEC["T1-08"] = lambda: dict(
    a0=_anchor_indep(USDC, [A1], 25369414, 25369513),
    a1=_anchor_indep(WETH, [WH], 25369414, 25369414),
    a2=_anchor_indep(USDT, [A1], 25369414, 25419597),
    a3=_anchor_indep(STETH, [A1], 25369414, 25419597),
    d0=py_flow(USDC, [A1], 25369414, 25369513)["D"],
    d1=py_flow(WETH, [WH], 25369414, 25369414)["D"],
    d2=py_flow(USDT, [A1], 25369414, 25419597)["D"],
    d3=py_flow(STETH, [A1], 25369414, 25419597)["D"],
    **{f"sh_{nm}": int(one(f"""SELECT count(*) n FROM read_parquet('{LOGS}')
        WHERE address='{tk}' AND topics[1]='{topic0(SHARES_SIG)}'""")["n"])
       for nm, tk in (("usdc", USDC), ("weth", WETH), ("usdt", USDT), ("steth", STETH))},
    n_shares=int(one(f"""SELECT count(DISTINCT address) n FROM read_parquet('{LOGS}')
        WHERE topics[1]='{topic0(SHARES_SIG)}'""")["n"]))
SPEC["T1-09"] = lambda: dict(
    t=int(one(f"""SELECT count(*) n FROM read_parquet('{LOGS}') WHERE address='{STETH}'
        AND topics[1]='{topic0("Transfer(address,address,uint256)")}'""")["n"]),
    s=int(one(f"""SELECT count(*) n FROM read_parquet('{LOGS}') WHERE address='{STETH}'
        AND topics[1]='{topic0(SHARES_SIG)}'""")["n"]),
    n_shares=int(one(f"""SELECT count(DISTINCT address) n FROM read_parquet('{LOGS}')
        WHERE topics[1]='{topic0(SHARES_SIG)}'""")["n"]))


# ═════════════════════════════════════════════════════════════════════════
#  Log-decoded holdings and claim adjudication (items T1-21 … T1-40)
# ═════════════════════════════════════════════════════════════════════════
W0, W1 = 25369414, 25419597
PM = "0x000000000004444c5dc75cb358380d2e3de08a90"
MAME = "0x38c8e615bb97cb1dcd7c19473d8bc9a65638bccb"; U_MAME = "0x82806d281d0d571ced6057a58b80837c07548726"
NFT = "0x5f7e4b155cfb4ef1614ae696c537a48f544a49eb"; U_NFT = "0x208f305fe8574dbac942d29485a3aceb175b0380"
U_WETH = "0x007e868e35b924b7054d2d034e2709e8842233e7"; U_ST = "0xf8191d98ae98d2f7abdfb63a9b0b812b93c873aa"
MATICX = "0xf03a7eb46d01d9ecaa104558c732cf82f6b6b645"; U_MX = "0x40ec5b33f54e0e8a33a975908c5ba1c14e5bbbdf"
HETH = "0x5bbe36152d3cd3eb7183a82470b39b29eedf068b"; U_HE = "0xc9c9f737fdb9e5596b6db67619e01076d25a8d64"
U_V4 = "0x068f3dd75f3537bc5b396bc0ead71b832c0c2acc"
U_V4W = "0x59a82241ce490fb77370e3f614de04aa188e13d2"; U_V4E = "0x00000000563b70d704f4c6675a5f6ac989fbae13"   # case addresses of T1-26 · T1-31
DAI = "0x6b175474e89094c44da98b954eedeac495271d0f"; U_DAI = "0x1a764d40c9e0903af54e5baee1e78481272ee2fb"
NMR = "0x1776e1f26f98b1a5df9cd347953a26dd3cb46671"; U_SET = "0x0b2ca10711f14573021e97c4f8bb1f2ebd3b2b07"
T_TR = topic0("Transfer(address,address,uint256)"); T_DEP = topic0("Deposit(address,uint256)"); T_WD = topic0("Withdrawal(address,uint256)")
T_6909 = topic0("Transfer(address,address,address,uint256,uint256)")
T_SHARES = topic0("TransferShares(address,address,uint256)")
PRIV_KIND = {topic0(s): k for k, sigs in PRIV.items() for s in sigs}
pad = lambda a: "0x" + "0" * 24 + a[2:]
adr = lambda t: "0x" + t[-40:]
Z64 = "0x" + "0" * 64

# Signals are gathered once for the tokens and address sets the items point at.
TOKENS = [USDC, MAME, WETH, USDT, STETH, MATICX, HETH, DAI, NMR, NFT]
CASE_U = sorted({*SET, U_MAME, U_WETH, U_ST, U_MX, U_HE, U_V4, U_V4W, U_V4E, U_DAI, DEAD, A1})
_inl = lambda xs: ",".join(f"'{x}'" for x in xs)


# ── Direct log decoding ──────────────────────────────────────────────────
def _logs(token, U, b0, b1):
    """Transfer (3 topics) and WETH Deposit/Withdrawal logs of `token` that involve U — read once, memoised."""
    k = (token, tuple(sorted(U)), b0, b1)
    def f():
        P = ",".join(f"'{pad(a)}'" for a in U)
        return rows(f"""SELECT block_number b, log_index li, topics tp, data d FROM read_parquet('{LOGS}')
                        WHERE address='{token}' AND block_number BETWEEN {b0} AND {b1}
                          AND ((topics[1]='{T_TR}' AND len(topics)=3 AND (topics[2] IN ({P}) OR topics[3] IN ({P})))
                            OR (topics[1] IN ('{T_DEP}','{T_WD}') AND topics[2] IN ({P})))""")
    return cache(("logs",) + k, f)


def _claims(cur, U, b0, b1):
    """PoolManager ERC-6909 Transfer logs with topics[4] (id) = cur and U on either side — read once, memoised."""
    k = ("claims", cur, tuple(sorted(U)), b0, b1)
    def f():
        P = ",".join(f"'{pad(a)}'" for a in U)
        return rows(f"""SELECT block_number b, topics tp, data d FROM read_parquet('{LOGS}')
                        WHERE address='{PM}' AND topics[1]='{T_6909}' AND topics[4]='{pad(cur)}'
                          AND block_number BETWEEN {b0} AND {b1} AND (topics[2] IN ({P}) OR topics[3] IN ({P}))""")
    return cache(k, f)


def cflow(cur, U, b0, b1):
    """Net ERC-6909 claim flow — the second data word (amount) by direction; internal when both sides are in U."""
    S = {a.lower() for a in U}; net = 0
    for r in _claims(cur, sorted(S), b0, b1):
        fr, to, v = adr(r["tp"][1]), adr(r["tp"][2]), _w(r["d"], 1)
        net += v * ((to in S) - (fr in S))
    return net


def lflow(token, U, b0, b1):
    """Holding flow from decoded logs: inflow, outflow, internal, Transfer net, WETH-adjusted net and claim net (C)."""
    S = {a.lower() for a in U}; i = o = x = dep = wd = n = 0
    for r in _logs(token, sorted(S), b0, b1):
        t0 = r["tp"][0]
        if t0 == T_TR:
            fr, to, v = adr(r["tp"][1]), adr(r["tp"][2]), int(r["d"][2:66] or "0", 16)
            n += 1
            if to in S and fr not in S: i += v
            elif fr in S and to not in S: o += v
            else: x += v
        elif token == WETH and t0 == T_DEP: dep += _w(r["d"], 0)
        elif token == WETH and t0 == T_WD:  wd += _w(r["d"], 0)
    c = cflow(token, sorted(S), b0, b1)
    return dict(I=i, O=o, X=x, T=i - o, E=i - o + dep - wd, C=c, D=i - o + dep - wd + c, dep=dep, wd=wd, n=n)


# ── Archive balances ─────────────────────────────────────────────────────
def bal(token, holder, block):
    def f():
        v = _rpc.eth_call(token, _rpc.BALANCEOF + "0" * 24 + holder[2:], block)
        if v is None: raise RuntimeError(f"no archive response {token} {holder} {block}")
        return int(v, 16) if len(v) > 2 else 0        # balanceOf on an address without code returns empty -> 0
    return cache(("bal", token, holder, block), f)


def cbal(cur, holder, block):
    """PoolManager.balanceOf(owner, id) — selector 0x00fdd58e."""
    def f():
        v = _rpc.eth_call(PM, "0x00fdd58e" + "0" * 24 + holder[2:] + "0" * 24 + cur[2:], block)
        if v is None: raise RuntimeError(f"no archive response claim {cur} {holder} {block}")
        return int(v, 16)
    return cache(("cbal", cur, holder, block), f)


def anc(token, holder, b0, b1):
    """Holding anchor = token balance + ERC-6909 claim balance."""
    e0, e1, c0, c1 = bal(token, holder, b0 - 1), bal(token, holder, b1), cbal(token, holder, b0 - 1), cbal(token, holder, b1)
    return dict(before=e0 + c0, after=e1 + c1, bdelta=e1 + c1 - e0 - c0)


def cparts(token, holder, b0, b1):
    """Parts of the anchor used by UniV4 items: token-balance change and claim balances at the boundaries."""
    return dict(edelta=bal(token, holder, b1) - bal(token, holder, b0 - 1), cbefore=cbal(token, holder, b0 - 1), cafter=cbal(token, holder, b1))


# ── Contract code at the end of the window (accounts.jsonl.gz) ───────────
CAPS = set(CAP_SEL)


def _codes():
    want = set(TOKENS); out = {}
    for line in gzip.open(ACCOUNTS, "rt"):
        j = line.find('"address": "')
        a = line[j + 12:j + 54].lower()
        if a in want:
            out[a] = json.loads(line)["end"].get("code")
            if len(out) == len(want): break
    return out


def cap_selectors(token):
    code = cache("codes", _codes).get(token)
    if not code or code == "0x": return None
    b = bytes.fromhex(code[2:]); i = 0; s = set()
    while i < len(b):                       # skip PUSH payloads using the opcode range
        op = b[i]; w = op - 0x5f if 0x60 <= op <= 0x7f else 0
        if w == 4: s.add("0x" + b[i + 1:i + 5].hex())
        i += 1 + w
    return s & CAPS


def ncap(token):
    return len(cap_selectors(token))


# ── Verdict signals gathered once from raw data ──────────────────────────
def _priv_logs():
    """Paused · Unpaused · Upgraded · OwnershipTransferred emitted by the target tokens (kind split in python)."""
    out = C.defaultdict(list)
    for r in rows(f"""SELECT address a, block_number b, topics tp FROM read_parquet('{LOGS}')
                      WHERE address IN ({_inl(TOKENS)}) AND topics[1] IN ({_inl(PRIV_KIND)})"""):
        out[r["a"]].append(dict(b=int(r["b"]), kind=PRIV_KIND[r["tp"][0]], tp=r["tp"]))
    return out


def _shares():
    return {r["a"] for r in rows(f"""SELECT DISTINCT address a FROM read_parquet('{LOGS}')
                                    WHERE address IN ({_inl(TOKENS)}) AND topics[1]='{T_SHARES}'""")}


def _pm_traces():
    return rows(f"""SELECT from_address f, block_number b, trace_type ty, status st FROM read_parquet('{TRACES}')
                    WHERE to_address='{PM}' AND from_address IN ({_inl(CASE_U)})""")


def _pm_6909():
    P = _inl(pad(a) for a in CASE_U)
    return rows(f"""SELECT block_number b, topics tp FROM read_parquet('{LOGS}') WHERE address='{PM}'
                    AND topics[1]='{T_6909}' AND (topics[2] IN ({P}) OR topics[3] IN ({P}))""")


def _created():
    return {r["a"] for r in rows(f"""SELECT DISTINCT to_address a FROM read_parquet('{TRACES}')
                                    WHERE trace_type='create' AND status=1 AND to_address IN ({_inl(TOKENS)})""")}


def signals(token, U, b0, b1, archive):
    """Hold signals of the verdict order (step 2). Booleans only."""
    S = set(U); P = {pad(a) for a in U}
    ev = [e for e in cache("priv", _priv_logs).get(token, []) if b0 <= e["b"] <= b1]
    v4 = any(r["f"] in S and b0 <= int(r["b"]) <= b1 and r["ty"] == "call" and int(r["st"]) == 1 for r in cache("pmtr", _pm_traces)) \
         or any(b0 <= int(r["b"]) <= b1 and (r["tp"][1] in P or r["tp"][2] in P) for r in cache("pm6909", _pm_6909))
    def held(block):
        if archive: return sum(bal(token, a, block) for a in U) > 0
        led = lflow(token, U, b0, block)["D"]
        return led > 0 or any(int(r["b"]) > block for r in _logs(token, sorted(S), b0, b1))
    frozen = any(held(e["b"]) for e in ev if e["kind"] in ("paused", "unpaused"))
    mb = any(r["tp"][0] == T_TR and ((r["tp"][1] == Z64 and adr(r["tp"][2]) in S) or (r["tp"][2] == Z64 and adr(r["tp"][1]) in S))
             for r in _logs(token, sorted(S), b0, b1))
    upgrade = any(e["kind"] == "upgraded" for e in ev)
    owner = any(e["kind"] == "owner" and ({adr(t) for t in e["tp"][1:3]} & S) for e in ev)
    return dict(v4=v4, frozen=frozen, mintburn=mb, upgrade=upgrade, owner=owner, shares=token in cache("shares", _shares))


def capability(token, archive):
    """Privilege capability: true when a privilege event was exercised in W26; otherwise read the code when it is
    readable (token deployed in W26, or archive access allowed)."""
    if token == ZERO: return "false"                 # address without code — the empty code was obtained
    if cache("priv", _priv_logs).get(token): return "true"
    if token in cache("created", _created) or archive:
        s = cap_selectors(token)
        if s is None: return "unknown"
        return "true" if s else "false"
    return "unknown"


def judge(token, U, window, claim, archive, *, asset_erc20=True, set_fixed=True, cause="amount"):
    """Verdict order as a rule table — conditions are evaluated lazily from the top; the first true row decides."""
    b0, b1 = window
    sig = lambda: cache(("sig", token, tuple(U), b0, b1, archive), lambda: signals(token, U, b0, b1, archive))
    flow = lambda: lflow(token, U, b0, b1)["D"]
    bd = lambda: sum(anc(token, a, b0, b1)["bdelta"] for a in U)
    cap = lambda: capability(token, archive)
    table = [
        # (1) out of scope
        (lambda: b0 < W0 or b1 > W1,                       "out_of_scope",  "out_of_scope", "window_outside_w26"),
        (lambda: not asset_erc20,                          "out_of_scope",  "out_of_scope", "unsupported_asset"),
        # (2) holds the anchor cannot resolve
        (lambda: not set_fixed,                            "indeterminate", "contested",    "address_set_not_fixed"),
        (lambda: sig()["frozen"],                          "indeterminate", "contested",    "position_frozen"),
        (lambda: sig()["mintburn"] and cause != "amount",  "indeterminate", "contested",    "mint_burn_on_u"),
        (lambda: sig()["upgrade"],                         "indeterminate", "contested",    "proxy_upgrade_in_window"),
        (lambda: sig()["owner"],                           "indeterminate", "contested",    "owner_change_on_u"),
        (lambda: sig()["shares"] and not archive,          "indeterminate", "contested",    "nonstandard_no_anchor"),
        # (3) compare the claimed value
        (lambda: archive and claim != bd(),                "contradicted",  "anchor_gold",  "claim_vs_anchor"),
        (lambda: not archive and claim != flow(),          "contradicted",  "contested",    "claim_vs_ledger_only"),
        # (4) grade of a supported claim
        (lambda: cap() == "true",                          "supported",     "silver",       "capability_detected"),
        (lambda: cap() == "unknown",                       "supported",     "silver",       "capability_unknown"),
        (lambda: sig()["shares"],                          "supported",     "silver",       "nonstandard_cap"),
        (lambda: archive and bd() != flow(),               "supported",     "silver",       "balance_not_ledger"),
        (lambda: archive,                                  "supported",     "anchor_gold",  "anchor_match"),
        (lambda: True,                                     "supported",     "flow_gold",    "ledger_only"),
    ]
    for cond, v, l, rc in table:
        if cond(): return dict(claim_verdict=v, label_status=l, reason_code=rc)


# ── Claim inputs given by the item text (address set · token · window · claimed value · archive allowed) ──
CLAIM = {
 "T1-22": (USDC,   SET,      (25369414, 25369913),  300673323,                        False),
 "T1-24": (NFT,    [U_NFT],  (25369928, 25402705), -21658,                           False),  # ERC-721 — step (1) by asset kind
 "T1-25": (MAME,   [U_MAME], (25393706, 25418154), -30719563536725148451191298,       True),
 "T1-27": (WETH,   [U_WETH], (25397822, 25397838), -513495771016747000,               True),
 "T1-28": (USDT,   [A1],     (W0, W1),             -1142983536189,                    True),
 "T1-29": (STETH,  [U_ST],   (25372886, 25373112),  85697300000000000000,             True),
 "T1-30": (MATICX, [U_MX],   (W0, 25407436),       -9600813674737006385623151,        False),
 "T1-32": (HETH,   [U_HE],   (W0, W1),              16781276239196536356,             True),
 "T1-26": (WETH,   [U_V4W],  (W0, W1),              950228498787815422,               True),   # UniV4: holding = claim
 "T1-31": (ZERO,   [U_V4E],  (W0, W1),              52849354199887935491,             True),   # UniV4: native-ETH claim
 "T1-33": (USDC,   [U_V4],   (W0, W1),              14747294455,                      True),
 "T1-34": (USDC,   [SET[0]], (25369414, 25369913),  300673323,                        True),
 "T1-35": (DAI,    [U_DAI],  (25378776, 25380008),  15000274040216711530507,          True),
 "T1-36": (NMR,    [DEAD],   (W0, W1),              385719095957108297249,            True),
 "T1-37": (MAME,   [U_MAME], (25393706, 25418154),  30719563536725148451191298,       False),
 "T1-39": (USDC,   [A1],     (25369000, 25370000), -413045415953,                     True),   # window straddles the W26 start
 "T1-40": (WETH,   [U_WETH], (25397822, 25397835), -513495771016747000,               True),
}


def behavior(token):
    """token_behavior — not_erc20 for the native currency 0x0 or 4-topic Transfers, nonstandard for TransferShares,
    weth for the WETH contract (0xc02a…) only, standard_erc20 otherwise."""
    if token == ZERO: return "not_erc20"
    if cache(("t4", token), lambda: int(one(f"""SELECT count(*) n FROM read_parquet('{LOGS}') WHERE address='{token}'
                 AND topics[1]='{T_TR}' AND len(topics)=4""")["n"])): return "not_erc20"
    if token in cache("shares", _shares): return "nonstandard"
    return "weth" if token == WETH else "standard_erc20"


def capq(qid):
    t, U, w, cl, ar = CLAIM[qid]
    return capability(t, ar)


def cause(token, U, b0, b1):
    """change_cause — whether any 3-topic Transfer mints to U (0x0 -> U) or burns from U (U -> 0x0)."""
    S = {a.lower() for a in U}; m = b = False
    for r in _logs(token, sorted(S), b0, b1):
        if r["tp"][0] != T_TR: continue
        if r["tp"][1] == Z64 and adr(r["tp"][2]) in S: m = True
        if r["tp"][2] == Z64 and adr(r["tp"][1]) in S: b = True
    return "mint_and_burn" if m and b else ("mint" if m else ("burn" if b else "transfer_only"))


def uni(qid):
    """Common auxiliary fields — token behaviour, change cause and capability over the in-W26 part of the window."""
    t, U, (b0, b1), cl, ar = CLAIM[qid]
    return dict(token_behavior=behavior(t), change_cause=cause(t, U, max(b0, W0), min(b1, W1)), privilege_capable=capability(t, ar))


def J(qid, **kw):
    t, U, w, cl, ar = CLAIM[qid]
    return judge(t, U, w, cl, ar, **kw)


def is_erc20(token):
    """Asset kind — 0x0 is the UniV4 native-ETH currency (no code); the other target tokens emit ERC-20 Transfers."""
    return token != ZERO


SPEC["T1-21"] = lambda: (lambda f: dict(I=f["I"], O=f["O"], D=f["D"]))(lflow(USDC, [A1], 25369414, 25369513))
SPEC["T1-22"] = lambda: (lambda f: dict(I=f["I"], O=f["O"], internal=f["X"], D=f["D"], rows=f["n"], **uni("T1-22"), **J("T1-22")))(
    lflow(USDC, SET, 25369414, 25369913))
SPEC["T1-23"] = lambda: (lambda f: dict(T=f["T"], dep=f["dep"], wd=f["wd"], D=f["D"], token_behavior=behavior(WETH)))(lflow(WETH, [WH], 25369414, 25369414))


def _check_t1_24():
    L = rows(f"""SELECT topics tp FROM read_parquet('{LOGS}') WHERE address='{NFT}' AND topics[1]='{T_TR}'
                 AND block_number BETWEEN 25369928 AND 25402705 AND (topics[2]='{pad(U_NFT)}' OR topics[3]='{pad(U_NFT)}')""")
    cnt = C.Counter(len(r["tp"]) for r in L)
    tin = sum(int(r["tp"][3], 16) for r in L if adr(r["tp"][2]) == U_NFT)
    tout = sum(int(r["tp"][3], 16) for r in L if adr(r["tp"][1]) == U_NFT)
    ni = sum(1 for r in L if adr(r["tp"][2]) == U_NFT); no = len(L) - ni
    # 4-topic Transfers (ERC-721) are not an amount asset -> verdict step (1) unsupported_asset
    v = judge(NFT, [U_NFT], (25369928, 25402705), tin - tout, False, asset_erc20=not (set(cnt) & {4}))
    return dict(n=len(L), topics=max(cnt), tin=tin, tout=tout, naive=tin - tout, n_in=ni, n_out=no,
                D=lflow(NFT, [U_NFT], 25369928, 25402705)["D"], **uni("T1-24"), **v)


SPEC["T1-24"] = _check_t1_24

SPEC["T1-25"] = lambda: (lambda f, a: dict(I=f["I"], O=f["O"], D=f["D"], **a, **uni("T1-25"), **J("T1-25")))(
    lflow(MAME, [U_MAME], 25393706, 25418154), anc(MAME, U_MAME, 25393706, 25418154))


def _check_t1_26():
    f = lflow(WETH, [U_V4W], W0, W1); a = anc(WETH, U_V4W, W0, W1)
    return dict(erc20_delta_raw=f["E"], erc6909_delta_raw=f["C"], D=f["D"], rows=f["n"], **a, **cparts(WETH, U_V4W, W0, W1), **uni("T1-26"), **J("T1-26"))


SPEC["T1-26"] = _check_t1_26

SPEC["T1-27"] = lambda: (lambda f, a: dict(T=f["T"], dep=f["dep"], wd=f["wd"], D=f["D"], cap=ncap(WETH), **a, **uni("T1-27"), **J("T1-27")))(
    lflow(WETH, [U_WETH], 25397822, 25397838), anc(WETH, U_WETH, 25397822, 25397838))
SPEC["T1-28"] = lambda: (lambda f, a: dict(I=f["I"], O=f["O"], D=f["D"], rows=f["n"], cap=ncap(USDT), **a, **uni("T1-28"), **J("T1-28")))(
    lflow(USDT, [A1], W0, W1), anc(USDT, A1, W0, W1))


def _check_t1_29():
    rb = one(f"""SELECT block_number b, log_index li FROM read_parquet('{LOGS}') WHERE address='{STETH}'
                 AND topics[1]='{topic0("TokenRebased(uint256,uint256,uint256,uint256,uint256,uint256,uint256)")}'
                 ORDER BY block_number, log_index LIMIT 1""")
    f = lflow(STETH, [U_ST], 25372886, 25373112); a = anc(STETH, U_ST, 25372886, 25373112)
    return dict(D=f["D"], gap=a["bdelta"] - f["D"], rb=int(rb["b"]), rbli=int(rb["li"]), **a, **uni("T1-29"), **J("T1-29"))


SPEC["T1-29"] = _check_t1_29


def _check_t1_30():
    up = rows(f"""SELECT block_number b, log_index li FROM read_parquet('{LOGS}') WHERE address='{MATICX}'
                  AND topics[1]='{topic0("Upgraded(address)")}'""")
    assert len(up) == 1
    ub = int(up[0]["b"]); whole = lflow(MATICX, [U_MX], W0, W1)
    seg = [0, 0]          # split the accumulator at the upgrade log
    for r in _logs(MATICX, [U_MX], W0, W1):
        if r["tp"][0] != T_TR: continue
        v = int(r["d"][2:66], 16); s = 0 if int(r["b"]) < ub else 1
        seg[s] += v if adr(r["tp"][2]) == U_MX else -v
    t_, U_, _, cl, ar = CLAIM["T1-30"]
    wv = judge(t_, U_, (W0, W1), cl, ar)          # the same claim widened to the whole W26 window
    return dict(part=seg[0], whole=whole["D"], ub=ub, li=int(up[0]["li"]), O=-seg[0],
                whole_w26_claim_verdict=wv["claim_verdict"], **uni("T1-30"), **J("T1-30"))


SPEC["T1-30"] = _check_t1_30


def _check_t1_31():
    t, U, w, cl, ar = CLAIM["T1-31"]
    net = cflow(ZERO, U, *w)
    c0, c1 = cbal(ZERO, U[0], w[0] - 1), cbal(ZERO, U[0], w[1])
    v = judge(t, U, w, cl, ar, asset_erc20=is_erc20(t))
    return dict(erc6909_delta_raw=net, D=net, ev=len(_claims(ZERO, U, *w)), cbefore=c0, cafter=c1, bdelta=c1 - c0, **uni("T1-31"), **v)


SPEC["T1-31"] = _check_t1_31


def _check_t1_32():
    pz = one(f"""SELECT block_number b, log_index li FROM read_parquet('{LOGS}') WHERE address='{HETH}'
                 AND topics[1] IN ('{topic0("Paused(address)")}','{topic0("Paused()")}') ORDER BY 1, 2 LIMIT 1""")
    pb = int(pz["b"]); f = lflow(HETH, [U_HE], W0, W1); a = anc(HETH, U_HE, W0, W1)
    rows_after = sum(1 for r in rows(f"SELECT block_number b FROM read_parquet('{XFERS}') WHERE token_address='{HETH}'") if int(r["b"]) >= pb)
    return dict(D=f["D"], pb=pb, pli=int(pz["li"]), at_pause=bal(HETH, U_HE, pb), rows_after=rows_after, **a, **uni("T1-32"), **J("T1-32"))


SPEC["T1-32"] = _check_t1_32


def _check_t1_33():
    f = lflow(USDC, [U_V4], W0, W1); a = anc(USDC, U_V4, W0, W1)
    calls = [r for r in rows(f"""SELECT transaction_hash h, block_number b, trace_type ty, status st FROM read_parquet('{TRACES}')
                                 WHERE from_address='{U_V4}' AND to_address='{PM}'""") if r["ty"] == "call" and r["st"] == 1]
    return dict(I=f["I"], O=f["O"], erc20_delta_raw=f["E"], erc6909_delta_raw=f["C"], D=f["D"], rows=f["n"], calls=len(calls), **uni("T1-33"),
                txs=len({r["h"] for r in calls}), first=min(int(r["b"]) for r in calls), ev=len(_claims(USDC, [U_V4], W0, W1)),
                **a, **cparts(USDC, U_V4, W0, W1), **J("T1-33"))


SPEC["T1-33"] = _check_t1_33

SPEC["T1-34"] = lambda: (lambda f, a: dict(I=f["I"], O=f["O"], D=f["D"], **a, **uni("T1-34"), **J("T1-34")))(
    lflow(USDC, [SET[0]], 25369414, 25369913), anc(USDC, SET[0], 25369414, 25369913))


def _check_t1_35():
    f = lflow(DAI, [U_DAI], 25378776, 25380008); a = anc(DAI, U_DAI, 25378776, 25380008)
    mints = [r for r in _logs(DAI, [U_DAI], 25378776, 25380008)
             if r["tp"][0] == T_TR and int(r["tp"][1], 16) == 0 and adr(r["tp"][2]) == U_DAI]
    m = mints[0]
    # The claim explains the increase as buying up the token — it is not an amount-only claim.
    return dict(I=f["I"], O=f["O"], D=f["D"], mb=int(m["b"]), mli=int(m["li"]), mv=int(m["d"], 16), n_mint=len(mints),
                **a, **uni("T1-35"), **J("T1-35", cause="accumulation"))


SPEC["T1-35"] = _check_t1_35


def _check_t1_36():
    f = lflow(NMR, [DEAD], W0, W1); a = anc(NMR, DEAD, W0, W1)
    L = [r for r in _logs(NMR, [DEAD], W0, W1) if r["tp"][0] == T_TR]
    outs = [r for r in L if adr(r["tp"][1]) == DEAD]
    return dict(I=f["I"], O=f["O"], D=f["D"], n_in=len(L) - len(outs), n_out=len(outs),
                n_zero=sum(1 for r in outs if int(r["d"], 16) == 0), **a, **uni("T1-36"), **J("T1-36"))


SPEC["T1-36"] = _check_t1_36


def _check_t1_37():
    f = lflow(MAME, [U_MAME], 25393706, 25418154)
    db = int(one(f"""SELECT min(block_number) b FROM read_parquet('{TRACES}') WHERE to_address='{MAME}'
                     AND trace_type='create' AND status=1""")["b"])
    return dict(I=f["I"], O=f["O"], D=f["D"], deploy=db, cap=ncap(MAME), **uni("T1-37"), **J("T1-37"))


SPEC["T1-37"] = _check_t1_37


def _check_t1_38():
    b0, b1 = 25389977, 25395558
    L = rows(f"""SELECT block_number b, topics tp, data d FROM read_parquet('{LOGS}') WHERE address='{MAME}' AND topics[1]='{T_TR}' AND len(topics)=3
                 AND block_number BETWEEN {b0} AND {b1}""")
    mine = [r for r in L if U_SET in (adr(r["tp"][1]), adr(r["tp"][2]))]
    cps = ({adr(r["tp"][1]) for r in mine} | {adr(r["tp"][2]) for r in mine}) - {U_SET}
    S = {U_SET} | cps
    def net(G):
        t = 0
        for r in L:
            fr, to, v = adr(r["tp"][1]), adr(r["tp"][2]), int(r["d"], 16)
            if to in G and fr not in G: t += v
            if fr in G and to not in G: t -= v
        return t
    # The claimed set = base address + "counterparties in this window". If members are fixed by in-window
    # transfers (mine), the set is not fixed before the computation.
    fixed_before = not any(b0 <= int(r["b"]) <= b1 for r in mine) or not cps
    v = judge(MAME, sorted(S), (b0, b1), -980000000000000000000000000, False, set_fixed=fixed_before)
    dirs = {}
    for r in mine:                       # direction seen from the base address: in, out, or both
        fr, to = adr(r["tp"][1]), adr(r["tp"][2])
        cp, d = (fr, "in") if to == U_SET else (to, "out")
        if cp != U_SET: dirs[cp] = d if dirs.get(cp, d) == d else "both"
    return dict(single=net({U_SET}), set_delta=net(S), D=net(S), n_cp=len(cps), counterparties=dict(sorted(dirs.items())),
                token_behavior=behavior(MAME), change_cause=cause(MAME, sorted(S), b0, b1), privilege_capable=capability(MAME, False), **v)


SPEC["T1-38"] = _check_t1_38


def _check_t1_39():
    t, U, (b0, b1), cl, ar = CLAIM["T1-39"]
    a = anc(USDC, A1, b0, b1)
    return dict(inside=len(set(range(b0, b1 + 1)) & set(range(W0, W1 + 1))), D=lflow(USDC, [A1], max(b0, W0), min(b1, W1))["D"],
                **a, **uni("T1-39"), **J("T1-39"))


SPEC["T1-39"] = _check_t1_39
SPEC["T1-40"] = lambda: (lambda f, a: dict(dep=f["dep"], wd=f["wd"], D=f["D"], T=f["T"], **a, **uni("T1-40"), **J("T1-40")))(
    lflow(WETH, [U_WETH], 25397822, 25397835), anc(WETH, U_WETH, 25397822, 25397835))
