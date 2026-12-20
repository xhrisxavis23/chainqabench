# -*- coding: utf-8 -*-
"""Score a submission against the released answer key (benchmark/ChainQABench_160_answer_key.csv).

    python score.py <submission.json> [-o report.json] [--benchmark DIR]

Submission format — per item, only the fields listed in `answer_fields`:
    {"T1-01": {"inflow_raw": 91095567, "outflow_raw": 70274909357, "flow_delta_raw": -70183813790},
     "T2-21": {"claim_verdict": {"0x28c6…": "supported", …}, …}}

JSON null receives no credit, including inside arrays and objects.
Matching rules (the type of the gold value decides):
    bool        true/false (strings "true", "yes" accepted)
    int         exact (commas and surrounding blanks ignored)
    float       relative tolerance: the field's `tol` in validation_json, else 1e-6
    "0x…"       case-insensitive exact
    other str   exact after stripping blanks and backticks; case-insensitive except for the items listed in
                CASE_SENSITIVE_ITEMS
    list        element-wise, in order
    dict        same key set and every value matching (keys compared case-insensitively except for
                CASE_SENSITIVE_ITEMS, where keys are compared verbatim)

Two levels are reported: field accuracy (partial credit is visible) and item accuracy (an item counts only when all
of its fields are correct). The verdict axes (claim_verdict, label_status) are also reported on their own, and the
weighted score uses the per-field weights of validation_json (100 per item).
"""
import argparse
import collections as C
import csv
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BENCHMARK = os.environ.get("CHAINQA_BENCHMARK", HERE)
VERDICT_FIELDS = ("claim_verdict", "label_status")
DEFAULT_REL_TOL = 1e-6

# Decimal values nested inside object-valued answer fields carry these relative tolerances
# (validation_json records a tolerance only for top-level decimal fields).
NESTED_TOLERANCE = {("T4-05", "min_ratio"): 1e-12, ("T4-25", "min_ratio"): 5e-9, ("T4-36", "min_ratio"): 5e-11}

# Items whose text and category values are matched case-sensitively and whose object keys are matched verbatim.
CASE_SENSITIVE_ITEMS = frozenset({
    "T1-08", "T1-09", "T1-10", "T1-11", "T1-12", "T1-16", "T1-19",
    "T2-01", "T2-02", "T2-03", "T2-04", "T2-05", "T2-06", "T2-07", "T2-08", "T2-14", "T2-16", "T2-17", "T2-20",
    "T3-03", "T3-06", "T3-07", "T3-08", "T3-10", "T3-12", "T3-13", "T3-15", "T3-16", "T3-17", "T3-18", "T3-19", "T3-20",
    "T4-01", "T4-02", "T4-05", "T4-06", "T4-07",
})

_DEC = re.compile(r"-?\d+\.\d+(?:[eE][-+]?\d+)?")
_INT = re.compile(r"-?\d+")


# ── Answer key ───────────────────────────────────────────────────────────
def _nested(v):
    if isinstance(v, dict): return {k: _nested(x) for k, x in v.items()}
    if isinstance(v, list): return [_nested(x) for x in v]
    if isinstance(v, str) and _DEC.fullmatch(v): return float(v)
    return v


def decode(typ, val):
    """Typed answer value -> python value: integers as int, decimals as float, containers recursively."""
    if isinstance(val, list):
        inner = typ[:-2] if typ.endswith("[]") else typ
        return [decode(inner, x) for x in val]
    if typ.startswith(("uint", "int")) and isinstance(val, str) and _INT.fullmatch(val): return int(val)
    if typ == "decimal" and isinstance(val, str): return float(val)
    if typ == "object": return _nested(val)
    return val


def load_key(benchmark_dir):
    """{qid: {field: value}}, {qid: {field: tol}}, {qid: {field: weight}} from ChainQABench_160_answer_key.csv."""
    key, tol, weight = {}, {}, {}
    for r in csv.DictReader(open(os.path.join(benchmark_dir, "ChainQABench_160_answer_key.csv"), encoding="utf-8")):
        q = r["qid"]
        key[q] = {f: decode(v["type"], v["val"]) for f, v in json.loads(r["answer_json"]).items()}
        val = json.loads(r["validation_json"])
        tol[q] = {v["field"]: float(v["tol"]) for v in val if "tol" in v}
        weight[q] = {v["field"]: v.get("weight", 0) for v in val}
    for (q, f), t in NESTED_TOLERANCE.items():
        tol.setdefault(q, {})[f] = t
    return key, tol, weight


# ── Matching ─────────────────────────────────────────────────────────────
def norm_str(x):
    return str(x).strip().strip("`").strip()


def eq(got, want, tol, casefold=True):
    """The type of `want` decides the rule."""
    if got is None:
        return False
    if isinstance(want, bool):
        if isinstance(got, str): got = got.strip().lower() in ("true", "yes")
        return bool(got) is want
    if isinstance(want, int):
        try: return int(str(got).replace(",", "").strip()) == want
        except (TypeError, ValueError): return False
    if isinstance(want, float):
        try: g = float(str(got).replace(",", "").strip())
        except (TypeError, ValueError): return False
        return abs(g - want) <= tol * max(1.0, abs(want))
    if isinstance(want, str):
        if want.startswith("0x"): return norm_str(got).lower() == want.lower()
        if casefold: return norm_str(got).casefold() == norm_str(want).casefold()
        return norm_str(got) == norm_str(want)
    if isinstance(want, list):
        if not isinstance(got, list) or len(got) != len(want): return False
        return all(eq(g, w, tol, casefold) for g, w in zip(got, want))
    if isinstance(want, dict):
        kn = (lambda x: str(x).strip().casefold()) if casefold else str
        if not isinstance(got, dict) or set(map(kn, got)) != set(map(kn, want)): return False
        g = {kn(a): b for a, b in got.items()}
        return all(eq(g[kn(a)], b, tol, casefold) for a, b in want.items())
    return got == want


def score(sub, key, tolmap, weights=None):
    rep = {}
    for qid, want in key.items():
        got = sub.get(qid) or {}
        if not isinstance(got, dict): got = {}
        cf = qid not in CASE_SENSITIVE_ITEMS
        fields = {}
        for f, w in want.items():
            present = f in got
            t = tolmap.get(qid, {}).get(f, DEFAULT_REL_TOL)
            fields[f] = dict(ok=bool(present and eq(got[f], w, t, cf)), present=present, expected=w, got=got.get(f),
                             weight=(weights or {}).get(qid, {}).get(f, 0))
        rep[qid] = dict(fields=fields, item_ok=all(v["ok"] for v in fields.values()), answered=bool(got),
                        weighted=sum(v["weight"] for v in fields.values() if v["ok"]))
    return rep


def summarize(rep):
    nf = sum(len(r["fields"]) for r in rep.values())
    okf = sum(1 for r in rep.values() for v in r["fields"].values() if v["ok"])
    vt = [(q, f, v) for q, r in rep.items() for f, v in r["fields"].items() if f in VERDICT_FIELDS]
    by_task = C.defaultdict(lambda: [0, 0])
    for q, r in rep.items():
        t = q.split("-")[0]
        by_task[t][1] += 1; by_task[t][0] += r["item_ok"]
    wmax = sum(v["weight"] for r in rep.values() for v in r["fields"].values())
    wgot = sum(r["weighted"] for r in rep.values())
    return dict(
        items=len(rep), items_correct=sum(r["item_ok"] for r in rep.values()),
        items_answered=sum(r["answered"] for r in rep.values()),
        fields=nf, fields_correct=okf,
        field_accuracy=round(okf / nf, 4) if nf else 0.0,
        item_accuracy=round(sum(r["item_ok"] for r in rep.values()) / len(rep), 4) if rep else 0.0,
        verdict_fields=len(vt), verdict_correct=sum(1 for _, _, v in vt if v["ok"]),
        verdict_accuracy=round(sum(1 for _, _, v in vt if v["ok"]) / len(vt), 4) if vt else None,
        weighted_score=wgot, weighted_max=wmax, weighted_accuracy=round(wgot / wmax, 4) if wmax else None,
        by_task={t: dict(correct=a, total=b, accuracy=round(a / b, 4)) for t, (a, b) in sorted(by_task.items())})


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("submission")
    ap.add_argument("-o", "--out", default=os.path.join(HERE, "score_report.json"))
    ap.add_argument("--benchmark", default=DEFAULT_BENCHMARK, help="directory holding ChainQABench_160_answer_key.csv")
    ns = ap.parse_args(argv)

    key, tol, weight = load_key(ns.benchmark)
    sub = json.load(open(ns.submission, encoding="utf-8"))
    unknown = sorted(set(sub) - set(key))
    rep = score(sub, key, tol, weight)
    summ = summarize(rep)
    json.dump(dict(summary=summ, unknown_items=unknown, report=rep), open(ns.out, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1, default=str)

    print(f"items {summ['items_correct']}/{summ['items']} ({summ['item_accuracy']:.1%}) · "
          f"fields {summ['fields_correct']}/{summ['fields']} ({summ['field_accuracy']:.1%}) · "
          f"unanswered {summ['items'] - summ['items_answered']}")
    if summ["verdict_accuracy"] is not None:
        print(f"verdict axes only: {summ['verdict_correct']}/{summ['verdict_fields']} ({summ['verdict_accuracy']:.1%})")
    print(f"weighted: {summ['weighted_score']}/{summ['weighted_max']}")
    for t, d in summ["by_task"].items():
        print(f"  {t}: {d['correct']}/{d['total']} ({d['accuracy']:.1%})")
    if unknown:
        print(f"ignored unknown item ids: {unknown[:10]}{' …' if len(unknown) > 10 else ''}")
    wrong = [(q, [f for f, v in r["fields"].items() if not v["ok"]]) for q, r in rep.items() if not r["item_ok"]]
    if wrong:
        print("incorrect items:")
        for q, fs in wrong[:20]: print(f"  x {q}  {fs}")
        if len(wrong) > 20: print(f"  … and {len(wrong) - 20} more")
    print("->", ns.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
