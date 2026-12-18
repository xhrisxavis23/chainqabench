# -*- coding: utf-8 -*-
"""RPC contracts.jsonl.gz → parquet with the eth_tokens schema.

RPC counterpart of the BigQuery `eth_tokens` table (560 rows). The two cover different sets.
  BigQuery : the few addresses the ETL recognized as tokens; each row reflects a different block seen by the ETL.
  RPC      : the 43,493 addresses active in W26, queried via eth_call for symbol/name/decimals/totalSupply,
             kept if at least one call answered. The snapshot is fixed at the last W26 block.
The schema (column names and types) matches BigQuery, so analysis scripts only need to change the input path.
"""
import gzip, json, os
import pyarrow as pa, pyarrow.parquet as pq
import duckdb

# Data root: $CHAINQA_DATA (default: the package data/ directory, i.e. the parent of this rpc/ directory).
DATA = os.path.abspath(os.environ.get("CHAINQA_DATA", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")))
SRC = os.path.join(DATA, "rpc", "w26_full", "data", "contracts.jsonl.gz")
OUT = os.path.join(DATA, "rpc_parquet")
TAG = "25369414_25419597"
B1 = 25419597

# Time columns come from the converted RPC blocks table, so everything stays within one source.
bl = duckdb.connect().execute(
    f"select timestamp, hash from read_parquet('{OUT}/eth_blocks_{TAG}.parquet') where number={B1}").fetchone()
TS_, BH = bl[0], bl[1]
print(f"reference block {B1} · {TS_} · {BH}")

rows = {k: [] for k in ("address","symbol","name","decimals","total_supply",
                        "block_timestamp","block_number","block_hash")}
n = skipped = 0
for ln in gzip.open(SRC, "rt"):
    d = json.loads(ln); n += 1
    sym, nam, dec, ts_ = d.get("symbol"), d.get("name"), d.get("decimals"), d.get("totalSupply")
    if sym is None and nam is None and dec is None and ts_ is None:
        skipped += 1; continue      # no token metadata answered → not added to the token table
    rows["address"].append(d["address"])
    rows["symbol"].append(sym)
    rows["name"].append(nam)
    rows["decimals"].append(None if dec is None else str(dec))
    rows["total_supply"].append(None if ts_ is None else str(ts_))
    rows["block_timestamp"].append(TS_)
    rows["block_number"].append(d.get("block", B1))
    rows["block_hash"].append(BH)

schema = pa.schema([("address", pa.string()), ("symbol", pa.string()), ("name", pa.string()),
                    ("decimals", pa.string()), ("total_supply", pa.string()),
                    ("block_timestamp", pa.timestamp("us", tz="UTC")),
                    ("block_number", pa.int64()), ("block_hash", pa.string())])
tbl = pa.Table.from_pydict(rows, schema=schema)
p = f"{OUT}/eth_tokens_{TAG}.parquet"
pq.write_table(tbl, p, compression="zstd")
print(f"read {n:,} · skipped (no token metadata) {skipped:,} · written {tbl.num_rows:,} → {p}")
