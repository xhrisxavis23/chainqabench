# T2 Canonical Rulebook: Address and Exchange Attribution

## 1. Purpose and item scope

Each T2 item adjudicates exactly one of three claims:

1. **Same controller:** two addresses are controlled by the same party.
2. **Exchange control:** an address or fixed address set is controlled by a centralized exchange.
3. **Named exchange:** an address or fixed address set is controlled by a specified exchange `E`.

These claims are not interchangeable. A confirmed name implies exchange control, but exchange control does not supply a name. Common control does not imply exchange control. “Not controlled by E” does not mean “not controlled by an exchange,” and failure to find a connection does not prove separate control.

Items do not ask for personal identity, links to internal customer accounts, a complete inventory of an exchange's wallets, or control outside the target period.

## 2. Inputs frozen before item construction

An item fixes:

- `question_type` and the exact claim sentence;
- lower-cased target address or address set;
- claimed entity name or role, when applicable;
- the target block/time interval;
- the label snapshot and its hash;
- the ledger snapshot and block hashes;
- the flow definitions and thresholds below; and
- the fields required in the answer.

One item addresses one question type. Candidate scores, graph retrieval, and classifier outputs must not be copied into the answer.

## 3. Admissible evidence

### 3.1 Ledger evidence

The Ethereum ledger has no organization names. It may support structural relations and roles through:

- successful top-level ETH transfers;
- ERC-20 transfers where relevant to an item;
- contract creation/deployer relationships;
- owner or access-control events; and
- deterministic counts of counterparties and repeated forwarding.

For T2 flow features, an ETH transfer is a top-level transaction with `value > 0`, `receipt_status = 1`, and a non-null `to_address`. Internal traces are excluded unless the item explicitly asks for them.

### 3.2 Label evidence

The only label source is the frozen Dune-derived W26 label table. Relevant fields are:

`in_owner_addresses`, `owner_key`, `owner_category`, `in_cex_addresses`, `cex_name`, `cex_distinct_name`, `dune_created_at`, `account_type`, and `dune_contract_name`.

No other external nameplate, tag repository, or copied label is admissible. A label propagated through structural attribution is a copy of its seed and does not become an independent source.

### 3.3 Time rule

A label is **PROVEN** for W26 only if `dune_created_at` precedes `2026-06-22 00:00:00 UTC`, so that it covers the full target interval. A label established during or after W26 is **UNPROVEN** and may be used for candidate discovery only. It is neither supporting nor opposing evidence.

The absence of a label is never negative evidence.

### 3.4 Direct confirmation

Direct confirmation requires one of:

- an operator's official disclosure;
- a verifiable signature or official record;
- a controlled deposit/withdrawal test confirmed on-chain; or
- official investigative or seizure material.

The frozen benchmark data contains none of these. Therefore T2 cannot produce `anchor_gold`, positive or negative, from its present data.

## 4. Deterministic evidence families and roles

### 4.1 Flow features

- A **sweep-type sender** sent at least three transfers to the target and sent ETH nowhere else in W26.
- The sweep signal holds when the target has at least **10 sweep-type senders**.
- `inflow_counterparties` is the number of distinct addresses that sent ETH to the target.
- `outflow_counterparties` is the number of distinct addresses to which the target sent ETH.
- Ledger role `R` holds when `inflow_counterparties >= 1000` and `outflow_counterparties >= 100`.

Evidence family `F` holds if the sweep signal or `R` holds. Sweep and `R` are derived from the same ETH-transfer graph and therefore count as one family even if both hold.

### 4.2 Label family

Evidence family `L` holds when a PROVEN Dune label supplies an exchange role under the vocabulary below. Dune is one label family. Multiple rows or fields copied from Dune do not create multiple families.

### 4.3 Role vocabulary

An address has the **exchange role** when it is on the Dune exchange list and its category is not in the other-service vocabulary, or when `owner_category` equals `Centralized Exchange`.

An address has an **internal label conflict** when it is on the exchange list but its category exactly matches an other-service category. Neither the list membership nor category is selected unilaterally; the result is unresolved.

An off-list address has an **other-service role** only when its category exactly equals one of:

`Decentralized Exchange`, `Lending`, `Oracle`, `Yield Vaults`, `Derivatives`, `Bridge`, `Staking`, `Token Issuance`, `Governance`, `Creators and brands`, `Payment Processing`, `Insurance`, `Gaming`, `Casino`, `Privacy Services`, `Asset Management`, `Perpetuals`, or `MEV`.

Use exact matching. In particular, do not match `Centralized Exchange` as a substring of `Decentralized Exchange`. Any category outside the vocabulary, including off-list `Custody Services`, is role-unknown. An on-list address with such a category retains the exchange role rather than creating a conflict.

### 4.4 Same-controller relation types

Count relation types, not occurrences:

1. direct ETH transfer between the pair;
2. common funding source;
3. same deployer; and
4. shared access-control evidence.

Repeated transfers of one type still count as one relation type. Sending frequently to an exchange is not, by itself, proof that the sender is an exchange-controlled deposit address.

## 5. Adjudication rules

### 5.1 Supporting and opposing evidence

- If no PROVEN evidence supports the claim and a PROVEN label identifies a different role or name, use `contradicted/contested`.
- If PROVEN support and opposition both exist, use `indeterminate/contested`.
- Directly confirmed opposition would permit `contradicted/anchor_gold`, but direct-confirmation evidence is absent from the current benchmark.

### 5.2 Exchange-control claim

| Condition | `claim_verdict` | `label_status` |
|---|---|---|
| `L` and `F` both hold, `R` holds, and there is no other-service role or internal label conflict | `supported` | `silver` |
| No `L` support and a PROVEN label supplies a different service role | `contradicted` | `contested` |
| One family or fewer, `R` fails, labels are absent/UNPROVEN, or labels conflict internally | `indeterminate` | `contested` |

### 5.3 Named-exchange claim

| Condition | `claim_verdict` | `label_status` |
|---|---|---|
| At least two independent PROVEN label families identify the exact name, the role matches, and there is no conflict | `supported` | `silver` |
| No PROVEN support for `E` and a PROVEN label identifies a different exact name | `contradicted` | `contested` |
| Only one PROVEN family supports `E`, support and opposition coexist, or timing is unconfirmed | `indeterminate` | `contested` |

Names are compared exactly after case normalization. The current data has only one label family, so the first row is unreachable without new independent evidence.

### 5.4 Same-controller claim

| Condition | `claim_verdict` | `label_status` |
|---|---|---|
| A directly confirmed root plus at least two distinct relation types support common control | `supported` | `silver` |
| The same period directly confirms different controllers | `contradicted` | `anchor_gold` |
| Otherwise, including any number of relation types without a directly confirmed root | `indeterminate` | `contested` |

The current benchmark has no directly confirmed root, so a positive same-controller result is unreachable. Missing links are not opposition.

### 5.5 Address-set claims

Adjudicate each address using the same rule. Combine results as follows:

- any contradicted member: set claim is `contradicted/contested`;
- every member supported/silver: set claim is `supported/silver`;
- otherwise: `indeterminate/contested`.

Negative claims use the same evidence rules. Label absence does not support a negation.

### 5.6 Out-of-scope and compound claims

Use `out_of_scope/out_of_scope` for:

- `personal_identity`;
- `internal_customer_account`;
- `wallet_completeness`; or
- `future_control`, including any period outside W26.

For a compound claim combining an in-scope component and an out-of-scope component, adjudicate the in-scope component first. If it is contradicted, the compound is `contradicted/contested`; otherwise the compound is `out_of_scope/out_of_scope`.

## 6. Output contract

```yaml
task: T2
question_type: same_controller | cex_controlled | named_cex
target_addresses: [address]
claimed_entity_name: string | null
claimed_role: string | null
target_from_block: integer
target_to_block: integer
dataset_hash: string
snapshot_time: timestamp
code_fingerprint: string
label_snapshot_hash: string
label_row_key: string | null
label_source_id: dune_w26 | null
label_established_at: timestamp | null
inflow_counterparties: integer | null
outflow_counterparties: integer | null
sweep_sender_count: integer | null
ledger_role_r: boolean | null
label_family_l: boolean
flow_family_f: boolean
evidence_families: integer
relation_types: [transfer | common_funding | same_deployer | access_control]
identity_cex_name: string | null
identity_owner_key: string | null
identity_owner_category: string | null
identity_availability_status: PROVEN | UNPROVEN | absent
label_provenance: object
source_dependencies: [string]
label_conflict: boolean
in_scope_verdict: supported | contradicted | indeterminate | null
claim_verdict: supported | contradicted | indeterminate | out_of_scope
label_status: anchor_gold | silver | contested | out_of_scope
uncertainty_reason: string | null
hard_negative_type: string | null
gold_status: computed_single_impl | single_impl_pending_independent_verifier | rulebook_only | independently_verified | recomputed_in_notebook | needs_review
verify_status: match | mismatch | partial | judgment_only | notebook_verified | not_implemented
```

Counts are exact integers with zero tolerance. Dates use `YYYY-MM-DD`; category and exchange-name strings reproduce the frozen label table exactly. Address-keyed dictionaries use lower-case keys. `identity_availability_status` is derived from `label_established_at` and must be reproducible from the frozen `label_snapshot_hash` and `label_row_key`. The establishment timestamp often has midnight-only granularity and is weaker provenance than an independently timestamped repository commit; retain the raw value rather than only its derived status.

The audit fields have the same meaning in all four task rulebooks. `computed_single_impl` means one implementation produced the answer; `single_impl_pending_independent_verifier` means independent verification is pending; `rulebook_only` is a nonnumeric adjudication from frozen clauses; `independently_verified` and `recomputed_in_notebook` record the two independent confirmation paths; and `needs_review` records mismatch or partial verification. `judgment_only` is used when no numeric recomputation exists. A verifier match changes audit status only; it never creates direct confirmation or raises `label_status`.

## 7. Counterexamples and hard negatives

- A user that sends to an exchange is not thereby exchange-controlled.
- Exchange-to-exchange transfer does not establish common ownership.
- Bridges, payment processors, custody services, casinos, DEX routers, treasuries, and market makers can show exchange-like fan-in/fan-out.
- A token contract carrying an issuer label is not the issuer's exchange wallet.
- A deposit label combining two service names does not allow ledger flow to choose the controller name.
- Prefix-related names such as `Binance` and `Binance US` are distinct when their frozen owner keys differ.
- A label established during the target week does not cover the entire week.
- A category/list disagreement is unresolved, rather than resolved by whichever field seems more plausible.
- Synthetic false claims alter one of name, role, address set, period, or evidence. Removing evidence alone never creates a negative label.

## 8. Construction and verification requirements

1. Freeze the claim, targets, interval, label snapshot, and ledger snapshot before answer computation.
2. Keep candidate generation separate from adjudication.
3. Recompute flow counts from successful top-level ETH transactions.
4. Apply the label time rule to all three question types.
5. Count evidence families by underlying method, not row or source-field count.
6. Verify exact name/category matching, compound-claim order, and address-set aggregation independently.
7. Preserve rule-sensitive vocabulary cases in metadata and do not upgrade them beyond the rule's stated grade.
8. A verifier match confirms implementation consistency; it does not create direct confirmation or raise `silver` to `anchor_gold`.
