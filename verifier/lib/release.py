# -*- coding: utf-8 -*-
"""Readers for the released benchmark files.

Task modules use item IDs, question text and, for T3, registered data_sources metadata.
The runner (verify.py) compares their results with the reference values and answer prose.
"""
import csv
import functools
import json
import os
import re

from . import config

_TAG = "" if config.WEEK == "w26" else f"{config.WEEK_LABEL}_"          # W31: ChainQABench_W31_160_*.csv
MACHINE = os.path.join(config.BENCHMARK, f"ChainQABench_{_TAG}160_answer_key.csv")
NATURAL = os.path.join(config.BENCHMARK, f"ChainQABench_{_TAG}160_item.csv")   # question / answer / evidence text of every item
# W31 only: per-item numbers of the construction evidence (written by the item assembler). The runner — never a task
# module — adds them to the prose the numeric check reads, because W31 evidence sentences are generated, not written.
EVIDENCE_VALUES = os.path.join(config.BENCHMARK, f"ChainQABench_{_TAG}160_evidence_values.json")

# Decimal values nested inside object-valued answer fields carry these relative tolerances.
# validation_json records a tolerance only for top-level decimal fields.
NESTED_TOLERANCE = {("T4-05", "min_ratio"): 1e-12, ("T4-25", "min_ratio"): 5e-9, ("T4-36", "min_ratio"): 5e-11}
DEFAULT_REL_TOL = 1e-6


@functools.lru_cache(maxsize=None)
def _natural():
    return {r["qid"]: r for r in csv.DictReader(open(NATURAL, encoding="utf-8"))}


@functools.lru_cache(maxsize=None)
def _machine():
    return {r["qid"]: r for r in csv.DictReader(open(MACHINE, encoding="utf-8"))}


def item_ids(tasks=None):
    return [q for q in _natural() if tasks is None or q[:2] in tasks]


def question(qid):
    return _natural()[qid]["question"]


def data_sources(qid):
    """Registered evidence profile of an item: the '·'-separated data_sources field of ChainQABench_160_answer_key.csv."""
    return frozenset(s.strip() for s in _machine()[qid]["data_sources"].split("·") if s.strip())


def answer_text(qid):
    """Answer sentence and evidence sentence (the prose the numeric check reads)."""
    r = _natural()[qid]
    return r["answer"], r["evidence"]


@functools.lru_cache(maxsize=None)
def _evidence_values():
    return json.load(open(EVIDENCE_VALUES, encoding="utf-8")) if os.path.exists(EVIDENCE_VALUES) else {}


def evidence_values(qid):
    """W31: the construction-evidence numbers of an item as one string (empty for W26, whose prose is hand-written)."""
    v = _evidence_values().get(qid)
    return " ".join(str(x) for x in v) if v else ""


_DEC = re.compile(r"-?\d+\.\d+(?:[eE][-+]?\d+)?")
_INT = re.compile(r"-?\d+")


def _nested(v):
    if isinstance(v, dict):
        return {k: _nested(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_nested(x) for x in v]
    if isinstance(v, str) and _DEC.fullmatch(v):
        return float(v)
    return v


def decode(typ, val):
    """Typed answer value -> python value: integers as int, decimals as float, containers recursively."""
    if isinstance(val, list):
        inner = typ[:-2] if typ.endswith("[]") else typ
        return [decode(inner, x) for x in val]
    if typ.startswith(("uint", "int")) and isinstance(val, str) and _INT.fullmatch(val):
        return int(val)
    if typ == "decimal" and isinstance(val, str):
        return float(val)
    if typ == "object":
        return _nested(val)
    return val


@functools.lru_cache(maxsize=None)
def answer_key():
    """{qid: {field: value}} from ChainQABench_160_answer_key.csv answer_json."""
    return {q: {f: decode(v["type"], v["val"]) for f, v in json.loads(r["answer_json"]).items()}
            for q, r in _machine().items()}


@functools.lru_cache(maxsize=None)
def field_tolerance():
    """{qid: {field: relative tolerance}} for fields that carry an explicit tolerance."""
    out = {}
    for q, r in _machine().items():
        out[q] = {v["field"]: float(v["tol"]) for v in json.loads(r["validation_json"]) if "tol" in v}
    for (q, f), t in NESTED_TOLERANCE.items():
        out.setdefault(q, {})[f] = t
    return out


def item_tolerance(qid):
    """One tolerance for matching the key's numbers against the recomputed values: the widest explicit one."""
    t = field_tolerance().get(qid)
    return max(t.values()) if t else DEFAULT_REL_TOL
