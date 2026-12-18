# -*- coding: utf-8 -*-
"""P2 — common L2 action decoding (shared by all plans).
  event_action      log → action (Transfer·Swap·LP·WETH·Lending·Liquidation·Admin·ERC1155·CoW·named_event)
  call_action       frames (selector decoding, failed frames included, STATICCALL excluded)
  native_transfer   frames with value>0
  contract_create   CREATE/CREATE2 frames
  pool_state_change decoded pool storage changes (V2 slot8 / V3 slot0·slot4)  ← L2 surface of the legacy plan-B decoded_from(storage) edge
  emits             log↔frame linking edges (exact / ambiguous:n, conf=1/n)
Every row: source_kind + canonical key (tx_hash, log_index | trace_address | (address, slot)).
Usage: python build_l2.py [events|frames|poolstate|emits|all] [--sample]
"""
import os, sys, json, argparse, time
from concurrent.futures import ProcessPoolExecutor, as_completed
import duckdb, pyarrow as pa, pyarrow.parquet as pq
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from meta import CFG, P, ROOT, BuildMeta
import runner
from Crypto.Hash import keccak

OUT = os.path.join(ROOT, "common", "l2"); L1 = os.path.join(ROOT, "common", "l1")
LOG = os.path.join(ROOT, "common", "logs", "build_l2.log")
R = P["rpc_parquet"]; B0, B1 = CFG["range"]["first_block"], CFG["range"]["last_block"]
LOGS = f"{R}/eth_logs_{B0}_{B1}.parquet"
EVREG = f"{P['sig_registry']}/event_signature_registry.parquet"
FNREG = f"{P['sig_registry']}/function_signature_registry.parquet"

def topic0(sig): return "0x" + keccak.new(digest_bits=256, data=sig.encode()).hexdigest()
def sel(sig): return topic0(sig)[:10]
def lo(x): return x.lower() if isinstance(x, str) else x

# ── event specs: signature → (kind, protocol, fields). field = (col, src, typ); src 't1'..(indexed) | 'd0'..(data word)
#    a col of the form 'x:name' goes into extra (JSON). typ ∈ addr|uint|int|b32|bool
SPECS = {
 # tokens
 "Transfer(address,address,uint256)":            ("transfer", "erc20", [("actor","t1","addr"),("recipient","t2","addr"),("amount_int","d0","uint")]),  # split into ERC-20/721/non-standard by n_topics (in code)
 "TransferShares(address,address,uint256)":      ("transfer_shares", "steth", [("actor","t1","addr"),("recipient","t2","addr"),("amount_int","d0","uint")]),
 "TransferSingle(address,address,address,uint256,uint256)": ("transfer_1155", "erc1155", [("x:operator","t1","addr"),("actor","t2","addr"),("recipient","t3","addr"),("token_id","d0","uint"),("amount_int","d1","uint")]),
 "Approval(address,address,uint256)":            ("approval", "erc20", [("actor","t1","addr"),("recipient","t2","addr"),("amount_int","d0","uint")]),
 "Deposit(address,uint256)":                     ("weth_wrap", "weth", [("recipient","t1","addr"),("amount_int","d0","uint")]),
 "Withdrawal(address,uint256)":                  ("weth_unwrap", "weth", [("actor","t1","addr"),("amount_int","d0","uint")]),
 # swaps (d0/d1 are converted to pool-side signs in post-processing)
 "Swap(address,uint256,uint256,uint256,uint256,address)": ("swap", "uniswap_v2", [("actor","t1","addr"),("recipient","t2","addr"),("x:a0in","d0","uint"),("x:a1in","d1","uint"),("x:a0out","d2","uint"),("x:a1out","d3","uint")]),
 "Swap(address,address,int256,int256,uint160,uint128,int24)": ("swap", "uniswap_v3", [("actor","t1","addr"),("recipient","t2","addr"),("x:amount0","d0","int"),("x:amount1","d1","int"),("x:sqrt_price_x96","d2","uint"),("x:liquidity","d3","uint"),("x:tick","d4","int")]),
 "Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)": ("swap", "uniswap_v4", [("pool_id","t1","b32"),("actor","t2","addr"),("x:amount0","d0","int"),("x:amount1","d1","int"),("x:sqrt_price_x96","d2","uint"),("x:liquidity","d3","uint"),("x:tick","d4","int"),("x:fee","d5","uint")]),
 "TokenExchange(address,int128,uint256,int128,uint256)": ("swap", "curve", [("actor","t1","addr"),("x:sold_id","d0","int"),("amount_int","d1","uint"),("x:bought_id","d2","int"),("amount2_int","d3","uint")]),
 "TokenExchange(address,uint256,uint256,uint256,uint256)": ("swap", "curve", [("actor","t1","addr"),("x:sold_id","d0","uint"),("amount_int","d1","uint"),("x:bought_id","d2","uint"),("amount2_int","d3","uint")]),
 "TokenExchangeUnderlying(address,int128,uint256,int128,uint256)": ("swap", "curve", [("actor","t1","addr"),("x:sold_id","d0","int"),("amount_int","d1","uint"),("x:bought_id","d2","int"),("amount2_int","d3","uint")]),
 "Swap(bytes32,address,address,uint256,uint256)": ("swap", "balancer", [("pool_id","t1","b32"),("asset","t2","addr"),("asset2","t3","addr"),("amount_int","d0","uint"),("amount2_int","d1","uint")]),
 "Sync(uint112,uint112)":                        ("sync", "uniswap_v2", [("x:reserve0","d0","uint"),("x:reserve1","d1","uint")]),
 # LP
 "Mint(address,uint256,uint256)":                ("lp_mint", "uniswap_v2", [("actor","t1","addr"),("x:amount0","d0","uint"),("x:amount1","d1","uint")]),
 "Burn(address,uint256,uint256,address)":        ("lp_burn", "uniswap_v2", [("actor","t1","addr"),("x:amount0","d0","uint"),("x:amount1","d1","uint"),("recipient","t2","addr")]),
 "Mint(address,address,int24,int24,uint128,uint256,uint256)": ("lp_mint", "uniswap_v3", [("x:sender","d0","addr"),("actor","t1","addr"),("x:tick_lower","t2","int"),("x:tick_upper","t3","int"),("x:liquidity","d1","uint"),("x:amount0","d2","uint"),("x:amount1","d3","uint")]),
 "Burn(address,int24,int24,uint128,uint256,uint256)": ("lp_burn", "uniswap_v3", [("actor","t1","addr"),("x:tick_lower","t2","int"),("x:tick_upper","t3","int"),("x:liquidity","d0","uint"),("x:amount0","d1","uint"),("x:amount1","d2","uint")]),
 "Collect(address,address,int24,int24,uint128,uint128)": ("lp_collect", "uniswap_v3", [("actor","t1","addr"),("recipient","d0","addr"),("x:tick_lower","t2","int"),("x:tick_upper","t3","int"),("x:amount0","d1","uint"),("x:amount1","d2","uint")]),
 # lending (Aave v3)
 "Supply(address,address,address,uint256,uint16)": ("lend_supply", "aave_v3", [("asset","t1","addr"),("actor","d0","addr"),("recipient","t2","addr"),("amount_int","d1","uint")]),
 "Withdraw(address,address,address,uint256)":    ("lend_withdraw", "aave_v3", [("asset","t1","addr"),("actor","t2","addr"),("recipient","t3","addr"),("amount_int","d0","uint")]),
 "Borrow(address,address,address,uint256,uint8,uint256,uint16)": ("lend_borrow", "aave_v3", [("asset","t1","addr"),("actor","d0","addr"),("recipient","t2","addr"),("amount_int","d1","uint"),("x:rate_mode","d2","uint"),("x:borrow_rate","d3","uint")]),
 "Repay(address,address,address,uint256,bool)":  ("lend_repay", "aave_v3", [("asset","t1","addr"),("recipient","t2","addr"),("actor","t3","addr"),("amount_int","d0","uint"),("x:use_atokens","d1","bool")]),
 "FlashLoan(address,address,address,uint256,uint8,uint256,uint16)": ("flashloan", "aave_v3", [("recipient","t1","addr"),("actor","d0","addr"),("asset","t2","addr"),("amount_int","d1","uint"),("x:premium","d3","uint")]),
 "ReserveDataUpdated(address,uint256,uint256,uint256,uint256,uint256)": ("lend_reserve_update", "aave_v3", [("asset","t1","addr"),("x:liquidity_rate","d0","uint"),("x:variable_rate","d1","uint")]),
 # the 8 liquidation events (QA T3 list) + Comet AbsorbCollateral
 "LiquidationCall(address,address,address,uint256,uint256,address,bool)": ("liquidation", "aave_v3", [("asset","t1","addr"),("asset2","t2","addr"),("recipient","t3","addr"),("amount_int","d0","uint"),("amount2_int","d1","uint"),("actor","d2","addr"),("x:receive_atoken","d3","bool")]),
 "LiquidateBorrow(address,address,uint256,address,uint256)": ("liquidation", "compound_v2", [("actor","d0","addr"),("recipient","d1","addr"),("amount2_int","d2","uint"),("asset","d3","addr"),("amount_int","d4","uint")]),
 "AbsorbDebt(address,address,uint256,uint256)":  ("liquidation", "compound_v3", [("actor","t1","addr"),("recipient","t2","addr"),("amount_int","d0","uint"),("x:usd_value","d1","uint")]),
 "AbsorbCollateral(address,address,address,uint256,uint256)": ("liquidation_collateral", "compound_v3", [("actor","t1","addr"),("recipient","t2","addr"),("asset","t3","addr"),("amount_int","d0","uint"),("x:usd_value","d1","uint")]),
 "Liquidate(address,address,address,uint256,uint256,uint256,uint256)": ("liquidation", "euler_v2", [("actor","t1","addr"),("recipient","t2","addr"),("asset","t3","addr"),("amount_int","d0","uint"),("amount2_int","d1","uint"),("x:w2","d2","uint"),("x:w3","d3","uint")]),
 "Bite(bytes32,address,uint256,uint256,uint256,address,uint256)": ("liquidation", "maker", [("pool_id","t1","b32"),("recipient","t2","addr"),("x:ink","d0","uint"),("x:art","d1","uint"),("x:tab","d2","uint"),("actor","d3","addr"),("x:id","d4","uint")]),
 "Bark(bytes32,address,uint256,uint256,uint256,address,uint256)": ("liquidation", "maker", [("pool_id","t1","b32"),("recipient","t2","addr"),("x:ink","d0","uint"),("x:art","d1","uint"),("x:due","d2","uint"),("x:clip","d3","addr"),("x:id","d4","uint")]),
 "Liquidate(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)": ("liquidation", "morpho_blue", [("pool_id","t1","b32"),("actor","t2","addr"),("recipient","t3","addr"),("amount_int","d0","uint"),("x:repaid_shares","d1","uint"),("amount2_int","d2","uint"),("x:bad_debt_assets","d3","uint"),("x:bad_debt_shares","d4","uint")]),
 # permissions / admin
 "Paused(address)":                              ("admin_paused", "generic", [("actor","d0","addr")]),
 "Unpaused(address)":                            ("admin_unpaused", "generic", [("actor","d0","addr")]),
 "Upgraded(address)":                            ("admin_upgraded", "generic", [("recipient","t1","addr")]),
 "OwnershipTransferred(address,address)":        ("admin_ownership", "generic", [("actor","t1","addr"),("recipient","t2","addr")]),
 "AddedOwner(address)":                          ("safe_owner_added", "safe", [("recipient","d0","addr")]),
 "RemovedOwner(address)":                        ("safe_owner_removed", "safe", [("recipient","d0","addr")]),
 # settlement
 "Trade(address,address,address,uint256,uint256,uint256,bytes)": ("agg_trade", "cow", [("actor","t1","addr"),("asset","d0","addr"),("asset2","d1","addr"),("amount_int","d2","uint"),("amount2_int","d3","uint"),("x:fee","d4","uint")]),
}
SPEC_BY_TOPIC = {topic0(s): (s,) + v for s, v in SPECS.items()}
T_TRANSFER = topic0("Transfer(address,address,uint256)")
LIQ_SELECTORS = {  # QA T3 selector rules
 "0x00a718a9": ("liquidationCall", "aave_v3", ["addr","addr","addr","uint","bool"]),
 "0xf5e3c462": ("liquidateBorrow", "compound_v2", ["addr","uint","addr"]),
 "0x6f70e66f": ("liquidate", "euler_v2", None), "0xc3cecfd2": ("absorb", "compound_v3", None), "0xd8eabcb8": ("liquidate", "morpho_blue", None),
}

def _val(hexword, typ):
    if hexword is None: return None
    b = bytes.fromhex(hexword)
    if typ == "addr": return "0x" + b[-20:].hex()
    if typ == "uint": return str(int.from_bytes(b, "big"))
    if typ == "int": return str(int.from_bytes(b, "big", signed=True))
    if typ == "bool": return bool(int.from_bytes(b, "big"))
    if typ == "b32": return "0x" + b.hex()
    return "0x" + b.hex()

EA_COLS = ["block","tx_index","tx_hash","log_index","contract","topic0","n_topics","kind","protocol","name","declaration","decoded",
           "actor","recipient","asset","asset2","amount_int","amount2_int","pool_id","token_id","d0_int","d1_int","extra","source_kind"]
EA_SCHEMA = pa.schema([(c, pa.int64() if c in ("block","tx_index","log_index") else pa.int32() if c=="n_topics" else pa.bool_() if c=="decoded" else pa.string()) for c in EA_COLS])

def decode_log(row, names):
    """row: dict(block, tx_index, tx_hash, log_index, address, topics(list), data) → event_action dict or None"""
    t0 = row["topics"][0] if row["topics"] else None
    if t0 is None: return None
    base = {"block": row["block"], "tx_index": row["tx_index"], "tx_hash": row["tx_hash"], "log_index": row["log_index"],
            "contract": row["address"], "topic0": t0, "n_topics": len(row["topics"]), "kind": None, "protocol": None, "name": None,
            "declaration": None, "decoded": False, "actor": None, "recipient": None, "asset": None, "asset2": None, "amount_int": None,
            "amount2_int": None, "pool_id": None, "token_id": None, "d0_int": None, "d1_int": None, "extra": None, "source_kind": "log"}
    spec = SPEC_BY_TOPIC.get(t0)
    if spec is None:
        nm = names.get(t0)
        if nm is None: return None                      # undecoded logs stay in L1 only
        base.update(kind="named_event", protocol="generic", name=nm[0], declaration=nm[1]); return base
    sig, kind, proto, fields = spec
    topics = row["topics"]; data = row["data"] or "0x"
    dw = [data[2 + 64 * i: 2 + 64 * (i + 1)] for i in range((len(data) - 2) // 64)]
    def src(s):
        if s[0] == "t":
            i = int(s[1:]); return topics[i][2:] if i < len(topics) else None
        i = int(s[1:]); return dw[i] if i < len(dw) else None
    base.update(kind=kind, protocol=proto, name=sig.split("(")[0], declaration=sig, decoded=True)
    if t0 == T_TRANSFER:   # ERC-20 / ERC-721 / non-standard
        nt = len(topics)
        if nt == 3:
            base.update(asset=row["address"], actor=_val(src("t1"), "addr"), recipient=_val(src("t2"), "addr"), amount_int=_val(src("d0"), "uint"), protocol="erc20")
        elif nt == 4:
            base.update(asset=row["address"], actor=_val(src("t1"), "addr"), recipient=_val(src("t2"), "addr"), token_id=_val(src("t3"), "uint"), amount_int="1", protocol="erc721", kind="transfer_nft")
        elif nt == 1 and len(dw) >= 3:
            base.update(asset=row["address"], actor=_val(dw[0], "addr"), recipient=_val(dw[1], "addr"), amount_int=_val(dw[2], "uint"), protocol="nonstandard", kind="transfer_nonstd")
        else:
            base.update(asset=row["address"], protocol="nonstandard", kind="transfer_nonstd", decoded=False)
        return base
    extra = {}
    for col, s, typ in fields:
        v = _val(src(s), typ)
        if col.startswith("x:"): extra[col[2:]] = v
        else: base[col] = v
    # pool-side signed deltas
    if kind == "swap":
        if proto == "uniswap_v2":
            base["d0_int"] = str(int(extra["a0in"]) - int(extra["a0out"])); base["d1_int"] = str(int(extra["a1in"]) - int(extra["a1out"])); base["asset"] = row["address"]
        elif proto == "uniswap_v3":
            base["d0_int"], base["d1_int"] = extra["amount0"], extra["amount1"]; base["asset"] = row["address"]
        elif proto == "uniswap_v4":   # V4 BalanceDelta is user-side (negative = user pays) → flip the sign for the pool side
            base["d0_int"] = str(-int(extra["amount0"])); base["d1_int"] = str(-int(extra["amount1"])); extra["sign_note"] = "pool = -user_delta"
    elif kind in ("lp_mint", "lp_burn", "lp_collect") and "amount0" in extra:
        sgn = 1 if kind == "lp_mint" else -1
        base["d0_int"] = str(sgn * int(extra["amount0"])); base["d1_int"] = str(sgn * int(extra["amount1"])); base["asset"] = row["address"]
    elif kind == "sync":
        base["asset"] = row["address"]
    if kind in ("transfer_shares", "weth_wrap", "weth_unwrap", "approval", "transfer_1155"): base["asset"] = row["address"]
    base["extra"] = json.dumps(extra, ensure_ascii=False) if extra else None
    return base

def _events_worker(args):
    lo_b, hi_b, out_path, names = args
    con = duckdb.connect(); con.execute("PRAGMA threads=2")
    rows = con.execute(f"""SELECT block_number AS block, transaction_index AS tx_index, transaction_hash AS tx_hash, log_index, address, topics, data
                           FROM read_parquet('{LOGS}') WHERE block_number BETWEEN {lo_b} AND {hi_b}""").fetch_arrow_table().to_pylist()
    out = []
    for r in rows:
        try:
            d = decode_log(r, names)
        except Exception as e:
            d = None
        if d: out.append(d)
    n = 0
    if out:
        t = pa.Table.from_pylist(out, schema=EA_SCHEMA); pq.write_table(t, out_path, compression="zstd"); n = t.num_rows
    return f"{lo_b}_{hi_b}", n, len(rows)

def build_events():
    con = duckdb.connect()
    names = {r[0]: (r[1], r[2]) for r in con.execute(f"SELECT observed_key, name, declaration FROM read_parquet('{EVREG}') WHERE resolved").fetchall()}
    od = os.path.join(OUT, "event_action"); os.makedirs(od, exist_ok=True)
    ranges = [(b, min(b + 499, B1)) for b in range(B0, B1 + 1, 500)]
    if CFG["build"]["sample_only"]:
        ranges = [r for r in ranges if any(r[0] <= x <= r[1] for x in runner.SAMPLE)]
    logf = open(LOG, "a")
    def emit(s):
        line = time.strftime("[%H:%M:%S] ") + s; print(line, flush=True); logf.write(line + "\n"); logf.flush()
    emit(f"events ranges={len(ranges)}")
    tot = tot_in = 0; done = 0
    with BuildMeta("common", "l2/event_action", inputs=[LOGS, EVREG]) as m, ProcessPoolExecutor(max_workers=CFG["build"]["workers"]) as ex:
        futs = [ex.submit(_events_worker, (a, b, os.path.join(od, f"part_{a}_{b}.parquet"), names)) for a, b in ranges]
        for fu in as_completed(futs):
            key, n, nin = fu.result(); tot += n; tot_in += nin; done += 1
            if done % 10 == 0 or done == len(ranges): emit(f"  events {done}/{len(ranges)} actions={tot} logs={tot_in}")
        m.rows = tot; m.extra = {"logs_seen": tot_in}
    emit(f"done events actions={tot} logs={tot_in}")

# ── frame-based: call_action · native_transfer · contract_create ──────────
def _decode_liq_args(selector, inp):
    spec = LIQ_SELECTORS.get(selector)
    if not spec or not spec[2] or not inp or len(inp) < 10: return None
    body = inp[10:]; dw = [body[64 * i: 64 * (i + 1)] for i in range(len(body) // 64)]
    names = {"0x00a718a9": ["collateral_asset", "debt_asset", "user", "debt_to_cover", "receive_atoken"], "0xf5e3c462": ["borrower", "repay_amount", "ctoken_collateral"]}[selector]
    return json.dumps({k: _val(dw[i], t) if i < len(dw) else None for i, (k, t) in enumerate(zip(names, spec[2]))})

def build_frames():
    con = duckdb.connect(); con.execute(f"PRAGMA threads={CFG['build']['duckdb_threads']}"); con.execute(f"PRAGMA memory_limit='{CFG['build']['duckdb_memory']}'")
    FR = f"{L1}/frame/*.parquet"
    con.execute(f"CREATE TABLE fn AS SELECT observed_key AS selector, name, declaration FROM read_parquet('{FNREG}') WHERE resolved")
    # call_action: STATICCALL excluded (read-only), SELFDESTRUCT gets its own kind
    with BuildMeta("common", "l2/call_action", inputs=[FNREG]) as m:
        out = os.path.join(OUT, "call_action.parquet")
        con.execute(f"""COPY (
          SELECT f.block, f.tx_index, f.tx_hash, f.trace_address, f.depth, f.type AS call_type,
                 f.from_address AS caller, f.to_address AS callee, f.selector, fn.name, fn.declaration,
                 CASE WHEN f.type='SELFDESTRUCT' THEN 'selfdestruct' WHEN f.type LIKE 'CREATE%' THEN 'create' WHEN fn.name IS NULL THEN 'unresolved_call' ELSE 'call' END AS kind,
                 f.value_int, (f.error IS NOT NULL) AS failed, f.error, f.revert_reason, f.input_len, f.n_calls,
                 CASE WHEN f.selector IN ({",".join(f"'{s}'" for s in LIQ_SELECTORS)}) THEN f.input ELSE NULL END AS liq_input,
                 'frame' AS source_kind
          FROM read_parquet('{FR}') f LEFT JOIN fn ON fn.selector = f.selector
          WHERE f.type <> 'STATICCALL' AND (fn.name IS NOT NULL OR f.error IS NOT NULL OR f.value_int <> '0' OR f.type NOT IN ('CALL','DELEGATECALL'))
        ) TO '{out}' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 1000000)""")
        m.rows = con.execute(f"SELECT count(*) FROM read_parquet('{out}')").fetchone()[0]; print("call_action", m.rows, flush=True)
    # decode liquidation selector arguments (few rows) → call_action_liq_args
    rows = con.execute(f"SELECT tx_hash, trace_address, selector, liq_input FROM read_parquet('{OUT}/call_action.parquet') WHERE liq_input IS NOT NULL").fetchall()
    liq = [{"tx_hash": a, "trace_address": b, "selector": c, "name": LIQ_SELECTORS[c][0], "protocol": LIQ_SELECTORS[c][1], "args": _decode_liq_args(c, d)} for a, b, c, d in rows]
    with BuildMeta("common", "l2/call_action_liq_args") as m:
        t = pa.Table.from_pylist(liq) if liq else pa.table({"tx_hash": pa.array([], pa.string())})
        pq.write_table(t, os.path.join(OUT, "call_action_liq_args.parquet"), compression="zstd"); m.rows = t.num_rows
    with BuildMeta("common", "l2/native_transfer") as m:
        out = os.path.join(OUT, "native_transfer.parquet")
        con.execute(f"""COPY (SELECT block, tx_index, tx_hash, trace_address, depth, type AS call_type, from_address, to_address, value_int,
                                     (depth=0) AS is_root, (error IS NOT NULL) AS failed, 'frame' AS source_kind
                              FROM read_parquet('{FR}') WHERE value_int <> '0' AND type IN ('CALL','CREATE','CREATE2','SELFDESTRUCT','CALLCODE'))
                        TO '{out}' (FORMAT PARQUET, COMPRESSION ZSTD)""")
        m.rows = con.execute(f"SELECT count(*) FROM read_parquet('{out}')").fetchone()[0]; print("native_transfer", m.rows, flush=True)
    with BuildMeta("common", "l2/contract_create") as m:
        out = os.path.join(OUT, "contract_create.parquet")
        con.execute(f"""COPY (SELECT block, tx_index, tx_hash, trace_address, depth, type AS create_type, from_address AS creator, to_address AS address,
                                     value_int, (error IS NOT NULL) AS failed, error, output_len AS code_len, 'frame' AS source_kind
                              FROM read_parquet('{FR}') WHERE type IN ('CREATE','CREATE2'))
                        TO '{out}' (FORMAT PARQUET, COMPRESSION ZSTD)""")
        m.rows = con.execute(f"SELECT count(*) FROM read_parquet('{out}')").fetchone()[0]; print("contract_create", m.rows, flush=True)

# ── pool_state_change: decoding pool storage changes ──────────────────────
SLOT0 = "0x" + "0" * 64; SLOT4 = "0x" + "0" * 63 + "4"; SLOT8 = "0x" + "0" * 63 + "8"
def _v2_res(h):
    v = int(h, 16); return str(v & ((1 << 112) - 1)), str((v >> 112) & ((1 << 112) - 1)), (v >> 224) & 0xffffffff
def _v3_slot0(h):
    b = bytes.fromhex(h[2:]); v = int.from_bytes(b, "big")
    sqrt = v & ((1 << 160) - 1); tick = (v >> 160) & 0xffffff
    if tick >= 1 << 23: tick -= 1 << 24
    return str(sqrt), tick
def build_poolstate():
    con = duckdb.connect(); con.execute(f"PRAGMA threads={CFG['build']['duckdb_threads']}"); con.execute(f"PRAGMA memory_limit='{CFG['build']['duckdb_memory']}'")
    rows = con.execute(f"""SELECT s.block, s.tx_index, s.tx_hash, s.address, c.pool_kind, s.slot, s.op, s.from_hex, s.to_hex
                           FROM read_parquet('{L1}/state_change/*.parquet') s JOIN read_parquet('{L1}/contract_meta.parquet') c ON c.address = s.address
                           WHERE s.kind='storage' AND c.pool_kind IS NOT NULL
                             AND ((c.pool_kind='univ2' AND s.slot='{SLOT8}') OR (c.pool_kind='univ3' AND s.slot IN ('{SLOT0}','{SLOT4}')))""").fetchall()
    out = []
    for block, ti, txh, addr, kind, slot, op, fh, th in rows:
        r = {"block": block, "tx_index": ti, "tx_hash": txh, "pool": addr, "pool_kind": kind, "slot": slot, "op": op,
             "reserve0_before": None, "reserve1_before": None, "reserve0_after": None, "reserve1_after": None,
             "sqrt_price_before": None, "sqrt_price_after": None, "tick_before": None, "tick_after": None,
             "liquidity_before": None, "liquidity_after": None, "source_kind": "state"}
        if kind == "univ2":
            if fh: r["reserve0_before"], r["reserve1_before"], _ = _v2_res(fh)
            if th: r["reserve0_after"], r["reserve1_after"], _ = _v2_res(th)
        elif slot == SLOT0:
            if fh: r["sqrt_price_before"], r["tick_before"] = _v3_slot0(fh)
            if th: r["sqrt_price_after"], r["tick_after"] = _v3_slot0(th)
        else:
            if fh: r["liquidity_before"] = str(int(fh, 16))
            if th: r["liquidity_after"] = str(int(th, 16))
        out.append(r)
    with BuildMeta("common", "l2/pool_state_change") as m:
        t = pa.Table.from_pylist(out); pq.write_table(t, os.path.join(OUT, "pool_state_change.parquet"), compression="zstd"); m.rows = t.num_rows
    print("pool_state_change", len(out), flush=True)

# ── emits: linking logs ↔ frames ──────────────────────────────────────────
def build_emits(max_ambiguous=8):
    """Log↔frame linking. The full candidate-pair set is 1.96 billion rows (50 frames per log on average), so it is not stored:
    emits_summary (one row per log: n_candidates, match_kind) + emits (all exact matches; for ambiguous ones, candidate rows only when n ≤ max_ambiguous)."""
    con = duckdb.connect(); con.execute(f"PRAGMA threads={CFG['build']['duckdb_threads']}"); con.execute(f"PRAGMA memory_limit='{CFG['build']['duckdb_memory']}'")
    con.execute(f"""CREATE TABLE cand AS
        SELECT l.transaction_hash AS tx_hash, l.log_index, f.trace_address, f.depth
        FROM read_parquet('{LOGS}') l
        JOIN read_parquet('{L1}/frame/*.parquet') f
          ON f.tx_hash = l.transaction_hash AND f.to_address = l.address AND f.type IN ('CALL','CREATE','CREATE2','CALLCODE')""")
    con.execute("CREATE TABLE summ AS SELECT tx_hash, log_index, count(*) AS n_candidates FROM cand GROUP BY 1,2")
    with BuildMeta("common", "l2/emits_summary") as m:
        out = os.path.join(OUT, "emits_summary.parquet")
        con.execute(f"""COPY (SELECT tx_hash, log_index, n_candidates, CASE WHEN n_candidates=1 THEN 'exact' ELSE 'ambiguous:' || n_candidates END AS match_kind FROM summ)
                        TO '{out}' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 1000000)""")
        m.rows = con.execute(f"SELECT count(*) FROM read_parquet('{out}')").fetchone()[0]
        st = con.execute("SELECT count(*) FILTER (WHERE n_candidates=1), count(*), sum(n_candidates) FROM summ").fetchone()
        m.extra = {"logs_exact": st[0], "logs_matched": st[1], "candidate_pairs_total": st[2], "logs_total": con.execute(f"SELECT count(*) FROM read_parquet('{LOGS}')").fetchone()[0]}
    with BuildMeta("common", "l2/emits", extra={"max_ambiguous": max_ambiguous}) as m:
        out = os.path.join(OUT, "emits.parquet")
        con.execute(f"""COPY (SELECT c.tx_hash, c.log_index, c.trace_address, c.depth, s.n_candidates,
                                     CASE WHEN s.n_candidates=1 THEN 'exact' ELSE 'ambiguous:' || s.n_candidates END AS match_kind, 1.0 / s.n_candidates AS conf
                              FROM cand c JOIN summ s USING (tx_hash, log_index) WHERE s.n_candidates <= {max_ambiguous})
                        TO '{out}' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 1000000)""")
        m.rows = con.execute(f"SELECT count(*) FROM read_parquet('{out}')").fetchone()[0]
    print("emits", m.rows, flush=True)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("what", nargs="?", default="all"); ap.add_argument("--sample", action="store_true")
    a = ap.parse_args()
    if a.sample: CFG["build"]["sample_only"] = True
    os.makedirs(OUT, exist_ok=True)
    if a.what in ("events", "all"): build_events()
    if a.what in ("frames", "all"): build_frames()
    if a.what in ("poolstate", "all"): build_poolstate()
    if a.what in ("emits", "all"): build_emits()
