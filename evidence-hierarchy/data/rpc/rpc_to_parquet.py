# -*- coding: utf-8 -*-
"""Raw RPC output (jsonl.gz) → parquet with the same schema as BigQuery.

This conversion puts all data on a single source, the archive RPC.
Column names and types match the BigQuery extract exactly, so analysis scripts only need to change the input path.
Any differing value is a conversion bug, since both sides count the same facts under the same rules.
"""
import gzip, json, os, sys, time, glob, decimal, argparse
import pyarrow as pa, pyarrow.parquet as pq
decimal.getcontext().prec = 60      # wei has 19 digits + 9 fractional digits, so the default precision of 28 overflows in quantize

# Data root: $CHAINQA_DATA (default: the package data/ directory, i.e. the parent of this rpc/ directory).
DATA = os.path.abspath(os.environ.get("CHAINQA_DATA", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")))
SRC = os.path.join(DATA, "rpc", "w26_full", "data")
OUT = os.path.join(DATA, "rpc_parquet")
B0, B1 = 25369414, 25419597
TAG = f"{B0}_{B1}"
TS = pa.timestamp("us", tz="UTC")
DEC = pa.decimal128(38, 9)
BATCH = 400_000

def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)

def chunks(ds):
    fs = glob.glob(f"{SRC}/{ds}/{ds}_*.jsonl.gz")
    return sorted(fs, key=lambda f: int(os.path.basename(f)[:-9].split("_")[-2]))

def h(x):            return int(x, 16) if isinstance(x, str) else x
def lo(x):           return x.lower() if isinstance(x, str) else x
# DECIMAL(38,9) holds at most 29 integer digits. W26 traces contain exactly one value above that
# (block 25,390,022: the attempted amount of a failed call with error="insufficient balance for transfer"),
# and the BigQuery ETL also stores NULL for this one row for the same reason (BQ has exactly 1 trace with a NULL value).
# With the same rule the two sources match exactly on this column as well. Such values are counted and reported, not dropped silently.
WEI_MAX = 10**29
WEI_DROPPED = []
def wei(x, where=None):
    if x is None: return None
    n = h(x)
    if n >= WEI_MAX:
        WEI_DROPPED.append((where, n))
        return None
    return decimal.Decimal(n).scaleb(0).quantize(decimal.Decimal(1).scaleb(-9))

class Writer:
    """Streams rows out in fixed-size chunks under a fixed schema, so 105M rows never sit in memory."""
    def __init__(self, name, schema):
        self.path = f"{OUT}/eth_{name}_{TAG}.parquet"
        self.schema = schema
        self.w = pq.ParquetWriter(self.path, schema, compression="zstd", compression_level=3)
        self.buf = {f.name: [] for f in schema}
        self.n = 0
    def add(self, row):
        for k, v in row.items(): self.buf[k].append(v)
        self.n += 1
        if len(self.buf[self.schema[0].name]) >= BATCH: self.flush()
    def flush(self):
        if not self.buf[self.schema[0].name]: return
        self.w.write_table(pa.Table.from_pydict(self.buf, schema=self.schema))
        self.buf = {f.name: [] for f in self.schema}
    def close(self):
        self.flush(); self.w.close()
        log(f"  → {os.path.basename(self.path)} {self.n:,} rows "
            f"{os.path.getsize(self.path)/2**30:.2f} GB")
        return self.n

# ── block metadata (timestamp, hash) — referenced by the other datasets ───────
def block_meta():
    p = f"{OUT}/_block_meta.json"
    if os.path.exists(p):
        m = json.load(open(p)); return {int(k): tuple(v) for k, v in m.items()}
    log("[meta] collecting block timestamps and hashes")
    m = {}
    for f in chunks("blocks"):
        for ln in gzip.open(f, "rt"):
            r = json.loads(ln); d = r["data"]
            m[r["block"]] = (h(d["timestamp"]), d["hash"])
    json.dump({str(k): list(v) for k, v in m.items()}, open(p, "w"))
    log(f"[meta] {len(m):,} blocks")
    return m

META = None
def ts(b):  return META[b][0] * 1_000_000        # us
def bh(b):  return META[b][1]

# ── blocks ────────────────────────────────────────────────────────────────
def do_blocks():
    s = pa.schema([("number", pa.int64()), ("hash", pa.string()), ("parent_hash", pa.string()),
                   ("nonce", pa.string()), ("sha3_uncles", pa.string()), ("logs_bloom", pa.string()),
                   ("transactions_root", pa.string()), ("state_root", pa.string()),
                   ("receipts_root", pa.string()), ("miner", pa.string()),
                   ("difficulty", DEC), ("total_difficulty", DEC), ("size", pa.int64()),
                   ("extra_data", pa.string()), ("gas_limit", pa.int64()), ("gas_used", pa.int64()),
                   ("timestamp", TS), ("transaction_count", pa.int64()),
                   ("base_fee_per_gas", pa.int64()), ("withdrawals_root", pa.string()),
                   ("blob_gas_used", pa.int64()), ("excess_blob_gas", pa.int64()),
                   # Withdrawal recipients add 23,660 addresses that appear in no other table.
                   # Stored as a list of structs, same as BigQuery eth_blocks.withdrawals.
                   ("withdrawals", pa.list_(pa.struct([("index", pa.int64()),
                        ("validator_index", pa.int64()), ("address", pa.string()),
                        ("amount", pa.string())])))])
    w = Writer("blocks", s)
    for f in chunks("blocks"):
        for ln in gzip.open(f, "rt"):
            d = json.loads(ln)["data"]
            w.add(dict(number=h(d["number"]), hash=d["hash"], parent_hash=d["parentHash"],
                nonce=d.get("nonce"), sha3_uncles=d.get("sha3Uncles"), logs_bloom=d.get("logsBloom"),
                transactions_root=d.get("transactionsRoot"), state_root=d.get("stateRoot"),
                receipts_root=d.get("receiptsRoot"), miner=lo(d.get("miner")),
                difficulty=wei(d.get("difficulty")), total_difficulty=None,
                size=h(d.get("size")), extra_data=d.get("extraData"),
                gas_limit=h(d.get("gasLimit")), gas_used=h(d.get("gasUsed")),
                timestamp=ts(h(d["number"])), transaction_count=len(d.get("transactions", [])),
                base_fee_per_gas=h(d["baseFeePerGas"]) if d.get("baseFeePerGas") else None,
                withdrawals_root=d.get("withdrawalsRoot"),
                blob_gas_used=h(d["blobGasUsed"]) if d.get("blobGasUsed") else None,
                excess_blob_gas=h(d["excessBlobGas"]) if d.get("excessBlobGas") else None,
                withdrawals=[dict(index=h(x["index"]), validator_index=h(x["validatorIndex"]),
                                  address=lo(x["address"]), amount=str(h(x["amount"])))
                             for x in (d.get("withdrawals") or [])] or None))
    return w.close()

# ── logs ──────────────────────────────────────────────────────────────────
LOG_SCHEMA = pa.schema([("log_index", pa.int64()), ("transaction_hash", pa.string()),
    ("transaction_index", pa.int64()), ("address", pa.string()), ("data", pa.string()),
    ("topics", pa.list_(pa.string())), ("block_timestamp", TS),
    ("block_number", pa.int64()), ("block_hash", pa.string())])

TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
XFER_SCHEMA = pa.schema([("token_address", pa.string()), ("from_address", pa.string()),
    ("to_address", pa.string()), ("value", pa.string()), ("transaction_hash", pa.string()),
    ("log_index", pa.int64()), ("block_timestamp", TS),
    ("block_number", pa.int64()), ("block_hash", pa.string())])

def do_logs():
    """Builds logs and token_transfers together in a single scan."""
    wl = Writer("logs", LOG_SCHEMA); wx = Writer("token_transfers", XFER_SCHEMA)
    for f in chunks("logs"):
        for ln in gzip.open(f, "rt"):
            r = json.loads(ln); b = r["block"]; t = ts(b); bhash = bh(b)
            for g in r["data"]:
                tp = [lo(x) for x in g["topics"]]
                li = h(g["logIndex"])
                wl.add(dict(log_index=li, transaction_hash=g["transactionHash"],
                    transaction_index=h(g["transactionIndex"]), address=lo(g["address"]),
                    data=g["data"], topics=tp, block_timestamp=t,
                    block_number=b, block_hash=bhash))
                # Three encodings of Transfer — the number of indexed arguments varies by contract
                #   3 topics: ERC-20 standard (from, to indexed; value in data)
                #   4 topics: ERC-721 standard (tokenId also indexed; data empty)
                #   1 topic : non-standard (CryptoKitties style — all three in data)
                if tp and tp[0] == TRANSFER:
                    d = g["data"]; fr = to = val = None
                    if len(tp) == 3 and len(d) >= 3:
                        fr, to, val = "0x" + tp[1][-40:], "0x" + tp[2][-40:], str(h(d))
                    elif len(tp) == 4:
                        fr, to, val = "0x" + tp[1][-40:], "0x" + tp[2][-40:], str(h(tp[3]))
                    elif len(tp) == 1 and len(d) == 2 + 3 * 64:
                        fr, to = "0x" + d[26:66], "0x" + d[90:130]
                        val = str(int(d[130:194], 16))
                    if val is not None:
                        wx.add(dict(token_address=lo(g["address"]), from_address=fr, to_address=to,
                            value=val, transaction_hash=g["transactionHash"], log_index=li,
                            block_timestamp=t, block_number=b, block_hash=bhash))
    return wl.close(), wx.close()

# ── transactions (block bodies + receipts) ────────────────────────────────
TX_SCHEMA = pa.schema([("hash", pa.string()), ("nonce", pa.int64()), ("transaction_index", pa.int64()),
    ("from_address", pa.string()), ("to_address", pa.string()), ("value", DEC),
    ("gas", pa.int64()), ("gas_price", pa.int64()), ("input", pa.string()),
    ("receipt_cumulative_gas_used", pa.int64()), ("receipt_gas_used", pa.int64()),
    ("receipt_contract_address", pa.string()), ("receipt_root", pa.string()),
    ("receipt_status", pa.int64()), ("block_timestamp", TS), ("block_number", pa.int64()),
    ("block_hash", pa.string()), ("max_fee_per_gas", pa.int64()),
    ("max_priority_fee_per_gas", pa.int64()), ("transaction_type", pa.int64()),
    ("receipt_effective_gas_price", pa.int64()), ("max_fee_per_blob_gas", pa.int64()),
    ("blob_versioned_hashes", pa.list_(pa.string())), ("receipt_blob_gas_price", pa.int64()),
    ("receipt_blob_gas_used", pa.int64())])

def do_transactions():
    w = Writer("transactions", TX_SCHEMA)
    bf, rf = chunks("blocks"), chunks("receipts")
    assert len(bf) == len(rf)
    for fb, fr in zip(bf, rf):
        rec = {}
        for ln in gzip.open(fr, "rt"):
            r = json.loads(ln); rec[r["block"]] = {x["transactionHash"]: x for x in r["data"]}
        for ln in gzip.open(fb, "rt"):
            r = json.loads(ln); b = r["block"]; d = r["data"]; t = ts(b); bhash = bh(b)
            rr = rec.get(b, {})
            for tx in d.get("transactions", []):
                q = rr.get(tx["hash"], {})
                w.add(dict(hash=tx["hash"], nonce=h(tx["nonce"]),
                    transaction_index=h(tx["transactionIndex"]), from_address=lo(tx["from"]),
                    to_address=lo(tx.get("to")), value=wei(tx["value"]), gas=h(tx["gas"]),
                    gas_price=h(tx.get("gasPrice")) if tx.get("gasPrice") else None,
                    input=tx.get("input"),
                    receipt_cumulative_gas_used=h(q["cumulativeGasUsed"]) if q.get("cumulativeGasUsed") else None,
                    receipt_gas_used=h(q["gasUsed"]) if q.get("gasUsed") else None,
                    receipt_contract_address=lo(q.get("contractAddress")),
                    receipt_root=q.get("root"),
                    receipt_status=h(q["status"]) if q.get("status") is not None else None,
                    block_timestamp=t, block_number=b, block_hash=bhash,
                    max_fee_per_gas=h(tx["maxFeePerGas"]) if tx.get("maxFeePerGas") else None,
                    max_priority_fee_per_gas=h(tx["maxPriorityFeePerGas"]) if tx.get("maxPriorityFeePerGas") else None,
                    transaction_type=h(tx.get("type")) if tx.get("type") else None,
                    receipt_effective_gas_price=h(q["effectiveGasPrice"]) if q.get("effectiveGasPrice") else None,
                    max_fee_per_blob_gas=h(tx["maxFeePerBlobGas"]) if tx.get("maxFeePerBlobGas") else None,
                    blob_versioned_hashes=tx.get("blobVersionedHashes"),
                    receipt_blob_gas_price=h(q["blobGasPrice"]) if q.get("blobGasPrice") else None,
                    receipt_blob_gas_used=h(q["blobGasUsed"]) if q.get("blobGasUsed") else None))
    return w.close()

# ── traces ────────────────────────────────────────────────────────────────
TR_SCHEMA = pa.schema([("transaction_hash", pa.string()), ("transaction_index", pa.int64()),
    ("from_address", pa.string()), ("to_address", pa.string()), ("value", DEC),
    ("input", pa.string()), ("output", pa.string()), ("trace_type", pa.string()),
    ("call_type", pa.string()), ("reward_type", pa.string()), ("gas", pa.int64()),
    ("gas_used", pa.int64()), ("subtraces", pa.int64()), ("trace_address", pa.string()),
    ("error", pa.string()), ("status", pa.int64()), ("block_timestamp", TS),
    ("block_number", pa.int64()), ("block_hash", pa.string()), ("trace_id", pa.string())])

def do_traces():
    """Raw trace_block output → BigQuery eth_traces schema.

    Two rules the ETL adds on top of the raw output must be reproduced for the values to match.
      trace_address  is NULL (not an empty string) for top-level traces (traceAddress=[]).
                     BQ has 16,336,539 NULLs = number of transactions, and 0 empty strings.
      status         is 0 not only on its own error but **also when any ancestor failed**.
                     BQ has 2,700,607 traces with status=0 and no error.
    """
    w = Writer("traces", TR_SCHEMA)
    for f in chunks("traces"):
        for ln in gzip.open(f, "rt"):
            r = json.loads(ln); b = r["block"]; t = ts(b); bhash = bh(b)
            # First pass: per transaction, collect the set of traceAddress values of failed traces.
            errs = {}
            for x in r["data"]:
                if x.get("error"):
                    errs.setdefault(x.get("transactionHash"), set()).add(tuple(x.get("traceAddress", [])))
            for x in r["data"]:
                a = x.get("action") or {}; res = x.get("result") or {}
                ty = x.get("type"); err = x.get("error")
                if ty == "call":
                    fr, to = lo(a.get("from")), lo(a.get("to"))
                    inp, outp, val = a.get("input"), res.get("output"), wei(a.get("value"), (b, x.get("transactionHash")))
                elif ty == "create":
                    fr, to = lo(a.get("from")), lo(res.get("address"))
                    inp, outp, val = a.get("init"), res.get("code"), wei(a.get("value"), (b, x.get("transactionHash")))
                elif ty == "suicide":
                    fr, to = lo(a.get("address")), lo(a.get("refundAddress"))
                    inp, outp, val = None, None, wei(a.get("balance"), (b, x.get("transactionHash")))
                else:                                   # reward
                    fr, to = None, lo(a.get("author"))
                    inp, outp, val = None, None, wei(a.get("value"), (b, x.get("transactionHash")))
                tal = x.get("traceAddress", [])
                ta = ",".join(map(str, tal)) if tal else None      # top level is NULL
                txh = x.get("transactionHash")
                # own failure or ancestor failure → status 0
                bad = bool(err)
                if not bad:
                    e = errs.get(txh)
                    if e:
                        tup = tuple(tal)
                        bad = any(tup[:k] in e for k in range(len(tup)))
                tid = f"{ty}_{txh}_" + "_".join(map(str, tal)) if txh else f"{ty}_{b}"
                w.add(dict(transaction_hash=txh, transaction_index=x.get("transactionPosition"),
                    from_address=fr, to_address=to, value=val, input=inp, output=outp,
                    trace_type=ty, call_type=a.get("callType"), reward_type=a.get("rewardType"),
                    gas=h(a["gas"]) if a.get("gas") else None,
                    gas_used=h(res["gasUsed"]) if res.get("gasUsed") else None,
                    subtraces=x.get("subtraces"), trace_address=ta, error=err,
                    status=0 if bad else 1, block_timestamp=t, block_number=b,
                    block_hash=bhash, trace_id=tid))
    return w.close()

# ── contracts (from deployed bytecode in create traces) ───────────────────
E20 = {"0x18160ddd","0x70a08231","0xa9059cbb","0x23b872dd","0x095ea7b3","0xdd62ed3e"}
E721_BASE = {"0x70a08231","0x6352211e","0x095ea7b3"}
def sighashes(code):
    """Collects the PUSH4 operands of the dispatcher (same method as ethereum-etl)."""
    try: b = bytes.fromhex(code[2:])
    except Exception: return []
    out, i, n = [], 0, len(b)
    seen = set()
    while i < n:
        op = b[i]
        if op == 0x63 and i + 5 <= n:
            s = "0x" + b[i+1:i+5].hex()
            if s not in seen: seen.add(s); out.append(s)
            i += 5; continue
        if 0x60 <= op <= 0x7f: i += 1 + (op - 0x5f); continue
        i += 1
    return out

CT_SCHEMA = pa.schema([("address", pa.string()), ("bytecode", pa.string()),
    ("function_sighashes", pa.list_(pa.string())), ("is_erc20", pa.bool_()),
    ("is_erc721", pa.bool_()), ("block_timestamp", TS), ("block_number", pa.int64()),
    ("block_hash", pa.string())])

def do_contracts():
    w = Writer("contracts", CT_SCHEMA); seen = set()
    for f in chunks("traces"):
        for ln in gzip.open(f, "rt"):
            r = json.loads(ln); b = r["block"]
            for x in r["data"]:
                if x.get("type") != "create" or x.get("error"): continue
                res = x.get("result") or {}
                addr, code = lo(res.get("address")), res.get("code")
                if not addr or addr in seen or not code: continue
                seen.add(addr)
                sg = sighashes(code); ss = set(sg)
                w.add(dict(address=addr, bytecode=code, function_sighashes=sg,
                    is_erc20=E20 <= ss,
                    is_erc721=(E721_BASE <= ss and ({"0xa9059cbb","0x23b872dd"} & ss != set())),
                    block_timestamp=ts(b), block_number=b, block_hash=bh(b)))
    return w.close()

JOBS = {"blocks": do_blocks, "logs": do_logs, "transactions": do_transactions,
        "traces": do_traces, "contracts": do_contracts}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("jobs", nargs="*", default=list(JOBS))
    a = ap.parse_args()
    META = block_meta()
    for j in (a.jobs or list(JOBS)):
        done = f"{OUT}/eth_{'token_transfers' if j=='logs' else j}_{TAG}.parquet"
        log(f"[{j}] start")
        t0 = time.time(); WEI_DROPPED.clear(); n = JOBS[j]()
        if WEI_DROPPED:
            log(f"  [{j}] value set to NULL (exceeds DECIMAL(38,9)) for {len(WEI_DROPPED)} rows: "
                + " · ".join(f"block {w[0][0]} tx {str(w[0][1])[:14]}…" for w in WEI_DROPPED[:3]))
        log(f"[{j}] done {n} · {time.time()-t0:.0f}s · free "
            f"{os.statvfs(OUT).f_bavail*os.statvfs(OUT).f_frsize/2**30:.1f} GB")
    log("all done")
