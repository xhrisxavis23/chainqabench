# -*- coding: utf-8 -*-
"""Plan C G3 — materializes the analytical-unit tables (T3 rulebook §4: "do not generate candidates; replace them with the definition of the analytical unit").
Units = pair · cycle_tx · run · liq_bundle · sweep_star · pool_window (window units are created per question — see scope.py).
Every row: boundary_rule_id · rulebook_version · structural attributes only (no claim outcomes).  Inputs are the common L1·L2 (Store) only — no QA scripts are imported.
Outputs:  C/g3/<unit>.parquet · C/membership/<unit>.parquet (shared schema) · C/edges/{realizes(→membership) · contains · precedes · same_initiator · overlaps}
Usage:  python3 build_g3.py [--dev]     (--dev = blocks 25369414–25369913 only)
"""
import os, sys, json, time, argparse, collections
import pyarrow as pa, pyarrow.parquet as pq
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../../common/src")))
from meta import CFG, P, ROOT, BuildMeta
from store import Store
from Crypto.Hash import keccak

C = os.path.join(ROOT, "C"); G3 = os.path.join(C, "g3"); MEM = os.path.join(C, "membership"); ED = os.path.join(C, "edges"); LOGD = os.path.join(C, "logs"); TMP = os.path.join(C, "_tmp")
for d in (G3, MEM, ED, LOGD, TMP): os.makedirs(d, exist_ok=True)
B0, B1 = CFG["range"]["first_block"], CFG["range"]["last_block"]
WIN = CFG["retriever"]["scope"]["window_default_blocks"]
RB_DIR = P["rulebook"]
RULEBOOK_VERSION = "rulebook_0827/T3_mev_adjudication_rulebook_v0.1_2026-09-03 + T4_amm_wash_trading_rulebook_v0.3_2026-08-25 + T2_cex_attribution_rulebook_v0.3_2026-08-25"
RB = {"pair": "T3-v0.1 §4 sandwich: same pool(addr+poolId) · ordered pair · j.block-i.block ≤ 5 · no direction/sender/victim/success filter",
      "cycle_tx": "T3-v0.1 §4 arbitrage: tx with ≥2 swaps (6 venue topic0), no other condition",
      "liq_bundle": "T3-v0.1 §4 liquidation: tx in (liquidation event topic0 set) ∪ (liquidation function selector set)",
      "run": "T4-v0.3 §6.1/§6.4: UniV2 pool · time-ordered consecutive swaps with identical transaction.from (maximal run; all lengths kept, 2–10 is the rulebook range)",
      "sweep_star": "T2-v0.3 §4.3 sweep / w26_labeling p3+p6: hub = sink of single-out feeders (ETH value traces ∪ token transfers), sink not a contract, feeders ≥ 500",
      "pool_window": f"pool × {WIN}-block window summary (scope helper, not a rulebook unit)"}

def topic0(sig): return "0x" + keccak.new(digest_bits=256, data=sig.encode()).hexdigest()
def sel(sig): return topic0(sig)[:10]
# swap surface — the 6 venue signatures of the T3 rulebook / QA computation (the Curve NG uint256 variant is not in the QA surface → excluded)
VENUE_SIG = {"univ2": "Swap(address,uint256,uint256,uint256,uint256,address)", "univ3": "Swap(address,address,int256,int256,uint160,uint128,int24)",
             "univ4": "Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)", "curve": "TokenExchange(address,int128,uint256,int128,uint256)",
             "curve_und": "TokenExchangeUnderlying(address,int128,uint256,int128,uint256)", "balancer": "Swap(bytes32,address,address,uint256,uint256)"}
SWAP_T0 = {k: topic0(v) for k, v in VENUE_SIG.items()}
# liquidation — the 8 explicit events used by the QA ∪ 5 selectors (as defined by items C-T3-14/15/16) · 38 topics matched by the rulebook regex / 33 after a semantic audit
LIQ_SIG8 = ["LiquidationCall(address,address,address,uint256,uint256,address,bool)", "LiquidationCall(address,address,address,uint256,uint256,address)",
            "LiquidateBorrow(address,address,uint256,address,uint256)", "AbsorbDebt(address,address,uint256,uint256)",
            "Liquidate(address,address,address,uint256,uint256,uint256,uint256)", "Bite(bytes32,address,uint256,uint256,uint256,address,uint256)",
            "Bark(bytes32,address,uint256,uint256,uint256,address,uint256)", "Liquidate(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)"]
LIQ_T8 = {topic0(s) for s in LIQ_SIG8}
LIQ_SEL = {"0x00a718a9": "liquidationCall", "0xf5e3c462": "liquidateBorrow", "0x6f70e66f": "liquidate", "0xc3cecfd2": "absorb", "0xd8eabcb8": "liquidate(MarketParams)"}
LIQ_T38 = set("""0x0211bad4030ad74b54fadd2bfc0ca77ac2478c90fe05d0b58357e7ce701ad2d4 0x0272b5a6ff5cab190795f808ef35307240b8bc0011849cb8e15c093b40b22dfb 0x105f30fcab1c07f24af9cfb8b1998a7a6bafb0594847fcf742ac5eeaf2b2eb9e
0x115609402b8e0707cb9654c5da38e5c0790ccad443a92f71160fe645aa342d04 0x1547a878dc89ad3c367b6338b4be6a65a5dd74fb77ae044da1e8747ef1f4f62f 0x1548292c70c1a3db5c87d3e6c926b6d456017b86ee5c4d3113ee5de211cd8981
0x1b9e65b359b871d74b1af1fc8b13b11635bfb097c4631b091eb762fda7e67dc7 0x1fce24c373e07f89214e9187598635036111dbb363e99f4ce498488cdc66e688 0x246873b6476f9c2a33e0de31e3a9a0d3d6e9268b413d04928209351193ed31fb
0x298637f684da70674f26509b10f07ec2fbc77a335ab1e7d6215a4b2484d8bb52 0x2a1f12d996f530f89d8038aa293f9fde81cac44b6dfd6225e3358d09b78a4a37 0x35f432a64bd3767447a456650432406c6cacb885819947a202216eeea6820ecf
0x3a84f64446e8eada995aa9da2ddbfcd9b5d5d650503b19f024096d04c05ef2a9 0x4ecae3269f800df64b16cb9f6f8b0b507018888521d1cff0841823e44bc0b00d 0x4fac0ff43299a330bce57d0579985305af580acf256a6d7977083ede81be1326
0x558a63d245d08220a137de3573129d3921e70e806adccf3a068c4723b9b3322d 0x642dd4d37ddd32036b9797cec464c0045dd2118c549066ae6b0f88e32240c2d0 0x64f7c2c46814e079964a1934953e50adc025dc52cdbeb7d8e478e9fb9bfd2c2d
0x66b108dc29b952efc76dccea9b82dce6b59fab4d9af73d8dcc9789afcad5daf6 0x77dabbf924a6f11f55b1042aa168a422b93d6d1b6db5d812f2c479c16a512da7 0x80fd9cc6b1821f4a510e45ffce6852ea3404807b5d3d833ffa85664408afcb66
0x821de4e13fff1938b3806eb2859b6a5d55111f00dcf286f8a793584228ff36f8 0x8246cc71ab01533b5bebc672a636df812f10637ad720797319d5741d5ebb3962 0x8af3f332e097df46648950728b381435d381797a595159931224e0c6bd7a1d4f
0x9850ab1af75177e4a9201c65a2cf7976d5d28e40ef63494b44366f86b2f9412e 0xa4946ede45d0c6f06a0f5ce92c9ad3b4751452d2fe0e25010783bcab57a67e41 0xab651224c0f345979ae4dd308a2c051da56f65341e3aafb2c52d621cfba6e808
0xaba5d629ca14a7d184b55def9058e247debfb64f6ccebd9782b8c9c65307ccb0 0xb3ddb4fc7f96c7847143a74ec270aed4d7b097e8a62c4632f1d2458b393231eb 0xb9eb6366767fd6bb92ecc010808da19cfcaead4874ff0779427211968357726a
0xbbc2c1f309235e173f9135b1b09af3d1f27d9d3ca6d4c62a019c87d4c03eedb3 0xc4f5fe5f8b53b02f82c56b0f69b1b04f4b1b7c9b4f2edf7632eccb55dd5544e2 0xdd58f7d570be58b8043230ef3d584683772394e113ec6ae5d3d0e06827e24122
0xdde0adb27be857d0db946bcab48f6a9f4b90b721fa0672622d5ec3de019bee3e 0xde0aa27286f5cb3a4ed853dc4823ead62d63e92cdf13de09d6aece56970721a4 0xe413a321e8681d831f4dbccbca790d2952b56f977908e45be37335533e005286
0xed06e9846d4eeeab7ba0ef79c085287948a840eb50234fd66642450a000447ca 0xfea4a7a7031887f4888d278f82f383a7efcc5d6d5e86922fd5089325fe8ae36d""".split())
LIQ_REMOVED5 = {"0x105f30fcab1c07f24af9cfb8b1998a7a6bafb0594847fcf742ac5eeaf2b2eb9e", "0x1fce24c373e07f89214e9187598635036111dbb363e99f4ce498488cdc66e688",
                "0x0272b5a6ff5cab190795f808ef35307240b8bc0011849cb8e15c093b40b22dfb", "0xc4f5fe5f8b53b02f82c56b0f69b1b04f4b1b7c9b4f2edf7632eccb55dd5544e2",
                "0x558a63d245d08220a137de3573129d3921e70e806adccf3a068c4723b9b3322d"}
LIQ_T33 = LIQ_T38 - LIQ_REMOVED5
assert len(LIQ_T38) == 38 and len(LIQ_T33) == 33
MIN_FEEDERS, SWEEP_MIN_TX, FAN_IN, FAN_OUT = 500, 3, 1000, 100
MEM_SCHEMA = pa.schema([("unit_type", pa.string()), ("unit_id", pa.string()), ("role", pa.string()), ("ordinal", pa.int32()), ("dst_type", pa.string()),
                        ("tx_hash", pa.string()), ("log_index", pa.int64()), ("trace_address", pa.string()), ("block", pa.int64())])
EDGE_SCHEMA = "src_type VARCHAR, src_id VARCHAR, dst_type VARCHAR, dst_id VARCHAR, relation VARCHAR, conf DOUBLE, via VARCHAR"

LOG = None
def log(*a):
    s = time.strftime("%H:%M:%S") + " " + " ".join(str(x) for x in a); print(s, flush=True)
    if LOG: LOG.write(s + "\n"); LOG.flush()
def q(s): return ",".join(f"'{x}'" for x in s)
def out_path(kind, name): return os.path.join({"g3": G3, "mem": MEM, "edges": ED}[kind], name + ".parquet")
def copy(con, sql, path, order=None):
    tmp = path + ".tmp"
    con.execute(f"COPY ({sql}) TO '{tmp}' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 500000)")
    os.replace(tmp, path); return con.execute(f"SELECT count(*) FROM read_parquet('{path}')").fetchone()[0]
def write_arrow(tbl, path):
    tmp = path + ".tmp"; pq.write_table(tbl, tmp, compression="zstd", row_group_size=500000); os.replace(tmp, path); return tbl.num_rows
def size_mb(path): return round(os.path.getsize(path) / 1e6, 1)

def main():
    global LOG
    ap = argparse.ArgumentParser(); ap.add_argument("--dev", action="store_true"); ap.add_argument("--threads", type=int, default=20); ap.add_argument("--memory", default="60GB")
    ap.add_argument("--only", default="")   # comma-separated steps
    args = ap.parse_args()
    lo, hi = (B0, B0 + 499) if args.dev else (B0, B1)
    LOG = open(os.path.join(LOGD, f"build_g3_{'dev' if args.dev else 'full'}_{time.strftime('%m%d_%H%M%S')}.log"), "w")
    log(f"build_g3 start dev={args.dev} range={lo}-{hi} threads={args.threads} mem={args.memory}")
    st = Store(plan=None, threads=args.threads, memory=args.memory); con = st.con
    con.execute(f"SET temp_directory='{TMP}'"); con.execute("SET preserve_insertion_order=false")
    BF = f"block BETWEEN {lo} AND {hi}"
    only = set(args.only.split(",")) if args.only else None
    def do(step): return only is None or step in only
    T = {}; summary = {"dev": args.dev, "range": [lo, hi], "tables": {}, "counts": {}, "edges": {}, "invariants": {}}
    prev_p = os.path.join(LOGD, f"build_g3_summary_{'dev' if args.dev else 'full'}.json")
    if only and os.path.exists(prev_p):
        prev = json.load(open(prev_p)); summary["tables"].update(prev.get("tables", {})); summary["counts"].update(prev.get("counts", {})); summary["edges"].update(prev.get("edges", {}))
        log(f"resume: inherited summary from {prev_p}")
    def rec(kind, name, rows, sec, extra=None):
        p = out_path(kind, name); summary["tables"][f"{kind}/{name}"] = {"rows": int(rows), "mb": size_mb(p), "sec": round(sec, 1), **(extra or {})}
        log(f"  → {kind}/{name}: {rows:,} rows, {size_mb(p)} MB, {sec:.1f}s")

    # ── 0. Swap surface (pool = address + poolId for UniV4/Balancer) + sender (tx.from) ──
    t = time.time()
    con.execute(f"""CREATE TABLE sw AS
      SELECT e.block b, e.tx_index ti, e.log_index li, e.tx_hash tx, e.contract, e.protocol, e.topic0, e.d0_int, e.d1_int,
             CASE WHEN e.protocol IN ('uniswap_v4','balancer') THEN e.contract || '/' || e.pool_id ELSE e.contract END AS pool,
             t.from_address initiator, t.to_address dest, t.status
      FROM (SELECT * FROM l2_event_action WHERE topic0 IN ({q(SWAP_T0.values())}) AND {BF}) e
      JOIN (SELECT tx_hash, from_address, to_address, status FROM l1_tx WHERE {BF}) t USING (tx_hash)""")
    con.execute("CREATE TABLE swo AS SELECT *, row_number() OVER (PARTITION BY pool ORDER BY b, ti, li) AS ord FROM sw")
    r = con.execute("SELECT count(*), count(DISTINCT tx), count(DISTINCT pool), count(DISTINCT contract) FROM swo").fetchone()
    summary["counts"]["swap_surface"] = dict(swaps=r[0], txs=r[1], pools=r[2], contracts=r[3])
    log(f"[0] swap surface: swaps={r[0]:,} txs={r[1]:,} pools={r[2]:,} contracts={r[3]:,}  {time.time()-t:.1f}s")

    # ── 1. pair ──
    if do("pair"):
        t = time.time()
        with BuildMeta("C", "g3/pair", inputs=[os.path.join(RB_DIR, "T3_rulebook.md")], extra={"boundary_rule_id": RB["pair"]}) as m:
            con.execute("""CREATE TABLE pair AS
              SELECT a.pool, a.contract, a.protocol,
                     a.tx tx_i, a.li li_i, a.b b_i, a.ti ti_i, a.ord ord_i, a.initiator sender_i,
                     b.tx tx_j, b.li li_j, b.b b_j, b.ti ti_j, b.ord ord_j, b.initiator sender_j,
                     b.b - a.b AS block_gap, b.ord - a.ord - 1 AS n_between, (a.tx = b.tx) AS same_tx
              FROM swo a JOIN swo b ON a.pool = b.pool AND b.b BETWEEN a.b AND a.b + 5
                   AND (b.b > a.b OR (b.b = a.b AND (b.ti > a.ti OR (b.ti = a.ti AND b.li > a.li))))""")
            con.execute("CREATE TABLE pair2 AS SELECT row_number() OVER (ORDER BY pool, ord_i, ord_j) AS pair_id, * FROM pair"); con.execute("DROP TABLE pair")
            n = copy(con, f"""SELECT pair_id, pool, contract, protocol, tx_i, li_i, b_i, ti_i, ord_i, sender_i, tx_j, li_j, b_j, ti_j, ord_j, sender_j, block_gap, n_between, same_tx,
                              'log' AS source_kind, '{RB["pair"]}' AS boundary_rule_id, '{RULEBOOK_VERSION}' AS rulebook_version FROM pair2 ORDER BY pair_id""", out_path("g3", "pair"))
            m.rows = n
        addr_keyed = con.execute("""SELECT count(*) FROM swo a JOIN swo b ON a.contract = b.contract AND b.b BETWEEN a.b AND a.b + 5
                   AND (b.b > a.b OR (b.b = a.b AND (b.ti > a.ti OR (b.ti = a.ti AND b.li > a.li))))""").fetchone()[0]
        summary["counts"]["pair"] = n; summary["counts"]["pair_if_address_keyed"] = addr_keyed; summary["counts"]["pair_inflation"] = addr_keyed - n
        rec("g3", "pair", n, time.time() - t, {"address_keyed": addr_keyed})
        t = time.time()
        with BuildMeta("C", "membership/pair") as m:
            m.rows = copy(con, f"""SELECT * EXCLUDE (pair_id) FROM (
                                   SELECT 'pair' unit_type, CAST(pair_id AS VARCHAR) unit_id, 'swap_i' AS "role", 0::INT ordinal, 'event_action' dst_type, tx_i tx_hash, li_i log_index, NULL::VARCHAR trace_address, b_i block, pair_id FROM pair2
                                   UNION ALL
                                   SELECT 'pair', CAST(pair_id AS VARCHAR), 'swap_j', 1::INT, 'event_action', tx_j, li_j, NULL::VARCHAR, b_j, pair_id FROM pair2) ORDER BY pair_id, ordinal""", out_path("mem", "pair"))
        rec("mem", "pair", m.rows, time.time() - t)

    def save_summary(): json.dump(summary, open(os.path.join(LOGD, f"build_g3_summary_{'dev' if args.dev else 'full'}.json"), "w"), ensure_ascii=False, indent=1, default=str)
    save_summary()
    # ── 2. cycle_tx (txs with ≥ 2 swaps) ──
    if do("cycle_tx"):
        t = time.time()
        with BuildMeta("C", "g3/cycle_tx", extra={"boundary_rule_id": RB["cycle_tx"]}) as m:
            con.execute("""CREATE TABLE cyc AS SELECT tx, any_value(b) block, any_value(ti) tx_index, any_value(initiator) sender, any_value(dest) dest, any_value(status) status,
                             count(*) n_swaps, count(DISTINCT pool) n_pools, count(DISTINCT contract) n_contracts, list_sort(list(DISTINCT protocol)) venues,
                             list_sort(list(DISTINCT pool)) pools, count(*) FILTER (WHERE protocol='uniswap_v4') n_v4
                           FROM swo GROUP BY tx HAVING count(*) >= 2""")
            # net token change from the beneficiary's view (sender ∪ destination) — ERC-20 Transfers only, Python ints (amounts beyond HUGEINT are handled in Python)
            # a tx with any amount of 36+ digits may overflow the HUGEINT sum, so it is recomputed separately with Python ints
            con.execute("""CREATE TABLE cx AS SELECT x.tx_hash, x.asset, x.actor, x.recipient, x.amount_int, c.sender, c.dest
                           FROM (SELECT tx_hash, asset, actor, recipient, amount_int FROM l2_event_action WHERE kind = 'transfer') x JOIN cyc c ON c.tx = x.tx_hash
                           WHERE x.recipient IN (c.sender, c.dest) OR x.actor IN (c.sender, c.dest)""")
            con.execute("CREATE TABLE ovft AS SELECT DISTINCT tx_hash FROM cx WHERE length(amount_int) >= 36")
            con.execute("""CREATE TABLE cnet AS
                SELECT tx_hash, asset, sum(CASE WHEN recipient IN (sender, dest) THEN v ELSE 0 END) - sum(CASE WHEN actor IN (sender, dest) THEN v ELSE 0 END) AS net, FALSE AS ovf
                FROM (SELECT *, CAST(amount_int AS HUGEINT) v FROM cx WHERE tx_hash NOT IN (SELECT tx_hash FROM ovft)) GROUP BY 1, 2""")
            ovf = {}
            for h, in con.execute("SELECT tx_hash FROM ovft").fetchall():
                d = {}; s, dd = con.execute("SELECT sender, dest FROM cyc WHERE tx=?", [h]).fetchone()
                for a, f, to, v in con.execute("SELECT asset, actor, recipient, amount_int FROM l2_event_action WHERE kind='transfer' AND tx_hash=?", [h]).fetchall():
                    if to in (s, dd): d[a] = d.get(a, 0) + int(v)
                    if f in (s, dd): d[a] = d.get(a, 0) - int(v)
                ovf[h] = d
            con.execute("""CREATE TABLE cagg AS SELECT tx_hash, json_group_object(asset, CAST(net AS VARCHAR)) net_json, count(*) n_tokens,
                             count(*) FILTER (WHERE net > 0) n_up, count(*) FILTER (WHERE net < 0) n_down FROM cnet GROUP BY 1""")
            rows = con.execute("""SELECT c.tx, c.block, c.tx_index, c.sender, c.dest, c.status, c.n_swaps, c.n_pools, c.n_contracts, c.venues, c.pools, c.n_v4,
                                         g.net_json, g.n_tokens, g.n_up, g.n_down FROM cyc c LEFT JOIN cagg g ON g.tx_hash = c.tx ORDER BY c.block, c.tx_index""").fetchall()
            recs = []
            for r in rows:
                tx, blk, ti, snd, dst, stt, ns, npl, nc, ven, pools, nv4, nj, nt, nu, nd = r
                if tx in ovf:
                    d = ovf[tx]; nj = json.dumps({k: str(v) for k, v in d.items()}); nt = len(d); nu = sum(1 for v in d.values() if v > 0); nd = sum(1 for v in d.values() if v < 0)
                recs.append({"tx_hash": tx, "block": blk, "tx_index": ti, "sender": snd, "dest": dst, "success": stt == 1, "n_swaps": ns, "n_pools": npl, "n_contracts": nc,
                             "venues": ",".join(ven), "pools": ",".join(pools[:50]), "n_v4_swaps": nv4, "net_by_token": nj, "n_tokens_moved": nt or 0, "n_tokens_up": nu or 0, "n_tokens_down": nd or 0,
                             "source_kind": "log", "boundary_rule_id": RB["cycle_tx"], "rulebook_version": RULEBOOK_VERSION})
            m.rows = write_arrow(pa.Table.from_pylist(recs), out_path("g3", "cycle_tx")); m.extra["overflow_recomputed"] = len(ovf)
        summary["counts"]["cycle_tx"] = m.rows; summary["counts"]["cycle_tx_no_v4"] = con.execute("SELECT count(*) FROM cyc WHERE n_v4 = 0").fetchone()[0]
        rec("g3", "cycle_tx", m.rows, time.time() - t, {"overflow_recomputed": len(ovf)})
        t = time.time()
        with BuildMeta("C", "membership/cycle_tx") as m:
            m.rows = copy(con, """SELECT 'cycle_tx' unit_type, s.tx unit_id, 'swap' AS "role", (row_number() OVER (PARTITION BY s.tx ORDER BY s.li) - 1)::INT ordinal, 'event_action' dst_type,
                                         s.tx tx_hash, s.li log_index, NULL::VARCHAR trace_address, s.b block FROM swo s JOIN cyc c ON c.tx = s.tx ORDER BY s.b, s.ti, s.li""", out_path("mem", "cycle_tx"))
        rec("mem", "cycle_tx", m.rows, time.time() - t)
        save_summary()

    # ── 3. run (UniV2, maximal consecutive stretch by the same sender — Python loop, integer sums) ──
    if do("run"):
        t = time.time()
        with BuildMeta("C", "g3/run", inputs=[os.path.join(RB_DIR, "T4_rulebook.md")], extra={"boundary_rule_id": RB["run"]}) as m:
            # as in the QA verdict computation, only V2 Swaps whose data is 4 words (128 bytes) — in the L2 decoding, d0_int present implies 4 words
            rows = con.execute(f"""SELECT s.pool, s.b, s.ti, s.li, s.tx, s.initiator, s.ord, s.d0_int, s.d1_int FROM swo s
                                    JOIN (SELECT tx_hash, log_index FROM l1_log WHERE topic0 = '{SWAP_T0["univ2"]}' AND data_len = 128 AND {BF}) l ON l.tx_hash = s.tx AND l.log_index = s.li
                                    WHERE s.protocol = 'uniswap_v2' AND s.d0_int IS NOT NULL ORDER BY s.pool, s.b, s.ti, s.li""").fetchall()
            runs, mem, cur = [], [], []
            def flush(cur):
                if not cur: return
                rid = len(runs); d0 = [int(x[7]) for x in cur]; d1 = [int(x[8]) for x in cur]
                runs.append({"run_id": rid, "pool": cur[0][0], "run_no": None, "initiator": cur[0][5], "length": len(cur), "first_block": cur[0][1], "last_block": cur[-1][1],
                             "span": cur[-1][1] - cur[0][1], "n_tx": len({x[4] for x in cur}), "first_tx": cur[0][4], "first_log_index": cur[0][3], "last_tx": cur[-1][4], "last_log_index": cur[-1][3],
                             "ord_first": cur[0][6], "ord_last": cur[-1][6], "d0_sum": str(sum(d0)), "d1_sum": str(sum(d1)), "d0_gross": str(sum(abs(v) for v in d0)), "d1_gross": str(sum(abs(v) for v in d1)),
                             "has_reverse_d0": any(v > 0 for v in d0) and any(v < 0 for v in d0), "has_reverse_d1": any(v > 0 for v in d1) and any(v < 0 for v in d1),
                             "source_kind": "log", "boundary_rule_id": RB["run"], "rulebook_version": RULEBOOK_VERSION})
                for k, x in enumerate(cur): mem.append({"unit_type": "run", "unit_id": str(rid), "role": "swap", "ordinal": k, "dst_type": "event_action", "tx_hash": x[4], "log_index": x[3], "trace_address": None, "block": x[1]})
            for x in rows:
                if cur and x[0] == cur[-1][0] and x[5] == cur[-1][5]: cur.append(x)
                else: flush(cur); cur = [x]
            flush(cur)
            # run_no = ordinal within the pool
            pn = collections.Counter()
            for r in runs: r["run_no"] = pn[r["pool"]]; pn[r["pool"]] += 1
            m.rows = write_arrow(pa.Table.from_pylist(runs), out_path("g3", "run"))
            lens = collections.Counter(r["length"] for r in runs)
            m.extra.update(v2_swaps=len(rows), runs_len1=lens.get(1, 0), runs_2_10=sum(v for k, v in lens.items() if 2 <= k <= 10), runs_gt10=sum(v for k, v in lens.items() if k > 10))
        summary["counts"]["run"] = m.rows; summary["counts"]["run_detail"] = dict(m.extra); rec("g3", "run", m.rows, time.time() - t, dict(m.extra))
        t = time.time()
        with BuildMeta("C", "membership/run") as mm:
            mm.rows = write_arrow(pa.Table.from_pylist(mem, schema=MEM_SCHEMA), out_path("mem", "run"))
        rec("mem", "run", mm.rows, time.time() - t)
        save_summary()
        con.execute(f"CREATE TABLE runmem AS SELECT * FROM read_parquet('{out_path('mem', 'run')}')")

    # ── 4. liq_bundle (txs with a liquidation event topic0 ∪ a liquidation selector call) ──
    if do("liq_bundle"):
        t = time.time()
        with BuildMeta("C", "g3/liq_bundle", extra={"boundary_rule_id": RB["liq_bundle"], "topic_sets": {"qa8": len(LIQ_T8), "t38": 38, "t33": 33}, "selectors": LIQ_SEL}) as m:
            allT = LIQ_T8 | LIQ_T38
            con.execute(f"CREATE TABLE lev AS SELECT tx_hash, log_index, block, address, topic0 FROM l1_log WHERE topic0 IN ({q(allT)}) AND {BF}")
            con.execute(f"""CREATE TABLE lcall AS SELECT tx_hash, trace_address, block, depth, to_address, selector, error FROM l1_frame
                            WHERE selector IN ({q(LIQ_SEL)}) AND type NOT IN ('CREATE','CREATE2','SELFDESTRUCT') AND {BF}""")
            con.execute(f"""CREATE TABLE liq AS
              WITH txs AS (SELECT tx_hash FROM lev UNION SELECT tx_hash FROM lcall),
                   ev AS (SELECT tx_hash, count(*) n_ev_any, count(*) FILTER (WHERE topic0 IN ({q(LIQ_T8)})) n_ev8, count(*) FILTER (WHERE topic0 IN ({q(LIQ_T33)})) n_ev33,
                                 count(*) FILTER (WHERE topic0 IN ({q(LIQ_T38)})) n_ev38, list_sort(list(DISTINCT address)) emitters FROM lev GROUP BY 1),
                   ca AS (SELECT tx_hash, count(*) n_sel, count(*) FILTER (WHERE error IS NOT NULL) n_sel_failed, list_sort(list(DISTINCT selector)) selectors,
                                 list_sort(list(DISTINCT coalesce(error, ''))) errors, list_sort(list(DISTINCT to_address)) targets FROM lcall GROUP BY 1),
                   xf AS (SELECT tx_hash, count(*) n_token_transfers FROM l2_event_action WHERE kind IN ('transfer','transfer_nft','transfer_nonstd') AND tx_hash IN (SELECT tx_hash FROM txs) GROUP BY 1),
                   ev2 AS (SELECT tx_hash, count(*) n_l2_liq_events, list_sort(list(DISTINCT protocol)) protocols FROM l2_event_action WHERE kind = 'liquidation' AND tx_hash IN (SELECT tx_hash FROM txs) GROUP BY 1)
              SELECT t.tx_hash, x.block, x.tx_index, x.from_address sender, x.to_address dest, (x.status = 1) success, x.gas_used,
                     coalesce(ev.n_ev8, 0) n_events, coalesce(ev.n_ev33, 0) n_events_t33, coalesce(ev.n_ev38, 0) n_events_t38, coalesce(ev.emitters, []) emitters,
                     coalesce(ca.n_sel, 0) n_selector_calls, coalesce(ca.n_sel_failed, 0) n_selector_calls_failed, coalesce(ca.selectors, []) selectors, coalesce(ca.errors, []) call_errors, coalesce(ca.targets, []) call_targets,
                     coalesce(xf.n_token_transfers, 0) n_token_transfers, coalesce(ev2.n_l2_liq_events, 0) n_l2_liq_events, coalesce(ev2.protocols, []) protocols,
                     (coalesce(ev.n_ev8, 0) > 0 OR coalesce(ca.n_sel, 0) > 0) in_space_qa8, (coalesce(ev.n_ev33, 0) > 0 OR coalesce(ca.n_sel, 0) > 0) in_space_t33, (coalesce(ev.n_ev38, 0) > 0 OR coalesce(ca.n_sel, 0) > 0) in_space_t38
              FROM txs t JOIN l1_tx x ON x.tx_hash = t.tx_hash LEFT JOIN ev ON ev.tx_hash = t.tx_hash LEFT JOIN ca ON ca.tx_hash = t.tx_hash LEFT JOIN xf ON xf.tx_hash = t.tx_hash LEFT JOIN ev2 ON ev2.tx_hash = t.tx_hash""")
            m.rows = copy(con, f"""SELECT tx_hash, block, tx_index, sender, dest, success, gas_used, n_events, n_events_t33, n_events_t38, array_to_string(emitters, ',') emitters,
                                   n_selector_calls, n_selector_calls_failed, array_to_string(selectors, ',') selectors, array_to_string(call_errors, ',') call_errors, array_to_string(call_targets, ',') call_targets,
                                   n_token_transfers, n_l2_liq_events, array_to_string(protocols, ',') protocols, in_space_qa8, in_space_t33, in_space_t38,
                                   'log+frame' source_kind, '{RB["liq_bundle"]}' boundary_rule_id, '{RULEBOOK_VERSION}' rulebook_version FROM liq ORDER BY block, tx_index""", out_path("g3", "liq_bundle"))
            c = con.execute("""SELECT count(*), count(*) FILTER (WHERE in_space_qa8), count(*) FILTER (WHERE in_space_t33), count(*) FILTER (WHERE in_space_t38),
                                      count(*) FILTER (WHERE n_events > 0), count(*) FILTER (WHERE n_selector_calls > 0), count(*) FILTER (WHERE in_space_qa8 AND NOT success) FROM liq""").fetchone()
            m.extra.update(space_qa8=c[1], space_t33=c[2], space_t38=c[3], event_txs_qa8=c[4], selector_txs=c[5], failed_qa8=c[6])
        summary["counts"]["liq_bundle"] = dict(rows=m.rows, space_qa8=c[1], space_t33=c[2], space_t38=c[3], event_txs_qa8=c[4], selector_txs=c[5], failed_qa8=c[6])
        rec("g3", "liq_bundle", m.rows, time.time() - t, summary["counts"]["liq_bundle"])
        t = time.time()
        with BuildMeta("C", "membership/liq_bundle") as mm:
            mm.rows = copy(con, """SELECT * FROM (
                SELECT 'liq_bundle' unit_type, tx_hash unit_id, 'liq_event' AS "role", (row_number() OVER (PARTITION BY tx_hash ORDER BY log_index) - 1)::INT ordinal, 'event_action' dst_type, tx_hash, log_index, NULL::VARCHAR trace_address, block FROM lev
                UNION ALL
                SELECT 'liq_bundle', tx_hash, 'liq_call', (row_number() OVER (PARTITION BY tx_hash ORDER BY trace_address) - 1)::INT, 'call_action', tx_hash, NULL::BIGINT, trace_address, block FROM lcall) ORDER BY block, unit_id, "role", ordinal""", out_path("mem", "liq_bundle"))
        rec("mem", "liq_bundle", mm.rows, time.time() - t)
        save_summary()

    # ── 5. sweep_star (labeling steps p3/p6 of w26_labeling, recomputed on the RPC L1) ──
    if do("sweep_star"):
        t = time.time()
        with BuildMeta("C", "g3/sweep_star", inputs=[os.path.join(RB_DIR, "T2_rulebook.md")], extra={"boundary_rule_id": RB["sweep_star"], "MIN_FEEDERS": MIN_FEEDERS}) as m:
            # failure propagation: an error on the frame itself or on an ancestor frame (BigQuery traces.status convention) → excluded from value-transfer edges
            con.execute(f"CREATE TABLE errf AS SELECT tx_hash, trace_address FROM l1_frame WHERE error IS NOT NULL AND {BF}")
            con.execute(f"""CREATE TABLE nt AS SELECT n.tx_hash, n.trace_address, n.block, n.from_address, n.to_address, n.value_int, n.is_root,
                                (t.status = 0 OR EXISTS (SELECT 1 FROM errf e WHERE e.tx_hash = n.tx_hash AND (e.trace_address = n.trace_address OR e.trace_address = '' OR starts_with(n.trace_address, e.trace_address || '.')))) AS failed_eff
                            FROM l2_native_transfer n JOIN l1_tx t USING (tx_hash) WHERE n.{BF}""")
            con.execute(f"""CREATE TABLE ve AS SELECT DISTINCT src, dst FROM (
                SELECT from_address src, to_address dst FROM nt WHERE NOT failed_eff AND from_address IS NOT NULL AND to_address IS NOT NULL
                UNION ALL SELECT actor, recipient FROM l2_event_action WHERE kind IN ('transfer','transfer_nft','transfer_nonstd') AND actor IS NOT NULL AND recipient IS NOT NULL AND {BF})""")
            con.execute("CREATE TABLE so AS SELECT src addr, any_value(dst) sink FROM ve GROUP BY src HAVING count(*) = 1")
            # contract detection (RPC only): addresses that made internal calls · emitted logs · were deployed · are in contract_meta · have snapshot code_size>0
            con.execute(f"""CREATE TABLE ca AS SELECT DISTINCT address FROM (
                SELECT from_address address FROM l1_frame WHERE depth > 0 AND {BF} UNION ALL SELECT address FROM l1_log WHERE {BF}
                UNION ALL SELECT address FROM l2_contract_create WHERE NOT failed AND address <> '0x0000000000000000000000000000000000000000' UNION ALL SELECT address FROM l1_contract_meta
                UNION ALL SELECT address FROM l1_account_snapshot WHERE code_size > 0 OR is_7702_delegation) WHERE address IS NOT NULL""")
            con.execute("CREATE TABLE so2 AS SELECT s.addr, s.sink, (c.address IS NULL) AS feeder_is_eoa, (k.address IS NULL) AS sink_is_eoa FROM so s LEFT JOIN ca c ON c.address = s.addr LEFT JOIN ca k ON k.address = s.sink")
            con.execute(f"CREATE TABLE hubs AS SELECT sink hub, count(*) n_feeders, count(*) FILTER (WHERE feeder_is_eoa) n_feeders_eoa FROM so2 WHERE sink_is_eoa GROUP BY sink HAVING count(*) >= {MIN_FEEDERS}")
            # fixed T2 rulebook §4.3 definition: senders that sent ≥3 external txs with value>0 and status=1 to the hub and to no other address / §4.4 flow role in_d·out_d
            con.execute(f"CREATE TABLE vtx AS SELECT tx_hash, block, from_address, to_address FROM l1_tx WHERE try_cast(value_int AS DOUBLE) > 0 AND status = 1 AND to_address IS NOT NULL AND {BF}")
            con.execute(f"CREATE TABLE sender1 AS SELECT from_address, any_value(to_address) dst, count(*) n FROM vtx GROUP BY 1 HAVING count(DISTINCT to_address) = 1 AND count(*) >= {SWEEP_MIN_TX}")
            con.execute("""CREATE TABLE star AS SELECT h.hub, h.n_feeders, h.n_feeders_eoa,
                             coalesce((SELECT count(*) FROM sender1 s WHERE s.dst = h.hub), 0) n_sweep_senders_min3,
                             coalesce((SELECT count(DISTINCT from_address) FROM vtx v WHERE v.to_address = h.hub), 0) in_d,
                             coalesce((SELECT count(*) FROM vtx v WHERE v.to_address = h.hub), 0) in_n,
                             coalesce((SELECT count(DISTINCT to_address) FROM vtx v WHERE v.from_address = h.hub), 0) out_d,
                             coalesce((SELECT count(*) FROM vtx v WHERE v.from_address = h.hub), 0) out_n
                           FROM hubs h""")
            m.rows = copy(con, f"""SELECT hub, n_feeders, n_feeders_eoa, n_sweep_senders_min3, in_d, in_n, out_d, out_n, (in_d >= {FAN_IN} AND out_d >= {FAN_OUT}) AS role_fan_in_out,
                                   'frame+log' source_kind, '{RB["sweep_star"]}' boundary_rule_id, '{RULEBOOK_VERSION}' rulebook_version FROM star ORDER BY n_feeders DESC""", out_path("g3", "sweep_star"))
            m.extra.update(single_out=con.execute("SELECT count(*) FROM so").fetchone()[0], value_edges=con.execute("SELECT count(*) FROM ve").fetchone()[0], ca_addresses=con.execute("SELECT count(*) FROM ca").fetchone()[0])
        summary["counts"]["sweep_star"] = m.rows; summary["counts"]["sweep_detail"] = dict(m.extra); rec("g3", "sweep_star", m.rows, time.time() - t, dict(m.extra))
        t = time.time()
        with BuildMeta("C", "membership/sweep_star") as mm:
            mm.rows = copy(con, """SELECT * FROM (
                SELECT 'sweep_star' unit_type, h.hub unit_id, 'feeder_eth' AS "role", NULL::INT ordinal, 'native_transfer' dst_type, n.tx_hash, NULL::BIGINT log_index, n.trace_address, n.block
                FROM nt n JOIN so s ON s.addr = n.from_address JOIN hubs h ON h.hub = s.sink AND n.to_address = h.hub WHERE NOT n.failed_eff
                UNION ALL
                SELECT 'sweep_star', h.hub, 'feeder_token', NULL::INT, 'event_action', e.tx_hash, e.log_index, NULL::VARCHAR, e.block
                FROM l2_event_action e JOIN so s ON s.addr = e.actor JOIN hubs h ON h.hub = s.sink AND e.recipient = h.hub WHERE e.kind IN ('transfer','transfer_nft','transfer_nonstd')) ORDER BY unit_id, block""", out_path("mem", "sweep_star"))
        rec("mem", "sweep_star", mm.rows, time.time() - t)
        save_summary()

    # ── 6. pool_window ──
    if do("pool_window"):
        t = time.time()
        with BuildMeta("C", "g3/pool_window", extra={"boundary_rule_id": RB["pool_window"], "window_blocks": WIN}) as m:
            m.rows = copy(con, f"""SELECT pool, contract, any_value(protocol) protocol, w0, w0 + {WIN} - 1 AS w1, count(*) n_swaps, count(DISTINCT tx) n_tx, count(DISTINCT initiator) n_senders, min(b) first_block, max(b) last_block,
                                   min(ord) ord_first, max(ord) ord_last, 'log' source_kind, '{RB["pool_window"]}' boundary_rule_id, '{RULEBOOK_VERSION}' rulebook_version
                                   FROM (SELECT *, {B0} + ((b - {B0}) // {WIN}) * {WIN} AS w0 FROM swo) GROUP BY pool, contract, w0 ORDER BY pool, w0""", out_path("g3", "pool_window"))
        summary["counts"]["pool_window"] = m.rows; rec("g3", "pool_window", m.rows, time.time() - t)
        t = time.time()
        with BuildMeta("C", "membership/pool_window") as mm:
            mm.rows = copy(con, f"""SELECT 'pool_window' unit_type, pool || '|' || CAST(w0 AS VARCHAR) unit_id, 'swap' AS "role", (row_number() OVER (PARTITION BY pool, w0 ORDER BY ord) - 1)::INT ordinal, 'event_action' dst_type, tx tx_hash, li log_index, NULL::VARCHAR trace_address, b block
                                    FROM (SELECT *, {B0} + ((b - {B0}) // {WIN}) * {WIN} AS w0 FROM swo) ORDER BY pool, w0, ord""", out_path("mem", "pool_window"))
        rec("mem", "pool_window", mm.rows, time.time() - t)
        save_summary()

    # ── 7. Index (total per unit type + per type×pool summary) ──
    if do("index"):
        t = time.time()
        with BuildMeta("C", "g3/index") as m:
            cnt = {k: con.execute(f"SELECT count(*) FROM read_parquet('{out_path('g3', k)}')").fetchone()[0] for k in ("pair", "cycle_tx", "run", "liq_bundle", "sweep_star", "pool_window") if os.path.exists(out_path("g3", k))}
            recs = [{"unit_type": k, "n_units": v, "boundary_rule_id": RB[k], "rulebook_version": RULEBOOK_VERSION, "extra": json.dumps({
                "pair": {"n_if_address_keyed": summary["counts"].get("pair_if_address_keyed"), "inflation": summary["counts"].get("pair_inflation")},
                "liq_bundle": summary["counts"].get("liq_bundle"), "run": summary["counts"].get("run_detail"), "cycle_tx": {"no_v4": summary["counts"].get("cycle_tx_no_v4")}}.get(k, {}), default=str)} for k, v in cnt.items()]
            m.rows = write_arrow(pa.Table.from_pylist(recs), out_path("g3", "index"))
        with BuildMeta("C", "g3/type_index") as m:
            m.rows = copy(con, f"""SELECT * FROM (
                SELECT 'pair' unit_type, pool, any_value(contract) contract, any_value(protocol) protocol, count(*) n_units, min(b_i) first_block, max(b_j) last_block FROM read_parquet('{out_path('g3', 'pair')}') GROUP BY pool
                UNION ALL SELECT 'run', pool, pool, 'uniswap_v2', count(*), min(first_block), max(last_block) FROM read_parquet('{out_path('g3', 'run')}') GROUP BY pool
                UNION ALL SELECT 'pool_window', pool, any_value(contract), any_value(protocol), count(*), min(first_block), max(last_block) FROM read_parquet('{out_path('g3', 'pool_window')}') GROUP BY pool) ORDER BY unit_type, pool""", out_path("g3", "type_index"))
        rec("g3", "type_index", m.rows, time.time() - t)

    # ── 8. Edges: realizes(=membership) · contains · precedes · same_initiator · overlaps ──
    if do("edges"):
        t = time.time()
        rl = os.path.join(ED, "realizes")
        if os.path.islink(rl) or os.path.exists(rl):
            if os.path.islink(rl): os.unlink(rl)
        os.symlink(os.path.relpath(MEM, ED), rl)   # realizes ≡ membership (same schema; not stored twice)
        with BuildMeta("C", "edges/realizes", extra={"note": "symlink → membership/ (unit → L2 action keys)"}) as m:
            m.rows = con.execute(f"SELECT count(*) FROM read_parquet('{MEM}/*.parquet')").fetchone()[0]
        summary["edges"]["realizes"] = m.rows
        if "runmem" not in [r[0] for r in con.execute("SHOW TABLES").fetchall()]:
            con.execute(f"CREATE TABLE runmem AS SELECT * FROM read_parquet('{out_path('mem', 'run')}')")
        con.execute(f"CREATE OR REPLACE TABLE pairv AS SELECT pair_id, pool, tx_i, li_i, tx_j, li_j, ord_i, ord_j FROM read_parquet('{out_path('g3', 'pair')}')")
        con.execute(f"CREATE OR REPLACE TABLE runv AS SELECT run_id, pool, run_no, initiator, length FROM read_parquet('{out_path('g3', 'run')}')")
        with BuildMeta("C", "edges/contains") as m:   # run ⊃ pair: both swaps in the same run
            m.rows = copy(con, """SELECT 'run' src_type, a.unit_id src_id, 'pair' dst_type, CAST(p.pair_id AS VARCHAR) dst_id, 'contains' relation, 1.0 conf, 'both swaps in run' via
                                  FROM pairv p JOIN runmem a ON a.tx_hash = p.tx_i AND a.log_index = p.li_i JOIN runmem b ON b.tx_hash = p.tx_j AND b.log_index = p.li_j AND a.unit_id = b.unit_id ORDER BY p.pair_id""", out_path("edges", "contains"))
        summary["edges"]["contains"] = m.rows
        with BuildMeta("C", "edges/precedes") as m:   # order within a pool: run → next run, pool_window → next window
            m.rows = copy(con, f"""SELECT * FROM (
                SELECT 'run' src_type, CAST(a.run_id AS VARCHAR) src_id, 'run' dst_type, CAST(b.run_id AS VARCHAR) dst_id, 'precedes' relation, 1.0 conf, 'next run in pool' via FROM runv a JOIN runv b ON b.pool = a.pool AND b.run_no = a.run_no + 1
                UNION ALL
                SELECT 'pool_window', a.pool || '|' || CAST(a.w0 AS VARCHAR), 'pool_window', b.pool || '|' || CAST(b.w0 AS VARCHAR), 'precedes', 1.0, 'next window in pool'
                FROM (SELECT pool, w0, lead(w0) OVER (PARTITION BY pool ORDER BY w0) nw FROM read_parquet('{out_path('g3', 'pool_window')}')) a JOIN read_parquet('{out_path('g3', 'pool_window')}') b ON b.pool = a.pool AND b.w0 = a.nw) ORDER BY src_type, src_id""", out_path("edges", "precedes"))
        summary["edges"]["precedes"] = m.rows
        with BuildMeta("C", "edges/same_initiator") as m:   # next run of the same sender in the same pool
            m.rows = copy(con, """SELECT 'run' src_type, CAST(run_id AS VARCHAR) src_id, 'run' dst_type, CAST(nxt AS VARCHAR) dst_id, 'same_initiator' relation, 1.0 conf, 'next run of same initiator in pool' via
                                  FROM (SELECT run_id, lead(run_id) OVER (PARTITION BY pool, initiator ORDER BY run_no) nxt FROM runv) WHERE nxt IS NOT NULL ORDER BY run_id""", out_path("edges", "same_initiator"))
        summary["edges"]["same_initiator"] = m.rows
        with BuildMeta("C", "edges/overlaps") as m:   # shared tx: (run|pair) ↔ (cycle_tx|liq_bundle), cycle_tx ↔ liq_bundle. pair↔pair and pair↔run are excluded (quadratic blow-up; covered by contains)
            con.execute(f"CREATE OR REPLACE TABLE cyct AS SELECT tx_hash FROM read_parquet('{out_path('g3', 'cycle_tx')}')")
            con.execute(f"CREATE OR REPLACE TABLE liqt AS SELECT tx_hash FROM read_parquet('{out_path('g3', 'liq_bundle')}')")
            m.rows = copy(con, """SELECT DISTINCT * FROM (
                SELECT 'run' src_type, r.unit_id src_id, 'cycle_tx' dst_type, c.tx_hash dst_id, 'overlaps' relation, 1.0 conf, 'shared tx' via FROM runmem r JOIN cyct c ON c.tx_hash = r.tx_hash
                UNION ALL SELECT 'run', r.unit_id, 'liq_bundle', l.tx_hash, 'overlaps', 1.0, 'shared tx' FROM runmem r JOIN liqt l ON l.tx_hash = r.tx_hash
                UNION ALL SELECT 'pair', CAST(p.pair_id AS VARCHAR), 'cycle_tx', c.tx_hash, 'overlaps', 1.0, 'shared tx' FROM pairv p JOIN cyct c ON c.tx_hash = p.tx_i
                UNION ALL SELECT 'pair', CAST(p.pair_id AS VARCHAR), 'cycle_tx', c.tx_hash, 'overlaps', 1.0, 'shared tx' FROM pairv p JOIN cyct c ON c.tx_hash = p.tx_j
                UNION ALL SELECT 'pair', CAST(p.pair_id AS VARCHAR), 'liq_bundle', l.tx_hash, 'overlaps', 1.0, 'shared tx' FROM pairv p JOIN liqt l ON l.tx_hash = p.tx_i
                UNION ALL SELECT 'pair', CAST(p.pair_id AS VARCHAR), 'liq_bundle', l.tx_hash, 'overlaps', 1.0, 'shared tx' FROM pairv p JOIN liqt l ON l.tx_hash = p.tx_j
                UNION ALL SELECT 'cycle_tx', c.tx_hash, 'liq_bundle', l.tx_hash, 'overlaps', 1.0, 'same tx' FROM cyct c JOIN liqt l USING (tx_hash)) ORDER BY src_type, src_id""", out_path("edges", "overlaps"))
        summary["edges"]["overlaps"] = m.rows
        for k in ("contains", "precedes", "same_initiator", "overlaps"): summary["tables"][f"edges/{k}"] = {"rows": summary["edges"][k], "mb": size_mb(out_path("edges", k))}
        log(f"[8] edges {summary['edges']}  {time.time()-t:.1f}s")

    # ── 9. Invariants: dangling realizes (dst key missing from L2) · zero direct L3→L1 edges (by construction: every realizes dst is an L2 key) ──
    if do("invariants"):
        t = time.time()
        d_ev = con.execute(f"""SELECT count(*) FROM read_parquet('{MEM}/*.parquet') m WHERE m.dst_type = 'event_action'
                              AND NOT EXISTS (SELECT 1 FROM l2_event_action e WHERE e.tx_hash = m.tx_hash AND e.log_index = m.log_index)""").fetchone()[0]
        d_ca = con.execute(f"""SELECT count(*) FROM read_parquet('{MEM}/*.parquet') m WHERE m.dst_type = 'call_action'
                              AND NOT EXISTS (SELECT 1 FROM l2_call_action c WHERE c.tx_hash = m.tx_hash AND c.trace_address = m.trace_address)""").fetchone()[0]
        d_nt = con.execute(f"""SELECT count(*) FROM read_parquet('{MEM}/*.parquet') m WHERE m.dst_type = 'native_transfer'
                              AND NOT EXISTS (SELECT 1 FROM l2_native_transfer n WHERE n.tx_hash = m.tx_hash AND n.trace_address = m.trace_address)""").fetchone()[0]
        d_unit = 0
        for k in ("pair", "cycle_tx", "run", "liq_bundle", "sweep_star", "pool_window"):
            idcol = {"pair": "CAST(pair_id AS VARCHAR)", "run": "CAST(run_id AS VARCHAR)", "cycle_tx": "tx_hash", "liq_bundle": "tx_hash", "sweep_star": "hub", "pool_window": "pool || '|' || CAST(w0 AS VARCHAR)"}[k]
            d_unit += con.execute(f"SELECT count(*) FROM read_parquet('{out_path('mem', k)}') m WHERE NOT EXISTS (SELECT 1 FROM read_parquet('{out_path('g3', k)}') u WHERE {idcol} = m.unit_id)").fetchone()[0]
        n_realizes = con.execute(f"SELECT count(*) FROM read_parquet('{MEM}/*.parquet')").fetchone()[0]
        dst_types = dict(con.execute(f"SELECT dst_type, count(*) FROM read_parquet('{MEM}/*.parquet') GROUP BY 1").fetchall())
        summary["invariants"] = {"realizes_edges": n_realizes, "dangling_event_action": d_ev, "dangling_call_action": d_ca, "dangling_native_transfer": d_nt, "dangling_unit_src": d_unit,
                                 "realizes_dst_types": dst_types, "l3_to_l1_direct": 0, "note": "zero direct L3→L1 edges holds by construction (realizes dst_type ∈ event_action|call_action|native_transfer, all L2)"}
        log(f"[9] invariants {summary['invariants']}  {time.time()-t:.1f}s")
    json.dump(summary, open(os.path.join(LOGD, f"build_g3_summary_{'dev' if args.dev else 'full'}.json"), "w"), ensure_ascii=False, indent=1, default=str)
    log("done"); log(json.dumps(summary["counts"], ensure_ascii=False, default=str))

if __name__ == "__main__":
    main()
