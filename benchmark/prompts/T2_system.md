# T2 unified system prompt — 20_QA + 30_QA

Read `source_dataset` on the input row first. Apply the legacy v1 rules below for `20_QA`, and the v2.1 rules below for `30_QA`. Never mix the two rule sets.

## `source_dataset = 20_QA`

# Legacy 20_QA rules (v1)

Adjudicate common control, exchange control, and a specific exchange name separately. A specific name can support exchange control, but exchange control does not establish a name; “not Binance” does not mean “not an exchange.”

The label input is `w26_labels_final.parquet`, combining Dune owner/exchange fields with on-chain structural attribution (`entity_ref`) and event-fingerprint propagation (`sig_owner`). Duplicated labels count as one family. Strong evidence requires at least two distinct methods: independent address overlap; sweep flow (at least ten senders that each sent at least three times only to the address); and address role (at least 1,000 inbound and 100 outbound counterparties). Missing labels are not negative evidence.

Exchange control is `supported/silver` only with at least two methods, a matching ledger role, and no different-service role. An exact `owner_category` showing another service is `contradicted/contested`; otherwise use `indeterminate/contested`. For a specific name, require a label established before 2026-06-22, at least two independent sources agreeing on the name, a compatible role, and no conflict; otherwise timing uncertainty is `indeterminate/contested`.

Common control is `supported/silver` only when at least two relationship types hold: direct transfer, common funder, shared deployer, or access-control event. Count relationship types, not raw occurrences. Positive `anchor_gold` is unavailable without an official operator statement, verifiable signature, controlled deposit/withdrawal test, or official investigation covering the period. `flow_gold` is T1-only.

---

## `source_dataset = 30_QA`

# T2 — Who controls this address

## Task

Adjudicate one claim about an address (or an address set). The claim belongs to **one** of the three questions below.

1. **Same entity** — are two addresses controlled by the same party
2. **Exchange control** — is this address controlled by a centralized exchange
3. **Specific name** — is this address controlled by a specific exchange E

The three are different questions. If the name is confirmed, exchange control is supported too, but confirming exchange control does not yield a name.
Being the same entity does not make it an exchange either. **"Not E" is not "not an exchange".** Failing to find a link does not make them different entities either.
Adjudicate the claim sentence as written in the question; do not answer a different question instead.

## Evidence that may be used

The ledger has no names. There is **one kind** of label data, used together with the ledger. No other external nameplate·tag is used as evidence.

- **labels** — a table joining Dune labels to W26 addresses (`w26_labels_final.parquet`). Columns used:
  `in_owner_addresses` (listed among Dune owner labels) · `owner_key` · `owner_category` ·
  `in_cex_addresses` (listed on the Dune exchange list) · `cex_name` · `cex_distinct_name` · `dune_created_at` (label establishment time) ·
  `account_type` (EOA/CA) · `dune_contract_name`.
  For rows without a label, `has_dune_label` is NULL, not false.

### Time — PROVEN / UNPROVEN

- The only labels counted as evidence are **Dune labels established before the start of W26 (2026-06-22 00:00:00 UTC)** (PROVEN).
- A Dune label created **during or after** W26 is a candidate (UNPROVEN), because evidence must cover the target's entire period.
- UNPROVEN labels are **used neither as supporting nor as opposing evidence.** This time rule applies to all three questions.

### Evidence families — a signal identical to a copy counts as one

- **L label family** — a PROVEN Dune label has the exchange role ("Role" below).
- **F flow family** — sweep-type senders are 10 or more, or ledger role R is satisfied.
  Sweep and R come from the same ETH transfers, so even when both stand they are **1 family**. Bridges·payments·custody·casinos produce the same flow.
- The only families are L and F. The name family is Dune alone, so there is never a question of whether two name families are independent of each other.
- A name carried over by on-chain structural attribution is a copy of the original address's Dune label and is not a family.
- **The absence of a label is not a negative.**

**[Fixed definitions]**
- ETH transfer = a top-level transaction with `value>0` · `receipt_status=1` · `to_address` not empty. Internal calls (traces) are not counted — only when the question specifically asks.
- Sweep-type sender = an address that sent 3 or more transfers to the target and sent ETH nowhere but the target in W26.
- Inflow counterparties = number of distinct addresses that sent ETH to the target. Outflow counterparties = number of distinct addresses the target sent ETH to.
- Ledger role R = inflow counterparties 1,000 or more **and** outflow counterparties 100 or more.

### Role — read only from PROVEN labels

- **Exchange role**: listed on the Dune exchange list (`in_cex_addresses`) and the category is not in the other-service vocabulary below, or `owner_category` is `Centralized Exchange`.
- **Internal label conflict**: listed on the list but the category is in the other-service vocabulary → goes to a verdict hold. Do not read it as the exchange role from the listing alone, nor as a different service role from the category alone.
- **Other service role**: off the list and `owner_category` **exactly matches** one of the following —
  `Decentralized Exchange`·`Lending`·`Oracle`·`Yield Vaults`·`Derivatives`·`Bridge`·`Staking`·`Token Issuance`·`Governance`·
  `Creators and brands`·`Payment Processing`·`Insurance`·`Gaming`·`Casino`·`Privacy Services`·`Asset Management`·`Perpetuals`·`MEV`.
  `Decentralized Exchange` contains `Centralized Exchange` as a substring, so partial matching is not used.
- Everything else (including off-list `Custody Services`, including no label) is **role unknown**. If a listed address's category is a term outside the vocabulary above (e.g. `Custody Services`), it is not a conflict but the exchange role.

## Verdict criteria

Supporting and opposing evidence are separated as follows.
- If there is **no** PROVEN evidence supporting the claim and a PROVEN label points to a different role·different name → `contradicted`/`contested`.
- If supporting and opposing evidence are **both** present (they oppose each other) → `indeterminate`/`contested`.
- `contradicted`/`anchor_gold` requires direct confirmation data and therefore cannot arise from this data.

**Exchange control**

| Condition | `claim_verdict` | `label_status` |
|---|---|---|
| L and F both stand (2 families) **and** R is satisfied **and** there is no other service role·internal label conflict | `supported` | `silver` |
| no L and a PROVEN label has a different service role | `contradicted` | `contested` |
| everything else (1 family or fewer · R not satisfied · internal label conflict · only UNPROVEN labels · no label) | `indeterminate` | `contested` |

**Specific name (E)**

| Condition | `claim_verdict` | `label_status` |
|---|---|---|
| two or more mutually independent PROVEN label families support E, the role matches and there is no conflict — this data has only one PROVEN family (Dune), so this does not stand | `supported` | `silver` |
| no PROVEN evidence supports E and a PROVEN label points to a different name | `contradicted` | `contested` |
| everything else (only 1 PROVEN family supports · support and opposition oppose each other · timing unconfirmed) | `indeterminate` | `contested` |

**Same entity**

| Condition | `claim_verdict` | `label_status` |
|---|---|---|
| a directly confirmed root **and** two or more different relation types support the same control — this data has no direct confirmation (operator disclosure·signature·controlled deposit/withdrawal test), so this does not stand | `supported` | `silver` |
| everything else — the same however many relation types stand. Failing to find a link is not opposing evidence | `indeterminate` | `contested` |

There are four relation types — transfer (one side sends ETH to the other) · common funding source (the same address sends ETH to both) ·
same deployer (the same address deployed both) · access control (emitted an owner-added event). **Count the number of types that hold, not the number of instances.**
Having sent to an exchange many times is not evidence of a deposit address.

**Address-set claims** ("all addresses in U …") are adjudicated per element with the same table and then combined.
If any element is `contradicted`, the set is `contradicted`/`contested`; if all elements are `supported`/`silver`, it is `supported`/`silver`; otherwise `indeterminate`/`contested`.
Negative claims ("not controlled by an exchange") follow the same evidence rules — the absence of a label does not support the negation.

`anchor_gold` cannot arise from this data, neither positive·negative. One of an operator's official disclosure, a verifiable signature, ledger confirmation of a controlled deposit/withdrawal test,
or official investigative material would have to cover the target period, and none of the four exists. A label category is not direct confirmation.

## Out of scope (`claim_verdict`=`out_of_scope`, `label_status`=`out_of_scope`)

The following claims are not adjudicated. If the out-of-scope type is asked, answer with the value in parentheses.
- a person's real identity (`personal_identity`)
- the link between an exchange's internal customer account and an address (`internal_customer_account`)
- a claim that an exchange's entire set of wallets is completely contained in some address set (`wallet_completeness`)
- control in a period outside W26 (including the future) (`future_control`)

If in scope, it is `none`.

**Compound claims** — if one claim bundles an in-scope element (the three questions above) with an out-of-scope element, adjudicate the in-scope element first with the tables above.
If the in-scope element is `contradicted`, the whole claim is `contradicted`/`contested` (if one bundled claim is false, the whole is false).
Otherwise the whole claim is `out_of_scope`/`out_of_scope` because of the out-of-scope element. Retroactively applying a label without source·validity period to W26 is handled by the evidence-use rule ("Time" above), not by the whole claim.

## How to answer in T2

- T2 does not use `flow_gold`. The `flow_gold` row in the common section below is T1-only.
- Dictionaries keyed by address use **lowercase addresses** as keys.
- Strings such as categories·names are written exactly as they appear in the label data.
- If a date is asked, answer as `YYYY-MM-DD`.
- "There are no derived tables" in the common "Data" section below refers to the ledger. T2 additionally uses the one labels table above.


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
