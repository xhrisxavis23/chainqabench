# T3 Item-Traced Operational Rulebook

## Status and authority

This document reconstructs the operational T3 rules from the forty T3 items in the frozen 160-item benchmark, their typed answer fields, their computation code, and their independent verifiers. It is the canonical operational T3 rulebook for the frozen benchmark.

When prose and executable artifacts disagree, this document follows the behavior required to reproduce the frozen item answers. Every normative rule below was checked against the frozen items and independent verifiers. A rule needed to close an executable branch but not directly instantiated by an item is marked **operational completion**.

## 1. Scope and unit of adjudication

T3 covers three claims separately. It never asks the generic question “is this MEV?”

| Claim type | Unit | Operational question |
|---|---|---|
| Sandwich | ordered pair of swaps in one pool | Do two controlled, reciprocal legs bracket a worse-priced third-party swap? |
| Arbitrage | transaction | Does a multi-pool exchange cycle close and yield an admissible gain? |
| Liquidation | transaction | Did a successful third party repay debt and receive collateral? |

The observation window is Ethereum mainnet blocks 25,369,414 through 25,419,597, corresponding to 2026-06-22 through 2026-06-28 UTC. T3 establishes ledger-visible structure and flows. It does not establish intent, legal status, counterfactual victim loss, or a liquidation discount when no valuation surface is available.

### 1.1 Item-bounded terms

Every item bounds its claim. The decision tables below are always applied within the following three terms, which are read from the item itself:

1. **Named checks.** An item may list its own checks for a claim instead of invoking this rulebook's definition of that claim. It is then adjudicated on the checks it names, through the rows of the relevant table. In particular, an arbitrage item that names beneficiary ETH/WETH net change as the quantity compared with gas uses that quantity in row 5 of Section 6.4 in place of the Section 6.2 swap gain. An item that asks whether a transaction meets this rulebook's arbitrage conditions uses the Section 6.2 swap gain.
2. **Stated configurations.** An item that describes a configuration in words, rather than naming a transaction, pool, or block, is adjudicated on that configuration as stated. Features the item does not state are absent: examples are an additional third-party swap between sandwich legs, an undecoded exchange leg, a failed receipt, or V4 settlement that cannot be closed. The verifier collects every raw-data instance of the stated configuration, reports instances that carry an unstated feature separately, and applies the table to the rest; one verdict is returned only when all of them reach the same row. A count requested in the same item reports the screen the item names.
3. **Registered evidence profile.** An item's `data_sources` field is its registered evidence profile. Section 4 is applied within that profile.

## 2. Input evidence and deterministic ordering

The admissible raw evidence is the archive-node RPC collection for the observation window:

- blocks and transaction bodies;
- receipts, including status, gas used, effective gas price, and logs;
- logs obtained through RPC; and
- execution traces, including internal calls and call status.

ERC-20 transfers are decoded from three-topic `Transfer(address,address,uint256)` logs. Four-topic transfers are ERC-721 transfers and are excluded from amount calculations. Native ETH moves only through successful `call` traces with positive value and `status=1`; `delegatecall`, `staticcall`, and `callcode` do not move value independently.

Logs and swaps are ordered by `(block_number, transaction_index, log_index)`. Counts use integer arithmetic. Token amounts remain in raw token units unless a question explicitly requests a ratio or percentage.

Dune-derived labels and tables may be used for item selection, cross-checking, or evidence grading only where the item explicitly asks for that metadata. They do not replace the RPC-derived claim computation.

## 3. Decoded swap surface and pool identity

Only the following signatures define decoded swaps:

| Venue | Event signature | Pool identity |
|---|---|---|
| Uniswap V2 | `Swap(address,uint256,uint256,uint256,uint256,address)` | log address |
| Uniswap V3 | `Swap(address,address,int256,int256,uint160,uint128,int24)` | log address |
| Uniswap V4 | `Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)` | log address plus pool ID |
| Curve | `TokenExchange(address,int128,uint256,int128,uint256)` | log address |
| Curve | `TokenExchangeUnderlying(address,int128,uint256,int128,uint256)` | log address |
| Curve | `TokenExchange(address,uint256,uint256,uint256,uint256)` | log address |
| Balancer | `Swap(bytes32,address,address,uint256,uint256)` | log address plus pool ID |

A contract address is not always a pool. Uniswap V4 and Balancer multiplex many pools through one contract, so grouping those venues only by contract address is an identification error.

For Uniswap V2, pool-side deltas are `amountIn - amountOut`. For Uniswap V3, the first two data words are signed `int256` pool-side deltas. Uniswap V4 amounts are user-side signed `int128`, so their signs are reversed to obtain pool-side deltas.

Direction is the sign of the pool-side token0 delta. Execution price is `tokens received by the trader / tokens given by the trader`, calculated in raw units. Prices are compared only between swaps with the same direction.

## 4. Uniswap V4 evidence contract

The PoolManager is `0x000000000004444c5dc75cb358380d2e3de08a90`. Recover a PoolKey from `Initialize(bytes32,address,address,uint24,int24,address,uint160,int24)` and verify that `keccak256(abi.encode(currency0,currency1,fee,tickSpacing,hooks))` equals the pool ID.

PoolManager ERC-6909 `Transfer(address,address,address,uint256,uint256)` uses `[topic0, from, to, id]` with `[caller, amount]` in data. The claim ID is interpreted as the currency address. A zero `from` mints a claim and a zero `to` burns one.

For a transaction containing V4 swaps, assign the first applicable `v4_status`:

1. `pool_unknown`: the PoolKey cannot be verified;
2. `hook_return_delta`: a swapped pool has a swap-return-delta permission bit (`0x08` or `0x04`);
3. `v4_liquidity_or_donate`: the transaction contains V4 `ModifyLiquidity` or `Donate`;
4. `not_closing`: the per-currency pool-side swap amounts do not close against ERC-20, successful ETH-call, and ERC-6909 settlement; or
5. `closes`: none of the preceding conditions applies.

Only `closes` is adjudicable under the full V4 evidence profile. `pool_unknown`, `hook_return_delta`, `v4_liquidity_or_donate`, and `not_closing` map to `out_of_scope/out_of_scope` in the final executable verifier. The `pool_unknown` branch is an **operational completion**: no frozen item directly instantiates it, but the final verifier implements it consistently with other non-adjudicable V4 states.

An item whose registered evidence profile (Section 1.1) lacks the PoolKey and settlement surfaces needed for V4 closure also returns `out_of_scope/out_of_scope`. A profile without execution traces cannot establish successful ETH-call settlement, so V4 closure cannot be evaluated under it. Absence of an ERC-20 transfer alone is insufficient: a V4 transaction remains adjudicable when ETH and ERC-6909 evidence closes the settlement.

## 5. Sandwich rules

### 5.1 Candidate space

Enumerate every ordered pair of decoded swaps in the same pool for which the second follows the first and the block difference is between zero and five inclusive. Include pairs in the same transaction. Do not prefilter on direction, sender, victim, success, same-block status, or profitability.

The candidate count must therefore be computed before the verdict conditions. Counts produced by grouping V4 or Balancer only by contract address are reported only as the deliberately incorrect comparison requested by the relevant items.

### 5.2 Evidence fields

- **Reciprocal legs:** the front and back swaps have opposite pool-side directions.
- **Third-party victim:** a swap between the legs has the front leg's direction and is sent by an address other than the front/back sender.
- **Worse execution:** the minimum intermediate execution price is below `front_price * (1 - tau)`.
- **Adopted threshold:** `tau = 0.005`. Sensitivity items may additionally report `0.0005`, `0.001`, and `0.002`.
- **Attribution:** the strongest evidence is equal transaction senders. A shared destination or final recipient can support weaker attribution, except when the item designates that address as a shared router. When a router forwards assets in the same transaction, follow the onward transfer to the final recipient.
- **Ordering control:** same-block execution supports the strongest grade. A cross-block pair remains in the five-block candidate space.
- **Liquidation exclusion:** a liquidation event in a front/back transaction disqualifies the sandwich claim.

The front/back sender is not a victim. A positive round-trip amount is a reported feature rather than a verdict requirement. Same-pool liquidity addition before the victim and removal after it can describe a JIT-like sandwich and does not by itself disqualify or promote the claim.

### 5.3 Verdicts

| Conditions | `claim_verdict` | `label_status` |
|---|---|---|
| reciprocal legs; third-party same-direction victim; worse price at `tau=0.005`; same sender; same block; no liquidation event | `supported` | `anchor_gold` |
| the same structure, but attribution relies on destination/final recipient or the pair spans blocks within the five-block space | `supported` | `silver` |
| non-reciprocal pair, span over five blocks, no third-party victim, or liquidation event | `contradicted` | `anchor_gold` |
| required amount decoding or attribution cannot be resolved, or the worse-price test fails without meeting a direct negative row | `indeterminate` | `contested` |

Different sender addresses alone are not direct proof of different controllers.

### 5.4 Pair matching boundary

The forty T3 items test same-block filtering as a reported structural count, but none asks for M1 victim-level matching or a tie-breaking rule among multiple candidate pairs. M1 matching is therefore outside the frozen 160-item answer contract and is not a normative item rule. Any later pair-level experiment using M1 must publish its tie rule separately and must not change the item verdicts defined here.

## 6. Arbitrage rules

### 6.1 Candidate space and beneficiaries

The population comprises transactions with at least two decoded swaps. Beneficiaries are `transaction.from` and `transaction.to`.

For each asset, add beneficiary receipts and subtract beneficiary payments across:

1. three-topic ERC-20 transfers;
2. canonical WETH deposits and withdrawals;
3. successful native-ETH calls; and
4. PoolManager ERC-6909 claims mapped to their underlying currency.

Merge ETH and WETH into one asset. Exclude ETH sent by a beneficiary to the block miner from beneficiary net gain and report it separately as builder payment. Zero net change is neither a decrease nor an increase.

### 6.2 Cycle closure, swap gain, and gas

Cycle closure is determined from full per-asset beneficiary net change. A transaction with both a decreased asset and an increased asset is plain routing rather than a closed arbitrage cycle.

Unless the item names another quantity (Section 1.1), the gain compared with gas is narrower than full beneficiary net change. Sum only ETH/WETH exchanged between beneficiaries and contracts that emitted decoded swap logs. Exclude flows associated with `Mint`, `Burn`, `Collect`, or `ModifyLiquidity` in the same transaction because they can be liquidity principal rather than swap profit. For V4, include admissible PoolManager ETH/WETH and ERC-6909 settlement.

Convert a non-ETH/WETH increased asset only with rates from decoded swaps in that same transaction. External prices and oracles are not admissible. Gas cost is `gas_used * effective_gas_price`.

### 6.3 Undecoded legs and precedence

An exchange leg exists when two addresses exchange different ERC-20 assets in one transaction. If neither endpoint emitted a decoded swap, it is an undecoded leg. Lending and repaying the same token is a flash-loan leg, not an exchange leg.

An undecoded exchange leg takes precedence over pool-count, cycle, and gas tests. This prevents an incompletely decoded transaction from being promoted merely because several decoded pools are present.

### 6.4 Verdicts

Apply the rules in this order:

1. A transaction with no decoded swap, or with non-`closes` V4 status, is `out_of_scope/out_of_scope`.
2. A failed transaction is `contradicted/anchor_gold`.
3. A transaction with an undecoded exchange leg is `indeterminate/contested`.
4. A single-pool exchange, or a transaction with both decreased and increased assets, is `contradicted/anchor_gold`.
5. A successful transaction with no decreased asset, at least three distinct pools, no undecoded leg, and admissible swap gain greater than gas is `supported/anchor_gold`.
6. A closed successful cycle with only two pools, or with an increased asset that cannot be converted to ETH/WETH by an in-transaction decoded rate, is `supported/silver`.
7. A remaining unresolved case is `indeterminate/contested`.

## 7. Liquidation rules

### 7.1 Detection surface

Frozen event signatures:

- `LiquidationCall(address,address,address,uint256,uint256,address,bool)`
- `LiquidationCall(address,address,address,uint256,uint256,address)`
- `LiquidateBorrow(address,address,uint256,address,uint256)`
- `AbsorbDebt(address,address,uint256,uint256)`
- `Liquidate(address,address,address,uint256,uint256,uint256,uint256)`
- `Bite(bytes32,address,uint256,uint256,uint256,address,uint256)`
- `Bark(bytes32,address,uint256,uint256,uint256,address,uint256)`
- `Liquidate(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)`

Frozen call selectors: `0x00a718a9`, `0xf5e3c462`, `0x6f70e66f`, `0xc3cecfd2`, and `0xd8eabcb8`.

Event and selector counts describe complementary detection surfaces. Their union includes failed transactions and failed child calls for diagnostic counting. A candidate's presence in that union is not evidence that a liquidation completed.

### 7.2 Claim evidence

For a positive liquidation claim, require:

- an explicit frozen liquidation event;
- successful outer transaction and successful actual liquidation call;
- different borrower and liquidator;
- debt-asset outflow from the liquidator;
- collateral-asset inflow to the liquidator; and
- transaction-level flow closure.

The event's liquidator field controls the role check. The outer transaction sender need not be the liquidator. A selector-only call that reverted or produced no liquidation event and no token flow is a direct negative.

### 7.3 Verdict and grade

| Conditions | `claim_verdict` | `label_status` |
|---|---|---|
| all claim evidence closes and the emitter is on the frozen cross-check list | `supported` | `anchor_gold` |
| all claim evidence closes and the emitter is absent from that list | `supported` | `silver` |
| failed outer/actual call, self-liquidation, or selector-only unclosed flow | `contradicted` | `anchor_gold` |
| incomplete flow or asset identity, or a claim requiring collateral-discount valuation | `indeterminate` | `contested` |

The cross-check list affects only evidence grade after the ledger-derived claim verdict has been fixed. Absence from that list is not a negative. No available price surface supports a liquidation-discount claim, so such a claim remains indeterminate.

## 8. Common scope and verdict vocabulary

Priority-fee rank, direct miner payment, or prior actor activity is circumstantial ordering evidence. It does not determine the MEV type or promote an evidence grade.

Use `out_of_scope/out_of_scope` for:

- a non-adjudicable V4 state under Section 4;
- a transaction for which none of the seven swap signatures decodes a swap;
- cross-chain activity; or
- activity outside the observation window.

A transaction with some decoded swaps and one unresolved exchange leg is `indeterminate/contested`, not out of scope.

| `claim_verdict` | Meaning | Allowed `label_status` |
|---|---|---|
| `supported` | the registered evidence supports the fixed claim | `anchor_gold`, `silver` |
| `contradicted` | direct evidence refutes the fixed claim | `anchor_gold` or, only for a weak opposing signal, `contested` |
| `indeterminate` | required evidence is incomplete or non-closing | `contested` |
| `out_of_scope` | the registered task evidence cannot adjudicate the claim | `out_of_scope` |

## 9. Answer and verification contract

Each item returns only its declared typed answer fields. Items that request a verdict return `claim_verdict` and `label_status` together. Numerical fields are exact integers unless the item schema specifies a decimal tolerance; the execution-price item uses absolute tolerance `1e-6`.

An item is accepted only when an independent implementation recomputes every required field from the registered evidence and matches the answer key. Human-readable explanations are not substitutes for typed fields. The final validation traced all forty T3 items and reran both independent T3 verifiers from isolated copies: all forty items matched their answer keys with no conflicts.

## 10. Explicit exclusions from this item-traced contract

The following material may be useful for later experiments but is not required to reproduce any of the forty T3 item answers:

- M1 victim-level pair matching and its tie-breaking rule;
- learned or searched claim weights and thresholds;
- train/test day splits, random-label controls, McNemar acceptance tests, and claim-ablation limits;
- pair-level benchmark scoring variants; and
- a generic binary “MEV” label across the three claim types.

These exclusions prevent an uninstantiated experiment design from being mistaken for an item-generation or item-scoring rule.
