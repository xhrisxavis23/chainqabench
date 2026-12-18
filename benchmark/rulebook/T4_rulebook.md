# T4 Canonical Rulebook: AMM Wash-Trading Observation Criteria

## 1. Purpose and item scope

W26 is Ethereum mainnet blocks 25,369,414 through 25,419,597 (2026-06-22 through 2026-06-28).

T4 asks whether a fixed group of swaps in one AMM pool satisfies ledger-observable wash-trading criteria. It does not adjudicate legal wash trading or manipulative intent.

Two item types are allowed:

1. **Structural episode:** adjudicate a supplied group under Sections 5–7.
2. **Distribution screening:** compute pool/window statistics under Section 8. Screening never establishes the structural verdict.

Included venues are Uniswap V2 pairs that satisfy the W26 `Sync` check, emitters identified by the Uniswap V3 Swap signature, and Uniswap V4 pools whose hook cannot alter swap settlement amounts. V3 identification is signature-based; this rulebook does not verify each V3 emitter against an official factory, so nonofficial emitters can enter the apparent V3 surface. Other venues and unsupported token behavior are outside scope.

## 2. Frozen inputs and group construction

A verdict item supplies an exact list of `(transaction_hash, log_index)` values. That list is the group. Do not add or remove swaps even if a longer run surrounds it.

Freeze:

- pool key and venue;
- token/currency pair;
- ordered episode swap IDs;
- block, transaction index, and log index of each swap;
- `transaction.from` and `transaction.to`;
- pool-side deltas;
- same-transaction swaps, three-topic transfers, ERC-6909 claims, and successful traces;
- V4 hook metadata and its provenance;
- ETH relation-graph snapshot and Dune service-label snapshot; and
- dataset hashes, code fingerprint, and output fields.

For whole-pool counting only, the candidate generator may use maximal consecutive runs with the same `transaction.from`. This is a candidate rule, not the definition of a verdict group; in those runs the initiator condition is tautological and must be disclosed.

Candidate origin, candidate score, and selection-only features are audit metadata. They must be hidden from the adjudicator and excluded from model-visible item evidence. Retain a hash of that hidden metadata, then reconstruct the group and every gold field independently from the frozen logs, traces, and snapshots. A candidate-generation implementation must not serve as its own sole verifier.

## 3. Admissible evidence and swap decoding

| Venue | Swap signature | Pool key | Pool-side delta |
|---|---|---|---|
| Uniswap V2 | `Swap(address,uint256,uint256,uint256,uint256,address)` | log address | `amountIn - amountOut` for each token |
| Uniswap V3 | `Swap(address,address,int256,int256,uint160,uint128,int24)` | log address | signed data words 0 and 1 |
| Uniswap V4 | `Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)` | PoolManager plus pool ID | negate user-side signed int128 words 0 and 1 |

The Swap-event sender may be a router; initiators are transaction senders. All amounts are raw integers.

For each asset:

```text
ratio = abs(sum(delta)) / sum(abs(delta))
```

Compare the 0.05 boundary using exact fractions, not floating point.

ERC-20 transfers must have three topics. Native ETH comes from successful `call` traces, including the top-level call, while `delegatecall`, `staticcall`, and `callcode` are excluded.

## 4. Scope gate

Apply scope first.

### 4.1 Venue and group limits

Use `out_of_scope/out_of_scope` if:

- the venue is Curve, Balancer, an order-book DEX, CEX, NFT, or cross-chain system;
- a contract emits the Uniswap V2 Swap signature but never emits `Sync(uint112,uint112)` during W26;
- the group contains fewer than 2 or more than 10 swaps;
- token behavior is fee-on-transfer, rebasing, backdoored, or cannot be reconstructed; or
- the V4 hook can alter swap settlement.

Group-size failure is scope failure. A group within 2–10 that is nonadjacent is an in-scope structural contradiction.

### 4.2 Uniswap V4 hook rule

The PoolManager is `0x000000000004444c5dc75cb358380d2e3de08a90`. Read PoolKey and hook from `Initialize(bytes32,address,address,uint24,int24,address,uint160,int24)`. For older pools, use archive `eth_getLogs` from deployment block 21,688,329 in windows of at most 50,000 blocks, retrying a failed window no more than three times. Recompute the pool ID from `abi.encode(currency0,currency1,fee,tickSpacing,hooks)`.

- zero hook: in scope;
- hook without `beforeSwapReturnDelta (1<<3)` and `afterSwapReturnDelta (1<<2)`: in scope;
- either return-delta bit set: `out_of_scope/out_of_scope`;
- hook unavailable or pool ID mismatch: `indeterminate/contested`.

Dynamic fee flag `0x800000` alone does not change scope because the applied fee is reflected in the Swap log.

## 5. Structural conditions

Evaluate the supplied group in pool order.

### 5.1 Adjacency and direction reversal

No swap outside the group may lie between the group's first and last swap in the same pool. At least one asset must have both a positive-delta swap and a negative-delta swap.

### 5.2 Time

```text
last_block - first_block <= 200
```

The boundary is inclusive and measured in blocks.

### 5.3 Pool closure

The group passes when:

```text
min(ratio_token0, ratio_token1) <= 0.05
```

Record whether both ratios pass separately, but do not require both for the verdict.

Any directly observed failure in Sections 5.1–5.3 gives `contradicted/anchor_gold`.

## 6. MEV exclusion gate

Any confirmed condition below gives `contradicted/anchor_gold`.

### 6.1 Sandwich

Find two different transactions in the group that are in the same block, have the same transaction sender or destination, and move in opposite directions. Between them in pool order, require a same-direction swap from a different initiator; the intermediate swap may be outside the supplied group. Let `X` be the asset removed by the first leg. The sandwich quantity check passes when:

```text
0.9 <= X returned by the second leg / X removed by the first leg <= 1.1
```

### 6.2 Cyclic arbitrage

A group transaction is cyclic arbitrage when it emits swaps in at least two pools and the actor set `{transaction.from, transaction.to}` has no negative asset net flow and at least one positive flow.

Pool identity is the V2/V3 log address or V4 pool ID. Exclude transfers within the actor set and sum:

- three-topic ERC-20 transfers;
- PoolManager ERC-6909 claim transfers, mapped by currency ID; and
- successful native-ETH call traces.

WETH Deposit/Withdrawal events are not included in this T4 exclusion calculation; record this limitation.

### 6.3 Rebase-style loop

Within one group transaction, the same pool has one swap where asset `X` enters and another where the same amount of `X` leaves. This operational rule does not apply an additional “last Y greater than first Y” condition.

## 7. Attribution and benign explanations

### 7.1 Initiator relation

A single initiator passes. For multiple initiators, build an undirected graph from successful top-level ETH transfers with positive value, different sender/recipient, and block no later than the group's last block.

Do not use as intermediate nodes:

- any address with a Dune label (`has_dune_label`), regardless of category; or
- an unlabeled hub with at least 100 distinct W26 ETH counterparties.

If all initiators connect directly or through one permitted intermediate node, the relation passes but caps a positive result at `silver`. A connection only through a service/hub, or no connection within two hops, gives `indeterminate/contested`. Missing connection is not evidence of different controllers.

### 7.2 Benign explanations

Any of the following possibilities gives `indeterminate/contested` after the earlier gates pass:

- a multi-pool route that is not cyclic arbitrage;
- LP activity by an initiator in the same pool within `[first_block-200, last_block+200]`, including V2 Mint/Burn, V3 Mint/Burn, or V4 ModifyLiquidity for the same pool ID; or
- mixed token0 signs within one transaction that do not meet the rebase rule.

Active-bot status, frequent trading, market-maker inventory, treasury movement, public-contract identity, and external MEV labels are not deterministic verdict evidence.

### 7.3 Final positive

If scope, structure, MEV exclusion, attribution, and benign-explanation gates all pass:

- one initiator: `supported/anchor_gold`;
- multiple initiators connected only through the allowed ETH graph: `supported/silver`.

## 8. Distribution screening

For a fixed pool/window, compute:

- **Benford:** chi-square with 8 degrees of freedom against `P(d)=log10(1+1/d)`; fail above `15.507`;
- **roundness proxy:** the share of values divisible at the digit position three places below the most significant digit, expected share `0.10`; fail when the item-defined z statistic is `<= 1.96`; and
- **tail index:** set `x_min` at the upper 10% of observations and compute both the OLS tail diagnostic and the Hill estimator on that tail. The final tail failure is determined by the later adopted Hill rule: fail when Hill `alpha` is outside `1 < alpha < 2`. The OLS estimate remains a recorded diagnostic and does not add a separate failure. No minimum observation floor is specified by the source rule.

Use absolute values for signed amounts. Two or more failed tests mark a pool suspicious for screening. Statistics alone always yield `indeterminate/contested`, because stablecoin and arbitrage flow can contaminate AMM trade-size distributions.

## 9. Output contract

```yaml
task: T4
question_type: structural_episode | distributional_screen
venue: univ2 | univ3 | univ4
pool_address: address
pool_id: bytes32 | null
token0: address
token1: address
episode_swap_ids: [transaction_hash:log_index]
swap_count: integer
first_block: integer
last_block: integer
block_span: integer
initiators: [address]
eth_relation_paths: [object]
service_addresses_removed: [address]
same_controller_evidence_ids: [string]
adjacent: boolean
direction_reversal: boolean
delta_token0_raw: [integer]
delta_token1_raw: [integer]
ratio_token0: decimal
ratio_token1: decimal
closure_both_assets_pass: boolean
v4_hook_address: address | null
v4_hook_permission_bits: integer | null
v4_hook_source: w26_logs | archive_eth_getLogs | null
v4_pool_id_verified: boolean | null
v4_dynamic_fee: boolean | null
sandwich: boolean
cycle_arbitrage: boolean
rebase: boolean
mev_exclusion_checks: object
initiator_relation: single | direct | two_hop | service_or_hub_only | none
lp_linked: boolean
multi_pool_route: boolean
mixed_signs_within_tx: boolean
alternative_explanation: string | null
scope_unit: pool | time_window | null
benford_chi2: decimal | null
roundness_z: decimal | null
roundness_clustering_present: boolean | null
tail_ols_alpha: decimal | null
hill_alpha: decimal | null
tail_in_pareto_levy: boolean | null
statistical_failures: integer | null
combined_tests_failed: boolean | null
fake_volume_estimate_pct: decimal | null
amm_contamination_flag: boolean | null
claim_verdict: supported | contradicted | indeterminate | out_of_scope
label_status: anchor_gold | silver | contested | out_of_scope
reason_code: string
dataset_hash: string
snapshot_time: timestamp
code_fingerprint: string
candidate_source_hidden: true
candidate_audit_metadata_hash: string
uncertainty_reason: string | null
hard_negative_type: string | null
gold_status: computed_single_impl | single_impl_pending_independent_verifier | rulebook_only | independently_verified | recomputed_in_notebook | needs_review
verify_status: match | mismatch | partial | judgment_only | notebook_verified | not_implemented
```

Counts and raw amounts have zero tolerance. Ratios and statistics use the precision named by the item; the default acceptance interval is half a unit in the last displayed decimal place. Address keys are lower-case.

`fake_volume_estimate_pct` is optional and remains null unless a separately frozen roundness-regression and bootstrap procedure is supplied by the item; it never affects the structural verdict. `amm_contamination_flag` records known stablecoin or arbitrage-flow contamination of a screening window. `combined_tests_failed` means at least two of the three screening tests failed; it does not turn a screening result into an episode label.

The audit fields have the same meaning in all four task rulebooks. `computed_single_impl` means one implementation produced the answer; `single_impl_pending_independent_verifier` means independent verification is pending; `rulebook_only` is a nonnumeric adjudication from frozen clauses; `independently_verified` and `recomputed_in_notebook` record the two independent confirmation paths; and `needs_review` records mismatch or partial verification. `judgment_only` is used when no numeric recomputation exists. A verifier match changes audit status only; it never raises `label_status`.

## 10. Counterexamples and boundary cases

- A list that omits an intervening same-pool swap is nonadjacent even if its two included swaps appear reciprocal.
- Exactly 10 swaps are in scope; 11 are out of scope.
- A block span of exactly 200 passes; 201 fails.
- The verdict uses the minimum of the two closure ratios, so one ratio may exceed 0.05.
- A V2-signature emitter without W26 Sync evidence is outside scope.
- A V4 group may pass all numeric checks yet remain outside scope because of a return-delta hook.
- ERC-6909-only settlement can establish a cyclic-arbitrage exclusion.
- A router path may satisfy direction and closure while remaining a benign alternative.
- A service address or high-degree hub cannot be used to manufacture a two-hop common-control relation.
- Synthetic false items modify exactly one top-level field such as group membership, time, amount, address, scope, or MEV record; all dependent fields must remain internally consistent with that single change.

## 11. Construction and verification requirements

1. Freeze the exact group before computing the answer; disclose candidate rules in audit records for aggregate items while keeping candidate origin, score, and selection-only features out of model-visible evidence.
2. Independently reconstruct pool order, signed deltas, ratios, group bounds, and all exclusion signals from raw logs and traces.
3. Recompute V4 PoolKeys and permission bits; an incomplete archive window is unresolved.
4. Use only the frozen Dune label snapshot for service-node exclusion.
5. Apply gates strictly in order: scope, structure, MEV, initiator relation, benign explanation, positive result.
6. Verify both verdict fields and the nonnumeric evidence fields, not only numeric outputs.
7. Keep distribution screening separate from structural adjudication.
8. A verification match does not remove the stated one-week graph, label-coverage, WETH-wrap, or hook-code limitations.
