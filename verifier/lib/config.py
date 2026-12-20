# -*- coding: utf-8 -*-
"""Data locations. Everything is resolved from environment variables with relative defaults.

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

DATA = os.path.abspath(os.environ.get("CHAINQA_DATA", os.path.join(PACKAGE_ROOT, "data")))
BENCHMARK = os.path.abspath(os.environ.get("CHAINQA_BENCHMARK", os.path.join(PACKAGE_ROOT, "benchmark")))
L4_LABELS = os.path.abspath(os.environ.get("CHAINQA_L4_LABELS",
                                           os.path.join(DATA, "w26_labeling", "w26_labels_final.parquet")))
CACHE = os.path.abspath(os.environ.get("CHAINQA_CACHE", os.path.join(VERIFIER_DIR, "_cache")))

PARQUET_DIR = os.path.join(DATA, "rpc_parquet")
ACCOUNTS = os.path.join(DATA, "rpc", "w26_full", "data", "accounts.jsonl.gz")
UNIV4_INITIALIZE = os.path.join(DATA, "rpc", "univ4_initialize_21688329_25419597.json")

DEFAULT_ARCHIVE_RPC = ("https://rpc.mevblocker.io", "https://eth.merkle.io", "https://eth.drpc.org")
ARCHIVE_RPC = tuple(u.strip() for u in os.environ.get("CHAINQA_ARCHIVE_RPC", ",".join(DEFAULT_ARCHIVE_RPC)).split(",")
                    if u.strip())

DUCKDB_THREADS = int(os.environ.get("CHAINQA_DUCKDB_THREADS", "32"))
DUCKDB_MEMORY = os.environ.get("CHAINQA_DUCKDB_MEMORY", "160GB")
