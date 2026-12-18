# T1 Canonical Rulebook: Token-Holding Change

## 1. Purpose and item scope

W26 is Ethereum mainnet blocks 25,369,414 through 25,419,597 (2026-06-22 through 2026-06-28). All intervals in this task must lie within that frozen window.

T1 items ask how the holdings of an ERC-20 asset `X` changed for a fixed address set `U` over an inclusive Ethereum block interval `[b0, b1]`. An item may ask for the deterministic amount, adjudicate a stated amount or direction, or test a documented boundary case. It must not infer investment intent, buying motivation, price impact, or balances outside the stated interval.

For T1, **holdings of `X`** means the sum of:

1. ERC-20 balances, `sum(balanceOf(X, a))` for `a in U`; and
2. Uniswap V4 PoolManager ERC-6909 claim balances, `sum(balanceOf(a, id))`, where `id = uint256(uint160(X))`.

The PoolManager address is `0x000000000004444c5dc75cb358380d2e3de08a90`. A claim is a withdrawable claim on the underlying currency. Omitting it can silently misstate the holdings of an address that uses Uniswap V4.

Native ETH, ERC-721, ERC-1155, and periods outside the benchmark window are outside T1.

## 2. Inputs that must be frozen before construction

Each item fixes, before any target-window result is inspected:

- the lower-cased address or address set `U`;
- token contract `X`;
- inclusive blocks `b0` and `b1`;
- token behavior: `standard_erc20`, `weth`, `nonstandard`, or `not_erc20`;
- whether archive calls are supplied;
- dataset and block hashes, snapshot time, and computation fingerprint; and
- the exact claim wording and requested output fields.

An address set is not fixed if membership is defined from transfers observed inside the same interval, such as “all addresses that exchanged with A during `[b0,b1]`.” Such a circular set is adjudicated as `indeterminate/contested`.

## 3. Admissible evidence

### 3.1 Ledger evidence

- ERC-20 `Transfer(address,address,uint256)` logs with exactly three topics;
- WETH `Deposit(address,uint256)` and `Withdrawal(address,uint256)` logs;
- PoolManager ERC-6909 `Transfer(address,address,address,uint256,uint256)` logs;
- events for mint, burn, pause, proxy upgrade, and ownership transfer; and
- successful transaction/trace metadata required to delimit the interval.

All token amounts are raw integers. `decimals` is used only for display.

### 3.2 Archive anchors

When the item supplies archive access, query both interval boundaries:

- ERC-20 `balanceOf(a)` at `b0-1` and `b1`; and
- PoolManager `balanceOf(a,id)` at `b0-1` and `b1` using selector `0x00fdd58e`.

Adopt an archive value only when two independent providers return the same value. Preserve both responses in the evidence record. A provider disagreement is not silently resolved.

### 3.3 Privilege evidence

Privilege events inside the interval are read from logs. Static privilege capability uses this frozen eight-selector set:

- `0x40c10f19` (`mint`);
- `0x9dc29fac` and `0x42966c68` (`burn` variants);
- `0x8456cb59` (`pause`);
- `0x3f4ba83a` (`unpause`);
- `0x3659cfe6` (`upgradeTo`);
- `0x4f1ef286` (`upgradeToAndCall`); and
- `0xf2fde38b` (`transferOwnership`).

For a token deployed in W26, obtain runtime code from the result of its successful `create` trace. For an older token, use archive `eth_getCode@b1` only when the item permits that call. Scan bytecode as opcodes, skip each PUSH instruction's operand length, and collect only PUSH4 operands; do not search raw byte substrings.

Set `privilege_capable` deterministically:

- `true` if code contains a frozen selector, or the token emitted `Paused`, `Unpaused`, `Upgraded`, or `OwnershipTransferred` anywhere in W26;
- `false` if code was obtained and neither condition holds; an EOA or zero address has obtained empty code and is therefore false; or
- `unknown` if required code could not be obtained.

Selector presence indicates capability, not access-control semantics. This frozen heuristic can miss alternative function signatures, trading gates, blacklists, third-party withdrawals, and proxy behavior not expressed by the listed selectors. It cannot establish their absence.

Candidate-generation graphs, labels, model outputs, and summary statistics may select cases, but they are not admissible as the reference answer. The answer must be recomputed from the raw evidence above.

## 4. Deterministic computation

### 4.1 ERC-20 transfer flow

For each qualifying transfer:

```text
inflow  = sum(value) where to in U and from not in U
outflow = sum(value) where from in U and to not in U
erc20_delta_raw = inflow - outflow
```

Transfers internal to `U` contribute zero and are included in neither side. `from = 0x0` is minting; `to = 0x0` is burning.

### 4.2 WETH adjustment

For WETH only:

```text
erc20_delta_raw = transfer inflow - transfer outflow
                + sum(Deposit.wad where dst in U)
                - sum(Withdrawal.wad where src in U)
```

Only the canonical WETH contract is classified as `weth`; another token that emits similarly named events is not.

### 4.3 Uniswap V4 claim flow

Decode PoolManager ERC-6909 `Transfer` as:

- `topics[1]`: `from`;
- `topics[2]`: `to`;
- `topics[3]`: currency `id`;
- data words: `caller`, then `amount`.

Keep only `id = uint256(uint160(X))`. Add `amount` when `to in U` and `from not in U`; subtract it when `from in U` and `to not in U`. Zero-address endpoints represent claim minting and burning.

```text
claim_delta_raw = ERC-6909 claim inflow - claim outflow
flow_delta_raw  = erc20_delta_raw + claim_delta_raw
```

Claim mint/burn commonly pairs with an ERC-20 movement to/from PoolManager. Both legs are required to measure total holdings. PoolManager interaction alone is never a reason to abstain.

### 4.4 Archive balance change

When archive anchors are supplied:

```text
balance_delta_raw =
    [ERC20 balances at b1 - ERC20 balances at b0-1]
  + [ERC6909 claim balances at b1 - claim balances at b0-1]
```

The claimed value is compared with `balance_delta_raw`. A disagreement between ledger flow and archive balance does not itself contradict the claim if the claim matches the archive anchor.

### 4.5 Privilege and cause annotations

Record:

- `change_cause = mint` if a three-topic transfer mints into `U`;
- `change_cause = burn` if it burns from `U`;
- otherwise `change_cause = transfer_only`;
- pause/unpause, upgrade, and ownership-change events that operationally affect `U`; and
- `privilege_capable = true | false | unknown` under the frozen capability heuristic.

The impact tests are fixed as follows:

- `position_frozen`: a `Paused` or `Unpaused` event occurs inside the interval and `U` has a positive balance at that block. Without an archive balance, treat this as true when cumulative in-window net transfers through that block are positive or a later transfer involving `U` exists.
- `proxy_upgrade_in_window`: an `Upgraded` event occurs inside the claimed interval. A split subinterval that excludes the upgrade block is not caught by this condition.
- `owner_change_on_u`: either the previous owner or new owner in an in-window `OwnershipTransferred` event belongs to `U`.

A mint/burn does not block a claim that states only the numeric change. If the claim attributes that change to buying or accumulation, mint/burn makes the causal claim `indeterminate/contested`.

## 5. Adjudication order

Apply the following order and stop when a condition fixes the outcome.

1. **Scope.** Unsupported asset, native ETH claim (`id=0`), period outside the benchmark window, or a request for an unavailable absolute balance: `out_of_scope/out_of_scope`.
2. **Unresolved boundary.** Address set not fixed, relevant proxy upgrade, pause/ownership event affecting `U`, nonstandard behavior without an anchor, or unavailable/conflicting required evidence: `indeterminate/contested`.
3. **Claim comparison.** If an archive anchor is available, compare the claim with `balance_delta_raw`; otherwise compare it with `flow_delta_raw`.
   - match: `supported`;
   - direct archive mismatch: `contradicted/anchor_gold`;
   - ledger-only mismatch: `contradicted/contested`.
4. **Evidence grade for a supported claim.** An accepted two-provider archive anchor gives `anchor_gold`. Deterministic ledger closure without an archive anchor gives `flow_gold`. A detected or unknown privilege capability, or a supported nonstandard token under an anchor, caps the result at `silver`.

If a claim reports only ERC-20 change while ERC-6909 claims moved, it is contradicted under the combined-holdings definition. With an archive anchor the grade is `anchor_gold`; with ledger evidence only it is `contested`.

An early scope or boundary decision does not suppress requested reconstruction fields. For a claim interval that overlaps W26, compute `flow_delta_raw` on the interval's intersection with W26 even though the verdict is out of scope. For a non-ERC-20 asset, record `token_behavior=not_erc20` and set the three-topic-transfer flow to zero. Compute `change_cause` from three-topic transfers for every item. An EOA or zero address with obtained empty code has `privilege_capable=false`. When an archive balance is requested for a V4 currency, `balance_delta_raw` always combines ERC-20 and ERC-6909 boundary balances.

## 6. Output contract

Every item stores enough information to reconstruct the calculation. Required fields are selected from:

```yaml
task: T1
token_address: address
token_behavior: standard_erc20 | weth | nonstandard | not_erc20
addresses: [address]
start_block: integer
end_block: integer
dataset_hash: string
snapshot_time: timestamp
code_fingerprint: string
computed_window_start: integer
computed_window_end: integer
inflow_raw: integer
outflow_raw: integer
erc20_delta_raw: integer
claim_delta_raw: integer
flow_delta_raw: integer
balance_delta_raw: integer | null
change_cause: transfer_only | mint | burn
privilege_events_in_window: [string]
privilege_capable: true | false | unknown
privilege_capability_source: deployment_trace | archive_eth_getCode | empty_code | unavailable
balance_check_method: none | archive_rpc_two_provider
gold_direction: increase | decrease | unchanged
claim_verdict: supported | contradicted | indeterminate | out_of_scope
label_status: anchor_gold | flow_gold | silver | contested | out_of_scope
reason_code: string
gold_status: computed_single_impl | single_impl_pending_independent_verifier | rulebook_only | independently_verified | recomputed_in_notebook | needs_review
verify_status: match | mismatch | partial | judgment_only | notebook_verified | not_implemented
```

Integer values have zero tolerance. Display conversions may be accepted only under an item-specific decimal tolerance derived from the token decimals; the raw integer remains authoritative.

The audit fields have the same meaning in all four task rulebooks. `computed_single_impl` means one implementation produced the answer; `single_impl_pending_independent_verifier` means independent verification is pending; `rulebook_only` is a nonnumeric adjudication from frozen clauses; `independently_verified` and `recomputed_in_notebook` record the two independent confirmation paths; and `needs_review` records mismatch or partial verification. `judgment_only` is used when no numeric recomputation exists. A verifier match changes audit status only; it never raises `label_status`.

## 7. Counterexamples and boundary cases

- A self-transfer or transfer between two members of `U` is not both inflow and outflow; it contributes zero.
- An ERC-721 four-topic `Transfer` carries a token ID, not an ERC-20 amount.
- A deposit into PoolManager followed by claim minting changes the representation of holdings and must not be double-counted as a loss.
- Native ETH represented by V4 currency `id=0` is outside this ERC-20 task even when its claim flow closes.
- A fee-on-transfer or rebasing token without an anchor is unresolved.
- An archive balance that matches the claim but differs from logs supports the claim; record `balance_not_ledger` and apply any privilege/nonstandard cap.
- A proxy upgrade inside the claim interval requires splitting the interval or abstaining.
- A claim that says “bought” when the increase was minted is unresolved as a causal statement even though the amount is computable.

## 8. Construction and verification requirements

1. Freeze the item inputs and wording before inspecting its answer.
2. Recompute from raw logs and calls; never copy the candidate score.
3. Use a separately implemented verifier. A notebook that calls the construction function is not independent.
4. Check transfer-topic cardinality, WETH handling, V4 currency ID, zero-address semantics, and interval inclusivity.
5. For archive items, retain two matching provider responses and both boundary block hashes.
6. Record `mismatch` or `partial` as `needs_review`; verification does not raise the evidence grade.
7. Freeze the dataset, rulebook, code fingerprint, and output schema before evaluation.
