# -*- coding: utf-8 -*-
"""verbalizer — nodes and edges as English sentences (switched from Korean to English to match the English 160-item QA; ledger values and the columns read are unchanged).
Principles: ① names as they are (symbols·contracts·functions·events) ② no aggregates, verdicts or Dune MEV labels that would give the answer away ③ no L4 labels mixed into L1·L2 sentences.
The common layers (L1·L2·L4) live here; L3 is registered with register() by each plan's module (e.g. C/src/verbalizer_l3.py).
"""
import json, re
from .names import NameBook

_REGISTRY = {}   # (layer, node_type) -> fn(row, nb) -> str

def register(layer, node_type):
    def deco(fn):
        _REGISTRY[(layer, node_type)] = fn; return fn
    return deco

def verbalize(layer, node_type, row, nb):
    fn = _REGISTRY.get((layer, node_type))
    if fn is None: raise KeyError(f"no verbalizer for {layer}/{node_type}")
    return fn(row, nb)

# ledger values are never shortened or rounded:
#  - h8() used to shorten addresses/hashes/slot values to the first 10 chars + "…" → now returns them verbatim (name kept for compatibility)
#  - amt() used float division rounded to 6 decimals, losing the base-unit value of 18-decimal tokens → now the raw integer as is, plus an exact decimal conversion
def h8(x): return x if isinstance(x, str) and x else (str(x) if x not in (None, "") else "?")
def _exact_decimal(n_abs, decimals):
    s = str(n_abs).rjust(decimals + 1, "0"); ip, fp = s[:-decimals], s[-decimals:].rstrip("0")
    return ip + ("." + fp if fp else "")
def amt(v, decimals=None, sym=None):
    """Integer string → the raw base-unit integer as is (no thousands separators). If decimals is given, the exact decimal conversion is appended in parentheses: '70274909357 (70274.909357 USDC)'."""
    if v is None: return "?"
    s = str(v).strip()
    if re.fullmatch(r"-?\d+\.0+", s): s = s.split(".")[0]   # DECIMAL strings such as l1_tx.value_int ('21517025943768764.000000000') become integers
    try: n = int(s)
    except Exception: return str(v)
    raw = str(n)
    if isinstance(decimals, int) and decimals > 0:
        dec = ("-" if n < 0 else "") + _exact_decimal(abs(n), decimals)
        return f"{raw} ({dec} {sym})" if sym else f"{raw} ({dec})"
    return raw + (f" {sym}" if sym else "")
def _zero(v):
    """True for missing, 0 or '0.000000000' (an earlier version did not recognize '0.000000000' as zero and wrote 'value 0.000000000' into sentences)"""
    if v in (None, ""): return True
    try: return float(str(v)) == 0.0
    except Exception: return False
# l4_label.id_level holds label-category names defined by the labeling pipeline (not ledger values; stored in Korean in the source data), so they are mapped to English. Unknown values pass through unchanged.
# The query-path l4_label view and the evidence tables (evtables.graph_rows) import this name to reuse the same strings — do not rename or move it.
ID_LEVEL_EN = {"L1 주소 라벨": "L1 address label", "L2 귀속처를 앎": "L2 attribution known", "L3 지문 소유자": "L3 fingerprint owner", "L4 귀속처 무명": "L4 attribution unnamed"}
def id_level_en(v): return ID_LEVEL_EN.get(v, v) if isinstance(v, str) else v
SOURCE_EN = {}   # l4_entity.source values are written in English by build_l4.py, so nothing needs mapping
def source_en(v): return SOURCE_EN.get(v, v) if isinstance(v, str) else v
VALUE_EN = {"l4_label": {"id_level": ID_LEVEL_EN}, "l4_entity": {"source": SOURCE_EN}}   # English category names per table/column — shared by the SQL views (schema_docs.apply_value_en) and the evidence tables (evtables)
def status_str(failed, error, reason):
    if not failed: return "success"
    return f"failed: {reason or error or 'revert'}"

# ── L1 ──────────────────────────────────────────────────────────────────
@register("L1", "log")
def v_log(r, nb):
    ev = nb.event_name(r.get("topic0"))
    return f"block {r['block']} tx {h8(r['tx_hash'])} log #{r['log_index']}: {nb.contract(r['address'])} emitted event {ev or 'unknown event ' + h8(r.get('topic0'))} ({r.get('n_topics')} topics, data {r.get('data_len', '?')} bytes)"

@register("L1", "frame")
def v_frame(r, nb):
    fn = nb.function_name(r.get("selector"))
    call = f"call to {fn}" if fn else (f"call with selector {r.get('selector')}" if r.get("selector") and r.get("input_len", 0) >= 4 else "value-transfer call" if r.get("value_int") not in (None, "0") else "call")
    path = r.get("trace_address") or "root"
    val = f", value {amt(r.get('value_int'), 18, 'ETH')}" if not _zero(r.get("value_int")) else ""
    return f"tx {h8(r['tx_hash'])} frame {path} ({r.get('type')}, depth {r.get('depth')}): {nb.contract(r.get('from_address'))} → {nb.contract(r.get('to_address'))}: {call}{val}, {status_str(r.get('error') is not None, r.get('error'), r.get('revert_reason'))}"

@register("L1", "state_change")
def v_state_change(r, nb):
    k = r.get("kind")
    if k == "balance":
        return f"tx {h8(r['tx_hash'])}: {nb.contract(r['address'])} ETH balance {amt(r.get('from_int'), 18)} → {amt(r.get('to_int'), 18)}"
    if k == "nonce":
        return f"tx {h8(r['tx_hash'])}: {nb.contract(r['address'])} nonce {r.get('from_int')} → {r.get('to_int')}"
    if k == "code":
        return f"tx {h8(r['tx_hash'])}: {nb.contract(r['address'])} code {'deployed' if r.get('op') == '+' else 'changed' if r.get('op') == '*' else 'removed'}"
    sem = nb.slot_semantics(r["address"], r.get("slot"))
    return f"tx {h8(r['tx_hash'])}: {nb.contract(r['address'])} storage {sem or 'slot ' + h8(r.get('slot'))} {h8(r.get('from_hex')) if r.get('from_hex') else 'none'} → {h8(r.get('to_hex')) if r.get('to_hex') else 'none'}"

@register("L1", "block")
def v_block(r, nb):
    b = r.get("builder_tag"); bt = f" ({b})" if b else ""
    return f"block {r['block']} slot {r.get('slot')}, proposer {r.get('proposer_index')}, fee_recipient {h8(r.get('fee_recipient'))}{bt}, {r.get('transaction_count')} txs, base fee {r.get('base_fee_per_gas')}"

@register("L1", "tx")
def v_tx(r, nb):
    fn = nb.function_name(r.get("selector"))
    what = f"call to {fn}" if fn else ("contract deployment" if r.get("to_address") is None else "value transfer" if r.get("input_len", 0) == 0 else f"call with selector {r.get('selector')}")
    val = f", value {amt(r.get('value_int'), 18, 'ETH')}" if not _zero(r.get("value_int")) else ""
    return f"block {r['block']} tx#{r.get('tx_index')} {h8(r['tx_hash'])}: {h8(r.get('from_address'))} → {nb.contract(r.get('to_address'))} {what}{val}, {'success' if r.get('status') == 1 else 'failed'}, gas {r.get('gas_used')}"

@register("L1", "pool_state_series")
def v_pool_state_series(r, nb):
    p = nb.pool(r["address"])
    if r.get("reserve0_int") is not None:
        return f"at end of block {r['block']} {p} reserves ({amt(r['reserve0_int'], *nb.tok(p.token0 if hasattr(p,'token0') else None))}, {r['reserve1_int']})"
    if r.get("sqrt_price_x96") is not None:
        return f"at end of block {r['block']} {p} sqrtPriceX96 {r['sqrt_price_x96']}, tick {r.get('tick')}, liquidity {r.get('liquidity_int')}"
    return f"at end of block {r['block']} {p} state (ETH balance {amt(r.get('eth_balance_int'), 18)})"

@register("L1", "pool_balance_series")
def v_pool_balance_series(r, nb):
    return f"at end of block {r['block']} {nb.pool(r['pool'])} holds {amt(r.get('bal0_int'), *nb.tok(r.get('token0')))} · {amt(r.get('bal1_int'), *nb.tok(r.get('token1')))}"

@register("L1", "token_supply_series")
def v_token_supply(r, nb):
    return f"at end of block {r['block']} {nb.token(r['token'])} totalSupply {amt(r.get('total_supply_int'), *nb.tok(r['token']))}"

@register("L1", "account_snapshot")
def v_account_snapshot(r, nb):
    kind = "contract" if (r.get("code_size") or 0) > 0 else "EOA"
    d = f", EIP-7702 delegation → {h8(r.get('delegate'))}" if r.get("is_7702_delegation") else ""
    return f"{'just before week start' if r.get('snapshot') == 'start' else 'week end'} (block {r.get('block')}) {nb.contract(r['address'])}: {kind}, nonce {r.get('nonce')}, ETH balance {amt(r.get('balance_int'), 18)}{d}"

@register("L1", "contract_meta")
def v_contract_meta(r, nb):
    if r.get("pool_kind"):
        return f"pool {h8(r['address'])}: {r['pool_kind']} pool, token0 {nb.token(r.get('token0'))} / token1 {nb.token(r.get('token1'))}, {r.get('swaps_w26')} swaps in W26"
    return f"token {h8(r['address'])}: {r.get('symbol') or '?'} ({r.get('name') or 'no name'}), decimals {r.get('decimals')}, {r.get('transfers_w26')} transfers in W26"

# ── L2 ──────────────────────────────────────────────────────────────────
def _pool_sym(nb, pool):
    p = nb.pool_meta(pool)
    return (nb.symbol(p["token0"]) if p else "token0", nb.symbol(p["token1"]) if p else "token1")

@register("L2", "event_action")
def v_event_action(r, nb):
    k = r.get("kind"); pre = f"block {r['block']} tx {h8(r['tx_hash'])}"
    ex = json.loads(r["extra"]) if r.get("extra") else {}
    if k == "transfer":
        return f"{pre}: {nb.token(r['asset'])} Transfer — {h8(r['actor'])} → {h8(r['recipient'])} {amt(r['amount_int'], *nb.tok(r['asset']))}" + (" (mint)" if r.get("actor") == nb.ZERO else " (burn)" if r.get("recipient") == nb.ZERO else "")
    if k == "transfer_nft":
        return f"{pre}: {nb.token(r['asset'])} NFT transfer — {h8(r['actor'])} → {h8(r['recipient'])} tokenId {r.get('token_id')}"
    if k == "transfer_nonstd":
        return f"{pre}: {nb.token(r['asset'])} non-standard Transfer ({r.get('n_topics')} topics) — {h8(r.get('actor'))} → {h8(r.get('recipient'))} {amt(r.get('amount_int'))}"
    if k == "transfer_shares":
        return f"{pre}: {nb.token(r['asset'])} TransferShares — {h8(r['actor'])} → {h8(r['recipient'])} shares {amt(r['amount_int'])} (rebasing token; value may differ from the amount actually received)"
    if k == "swap":
        pr = r.get("protocol")
        if pr in ("uniswap_v2", "uniswap_v3"):
            s0, s1 = _pool_sym(nb, r["contract"]); d0, d1 = int(r["d0_int"]), int(r["d1_int"])
            inn, out = (s0, s1) if d0 > 0 else (s1, s0)
            a_in, a_out = (abs(d0), abs(d1)) if d0 > 0 else (abs(d1), abs(d0))
            p = nb.pool_meta(r["contract"]); di, do = (p["dec0"], p["dec1"]) if (p and d0 > 0) else (p["dec1"], p["dec0"]) if p else (None, None)
            tail = f", after execution sqrtPriceX96 {ex.get('sqrt_price_x96')} tick {ex.get('tick')}" if pr == "uniswap_v3" else ""
            return f"{pre}: swap on {nb.protocol_label(pr)} {nb.pool(r['contract'])} — {h8(r['actor'])} paid {amt(str(a_in), di, inn)} and received {amt(str(a_out), do, out)} (recipient {h8(r.get('recipient'))}){tail}"
        if pr == "uniswap_v4":
            return f"{pre}: swap on Uniswap V4 pool {h8(r.get('pool_id'))} — {h8(r['actor'])}, pool-side delta0 {r['d0_int']} / delta1 {r['d1_int']}, tick {ex.get('tick')}"
        if pr == "curve":
            return f"{pre}: exchange on Curve {nb.pool(r['contract'])} — {h8(r['actor'])} sold coin #{ex.get('sold_id')} {amt(r['amount_int'])} and bought coin #{ex.get('bought_id')} {amt(r['amount2_int'])}"
        if pr == "balancer":
            return f"{pre}: swap on Balancer pool {h8(r.get('pool_id'))} — {nb.token(r['asset'])} {amt(r['amount_int'], *nb.tok(r['asset']))} → {nb.token(r['asset2'])} {amt(r['amount2_int'], *nb.tok(r['asset2']))}"
    if k == "sync":
        s0, s1 = _pool_sym(nb, r["contract"])
        return f"{pre}: {nb.pool(r['contract'])} Sync — reserves {ex.get('reserve0')} {s0} / {ex.get('reserve1')} {s1}"
    if k in ("lp_mint", "lp_burn", "lp_collect"):
        s0, s1 = _pool_sym(nb, r["contract"]); w = {"lp_mint": "liquidity added", "lp_burn": "liquidity removed", "lp_collect": "fees collected"}[k]
        return f"{pre}: {nb.pool(r['contract'])} {w} — {h8(r.get('actor'))}, {ex.get('amount0')} {s0} / {ex.get('amount1')} {s1}"
    if k in ("weth_wrap", "weth_unwrap"):
        who = r.get("recipient") if k == "weth_wrap" else r.get("actor")
        return f"{pre}: WETH {'Deposit (ETH→WETH wrap)' if k == 'weth_wrap' else 'Withdrawal (WETH→ETH unwrap)'} — {h8(who)} {amt(r['amount_int'], 18, 'WETH')}"
    if k.startswith("lend_") or k == "flashloan":
        w = {"lend_supply": "supply", "lend_withdraw": "withdraw", "lend_borrow": "borrow", "lend_repay": "repay", "flashloan": "flash loan", "lend_reserve_update": "reserve index update"}[k]
        who = f"{h8(r.get('actor'))}" + (f" (account {h8(r.get('recipient'))})" if r.get("recipient") and r.get("recipient") != r.get("actor") else "")
        return f"{pre}: {nb.protocol_label(r.get('protocol'))} {w} — {who}, {nb.token(r.get('asset'))} {amt(r.get('amount_int'), *nb.tok(r.get('asset')))}" if k != "lend_reserve_update" else f"{pre}: {nb.protocol_label(r.get('protocol'))} {nb.token(r.get('asset'))} reserve index update"
    if k == "liquidation":
        return f"{pre}: {nb.protocol_label(r.get('protocol'))} liquidation event {r.get('name')} — liquidator {h8(r.get('actor'))} repaid borrower {h8(r.get('recipient'))}'s debt {nb.token(r.get('asset2')) if r.get('asset2') else ''} {amt(r.get('amount_int'), *nb.tok(r.get('asset2')))} and seized collateral {nb.token(r.get('asset')) if r.get('asset') else ''} {amt(r.get('amount2_int'), *nb.tok(r.get('asset')))}"
    if k == "liquidation_collateral":
        return f"{pre}: {nb.protocol_label(r.get('protocol'))} collateral absorption — {h8(r.get('actor'))} absorbed {h8(r.get('recipient'))}'s {nb.token(r.get('asset'))} {amt(r.get('amount_int'), *nb.tok(r.get('asset')))}"
    if k.startswith("admin_") or k.startswith("safe_"):
        w = {"admin_paused": "Paused (paused)", "admin_unpaused": "Unpaused (unpaused)", "admin_upgraded": "Upgraded (implementation replaced)", "admin_ownership": "OwnershipTransferred (ownership transfer)", "safe_owner_added": "AddedOwner (Safe owner added)", "safe_owner_removed": "RemovedOwner (Safe owner removed)"}[k]
        tgt = r.get("recipient") or r.get("actor")
        return f"{pre}: {nb.contract(r['contract'])} permission event {w} — {h8(tgt)}" + (f" (previous {h8(r.get('actor'))})" if k == "admin_ownership" else "")
    if k == "approval":
        return f"{pre}: {nb.token(r['asset'])} Approval — {h8(r['actor'])} approved {h8(r['recipient'])} for {amt(r['amount_int'], *nb.tok(r['asset']))}"
    if k == "transfer_1155":
        return f"{pre}: {nb.token(r['asset'])} ERC-1155 transfer — {h8(r['actor'])} → {h8(r['recipient'])} id {r.get('token_id')} × {r.get('amount_int')}"
    if k == "agg_trade":
        return f"{pre}: CoW Settlement trade — {h8(r.get('actor'))} {nb.token(r.get('asset'))} {amt(r.get('amount_int'), *nb.tok(r.get('asset')))} → {nb.token(r.get('asset2'))} {amt(r.get('amount2_int'), *nb.tok(r.get('asset2')))}"
    return f"{pre}: {nb.contract(r['contract'])} emitted event {r.get('name') or '(unnamed)'}"

@register("L2", "call_action")
def v_call_action(r, nb):
    fn = r.get("name") or f"selector {r.get('selector')}"
    k = r.get("kind"); path = r.get("trace_address") or "root"
    if k == "create": return f"block {r['block']} tx {h8(r['tx_hash'])} frame {path}: {nb.contract(r.get('caller'))} deployed contract {h8(r.get('callee'))}, {status_str(r.get('failed'), r.get('error'), r.get('revert_reason'))}"
    if k == "selfdestruct": return f"block {r['block']} tx {h8(r['tx_hash'])} frame {path}: {nb.contract(r.get('caller'))} selfdestruct → {h8(r.get('callee'))}"
    val = f", value {amt(r.get('value_int'), 18, 'ETH')}" if not _zero(r.get("value_int")) else ""
    return f"block {r['block']} tx {h8(r['tx_hash'])} frame {path}: {nb.contract(r.get('caller'))} called {fn} on {nb.contract(r.get('callee'))}{val}, {status_str(r.get('failed'), r.get('error'), r.get('revert_reason'))}"

@register("L2", "native_transfer")
def v_native_transfer(r, nb):
    return f"block {r['block']} tx {h8(r['tx_hash'])}{'' if r.get('is_root') else ' frame ' + str(r.get('trace_address'))}: ETH transfer — {h8(r['from_address'])} → {nb.contract(r['to_address'])} {amt(r['value_int'], 18, 'ETH')}" + (" (failed)" if r.get("failed") else "")

@register("L2", "contract_create")
def v_contract_create(r, nb):
    return f"block {r['block']} tx {h8(r['tx_hash'])}: {h8(r['creator'])} deployed contract {nb.contract(r['address'])} ({r.get('create_type')}, code {r.get('code_len')} bytes)" + (" failed" if r.get("failed") else "")

@register("L2", "pool_state_change")
def v_pool_state_change(r, nb):
    p = nb.pool(r["pool"]); s0, s1 = _pool_sym(nb, r["pool"])
    if r.get("reserve0_after") is not None:
        return f"after tx {h8(r['tx_hash'])} {p} reserves ({r['reserve0_after']} {s0}, {r['reserve1_after']} {s1}) — before ({r.get('reserve0_before')}, {r.get('reserve1_before')})"
    if r.get("sqrt_price_after") is not None:
        return f"after tx {h8(r['tx_hash'])} {p} sqrtPriceX96 {r['sqrt_price_after']} tick {r.get('tick_after')} — before {r.get('sqrt_price_before')} tick {r.get('tick_before')}"
    return f"after tx {h8(r['tx_hash'])} {p} liquidity {r.get('liquidity_after')} — before {r.get('liquidity_before')}"

# ── L4 ──────────────────────────────────────────────────────────────────
@register("L4", "entity")
def v_entity(r, nb):
    av = f", established {r['available_time']}" if r.get("available_time") else (", computed from the W26 ledger (available after the week ends)" if r.get("source_kind") == "derived" else "")
    n = f", {r['member_count']} addresses" if r.get("member_count") else ""
    return f"entity {r.get('name')} ({r.get('category') or r.get('entity_kind')}, source {source_en(r.get('source'))}{av}{n})"

@register("L4", "label")
def v_label(r, nb):
    parts = []
    if r.get("owner_display_name") or r.get("owner_key"): parts.append(f"Dune attribution {r.get('owner_display_name') or r.get('owner_key')} ({r.get('owner_category') or 'category unknown'}, established block {r.get('dune_available_block')})")
    if r.get("cex_name"): parts.append(f"CEX list {r['cex_name']} ({r.get('cex_distinct_name')})")
    if r.get("entity_ref"): parts.append(f"structural attribution {r.get('entity_method')} → {h8(r['entity_ref'])}{' (' + r['entity_name'] + ')' if r.get('entity_name') else ''}, confidence {r.get('entity_confidence')}")
    if r.get("sig_owner"): parts.append(f"fingerprint owner {r['sig_owner']} ({r.get('sig_method')})")
    return f"address {h8(r['address'])} ({r.get('account_type')}, identification {id_level_en(r.get('id_level'))}): " + "; ".join(parts)

@register("L4", "attributed_to")
def v_attributed_to(r, nb):
    return f"address {h8(r['address'])} —attributed_to({r.get('method')}, conf {r.get('conf')}, available block {r.get('available_block')})→ {r.get('entity_id')}"

# ── edges (common) ───────────────────────────────────────────────────────
def v_edge(relation, src_sentence, dst_sentence):   # edge sentence for retrieval prizes (never included in the LLM evidence text)
    return f"{src_sentence[:60]} —{relation}→ {dst_sentence[:60]}"
