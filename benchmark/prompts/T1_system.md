# T1 unified system prompt — 20_QA + 30_QA

Read `source_dataset` on the input row first. Apply the legacy v1 rules below for `20_QA`, and the v2.1 rules below for `30_QA`. Never mix the two rule sets.

## `source_dataset = 20_QA`

# Legacy 20_QA rules (v1)

Compute token holdings change for the supplied addresses and block interval. Sum ledger `Transfer` records directionally: receipts are inflow, sends are outflow, and transfers internal to a supplied address set cancel. Include protocol mint/burn transfers through the zero address and retain arbitrary-precision integers.

Account for token-specific exceptions. WETH `Deposit` and `Withdrawal` events may accompany `Transfer`; `TransferShares` can make a reported Transfer value differ from the economic amount; Uniswap V4 may settle without an ERC-20 Transfer.

Apply grades in this priority order: a two-provider `balanceOf` anchor agreeing with the ledger sum is `supported/anchor_gold`; disagreement is `contradicted/anchor_gold`; value-bearing non-Transfer events or interval pause/upgrade/ownership events yield `indeterminate/contested`; mint/burn/pause/upgrade selectors, or unavailable pre-W26 bytecode, cap a supported result at `silver`; otherwise use `supported/flow_gold`. For a claimed burn to the conventional dead address, any outbound transfer makes it `indeterminate/contested`; no outbound transfer permits at most `supported/silver`.

An absolute-balance anchor is obtained by `eth_call balanceOf` immediately before and at the end of the interval and is accepted only when two independent providers agree. An anchor overrides heuristic signals. A mismatch does not mean the Transfer sum was added incorrectly; report ledger change and anchored holdings change separately.

---

## `source_dataset = 30_QA`

# T1 — How much of which token did an address accumulate

## Task

An address set `U`, a token `X`, and a block window `[b0, b1]` (inclusive) are given.
The claim has the form "`U`'s holdings of `X` changed by Δ during `[b0, b1]`". Adjudicate this claim and answer the values used in the verdict.
A question that does not ask for a verdict computes only the requested values.

The values come in two layers.

- **`flow_delta_raw` (ledger net)** — the sum of in-window `Transfer`s by direction
  - inflow `inflow_raw` = sum of `value` where `to ∈ U` and `from ∉ U`
  - outflow `outflow_raw` = sum of `value` where `from ∈ U` and `to ∉ U`
  - transfers that move only within `U` (including self-transfers) are counted in neither inflow·outflow
  - if the sender is `0x0…0` it is a mint, if the receiver is `0x0…0` it is a burn. Both are included in the ledger net
  - if `X` is WETH (`0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2`), add the sum of `wad` in `Deposit(dst∈U)` and subtract the sum of `wad` in `Withdrawal(src∈U)`.
    These two events do not emit a `Transfer`
  - **Uniswap V4 claims are holdings too.** Among the PoolManager (`0x000000000004444c5dc75cb358380d2e3de08a90`) ERC-6909 `Transfer(address caller, address indexed from, address indexed to, uint256 indexed id, uint256 amount)` events, those with `id = uint256(X)` are summed with the same direction rule as above (`topics[1]`=from · `topics[2]`=to · `topics[3]`=id · second word of `data` = amount). If from is `0x0…0` it is a claim mint, if to is `0x0…0` it is a claim burn
  - this claim portion is `erc6909_delta_raw`, the rest (`Transfer` net + WETH correction) is `erc20_delta_raw`, and `flow_delta_raw` = `erc20_delta_raw` + `erc6909_delta_raw`
- **`balance_delta_raw` (balance delta)** — only in questions where the archive is available.
  `Σ_{a∈U} balanceOf(a)@b1 − balanceOf(a)@(b0−1)` plus the PoolManager claim balance delta `Σ_{a∈U} PoolManager.balanceOf(a, uint256(X))@b1 − …@(b0−1)` (selector `0x00fdd58e`). Adopted only when two different providers return the same value

If the claimed window extends beyond W26, `flow_delta_raw` counts only the part inside W26 (it is not used in the verdict, since ① catches it). If `X` is not an ERC-20, there are no 3-topic `Transfer`s and it is 0.

All values are decimal integers in the token's raw units. Negative values are allowed and no commas are used. `value` can have up to 78 digits, so it is handled as an integer.

**Archive queries.** Each question states "archive-node queries (eth_call · eth_getCode) are available/not available".
Use the data below only in questions that state they are available. If not stated, they are not available.

| Name | RPC method | Contents |
|---|---|---|
| `archive_eth_call` | `eth_call` (token balanceOf · PoolManager `balanceOf(address,uint256)`) · `eth_getCode` — at a specified block | balance·bytecode at an arbitrary block. Only when the question allows it |

## Verdict order

Go through the following in order and **stop at the first place that catches.** `reason_code` is the code of the row where you stopped.

**① Out of scope → `out_of_scope` / `out_of_scope`**

| `reason_code` | Condition |
|---|---|
| `window_outside_w26` | `[b0, b1]` does not lie entirely within W26 (25369414 ~ 25419597) |
| `absolute_balance` | asks for the balance level at a point in time, not a change |
| `unsupported_asset` | `X`'s `Transfer` has 4 topics (ERC-721, the third indexed value is a tokenId), or it is ERC-1155·native ETH. A V4 claim with `id = 0` (the native ETH currency, `X = 0x0…0`) is also not an ERC-20 and belongs here |
| `selfdestruct_token` | `X` self-destructed within the window |

Even if the value can be read via the archive, if ① catches it is out of scope. The archive is used only to confirm boundary balances for claims inside W26.

**② Holds that even an anchor cannot resolve → `indeterminate` / `contested`**

| `reason_code` | Condition |
|---|---|
| `address_set_not_fixed` | `U` is not fully enumerated ("A etc.") or includes addresses chosen by looking at in-window transfers (e.g. "the counterparties A exchanged with in this window"). The address set must be fixed before computation |
| `position_frozen` | there is a `Paused`·`Unpaused` of `X` within the window and `U`'s `X` balance at that block is greater than 0 (without an archive: the cumulative in-window net transfers up to that block > 0, or there are transfers after it) |
| `mint_burn_on_u` | there is a `0x0 → U` mint or a `U → 0x0` burn within the window, and the claim explains that change by a cause other than mint·burn, such as buying·accumulation. If the claim states **only the amount of change**, do not stop here; go on to ③ |
| `proxy_upgrade_in_window` | there is an `Upgraded` of `X` within the window. A claim over a partial window that does not include the upgrade block `ub` (`[b0, ub−1]` or `[ub, b1]`) is not caught by this row |
| `owner_change_on_u` | the previous·new owner in an `OwnershipTransferred` of `X` within the window is in `U` |
| `nonstandard_no_anchor` | `X` is nonstandard and the archive is not available in this question |

**③ Claim-value comparison**

| Case | Result | `reason_code` |
|---|---|---|
| archive available · Δ ≠ `balance_delta_raw` | `contradicted` / `anchor_gold` | `claim_vs_anchor` |
| archive not available · Δ ≠ `flow_delta_raw` | `contradicted` / `contested` | `claim_vs_ledger_only` |

Even with the same magnitude, a different direction (increased/decreased) is a different value. Even for a nonstandard token, if the archive balance delta directly refutes the claim, it is `claim_vs_anchor`.

**④ Matches the claim → `supported`, grade from the top**

| Condition | `label_status` | `reason_code` |
|---|---|---|
| `privilege_capable = true` | `silver` | `capability_detected` |
| `privilege_capable = unknown` | `silver` | `capability_unknown` |
| `X` emitted `TransferShares(address,address,uint256)` in W26 | `silver` | `nonstandard_cap` |
| archive available · Δ = `balance_delta_raw` ≠ `flow_delta_raw` | `silver` | `balance_not_ledger` |
| confirmed by the archive anchor | `anchor_gold` | `anchor_match` |
| ledger only, without an archive | `flow_gold` | `ledger_only` |

Even when the archive anchor confirms the claimed value, the privilege-capability cap is not lifted — capability means the balance can be changed outside the ledger.

## Properties used in the verdict

**`privilege_capable` — `true | false | unknown`**

- `true` : `X`'s code contains one of the eight selectors below, or `X` emitted `Paused`·`Unpaused`·`Upgraded`·`OwnershipTransferred` anywhere in W26 (exercise is evidence of capability)
  - `0x40c10f19`(mint) · `0x9dc29fac`(burn) · `0x42966c68`(burn) · `0x8456cb59`(pause) · `0x3f4ba83a`(unpause) · `0x3659cfe6`(upgradeTo) · `0x4f1ef286`(upgradeToAndCall) · `0xf2fde38b`(transferOwnership)
  - selectors are collected by scanning the bytecode from the start, skipping the operand length of PUSH-family opcodes, and gathering the operands of PUSH4
- `false` : the code was obtained and neither of the above holds
- `unknown` : the code cannot be obtained
- an address without code (`0x0…0`·EOA) yields empty code, hence `false`
- code source — for tokens deployed in W26, the result code of a successful `create` in `traces`; for tokens deployed earlier, archive `eth_getCode@b1` (only when the question allows it)

**`token_behavior` — `standard_erc20 | weth | nonstandard | not_erc20`**

| Value | Meaning |
|---|---|
| `standard_erc20` | a token whose balance moves by exactly the `value` of `Transfer` |
| `weth` | WETH — `Deposit`·`Withdrawal` are included in the ledger net |
| `nonstandard` | emitted `TransferShares(address,address,uint256)` in W26, or the archive balance delta differs from the ledger net (rebase·transfer tax) |
| `not_erc20` | an asset that is not an ERC-20 — `Transfer` with 4 topics (ERC-721)·ERC-1155·native ETH (V4 currency `0x0…0`). ① `unsupported_asset` |

Uniswap V4 is not a token behavior and **not a hold reason either.** Having called the PoolManager alone does not stop the verdict — with flash accounting, even if there is no `Transfer` in the middle of a swap, settlement (settle·take) leaves an ERC-20 `Transfer`, and the portion left in the PoolManager remains as an ERC-6909 claim. Both are counted by the definitions above. A value that counts only ERC-20 and omits claims is not a holdings change. If a hook contract holds claims, they are the holdings of that hook address.

`0x…dEaD` is an ordinary address. A burn is only `to = 0x0…0`. A claim of the form "sent to dEaD, hence burned" is scored as a holdings claim with dEaD as `U`.

**`change_cause` — `transfer_only | mint | burn | mint_and_burn`** : whether a mint (`0x0 → U`)·burn (`U → 0x0`) contributed to `U`'s in-window change. Only 3-topic `Transfer`s are considered — if none, `transfer_only`.

## Answer fields

Answer only the fields the question selects in `answer_fields`. Amount fields are integers in raw units.
**All verdict questions ask for the same fields** — `flow_delta_raw` · `token_behavior` · `change_cause` · `privilege_capable` · `claim_verdict` · `label_status` · `reason_code`, and questions where the archive is available add `balance_delta_raw`. The field names reveal nothing about the case.

| Field | Meaning |
|---|---|
| `inflow_raw` · `outflow_raw` · `internal_raw` | inflow sum · outflow sum · sum of moves only within `U` |
| `transfer_delta_raw` | net counted from `Transfer` alone (before WETH correction) |
| `erc20_delta_raw` · `erc6909_delta_raw` | ERC-20 portion net (including WETH correction) · PoolManager ERC-6909 claim portion net |
| `flow_delta_raw` | ledger net = ERC-20 portion + claim portion (WETH after correction) |
| `balance_before_raw` · `balance_after_raw` · `balance_delta_raw` | holdings at `b0−1` · holdings at `b1` · their difference (token balance + PoolManager claim balance) |
| `token_behavior` · `change_cause` · `privilege_capable` | the values of 'Properties used in the verdict' above |
| `claim_verdict` · `label_status` | the two-axis verdict |
| `reason_code` | the code of the row where the verdict order stopped (exactly the values in the tables above) |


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
