# -*- coding: utf-8 -*-
"""Independent verifier for the 160 benchmark items.

    python verify.py --check      # check IDs and task functions offline
    python verify.py              # all four tasks  -> reports/verify_report.json
    python verify.py T2 T4        # selected tasks  -> reports/verify_T2_T4.json
    python verify.py -o out.json  # explicit output path

Each task module (tasks/t1.py … t4.py) holds a SPEC: item id -> function that recomputes the item from raw data
and returns named values. This runner does not judge the items; it only compares, for every item:

  1. numeric prose check — every int/float the SPEC returns must appear in the item's answer or evidence sentence;
  2. evidence-field check — non-numeric answer fields (bool, category, address) that the SPEC returns under the same
     name must equal the released answer key;
  3. verdict check — for adjudication items, claim_verdict and label_status derived by the SPEC must equal the key;
  4. key coverage — how many numbers of the released answer key occur among the recomputed values;
  5. numeric-field check (W31 build, 2026-11-12) — numeric answer fields the SPEC returns under the same name must
     equal the key (W31 runs also read the construction-evidence numbers file as prose for check 1).

An item is `match` when checks 1–3 and 5 find no disagreement. Check 4 reports numeric coverage separately.
The report lists missing verdicts and non-numeric evidence fields.
"""
import argparse
import importlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from lib import release  # noqa: E402

TASKS = ("T1", "T2", "T3", "T4")
VERIFIER = "chainqa-independent-verifier"
# Task modules must not touch the answer side of the release.
FORBIDDEN_IN_TASKS = ("answer_key", "answer_text", "answer_json", "validation_json", "ChainQABench_160_answer_key",
                      "field_tolerance", "item_tolerance",
                      # W31 build (paperA/50_QA_w31): construction side, case records and template cards are off limits too
                      "evidence_values", "construction", "cases_t", "00_template_cards", "03_build", "registry_w",
                      "cards_all", "_answer_key")


def load(tasks):
    spec = {}
    for t in tasks:
        name = f"tasks.{t.lower()}"
        src = open(os.path.join(HERE, "tasks", f"{t.lower()}.py"), encoding="utf-8").read()
        bad = [w for w in FORBIDDEN_IN_TASKS if w in src]
        if bad:
            raise SystemExit(f"{name} references the answer side of the release: {bad}")
        m = importlib.import_module(name)
        wrong = [q for q in m.SPEC if not q.startswith(f"{t}-")]
        if wrong:
            raise ValueError(f"{name} contains SPEC entries of another task: {wrong}")
        spec.update(m.SPEC)
    return spec


# ── Answer-key coverage ──────────────────────────────────────────────────
def _flat(v, out):
    if isinstance(v, bool): return
    if isinstance(v, (int, float)): out.append(v)
    elif isinstance(v, (list, tuple)):
        for x in v: _flat(x, out)
    elif isinstance(v, dict):
        for x in v.values(): _flat(x, out)


def key_check(key, tol, got):
    """Count the key's numbers that occur among the recomputed values. Fields the SPEC does not cover are
    'not confirmed', not 'conflicting'."""
    want = []; _flat(key, want)
    pool = []; _flat(got, pool)
    def near(x):
        for y in pool:
            if isinstance(x, float) or isinstance(y, float):
                if abs(float(y) - float(x)) <= tol * max(1.0, abs(float(x))): return True
            elif int(y) == int(x): return True
        return False
    hit = [x for x in want if near(x)]
    return dict(numeric=len(want), verified=len(hit), conflict=[])


# ── Numbers in the answer prose ──────────────────────────────────────────
NUM = re.compile(r'-?\d[\d,]*(?:\.\d+)?')


def toks(s):
    s = re.sub(r'0x[0-9a-fA-F]{6,}', ' ', s)
    return {t.replace(",", "") for t in NUM.findall(s)}


def fmt(v):
    o = {str(v)}
    if isinstance(v, bool): return o
    if isinstance(v, int): o.add(f"{v:,}")
    if isinstance(v, float):
        o |= {f"{v:.{d}f}" for d in range(11)}
        if v == int(v): o.add(str(int(v)))
    return o


# ── Verdict axes ─────────────────────────────────────────────────────────
VFIELDS = ("claim_verdict", "label_status")


def _vnorm(x):
    return [str(y).strip().strip("`").casefold() for y in x] if isinstance(x, (list, tuple)) else str(x).strip().strip("`").casefold()


def verdict_check(key, got):
    """None (not an adjudication item) · "missing" (the SPEC derives no verdict) · [] (agree) · [disagreements…]"""
    if not set(VFIELDS) <= set(key): return None
    if not set(VFIELDS) <= set(got): return "missing"
    return [f"{f}={got[f]} != key {key[f]}" for f in VFIELDS if _vnorm(got[f]) != _vnorm(key[f])]


# ── Non-numeric evidence fields ──────────────────────────────────────────
def _nonnum(v):
    """bool · str · lists / dicts made only of bools and strings."""
    if isinstance(v, (bool, str)): return True
    if isinstance(v, list): return bool(v) and all(isinstance(x, (bool, str)) or _nonnum(x) for x in v)
    if isinstance(v, dict): return bool(v) and all(isinstance(x, (bool, str)) or _nonnum(x) for x in v.values())
    return False


def _enorm(x):
    if isinstance(x, bool): return str(x).lower()
    if isinstance(x, (list, tuple)): return [_enorm(y) for y in x]
    if isinstance(x, dict): return {str(k).strip().casefold(): _enorm(y) for k, y in x.items()}
    s = str(x).strip().strip("`").casefold()
    return {"true": "true", "false": "false"}.get(s, s)


def evidence_check(key, got):
    """Compare non-numeric answer fields (other than the verdict axes) with SPEC values of the same name.
    Returns (number of such fields, disagreements, fields the SPEC does not derive)."""
    bad, missing, n = [], [], 0
    both_axes = set(VFIELDS) <= set(key)        # a single verdict axis (T1-11: label_status only) is compared here
    for f, v in key.items():
        if (f in VFIELDS and both_axes) or not _nonnum(v): continue
        n += 1
        if f not in got: missing.append(f); continue
        if _enorm(got[f]) != _enorm(v): bad.append(f"{f}={got[f]} != key {v}")
    return n, bad, missing


def numeric_field_check(key, got, tol):
    """5 (2026-11-12, W31 build): numeric answer fields that the SPEC returns under the same name must equal the key
    (relative tolerance tol for decimals). The prose check alone accepts a number found anywhere in the answer/evidence
    text, so a wrong key value next to a correct evidence value would pass; this closes that gap.
    Returns (number compared, disagreements). On the W26 release all 273 such fields agree."""
    def num(x):
        return isinstance(x, (int, float)) and not isinstance(x, bool)

    def eq(g, v):
        if isinstance(v, float) or isinstance(g, float):
            return abs(float(g) - float(v)) <= tol * max(1.0, abs(float(v)))
        return int(g) == int(v)

    def pairs(g, v, path):
        """Numeric leaves of v with the matching leaf of g (same list length / same dict keys); else nothing."""
        if num(v) and num(g):
            yield path, g, v
        elif isinstance(v, list) and isinstance(g, (list, tuple)) and len(v) == len(g):
            for i, (gx, vx) in enumerate(zip(g, v)):
                yield from pairs(gx, vx, f"{path}[{i}]")
        elif isinstance(v, dict) and isinstance(g, dict):
            gk = {str(k).casefold(): x for k, x in g.items()}
            for k, vx in v.items():
                if str(k).casefold() in gk:
                    yield from pairs(gk[str(k).casefold()], vx, f"{path}.{k}")

    n, bad = 0, []
    for f, v in key.items():
        if f not in got:
            continue
        for path, g, w in pairs(got[f], v, f):
            n += 1
            if not eq(g, w):
                bad.append(f"{path}={g} != key {w}")
    return n, bad


def _values_compared(got):
    return sum(1 for v in got.values() if isinstance(v, (int, float)) and not isinstance(v, bool))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="check item IDs and task functions without reading the snapshot or calling RPC")
    ap.add_argument("tasks", nargs="*", help="subset of T1 T2 T3 T4 (default: all)")
    ap.add_argument("-o", "--out", help="report path (default: reports/verify_<tasks>.json)")
    ap.add_argument("--require-verdict", action="store_true", help="exit 3 when an adjudication item's verdict is not derived")
    ap.add_argument("--require-evidence", action="store_true", help="exit 4 when a non-numeric answer field is not derived")
    mode.add_argument("--from-report", help="re-run only the comparisons on the SPEC values recorded in an earlier report "
                                          "(no recomputation; for runner-side changes)")
    ns = ap.parse_args(sys.argv[1:] if argv is None else argv)
    tasks = tuple(a.upper() for a in ns.tasks) or TASKS
    if set(tasks) - set(TASKS): raise SystemExit(f"tasks must be among {TASKS}: {tasks}")

    if ns.from_report:
        import ast
        prev = json.load(open(ns.from_report, encoding="utf-8"))

        def _lit(s):
            if s.startswith("0x"):          # addresses / hashes stay strings (literal_eval would read them as ints)
                return s
            try: return ast.literal_eval(s)
            except Exception: return s

        def _frozen(rec):
            if rec["status"] in ("error", "no_spec") or rec["computed"] is None:
                def f(): raise RuntimeError(f"recorded status {rec['status']}: {rec['missing']}")
                return f
            vals = {k: _lit(v) for k, v in rec["computed"].items()}
            return lambda: vals
        SPEC = {r["qid"]: _frozen(r) for r in prev["report"] if r["qid"][:2] in tasks}
    else:
        SPEC = load(tasks)
    KEY = release.answer_key()
    qids = release.item_ids(tasks)
    if ns.check:
        for t in dict.fromkeys(tasks):
            expected = {f"{t}-{i:02d}" for i in range(1, 41)}
            for label, items in (("item CSV", qids), ("answer key", KEY), ("task module", SPEC)):
                ids = {q for q in items if q.startswith(t + "-")}
                if ids != expected:
                    raise SystemExit(f"{t} {label}: missing {sorted(expected - ids)}, unexpected {sorted(ids - expected)}")
            if not all(callable(SPEC[q]) and KEY[q] for q in expected):
                raise SystemExit(f"{t}: expected a function and a nonempty reference for each item")
            print(f"{t}: {len(expected)} items linked")
        print("Offline check passed. No reference values were recomputed.")
        return 0

    rep = []; nm = nx = ns_ = 0; nkv = nkt = 0; nkc = []; nvq = nvok = 0; nvmiss = []; nen = 0; nemiss = []; empty = []; nnf = 0
    for qid in qids:
        if qid not in SPEC:
            rep.append(dict(qid=qid, status="no_spec", computed=None, missing=[])); ns_ += 1; continue
        try:
            got = SPEC[qid]()
        except Exception as e:
            rep.append(dict(qid=qid, status="error", computed=None, missing=[f"{type(e).__name__}: {e}"])); nx += 1; continue
        answer, evidence = release.answer_text(qid)
        have = toks(answer) | toks(evidence) | toks(release.evidence_values(qid))
        miss = [f"{k}={v}" for k, v in got.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool) and not (fmt(v) & have)]
        key = KEY.get(qid, {})
        nf_, nb_ = numeric_field_check(key, got, release.item_tolerance(qid))
        miss += nb_; nnf += nf_
        en_, eb_, em_ = evidence_check(key, got)
        nen += en_; miss += eb_; nemiss += [f"{qid}.{x}" for x in em_]
        vc = verdict_check(key, got)
        if vc is not None:
            nvq += 1
            if vc == "missing": nvmiss.append(qid)
            elif vc: miss += vc
            else: nvok += 1
        ok = not miss; nm += ok; nx += not ok
        kc = key_check(key, release.item_tolerance(qid), got); nkv += kc["verified"]; nkt += kc["numeric"]
        if kc["conflict"]: nkc.append(f"{qid}: {kc['conflict']}")
        vcount = _values_compared(got) + (en_ - len(em_)) + (1 if vc not in (None, "missing") else 0)
        if vcount == 0: empty.append(qid)
        rep.append(dict(qid=qid, status="match" if ok else "MISMATCH",
                        computed={k: str(v) for k, v in got.items()}, missing=miss,
                        key_verified=kc["verified"], key_numeric=kc["numeric"], key_conflict=kc["conflict"],
                        verdict_checked=(None if vc is None else vc != "missing"),
                        evidence_fields=en_, evidence_not_derived=em_, values_compared=vcount))
    out = ns.out or os.path.join(HERE, "reports",
                                 "verify_report.json" if tasks == TASKS else f"verify_{'_'.join(tasks)}.json")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    json.dump(dict(verifier=VERIFIER, tasks=list(tasks), n=len(qids), match=nm, mismatch=nx, no_spec=ns_,
                   verdict_questions=nvq, verdict_derived_match=nvok, verdict_not_derived=nvmiss,
                   evidence_fields=nen, evidence_not_derived=nemiss, numeric_fields_compared=nnf,
                   items_without_recomputed_values=empty,
                   key_numeric=nkt, key_verified=nkv, key_conflict=nkc, report=rep),
              open(out, "w"), ensure_ascii=False, indent=1)
    print(f"[{' '.join(tasks)}] {nm} match · {nx} mismatch · {ns_} without SPEC / {len(qids)} items")
    print(f"answer-key coverage: {nkv} of {nkt} key numbers found among recomputed values "
          f"({100.0 * nkv / max(nkt, 1):.1f}%) · conflicts {len(nkc)}")
    print(f"verdicts: {nvq} adjudication items · derived and equal {nvok} · not derived {len(nvmiss)}"
          + (f" {nvmiss}" if nvmiss else ""))
    print(f"evidence fields: {nen} non-numeric answer fields · derived {nen - len(nemiss)} · not derived {len(nemiss)}")
    print(f"numeric fields compared by name with the key: {nnf}")
    if empty:
        print(f"items with nothing recomputed (rule-only): {empty}")
    print(f"-> {os.path.relpath(out, HERE)}")
    for r in rep:
        if r["status"] in ("MISMATCH", "error"): print(f"  x {r['qid']}: {r['missing']}")
    # Independence: no answer-generation module may have been imported during the run.
    leak = sorted(m for m in sys.modules if re.fullmatch(r"compute_\w+|build_\w+|make_\w+|answer_key", m))
    print(f"answer-generation modules loaded: {leak or 'none'}")
    if leak: return 2
    if nvmiss and ns.require_verdict: return 3
    if nemiss and ns.require_evidence: return 4
    return 0 if nx == 0 and ns_ == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
