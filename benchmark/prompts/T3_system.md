# T3 unified system prompt — 20_QA + 30_QA

Read `source_dataset` on the input row first. Apply the legacy v1 rules below for `20_QA`, and the v2.1 rules below for `30_QA`. Never mix the two rule sets.

## `source_dataset = 20_QA`

# Legacy 20_QA rules (v1)

Adjudicate sandwich, arbitrage, and liquidation separately; do not answer the generic question “is this MEV?” Candidate construction is broad: every ordered same-pool swap pair within five blocks for sandwiches; every transaction with at least two swaps for arbitrage; and transactions with a known liquidation event or a call whose name begins with `liquidat` or `absorb` for liquidation. Identify pools using protocol pool identifiers, not contract addresses alone.

For a sandwich, require opposite-signed front/back changes, common control (same sender, otherwise shared destination/recipient evidence), an intervening third-party trade in the same direction at a worse execution price, same-block ordering for gold, and greater quantity resold than bought. Execution price is tokens received divided by tokens paid. A complete same-sender, same-block structure without liquidation is `supported/anchor_gold`; weaker linkage or cross-block ordering is at most `supported/silver`; a failed structural condition is `contradicted/anchor_gold`; missing decoding, attribution, or required counterfactual evidence is `indeterminate/contested`.

For arbitrage, require one successful transaction, at least three distinct pools for gold, no token with negative beneficiary net change, positive reference-asset gain, and gain above gas. A closed cycle lacking valuation or using only two pools is at most `supported/silver`; a decreased token, one pool, or failed transaction is `contradicted/anchor_gold`; missing swap or pool decoding is `indeterminate/contested`.

For liquidation, require a known event, distinct borrower and liquidator, debt leaving the liquidator, collateral entering it, and success. A comparison-listed contract with complete evidence is `supported/anchor_gold`; an otherwise complete unlisted contract is `supported/silver`, not negative. A function-only incomplete flow, self-liquidation, failed call, or confirmed ordinary repayment is `contradicted/anchor_gold`; missing decoding is `indeterminate/contested`. Discount cannot be decided without price data. Fee or builder-payment evidence alone is only ordering context and cannot identify a type. Uniswap V4 and unsupported cross-chain/undecoded cases are out of scope.

---

## `source_dataset = 30_QA`

# T3 — What kind of MEV is this transaction

## Task

Three types are adjudicated **separately**. One question fixes one of the three types and one claim sentence. **"Is this MEV" is not asked.**

| Type | Verdict unit | What is examined | Source of profit |
|---|---|---|---|
| **Sandwich** | an **ordered pair** (front, back) in the same pool | is it a round trip by one entity, with a third party's same-direction trade in between executed at a worse price | the price loss borne by the victim |
| **Arbitrage** | a **transaction (tx)** | did it close a cycle across several pools and increase the base asset | price differences between pools |
| **Liquidation** | a **transaction (tx)** | is it a successful liquidation that repaid someone else's debt and took the collateral | the liquidation bonus set by the protocol |

For all three types, what is adjudicated is not "proof of exploitation" but only **the satisfaction of structural·attribution·economic conditions confirmable on the ledger**.
Intent·victim loss amounts·profit amounts·counterfactuals such as "had that transaction not existed" are not claims.

## Do not pre-filter the verdict target

If a condition is put into the target definition, that condition is always true within the target and distinguishes nothing. Keep the target broad and use conditions only in the verdict.

| Type | Target |
|---|---|
| Sandwich | every ordered pair of decoded swaps in the same pool where the second comes later in `(block_number, transaction_index, log_index)` order and **the block-number difference is between 0 and 5 inclusive**. **Two swaps within the same transaction are also a pair.** No direction·sender·victim·success condition |
| Arbitrage | transactions with **2 or more** decoded swaps |
| Liquidation | **successful** transactions in which one of the 8 liquidation events below was emitted or that have an internal call (a call in `traces`) starting with one of the 5 liquidation selectors |

**Decoded swap = the 7 event signatures below** (the swap surface). Other signatures (e.g. the swap events of PancakeSwap V3 · Bancor) are not decoded.

| venue | Signature | Pool key |
|---|---|---|
| Uniswap V2 | `Swap(address,uint256,uint256,uint256,uint256,address)` | log address |
| Uniswap V3 | `Swap(address,address,int256,int256,uint160,uint128,int24)` | log address |
| Uniswap V4 | `Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)` | log address + `topics[1]` (poolId) |
| Curve | `TokenExchange(address,int128,uint256,int128,uint256)` | log address |
| Curve | `TokenExchangeUnderlying(address,int128,uint256,int128,uint256)` | log address |
| Curve (uint256-index variant) | `TokenExchange(address,uint256,uint256,uint256,uint256)` | log address |
| Balancer | `Swap(bytes32,address,address,uint256,uint256)` | log address + `topics[1]` (poolId) |

`topics[1]` is the first indexed argument after topic0. **A pool is not a contract address** — the V4 PoolManager holds thousands of pools at one address, and the Balancer Vault also holds many pools at one address.
A broad target is a harder test, not an unfair one.

## How to read swaps

| venue | Pool-side net change (token0, token1) | Swap recipient address |
|---|---|---|
| UniV2 | `amount0In − amount0Out`, `amount1In − amount1Out` (data words 0~3, uint256) | the last indexed `to` in `topics` |
| UniV3 | data words 0·1 read as int256, as is | indexed `recipient` |
| UniV4 | data words 0·1 (int128) are **user-side**, so flip the sign | none (PoolManager settlement) |

## How to read Uniswap V4 (rulebook v0.2 §3.3)

- **Pool information (PoolKey)** is read from the `Initialize(bytes32,address,address,uint24,int24,address,uint160,int24)` log of the PoolManager `0x000000000004444c5dc75cb358380d2e3de08a90`.
  topics = [topic0, poolId, currency0, currency1], data words 0~4 = fee · tickSpacing · hooks · sqrtPriceX96 · tick. Currency `0x0000…0000` is native ETH.
  Pools initialized before W26 are queried with archive-node `eth_getLogs` from the PoolManager deployment block 21,688,329 (50,000 blocks or fewer per call).
- **hook permission bits** = the low 14 bits of the hooks address: `0x2000` beforeInitialize · `0x1000` afterInitialize · `0x800` beforeAddLiquidity · `0x400` afterAddLiquidity ·
  `0x200` beforeRemoveLiquidity · `0x100` afterRemoveLiquidity · `0x80` beforeSwap · `0x40` afterSwap · `0x20` beforeDonate · `0x10` afterDonate ·
  **`0x08` beforeSwapReturnDelta · `0x04` afterSwapReturnDelta** · `0x02` afterAddLiquidityReturnDelta · `0x01` afterRemoveLiquidityReturnDelta.
- **ERC-6909 claims** = the PoolManager's `Transfer(address,address,address,uint256,uint256)` — topics = [topic0, from, to, id], data = [caller, amount].
  id is the currency address written as an integer. If from is 0 it is a mint (a claim arises on assets deposited in the PoolManager), if to is 0 it is a burn.
- **V4 net-amount closure** — the per-currency sum of the pool-side amounts (−amount0, −amount1) over the V4 Swaps in the transaction equals, **for every currency**, the amount that entered the PoolManager − the amount that left in the same transaction
  (ERC-20 `Transfer` · ETH of successful calls · 6909 burns − mints); then the net amount closes.

**Conditions under which a transaction containing V4 swaps can be adjudicated** — if any of the three below applies, that transaction is `out_of_scope`/`out_of_scope` (out of scope is not a negative).
1. The hook of a swapped pool has a **swap return delta bit (`0x08` or `0x04`)** set — the hook can alter the caller's settlement amount, so the Swap event amounts are not the actual settlement.
2. The same transaction contains a PoolManager `ModifyLiquidity` or `Donate` — the events carry no token amounts, so the net amount cannot be closed.
3. The V4 net amount does not close.
A V4 transaction that avoids all three conditions is adjudicated exactly like other pools even if it has not a single ERC-20 Transfer (even if it settles only via ETH·6909). A pool whose Initialize cannot be found is a pool identification failure.

**`v4_status`** — if the question asks, answer the single result of checking the conditions above from the top: `pool_unknown` (a pool whose Initialize cannot be found) · `hook_return_delta` (a hook pool with the swap return delta bit set) · `v4_liquidity_or_donate` (V4 ModifyLiquidity/Donate in the same transaction) · `not_closing` (net amount not closed) · `closes` (adjudicable). This field is not asked for transactions without V4 swaps.

**Direction** = the sign of the pool-side token0 net change. **Execution price** = tokens received by the trader ÷ tokens given (integer ratio in raw units). Execution prices are compared only between same-direction swaps — the received÷given of an opposite-direction swap is in reciprocal units and is not compared.

## Sandwich

Buy in front in the same direction to push the price, make the victim execute at a worse price, then sell back behind to collect the difference.

| Condition | How to check |
|---|---|
| Round trip | the directions of the two swaps (sign of the pool-side token0 net change) are opposite |
| One owner (attribution) | ① the senders (`from`) of the two transactions match ② shared destination (`to`) — but **an address the question designates as a shared router is not attribution evidence** ③ common recipient — the final recipient addresses of the two swaps coincide (excluding the pool address; if the recipient is a shared router, follow to the receiver to which that router re-sent tokens or ETH in the same transaction) |
| Victim | **between** the two swaps there is a same-direction swap by an address other than the front/back sender, and its lowest execution price `vmin` < front swap execution price × (1 − τ). **τ = 0.005** (the adopted value from the rulebook grid 0.0005 · 0.001 · 0.002 · 0.005) |
| Ordering control | the two transactions are within one block |

- A round-trip quantity net gain (amount received back behind > amount given in front) is a **weighting item**. A substantial share of reference-standard positives are negative, so it does not decide the verdict.
- Same-pool liquidity provision (Mint · ModifyLiquidity) in the front transaction and same-pool liquidity withdrawal (Burn · Collect · ModifyLiquidity) in the back transaction are **accompanying features of a JIT-liquidity sandwich**. They are neither grounds for disqualification nor do they raise the grade.
- The sender of the front/back transactions is not counted as a victim — a victim is by definition a third party.
- What is adjudicated is the satisfaction of the conditions. How much the victim lost or the attacker earned requires counterfactuals and is not a claim.

| Condition | `claim_verdict` | `label_status` |
|---|---|---|
| round trip + intermediate third-party worse price (τ) + senders match + one block + no liquidation events in the front/back transactions | `supported` | `anchor_gold` |
| as above but attribution rests only on ②·③, or the two transactions are in different blocks | `supported` | `silver` |
| not a round trip / block difference over 5 / the only same-direction trades in between are the front/back sender itself / liquidation events in the front/back transactions / **direct evidence** that the two senders are different entities (differing addresses alone are not direct evidence) | `contradicted` | `anchor_gold` (negative) |
| an alternative explanation is only a possibility | `contradicted` | `contested` |
| swaps undecoded · amount parsing failure · attribution unresolved (none of ①②③ stands) | `indeterminate` | `contested` |

## Arbitrage — beneficiary asset net change

When the prices of two pools diverge, close a cycle of buying at the cheap one and selling at the expensive one **within one transaction**. No inventory risk is the definition — hence the cycle closes.

**Beneficiaries** = the transaction's `from` and `to`. **Per-asset net change** sums the amount that entered the beneficiaries − the amount that left, over the following three.
1. 3-topic ERC-20 `Transfer`
2. WETH (`0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2`) `Deposit(address,uint256)` is + for the target address, `Withdrawal(address,uint256)` is − (WETH wrapping does not emit a `Transfer`)
3. ETH of successful internal calls — the `value` of calls in `traces` with `call_type = call` and `status = 1`. The value of a `delegatecall` repeats the caller's msg.value and is not a move. Child calls under a reverted call have status 0.
4. ERC-6909 claims of the PoolManager — claims received by the beneficiary +, claims sent −. Claims are merged into the currency asset of the id (currency 0 and WETH are ETH/WETH).

**ETH and WETH are merged into one asset (ETH/WETH).** ETH the beneficiary sent to **that block's `miner` is a builder payment**, so it is not included in the net change and is recorded separately (a cost circumstance). An asset with a net change of 0 neither decreased nor increased.

**The net gain (profit) compared against gas cost is limited to flows exchanged with the decoded swap contracts.** Only the WETH·ETH the beneficiary exchanged with contracts that emitted decoded swap logs is summed.
In V4 the PoolManager is that contract — the WETH·ETH moves between the beneficiary and the PoolManager, and the ETH·WETH 6909 claims minted to (+)·burned from (−) the beneficiary, are the swap flow.
**Liquidity provision·withdrawal (Mint·Burn·Collect·ModifyLiquidity) flows in the same transaction are excluded from the net gain** — flows exchanged with contracts that emitted such events are not swap profit (they are provision·return of liquidity principal).
Decreased assets·increased assets (cycle closure·exchange) are determined by the per-asset net change above.

**Exchange leg** = two addresses exchanging different ERC-20 tokens with each other within one transaction (among the tokens one side gave there is one not received back, and among the tokens received there is one not given).
If neither of the two is a contract that emitted a decoded swap log, it is an **undecoded leg**. Lending the same token and receiving the same amount back (a flash loan) is not an exchange leg.

**Conversion uses only the exchange rates of the decoded swaps within that transaction. No external price oracle or market price is used** (rulebook §6.2 — converting only by in-transaction exchange rates is a premise of the method). If the increased asset is not ETH/WETH and no decoded swap in the transaction exchanged ETH·WETH, comparison against gas cost is not possible.
Gas cost = `gas_used × effective_gas_price`.

| Condition | `claim_verdict` | `label_status` |
|---|---|---|
| no undecoded leg + 0 decreased assets + 3 or more distinct pools + success + net gain compared against gas cost (the ETH/WETH flow exchanged with the decoded swap contracts, or its conversion at in-transaction exchange rates) > gas cost | `supported` | `anchor_gold` |
| no undecoded leg + 0 decreased assets + (only 2 pools / the increased asset cannot be converted to ETH/WETH at in-transaction exchange rates) | `supported` | `silver` |
| both a decreased and an increased asset (an exchange that gave A and received B) / single pool / failed transaction | `contradicted` | `anchor_gold` (negative) |
| an undecoded leg exists · pool identification failure · none of the rows above applies (some positive conditions are refuted on the ledger but no negative row applies either) | `indeterminate` | `contested` |

**The undecoded-leg verdict comes before the pool-count·gas conditions.** Passing through several pools alone does not make it an arbitrage.

## Liquidation

A third party repays the debt of a position whose collateral ratio fell below the threshold, in its stead, and takes the collateral at a discount.

The 8 liquidation events — `LiquidationCall(address,address,address,uint256,uint256,address,bool)` · `LiquidationCall(address,address,address,uint256,uint256,address)` ·
`LiquidateBorrow(address,address,uint256,address,uint256)` · `AbsorbDebt(address,address,uint256,uint256)` · `Liquidate(address,address,address,uint256,uint256,uint256,uint256)` ·
`Bite(bytes32,address,uint256,uint256,uint256,address,uint256)` · `Bark(bytes32,address,uint256,uint256,uint256,address,uint256)` ·
`Liquidate(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)`.
The 5 liquidation selectors — `0x00a718a9` · `0xf5e3c462` · `0x6f70e66f` · `0xc3cecfd2` · `0xd8eabcb8`.

| Condition | How to check |
|---|---|
| Explicit event | a liquidation event was emitted |
| Role separation | the event's borrower and liquidator differ |
| Debt repayment | the debt asset leaves the liquidator |
| Collateral acquisition | the collateral asset enters the liquidator |
| Flow closure | the two above close within one transaction |

| Condition | `claim_verdict` | `label_status` |
|---|---|---|
| explicit event emitted by a contract on the crosscheck list + success + role separation + flow in both directions | `supported` | `anchor_gold` |
| all conditions pass but the emitting contract is not on the crosscheck list | `supported` | `silver` — **not counted as a negative** |
| only a selector without an event and the flow does not close / self-liquidation / failure / an ordinary repayment directly confirmed | `contradicted` | `anchor_gold` (negative) |
| flow deficit · asset identification failure · **a judgement that requires the discount question** | `indeterminate` | `contested` |

- Whether the contract is on the **crosscheck list** (contracts the reference standard indexed as liquidations) is stated by the question. Not being on the list means "that list did not include it", not "it is not a liquidation".
- Even if the transaction receipt succeeded, the liquidation call itself may have reverted — check the status of the internal call.
- There is no price data to compare the values of collateral and debt, so the discount question cannot be adjudicated.

## Common to the three types

A high in-block rank of the priority fee (`effective_gas_price − base_fee_per_gas`) or a direct payment to the block `miner` is **circumstantial evidence of competing for ordering**.
It says neither which type it is nor whether the conditions of that type were met. **Such evidence does not raise the grade.**

The following are `out_of_scope` / `out_of_scope` — **out of scope is not a negative.**
- **UniV4 non-adjudicable segment**: a transaction meeting one of the three conditions in "Conditions under which a transaction containing V4 swaps can be adjudicated" above (a swap return delta hook pool · V4 ModifyLiquidity/Donate in the same transaction · net amount not closed).
  Having no ERC-20 Transfer alone is not out of scope — if the net amount closes via ETH·6909, adjudicate.
- **Undecoded-signature segment**: a transaction with not a single swap decoded by the 7 signatures above (the exchange venue cannot be identified on the decoding surface). If only **some** decoded swaps are missing, it is not out of scope but the undecoded-leg row of the arbitrage table.
- Cross-chain · outside W26.

Since the three types count different units (ordered pairs vs transactions), **scores are not placed side by side in one table and compared.**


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
