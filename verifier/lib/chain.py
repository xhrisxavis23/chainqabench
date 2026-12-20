# -*- coding: utf-8 -*-
"""Raw-data access layer: parquet locations, one DuckDB connection, ABI word decoding and topic hashing.

The parquet files are read directly; no working tables or intermediate databases are created.
This module holds no verification rules.
"""
import functools
import os

import duckdb
from Crypto.Hash import keccak as _keccak

from . import config

FIRST_BLOCK, LAST_BLOCK = config.W["first"], config.W["last"]     # W26: 25369414, 25419597 (CHAINQA_WEEK)


def _parquet(name):
    return os.path.join(config.PARQUET_DIR, f"eth_{name}_{FIRST_BLOCK}_{LAST_BLOCK}.parquet")


LOGS = _parquet("logs")
TXS = _parquet("transactions")
XFERS = _parquet("token_transfers")
TRACES = _parquet("traces")
CONTRACTS = _parquet("contracts")
BLOCKS = _parquet("blocks")

ZERO = "0x" + "0" * 40
WETH = "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"


@functools.lru_cache(maxsize=1)
def con():
    c = duckdb.connect()
    c.execute(f"PRAGMA threads={config.DUCKDB_THREADS}")
    c.execute(f"PRAGMA memory_limit='{config.DUCKDB_MEMORY}'")
    return c


def rows(sql, params=None):
    """Always go through Arrow and return python dicts (avoids pandas string dtypes)."""
    r = con().execute(sql, params) if params else con().execute(sql)
    return r.to_arrow_table().to_pylist()


def one(sql, params=None):
    r = rows(sql, params)
    return r[0] if r else None


def topic0(sig: str) -> str:
    """Event signature -> topic0, computed with keccak-256 rather than copied from a constant table."""
    return "0x" + _keccak.new(digest_bits=256, data=sig.encode()).hexdigest()


# ── ABI decoding via bytes.fromhex + int.from_bytes ──────────────────────
def words(data: str):
    """Split a 0x-prefixed hex string into 32-byte words."""
    b = bytes.fromhex(data[2:]) if data.startswith("0x") else bytes.fromhex(data)
    if len(b) % 32:
        raise ValueError(f"data length {len(b)} is not a multiple of 32")
    return [b[i:i + 32] for i in range(0, len(b), 32)]


def u256(w: bytes) -> int:
    return int.from_bytes(w, "big", signed=False)


def i256(w: bytes) -> int:
    return int.from_bytes(w, "big", signed=True)


def topic_addr(topic: str) -> str:
    """Indexed address topic -> lowercase address. Checks that the leading 12 bytes are zero."""
    b = bytes.fromhex(topic[2:])
    if len(b) != 32 or any(b[:12]):
        raise ValueError(f"not an address topic: {topic}")
    return "0x" + b[12:].hex()
