# -*- coding: utf-8 -*-
"""T2 exchange attribution — 40 items, recomputed independently of the answer-generation code.

Label evidence comes from one table only: the W26 address-label table built from Dune owner labels
(CHAINQA_L4_LABELS). Target addresses and claim wording are read from the item text with regular
expressions — the same information a solver receives.

Approach:
  - counts over the transaction graph are recomputed either as SQL aggregates or, for the adjudication
    items, with SQL used only as a row filter and all aggregation done in Arrow compute / python sets;
  - label rows are read with pyarrow parquet filters and judged in python;
  - name conflicts are re-checked with python substring tests, confidence tallies with a python Counter.
"""
import collections as C
import datetime as dt
import os
import re

import pyarrow as pa, pyarrow.compute as pc, pyarrow.parquet as pq

from lib.common import *
from lib.release import question as QTEXT

SPEC = {}
L4P = L4_LABELS


# ═════════════════════════════════════════════════════════════════════════
#  Graph and label-table recomputation (items T2-01 … T2-20)
# ═════════════════════════════════════════════════════════════════════════
def _sweep_senders(target, min_tx=3):
    """Senders that sent at least min_tx ETH transfers to the target and to nobody else."""
    t = target.lower()
    return int(one(f"""SELECT count(*) n FROM (
        SELECT from_address FROM read_parquet('{TXS}')
        WHERE value>0 AND receipt_status=1 AND to_address IS NOT NULL
        GROUP BY from_address
        HAVING sum(CASE WHEN to_address='{t}' THEN 1 ELSE 0 END)>={min_tx}
           AND min(to_address)='{t}' AND max(to_address)='{t}')""")["n"])


def _parent_pool(fan_in=1000, fan_out=100, top=20):
    """Among the top-`top` addresses by distinct inbound counterparties, those with fan-in ≥ fan_in and fan-out ≥ fan_out."""
    return [r["a"] for r in rows(f"""
      WITH i AS (SELECT to_address a, count(DISTINCT from_address) d FROM read_parquet('{TXS}')
                 WHERE value>0 AND receipt_status=1 AND to_address IS NOT NULL GROUP BY 1),
           o AS (SELECT from_address a, count(DISTINCT to_address) d FROM read_parquet('{TXS}')
                 WHERE value>0 AND receipt_status=1 AND to_address IS NOT NULL GROUP BY 1),
           t AS (SELECT a,d FROM i ORDER BY d DESC LIMIT {top})
      SELECT t.a FROM t LEFT JOIN o ON o.a=t.a WHERE t.d>={fan_in} AND COALESCE(o.d,0)>={fan_out}""")]


def _nested_service(parents, min_sends=5, min_senders=100):
    """Addresses that send ≥ min_sends transfers to a parent and themselves receive from ≥ min_senders senders."""
    pl = ",".join(f"'{x}'" for x in parents)
    return dict(n=int(one(f"""SELECT count(*) n FROM (
        SELECT s.from_address a FROM read_parquet('{TXS}') s
        WHERE s.value>0 AND s.receipt_status=1 AND s.to_address IN ({pl})
        GROUP BY 1 HAVING count(*)>={min_sends}
        INTERSECT
        SELECT to_address FROM read_parquet('{TXS}')
        WHERE value>0 AND receipt_status=1 AND to_address IS NOT NULL
        GROUP BY 1 HAVING count(DISTINCT from_address)>={min_senders})""")["n"]))


DEXROLE = {"dex", "bridge", "defi", "mixer", "lending", "aggregator", "dao", "nft", "token", "contract"}


def _lc(p_):
    cols = [d[0] for d in con().execute(f"DESCRIBE SELECT * FROM read_parquet('{p_}')").fetchall()]
    return (next((x for x in cols if x.lower() in ("label", "labels")), None),
            next((x for x in cols if x.lower() in ("nametag", "name tag")), None), cols)


def _index():
    sig = {}
    for p_ in [L4P]:
        _, _, cols = _lc(p_)
        pay = [x for x in cols if x.lower() != "source"]
        expr = " || '|' || ".join(f'COALESCE(CAST("{x}" AS VARCHAR),\'\')' for x in pay)
        h = con().execute(f"""SELECT md5(string_agg(s, chr(10) ORDER BY s)) h
                            FROM (SELECT {expr} AS s FROM read_parquet('{p_}'))""").fetchone()[0]
        sig.setdefault(h, []).append(p_)
    fams = list(sig.values()); af = {}; al = {}
    for p_ in [sorted(g)[0] for g in fams]:
        lc, _, _ = _lc(p_); b = os.path.basename(p_)
        sel = "lower(address) a" + (f', "{lc}" l' if lc else ", NULL l")
        for a, l in con().execute(f"SELECT {sel} FROM read_parquet('{p_}')").fetchall():
            af.setdefault(a, set()).add(b)
            if l is not None: al.setdefault(a, {})[b] = str(l)
    return fams, af, al


def _roles():
    return {r["a"]: (int(r["in_d"]), int(r["out_d"])) for r in rows(f"""
      WITH i AS (SELECT to_address a, count(DISTINCT from_address) d FROM read_parquet('{TXS}')
                 WHERE value>0 AND receipt_status=1 AND to_address IS NOT NULL GROUP BY 1),
           o AS (SELECT from_address a, count(DISTINCT to_address) d FROM read_parquet('{TXS}')
                 WHERE value>0 AND receipt_status=1 AND to_address IS NOT NULL GROUP BY 1)
      SELECT i.a, i.d in_d, COALESCE(o.d,0) out_d FROM i LEFT JOIN o ON o.a=i.a
      WHERE i.d>=1000 ORDER BY i.d DESC""")}


def _cands():
    fams, af, al = cache("ix2", _index); role = cache("rl", _roles)
    out = []
    for a in list(role)[:6]:
        sw = _sweep_senders(a); ind, outd = role[a]
        ok = ind >= 1000 and outd >= 100
        labs = al.get(a, {})
        conf = sorted({v.lower() for v in labs.values() if v.lower() in DEXROLE})
        k = sum([len(af.get(a, set())) > 0, sw >= 10, ok])
        out.append(dict(address=a, fams=len(af.get(a, set())), sweep=sw, in_d=ind, out_d=outd,
                        role_ok=ok, tech=k, conflict=conf,
                        verdict="silver" if (k >= 2 and ok and not conf) else "hold"))
    return out


SPEC["T2-10"] = lambda: (lambda rl: dict(fan_in=len(rl),
    both=sum(1 for v in rl.values() if v[1] >= 100)))(cache("rl", _roles))
SPEC["T2-11"] = lambda: {f"s{i}": x["sweep"] for i, x in enumerate(cache("cs", _cands)[:2])}
SPEC["T2-12"] = lambda: dict(
    n=int(one(f"SELECT count(*) n FROM read_parquet('{TRACES}') WHERE trace_type='create'")["n"]),
    d=int(one(f"SELECT count(DISTINCT from_address) n FROM read_parquet('{TRACES}') WHERE trace_type='create'")["n"]),
    m=int(one(f"""SELECT count(*) n FROM (SELECT from_address FROM read_parquet('{TRACES}')
        WHERE trace_type='create' GROUP BY 1 HAVING count(DISTINCT to_address)>=10)""")["n"]))
SPEC["T2-13"] = lambda: (lambda r: dict(e=int(r["n"]), c=int(r["d"])))(one(
    f"""SELECT count(*) n, count(DISTINCT address) d FROM read_parquet('{LOGS}')
        WHERE topics[1] IN ('{topic0("AddedOwner(address)")}','{topic0("RemovedOwner(address)")}')"""))

SPEC["T2-18"] = lambda: {"parents": len(cache("pp", _parent_pool)),
    "n": cache("ns", lambda: _nested_service(cache("pp", _parent_pool)))["n"]}


def _sc_pairs(n=200):
    BN2 = "0x28c6c06298d514db089934071355e5743bf21d60"
    cands = [r["a"] for r in rows(f"""SELECT from_address a, count(*) n FROM read_parquet('{TXS}')
      WHERE value>0 AND receipt_status=1 AND to_address='{BN2}' GROUP BY 1
      HAVING count(*)>=3 AND count(DISTINCT to_address)=1 ORDER BY n DESC LIMIT {n}""")]
    lst = ",".join(f"'{a}'" for a in cands)
    fwd = {r["a"]: int(r["n"]) for r in rows(f"""SELECT from_address a, count(*) n FROM read_parquet('{TXS}')
      WHERE value>0 AND receipt_status=1 AND from_address IN ({lst}) AND to_address='{BN2}' GROUP BY 1""")}
    funders = {r["f"] for r in rows(f"""SELECT DISTINCT from_address f FROM read_parquet('{TXS}')
      WHERE value>0 AND receipt_status=1 AND to_address='{BN2}'""")}
    cf = C.Counter()
    for r in rows(f"""SELECT to_address a, from_address f FROM read_parquet('{TXS}')
      WHERE value>0 AND receipt_status=1 AND to_address IN ({lst})"""):
        if r["f"] in funders: cf[r["a"]] += 1
    dep = {r["a"] for r in rows(f"""SELECT to_address a FROM read_parquet('{TRACES}')
      WHERE trace_type='create' AND to_address IN ({lst})""")}
    ac = {r["a"] for r in rows(f"""SELECT address a FROM read_parquet('{LOGS}')
      WHERE topics[1]='{topic0("AddedOwner(address)")}' AND address IN ({lst})""")}
    hist = C.Counter()
    for a in cands:
        k = sum([fwd.get(a, 0) > 0, cf.get(a, 0) > 0, a in dep, a in ac])
        hist[k] += 1
    return dict(tested=len(cands), reach=sum(v for k, v in hist.items() if k >= 2),
                one=hist.get(1, 0), fwd_first=fwd.get(cands[0], 0), cf_first=cf.get(cands[0], 0))


SPEC["T2-06"] = lambda: (lambda d: dict(tested=d["tested"], reach=d["reach"], one=d["one"]))(
    cache("scp", _sc_pairs))
SPEC["T2-07"] = lambda: (lambda d: dict(fwd=d["fwd_first"], cf=d["cf_first"],
    kinds=sum(1 for x in (d["fwd_first"], d["cf_first"]) if x > 0)))(cache("scp", _sc_pairs))

# ── Label-table recomputation ────────────────────────────────────────────
W26S = "2026-06-22"
# Fixed Dune owner_category vocabulary, matched exactly
# ("Decentralized Exchange" contains "Centralized Exchange", so substring matching is not allowed).
CEXW = sorted({"centralized exchange", "custody services"})
OTHW = sorted({"decentralized exchange", "lending", "oracle", "yield vaults", "derivatives", "bridge",
               "staking", "token issuance", "governance", "creators and brands", "payment processing",
               "insurance", "gaming", "casino", "privacy services", "asset management", "perpetuals", "mev"})


def _role(lab):
    """Role word of a label value. Addresses are never listed by hand."""
    if not lab: return "no_label", []
    t = lab.strip().lower(); cx = [w for w in CEXW if w == t]; ot = [w for w in OTHW if w == t]
    if ot and not cx: return "other_service", ot
    if cx and not ot: return "exchange", cx
    if cx and ot:     return "role_conflict", cx + ot
    return "role_unknown", []


# Only two independent evidence families are counted. cex_addresses is a subset of owner_addresses, and
# sig_owner re-reads owner_key, so neither is independent evidence.
FAMEXPR = ("(CASE WHEN in_owner_addresses THEN 1 ELSE 0 END"
           " + CASE WHEN entity_ref IS NULL THEN 0 ELSE 1 END)")


def _l4_scale():
    r = con().execute(f"""SELECT count(*), count(*) FILTER (WHERE in_w26),
       count(*) FILTER (WHERE in_cex_addresses), count(*) FILTER (WHERE has_dune_label),
       count(*) FILTER (WHERE in_w26 AND has_dune_label),
       count(*) FILTER (WHERE in_w26 AND dune_created_at IS NOT NULL AND dune_created_at<>''),
       count(*) FILTER (WHERE in_w26 AND dune_created_at<'{W26S}'),
       count(*) FILTER (WHERE in_w26 AND dune_created_at>='{W26S}')
       FROM read_parquet('{L4P}')""").fetchone()
    return dict(rows=r[0], in_w26=r[1], cex=r[2], dune=r[3], w26_labeled=r[4],
                ts=r[5], pre=r[6], post=r[7])


def _l4_cand():
    role = {r["a"]: (int(r["in_d"]), int(r["out_d"])) for r in rows(f"""
      WITH i AS (SELECT to_address a, count(DISTINCT from_address) d FROM read_parquet('{TXS}')
                 WHERE value>0 AND receipt_status=1 AND to_address IS NOT NULL GROUP BY 1),
           o AS (SELECT from_address a, count(DISTINCT to_address) d FROM read_parquet('{TXS}')
                 WHERE value>0 AND receipt_status=1 AND to_address IS NOT NULL GROUP BY 1)
      SELECT i.a, i.d in_d, COALESCE(o.d,0) out_d FROM i LEFT JOIN o ON o.a=i.a
      WHERE i.d>=1000 ORDER BY i.d DESC""")}
    top = list(role)[:6]
    lst = ",".join(f"'{a}'" for a in role)
    D = {x[0]: dict(idl=x[1], dl=x[2], fams=int(x[3] or 0), lab=x[4],
                    owner=x[5], created=x[6])
         for x in con().execute(f"""SELECT lower(address), in_owner_addresses, has_dune_label,
           {FAMEXPR}, owner_category, owner_key, dune_created_at
           FROM read_parquet('{L4P}') WHERE lower(address) IN ({lst})""").fetchall()}
    out = []
    for a in top:
        d = D.get(a, {}); ind, outd = role[a]; ok = ind >= 1000 and outd >= 100
        sw = _sweep_senders(a)
        rl, _ = _role(d.get("lab"))
        tech = sum([d.get("fams", 0) > 0, sw >= 10, ok])
        v = ("contradicted" if rl == "other_service" else ("silver" if (tech >= 2 and ok) else "hold"))
        named = ("silver" if (d.get("created") and d["created"] < W26S and d.get("fams", 0) >= 2
                              and ok and rl != "other_service") else "candidate")
        out.append(dict(a=a, fams=d.get("fams", 0), sweep=sw, in_d=ind, out_d=outd, role=ok,
                        tech=tech, rl=rl, v=v, named=named))
    return dict(cands=out, role=role, D=D)


SPEC["T2-01"] = lambda: (lambda x: dict(
    silver=sum(1 for y in x["cands"] if y["v"] == "silver"),
    hold=sum(1 for y in x["cands"] if y["v"] == "hold"),
    **{f"t{i}": y["tech"] for i, y in enumerate(x["cands"])}))(cache("l4c", _l4_cand))
SPEC["T2-02"] = lambda: (lambda y: dict(tech=y["tech"], fams=y["fams"], sweep=y["sweep"],
    in_d=y["in_d"], out_d=y["out_d"]))(cache("l4c", _l4_cand)["cands"][0])
SPEC["T2-03"] = lambda: (lambda y: dict(tech=y["tech"], fams=y["fams"], sweep=y["sweep"],
    in_d=y["in_d"], out_d=y["out_d"]))(next(z for z in cache("l4c", _l4_cand)["cands"] if z["tech"] == 1))
SPEC["T2-04"] = lambda: (lambda y: dict(tech=y["tech"], fams=y["fams"], sweep=y["sweep"],
    in_d=y["in_d"], out_d=y["out_d"]))(
    next(z for z in cache("l4c", _l4_cand)["cands"] if z["tech"] == 2 and not z["role"]))
SPEC["T2-05"] = lambda: (lambda x, sc: dict(
    n=sum(1 for y in x["cands"] if y["named"] == "silver"), pre=sc["pre"],
    two=int(con().execute(f"""SELECT count(*) FROM read_parquet('{L4P}')
        WHERE in_w26 AND dune_created_at<'{W26S}' AND {FAMEXPR}>=2""").fetchone()[0]),
    post=sc["post"]))(cache("l4c", _l4_cand), cache("l4s", _l4_scale))
SPEC["T2-08"] = lambda: (lambda r: dict(oa=r[0], ent=r[1], cx=r[2], sig=r[3],
    labeled=r[4], two=r[5], fam=2,
    cex_outside=int(con().execute(f"""SELECT count(*) FROM read_parquet('{L4P}')
        WHERE in_cex_addresses AND NOT in_owner_addresses""").fetchone()[0]),
    sig_diff=int(con().execute(f"""SELECT count(*) FROM read_parquet('{L4P}')
        WHERE sig_owner IS NOT NULL AND owner_key IS NOT NULL AND sig_owner<>owner_key""").fetchone()[0]),
    ))(con().execute(f"""
    SELECT count(*) FILTER (WHERE in_owner_addresses), count(*) FILTER (WHERE entity_ref IS NOT NULL),
           count(*) FILTER (WHERE in_cex_addresses), count(*) FILTER (WHERE sig_owner IS NOT NULL),
           count(*) FILTER (WHERE has_dune_label),
           count(*) FILTER (WHERE {FAMEXPR}>=2)
    FROM read_parquet('{L4P}')""").fetchone())
SPEC["T2-09"] = lambda: (lambda cs: dict(
    ov=sum(1 for y in cs if y["fams"] > 0), fl=sum(1 for y in cs if y["sweep"] >= 10),
    rl=sum(1 for y in cs if y["role"])))(cache("l4c", _l4_cand)["cands"])


def _l4_conf():
    """Addresses per entity_confidence, tallied with a python Counter instead of SQL GROUP BY."""
    tot = C.Counter(); named = C.Counter()
    for r in rows(f"""SELECT entity_confidence e, entity_labeled b FROM read_parquet('{L4P}')
                      WHERE entity_ref IS NOT NULL"""):
        tot[r["e"]] += 1
        if r["b"]: named[r["e"]] += 1
    return dict(det=tot["deterministic_deploy"], inf=tot["inferred"], tot=sum(tot.values()),
                ndet=named["deterministic_deploy"], ninf=named["inferred"])


SPEC["T2-14"] = lambda: cache("l4conf", _l4_conf)
SPEC["T2-15"] = lambda: (lambda x: (lambda fan, D: dict(n=len(fan),
    unl=sum(1 for a in fan if not (D.get(a) and (D[a]["idl"] or D[a]["dl"]))),
    strong=sum(1 for a in fan if not (D.get(a) and (D[a]["idl"] or D[a]["dl"]))
               and x["role"][a][0] >= 1000 and x["role"][a][1] >= 100),
    lab=sum(1 for a in fan if D.get(a) and (D[a]["idl"] or D[a]["dl"])),
    multi=sum(1 for a in fan if D.get(a) and (D[a]["idl"] or D[a]["dl"]) and D[a]["fams"] >= 2)))(
    list(x["role"]), x["D"]))(cache("l4c", _l4_cand))


def _l4_conflict():
    """A name disagrees when neither name contains the other — python substring checks."""
    o = {}
    for m in ("factory", "sweep"):
        nb = nd = 0
        for r in rows(f"""SELECT entity_name en, owner_key ok FROM read_parquet('{L4P}')
              WHERE entity_method='{m}' AND has_dune_label AND entity_name IS NOT NULL"""):
            nb += 1
            en = (r["en"] or "").lower(); ok = (r["ok"] or "").lower()
            if ok and en and (ok not in en) and (en not in ok): nd += 1
        o[m] = (nb, nd)
    return dict(fb=o["factory"][0], fd=o["factory"][1], sb=o["sweep"][0], sd=o["sweep"][1],
                tot=o["factory"][1] + o["sweep"][1])


SPEC["T2-17"] = lambda: cache("l4cf", _l4_conflict)


def _l4_lev():
    """Address axis / entity axis. NULLs are filtered with OR and judged as python bools."""
    dr = ve = vo = ov = 0; ents = set()
    for r in rows(f"""SELECT has_dune_label h, entity_labeled b, entity_ref e
          FROM read_parquet('{L4P}') WHERE in_w26 AND (has_dune_label OR entity_labeled)"""):
        h = bool(r["h"]); b = bool(r["b"])
        if h: dr += 1
        if b:
            ve += 1; ents.add(r["e"])
            if h: ov += 1
            else: vo += 1
    return dict(direct=dr, via=ve, ents=len(ents), via_only=vo, overlap=ov,
                per=round(ve / len(ents)), union=dr + vo, ratio=round((dr + vo) / dr, 1))


SPEC["T2-19"] = lambda: cache("l4lev", _l4_lev)
SPEC["T2-20"] = lambda: (lambda x: dict(
    sil=sum(1 for y in x["cands"] if y["v"] == "silver"),
    nsil=sum(1 for y in x["cands"] if y["named"] == "silver"),
    two=int(con().execute(f"""SELECT count(*) FROM read_parquet('{L4P}')
        WHERE in_w26 AND dune_created_at<'{W26S}' AND {FAMEXPR}>=2""").fetchone()[0])))(
    cache("l4c", _l4_cand))

SPEC["T2-16"] = lambda: {"n": int(con().execute(f"""SELECT {FAMEXPR} FROM read_parquet('{L4P}')
    WHERE lower(address)='0x7a250d5630b4cf539739df2c5dacb4c659f2488d'""").fetchone()[0])}


# ═════════════════════════════════════════════════════════════════════════
#  Exchange-control adjudication (items T2-21 … T2-40)
# ═════════════════════════════════════════════════════════════════════════
W26_START = dt.datetime(2026, 6, 22)
# "Other service" vocabulary of the rulebook — exact match
OTHER = {"Decentralized Exchange", "Lending", "Oracle", "Yield Vaults", "Derivatives", "Bridge", "Staking",
         "Token Issuance", "Governance", "Creators and brands", "Payment Processing", "Insurance", "Gaming",
         "Casino", "Privacy Services", "Asset Management", "Perpetuals", "MEV"}


def ADDRS(qid): return re.findall(r"0x[0-9a-f]{40}", QTEXT(qid))


# ── Ledger: SQL only filters rows, aggregation in Arrow / python ─────────
def _edges():
    t = con().execute(f"""SELECT from_address f, to_address t FROM read_parquet('{TXS}')
                          WHERE value>0 AND receipt_status=1 AND to_address IS NOT NULL""").to_arrow_table()
    return t


def E(): return cache("edges", _edges)


def _flow(addrs):
    """Distinct inbound/outbound counterparties, transfer counts and sweep-type sender counts, in python sets."""
    addrs = sorted(set(addrs)); key = ("flow",) + tuple(addrs)
    def run():
        e = E(); vs = pa.array(addrs)
        tin = e.filter(pc.is_in(e["t"], value_set=vs)); tout = e.filter(pc.is_in(e["f"], value_set=vs))
        ins, outs, inn, outn = C.defaultdict(set), C.defaultdict(set), C.Counter(), C.Counter()
        for f, t in zip(tin["f"].to_pylist(), tin["t"].to_pylist()): ins[t].add(f); inn[t] += 1
        for f, t in zip(tout["f"].to_pylist(), tout["t"].to_pylist()): outs[f].add(t); outn[f] += 1
        # sweep: collect the full send history of every sender to the target; count those that sent ≥3 transfers to it only
        senders = pc.unique(tin["f"])
        sub = e.filter(pc.is_in(e["f"], value_set=senders))
        rec, cnt = C.defaultdict(set), C.Counter()
        for f, t in zip(sub["f"].to_pylist(), sub["t"].to_pylist()): rec[f].add(t); cnt[f] += 1
        sw = C.Counter()
        for f, r in rec.items():
            if len(r) == 1 and cnt[f] >= 3:
                (only,) = tuple(r)
                if only in ins: sw[only] += 1
        return {a: dict(in_d=len(ins[a]), in_n=inn[a], out_d=len(outs[a]), out_n=outn[a], sweep=sw[a]) for a in addrs}
    return cache(key, run)


# ── Labels ───────────────────────────────────────────────────────────────
LCOLS = ["address", "in_w26", "in_owner_addresses", "in_cex_addresses", "owner_key", "owner_category",
         "cex_name", "cex_distinct_name", "dune_created_at", "has_dune_label", "account_type"]


def _labels(addrs):
    addrs = sorted(set(addrs))
    t = pq.read_table(L4P, columns=LCOLS, filters=[("address", "in", addrs)])
    out = {}
    for r in t.to_pylist():
        if r["in_owner_addresses"] is True:
            r["created"] = dt.datetime.strptime(r["dune_created_at"][:23], "%Y-%m-%d %H:%M:%S.%f")
            r["proven"] = r["created"] < W26_START
            out[r["address"]] = r
    return out


def _judge(addrs):
    """Exchange-control decision table as python branches."""
    fl = _flow(addrs); lab = _labels(addrs); out = {}
    for a in addrs:
        x = dict(fl[a]); L = lab.get(a)
        role_ok = x["in_d"] >= 1000 and x["out_d"] >= 100
        if not L or not L["proven"]: kind = "none"
        else:
            cx = bool(L["in_cex_addresses"]); cat = L["owner_category"]
            kind = ("conflict" if cx and cat in OTHER else "cex" if (cx or cat == "Centralized Exchange")
                    else "other" if cat in OTHER else "unknown")
        lab_fam = 1 if kind == "cex" else 0
        flow_fam = 1 if (x["sweep"] >= 10 or role_ok) else 0
        fam = lab_fam + flow_fam
        verdict = "indeterminate"
        if fam == 2 and role_ok and kind == "cex": verdict = "supported"
        if kind == "other" and lab_fam == 0: verdict = "contradicted"
        x.update(role_ok=role_ok, kind=kind, fam=fam, verdict=verdict, label=L)
        out[a] = x
    return out


# ── The two verdict axes, derived by rule branches ───────────────────────
def _lab_fields(x):
    """Evidence fields re-read from the label row and the role branch, under the same names as the answer fields."""
    L = x["label"] or {}
    return dict(owner_key=L.get("owner_key"), owner_category=L.get("owner_category"),
                in_cex_list=bool(L.get("in_cex_addresses")), cex_name=L.get("cex_name"), account_type=L.get("account_type"),
                pre_w26=bool(L.get("proven")), role_ok=x["role_ok"], other_role=(x["kind"] == "other"),
                label_conflict=(x["kind"] == "conflict"), dune_labeled=bool(L))


def _axes(verdict):
    """Pairing of verdict and label status: supported reaches silver with this evidence; contradicted is contested
    because no direct-confirmation evidence exists; indeterminate is contested; out_of_scope stays out_of_scope."""
    if verdict == "supported": st = "anchor_gold" if _direct_confirmation_available() else "silver"
    elif verdict == "out_of_scope": st = "out_of_scope"
    elif verdict == "contradicted": st = "anchor_gold" if _direct_confirmation_available() else "contested"
    else: st = "contested"
    return dict(claim_verdict=verdict, label_status=st)


DIRECT_COLS = {"operator_disclosure", "verified_signature", "controlled_deposit_test", "official_seizure_record",
               "availability_status", "git_commit_date"}


def _direct_confirmation_available():
    """Does the label table carry a direct-confirmation column (operator disclosure, signature, controlled deposit
    test, seizure record)?"""
    def run():
        cols = set(pq.read_schema(L4P).names)
        return bool(cols & DIRECT_COLS)
    return cache("direct", run)


def _same_controller(kinds):
    """silver only with a directly confirmed root and two or more distinct relation kinds.
    A missing link is not evidence against."""
    if _direct_confirmation_available() and kinds >= 2: return _axes("supported")
    return _axes("indeterminate")


def _named(addr, claim):
    """Named-entity claim judged by the number of proven name families. The only proven name family is Dune."""
    L = _labels([addr]).get(addr)
    support = (1 if (L and L["proven"] and (L["cex_name"] or "").casefold() == claim.casefold()) else 0)
    against = 1 if (L and L["proven"] and L["cex_name"] and L["cex_name"].casefold() != claim.casefold()) else 0
    if support >= 2 and not against: v = "supported"
    elif support == 0 and against: v = "contradicted"
    else: v = "indeterminate"
    return dict(support=support, against=against, **_axes(v))


# Out-of-scope claim types. The patterns match the item wording (ChainQABench_160_item.csv).
SCOPE_RULES = [("internal_customer_account", r"account of its customer|customer'?s? (?:exchange )?account|issued to .{0,40}account"),
               ("wallet_completeness", r"entirety of|all of the (?:Ethereum )?addresses|fully contain"),
               ("personal_identity", r"real name|real-world identity"),
               ("future_control", r"future|W2[7-9]|W[3-9]\d")]
W26_END = dt.datetime(2026, 6, 29)


def _scope(qid):
    """Classify the quoted claim against the out-of-scope list. A timestamp outside [W26 start, W26 end] makes it
    future_control (control outside the observed period)."""
    m = re.search(r'"([^"]+)"', QTEXT(qid)); claim = m.group(1) if m else QTEXT(qid)
    stamps = [dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S") for s in re.findall(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", claim)]
    if any(t < W26_START or t > W26_END for t in stamps): return "future_control"
    for name, pat in SCOPE_RULES:
        if re.search(pat, claim): return name
    return "none"


def _compound(qid):
    """Compound claim: judge the in-scope part (exchange control) with the table, then combine with the out-of-scope part."""
    a = ADDRS(qid)[0]; x = _judge([a])[a]
    scope = _scope(qid); part = x["verdict"]
    verdict = "contradicted" if part == "contradicted" else ("out_of_scope" if scope != "none" else part)
    return dict(x=x, scope=scope, part=part, verdict=verdict)


# ── Per-item checks ──────────────────────────────────────────────────────
def _check_t2_21():
    A = ADDRS("T2-21"); J = _judge(A); v = C.Counter(J[a]["verdict"] for a in A)
    d = dict(n_sup=v["supported"], n_con=v["contradicted"], n_ind=v["indeterminate"])
    for i, a in enumerate(A):
        d.update({f"fam{i}": J[a]["fam"], f"sweep{i}": J[a]["sweep"], f"in{i}": J[a]["in_d"], f"out{i}": J[a]["out_d"]})
    ax = {a: _axes(J[a]["verdict"]) for a in A}          # keyed by address, in item order
    d["claim_verdict"] = {a: ax[a]["claim_verdict"] for a in A}
    d["label_status"] = {a: ax[a]["label_status"] for a in A}
    d["role_ok"] = {a: J[a]["role_ok"] for a in A}
    return d


SPEC["T2-21"] = _check_t2_21


def _one(qid):
    a = ADDRS(qid)[0]; return _judge([a])[a]


SPEC["T2-22"] = lambda: (lambda x: dict(fam=x["fam"], sweep=x["sweep"], in_d=x["in_d"], out_d=x["out_d"], **_axes(x["verdict"]), **_lab_fields(x)))(_one("T2-22"))


def _check_t2_23():
    """Period twin of T2-22: the W26 part goes through the table; a claimed time outside W26 is out of scope.
    Also reports the last block of the data."""
    r = _compound("T2-23"); x = r["x"]
    last = con().execute(f"SELECT max(block_number) FROM read_parquet('{TXS}')").fetchone()[0]
    return dict(evidence_families=x["fam"], sweep=x["sweep"], in_d=x["in_d"], out_d=x["out_d"], last_block=last,
                scope_type=r["scope"], in_scope_verdict=r["part"], **_axes(r["verdict"]))


SPEC["T2-23"] = _check_t2_23


def _check_t2_24():
    """Exchange-like bridge compound claim: a contradicted in-scope part makes the whole claim contradicted."""
    r = _compound("T2-24"); x = r["x"]
    return dict(fam=x["fam"], sweep=x["sweep"], in_d=x["in_d"], out_d=x["out_d"], in_n=x["in_n"],
                scope_type=r["scope"], in_scope_verdict=r["part"], **_axes(r["verdict"]), **_lab_fields(x))


SPEC["T2-24"] = _check_t2_24


def _check_t2_25():
    a = ADDRS("T2-25")[0]; x = _judge([a])[a]
    raw = pq.read_table(L4P, columns=["address", "dune_created_at"], filters=[("address", "=", a)]).to_pylist()[0]["dune_created_at"]
    ts = dt.datetime.strptime(raw[:23], "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=dt.timezone.utc)
    bt = con().execute(f"SELECT block_timestamp FROM read_parquet('{TXS}') WHERE to_address='{a}' AND receipt_status=1").fetchall()
    cr = con().execute(f"SELECT to_address FROM read_parquet('{TRACES}') WHERE trace_type='create' AND to_address='{a}'").fetchall()
    before = sum(1 for (b,) in bt if b < ts)
    # A label established mid-window (earlier transactions exist) does not cover the target period and is not evidence.
    covers = ts.replace(tzinfo=None) < W26_START
    verdict = x["verdict"] if (covers or x["kind"] == "none") else "indeterminate"
    return dict(before=before, total=len(bt), sweep=x["sweep"], out_d=x["out_d"],
                in_d=x["in_d"], creates=len(cr), label_covers_window=int(covers),
                label_created_at=ts.strftime("%Y-%m-%d"), **_axes(verdict))


SPEC["T2-25"] = _check_t2_25


def _check_t2_26():
    """Compound claim: in-scope part (exchange control) through the table, combined with the out-of-scope part."""
    a = ADDRS("T2-26")[0]; x = _judge([a])[a]
    dn = pq.read_table(L4P, columns=["address", "cex_distinct_name"], filters=[("address", "=", a)]).to_pylist()[0]["cex_distinct_name"]
    scope = _scope("T2-26"); part = x["verdict"]
    verdict = "contradicted" if part == "contradicted" else ("out_of_scope" if scope != "none" else part)
    return dict(deposit_index=int(dn.split()[-1]), in_d=x["in_d"], out_d=x["out_d"], sweep=x["sweep"], fam=x["fam"],
                scope_type=scope, in_scope_verdict=part, **_axes(verdict))


SPEC["T2-26"] = _check_t2_26


def _rel(a, b):
    e = E()
    ab = e.filter(pc.and_(pc.equal(e["f"], a), pc.equal(e["t"], b))).num_rows
    ba = e.filter(pc.and_(pc.equal(e["f"], b), pc.equal(e["t"], a))).num_rows
    fa = set(e.filter(pc.equal(e["t"], a))["f"].to_pylist()); fb = set(e.filter(pc.equal(e["t"], b))["f"].to_pylist())
    dep = C.defaultdict(set)
    for f, t in con().execute(f"""SELECT from_address, to_address FROM read_parquet('{TRACES}')
                                  WHERE trace_type='create' AND status=1 AND to_address IN ('{a}','{b}')""").fetchall():
        dep[t].add(f)
    ao_topic = topic0("AddedOwner(address)")
    ao = con().execute(f"SELECT address, topics FROM read_parquet('{LOGS}') WHERE address IN ('{a}','{b}')").fetchall()
    ac = sum(1 for _, tp in ao if tp and tp[0] == ao_topic)
    kinds = sum(1 for v in (ab + ba, len(fa & fb), len(dep[a] & dep[b]), ac) if v > 0)
    return dict(fwd=ab + ba, ab=ab, ba=ba, cf=len(fa & fb), dep=len(dep[a] & dep[b]), ac=ac, kinds=kinds)


def _check_t2_27():
    a, b = ADDRS("T2-27"); r = _rel(a, b); fl = _flow([a])[a]
    return dict(fwd=r["fwd"], cf=r["cf"], dep=r["dep"], ac=r["ac"], kinds=r["kinds"], ba=r["ba"],
                a_in=fl["in_d"], a_out=fl["out_d"], **_same_controller(r["kinds"]))


SPEC["T2-27"] = _check_t2_27


def _check_t2_28():
    """Composite-evidence falsehood: no Dune owner label (no name evidence) and only the flow family -> indeterminate."""
    a = ADDRS("T2-28")[0]; x = _judge([a])[a]
    nonces = [n for (n,) in con().execute(f"SELECT nonce FROM read_parquet('{TXS}') WHERE from_address='{a}'").fetchall()]
    return dict(sweep=x["sweep"], in_d=x["in_d"], out_d=x["out_d"], fam=x["fam"],
                s_tx=len(nonces), nonce_min=min(nonces), nonce_max=max(nonces),
                dune_labeled=bool(_labels([a]).get(a)), role_ok=x["role_ok"], **_axes(x["verdict"]))


SPEC["T2-28"] = _check_t2_28
SPEC["T2-29"] = lambda: (lambda x: dict(fam=x["fam"], sweep=x["sweep"], in_d=x["in_d"], out_d=x["out_d"], **_axes(x["verdict"]), **_lab_fields(x)))(_one("T2-29"))


def _check_t2_30():
    a, b = ADDRS("T2-30"); x = _judge([a])[a]; e = E()
    n = e.filter(pc.and_(pc.equal(e["f"], a), pc.equal(e["t"], b))).num_rows
    return dict(tx=n, fam=x["fam"], sweep=x["sweep"], in_d=x["in_d"], out_d=x["out_d"], **_axes(x["verdict"]))


SPEC["T2-30"] = _check_t2_30


def _check_t2_31():
    s, root = ADDRS("T2-31"); r = _rel(s, root); fl = _flow([s, root])
    nonces = [n for (n,) in con().execute(f"SELECT nonce FROM read_parquet('{TXS}') WHERE from_address='{s}'").fetchall()]
    return dict(fwd=r["fwd"], ab=r["ab"], ba=r["ba"], cf=r["cf"], dep=r["dep"], ac=r["ac"], kinds=r["kinds"],
                recipients=fl[s]["out_d"], s_in=fl[s]["in_d"], s_in_n=fl[s]["in_n"], s_out_n=fl[s]["out_n"],
                s_tx=len(nonces), nonce_min=min(nonces), nonce_max=max(nonces),
                r_in=fl[root]["in_d"], r_out=fl[root]["out_d"], **_same_controller(r["kinds"]))


SPEC["T2-31"] = _check_t2_31


def _claim_name(qid):
    """The entity name claimed in the item text ("controlled by E during W26")."""
    return re.search(r"controlled by (\S+) during W26", QTEXT(qid)).group(1)


def _check_t2_32():
    a = ADDRS("T2-32")[0]; claim = _claim_name("T2-32")
    L = _labels([a]).get(a)
    sup = 1 if (L and L["proven"] and L["cex_name"] == claim) else 0
    nm = _named(a, claim)
    assert nm["support"] == sup
    return dict(sup=sup, cex_name=(L["cex_name"] if L else None),
                claim_verdict=nm["claim_verdict"], label_status=nm["label_status"])


SPEC["T2-32"] = _check_t2_32


def _check_t2_33():
    """Label target is a token contract (account_type CA): proven other-service role and no supporting evidence -> contradicted."""
    a = ADDRS("T2-33")[0]; x = _judge([a])[a]
    return dict(in_d=x["in_d"], out_d=x["out_d"], sweep=x["sweep"], **_axes(x["verdict"]), **_lab_fields(x))


SPEC["T2-33"] = _check_t2_33


def _check_t2_34():
    """Label-internal conflict: listed as exchange but category is other-service vocabulary -> kind 'conflict' -> indeterminate."""
    a = ADDRS("T2-34")[0]; x = _judge([a])[a]
    return dict(fam=x["fam"], in_d=x["in_d"], out_d=x["out_d"], sweep=x["sweep"],
                category_in_other_vocab=(x["label"] or {}).get("owner_category") in OTHER, **_axes(x["verdict"]), **_lab_fields(x))


SPEC["T2-34"] = _check_t2_34


def _check_t2_35():
    """Label definition: the Dune owner label (in_owner_addresses) only."""
    e = E()
    g = pa.table({"t": e["t"], "f": e["f"]}).group_by("t").aggregate([("f", "count_distinct")])
    fan = sorted(g.filter(pc.greater_equal(g["f_count_distinct"], 1000))["t"].to_pylist())
    fl = _flow(fan); dune = set(_labels(fan))
    un = [a for a in fan if a not in dune]
    U = [a for a in un if fl[a]["out_d"] >= 100]
    # reference value: the same counts using has_dune_label (NULLs included)
    hl = pq.read_table(L4P, columns=["address", "has_dune_label"], filters=[("address", "in", fan)]).to_pylist()
    anyrow = {r["address"] for r in hl if r["has_dune_label"] is True}
    un_h = [a for a in fan if a not in anyrow]
    # Negative set claim "U is not exchange-controlled": count support / against per member from proven label roles.
    JU = _judge(U)
    support = sum(1 for a in U if JU[a]["kind"] == "other")     # other-service role supports the negative claim
    against = sum(1 for a in U if JU[a]["kind"] == "cex")       # exchange role argues against it
    if U and support == len(U): verdict = "supported"
    elif against: verdict = "contradicted"
    else: verdict = "indeterminate"                            # absence of a label is not a negative
    return dict(cand=len(fan), unl=len(un), strong=len(U), any_unl=len(un_h), any_strong=sum(1 for a in un_h if fl[a]["out_d"] >= 100),
                **_axes(verdict))


SPEC["T2-35"] = _check_t2_35


def _check_t2_36():
    """Same name, different legal entity: the named-entity table on an exact cex_name match."""
    a = ADDRS("T2-36")[0]; claim = _claim_name("T2-36"); L = _labels([a]).get(a); fl = _flow([a])[a]
    nm = _named(a, claim)
    return dict(sup=nm["support"], against=nm["against"], cex_name=L["cex_name"], owner_key=L["owner_key"],
                in_cex_list=bool(L["in_cex_addresses"]), sweep=fl["sweep"], in_d=fl["in_d"], out_d=fl["out_d"],
                substring_match=(claim.casefold() in L["cex_name"].casefold()),
                claim_verdict=nm["claim_verdict"], label_status=nm["label_status"])


SPEC["T2-36"] = _check_t2_36


def _check_t2_37():
    """Label name vs ledger flow: the name verdict uses the proven label (cex_name) only; counterparty counts are evidence fields."""
    a = ADDRS("T2-37")[0]; pk = re.search(r"owner key is `([^`]+)`", QTEXT("T2-37")).group(1)
    claim = _claim_name("T2-37"); e = E()
    ins = e.filter(pc.equal(e["t"], a))["f"].to_pylist(); outs = e.filter(pc.equal(e["f"], a))["t"].to_pylist()
    L = _labels(ins + outs + [a]); nm = _named(a, claim); fl = _flow([a])[a]
    return dict(from_k=sum(1 for x in ins if L.get(x, {}).get("owner_key") == pk),
                to_k=sum(1 for x in outs if L.get(x, {}).get("owner_key") == pk),
                sup=nm["support"], against=nm["against"], unlabeled_in=sum(1 for x in ins if x not in L),
                cex_name=L[a]["cex_name"], owner_key=L[a]["owner_key"], in_d=fl["in_d"], out_d=fl["out_d"], sweep=fl["sweep"],
                claim_verdict=nm["claim_verdict"], label_status=nm["label_status"])


SPEC["T2-37"] = _check_t2_37


def _check_t2_38():
    """Compound claim: judge exchange control per member of U, combine over the set (in scope), then with completeness (out of scope)."""
    t = pq.read_table(L4P, columns=["address", "in_w26", "cex_name"], filters=[("cex_name", "=", "OKX")])
    U = sorted(r["address"] for r in t.to_pylist() if r["in_w26"])
    J = _judge(U); vs = [J[a]["verdict"] for a in U]
    part = "contradicted" if "contradicted" in vs else ("supported" if all(v == "supported" for v in vs) else "indeterminate")
    scope = _scope("T2-38")
    verdict = "contradicted" if part == "contradicted" else ("out_of_scope" if scope != "none" else part)
    return dict(n_addresses=len(U), all_okx=t.num_rows, members_supported=vs.count("supported"),
                members_contradicted=vs.count("contradicted"), members_indeterminate=vs.count("indeterminate"),
                scope_type=scope, in_scope_verdict=part, **_axes(verdict))


SPEC["T2-38"] = _check_t2_38


def _check_t2_39():
    """Listed as exchange and category in neither vocabulary -> exchange role (other_role false) -> silver."""
    a = ADDRS("T2-39")[0]; x = _judge([a])[a]
    return dict(fam=x["fam"], sweep=x["sweep"], in_d=x["in_d"], out_d=x["out_d"],
                category_in_other_vocab=(x["label"] or {}).get("owner_category") in OTHER, **_axes(x["verdict"]), **_lab_fields(x))


SPEC["T2-39"] = _check_t2_39


def _check_t2_40():
    A = ADDRS("T2-40"); J = _judge(A)
    return dict(fam_a=J[A[0]]["fam"], fam_b=J[A[1]]["fam"], sweep_a=J[A[0]]["sweep"], sweep_b=J[A[1]]["sweep"],
                in_a=J[A[0]]["in_d"], in_b=J[A[1]]["in_d"], out_a=J[A[0]]["out_d"], out_b=J[A[1]]["out_d"],
                member_verdict={a: J[a]["verdict"] for a in A},
                **_axes("contradicted" if any(J[a]["verdict"] == "contradicted" for a in A) else
                        "supported" if all(J[a]["verdict"] == "supported" for a in A) else "indeterminate"))


SPEC["T2-40"] = _check_t2_40
