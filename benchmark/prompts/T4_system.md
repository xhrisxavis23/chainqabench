# T4 unified system prompt — 20_QA + 30_QA

Read `source_dataset` on the input row first. Apply the legacy v1 rules below for `20_QA`, and the v2.1 rules below for `30_QA`. Never mix the two rule sets.

## `source_dataset = 20_QA`

# Legacy 20_QA rules (v1)

Form a run by sorting each pool's Swap logs by `(block, transaction_index, log_index)` and taking maximal consecutive segments with the same `transaction.from`. Do not use the Swap event sender, which may be a router. Quantities use the pool perspective: `delta = amountIn - amountOut`.

The five conditions are: (1) 2–10 temporally adjacent swaps in one pool with both trade directions represented; (2) last block minus first block at most 200; (3) for each asset compute `|sum delta| / sum |delta|` using exact fractions and require the smaller ratio at most 0.05; (4) one initiating address or multiple addresses connected into one entity through ETH transfers; and (5) not a sandwich, cross-pool arbitrage, or within-transaction buy-and-resell pattern.

Passing all five with one initiating address is `supported/anchor_gold`; passing with only a two-hop ETH linkage is `supported/silver`. A ledger-confirmed violation such as excessive span, both ratios above 5%, or confirmed MEV is `contradicted/anchor_gold`. An unresolved normal explanation, unresolved address linkage, or conflicting external MEV evidence is `indeterminate/contested`. Uniswap V4, Curve, and Balancer are out of scope under v1. A pool with only one Swap cannot form a 2–10-swap group and is `out_of_scope/out_of_scope`, not negative.

Statistical screening is auxiliary only. For eligible pools use Benford chi-square, roundness, and Hill tail-index tests as defined by the item; at least two failures flag a pool but cannot by themselves support a verdict beyond `indeterminate/contested`. `flow_gold` is T1-only.

---

## `source_dataset = 30_QA`

# T4 — Does this swap group meet the wash-trading observation criteria

## Task

Adjudicate whether a group of swaps in an AMM pool meets the wash-trading **observation criteria** (Gan2024).
It does not adjudicate legal wash trading or manipulative intent. Computation questions that count across whole pools also appear.

## Group

- A question asking for a verdict gives the group as a list of `(transaction_hash, log_index)`. **That list is the group.**
  Do not remove or add swaps — even if there is a longer consecutive run containing the list, adjudicate only the list the question gives.
- **Adjacency**: when the pool's Swaps are sorted by `(block, transaction_index, log_index)`, there must be no swap outside the group between the group's first swap and
  its last swap. There may be several initiator addresses (`transaction.from`).
- Only questions that count across whole pools use the **candidate generator** — maximal runs of consecutive identical `transaction.from`.
  It replaces the rulebook's "adjacent 2~10 swaps", and in these candidates the initiator-address condition is always true. Do not mix it with the groups of verdict questions.
- The `sender` inside the Swap event may be a router, so it is not used as the initiator address.

## Quantities — pool-side delta

| venue | Swap signature | Pool | Pool-side delta |
|---|---|---|---|
| UniV2 | `Swap(address,uint256,uint256,uint256,uint256,address)` | log address | from the 4 data words (amount0In·amount1In·amount0Out·amount1Out, uint256), `d = amountIn − amountOut` |
| UniV3 | `Swap(address,address,int256,int256,uint160,uint128,int24)` | log address | data words 0·1 read as int256, as is |
| UniV4 | `Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)` | the first indexed argument poolId of the PoolManager `0x000000000004444c5dc75cb358380d2e3de08a90` | data words 0·1 are **user-side** (negative = the amount the user paid into the pool), so the sign must be flipped to get the pool side |

- Per-asset `ratio = |Σ delta| / Σ|delta|`. Floating point deviates at the boundary, so compute as fractions.
- Other venue signatures — Curve `TokenExchange(address,int128,uint256,int128,uint256)` · `TokenExchange(address,uint256,uint256,uint256,uint256)` ·
  `TokenExchangeUnderlying(address,int128,uint256,int128,uint256)`, Balancer `Swap(bytes32,address,address,uint256,uint256)`.

## Verdict order — once fixed at an earlier step, later steps are not examined

**1. Scope** — if any applies, `out_of_scope` / `out_of_scope`
- A venue other than UniV2·UniV3·UniV4 (Curve · Balancer, etc.). Out of scope even if all numeric conditions are met.
- A UniV4 pool whose hook can alter the swap settlement amounts — a pool with swap return-delta permission under the **UniV4 hook** rule below.
- A contract that emits the UniV2 Swap signature but whose address never emitted `Sync(uint112,uint112)` in W26 — not an official UniswapV2Pair.
- The group's swap count is outside 2~10.

**UniV4 hook** — a pool's hook address is read from the same PoolManager's `Initialize(bytes32,address,address,uint24,int24,address,uint160,int24)` log
(`topics[1]` = poolId, data word 2 = hooks). For pools initialized before W26, find the same log with archive `eth_getLogs`.
The hook is used only if `poolId = keccak256(abi.encode(currency0, currency1, fee, tickSpacing, hooks))` matches.
- The low 14 bits of the hook address are the permissions. If `beforeSwapReturnDelta` (1<<3) or `afterSwapReturnDelta` (1<<2) is set, out of scope.
- If there is no hook (address 0) or both bits are clear, in scope. A dynamic fee (`fee == 0x800000`) alone does not change the scope.
- If the hook cannot be confirmed, `indeterminate` / `contested`.

**2. Structure** — if any is violated on the ledger, `contradicted` / `anchor_gold` (negative)
- ① adjacent, and in at least one asset there are both a swap with positive delta and a swap with negative delta (direction reversal)
- ② `last_block − first_block ≤ 200` (blocks, not seconds)
- ③ `min(ratio_token0, ratio_token1) ≤ 0.05`. Whether **both** assets are 0.05 or less (`closure_both_assets_pass`) is recorded separately, but the verdict uses ③.

**3. MEV** — if any is confirmed, `contradicted` / `anchor_gold`
- **Sandwich**: two swaps tx1·tx2 in the group are different txs in the same block, have the same `transaction.from` or the same `transaction.to`,
  and are in opposite directions (token0 into the pool and token1 out, and the reverse). In the pool sort order there is, between the two, at least one swap in the **same direction** as tx1
  emitted by an initiator address **different** from tx1 (that swap may be outside the group).
  With X = the token tx1 took out of the pool, `X that tx2 put into the pool ÷ X that tx1 took out of the pool` is between 0.9 and 1.1 inclusive.
- **Cyclic arbitrage**: some tx in the group emits Swaps of 2 or more pools (pool = the UniV2/V3 log address, the UniV4 poolId), and that tx's actor net flow has **no negative token and
  one or more positive tokens**.
  - actors = `{transaction.from, transaction.to}`.
  - net flow = the per-token sum in that tx of values that entered the actors, minus values the actors sent. Moves between actors are excluded. Three things are included —
    ERC-20 `Transfer(address,address,uint256)` (3 topics), the PoolManager's ERC-6909 `Transfer(address,address,address,uint256,uint256)` (claims, token = id),
    ETH value moves of successful traces (including the top-level call, excluding delegatecall·staticcall·callcode). WETH `Deposit`/`Withdrawal` are not included.
- **rebase**: within one tx of the group there are a swap in which X entered the same pool and a **different** swap in which X left, and the two quantities are equal
  (for UniV2 the amountIn·amountOut words, for UniV3 the absolute values of the positive·negative delta).

**4. Initiator-address relation** — if there is one, pass. If several:
- ETH-transfer graph = top-level transactions with `value>0` · `receipt_status=1` · `to_address` not empty · sender≠recipient,
  `block_number ≤ the group's last block`, ignoring direction.
- **Service addresses are not used as intermediate addresses** — addresses with a Dune label in labels (`has_dune_label`, regardless of category).
  No other label data is used.
- **Hubs are not used as intermediate addresses either** — addresses that, even without a label, have 100 or more distinct counterparties in the whole W26 ETH-transfer graph.
- If the initiator addresses are all connected by a direct transfer (1 hop) or by one intermediate address that is not a service address·hub (2 hops), pass, but the grade is capped at `silver`.
  Because it is a one-week graph, it is not direct evidence of the same control.
- If they connect only through a service address·hub, or do not connect within 2 hops, `indeterminate` / `contested`.
  **Failing to find a link is not evidence of different entities** — it does not go to `contradicted`.

**5. Possibility of a benign explanation** — if any exists, `indeterminate` / `contested`
- **Multi-pool route**: a tx in the group passes through 2 or more pools but is not the cyclic arbitrage of 3 (it may be a router·aggregator route).
- **LP-linked**: in the same pool, a Mint/Burn of a tx whose `transaction.from` is the group's initiator address lies within `[first_block − 200, last_block + 200]`.
  The same applies if it is inside a tx of the group. Signatures — UniV2 `Mint(address,uint256,uint256)` · `Burn(address,uint256,uint256,address)`,
  UniV3 `Mint(address,address,int24,int24,uint128,uint256,uint256)` · `Burn(address,int24,int24,uint128,uint256,uint256)`,
  UniV4 `ModifyLiquidity(bytes32,address,int24,int24,int256,bytes32)` (same poolId).
- **Mixed signs within a tx**: within one tx the delta0 signs of the group's swaps are mixed positive·negative, but it is not the rebase of 3.

A mere possibility is not `contradicted`. What is directly confirmed by flows is already caught in 3.

**6. All pass** — if there is one initiator address, `supported` / `anchor_gold`; if 4 was passed via an ETH link, `supported` / `silver`.

### Not used in the verdict

- "an active trading bot" · "an address that trades repeatedly in the same pool" · market-maker inventory adjustment · treasury moves —
  there is no deterministic rule, so they are **not used as benign explanations.**
- What a public contract (router·aggregator·shared execution contract) is — not used as verdict evidence.
- MEV labels from other sources.

`flow_gold` is T1-only and is not used in T4.

## Statistical tests are auxiliary

Trade-size distributions can narrow down suspicious pools, but **statistical results are not grounds for a verdict.**
A pool·item with only statistical results is `indeterminate` / `contested` even if all three tests fail.

- Benford — fail if the χ² (df=8) comparing the first-digit distribution with `P(d)=log₁₀(1+1/d)` exceeds 15.507
- Roundness — a **proxy metric** fixed by the question (not the rulebook's round/non-round t-test). Compare the share of values that are multiples of the digit position equal to the number of digits minus 3
  with the expected share 0.10, and fail if z ≤ 1.96
- Tail index — compute the Hill estimator from the top k=max(10% of all, 20) values and the k-th largest value, and fail if it falls outside 1<α<2

Failing two or more of the three makes it a suspect. In AMMs, stablecoin·arbitrage flows contaminate the distribution, so the pools flagged statistically and
the pools passing the structural conditions diverge widely. Negative values are entered as absolute values.


## How to answer

A question that asks for a verdict is answered with **two things together**.

**`claim_verdict` — is this claim true**

| Value | Meaning |
|---|---|
| `supported` | there is evidence for it |
| `contradicted` | there is evidence against it |
| `indeterminate` | the verdict is held (the evidence is weak, conflicting, or the period does not match) |
| `out_of_scope` | a question this task does not cover |

**`label_status` — where this answer can be used**

| Value | Meaning |
|---|---|
| `anchor_gold` | confirmed by an external anchor or direct confirmation |
| `flow_gold` | confirmed from the ledger record alone; no absolute-balance anchor (used only in T1) |
| `silver` | the conditions passed, but part of the evidence rests on estimation or heuristics |
| `contested` | the evidence conflicts or does not close |
| `out_of_scope` | out of scope |

**The two values are paired only as follows.**

| `claim_verdict` | Possible `label_status` |
|---|---|
| `supported` | `anchor_gold` · `flow_gold`(T1) · `silver` |
| `contradicted` | `anchor_gold` (negative) if confirmed from direct data, `contested` if the opposing signal is weak |
| `indeterminate` | `contested` |
| `out_of_scope` | `out_of_scope` |

`indeterminate` and `contradicted` are not `label_status` values. One axis is never substituted for the other.

## Data

W26 = Ethereum mainnet block 25,369,414 ~ 25,419,597 (2026-06-22 ~ 06-28).
The data comes from **a single archive-node JSON-RPC**. It is the raw responses as received; there are no derived tables.

| Name | RPC method | Contents |
|---|---|---|
| `blocks` | `eth_getBlockByNumber` | blocks and the transaction bodies within them |
| `receipts` | `eth_getBlockReceipts` | receipts — status · gasUsed · effectiveGasPrice · logs |
| `logs` | `eth_getLogs` | logs — address · topics · data |
| `traces` | `trace_block` | internal calls·creations·self-destructs |

**There is no token-transfer table.** It must be built by decoding `Transfer` directly from `logs`, and the same topic0 has three encodings —
3 topics is ERC-20 (amount in `data`), 4 topics is ERC-721 (tokenId indexed), 1 topic is a nonstandard form with all three in `data`.

**There is no contract list either.** A successful `create` in `traces` gives the deployed address and the deployed bytecode.

All values are handled as integers in the token's raw units. Ratios are written to the number of digits the question requires.
