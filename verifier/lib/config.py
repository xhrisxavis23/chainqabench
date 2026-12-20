# -*- coding: utf-8 -*-
"""Data locations. Everything is resolved from environment variables with relative defaults.

    CHAINQA_WEEK        observation week (default w26, the benchmark included in this repository)
    CHAINQA_DATA        root of the raw data (default: <package root>/data). Expected layout:
                          rpc_parquet/eth_{blocks,contracts,logs,token_transfers,traces,transactions}_<first>_<last>.parquet
                          rpc/w26_full/data/accounts.jsonl.gz
                          rpc/univ4_initialize_21688329_25419597.json
    CHAINQA_L4_LABELS   the external W26 address-label table (w26_labels_final.parquet)
                        (default: $CHAINQA_DATA/w26_labeling/w26_labels_final.parquet)
    CHAINQA_BENCHMARK   the released benchmark directory holding ChainQABench_160_answer_key.csv and ChainQABench_160_item.csv
                        (default: <package root>/benchmark)
    CHAINQA_CACHE       where the verifier caches its own long-running results (default: verifier/_cache)
    CHAINQA_ARCHIVE_RPC comma-separated archive JSON-RPC endpoints for eth_call (default: three public providers)
    CHAINQA_DUCKDB_THREADS / CHAINQA_DUCKDB_MEMORY   DuckDB settings (default 32 / 160GB)
"""
import os

VERIFIER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGE_ROOT = os.path.dirname(VERIFIER_DIR)

# Observation week (2026-11-12, paperA/50_QA_w31). CHAINQA_WEEK=w26 (default) is the W26 release setting.
# Kept separate from construction's config on purpose (the verifier imports nothing from construction).
_WEEKS = {
    "w26": dict(first=25369414, last=25419597, label="W26", start_date="2026-06-22", parquet_sub="",
                labels="w26_labeling/w26_labels_final.parquet", rpc_full="w26_full",
                v4init="univ4_initialize_21688329_25419597.json", dune_sub="", dune_suffix="", cache="_cache"),
    "w31": dict(first=25620418, last=25670641, label="W31", start_date="2026-07-27", parquet_sub="w31",
                labels="w31_labeling/w31_labels_final.parquet", rpc_full="w31_full",
                v4init="univ4_initialize_21688329_25670641.json", dune_sub="w31", dune_suffix="_w31", cache="_cache_w31"),
}
WEEK = os.environ.get("CHAINQA_WEEK", "w26").strip().lower()
if WEEK not in _WEEKS:
    raise SystemExit(f"CHAINQA_WEEK must be one of {sorted(_WEEKS)}, got {WEEK!r}")
W = _WEEKS[WEEK]
WK = WEEK
WEEK_LABEL = W["label"]
WEEK_START_DATE = W["start_date"]

DATA = os.path.abspath(os.environ.get("CHAINQA_DATA", os.path.join(PACKAGE_ROOT, "data")))
BENCHMARK = os.path.abspath(os.environ.get(
    "CHAINQA_BENCHMARK", os.path.join(PACKAGE_ROOT, "benchmark" if WEEK == "w26" else f"benchmark_{WEEK}")))
L4_LABELS = os.path.abspath(os.environ.get("CHAINQA_L4_LABELS", os.path.join(DATA, W["labels"])))
CACHE = os.path.abspath(os.environ.get("CHAINQA_CACHE", os.path.join(VERIFIER_DIR, W["cache"])))

PARQUET_DIR = os.path.join(DATA, "rpc_parquet", W["parquet_sub"])
ACCOUNTS = os.path.join(DATA, "rpc", W["rpc_full"], "data", "accounts.jsonl.gz")
UNIV4_INITIALIZE = os.path.join(DATA, "rpc", W["v4init"])
DUNE_DIR = os.path.abspath(os.environ.get("CHAINQA_DUNE", os.path.join(DATA, "Dune_data", W["dune_sub"])))


def dune(table):
    return os.path.join(DUNE_DIR, f"{table}{W['dune_suffix']}.parquet")

DEFAULT_ARCHIVE_RPC = ("https://rpc.mevblocker.io", "https://eth.merkle.io", "https://eth.drpc.org")
ARCHIVE_RPC = tuple(u.strip() for u in os.environ.get("CHAINQA_ARCHIVE_RPC", ",".join(DEFAULT_ARCHIVE_RPC)).split(",")
                    if u.strip())

DUCKDB_THREADS = int(os.environ.get("CHAINQA_DUCKDB_THREADS", "32"))
DUCKDB_MEMORY = os.environ.get("CHAINQA_DUCKDB_MEMORY", "160GB")
