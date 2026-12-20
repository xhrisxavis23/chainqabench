# ChainQABench

**A Benchmark for Evidence-Grounded Question Answering over Blockchain Data** · ICLR 2027

[Project page](https://xhrisxavis23.github.io/chainqabench/) · [Paper (PDF)](https://xhrisxavis23.github.io/chainqabench/ChainQABench.pdf) · [Release v1.1.6](https://github.com/xhrisxavis23/chainqabench/releases/tag/v1.1.6) · [Citation](#citation)

## Overview

ChainQABench tests whether language models can reconstruct on-chain activity and recognize when the evidence is insufficient to support a claim.

This repository provides the [ChainQABench QA set](benchmark/), the [evidence hierarchy with provenance links](evidence-hierarchy/), and the [independent verifier](verifier/). The underlying blockchain records and external attribution data must be obtained separately.

## Benchmark

The **160 expert-curated questions** cover Ethereum mainnet blocks 25,369,414–25,419,597 from June 22 through June 28, 2026 (UTC). Each task has 40 questions. Across the four tasks, 58 questions ask for computed values and 102 ask whether the available evidence supports a claim. The reference answers contain **943 required fields**.

| Task and rulebook | What the model must do | Required fields | Worked example |
|---|---|---:|---|
| [T1 · Asset flows](benchmark/rulebook/T1_rulebook.md) | Reconstruct transfers and distinguish incoming, outgoing and net amounts. | 231 | [T1-01](https://xhrisxavis23.github.io/chainqabench/#T1-01) |
| [T2 · Exchange attribution](benchmark/rulebook/T2_rulebook.md) | Combine transaction patterns with dated labels to assess exchange control. | 185 | [T2-02](https://xhrisxavis23.github.io/chainqabench/#T2-02) |
| [T3 · MEV-related interactions](benchmark/rulebook/T3_rulebook.md) | Check swap order, amounts and senders to test a proposed interaction. | 262 | [T3-06](https://xhrisxavis23.github.io/chainqabench/#T3-06) |
| [T4 · AMM wash-trading patterns](benchmark/rulebook/T4_rulebook.md) | Determine whether a swap sequence meets the pattern criteria. These criteria alone cannot establish intent. | 265 | [T4-02](https://xhrisxavis23.github.io/chainqabench/#T4-02) |

### Benchmark files

| File | Contents |
|---|---|
| [Questions (JSONL)](benchmark/questions.jsonl) | English questions, required fields, task, type, difficulty, rulebook version selector and execution path |
| [Rulebooks](benchmark/rulebook/) and [system prompts](benchmark/prompts/) | Permitted evidence, calculations and decision criteria for each task |
| [Answer key](benchmark/ChainQABench_160_answer_key.csv) | Typed reference answers, matching rules, tolerances and weights |
| [Item records](benchmark/ChainQABench_160_item.csv) | Answers, evidence summaries, calculation notes and metadata |

Use `qid` to match questions to their references. Both CSV files contain answers and should stay out of model inputs.

## Evidence hierarchy

The [layer builders](evidence-hierarchy/) organize Ethereum records into three levels of evidence. A fourth layer provides attribution context when the task permits it.

| Layer | What it represents |
|---|---|
| L1 · Raw records | Transactions, logs, traces and state responses |
| L2 · Protocol actions | Decoded transfers, swaps and calls linked to the underlying records |
| L3 · Analytical units | Related actions grouped under explicit boundaries, such as a swap pair or a trading cycle |
| L4 · Attribution context | Dated labels and structural relationships linking addresses to entities |

The [T3-06 example](evidence-hierarchy/README.md#trace-a-real-example) follows a swap pair back to its transaction logs and checks when the pool label was available. It includes the records needed to inspect this example offline.

[Download the precomputed units and provenance links (562 MiB)](https://github.com/xhrisxavis23/chainqabench/releases/download/v1.0.0/chainqabench-provenance.zip) · [SHA256SUMS](https://github.com/xhrisxavis23/chainqabench/releases/download/v1.0.0/SHA256SUMS)

The [v1.0.0 data archive](https://github.com/xhrisxavis23/chainqabench/releases/tag/v1.0.0) contains **9,667,793 analytical units** and **22,011,679 membership links** across six unit types. See how to [query the links](evidence-hierarchy/README.md#query-the-release) or [build the hierarchy from snapshot inputs](evidence-hierarchy/README.md#rebuild-from-snapshot-inputs).

## Independent verifier

The [independent verifier](verifier/) checks the benchmark’s reference answers. Its four task modules cover all 160 questions. Each module uses source records and the task rulebook to recompute quantities and verdicts for comparison with the published references.

The [offline check](verifier/README.md#check-the-installation) confirms that each question has a reference and a verification function. Recomputing the references requires [snapshot inputs and archive access](verifier/README.md#inputs).

## Paper results

The [model comparison](https://xhrisxavis23.github.io/chainqabench/#results) reproduces [Table 6](https://xhrisxavis23.github.io/chainqabench/ChainQABench.pdf#page=8). Eleven models were evaluated under four conditions. The highest question accuracy was 53.1%. From Raw to +Actions, question accuracy increased for eight models, stayed the same for two and decreased for Gemma4-12B. The mean change was +2.10 percentage points (95% paired bootstrap interval +0.40 to +3.98).

| Condition | Evidence available to the model |
|---|---|
| Raw | Raw records and any permitted attribution context |
| +Actions | Raw evidence plus decoded transfers, swaps and other protocol actions |
| +Units | The preceding evidence plus grouped analytical units |
| +Retrieval | Retrieved evidence for 110 in-context questions. For all 11 models, +Units and +Retrieval share the same responses for the 50 SQL questions. |

See the benchmark guide for [running the four evidence conditions](benchmark/README.md#run-the-four-evidence-conditions) and [scoring model predictions](benchmark/README.md#score-predictions).

## Citation

```bibtex
@inproceedings{kim2027chainqabench,
  title = {{ChainQABench}: A Benchmark for Evidence-Grounded Question Answering over Blockchain Data},
  author = {Kim, Seungbin and Jung, Seunghyeon and Kang, Byungsoo and Park, Seongchan and Kim, Gaeun and Jeon, Hyunho and Kim, Daehyun and Lee, Woojin and Jang, Huisu},
  booktitle = {International Conference on Learning Representations},
  year = {2027},
  url = {https://xhrisxavis23.github.io/chainqabench/}
}
```
