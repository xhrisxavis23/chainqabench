# -*- coding: utf-8 -*-
"""P1 — common L1 loading (shared by all plans).
Raw jsonl.gz (calltrace·statediff·state·poolbal·beacon·fourbyte·contracts·accounts) → parquet parts;
the four ledger tables (block·tx·log·trace) are re-materialized from rpc_parquet with DuckDB (derived columns added).
Usage: python build_l1.py [dataset|contracts|accounts|ledger|all] [--sample]    (dataset ∈ calltrace, statediff, state, poolbal, beacon, fourbyte)
"""
import gzip, json, os, sys, hashlib, time, argparse
import pyarrow as pa, pyarrow.parquet as pq
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from meta import CFG, P, ROOT, BuildMeta
import runner

OUT = os.path.join(ROOT, "common", "l1")
LOG = os.path.join(ROOT, "common", "logs", "build_l1.log")

def lo(x): return x.lower() if isinstance(x, str) else x
def hint(x):
    """hex → decimal string (safe up to 78 digits). None is preserved."""
    if x is None: return None
    if isinstance(x, int): return str(x)
    return str(int(x, 16)) if x not in ("", "0x") else "0"

# ── frame (calltrace) ────────────────────────────────────────────────────
FRAME_SCHEMA = pa.schema([
    ("block", pa.int64()), ("tx_index", pa.int32()), ("tx_hash", pa.string()),
    ("trace_address", pa.string()), ("parent_trace_address", pa.string()), ("depth", pa.int16()), ("child_ordinal", pa.int32()),
    ("type", pa.string()), ("from_address", pa.string()), ("to_address", pa.string()),
    ("selector", pa.string()), ("input", pa.string()), ("input_len", pa.int32()),
    ("output", pa.string()), ("output_len", pa.int32()),
    ("value_hex", pa.string()), ("value_int", pa.string()),
    ("gas", pa.int64()), ("gas_used", pa.int64()),
    ("error", pa.string()), ("revert_reason", pa.string()), ("n_calls", pa.int32()),
])
def _walk_frame(fr, block, ti, txh, path, parent, depth, ordinal, rows):
    inp = fr.get("input") or "0x"
    out = fr.get("output")
    calls = fr.get("calls") or []
    rows.append({
        "block": block, "tx_index": ti, "tx_hash": txh,
        "trace_address": path, "parent_trace_address": parent, "depth": depth, "child_ordinal": ordinal,
        "type": fr.get("type"), "from_address": lo(fr.get("from")), "to_address": lo(fr.get("to")),
        "selector": inp[:10] if len(inp) >= 10 else None, "input": inp, "input_len": (len(inp) - 2) // 2,
        "output": out, "output_len": ((len(out) - 2) // 2) if out else 0,
        "value_hex": fr.get("value"), "value_int": hint(fr.get("value")),
        "gas": int(fr["gas"], 16) if fr.get("gas") else None, "gas_used": int(fr["gasUsed"], 16) if fr.get("gasUsed") else None,
        "error": fr.get("error"), "revert_reason": fr.get("revertReason"), "n_calls": len(calls),
    })
    for i, c in enumerate(calls):
        _walk_frame(c, block, ti, txh, f"{path}.{i}" if path else str(i), path, depth + 1, i, rows)

def parse_calltrace(block, data):
    rows = []
    for ti, t in enumerate(data):
        _walk_frame(t["result"], block, ti, lo(t["txHash"]), "", None, 0, 0, rows)
    return {"frame": rows}

# ── state_change (statediff) ─────────────────────────────────────────────
SC_SCHEMA = pa.schema([
    ("block", pa.int64()), ("tx_index", pa.int32()), ("tx_hash", pa.string()),
    ("address", pa.string()), ("kind", pa.string()), ("slot", pa.string()), ("op", pa.string()),
    ("from_hex", pa.string()), ("to_hex", pa.string()), ("from_int", pa.string()), ("to_int", pa.string()),
])
def _diff(v):
    """'=' | {'*':{from,to}} | {'+':x} | {'-':x} → (op, from, to) or None"""
    if v == "=" or v is None: return None
    if "*" in v: return ("*", v["*"]["from"], v["*"]["to"])
    if "+" in v: return ("+", None, v["+"])
    if "-" in v: return ("-", v["-"], None)
    return None
def parse_statediff(block, data):
    rows = []
    for ti, t in enumerate(data):
        txh = lo(t["transactionHash"])
        for addr, d in (t.get("stateDiff") or {}).items():
            a = lo(addr)
            for kind in ("balance", "nonce"):
                r = _diff(d.get(kind))
                if r:
                    rows.append({"block": block, "tx_index": ti, "tx_hash": txh, "address": a, "kind": kind, "slot": None,
                                 "op": r[0], "from_hex": r[1], "to_hex": r[2], "from_int": hint(r[1]), "to_int": hint(r[2])})
            r = _diff(d.get("code"))
            if r:  # code is large, so only its sha256 and length are stored
                def cs(x): return None if x is None else f"sha256:{hashlib.sha256(bytes.fromhex(x[2:])).hexdigest()}:len={(len(x)-2)//2}"
                rows.append({"block": block, "tx_index": ti, "tx_hash": txh, "address": a, "kind": "code", "slot": None,
                             "op": r[0], "from_hex": cs(r[1]), "to_hex": cs(r[2]), "from_int": None, "to_int": None})
            for slot, sv in (d.get("storage") or {}).items():
                r = _diff(sv)
                if r:
                    rows.append({"block": block, "tx_index": ti, "tx_hash": txh, "address": a, "kind": "storage", "slot": lo(slot),
                                 "op": r[0], "from_hex": r[1], "to_hex": r[2], "from_int": hint(r[1]), "to_int": hint(r[2])})
    return {"state_change": rows}

# ── pool_state_series (state) ────────────────────────────────────────────
PS_SCHEMA = pa.schema([
    ("block", pa.int64()), ("address", pa.string()), ("kind", pa.string()),
    ("eth_balance_int", pa.string()), ("slot0_raw", pa.string()), ("slot8_raw", pa.string()),
    ("call_slot0", pa.string()), ("call_liquidity", pa.string()), ("call_fee", pa.string()), ("call_getReserves", pa.string()),
    ("sqrt_price_x96", pa.string()), ("tick", pa.int32()), ("liquidity_int", pa.string()),
    ("reserve0_int", pa.string()), ("reserve1_int", pa.string()), ("reserve_ts", pa.int64()),
])
def _w(hexs, i):  # i-th 32-byte word
    if not hexs or len(hexs) < 2 + 64 * (i + 1): return None
    return hexs[2 + 64 * i: 2 + 64 * (i + 1)]
def _i(word, signed=False):
    if word is None: return None
    return int.from_bytes(bytes.fromhex(word), "big", signed=signed)
def parse_state(block, data):
    rows = []
    for p in data:
        calls = p.get("calls") or {}
        st = p.get("storage") or {}
        s0 = calls.get("slot0"); liq = calls.get("liquidity"); fee = calls.get("fee"); res = calls.get("getReserves")
        row = {"block": block, "address": lo(p["address"]), "kind": p.get("kind"),
               "eth_balance_int": hint(p.get("balance")), "slot0_raw": st.get("0x0"), "slot8_raw": st.get("0x8"),
               "call_slot0": s0, "call_liquidity": liq, "call_fee": fee, "call_getReserves": res,
               "sqrt_price_x96": None, "tick": None, "liquidity_int": None, "reserve0_int": None, "reserve1_int": None, "reserve_ts": None}
        if s0 and len(s0) >= 2 + 64 * 2:
            row["sqrt_price_x96"] = str(_i(_w(s0, 0))); row["tick"] = _i(_w(s0, 1), signed=True)
        elif p.get("kind") == "univ3" and st.get("0x8") is None and st.get("0x0"):
            pass
        if liq: row["liquidity_int"] = str(_i(_w(liq, 0)))
        if res and len(res) >= 2 + 64 * 3:
            row["reserve0_int"] = str(_i(_w(res, 0))); row["reserve1_int"] = str(_i(_w(res, 1))); row["reserve_ts"] = _i(_w(res, 2))
        elif p.get("kind") == "univ2" and st.get("0x8"):
            # V2 reserves slot 8: uint112 reserve0 | uint112 reserve1 | uint32 ts (starting from the low-order end)
            v = int(st["0x8"], 16)
            row["reserve0_int"] = str(v & ((1 << 112) - 1)); row["reserve1_int"] = str((v >> 112) & ((1 << 112) - 1)); row["reserve_ts"] = (v >> 224) & 0xffffffff
        rows.append(row)
    return {"pool_state_series": rows}

# ── pool_balance_series / token_supply_series (poolbal) ─────────────────
PB_SCHEMA = pa.schema([("block", pa.int64()), ("pool", pa.string()), ("token0", pa.string()), ("token1", pa.string()),
                       ("bal0_int", pa.string()), ("bal1_int", pa.string())])
TS_SCHEMA = pa.schema([("block", pa.int64()), ("token", pa.string()), ("total_supply_int", pa.string())])
def parse_poolbal(block, data):
    pools = [{"block": block, "pool": lo(p["address"]), "token0": lo(p.get("token0")), "token1": lo(p.get("token1")),
              "bal0_int": hint(p.get("bal0")), "bal1_int": hint(p.get("bal1"))} for p in data.get("pools", [])]
    sup = [{"block": block, "token": lo(t), "total_supply_int": hint(v)} for t, v in (data.get("supply") or {}).items()]
    return {"pool_balance_series": pools, "token_supply_series": sup}

# ── block_consensus (beacon) ─────────────────────────────────────────────
BC_SCHEMA = pa.schema([("block", pa.int64()), ("slot", pa.int64()), ("proposer_index", pa.int64()), ("fee_recipient", pa.string()),
                       ("extra_data_hex", pa.string()), ("builder_tag", pa.string()), ("graffiti_hex", pa.string()), ("graffiti_text", pa.string()),
                       ("n_withdrawals", pa.int32()), ("n_blobs", pa.int32()), ("n_attestations", pa.int32()), ("exec_tx_count", pa.int32())])
def _txt(h):
    try: return bytes.fromhex(h[2:]).rstrip(b"\x00").decode("utf-8", "replace")
    except Exception: return None
def parse_beacon(block, data):
    body = data["message"]["body"]; ep = body["execution_payload"]
    return {"block_consensus": [{
        "block": block, "slot": int(data["slot"]), "proposer_index": int(data["proposer_index"]), "fee_recipient": lo(ep.get("fee_recipient")),
        "extra_data_hex": ep.get("extra_data"), "builder_tag": _txt(ep.get("extra_data") or "0x"),
        "graffiti_hex": body.get("graffiti"), "graffiti_text": _txt(body.get("graffiti") or "0x"),
        "n_withdrawals": len(ep.get("withdrawals") or []), "n_blobs": len(body.get("blob_kzg_commitments") or []),
        "n_attestations": len(body.get("attestations") or []), "exec_tx_count": int(data.get("exec_tx_count") or 0)}]}

# ── tx_selector_hist (fourbyte) ──────────────────────────────────────────
FB_SCHEMA = pa.schema([("block", pa.int64()), ("tx_index", pa.int32()), ("tx_hash", pa.string()),
                       ("selector", pa.string()), ("calldata_bytes", pa.int32()), ("n_calls", pa.int32())])
def parse_fourbyte(block, data):
    rows = []
    for ti, t in enumerate(data):
        txh = lo(t["txHash"])
        for k, n in (t.get("result") or {}).items():
            sel, _, nb = k.partition("-")
            rows.append({"block": block, "tx_index": ti, "tx_hash": txh, "selector": sel, "calldata_bytes": int(nb) if nb else None, "n_calls": int(n)})
    return {"tx_selector_hist": rows}

# ── per-address tables (contracts, accounts) ───────────────────────────
def build_contract_meta():
    src = os.path.join(P["rpc_raw"], "contracts.jsonl.gz")
    rows = []
    for line in gzip.open(src, "rt"):
        r = json.loads(line)
        rows.append({"address": lo(r["address"]), "block": r.get("block"), "is_pool_candidate": r.get("is_pool_candidate"),
                     "pool_kind": r.get("pool_kind"), "swaps_w26": r.get("swaps_w26"), "transfers_w26": r.get("transfers_w26"),
                     "token0": lo(r.get("token0")), "token1": lo(r.get("token1")), "symbol": r.get("symbol"), "name": r.get("name"),
                     "decimals": r.get("decimals"), "total_supply_int": (str(r["totalSupply"]) if r.get("totalSupply") is not None else None),
                     "symbol_raw": r.get("symbol_raw"), "name_raw": r.get("name_raw")})
    with BuildMeta("common", "l1/contract_meta", inputs=[src]) as m:
        t = pa.Table.from_pylist(rows); pq.write_table(t, os.path.join(OUT, "contract_meta.parquet"), compression="zstd"); m.rows = t.num_rows
    return len(rows)

def build_account_snapshot():
    src = os.path.join(P["rpc_raw"], "accounts.jsonl.gz")
    rows = []
    for line in gzip.open(src, "rt"):
        r = json.loads(line)
        for which in ("start", "end"):
            s = r.get(which) or {}
            rows.append({"address": lo(r["address"]), "snapshot": which, "block": s.get("block"), "nonce": s.get("nonce"),
                         "balance_int": str(s["balance"]) if s.get("balance") is not None else None, "code_size": s.get("code_size"),
                         "code_sha256": s.get("code_sha256"), "is_7702_delegation": s.get("is_7702_delegation"), "delegate": lo(s.get("delegate")),
                         "is_pool_candidate": r.get("is_pool_candidate"), "pool_kind": r.get("pool_kind"), "code_changed": r.get("code_changed")})
    with BuildMeta("common", "l1/account_snapshot", inputs=[src]) as m:
        t = pa.Table.from_pylist(rows); pq.write_table(t, os.path.join(OUT, "account_snapshot.parquet"), compression="zstd"); m.rows = t.num_rows
    return len(rows)

# ── four ledger tables: rpc_parquet → DuckDB re-materialization ─────────────────
def build_ledger():
    import duckdb
    con = duckdb.connect(); con.execute(f"PRAGMA threads={CFG['build']['duckdb_threads']}"); con.execute(f"PRAGMA memory_limit='{CFG['build']['duckdb_memory']}'")
    R = P["rpc_parquet"]; B0, B1 = CFG["range"]["first_block"], CFG["range"]["last_block"]
    where = f"WHERE block_number IN (SELECT * FROM sample)" if CFG["build"]["sample_only"] else ""
    if CFG["build"]["sample_only"]:
        con.execute("CREATE TABLE sample AS SELECT UNNEST(?::BIGINT[]) AS b", [sorted(runner.SAMPLE)])
        where = "WHERE block_number IN (SELECT b FROM sample)"
    bc = os.path.join(OUT, "block_consensus", "*.parquet")
    specs = {
        "block": f"""SELECT b.number AS block, b.hash, b.parent_hash, b.miner, b.timestamp, b.transaction_count, b.gas_used, b.gas_limit,
                       b.base_fee_per_gas, b.size, b.extra_data, b.blob_gas_used, len(b.withdrawals) AS n_withdrawals,
                       c.slot, c.proposer_index, c.fee_recipient, c.builder_tag, c.graffiti_text, c.n_blobs
                     FROM read_parquet('{R}/eth_blocks_{B0}_{B1}.parquet') b
                     LEFT JOIN read_parquet('{bc}') c ON c.block = b.number
                     {where.replace('block_number','b.number')}""",
        "tx": f"""SELECT block_number AS block, transaction_index AS tx_index, hash AS tx_hash, from_address, to_address,
                    CAST(value AS VARCHAR) AS value_int, substr(input,1,10) AS selector, (length(input)-2)/2 AS input_len, input,
                    nonce, gas, gas_price, max_fee_per_gas, max_priority_fee_per_gas, transaction_type,
                    receipt_status AS status, receipt_gas_used AS gas_used, receipt_effective_gas_price AS effective_gas_price,
                    receipt_contract_address AS contract_address, block_timestamp
                  FROM read_parquet('{R}/eth_transactions_{B0}_{B1}.parquet') {where}""",
        "log": f"""SELECT block_number AS block, transaction_index AS tx_index, transaction_hash AS tx_hash, log_index, address,
                     topics[1] AS topic0, len(topics) AS n_topics, topics, data, (length(data)-2)/2 AS data_len
                   FROM read_parquet('{R}/eth_logs_{B0}_{B1}.parquet') {where}""",
        "trace": f"""SELECT block_number AS block, transaction_index AS tx_index, transaction_hash AS tx_hash, trace_address, trace_type, call_type,
                       from_address, to_address, CAST(value AS VARCHAR) AS value_int, substr(input,1,10) AS selector, input, output,
                       gas, gas_used, subtraces, error, status, trace_id
                     FROM read_parquet('{R}/eth_traces_{B0}_{B1}.parquet') {where}""",
    }
    for name, sql in specs.items():
        out = os.path.join(OUT, f"{name}.parquet")
        with BuildMeta("common", f"l1/{name}", inputs=[f"{R}/eth_{'blocks' if name=='block' else name if name!='tx' else 'transactions'}_{B0}_{B1}.parquet"]) as m:
            con.execute(f"COPY ({sql}) TO '{out}' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 1000000)")
            m.rows = con.execute(f"SELECT count(*) FROM read_parquet('{out}')").fetchone()[0]
            print(name, m.rows, flush=True)

RAW_JOBS = {  # dataset → (parse fn, schemas)
    "calltrace": ("parse_calltrace", {"frame": FRAME_SCHEMA}),
    "statediff": ("parse_statediff", {"state_change": SC_SCHEMA}),
    "state": ("parse_state", {"pool_state_series": PS_SCHEMA}),
    "poolbal": ("parse_poolbal", {"pool_balance_series": PB_SCHEMA, "token_supply_series": TS_SCHEMA}),
    "beacon": ("parse_beacon", {"block_consensus": BC_SCHEMA}),
    "fourbyte": ("parse_fourbyte", {"tx_selector_hist": FB_SCHEMA}),
}

def build_raw(dataset):
    fn, schemas = RAW_JOBS[dataset]
    with BuildMeta("common", f"l1/{dataset}", inputs=runner.chunk_files(dataset)[:1], extra={"dataset": dataset}) as m:
        total = runner.run_chunks(dataset, "build_l1", fn, OUT, schemas=schemas, log=LOG)
        m.rows = total; m.extra = {"tables": total}

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("what", nargs="?", default="all"); ap.add_argument("--sample", action="store_true")
    a = ap.parse_args()
    if a.sample: CFG["build"]["sample_only"] = True
    os.makedirs(OUT, exist_ok=True)
    order = ["beacon", "state", "poolbal", "fourbyte", "statediff", "calltrace"]
    if a.what == "all":
        for d in order: build_raw(d)
        build_contract_meta(); build_account_snapshot(); build_ledger()
    elif a.what in RAW_JOBS: build_raw(a.what)
    elif a.what == "contracts": build_contract_meta()
    elif a.what == "accounts": build_account_snapshot()
    elif a.what == "ledger": build_ledger()
    else: raise SystemExit(f"unknown {a.what}")
