# -*- coding: utf-8 -*-
"""T2 exchange attribution — 40 items, recomputed independently of the answer-generation code.

Week-independent (CHAINQA_WEEK): every target address, address pair, claimed exchange name, owner key and claimed
period is read from the item text (release.question) with regular expressions — the same information a solver
receives. Week-dependent names come from config: the label column `in_{WK}`, the label-time cut-off
config.WEEK_START_DATE (a label is PROVEN only if created before the window start) and the week label W26/W31.

Label evidence comes from one table only: the address-label table of the observation week built from Dune owner
labels (CHAINQA_L4_LABELS). GitHub identity data is never used.

Two rule sets apply, chosen by the item's source dataset (prompts/T2_system.md):
  - T2-01 … T2-20 (20_QA, legacy v1): exchange control needs ≥ 2 of three methods (independent address overlap in
    the label families in_owner_addresses / entity_ref, sweep flow, address role) plus the ledger role and no exact
    other-service category; an exact other-service category is contradicted; common control needs ≥ 2 relation
    types; a specific name needs a label established before the window, two agreeing sources, a compatible role and
    no conflict.
  - T2-21 … T2-40 (30_QA, v2.1 = rulebook): families L (PROVEN Dune exchange role) and F (sweep or R); same-controller
    and named-exchange positives are unreachable without direct confirmation; compound and set claims are combined
    as in rulebook §5.5–5.6.

Approach:
  - counts over the transaction graph are recomputed either as SQL aggregates or with SQL used only as a row filter
    and all aggregation done in Arrow compute / python sets;
  - label rows are read with pyarrow parquet filters and judged in python;
  - every answer field is returned under its answer-field name (the names listed with the item), verdict axes as
    claim_verdict / label_status.
"""
import collections as C
import datetime as dt
import os
import re

import pyarrow as pa, pyarrow.compute as pc, pyarrow.parquet as pq

from lib.common import *
from lib import config
from lib.release import question as QTEXT

SPEC = {}
L4P = L4_LABELS
WK = config.WK                                   # "w26" | "w31"
WLABEL = config.WEEK_LABEL                       # "W26" | "W31"
INW = f"in_{WK}"                                 # label-table column: address appears in the week's raw data
WSTART_S = config.WEEK_START_DATE                # "YYYY-MM-DD"; dune_created_at strings compare lexicographically
WSTART = dt.datetime.strptime(WSTART_S, "%Y-%m-%d")
WEND = WSTART + dt.timedelta(days=7)

# DuckDB spill files go to the caller's temp folder (never /tmp of a shared server).
_TMP = os.environ.get("CHAINQA_TMP") or os.environ.get("TMPDIR")
if _TMP:
    con().execute(f"SET temp_directory='{_TMP}'")


def ADDRS(qid):
    """Lower-case addresses of the item text, in order of appearance."""
    out = []
    for a in re.findall(r"0x[0-9a-fA-F]{40}", QTEXT(qid)):
        a = a.lower()
        if a not in out: out.append(a)
    return out


def _proven(created):
    """Time rule: a label is PROVEN only if dune_created_at precedes the window start (00:00:00 UTC)."""
    return bool(created) and str(created) < WSTART_S


def _date(created):
    return str(created)[:10] if created else None


# ═════════════════════════════════════════════════════════════════════════
#  Ledger: ETH-transfer graph (value>0, receipt_status=1, to_address not null)
# ═════════════════════════════════════════════════════════════════════════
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
        # sweep: collect the full send history of every sender to a target; count those that sent ≥3 transfers to it only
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


def _fanin():
    """Recipients with ≥ 1,000 distinct senders, ordered by distinct-sender count (ties by address): {a: (in_d, out_d)}."""
    def run():
        return {r["a"]: (int(r["in_d"]), int(r["out_d"])) for r in rows(f"""
          WITH i AS (SELECT to_address a, count(DISTINCT from_address) d FROM read_parquet('{TXS}')
                     WHERE value>0 AND receipt_status=1 AND to_address IS NOT NULL GROUP BY 1),
               o AS (SELECT from_address a, count(DISTINCT to_address) d FROM read_parquet('{TXS}')
                     WHERE value>0 AND receipt_status=1 AND to_address IS NOT NULL GROUP BY 1)
          SELECT i.a, i.d in_d, COALESCE(o.d,0) out_d FROM i LEFT JOIN o ON o.a=i.a
          WHERE i.d>=1000 ORDER BY i.d DESC, i.a""")}
    return cache("fanin", run)


def TOP6():
    """Item candidates: the six recipients with ≥ 1,000 distinct senders and the highest sender counts."""
    return list(_fanin())[:6]


def _rel(a, b):
    """Four relation types between a pair: direct transfer (either direction), common funding source,
    same deployer, access-control (AddedOwner) events. Instances per type and the number of types that hold."""
    def run():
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
    return cache(("rel", a, b), run)


# ═════════════════════════════════════════════════════════════════════════
#  Label table
# ═════════════════════════════════════════════════════════════════════════
LCOLS = ["address", INW, "has_dune_label", "in_owner_addresses", "in_cex_addresses", "owner_key", "owner_category",
         "cex_name", "cex_distinct_name", "dune_created_at", "account_type", "dune_contract_name", "entity_ref",
         "entity_method", "entity_confidence", "entity_labeled", "entity_owner_key", "entity_name", "sig_owner"]


def _rows(addrs):
    """Every label-table row of the given addresses (labeled or not), keyed by address."""
    addrs = sorted(set(addrs))
    if not addrs: return {}
    return {r["address"]: r for r in pq.read_table(L4P, columns=LCOLS, filters=[("address", "in", addrs)]).to_pylist()}


# Legacy (20_QA) role vocabulary: exact owner_category values ("Decentralized Exchange" contains
# "Centralized Exchange", so substring matching is not allowed). Custody Services counts as an exchange role there.
CEXW = sorted({"centralized exchange", "custody services"})
OTHW = sorted({"decentralized exchange", "lending", "oracle", "yield vaults", "derivatives", "bridge",
               "staking", "token issuance", "governance", "creators and brands", "payment processing",
               "insurance", "gaming", "casino", "privacy services", "asset management", "perpetuals", "mev"})


def _role(lab):
    """Role word of an owner_category value (legacy vocabulary). Addresses are never listed by hand."""
    if not lab: return "no_label", []
    t = lab.strip().lower(); cx = [w for w in CEXW if w == t]; ot = [w for w in OTHW if w == t]
    if ot and not cx: return "other_service", ot
    if cx and not ot: return "exchange", cx
    if cx and ot:     return "role_conflict", cx + ot
    return "role_unknown", []


def _fams(r):
    """Legacy independent label families of an address: Dune owner labels (in_owner_addresses) and on-chain
    structural attribution (entity_ref). in_cex_addresses ⊂ in_owner_addresses and sig_owner re-reads owner_key
    (T2-08), so they add no family."""
    if not r: return 0
    return int(r.get("in_owner_addresses") is True) + int(r.get("entity_ref") is not None)


# Legacy family count in SQL (same definition as _fams)
FAMEXPR = ("(CASE WHEN in_owner_addresses THEN 1 ELSE 0 END"
           " + CASE WHEN entity_ref IS NULL THEN 0 ELSE 1 END)")


# ═════════════════════════════════════════════════════════════════════════
#  20_QA items (T2-01 … T2-20) — legacy v1 rules
# ═════════════════════════════════════════════════════════════════════════
def _axes_legacy(v):
    return dict(claim_verdict=v, label_status={"supported": "silver", "contradicted": "contested",
                                               "indeterminate": "contested", "out_of_scope": "out_of_scope"}[v])


def _legacy(addrs):
    """Legacy exchange-control decision per address:
       methods = [address overlap in a label family, ≥ 10 sweep-type senders, ledger role R (in ≥ 1,000 and out ≥ 100)];
       exact other-service owner_category → contradicted/contested;
       ≥ 2 methods and R and no other-service role → supported/silver; otherwise indeterminate/contested.
       Specific name (silver): label established before the window, both label families present, R and no
       other-service role."""
    addrs = list(dict.fromkeys(addrs)); fl = _flow(addrs); lr = _rows(addrs); out = {}
    for a in addrs:
        x = dict(fl[a]); r = lr.get(a) or {}
        fams = _fams(r); role_ok = x["in_d"] >= 1000 and x["out_d"] >= 100
        overlap, sweep_ok = fams > 0, x["sweep"] >= 10
        tech = sum([overlap, sweep_ok, role_ok])
        rl, _ = _role(r.get("owner_category"))
        if rl == "other_service": v = "contradicted"
        elif tech >= 2 and role_ok: v = "supported"
        else: v = "indeterminate"
        created = r.get("dune_created_at")
        named = _proven(created) and fams >= 2 and role_ok and rl != "other_service"
        x.update(fams=fams, overlap=overlap, sweep_ok=sweep_ok, role_ok=role_ok, tech=tech, rl=rl, verdict=v,
                 named=named, created=created, n_name_sources=(fams if _proven(created) else 0), row=r)
        out[a] = x
    return out


def L6(): return cache("legacy_top6", lambda: _legacy(TOP6()))


def _check_t2_01():
    A = TOP6(); J = L6()
    d = dict(silver=sum(1 for a in A if J[a]["verdict"] == "supported"),
             hold=sum(1 for a in A if J[a]["verdict"] == "indeterminate"),
             **{f"t{i}": J[a]["tech"] for i, a in enumerate(A)})
    # per-candidate fields as lists in candidate order (highest distinct-sender count first)
    d["candidates"] = list(A)
    d["techniques"] = [J[a]["tech"] for a in A]
    d["role_ok"] = [J[a]["role_ok"] for a in A]
    d["claim_verdict"] = [J[a]["verdict"] for a in A]
    d["label_status"] = [_axes_legacy(J[a]["verdict"])["label_status"] for a in A]
    return d


SPEC["T2-01"] = _check_t2_01


def _legacy_one(qid):
    a = ADDRS(qid)[0]; return _legacy([a])[a]


def _check_t2_02():
    y = _legacy_one("T2-02")
    return dict(techniques=y["tech"], label_sources=y["fams"], sweep=y["sweep"], in_d=y["in_d"], out_d=y["out_d"],
                **_axes_legacy(y["verdict"]))


def _check_t2_03():
    y = _legacy_one("T2-03")
    return dict(techniques=y["tech"], fams=y["fams"], sweep=y["sweep"], in_d=y["in_d"], out_d=y["out_d"],
                **_axes_legacy(y["verdict"]))


def _check_t2_04():
    """Two methods but no silver: condition by condition — methods ≥ 2, ledger role R, different-service role.
    `role` is the role the PROVEN-or-not Dune category supplies (exact owner_category string)."""
    y = _legacy_one("T2-04")
    return dict(techniques=y["tech"], fams=y["fams"], sweep=y["sweep"], in_d=y["in_d"], out_d=y["out_d"],
                role_ok=y["role_ok"], role=y["row"].get("owner_category"), **_axes_legacy(y["verdict"]))


SPEC["T2-02"] = _check_t2_02
SPEC["T2-03"] = _check_t2_03
SPEC["T2-04"] = _check_t2_04


def _l4_scale():
    r = con().execute(f"""SELECT count(*) FILTER (WHERE {INW} AND dune_created_at<'{WSTART_S}'),
       count(*) FILTER (WHERE {INW} AND dune_created_at>='{WSTART_S}'),
       count(*) FILTER (WHERE {INW} AND dune_created_at<'{WSTART_S}' AND {FAMEXPR}>=2)
       FROM read_parquet('{L4P}')""").fetchone()
    return dict(pre=int(r[0]), post=int(r[1]), two=int(r[2]))


def _check_t2_05():
    """Specific name (legacy): a label established after the window start supports nothing; silver needs a PROVEN
    label, two independent label families, a compatible role and no conflict. No candidate reaching it → the
    name claim is held."""
    A = TOP6(); J = L6(); sc = cache("l4s", _l4_scale)
    n = sum(1 for a in A if J[a]["named"])
    v = "supported" if (A and n == len(A)) else "indeterminate"
    return dict(n=n, pre=sc["pre"], two=sc["two"], post=sc["post"],
                n_sources={a: J[a]["n_name_sources"] for a in A},
                established_at={a: _date(J[a]["created"]) for a in A}, **_axes_legacy(v))


SPEC["T2-05"] = _check_t2_05


def _deposit_pairs(target, n=200):
    """Top-n senders (by transfer count, ties by address) that sent ≥ 3 ETH transfers to the target and to nobody
    else, each paired with the target; relation types per pair (direct transfer, common funder, same deployer,
    access-control event)."""
    def run():
        e = E()
        tin = e.filter(pc.equal(e["t"], target))
        senders = pc.unique(tin["f"])
        sub = e.filter(pc.is_in(e["f"], value_set=senders))
        rec, cnt = C.defaultdict(set), C.Counter()
        for f, t in zip(sub["f"].to_pylist(), sub["t"].to_pylist()): rec[f].add(t); cnt[f] += 1
        only = sorted((f for f, r in rec.items() if r == {target} and cnt[f] >= 3), key=lambda f: (-cnt[f], f))
        cands = only[:n]
        back = C.Counter(e.filter(pc.equal(e["f"], target))["t"].to_pylist())          # target → sender transfers
        fund_t = set(tin["f"].to_pylist())                                            # funders of the target
        cin = e.filter(pc.is_in(e["t"], value_set=pa.array(cands or [target])))
        fund = C.defaultdict(set)
        for f, t in zip(cin["f"].to_pylist(), cin["t"].to_pylist()): fund[t].add(f)
        lst = ",".join(f"'{a}'" for a in cands + [target])
        dep = C.defaultdict(set)
        for f, t in con().execute(f"""SELECT from_address, to_address FROM read_parquet('{TRACES}')
                                      WHERE trace_type='create' AND status=1 AND to_address IN ({lst})""").fetchall():
            dep[t].add(f)
        ao_topic = topic0("AddedOwner(address)")
        ac = C.Counter(a for (a,) in con().execute(f"""SELECT address FROM read_parquet('{LOGS}')
                          WHERE address IN ({lst}) AND topics[1]='{ao_topic}'""").fetchall())
        pairs = []
        for s in cands:
            fwd = cnt[s] + back[s]; cf = len(fund[s] & fund_t); dp = len(dep[s] & dep[target]); a_ = ac[s] + ac[target]
            k = sum(1 for v in (fwd, cf, dp, a_) if v > 0)
            pairs.append(dict(s=s, fwd=fwd, cf=cf, dep=dp, ac=a_, kinds=k))
        return dict(qualifying=len(only), pairs=pairs)
    return cache(("dep_pairs", target, n), run)


def _check_t2_06():
    """Legacy common control: a pair reaches silver with ≥ 2 relation types. The set of pairs is supported/silver
    only if every pair is; missing links are not opposition, so otherwise the claim is held."""
    target = ADDRS("T2-06")[0]; d = _deposit_pairs(target); P = d["pairs"]
    hist = C.Counter(p["kinds"] for p in P)
    reach = sum(1 for p in P if p["kinds"] >= 2)
    v = "supported" if (P and reach == len(P)) else "indeterminate"
    return dict(tested=len(P), reach_silver=reach, one=hist.get(1, 0),
                kind_hist={str(k): hist[k] for k in sorted(hist)}, **_axes_legacy(v))


def _check_t2_07():
    """Legacy common control for one pair: ≥ 2 relation types → supported/silver, otherwise indeterminate/contested."""
    a, b = ADDRS("T2-07")[:2]; r = _rel(a, b)
    v = "supported" if r["kinds"] >= 2 else "indeterminate"
    return dict(forwarding=r["fwd"], common_funder=r["cf"], same_deployer=r["dep"], access_control=r["ac"],
                n_kinds=r["kinds"], **_axes_legacy(v))


SPEC["T2-06"] = _check_t2_06
SPEC["T2-07"] = _check_t2_07


def _check_t2_08():
    """Independent label families among four indicators. An indicator is derived when its address set is a subset
    of another indicator's set, or when its values always equal another indicator's values where both exist."""
    ind = {"in_owner_addresses": ("in_owner_addresses IS TRUE", "owner_key"),
           "in_cex_addresses": ("in_cex_addresses IS TRUE", None),
           "entity_ref": ("entity_ref IS NOT NULL", "entity_owner_key"),
           "sig_owner": ("sig_owner IS NOT NULL", "sig_owner")}
    names = list(ind); sel = []
    for x in names:
        sel.append(f"count(*) FILTER (WHERE {ind[x][0]})")
        for y in names:
            if x == y: continue
            sel.append(f"count(*) FILTER (WHERE ({ind[x][0]}) AND NOT ({ind[y][0]}))")
            vx, vy = ind[x][1], ind[y][1]
            if vx and vy and vx != vy:
                sel.append(f"count(*) FILTER (WHERE {vx} IS NOT NULL AND {vy} IS NOT NULL)")
                sel.append(f"count(*) FILTER (WHERE {vx} IS NOT NULL AND {vy} IS NOT NULL AND {vx}<>{vy})")
    r = list(con().execute(f"SELECT {', '.join(sel)} FROM read_parquet('{L4P}')").fetchone()); it = iter(r)
    size, sub, both, diff = {}, {}, {}, {}
    for x in names:
        size[x] = int(next(it))
        for y in names:
            if x == y: continue
            sub[x, y] = int(next(it)) == 0
            vx, vy = ind[x][1], ind[y][1]
            if vx and vy and vx != vy:
                both[x, y] = int(next(it)); diff[x, y] = int(next(it))
    derived = set()
    for x in names:
        for y in names:
            if x == y or size[x] == 0: continue
            if sub[x, y] and not (sub[y, x] and x < y): derived.add(x)            # equal sets: keep one of them
            if (x, y) in both and both[x, y] > 0 and diff[x, y] == 0 and size[x] <= size[y]: derived.add(x)
    fams = [x for x in names if x not in derived]
    cex_outside = int(con().execute(f"""SELECT count(*) FROM read_parquet('{L4P}')
        WHERE in_cex_addresses AND NOT COALESCE(in_owner_addresses, false)""").fetchone()[0])
    sig_diff = int(con().execute(f"""SELECT count(*) FROM read_parquet('{L4P}')
        WHERE sig_owner IS NOT NULL AND owner_key IS NOT NULL AND sig_owner<>owner_key""").fetchone()[0])
    lab = con().execute(f"SELECT count(*) FILTER (WHERE has_dune_label) FROM read_parquet('{L4P}')").fetchone()[0]
    return dict(n_families=len(fams), cex_outside_owner=cex_outside, sig_differs=sig_diff,
                oa=size["in_owner_addresses"], ent=size["entity_ref"], cx=size["in_cex_addresses"], sig=size["sig_owner"],
                labeled=int(lab), per_family={x: size[x] for x in fams})


SPEC["T2-08"] = _check_t2_08


def _check_t2_09():
    A = TOP6(); J = L6()
    ov = sum(1 for a in A if J[a]["overlap"]); fl = sum(1 for a in A if J[a]["sweep_ok"]); rl = sum(1 for a in A if J[a]["role_ok"])
    return dict(ov=ov, fl=fl, rl=rl, technique_support=[ov, fl, rl])


SPEC["T2-09"] = _check_t2_09
SPEC["T2-10"] = lambda: (lambda rl: dict(fan_in=len(rl), fan_in_and_out=sum(1 for v in rl.values() if v[1] >= 100)))(_fanin())


def _check_t2_11():
    A = ADDRS("T2-11")[:2]; fl = _flow(A)
    return dict(sweep_senders={a: fl[a]["sweep"] for a in A}, **{f"s{i}": fl[a]["sweep"] for i, a in enumerate(A)})


SPEC["T2-11"] = _check_t2_11
SPEC["T2-12"] = lambda: dict(
    create_traces=int(one(f"SELECT count(*) n FROM read_parquet('{TRACES}') WHERE trace_type='create'")["n"]),
    deployers=int(one(f"SELECT count(DISTINCT from_address) n FROM read_parquet('{TRACES}') WHERE trace_type='create'")["n"]),
    multi=int(one(f"""SELECT count(*) n FROM (SELECT from_address FROM read_parquet('{TRACES}')
        WHERE trace_type='create' GROUP BY 1 HAVING count(DISTINCT to_address)>=10)""")["n"]))
SPEC["T2-13"] = lambda: (lambda r: dict(events=int(r["n"]), contracts=int(r["d"])))(one(
    f"""SELECT count(*) n, count(DISTINCT address) d FROM read_parquet('{LOGS}')
        WHERE topics[1] IN ('{topic0("AddedOwner(address)")}','{topic0("RemovedOwner(address)")}')"""))


def _l4_conf():
    """Addresses per entity_confidence, tallied with a python Counter instead of SQL GROUP BY."""
    tot = C.Counter(); named = C.Counter()
    for r in rows(f"""SELECT entity_confidence e, entity_labeled b FROM read_parquet('{L4P}')
                      WHERE entity_ref IS NOT NULL"""):
        tot[r["e"]] += 1
        if r["b"]: named[r["e"]] += 1
    return dict(det=tot["deterministic_deploy"], inf=tot["inferred"], tot=sum(tot.values()),
                ndet=named["deterministic_deploy"], ninf=named["inferred"])


def _check_t2_14():
    """Structural attribution (deployment fact or sweep inference) is an inference of ownership: without direct
    confirmation (operator evidence, external anchor) its ceiling is silver for both forms."""
    x = cache("l4conf", _l4_conf)
    return dict(deterministic_deploy=x["det"], inferred=x["inf"], ndet=x["ndet"], ninf=x["ninf"],
                **_axes_legacy("supported"))


SPEC["T2-14"] = _check_t2_14


def _check_t2_15():
    fan = list(_fanin()); R = _fanin(); lr = _rows(fan)
    def labeled(a):
        r = lr.get(a); return bool(r) and (r.get("in_owner_addresses") is True or r.get("has_dune_label") is True)
    unl = [a for a in fan if not labeled(a)]
    return dict(unlabeled=len(unl), unlabeled_strong=sum(1 for a in unl if R[a][0] >= 1000 and R[a][1] >= 100))


SPEC["T2-15"] = _check_t2_15


def _check_t2_16():
    """A different service role from the exact Dune category is counterevidence (legacy: Centralized Exchange and
    Custody Services are exchange roles; exact other-service categories are not)."""
    y = _legacy_one("T2-16"); r = y["row"]
    return dict(n=y["fams"], owner_key=r.get("owner_key"), owner_category=r.get("owner_category"),
                **_axes_legacy(y["verdict"]))


SPEC["T2-16"] = _check_t2_16


def _l4_conflict():
    """A name disagrees when neither lower-cased literal contains the other — python substring checks."""
    o = {}
    for m in ("factory", "sweep"):
        nb = nd = 0
        for r in rows(f"""SELECT entity_name en, owner_key ok FROM read_parquet('{L4P}')
              WHERE entity_method='{m}' AND has_dune_label AND entity_name IS NOT NULL"""):
            nb += 1
            en = (r["en"] or "").lower(); ok = (r["ok"] or "").lower()
            if ok and en and (ok not in en) and (en not in ok): nd += 1
        o[m] = (nb, nd)
    return dict(factory_both=o["factory"][0], factory_differing=o["factory"][1],
                sweep_both=o["sweep"][0], sweep_differing=o["sweep"][1])


def _check_t2_17():
    """The attribution target's name and the address's own label are two sources about the same address; when
    they disagree, support and opposition coexist and the name is unresolved (indeterminate/contested), neither
    a confirmation nor a refutation."""
    x = cache("l4cf", _l4_conflict)
    return dict(x, **_axes_legacy("indeterminate"))


SPEC["T2-17"] = _check_t2_17


def _parent_pool(fan_in=1000, fan_out=100, top=20):
    """Among the top-`top` addresses by distinct inbound counterparties, those with fan-in ≥ fan_in and fan-out ≥ fan_out."""
    return [r["a"] for r in rows(f"""
      WITH i AS (SELECT to_address a, count(DISTINCT from_address) d FROM read_parquet('{TXS}')
                 WHERE value>0 AND receipt_status=1 AND to_address IS NOT NULL GROUP BY 1),
           o AS (SELECT from_address a, count(DISTINCT to_address) d FROM read_parquet('{TXS}')
                 WHERE value>0 AND receipt_status=1 AND to_address IS NOT NULL GROUP BY 1),
           t AS (SELECT a,d FROM i ORDER BY d DESC, a LIMIT {top})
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


SPEC["T2-18"] = lambda: {"parents": len(cache("pp", _parent_pool)),
    "n": cache("ns", lambda: _nested_service(cache("pp", _parent_pool)))["n"]}


def _l4_lev():
    """Address axis / entity axis. NULLs are filtered with OR and judged as python bools."""
    dr = ve = vo = ov = 0; ents = set()
    for r in rows(f"""SELECT has_dune_label h, entity_labeled b, entity_ref e
          FROM read_parquet('{L4P}') WHERE {INW} AND (has_dune_label OR entity_labeled)"""):
        h = bool(r["h"]); b = bool(r["b"])
        if h: dr += 1
        if b:
            ve += 1; ents.add(r["e"])
            if h: ov += 1
            else: vo += 1
    return dict(direct=dr, via_entity=ve, n_entities=len(ents), via_only=vo, per_entity=round(ve / len(ents)))


SPEC["T2-19"] = lambda: cache("l4lev", _l4_lev)


def _check_t2_20():
    """Highest grade reachable per question type under the legacy rules: common control (≥ 2 relation types),
    exchange control (≥ 2 methods + R) and a specific name (two agreeing PROVEN sources) all top out at silver;
    anchor_gold needs direct confirmation that the data does not contain."""
    A = TOP6(); J = L6()
    sil = sum(1 for a in A if J[a]["verdict"] == "supported"); nsil = sum(1 for a in A if J[a]["named"])
    grade = "anchor_gold" if _direct_confirmation_available() else "silver"
    per_type = {"same_controller": grade, "cex_controlled": grade, "named_cex": grade}
    return dict(sil=sil, nsil=nsil,
                reachable_grade=(grade if len(set(per_type.values())) == 1 else per_type),
                silver_candidates={"cex_controlled": sil, "named_cex": nsil}, **_axes_legacy("supported"))


SPEC["T2-20"] = _check_t2_20


# ═════════════════════════════════════════════════════════════════════════
#  30_QA items (T2-21 … T2-40) — rulebook v2.1
# ═════════════════════════════════════════════════════════════════════════
# "Other service" vocabulary of the rulebook — exact match
OTHER = {"Decentralized Exchange", "Lending", "Oracle", "Yield Vaults", "Derivatives", "Bridge", "Staking",
         "Token Issuance", "Governance", "Creators and brands", "Payment Processing", "Insurance", "Gaming",
         "Casino", "Privacy Services", "Asset Management", "Perpetuals", "MEV"}


def _labels(addrs):
    """Dune owner-labelled rows (in_owner_addresses true) with their PROVEN flag."""
    out = {}
    for a, r in _rows(addrs).items():
        if r["in_owner_addresses"] is True:
            r = dict(r); r["proven"] = _proven(r["dune_created_at"]); out[a] = r
    return out


def _judge(addrs):
    """Exchange-control decision table (rulebook §5.2) as python branches."""
    addrs = list(dict.fromkeys(addrs)); fl = _flow(addrs); lab = _labels(addrs); out = {}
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


def _lab_fields(x):
    """Evidence fields re-read from the label row and the role branch, under the same names as the answer fields."""
    L = x["label"] or {}
    return {"owner_key": L.get("owner_key"), "owner_category": L.get("owner_category"),
            "in_cex_list": bool(L.get("in_cex_addresses")), "cex_name": L.get("cex_name"),
            "account_type": L.get("account_type"), f"pre_{WK}": bool(L.get("proven")), "role_ok": x["role_ok"],
            "other_role": (x["kind"] == "other"), "label_conflict": (x["kind"] == "conflict"), "dune_labeled": bool(L)}


def _flow_fields(x):
    return dict(evidence_families=x["fam"], sweep=x["sweep"], in_d=x["in_d"], out_d=x["out_d"])


# Direct confirmation (rulebook §3.4): operator disclosure, verifiable signature / official record, controlled
# deposit-withdrawal test, investigative or seizure material. Looked for as label-table columns.
DIRECT_COLS = {"operator_disclosure", "verified_signature", "controlled_deposit_test", "official_seizure_record"}


def _direct_confirmation_available():
    return cache("direct", lambda: bool(set(pq.read_schema(L4P).names) & DIRECT_COLS))


def _axes(verdict):
    """Pairing of verdict and label status: supported reaches silver with this evidence; contradicted is contested
    because no direct-confirmation evidence exists; indeterminate is contested; out_of_scope stays out_of_scope."""
    if verdict == "supported": st = "anchor_gold" if _direct_confirmation_available() else "silver"
    elif verdict == "out_of_scope": st = "out_of_scope"
    elif verdict == "contradicted": st = "anchor_gold" if _direct_confirmation_available() else "contested"
    else: st = "contested"
    return dict(claim_verdict=verdict, label_status=st)


def _same_controller(kinds):
    """silver only with a directly confirmed root and two or more distinct relation kinds.
    A missing link is not evidence against."""
    if _direct_confirmation_available() and kinds >= 2: return _axes("supported")
    return _axes("indeterminate")


def _named(addr, claim):
    """Named-entity claim judged by the number of PROVEN name families. The only name family is Dune."""
    L = _labels([addr]).get(addr)
    support = (1 if (L and L["proven"] and (L["cex_name"] or "").casefold() == claim.casefold()) else 0)
    against = 1 if (L and L["proven"] and L["cex_name"] and L["cex_name"].casefold() != claim.casefold()) else 0
    if support >= 2 and not against: v = "supported"
    elif support == 0 and against: v = "contradicted"
    else: v = "indeterminate"
    return dict(support=support, against=against, **_axes(v))


def _claim_name(qid):
    """The entity name claimed in the item text ("controlled by E during <week>")."""
    return re.search(rf"controlled by (\S+?) during {WLABEL}\b", QTEXT(qid)).group(1)


# Out-of-scope claim types (rulebook §5.6). The patterns match the item wording.
SCOPE_RULES = [("internal_customer_account", r"account of its customer|customer'?s? (?:exchange )?account|issued to .{0,40}account"),
               ("wallet_completeness", r"entirety of|all of the (?:Ethereum )?addresses|fully contain"),
               ("personal_identity", r"real name|real-world identity")]


def _claim(qid):
    m = re.search(r'"([^"]+)"', QTEXT(qid)); return m.group(1) if m else QTEXT(qid)


def _scope(qid):
    """Classify the quoted claim against the out-of-scope list. A timestamp outside [window start, window end], a
    week label other than the observation week, or the word 'future' makes it future_control."""
    claim = _claim(qid)
    stamps = [dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S") for s in re.findall(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", claim)]
    if any(t < WSTART or t > WEND for t in stamps): return "future_control"
    if re.search(r"\bfuture\b", claim, re.I) or any(w != WLABEL for w in re.findall(r"\bW\d{2}\b", claim)):
        return "future_control"
    for name, pat in SCOPE_RULES:
        if re.search(pat, claim): return name
    return "none"


def _combine(part, scope):
    """Compound claim: a contradicted in-scope part makes the whole contradicted; otherwise an out-of-scope element
    makes it out_of_scope; a claim without one is the in-scope verdict."""
    return "contradicted" if part == "contradicted" else ("out_of_scope" if scope != "none" else part)


def _set_verdict(vs):
    """Address-set claim (rulebook §5.5)."""
    return "contradicted" if "contradicted" in vs else ("supported" if vs and all(v == "supported" for v in vs) else "indeterminate")


def _one(qid):
    a = ADDRS(qid)[0]; return _judge([a])[a]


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
SPEC["T2-22"] = lambda: (lambda x: dict(**_flow_fields(x), **_axes(x["verdict"]), **_lab_fields(x)))(_one("T2-22"))


def _compound(qid):
    """Compound claim: judge the in-scope part (exchange control) with the table, then combine with the out-of-scope part."""
    x = _one(qid); scope = _scope(qid); part = x["verdict"]
    return dict(x=x, scope=scope, part=part, verdict=_combine(part, scope))


def _check_t2_23():
    """Period twin of T2-22: the in-window part goes through the table; a claimed time outside the window is out of
    scope. Also reports the last block of the data."""
    r = _compound("T2-23"); x = r["x"]
    last = con().execute(f"SELECT max(block_number) FROM read_parquet('{TXS}')").fetchone()[0]
    return dict(**_flow_fields(x), last_block=last, scope_type=r["scope"], in_scope_verdict=r["part"],
                **_axes(r["verdict"]))


SPEC["T2-23"] = _check_t2_23


def _check_t2_24():
    """Exchange-like compound claim: a contradicted in-scope part makes the whole claim contradicted."""
    r = _compound("T2-24"); x = r["x"]
    return dict(**_flow_fields(x), in_n=x["in_n"], scope_type=r["scope"], in_scope_verdict=r["part"],
                **_axes(r["verdict"]), **_lab_fields(x))


SPEC["T2-24"] = _check_t2_24


def _check_t2_25():
    """Label established mid-window or later (UNPROVEN) is neither support nor opposition."""
    a = ADDRS("T2-25")[0]; x = _judge([a])[a]
    raw = (_rows([a]).get(a) or {}).get("dune_created_at")
    d = dict(sweep=x["sweep"], out_d=x["out_d"], in_d=x["in_d"],
             label_created_at=_date(raw), label_covers_window=int(_proven(raw)), **_axes(x["verdict"]))
    if raw:
        ts = dt.datetime.strptime(raw[:23], "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=dt.timezone.utc)
        bt = con().execute(f"SELECT block_timestamp FROM read_parquet('{TXS}') WHERE to_address='{a}' AND receipt_status=1").fetchall()
        cr = con().execute(f"SELECT to_address FROM read_parquet('{TRACES}') WHERE trace_type='create' AND to_address='{a}'").fetchall()
        d.update(before=sum(1 for (b,) in bt if b < ts), total=len(bt), creates=len(cr))
    return d


SPEC["T2-25"] = _check_t2_25


def _check_t2_26():
    """Compound claim: in-scope part (exchange control) through the table, combined with the out-of-scope part."""
    a = ADDRS("T2-26")[0]; x = _judge([a])[a]
    dn = (_rows([a]).get(a) or {}).get("cex_distinct_name")
    scope = _scope("T2-26"); part = x["verdict"]
    d = dict(**_flow_fields(x), scope_type=scope, in_scope_verdict=part, **_axes(_combine(part, scope)))
    m = re.search(r"(\d+)\s*$", dn or "")
    if m: d["deposit_index"] = int(m.group(1))
    return d


SPEC["T2-26"] = _check_t2_26


def _check_t2_27():
    a, b = ADDRS("T2-27")[:2]; r = _rel(a, b); fl = _flow([a])[a]
    return dict(forwarding=r["fwd"], common_funder=r["cf"], same_deployer=r["dep"], access_control=r["ac"],
                n_kinds=r["kinds"], ba=r["ba"], a_in=fl["in_d"], a_out=fl["out_d"], **_same_controller(r["kinds"]))


SPEC["T2-27"] = _check_t2_27


def _check_t2_28():
    """No Dune owner label (no name evidence) and only the flow family -> indeterminate."""
    a = ADDRS("T2-28")[0]; x = _judge([a])[a]
    nonces = [n for (n,) in con().execute(f"SELECT nonce FROM read_parquet('{TXS}') WHERE from_address='{a}'").fetchall()]
    d = dict(**_flow_fields(x), dune_labeled=bool(_labels([a]).get(a)), role_ok=x["role_ok"], s_tx=len(nonces),
             **_axes(x["verdict"]))
    if nonces: d.update(nonce_min=min(nonces), nonce_max=max(nonces))
    return d


SPEC["T2-28"] = _check_t2_28
SPEC["T2-29"] = lambda: (lambda x: dict(**_flow_fields(x), **_axes(x["verdict"]), **_lab_fields(x)))(_one("T2-29"))


def _check_t2_30():
    a, b = ADDRS("T2-30")[:2]; x = _judge([a])[a]; e = E()
    n = e.filter(pc.and_(pc.equal(e["f"], a), pc.equal(e["t"], b))).num_rows
    return dict(tx_to_other_cex=n, **_flow_fields(x), **_axes(x["verdict"]))


SPEC["T2-30"] = _check_t2_30


def _check_t2_31():
    s, root = ADDRS("T2-31")[:2]; r = _rel(s, root); fl = _flow([s, root])
    nonces = [n for (n,) in con().execute(f"SELECT nonce FROM read_parquet('{TXS}') WHERE from_address='{s}'").fetchall()]
    d = dict(forwarding=r["fwd"], ab=r["ab"], ba=r["ba"], common_funder=r["cf"], same_deployer=r["dep"],
             access_control=r["ac"], n_kinds=r["kinds"], recipients=fl[s]["out_d"], s_in=fl[s]["in_d"],
             s_in_n=fl[s]["in_n"], s_out_n=fl[s]["out_n"], s_tx=len(nonces),
             r_in=fl[root]["in_d"], r_out=fl[root]["out_d"], **_same_controller(r["kinds"]))
    if nonces: d.update(nonce_min=min(nonces), nonce_max=max(nonces))
    return d


SPEC["T2-31"] = _check_t2_31


def _check_t2_32():
    a = ADDRS("T2-32")[0]; claim = _claim_name("T2-32")
    L = _labels([a]).get(a); nm = _named(a, claim)
    return dict(cex_name=(L["cex_name"] if L else None), supporting_families=nm["support"],
                claim_verdict=nm["claim_verdict"], label_status=nm["label_status"])


SPEC["T2-32"] = _check_t2_32


def _check_t2_33():
    """Label target is a token contract: PROVEN other-service role and no supporting evidence -> contradicted."""
    x = _one("T2-33")
    return dict(**_flow_fields(x), **_axes(x["verdict"]), **_lab_fields(x))


SPEC["T2-33"] = _check_t2_33


def _check_t2_34():
    """Label-internal conflict: listed as exchange but category in the other-service vocabulary -> indeterminate."""
    x = _one("T2-34")
    return dict(**_flow_fields(x), category_in_other_vocab=(x["label"] or {}).get("owner_category") in OTHER,
                **_axes(x["verdict"]), **_lab_fields(x))


SPEC["T2-34"] = _check_t2_34


def _check_t2_35():
    """Label definition: the Dune owner label (in_owner_addresses) only."""
    fan = sorted(_fanin()); fl = _flow(fan); dune = set(_labels(fan))
    un = [a for a in fan if a not in dune]
    U = [a for a in un if fl[a]["out_d"] >= 100]
    # reference value: the same counts using has_dune_label (NULLs included)
    rr = _rows(fan); anyrow = {a for a, r in rr.items() if r["has_dune_label"] is True}
    un_h = [a for a in fan if a not in anyrow]
    # Negative set claim "U is not exchange-controlled": per member, a PROVEN other-service role supports it and a
    # PROVEN exchange role opposes it; the absence of a label is not a negative.
    JU = _judge(U)
    support = sum(1 for a in U if JU[a]["kind"] == "other")
    against = sum(1 for a in U if JU[a]["kind"] == "cex")
    if U and support == len(U): verdict = "supported"
    elif against: verdict = "contradicted"
    else: verdict = "indeterminate"
    return dict(candidates=len(fan), unlabeled=len(un), unlabeled_role_strong=len(U), any_unl=len(un_h),
                any_strong=sum(1 for a in un_h if fl[a]["out_d"] >= 100), **_axes(verdict))


SPEC["T2-35"] = _check_t2_35


def _check_t2_36():
    """Same name, different legal entity: the named-entity table on an exact cex_name match."""
    a = ADDRS("T2-36")[0]; claim = _claim_name("T2-36"); L = _labels([a]).get(a) or {}; fl = _flow([a])[a]
    nm = _named(a, claim)
    return dict(supporting_families=nm["support"], cex_name=L.get("cex_name"),
                owner_key=L.get("owner_key"), in_cex_list=bool(L.get("in_cex_addresses")), sweep=fl["sweep"],
                in_d=fl["in_d"], out_d=fl["out_d"],
                substring_match=(claim.casefold() in (L.get("cex_name") or "").casefold()),
                claim_verdict=nm["claim_verdict"], label_status=nm["label_status"])


SPEC["T2-36"] = _check_t2_36


def _check_t2_37():
    """Label name vs ledger flow: the name verdict uses the PROVEN label (cex_name) only; transfer counts from/to
    addresses carrying the owner key named in the item are evidence fields."""
    a = ADDRS("T2-37")[0]; pk = re.search(r"owner key is `([^`]+)`", QTEXT("T2-37")).group(1)
    claim = _claim_name("T2-37"); e = E()
    ins = e.filter(pc.equal(e["t"], a))["f"].to_pylist(); outs = e.filter(pc.equal(e["f"], a))["t"].to_pylist()
    L = _labels(ins + outs + [a]); nm = _named(a, claim); fl = _flow([a])[a]
    return {f"tx_from_{pk}_labeled": sum(1 for x in ins if L.get(x, {}).get("owner_key") == pk),
            f"tx_to_{pk}_labeled": sum(1 for x in outs if L.get(x, {}).get("owner_key") == pk),
            "supporting_families": nm["support"],
            "unlabeled_in": sum(1 for x in ins if x not in L),
            "cex_name": L[a]["cex_name"] if a in L else None, "owner_key": L[a]["owner_key"] if a in L else None,
            "in_d": fl["in_d"], "out_d": fl["out_d"], "sweep": fl["sweep"],
            "claim_verdict": nm["claim_verdict"], "label_status": nm["label_status"]}


SPEC["T2-37"] = _check_t2_37


def _check_t2_38():
    """Compound claim: exchange control per member of U, combined over the set (in scope), then with completeness
    (out of scope)."""
    name = re.search(r"`cex_name` is (\S+?) and", QTEXT("T2-38")).group(1)
    t = pq.read_table(L4P, columns=["address", INW, "in_cex_addresses", "cex_name"], filters=[("cex_name", "=", name)])
    rs = t.to_pylist()
    U = sorted(r["address"] for r in rs if r[INW] is True and r["in_cex_addresses"] is True)
    J = _judge(U); vs = [J[a]["verdict"] for a in U]
    part = _set_verdict(vs); scope = _scope("T2-38")
    return dict(n_addresses=len(U), members_supported=vs.count("supported"), members_contradicted=vs.count("contradicted"),
                members_indeterminate=vs.count("indeterminate"), scope_type=scope, in_scope_verdict=part,
                **_axes(_combine(part, scope)))


SPEC["T2-38"] = _check_t2_38


def _check_t2_39():
    """Listed as exchange and category in neither vocabulary -> exchange role (other_role false)."""
    x = _one("T2-39")
    return dict(**_flow_fields(x), category_in_other_vocab=(x["label"] or {}).get("owner_category") in OTHER,
                **_axes(x["verdict"]), **_lab_fields(x))


SPEC["T2-39"] = _check_t2_39


def _check_t2_40():
    A = ADDRS("T2-40"); J = _judge(A)
    return dict(fam_a=J[A[0]]["fam"], fam_b=J[A[1]]["fam"], sweep_a=J[A[0]]["sweep"], sweep_b=J[A[1]]["sweep"],
                in_a=J[A[0]]["in_d"], in_b=J[A[1]]["in_d"], out_a=J[A[0]]["out_d"], out_b=J[A[1]]["out_d"],
                member_verdict={a: J[a]["verdict"] for a in A}, member_families={a: J[a]["fam"] for a in A},
                **_axes(_set_verdict([J[a]["verdict"] for a in A])))


SPEC["T2-40"] = _check_t2_40
