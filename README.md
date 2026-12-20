# ChainQABench

**A Benchmark for Evidence-Grounded Question Answering over Blockchain Data** · ICLR 2027

[Project page](https://xhrisxavis23.github.io/chainqabench/) · [Paper (PDF)](https://xhrisxavis23.github.io/chainqabench/ChainQABench.pdf) · [Questions (JSONL)](benchmark/questions.jsonl) · [Scoring](#score-predictions) · [Independent verifier](verifier/) · [Evidence hierarchy](#evidence-hierarchy) · [Release v1.1.5](https://github.com/xhrisxavis23/chainqabench/releases/tag/v1.1.5) · [Citation](#citation)

Can a language model reconstruct token flows from Ethereum logs, connect several swaps, and tell when the evidence is insufficient to support a claim? ChainQABench tests these skills on **160 expert-curated questions** with **943 required answer fields**. The questions cover Ethereum mainnet blocks 25,369,414–25,419,597 from June 22 through June 28, 2026 (UTC).

## Choose a task

Each task has 40 questions. The 58 computational questions ask for derived values. The 102 adjudicative questions ask whether a claim follows from the evidence allowed by the task rulebook.

| Task and rulebook | What the model must do | Required fields | Worked example |
|---|---|---:|---|
| [T1 · Asset flows](benchmark/rulebook/T1_rulebook.md) | Reconstruct transfers and distinguish incoming, outgoing and net amounts. | 231 | [T1-01](https://xhrisxavis23.github.io/chainqabench/#T1-01) |
| [T2 · Exchange attribution](benchmark/rulebook/T2_rulebook.md) | Combine transaction patterns with dated labels to assess exchange control. | 185 | [T2-02](https://xhrisxavis23.github.io/chainqabench/#T2-02) |
| [T3 · MEV-related interactions](benchmark/rulebook/T3_rulebook.md) | Check swap order, amounts and senders to test a proposed interaction. | 262 | [T3-06](https://xhrisxavis23.github.io/chainqabench/#T3-06) |
| [T4 · AMM wash-trading patterns](benchmark/rulebook/T4_rulebook.md) | Determine whether a swap sequence meets the pattern criteria. These criteria alone cannot establish intent. | 265 | [T4-02](https://xhrisxavis23.github.io/chainqabench/#T4-02) |

## Get the data

| File | How to use it |
|---|---|
| [questions.jsonl](benchmark/questions.jsonl) | Start here for inference. Each line contains a question ID (`qid`), task, type, difficulty, rulebook selector (`source_dataset`), execution path (`execution_path`), prompt path, instruction and required field names. |
| [System prompts](benchmark/prompts/) and [rulebooks](benchmark/rulebook/) | Resolve `system_prompt_path` relative to `benchmark/`. Pair the prompt and question with the evidence allowed for the experiment. |
| [Answer key](benchmark/ChainQABench_160_answer_key.csv) | Use `answer_json` for typed references and `validation_json` for matching rules, tolerances and weights. |
| [Item records](benchmark/ChainQABench_160_item.csv) | Inspect answers, evidence summaries, calculation notes and metadata for error analysis. |
| [Analytical units and provenance links](https://github.com/xhrisxavis23/chainqabench/releases/tag/v1.0.0) | Download the precomputed Parquet tables separately to trace units to their supporting actions. |

Include `source_dataset` on the line immediately before the question. The [task prompt](benchmark/prompts/) uses `20_QA` for rulebook v1 and `30_QA` for v2.1. Keep the same value for that question across all four evidence conditions. See the [input example](benchmark/README.md#select-the-rulebook).

**Keep both CSV files out of model inputs.** They contain answers. Join files by `qid` during analysis. The question file alone does not supply the Ethereum records needed to answer the questions.

## Run the four evidence conditions

You can [score saved predictions](#score-predictions) with Python alone. To run new inference, supply the [snapshot inputs](evidence-hierarchy/README.md#rebuild-from-snapshot-inputs), model access and your own inference runner. This release includes the layer builders, task prompts and scorer. It does not include the original model runner, retrieval implementation or saved model responses.

1. **Check the data.** Use the [v1.1.5 source archive](https://github.com/xhrisxavis23/chainqabench/archive/refs/tags/v1.1.5.zip) or check out that tag. Run `python3 benchmark/check.py` from the repository root. It checks the rulebook and execution path for each question, along with the scorer examples.
2. **Prepare evidence.** Follow the [build instructions](evidence-hierarchy/README.md#rebuild-from-snapshot-inputs) to construct L1–L4 for the same block range. The provenance ZIP alone supplies only analytical units and their membership links.
3. **Assemble inputs.** Read `execution_path` from [questions.jsonl](benchmark/questions.jsonl). For `in-context` (110 questions), supply the evidence with the question. For `SQL` (50 questions), expose the condition's tables through a read-only query interface. Follow the [prompt and tool instructions](benchmark/README.md#assemble-the-model-inputs).
4. **Run each model.** Keep each question on its assigned path across [all four conditions](#paper-results). Run the 110 in-context questions four times each, once per condition. For the 50 SQL questions, run Raw, +Actions and +Retrieval, then reuse the +Retrieval responses for +Units. Each model completes 590 runs (110 × 4 + 50 × 3) for 640 scored entries. A run can involve multiple model calls.
5. **Score each condition separately.** Save one dictionary of predictions per model and condition, keyed by `qid`. Follow the [four-file scoring example](benchmark/README.md#score-all-four-conditions) to compare 160 questions and 943 fields per file.

## Score predictions

Use v1.1.5 to score predictions under the camera-ready rules. The v1.0.0 source archive uses earlier scoring rules. The questions and reference answers are unchanged.

Use Python 3.10 or later. The [scorer](benchmark/score.py) uses only the standard library. These commands run without downloading the Ethereum snapshot or the release archive.

```bash
git clone --branch v1.1.5 https://github.com/xhrisxavis23/chainqabench.git
cd chainqabench
python3 benchmark/check.py
python3 benchmark/score.py benchmark/example_submission.json -o report.json
```

The consistency check tests a perfect submission, one answered question and an empty submission. The expected question counts are `160/160`, `1/160` and `0/160`. The [example submission](benchmark/example_submission.json) intentionally answers only T1-01, so its score is **1/160 questions and 3/943 fields**.

For your own run, save a JSON object keyed by `qid`. Use the exact field names listed in `answer_fields` and supply plain values.

```json
{
  "T1-01": {
    "inflow_raw": 91095567,
    "outflow_raw": 70274909357,
    "flow_delta_raw": -70183813790
  }
}
```

```bash
python3 benchmark/score.py predictions.json -o report.json
```

Read `summary.item_accuracy` for the proportion of questions with **every required field correct** and `summary.field_accuracy` for the proportion of correct fields across all 943 fields. Boolean fields require JSON `true` or `false`, including inside arrays and objects. Quoted strings such as `"false"` and numbers such as `0` and `1` receive no credit for Boolean fields. Missing fields and JSON `null` values receive no credit. A `null` element in an array or a `null` value in an object makes the entire required field incorrect. Inspect `report` for individual comparisons and `unknown_items` for unrecognized IDs. The report contains reference answers.

## Evidence hierarchy

The hierarchy connects raw Ethereum records (L1) to decoded protocol actions (L2) and analytical units (L3). Dated attribution context (L4) supports questions about entities when the rulebook permits it.

### Trace a swap pair

From the repository root, run the [worked example](evidence-hierarchy/example/T3-06.json) in a Python environment with the following dependencies.

```bash
python3 -m pip install -r evidence-hierarchy/requirements.txt
python3 evidence-hierarchy/example/trace.py
```

In block 25,376,136, pair `2814146` links the outer swaps at log indices 10 and 19. The middle swap is at log 15. The script traces these records and checks the pool label. The [T3 rulebook](benchmark/rulebook/T3_rulebook.md) describes the additional checks for a sandwich verdict.

### Download precomputed units

[Release v1.0.0](https://github.com/xhrisxavis23/chainqabench/releases/tag/v1.0.0) contains **9,667,793 analytical units** and **22,011,679 membership links** across six unit types. Download the [ZIP (562 MiB)](https://github.com/xhrisxavis23/chainqabench/releases/download/v1.0.0/chainqabench-provenance.zip) and [SHA256SUMS](https://github.com/xhrisxavis23/chainqabench/releases/download/v1.0.0/SHA256SUMS) into the same directory. On Linux, run the following commands there.

```bash
sha256sum -c SHA256SUMS
unzip chainqabench-provenance.zip
```

The [DuckDB example](evidence-hierarchy/README.md#query-the-release) joins unit IDs to source coordinates. To rebuild the layers, see the [required inputs and build instructions](evidence-hierarchy/README.md#rebuild-from-snapshot-inputs).

**Release scope.** The repository includes the scorer, L1–L4 builders and independent verifier. The full raw snapshot, external attribution tables and complete materialized graph remain separate.

## Verify reference answers

The [independent verifier](verifier/) recomputes quantities and verdicts from source records under each task’s rulebook. The [scorer](benchmark/score.py) compares model predictions with the published answers.

From the repository root, check that the verifier has a task function and a reference for each of the 160 items.

```bash
python3 -m pip install -r verifier/requirements.txt
python3 verifier/verify.py --check
```

This offline check tests the installation and item mapping. Recomputing the references requires [snapshot inputs and archive access](verifier/README.md#inputs).

## Paper results

The [model comparison](https://xhrisxavis23.github.io/chainqabench/#results) reproduces [Table 6](https://xhrisxavis23.github.io/chainqabench/ChainQABench.pdf#page=8). Eleven models were evaluated under four conditions. The highest question accuracy was 53.1%. From Raw to +Actions, question accuracy increased for eight models, stayed the same for two and decreased for Gemma4-12B. The mean change was +2.10 percentage points (95% paired bootstrap interval +0.40 to +3.98).

| Condition | Evidence available to the model |
|---|---|
| Raw | Raw records and any permitted attribution context |
| +Actions | Raw evidence plus decoded transfers, swaps and other protocol actions |
| +Units | The preceding evidence plus grouped analytical units |
| +Retrieval | Retrieved evidence for 110 in-context questions. For all 11 models, +Units and +Retrieval share the same responses for the 50 SQL questions. |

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
