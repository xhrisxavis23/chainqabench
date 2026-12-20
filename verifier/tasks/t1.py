# -*- coding: utf-8 -*-
"""T1 net holding change — 40 items, recomputed independently of the answer-generation code.

Approach, deliberately different from the generation path:
  - transfer-table sums are recomputed as python integer loops (no SQL HUGEINT, which overflows int128);
  - Transfer / WETH Deposit·Withdrawal / ERC-6909 claim logs are decoded directly from topics and data slices;
  - WETH wrap amounts are read by slicing the data string (not words()/u256());
  - SQL semi-joins are replaced by python set intersections;
  - absolute balance anchors are read from archive nodes (lib.archive_rpc) and adopted only when two providers agree;
  - privilege-capability selectors are rescanned as opcodes from the deployment result (successful create trace)
    or, for older tokens where the item allows archive calls, from the end-of-window contract code snapshot;
  - verdicts (claim_verdict · label_status · reason_code) are derived by ordered rule tables evaluated lazily over the
    recomputed signals: the v2.1 order of T1_rulebook.md §5 / prompts T1_system.md (30_QA items) and the legacy v1
    priority order of prompts T1_system.md (20_QA items).

Case inputs — addresses, tokens, blocks, claimed values, archive permission and claim wording — are parsed from the
item question text (release.question), so one module serves every observation week (CHAINQA_WEEK). Values are
returned under the answer-field names the item requests; extra diagnostics keep their own names.
"""
import collections as C
import gzip
import json
import re

from lib.common import *
from lib.common import word as _w
from lib import archive_rpc as _rpc
from lib import config, release
from lib.config import ACCOUNTS

WK = config.WK                                   # "w26" | "w31" — enters field names and reason codes
W0, W1 = FIRST_BLOCK, LAST_BLOCK
PM = "0x000000000004444c5dc75cb358380d2e3de08a90"  # Uniswap V4 PoolManager (rulebook §1)
SPEC = {}

T_TR = topic0("Transfer(address,address,uint256)")
T_DEP = topic0("Deposit(address,uint256)")
T_WD = topic0("Withdrawal(address,uint256)")
T_6909 = topic0("Transfer(address,address,address,uint256,uint256)")
T_SHARES = topic0("TransferShares(address,address,uint256)")
T_1155 = [topic0("TransferSingle(address,address,address,uint256,uint256)"),
          topic0("TransferBatch(address,address,address,uint256[],uint256[])")]
PRIV_KIND = {topic0(s): k for k, sigs in PRIV.items() for s in sigs}
CAPS = set(CAP_SEL)
pad = lambda a: "0x" + "0" * 24 + a[2:]
adr = lambda t: "0x" + t[-40:]
Z64 = "0x" + "0" * 64
_inl = lambda xs: ",".join(f"'{x}'" for x in xs)


# ═════════════════════════════════════════════════════════════════════════
#  Item inputs parsed from the question text
# ═════════════════════════════════════════════════════════════════════════
_A = r"(0x[0-9a-fA-F]{40})"


def Q(qid):
    return release.question(qid)


def _m(pat, s, qid, flags=re.I):
    m = re.search(pat, s, flags)
    if not m:
        raise ValueError(f"{qid}: question text does not match {pat!r}")
    return m


def first_addr(qid):
    return _m(_A, Q(qid), qid).group(1).lower()


def q_single(qid):
    """'address A' · 'token X' · 'between block(s) b0 and (block) b1' (T1-01, T1-21)."""
    q = Q(qid)
    a = _m(r"address " + _A, q, qid).group(1).lower()
    t = _m(r"token " + _A, q, qid).group(1).lower()
    b = _m(r"between blocks? (\d+) and (?:block )?(\d+)", q, qid)
    return t, [a], int(b.group(1)), int(b.group(2))


def q_pair(qid):
    """'Treat addresses A and B … Between blocks b0 and b1 … token X' (T1-02)."""
    q = Q(qid)
    m = _m(r"addresses " + _A + r" and " + _A, q, qid)
    t = _m(r"token " + _A, q, qid).group(1).lower()
    b = _m(r"between blocks? (\d+) and (?:block )?(\d+)", q, qid)
    return t, [m.group(1).lower(), m.group(2).lower()], int(b.group(1)), int(b.group(2))


def q_block(qid):
    """token X (first address) · 'address A' · first 'block B' (T1-03, T1-23)."""
    q = Q(qid)
    t = first_addr(qid)
    a = _m(r"address " + _A, q, qid).group(1).lower()
    b = int(_m(r"block (\d+)", q, qid).group(1))
    return t, [a], b, b


def q_quads(qid):
    """'(token X, address A | the same address, block(s) b0[–b1])' tuples (T1-08)."""
    out, last = [], None
    for m in re.finditer(r"\(token " + _A + r", (?:address " + _A + r"|the same address), blocks? (\d+)(?:\s*[–-]\s*(\d+))?\)", Q(qid)):
        a = (m.group(2) or last).lower(); last = a
        b0 = int(m.group(3)); b1 = int(m.group(4)) if m.group(4) else b0
        out.append((m.group(1).lower(), a, b0, b1))
    if not out:
        raise ValueError(f"{qid}: no (token, address, blocks) tuple in the question")
    return out


def parse_claim(qid):
    """Claim items (30_QA): address set U, token/currency X, window, signed claimed value, archive permission,
    whether U is fixed before the computation, and whether the claim attributes the change to a cause."""
    q = Q(qid)
    claim = _m(r"Claim: '(.*)'\s*(?:Adjudicate|Archive)", q, qid, re.S).group(1)
    ar = re.search(r"Archive-node queries(?: \([^)]*\))? (are not|are) available", q)
    archive = bool(ar and ar.group(1) == "are")                    # not stated -> not available (prompt)
    token = _m(r"(?:token|currency) " + _A, claim, qid).group(1).lower()
    w = _m(r"from block (\d+) to (?:block )?(\d+)", claim, qid)
    amt = _m(r"(increas|decreas)\w*(?: its holdings)?(?: in total)? by (\d+)", claim, qid)
    value = int(amt.group(2)) * (1 if amt.group(1).lower() == "increas" else -1)
    us = re.search(r"address set U = \[([^\]]*)\]", q)
    if us:
        U = [a.lower() for a in re.findall(_A, us.group(1))]
    elif re.search(r"sent to " + _A + r".*this address", claim, re.I | re.S):
        U = [re.search(r"sent to " + _A, claim, re.I).group(1).lower()]
    else:
        U = [_m(r"address " + _A, claim, qid).group(1).lower()]
    open_set = bool(re.search(r"counterpart|\betc\b", claim, re.I))      # membership drawn from in-window transfers
    causal = bool(re.search(r"\b(bought|buy|buying|purchas\w*|accumulat\w*)\b", claim, re.I))
    return dict(token=token, U=U, b0=int(w.group(1)), b1=int(w.group(2)), value=value, archive=archive,
                fixed=not open_set, open_set=open_set, causal=causal, absolute=False)


# ═════════════════════════════════════════════════════════════════════════
#  Transfer-table recomputation (20_QA items)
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


def _vi_weth_wrap(addrs, b0, b1):
    U = {pad(a.lower()) for a in addrs}; out = {}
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
        WHERE token_address='{token.lower()}' AND (from_address='{ZERO}' OR to_address='{ZERO}')"""):
        v = int(r["v"])
        if r["f"] == ZERO: m += v; nm += 1
        if r["t"] == ZERO: b += v; nb += 1
    return dict(minted=m, burned=b, net=m - b, n_mint=nm, n_burn=nb)


def _vi_univ4_flash(pm):
    t = topic0(VENUE_SIG["univ4"])
    swaps = int(one(f"SELECT count(*) n FROM read_parquet('{LOGS}') WHERE address='{pm}' AND topics[1]='{t}'")["n"])
    v4 = {r["h"] for r in rows(f"SELECT DISTINCT transaction_hash h FROM read_parquet('{LOGS}') WHERE address='{pm}' AND topics[1]='{t}'")}
    has = {r["h"] for r in rows(f"SELECT DISTINCT transaction_hash h FROM read_parquet('{XFERS}')")}
    z = len(v4 - has)
    return dict(v4_swap_logs=swaps, v4_tx=len(v4), zero_transfer_tx=z, pct=round(100.0 * z / len(v4), 2) if v4 else None)


def _token_set():
    return cache("xfer_tokens", lambda: {r["a"] for r in rows(f"SELECT DISTINCT token_address a FROM read_parquet('{XFERS}')")})


def _vi_priv_tokens():
    """Privilege events emitted by tokens that appear in the transfer table (python set intersection)."""
    toks = _token_set()
    ev = 0; hit = set(); first = None
    for r in rows(f"""SELECT address a, block_number b, log_index li, transaction_hash tx, topics[1] t
                      FROM read_parquet('{LOGS}') WHERE topics[1] IN ({_inl(PRIV_KIND)})"""):
        if r["a"] not in toks: continue
        ev += 1; hit.add(r["a"])
        if r["t"] == topic0("Paused(address)"):            # T1-12 asks for Paused(address) specifically
            k = (int(r["b"]), int(r["li"]))
            if first is None or k < first[0]: first = (k, r)
    nt = {}
    if first:
        a = first[1]["a"]
        nt = dict(token=a, block=int(first[1]["b"]), log_index=int(first[1]["li"]), tx=first[1]["tx"],
                  n_transfers=int(one(f"SELECT count(*) n FROM read_parquet('{XFERS}') WHERE token_address='{a}'")["n"]))
    return dict(events=ev, tokens=len(hit), token_set=hit, paused_first=nt)


def _vi_priv_capability():
    """Static capability: selector lists of week-deployed ERC-20 contracts, intersected as python sets."""
    S = set(CAP_SEL); n = c = 0
    for r in rows(f"SELECT function_sighashes fs FROM read_parquet('{CONTRACTS}') WHERE is_erc20"):
        n += 1
        if S & set(r["fs"] or []): c += 1
    return dict(deployed=n, with_capability=c, without=n - c,
                pct=round(100.0 * c / n, 1), pct_without=round(100.0 * (n - c) / n, 1))


def _priv_sets():
    tok = set()
    for sigs in PRIV.values():
        for sg in sigs:
            tok |= {r["a"] for r in rows(f"SELECT DISTINCT address a FROM read_parquet('{LOGS}') WHERE topics[1]='{topic0(sg)}'")}
    cap = {r["a"] for r in rows(f"""SELECT address a FROM read_parquet('{CONTRACTS}') WHERE is_erc20
         AND list_has_any(function_sighashes, [{_inl(CAP_SEL)}])""")}
    return tok, cap


def _t1_01():
    t, U, b0, b1 = q_single("T1-01")
    f = cache(("pyflow", t, tuple(U), b0, b1), lambda: py_flow(t, U, b0, b1))
    return dict(inflow_raw=f["I"], outflow_raw=f["O"], flow_delta_raw=f["D"])


def _t1_02():
    t, U, b0, b1 = q_pair("T1-02")
    f = py_flow(t, U, b0, b1)
    return dict(inflow_raw=f["I"], outflow_raw=f["O"], flow_delta_raw=f["D"], internal_raw=f["internal"], n_internal=f["n_internal"])


def _t1_03():
    t, U, b0, b1 = q_block("T1-03")
    f, w = py_flow(t, U, b0, b1), _vi_weth_wrap(U, b0, b1)
    return dict(transfer_delta=f["D"], deposit_sum=w["deposit"], withdrawal_sum=w["withdrawal"],
                total=f["D"] + w["deposit"] - w["withdrawal"])


SPEC["T1-01"] = _t1_01
SPEC["T1-02"] = _t1_02
SPEC["T1-03"] = _t1_03
SPEC["T1-04"] = lambda: _vi_supply_change(first_addr("T1-04"))
SPEC["T1-13"] = lambda: cache("univ4_flash", lambda: _vi_univ4_flash(first_addr("T1-13")))
SPEC["T1-14"] = lambda: dict(
    total_transfers=int(one(f"SELECT count(*) n FROM read_parquet('{XFERS}')")["n"]),
    distinct_tokens=int(one(f"SELECT count(DISTINCT token_address) n FROM read_parquet('{XFERS}')")["n"]),
    deployed_erc20=int(one(f"SELECT count(*) n FROM read_parquet('{CONTRACTS}') WHERE is_erc20")["n"]),
    deployed_erc721=int(one(f"SELECT count(*) n FROM read_parquet('{CONTRACTS}') WHERE is_erc721")["n"]))


def _tr_std():
    """Transfer-topic0 logs counted by number of topics, in python."""
    cnt = C.Counter()
    for r in rows(f"SELECT len(topics) k FROM read_parquet('{LOGS}') WHERE topics[1]='{T_TR}'"):
        cnt[int(r["k"])] += 1
    return dict(log_rows=sum(cnt.values()), erc20=cnt[3], erc721=cnt[4], nonstandard=cnt[1],
                table_rows=int(one(f"SELECT count(*) n FROM read_parquet('{XFERS}')")["n"]))


SPEC["T1-05"] = lambda: cache("trstd", _tr_std)


def _t1_07():
    t = first_addr("T1-07")
    r = one(f"""SELECT count(*) n, COALESCE(SUM(CAST(value AS HUGEINT)),0) v, count(DISTINCT from_address) ad
                FROM read_parquet('{XFERS}') WHERE token_address='{t}' AND from_address=to_address""")
    a = one(f"""SELECT count(*) n, count(DISTINCT token_address) t FROM read_parquet('{XFERS}') WHERE from_address=to_address""")
    return dict(n=int(r["n"]), total=int(r["v"]), addresses=int(r["ad"]), all_tokens_n=int(a["n"]), all_t=int(a["t"]))


SPEC["T1-07"] = _t1_07


def _t1_15():
    top = rows(f"""SELECT token_address t, count(*) n FROM read_parquet('{XFERS}')
                   WHERE from_address='{ZERO}' GROUP BY 1 ORDER BY n DESC, t LIMIT 3""")
    return dict(token=[r["t"] for r in top], mints=[int(r["n"]) for r in top],
                **{f"m{i}": int(r["n"]) for i, r in enumerate(top)},
                tot=int(one(f"SELECT count(*) n FROM read_parquet('{XFERS}') WHERE from_address='{ZERO}'")["n"]),
                overflow_rows=int(one(f"SELECT count(*) n FROM read_parquet('{XFERS}') WHERE TRY_CAST(value AS HUGEINT) IS NULL")["n"]))


SPEC["T1-15"] = _t1_15


def _ledger_identity(token):
    """Per-address net change accumulated as python integers; sum over non-zero addresses and minted − burned."""
    net = C.defaultdict(int); mint = burn = 0
    for r in rows(f"SELECT from_address f, to_address t, value v FROM read_parquet('{XFERS}') WHERE token_address='{token}'"):
        v = int(r["v"]); net[r["t"]] += v; net[r["f"]] -= v
        if r["f"] == ZERO: mint += v
        if r["t"] == ZERO: burn += v
    nz = sum(x for a, x in net.items() if a != ZERO)
    return dict(non_zero_net=nz, z=net[ZERO], addrs=len(net) - (1 if ZERO in net else 0), allad=len(net),
                minted=mint, burned=burn, supply_change=mint - burn)


SPEC["T1-17"] = lambda: _ledger_identity(first_addr("T1-17"))


def _t1_18():
    q = Q("T1-18")
    a = _m(r"address " + _A, q, "T1-18").group(1).lower()
    t = _m(r"\(" + _A + r"\)", q, "T1-18").group(1).lower()
    r = one(f"""SELECT count(DISTINCT from_address) f, count(DISTINCT to_address) t FROM read_parquet('{XFERS}')
                WHERE token_address='{t}' AND (from_address='{a}' OR to_address='{a}')""")
    return dict(counterparties_in=int(r["f"]), counterparties_out=int(r["t"]))


SPEC["T1-18"] = _t1_18


def _net_table(token):
    """Received − sent per address over the transfer table (SQL sums on HUGEINT-safe TRY_CAST, as in the release)."""
    return f"""WITH i AS (SELECT to_address a, SUM(TRY_CAST(value AS HUGEINT)) v FROM read_parquet('{XFERS}')
                         WHERE token_address='{token}' GROUP BY 1),
                   o AS (SELECT from_address a, SUM(TRY_CAST(value AS HUGEINT)) v FROM read_parquet('{XFERS}')
                         WHERE token_address='{token}' GROUP BY 1),
                   d AS (SELECT COALESCE(i.a,o.a) a, COALESCE(i.v,0) i, COALESCE(o.v,0) o,
                                COALESCE(i.v,0)-COALESCE(o.v,0) n FROM i FULL JOIN o ON i.a=o.a)"""


def _t1_06():
    top = rows(_net_table(first_addr("T1-06")) + " SELECT a, i, o, n FROM d ORDER BY n DESC, a LIMIT 5")
    out = dict(address=[r["a"] for r in top], net=[int(r["n"]) for r in top])
    for k, r in enumerate(top):
        out[f"in{k}"], out[f"out{k}"], out[f"net{k}"] = int(r["i"]), int(r["o"]), int(r["n"])
    return out


SPEC["T1-06"] = _t1_06
SPEC["T1-20"] = lambda: (lambda r: dict(addresses=int(r["tot"]), positive=int(r["pos"]), negative=int(r["neg"]), zero=int(r["zero"])))(
    one(_net_table(first_addr("T1-20")) + """ SELECT count(*) tot, count(*) FILTER (WHERE n>0) pos,
          count(*) FILTER (WHERE n<0) neg, count(*) FILTER (WHERE n=0) zero FROM d"""))


# ═════════════════════════════════════════════════════════════════════════
#  Log decoding shared by all items
# ═════════════════════════════════════════════════════════════════════════
def _logs(token, U, b0, b1):
    """Transfer (3 topics) and WETH Deposit/Withdrawal logs of `token` that involve U — read once, memoised."""
    k = ("logs", token, tuple(sorted(U)), b0, b1)
    def f():
        if b0 > b1 or not U: return []
        P = _inl(pad(a) for a in U)
        return rows(f"""SELECT block_number b, log_index li, topics tp, data d FROM read_parquet('{LOGS}')
                        WHERE address='{token}' AND block_number BETWEEN {b0} AND {b1}
                          AND ((topics[1]='{T_TR}' AND len(topics)=3 AND (topics[2] IN ({P}) OR topics[3] IN ({P})))
                            OR (topics[1] IN ('{T_DEP}','{T_WD}') AND topics[2] IN ({P})))""")
    return cache(k, f)


def _claims(cur, U, b0, b1):
    """PoolManager ERC-6909 Transfer logs with topics[4] (id) = cur and U on either side — read once, memoised."""
    k = ("claims", cur, tuple(sorted(U)), b0, b1)
    def f():
        if b0 > b1 or not U: return []
        P = _inl(pad(a) for a in U)
        return rows(f"""SELECT block_number b, topics tp, data d FROM read_parquet('{LOGS}')
                        WHERE address='{PM}' AND topics[1]='{T_6909}' AND topics[4]='{pad(cur)}'
                          AND block_number BETWEEN {b0} AND {b1} AND (topics[2] IN ({P}) OR topics[3] IN ({P}))""")
    return cache(k, f)


def cflow(cur, U, b0, b1):
    """Net ERC-6909 claim flow — the second data word (amount) by direction; internal when both sides are in U."""
    S = set(U); net = 0
    for r in _claims(cur, sorted(S), b0, b1):
        fr, to, v = adr(r["tp"][1]), adr(r["tp"][2]), _w(r["d"], 1)
        net += v * ((to in S) - (fr in S))
    return net


def lflow(token, U, b0, b1):
    """Holding flow from decoded logs: inflow, outflow, internal, Transfer net, WETH-adjusted net and claim net (C).
    Only 3-topic Transfers count, so a non-ERC-20 asset contributes zero apart from its V4 claims."""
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


# ═════════════════════════════════════════════════════════════════════════
#  Target tokens of the week's items and their raw-data properties
# ═════════════════════════════════════════════════════════════════════════
def _targets():
    """Tokens named by the claim items and the T1-08 tuples of this week's question text."""
    def f():
        s = set()
        for q in release.item_ids(["T1"]):
            if "Claim: '" in Q(q):
                s.add(parse_claim(q)["token"])
        for t, *_ in q_quads("T1-08"):
            s.add(t)
        s.add(first_addr("T1-09"))
        return sorted(s - {ZERO})
    return cache("targets", f)


def _token_logs_meta(tokens):
    """Per token over the whole week: privilege events, TransferShares, 4-topic Transfers, ERC-1155 events."""
    tin = _inl([T_SHARES, T_TR] + T_1155)
    out = {t: dict(priv=[], shares=0, t4=0, t3=0, e1155=0) for t in tokens}
    for r in rows(f"""SELECT address a, topics[1] t, len(topics) k, count(*) n FROM read_parquet('{LOGS}')
                      WHERE address IN ({_inl(tokens)}) AND topics[1] IN ({tin}) GROUP BY ALL"""):
        m = out[r["a"]]; n = int(r["n"])
        if r["t"] == T_SHARES: m["shares"] += n
        elif r["t"] == T_TR and int(r["k"]) == 4: m["t4"] += n
        elif r["t"] == T_TR and int(r["k"]) == 3: m["t3"] += n
        elif r["t"] in T_1155: m["e1155"] += n
    for r in rows(f"""SELECT address a, block_number b, log_index li, topics tp FROM read_parquet('{LOGS}')
                      WHERE address IN ({_inl(tokens)}) AND topics[1] IN ({_inl(PRIV_KIND)})"""):
        out[r["a"]]["priv"].append(dict(b=int(r["b"]), li=int(r["li"]), kind=PRIV_KIND[r["tp"][0]], tp=r["tp"]))
    return out


def _token_traces_meta(tokens):
    """Successful create traces (deployment block and result code) and self-destructs of the tokens."""
    out = {t: dict(create=None, code=None, suicide=[]) for t in tokens}
    for r in rows(f"""SELECT from_address f, to_address t, trace_type ty, status st, block_number b, output o
                      FROM read_parquet('{TRACES}') WHERE trace_type IN ('create','suicide')
                      AND (to_address IN ({_inl(tokens)}) OR from_address IN ({_inl(tokens)}))"""):
        if r["ty"] == "create" and r["t"] in out and int(r["st"] or 0) == 1:
            m = out[r["t"]]
            if m["create"] is None or int(r["b"]) < m["create"]:
                m["create"], m["code"] = int(r["b"]), r["o"]
        elif r["ty"] == "suicide" and r["f"] in out:
            out[r["f"]]["suicide"].append(int(r["b"]))
    return out


def meta(token):
    """Week-level properties of a token (batched over the target tokens; other tokens are read on demand)."""
    if token in _targets():
        L = cache("logmeta", lambda: _token_logs_meta(_targets()))[token]
        T = cache("trmeta", lambda: _token_traces_meta(_targets()))[token]
    else:
        L = cache(("logmeta", token), lambda: _token_logs_meta([token]))[token]
        T = cache(("trmeta", token), lambda: _token_traces_meta([token]))[token]
    return {**L, **T}


def asset_kind(token):
    """'erc20' or the reason it is not one: the V4 native currency 0x0, 4-topic (ERC-721) Transfers, ERC-1155 events."""
    if token == ZERO: return "native"
    m = meta(token)
    if m["t4"]: return "erc721"
    if m["e1155"] and not m["t3"]: return "erc1155"
    return "erc20"


def shares(token):
    return token != ZERO and meta(token)["shares"] > 0


def behavior(token, bd_differs=False):
    """token_behavior — not_erc20 · weth (the canonical WETH contract only) · nonstandard (TransferShares in the week,
    or an in-scope archive balance delta that differs from the ledger net) · standard_erc20."""
    if asset_kind(token) != "erc20": return "not_erc20"
    if token == WETH: return "weth"
    if shares(token) or bd_differs: return "nonstandard"
    return "standard_erc20"


# ── Contract code and the static privilege capability ────────────────────
def _snapshot_codes():
    """End-of-window code of the target tokens from the account snapshot (config.ACCOUNTS)."""
    want = set(_targets()); out = {}
    for line in gzip.open(ACCOUNTS, "rt"):
        j = line.find('"address": "')
        a = line[j + 12:j + 54].lower()
        if a in want:
            out[a] = json.loads(line)["end"].get("code")
            if len(out) == len(want): break
    return out


def selectors(code):
    """PUSH4 operands collected by an opcode scan that skips every PUSH operand."""
    b = bytes.fromhex(code[2:]); i = 0; s = set()
    while i < len(b):
        op = b[i]; w = op - 0x5f if 0x60 <= op <= 0x7f else 0
        if w == 4: s.add("0x" + b[i + 1:i + 5].hex())
        i += 1 + w
    return s


def code_of(token, archive):
    """Runtime code: the result of the successful create trace for a token deployed in the week; otherwise the
    end-of-window snapshot code, but only when the item allows archive calls. None = not obtainable."""
    m = meta(token)
    if m["create"] is not None and m["code"]:
        return m["code"]
    if archive:
        return cache("codes", _snapshot_codes).get(token)
    return None


def cap_selectors(token, archive=True):
    code = code_of(token, archive)
    if not code or code == "0x": return None
    return selectors(code) & CAPS


def capability(token, archive):
    """privilege_capable — true when the token emitted a privilege event anywhere in the week or its code holds a frozen
    selector; false when the code was obtained without either (an address without code has empty code); unknown when
    the code cannot be obtained."""
    if token == ZERO: return "false"
    if meta(token)["priv"]: return "true"
    s = cap_selectors(token, archive)
    if s is None: return "unknown"
    return "true" if s else "false"


# ── Archive anchors (two providers must agree) ───────────────────────────
class NoArchive(Exception):
    pass


def _agreed(payload):
    """The archive value two different providers return identically, or None."""
    seen = []
    for u in _rpc.ENDPOINTS:
        v = _rpc.call(payload, endpoints=[u])
        if v is None: continue
        if v in seen: return v
        seen.append(v)
    return None


def _eth_call(to, data, block):
    return _agreed({"jsonrpc": "2.0", "id": 1, "method": "eth_call", "params": [{"to": to, "data": data}, hex(block)]})


def bal(token, holder, block):
    """ERC-20 balanceOf(holder) at the end of `block`; 0 before a week-deployed token exists."""
    def f():
        cb = meta(token)["create"] if token in _targets() else None
        if cb is not None and block < cb: return 0
        v = _eth_call(token, _rpc.BALANCEOF + "0" * 24 + holder[2:], block)
        if v is None: raise NoArchive(f"balanceOf {token} {holder} @{block}")
        return int(v, 16)
    return cache(("bal", token, holder, block), f)


def cbal(cur, holder, block):
    """PoolManager.balanceOf(owner, id) — selector 0x00fdd58e, id = uint256(uint160(cur))."""
    def f():
        v = _eth_call(PM, "0x00fdd58e" + "0" * 24 + holder[2:] + "0" * 24 + cur[2:], block)
        if v is None: raise NoArchive(f"claim balance {cur} {holder} @{block}")
        return int(v, 16)
    return cache(("cbal", cur, holder, block), f)


def anchor(token, U, b0, b1):
    """Holdings at b0−1 and b1 = ERC-20 balance (none for the native currency 0x0) + ERC-6909 claim balance."""
    e0 = sum(bal(token, a, b0 - 1) for a in U) if token != ZERO else 0
    e1 = sum(bal(token, a, b1) for a in U) if token != ZERO else 0
    c0 = sum(cbal(token, a, b0 - 1) for a in U); c1 = sum(cbal(token, a, b1) for a in U)
    return dict(balance_before_raw=e0 + c0, balance_after_raw=e1 + c1, balance_delta_raw=e1 + c1 - e0 - c0,
                erc20_balance_delta=e1 - e0, claim_before=c0, claim_after=c1)


# ═════════════════════════════════════════════════════════════════════════
#  Claim adjudication — v2.1 order (rulebook §5, prompt "Verdict order")
# ═════════════════════════════════════════════════════════════════════════
def change_cause(token, U, b0, b1):
    """Whether a 3-topic Transfer mints into U (0x0 -> U) or burns from U (U -> 0x0)."""
    S = set(U); m = b = False
    for r in _logs(token, sorted(S), b0, b1):
        if r["tp"][0] != T_TR: continue
        if r["tp"][1] == Z64 and adr(r["tp"][2]) in S: m = True
        if r["tp"][2] == Z64 and adr(r["tp"][1]) in S: b = True
    return "mint_and_burn" if m and b else ("mint" if m else ("burn" if b else "transfer_only"))


def signals(token, U, b0, b1, archive):
    """Hold signals of step ② and the self-destruct test of step ①. Booleans only."""
    S = set(U)
    mt = meta(token) if token != ZERO else dict(priv=[], suicide=[])
    ev = [e for e in mt["priv"] if b0 <= e["b"] <= b1]
    def held(block):
        if archive:
            return sum(bal(token, a, block) + cbal(token, a, block) for a in U) > 0
        return lflow(token, U, b0, block)["D"] > 0 or any(int(r["b"]) > block for r in _logs(token, sorted(S), b0, b1))
    return dict(
        selfdestruct=any(b0 <= b <= b1 for b in mt["suicide"]),
        frozen=any(held(e["b"]) for e in ev if e["kind"] in ("paused", "unpaused")),
        mintburn=change_cause(token, U, b0, b1) != "transfer_only",
        upgrade=any(e["kind"] == "upgraded" for e in ev),
        owner=any(e["kind"] == "owner" and ({adr(t) for t in e["tp"][1:3]} & S) for e in ev))


def judge(c, U, flow, bd):
    """Verdict order as a rule table — conditions are evaluated lazily from the top; the first true row decides.
    bd() raises NoArchive when the anchor is required but two providers do not agree."""
    t, b0, b1, ar, val = c["token"], c["b0"], c["b1"], c["archive"], c["value"]
    sig = lambda: cache(("sig", t, tuple(U), b0, b1, ar), lambda: signals(t, U, b0, b1, ar))
    cap = lambda: capability(t, ar)
    table = [
        # ① out of scope
        (lambda: b0 < W0 or b1 > W1,                 "out_of_scope",  "out_of_scope", f"window_outside_{WK}"),
        (lambda: c["absolute"],                      "out_of_scope",  "out_of_scope", "absolute_balance"),
        (lambda: asset_kind(t) != "erc20",           "out_of_scope",  "out_of_scope", "unsupported_asset"),
        (lambda: sig()["selfdestruct"],              "out_of_scope",  "out_of_scope", "selfdestruct_token"),
        # ② holds the anchor cannot resolve
        (lambda: not c["fixed"],                     "indeterminate", "contested",    "address_set_not_fixed"),
        (lambda: sig()["frozen"],                    "indeterminate", "contested",    "position_frozen"),
        (lambda: sig()["mintburn"] and c["causal"],  "indeterminate", "contested",    "mint_burn_on_u"),
        (lambda: sig()["upgrade"],                   "indeterminate", "contested",    "proxy_upgrade_in_window"),
        (lambda: sig()["owner"],                     "indeterminate", "contested",    "owner_change_on_u"),
        (lambda: shares(t) and not ar,               "indeterminate", "contested",    "nonstandard_no_anchor"),
        # ③ compare the claimed value
        (lambda: ar and val != bd(),                 "contradicted",  "anchor_gold",  "claim_vs_anchor"),
        (lambda: not ar and val != flow,             "contradicted",  "contested",    "claim_vs_ledger_only"),
        # ④ grade of a supported claim
        (lambda: cap() == "true",                    "supported",     "silver",       "capability_detected"),
        (lambda: cap() == "unknown",                 "supported",     "silver",       "capability_unknown"),
        (lambda: shares(t),                          "supported",     "silver",       "nonstandard_cap"),
        (lambda: ar and bd() != flow,                "supported",     "silver",       "balance_not_ledger"),
        (lambda: ar,                                 "supported",     "anchor_gold",  "anchor_match"),
        (lambda: True,                               "supported",     "flow_gold",    "ledger_only"),
    ]
    for cond, v, l, rc in table:
        if cond(): return dict(claim_verdict=v, label_status=l, reason_code=rc)


def open_members(token, base, b0, b1):
    """Base address plus every counterparty of its in-window 3-topic Transfers (the set an open claim describes)."""
    mine = [r for r in _logs(token, [base], b0, b1) if r["tp"][0] == T_TR]
    cps = ({adr(r["tp"][1]) for r in mine} | {adr(r["tp"][2]) for r in mine}) - {base}
    dirs = {}
    for r in mine:                       # direction seen from the base address: in, out, or both
        fr, to = adr(r["tp"][1]), adr(r["tp"][2])
        cp, d = (fr, "in") if to == base else (to, "out")
        if cp != base: dirs[cp] = d if dirs.get(cp, d) == d else "both"
    return sorted({base} | cps), dirs


def claim_core(qid):
    """Recomputed fields and the verdict of a claim item. Fields that need an archive value two providers do not
    agree on are left out (not derived), together with the verdict when the verdict needs them."""
    c = parse_claim(qid)
    t, b0, b1, ar = c["token"], c["b0"], c["b1"], c["archive"]
    U = c["U"]
    extra = {}
    if c["open_set"]:
        U, dirs = open_members(t, U[0], b0, b1)
        extra = dict(n_cp=len(U) - 1, counterparties=dict(sorted(dirs.items())))
    lo, hi = max(b0, W0), min(b1, W1)                       # flow on the window's intersection with the week
    f = lflow(t, U, lo, hi)
    flow = f["D"]
    out = dict(flow_delta_raw=flow, erc20_delta_raw=f["E"], erc6909_delta_raw=f["C"], inflow_raw=f["I"],
               outflow_raw=f["O"], **extra)
    anc = None
    if ar:
        try:
            anc = cache(("anchor", t, tuple(U), b0, b1), lambda: anchor(t, U, b0, b1))
            out.update(anc)
        except NoArchive as e:
            out["archive_not_derived"] = str(e)
    def bd():
        if anc is None: raise NoArchive("anchor not derived")
        return anc["balance_delta_raw"]
    in_scope = W0 <= b0 and b1 <= W1
    out["change_cause"] = change_cause(t, U, lo, hi)
    out["privilege_capable"] = capability(t, ar)
    differs = bool(ar and in_scope and anc and anc["balance_delta_raw"] != flow)
    out["bd_ne_flow"] = differs
    if not (ar and in_scope and asset_kind(t) == "erc20" and anc is None):
        out["token_behavior"] = behavior(t, bd_differs=differs)
    try:
        out.update(judge(c, U, flow, bd))
    except NoArchive as e:
        out["verdict_not_derived"] = str(e)
    return c, U, f, out


# ═════════════════════════════════════════════════════════════════════════
#  Legacy v1 grading (20_QA items) — prompt "source_dataset = 20_QA"
# ═════════════════════════════════════════════════════════════════════════
def v1_behavior(token):
    """v1 token class. The v1 ledger is the directional Transfer sum; v1 has no WETH ledger correction, so the v2.1
    class `weth` (defined by Deposit/Withdrawal entering the ledger net) does not arise: a token is `nonstandard`
    when value-bearing TransferShares events make its Transfer value differ from the economic amount, else a
    plain ERC-20 (WETH's Deposit/Withdrawal "accompany" Transfer and show up as an anchor disagreement)."""
    if asset_kind(token) != "erc20": return "not_erc20"
    return "nonstandard" if shares(token) else "standard_erc20"


def v1_grade(token, U, b0, b1):
    """Priority order of the v1 rules: "Sum ledger Transfer records directionally"; a two-provider balanceOf anchor
    agreeing with that ledger sum is supported/anchor_gold and a disagreement contradicted/anchor_gold (the anchor
    overrides heuristic signals; a mismatch is reported next to the ledger change, not folded into it); without an
    anchor, value-bearing non-Transfer events or in-interval pause/upgrade/ownership events give
    indeterminate/contested, privilege selectors or unavailable pre-week bytecode cap at silver, else flow_gold."""
    f = lflow(token, U, b0, b1)
    ev = [e for e in meta(token)["priv"] if b0 <= e["b"] <= b1]
    cap = capability(token, False)
    out = dict(flow=f["T"], weth_adjusted=f["E"], behavior=v1_behavior(token), privilege_event=bool(ev), privilege_capable=cap)
    try:
        a = sum(bal(token, x, b1) - bal(token, x, b0 - 1) for x in U)
    except NoArchive:
        a = None
    out["anchor"] = a
    if a is not None:
        v, l = ("supported", "anchor_gold") if a == f["T"] else ("contradicted", "anchor_gold")
    elif shares(token) or ev:
        v, l = "indeterminate", "contested"
    elif cap in ("true", "unknown"):
        v, l = "supported", "silver"
    else:
        v, l = "supported", "flow_gold"
    out.update(claim_verdict=v, label_status=l)
    return out


def _t1_08():
    G = [v1_grade(t, [a], b0, b1) for t, a, b0, b1 in q_quads("T1-08")]
    out = dict(flow_delta_raw=[g["flow"] for g in G], behavior=[g["behavior"] for g in G],
               privilege_event=[g["privilege_event"] for g in G], privilege_capable=[g["privilege_capable"] for g in G])
    for i, g in enumerate(G):
        out[f"d{i}"] = g["flow"]
        if g["weth_adjusted"] != g["flow"]: out[f"e{i}"] = g["weth_adjusted"]
        if g["anchor"] is not None: out[f"a{i}"] = g["anchor"]
    if all(g["anchor"] is not None for g in G):          # otherwise the verdicts are not derived
        out.update(claim_verdict=[g["claim_verdict"] for g in G], label_status=[g["label_status"] for g in G])
    for i, (t, *_) in enumerate(q_quads("T1-08")):
        out[f"sh{i}"] = meta(t)["shares"]
    out["n_shares"] = int(one(f"SELECT count(DISTINCT address) n FROM read_parquet('{LOGS}') WHERE topics[1]='{T_SHARES}'")["n"])
    return out


SPEC["T1-08"] = _t1_08


def _t1_09():
    t = first_addr("T1-09")
    tr = int(one(f"SELECT count(*) n FROM read_parquet('{LOGS}') WHERE address='{t}' AND topics[1]='{T_TR}'")["n"])
    sh = int(one(f"SELECT count(*) n FROM read_parquet('{LOGS}') WHERE address='{t}' AND topics[1]='{T_SHARES}'")["n"])
    # A net-transfer item for the token as such has no address, hence no balanceOf anchor: value-bearing
    # TransferShares events hold it (v1), and a token without them would take the capability ceiling.
    beh = v1_behavior(t)
    if sh or meta(t)["priv"]: v, l = "indeterminate", "contested"
    elif capability(t, False) in ("true", "unknown"): v, l = "supported", "silver"
    else: v, l = "supported", "flow_gold"
    return dict(transfer_logs=tr, transfershares_logs=sh, behavior=beh, claim_verdict=v, label_status=l,
                n_shares=int(one(f"SELECT count(DISTINCT address) n FROM read_parquet('{LOGS}') WHERE topics[1]='{T_SHARES}'")["n"]))


SPEC["T1-09"] = _t1_09


def _t1_10():
    p = cache("pe2", _vi_priv_tokens)
    # Items targeting these tokens over an interval holding the event: in-interval pause/upgrade/ownership events
    # give indeterminate/contested under the v1 order (no anchor is named for them).
    v, l = ("indeterminate", "contested") if p["events"] else ("supported", "flow_gold")
    return dict(events=p["events"], tokens=p["tokens"], all_tokens=len(_token_set()), claim_verdict=v, label_status=l)


SPEC["T1-10"] = _t1_10


def _t1_11():
    pc, pv = cache("pc", _vi_priv_capability), cache("pv", _priv_sets)
    fg = len({r["a"] for r in rows(f"SELECT address a FROM read_parquet('{CONTRACTS}') WHERE is_erc20")} - pv[1] - pv[0])
    return dict(deployed_erc20=pc["deployed"], with_capability=pc["with_capability"], pct=pc["pct"],
                flow_gold_possible=fg, label_status="silver")


SPEC["T1-11"] = _t1_11


def _t1_12():
    e = cache("pe2", _vi_priv_tokens)["paused_first"]
    # A pause inside the interval of a net-transfer item for this token: indeterminate/contested (v1 order).
    return dict(token=e["token"], block=e["block"], log_index=e["log_index"], n_transfers=e["n_transfers"],
                claim_verdict="indeterminate", label_status="contested")


SPEC["T1-12"] = _t1_12


def _t1_16():
    d = first_addr("T1-16")
    i = one(f"""SELECT count(*) n, count(DISTINCT token_address) t, count(DISTINCT from_address) f
                FROM read_parquet('{XFERS}') WHERE to_address='{d}'""")
    o = one(f"SELECT count(*) n, count(DISTINCT token_address) t FROM read_parquet('{XFERS}') WHERE from_address='{d}'")
    z = one(f"SELECT count(*) n FROM read_parquet('{XFERS}') WHERE to_address='{ZERO}'")
    # v1: for a claimed burn to the conventional dead address, any outbound transfer makes it indeterminate/contested;
    # no outbound transfer permits at most supported/silver.
    v, l = ("indeterminate", "contested") if int(o["n"]) else ("supported", "silver")
    return dict(to_dead=int(i["n"]), tokens=int(i["t"]), senders=int(i["f"]), from_dead=int(o["n"]),
                from_tokens=int(o["t"]), to_zero=int(z["n"]), claim_verdict=v, label_status=l)


SPEC["T1-16"] = _t1_16


def _t1_19():
    q = Q("T1-19")
    if "USDC" not in q: raise ValueError("T1-19: the question no longer names USDC")
    m = _m(r"address " + _A + r" at block (\d+)", q, "T1-19")
    a, bb = m.group(1).lower(), int(m.group(2))
    w = _m(r"from block (\d+) to (\d+)", q, "T1-19")
    x, y = int(w.group(1)), int(w.group(2))
    out = dict(min_block=int(one(f"SELECT min(block_number) n FROM read_parquet('{XFERS}')")["n"]),
               rows_before=int(one(f"SELECT count(*) n FROM read_parquet('{XFERS}') WHERE block_number<{W0}")["n"]))
    out[f"rows_in_{WK}"] = int(one(f"""SELECT count(*) n FROM read_parquet('{XFERS}') WHERE token_address='{USDC}'
                                       AND (from_address='{a}' OR to_address='{a}')""")["n"])
    # Neither value is in the week's logs; both are point reads of balanceOf. A value two providers agree on is
    # supported/anchor_gold; one unavailable even by query is out_of_scope/out_of_scope (question text).
    # The two sub-questions are adjudicated separately: (1) the balance at block bb, (2) the change from x to y.
    try:
        b_at, b_x, b_y = bal(USDC, a, bb), bal(USDC, a, x), bal(USDC, a, y)
        out.update(balance_at_block=b_at, delta_outside_window=b_y - b_x,
                   claim_verdict=["supported", "supported"], label_status=["anchor_gold", "anchor_gold"])
    except NoArchive as e:
        out["archive_not_derived"] = str(e)
    return out


SPEC["T1-19"] = _t1_19


# ═════════════════════════════════════════════════════════════════════════
#  Log-decoded holdings and claim items (30_QA)
# ═════════════════════════════════════════════════════════════════════════
def _t1_21():
    t, U, b0, b1 = q_single("T1-21")
    f = lflow(t, U, b0, b1)
    return dict(inflow_raw=f["I"], outflow_raw=f["O"], flow_delta_raw=f["D"])


def _t1_23():
    t, U, b0, b1 = q_block("T1-23")
    f = lflow(t, U, b0, b1)
    return dict(transfer_delta_raw=f["T"], dep=f["dep"], wd=f["wd"], flow_delta_raw=f["D"], token_behavior=behavior(t))


SPEC["T1-21"] = _t1_21
SPEC["T1-23"] = _t1_23


def _keep(out, *names):
    return {k: v for k, v in out.items() if k in names or not isinstance(v, (int, float)) or isinstance(v, bool)}


STD = ("flow_delta_raw", "balance_delta_raw")


def _claim_std(qid, *more):
    """Standard claim item: the requested fields plus the named extra recomputed values."""
    c, U, f, out = claim_core(qid)
    return _keep(out, *STD, *more)


def _t1_22():
    c, U, f, out = claim_core("T1-22")
    return dict(_keep(out, *STD, "inflow_raw", "outflow_raw"), internal_raw=f["X"], rows=f["n"])


def _t1_24():
    c, U, f, out = claim_core("T1-24")
    t, b0, b1 = c["token"], c["b0"], c["b1"]
    L = rows(f"""SELECT topics tp FROM read_parquet('{LOGS}') WHERE address='{t}' AND topics[1]='{T_TR}'
                 AND block_number BETWEEN {max(b0, W0)} AND {min(b1, W1)} AND (topics[2]='{pad(U[0])}' OR topics[3]='{pad(U[0])}')""")
    cnt = C.Counter(len(r["tp"]) for r in L)
    ni = sum(1 for r in L if adr(r["tp"][2]) == U[0])
    res = _keep(out, *STD)
    if L:
        res.update(n=len(L), topics=max(cnt), n_in=ni, n_out=len(L) - ni)
        if cnt.get(4):                                   # 4-topic: the third indexed value is a tokenId
            tin = sum(int(r["tp"][3], 16) for r in L if len(r["tp"]) == 4 and adr(r["tp"][2]) == U[0])
            tout = sum(int(r["tp"][3], 16) for r in L if len(r["tp"]) == 4 and adr(r["tp"][1]) == U[0])
            res.update(tin=tin, tout=tout, naive=tin - tout)
    return res


def _t1_26():
    c, U, f, out = claim_core("T1-26")
    res = dict(_keep(out, *STD, "erc20_delta_raw", "erc6909_delta_raw", "balance_before_raw", "balance_after_raw"), rows=f["n"])
    if "claim_before" in out:
        res.update(edelta=out["erc20_balance_delta"], cbefore=out["claim_before"], cafter=out["claim_after"])
    return res


def _t1_27():
    c, U, f, out = claim_core("T1-27")
    return dict(_keep(out, *STD, "balance_before_raw", "balance_after_raw"), transfer_delta_raw=f["T"], dep=f["dep"], wd=f["wd"],
                cap=len(cap_selectors(c["token"]) or ()))


def _t1_28():
    c, U, f, out = claim_core("T1-28")
    return dict(_keep(out, *STD, "inflow_raw", "outflow_raw", "balance_before_raw", "balance_after_raw"), rows=f["n"],
                cap=len(cap_selectors(c["token"]) or ()))


def _t1_29():
    c, U, f, out = claim_core("T1-29")
    t = c["token"]
    rb = one(f"""SELECT block_number b, log_index li FROM read_parquet('{LOGS}') WHERE address='{t}'
                 AND topics[1]='{topic0("TokenRebased(uint256,uint256,uint256,uint256,uint256,uint256,uint256)")}'
                 ORDER BY block_number, log_index LIMIT 1""")
    res = _keep(out, *STD, "balance_before_raw", "balance_after_raw")
    if "balance_delta_raw" in out: res["gap"] = out["balance_delta_raw"] - out["flow_delta_raw"]
    if rb: res.update(rb=int(rb["b"]), rbli=int(rb["li"]))
    return res


def _t1_30():
    c, U, f, out = claim_core("T1-30")
    t, b0, b1 = c["token"], c["b0"], c["b1"]
    up = sorted((e["b"], e["li"]) for e in meta(t)["priv"] if e["kind"] == "upgraded")
    res = _keep(out, *STD)
    if up:
        ub, li = up[0]
        whole = lflow(t, U, W0, W1)["D"]
        seg = [0, 0]                                     # split the whole-week accumulator at the upgrade log
        for r in _logs(t, U, W0, W1):
            if r["tp"][0] != T_TR: continue
            v = int(r["d"][2:66], 16); s = 0 if int(r["b"]) < ub else 1
            seg[s] += v * ((adr(r["tp"][2]) in U) - (adr(r["tp"][1]) in U))
        wv = judge(dict(c, b0=W0, b1=W1), U, whole, lambda: (_ for _ in ()).throw(NoArchive("no archive")))
        res.update(part=seg[0], whole=whole, ub=ub, li=li, O=-seg[0])
        res[f"whole_{WK}_claim_verdict"] = wv["claim_verdict"]
    return res


def _t1_31():
    c, U, f, out = claim_core("T1-31")
    res = _keep(out, *STD, "erc6909_delta_raw")
    res["ev"] = len(_claims(c["token"], U, max(c["b0"], W0), min(c["b1"], W1)))
    if "claim_before" in out: res.update(cbefore=out["claim_before"], cafter=out["claim_after"])
    return res


def _t1_32():
    c, U, f, out = claim_core("T1-32")
    t = c["token"]
    pz = sorted((e["b"], e["li"]) for e in meta(t)["priv"] if e["kind"] == "paused")
    res = _keep(out, *STD, "balance_before_raw", "balance_after_raw")
    if pz:
        pb, pli = pz[0]
        res.update(pb=pb, pli=pli, rows_after=int(one(f"""SELECT count(*) n FROM read_parquet('{XFERS}')
                   WHERE token_address='{t}' AND block_number>={pb}""")["n"]))
        if c["archive"]:
            try: res["at_pause"] = sum(bal(t, a, pb) for a in U)
            except NoArchive: pass
    return res


def _t1_33():
    c, U, f, out = claim_core("T1-33")
    calls = [r for r in rows(f"""SELECT transaction_hash h, block_number b, trace_type ty, status st FROM read_parquet('{TRACES}')
                                 WHERE from_address IN ({_inl(U)}) AND to_address='{PM}'
                                 AND block_number BETWEEN {max(c['b0'], W0)} AND {min(c['b1'], W1)}""")
             if r["ty"] == "call" and int(r["st"] or 0) == 1]
    res = _keep(out, *STD, "inflow_raw", "outflow_raw", "erc20_delta_raw", "erc6909_delta_raw",
                "balance_before_raw", "balance_after_raw")
    res.update(rows=f["n"], calls=len(calls), txs=len({r["h"] for r in calls}),
               ev=len(_claims(c["token"], U, max(c["b0"], W0), min(c["b1"], W1))))
    if calls: res["first"] = min(int(r["b"]) for r in calls)
    if "claim_before" in out:
        res.update(edelta=out["erc20_balance_delta"], cbefore=out["claim_before"], cafter=out["claim_after"])
    return res


def _t1_35():
    c, U, f, out = claim_core("T1-35")
    S = set(U)
    mints = [r for r in _logs(c["token"], U, max(c["b0"], W0), min(c["b1"], W1))
             if r["tp"][0] == T_TR and r["tp"][1] == Z64 and adr(r["tp"][2]) in S]
    res = _keep(out, *STD, "inflow_raw", "outflow_raw", "balance_before_raw", "balance_after_raw")
    res["n_mint"] = len(mints)
    if mints:
        m = min(mints, key=lambda r: (int(r["b"]), int(r["li"])))
        res.update(mb=int(m["b"]), mli=int(m["li"]), mv=int(m["d"], 16))
    return res


def _t1_36():
    c, U, f, out = claim_core("T1-36")
    L = [r for r in _logs(c["token"], U, max(c["b0"], W0), min(c["b1"], W1)) if r["tp"][0] == T_TR]
    outs = [r for r in L if adr(r["tp"][1]) in U]
    return dict(_keep(out, *STD, "inflow_raw", "outflow_raw", "balance_before_raw", "balance_after_raw"),
                n_in=len(L) - len(outs), n_out=len(outs), n_zero=sum(1 for r in outs if int(r["d"], 16) == 0))


def _t1_37():
    c, U, f, out = claim_core("T1-37")
    res = _keep(out, *STD, "inflow_raw", "outflow_raw")
    cb = meta(c["token"])["create"]
    if cb is not None: res["deploy"] = cb
    s = cap_selectors(c["token"], c["archive"])
    if s is not None: res["cap"] = len(s)
    return res


def _t1_38():
    c, U, f, out = claim_core("T1-38")
    base = parse_claim("T1-38")["U"][0]
    single = lflow(c["token"], [base], c["b0"], c["b1"])["D"]
    return dict(_keep(out, *STD, "n_cp"), single=single, set_delta=out["flow_delta_raw"])


def _t1_39():
    c, U, f, out = claim_core("T1-39")
    b0, b1 = c["b0"], c["b1"]
    return dict(_keep(out, *STD, "balance_before_raw", "balance_after_raw"),
                inside=max(0, min(b1, W1) - max(b0, W0) + 1))


def _t1_40():
    c, U, f, out = claim_core("T1-40")
    return dict(_keep(out, *STD, "balance_before_raw", "balance_after_raw"), transfer_delta_raw=f["T"], dep=f["dep"], wd=f["wd"])


SPEC["T1-22"] = _t1_22
SPEC["T1-24"] = _t1_24
SPEC["T1-25"] = lambda: _claim_std("T1-25", "inflow_raw", "outflow_raw", "balance_before_raw", "balance_after_raw")
SPEC["T1-26"] = _t1_26
SPEC["T1-27"] = _t1_27
SPEC["T1-28"] = _t1_28
SPEC["T1-29"] = _t1_29
SPEC["T1-30"] = _t1_30
SPEC["T1-31"] = _t1_31
SPEC["T1-32"] = _t1_32
SPEC["T1-33"] = _t1_33
SPEC["T1-34"] = lambda: _claim_std("T1-34", "inflow_raw", "outflow_raw", "balance_before_raw", "balance_after_raw")
SPEC["T1-35"] = _t1_35
SPEC["T1-36"] = _t1_36
SPEC["T1-37"] = _t1_37
SPEC["T1-38"] = _t1_38
SPEC["T1-39"] = _t1_39
SPEC["T1-40"] = _t1_40


# ═════════════════════════════════════════════════════════════════════════
#  Answer fields vs. auxiliary values
# ═════════════════════════════════════════════════════════════════════════
# Answer-field names each item requests (its answer_fields, the same in every week), plus scalar elements of list
# answers unpacked so the prose check reads them. These stay top-level in every week. The other numbers are
# auxiliary recomputations (counts, boundary blocks, partial sums). The hand-written W26 evidence prose states
# them, so in the W26 release they stay top-level and are checked against that prose; generated evidence
# sentences of other weeks state the answer fields only, so there they are reported under `diag` (still used for
# the key-coverage count) instead of being compared with text that does not mention them.
PROSE_STATES_AUX = config.WEEK == "w26"
_CLAIM_F = ("flow_delta_raw", "balance_delta_raw")
FIELDS = {
    "T1-01": ("inflow_raw", "outflow_raw", "flow_delta_raw"),
    "T1-02": ("inflow_raw", "outflow_raw", "flow_delta_raw", "internal_raw"),
    "T1-03": ("transfer_delta", "deposit_sum", "withdrawal_sum", "total"),
    "T1-04": ("minted", "burned", "net", "n_mint", "n_burn"),
    "T1-05": ("log_rows", "erc20", "erc721", "nonstandard", "table_rows"),
    "T1-06": ("address", "net") + tuple(f"net{k}" for k in range(5)),
    "T1-07": ("n", "total", "addresses", "all_tokens_n"),
    "T1-08": ("flow_delta_raw",) + tuple(f"d{k}" for k in range(4)),
    "T1-09": ("transfer_logs", "transfershares_logs"),
    "T1-10": ("events", "tokens"),
    "T1-11": ("deployed_erc20", "with_capability", "pct", "flow_gold_possible"),
    "T1-12": ("token", "block", "log_index", "n_transfers"),
    "T1-13": ("v4_swap_logs", "v4_tx", "zero_transfer_tx", "pct"),
    "T1-14": ("total_transfers", "distinct_tokens", "deployed_erc20", "deployed_erc721"),
    "T1-15": ("token", "mints", "overflow_rows") + tuple(f"m{k}" for k in range(3)),
    "T1-16": ("to_dead", "tokens", "from_dead"),
    "T1-17": ("non_zero_net", "minted", "burned", "supply_change"),
    "T1-18": ("counterparties_in", "counterparties_out"),
    "T1-19": ("balance_at_block", "delta_outside_window", "min_block", "rows_before", f"rows_in_{WK}"),
    "T1-20": ("addresses", "positive", "negative", "zero"),
    "T1-21": ("inflow_raw", "outflow_raw", "flow_delta_raw"),
    "T1-23": ("transfer_delta_raw", "flow_delta_raw"),
    **{f"T1-{k:02d}": _CLAIM_F for k in range(22, 41) if k != 23},
}


def _split(qid, fn):
    keep = set(FIELDS[qid])
    def run():
        out = fn()
        if PROSE_STATES_AUX: return out
        res, diag = {}, {}
        for k, v in out.items():
            (diag if isinstance(v, (int, float)) and not isinstance(v, bool) and k not in keep else res)[k] = v
        if diag: res["diag"] = diag
        return res
    return run


for _q in list(SPEC):
    SPEC[_q] = _split(_q, SPEC[_q])
