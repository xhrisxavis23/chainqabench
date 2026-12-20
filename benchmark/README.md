# ChainQABench benchmark guide

[Questions](questions.jsonl) · [References](#references) · [Run the four evidence conditions](#run-the-four-evidence-conditions) · [Score predictions](#score-predictions)

Use [questions.jsonl](questions.jsonl) for the model-facing portion of the benchmark. Each line includes the item ID, task, item type, difficulty, rulebook selector (`source_dataset`), execution path (`execution_path`), path to the system prompt, English question, and required field names. Resolve `system_prompt_path` relative to `benchmark/`. Pair each question with the [task prompt](prompts/) and the evidence for the condition being tested.

Each task has 40 questions. The 160 items comprise 58 computational and 102 adjudicative questions. The observation window covers Ethereum blocks 25,369,414 through 25,419,597.

| Task and rulebook | In-context | SQL | Fields |
|---|---:|---:|---:|
| [T1 · Asset flows](rulebook/T1_rulebook.md) | 34 | 6 | 231 |
| [T2 · Exchange attribution](rulebook/T2_rulebook.md) | 26 | 14 | 185 |
| [T3 · MEV-related interactions](rulebook/T3_rulebook.md) | 25 | 15 | 262 |
| [T4 · AMM wash-trading patterns](rulebook/T4_rulebook.md) | 25 | 15 | 265 |

## References

Keep both CSV files out of model inputs. Join on `qid`.

- [Item records](ChainQABench_160_item.csv) contain the original questions, answers, evidence summaries, computational notes and metadata.
- [Answer key](ChainQABench_160_answer_key.csv) contains typed values in `answer_json` and field matching rules, tolerances and weights in `validation_json`.

## Run the four evidence conditions

To run a model on the questions, you need the [snapshot inputs](../evidence-hierarchy/README.md#rebuild-from-snapshot-inputs), model access and your own inference runner. The original model runner, retrieval implementation and saved model responses are outside the release. If you already have predictions, go directly to [Score predictions](#score-predictions).

1. **Check the data.** Use the [v1.1.6 source archive](https://github.com/xhrisxavis23/chainqabench/archive/refs/tags/v1.1.6.zip) or check out that tag. Run `python3 benchmark/check.py` from the repository root. It checks the rulebook and execution path for each question, along with the scorer examples.
2. **Prepare evidence.** Follow the [build instructions](../evidence-hierarchy/README.md#rebuild-from-snapshot-inputs) to construct L1–L4 for the same block range. The provenance ZIP alone supplies only analytical units and their membership links.
3. **Assemble inputs.** Read `execution_path` from [questions.jsonl](questions.jsonl). For `in-context` (110 questions), supply the evidence with the question. For `SQL` (50 questions), expose the condition's tables through a read-only query interface. Follow the [prompt and tool instructions](#assemble-the-model-inputs).
4. **Run each model.** Keep each question on its assigned path across [all four conditions](#prepare-evidence-for-each-condition). Run the 110 in-context questions four times each, once per condition. For the 50 SQL questions, run Raw, +Actions and +Retrieval, then reuse the +Retrieval responses for +Units. Each model completes 590 runs (110 × 4 + 50 × 3) for 640 scored entries. A run can involve multiple model calls.
5. **Score each condition separately.** Save one dictionary of predictions per model and condition, keyed by `qid`. Follow the [four-file scoring example](#score-all-four-conditions) to compare 160 questions and 943 fields per file.

## Select the rulebook

Each task contains 20 questions with `20_QA` (v1) and 20 with `30_QA` (v2.1). Pass `source_dataset` immediately before the question. Keep this value, `instruction` and `answer_fields` fixed across conditions. Use `execution_path` to select the input procedure below. The path is metadata for the runner.

## Assemble the model inputs

Run this Python example from the repository root. It loads the base system prompt and builds the question and answer-format block for both paths. It reads only public questions and prompts and makes no model calls.

```python
import json
from pathlib import Path

root = Path("benchmark")
rows = [json.loads(line) for line in (root / "questions.jsonl").read_text(encoding="utf-8").splitlines()]
answer_rule = (
    'Give the final answer as one JSON object {"answer": {...}}. Its keys are exactly the answer fields above; add no other keys. '
    'Numeric fields follow the calculation rules: write {"calc": "expression"} or "=variable_name" (write a number directly only when copying a single value that appears verbatim in the evidence). '
    'Verdict values use the rulebook vocabulary verbatim (claim_verdict: supported/contradicted/indeterminate/out_of_scope; label_status: anchor_gold/flow_gold/silver/contested/out_of_scope). '
    'Addresses and hashes are written as full hex. Use null for a value that cannot be determined.'
)

def prepare(row):
    system = (root / row["system_prompt_path"]).read_text(encoding="utf-8")
    question = (
        f"[Question]\nsource_dataset: {row['source_dataset']}\n{row['instruction']}\n\n"
        f"[Answer format]\nAnswer fields: {', '.join(row['answer_fields'])}\n{answer_rule}"
    )
    return system, question

for path in ("in-context", "SQL"):
    subset = [row for row in rows if row["execution_path"] == path]
    system, question = prepare(subset[0])
    print(path, len(subset), subset[0]["qid"], question)
```

Expect `in-context 110 T1-01` and `SQL 50 T1-05` followed by their question blocks. The example builds the common parts of a request. Your runner supplies the evidence, tools and model calls described in [Appendix I](https://xhrisxavis23.github.io/chainqabench/ChainQABench.pdf#page=57).

### Prepare evidence for each condition

Use the [same frozen snapshot](../evidence-hierarchy/README.md#rebuild-from-snapshot-inputs) throughout. Include dated attribution data only where the task permits it. For in-context items, identify addresses, tokens, pools, transaction hashes and block bounds from the question text. Use the observation window when no block range is given.

| Condition | In-context evidence | SQL tables |
|---|---|---|
| Raw | Raw RPC records within the question scope | Raw records |
| +Actions | Records and decoded protocol actions | L1 and L2 |
| +Units | Records, actions and grouped analytical units | L1–L3 and links |
| +Retrieval | Question-relevant subset of the hierarchy | Same as +Units |

The [layer builders](../evidence-hierarchy/) construct the hierarchy. Implement retrieval in your runner for the 110 in-context questions under +Retrieval. The study used these settings.

1. Embed the question, node descriptions and text-bearing edges with BGE-M3. Rank nodes separately within each layer and edges across the graph by similarity to the question.
2. Give the top 10 in each ranking scores from 10 down to 1. Add 10 to each anchor node matching the question. Exclude evidence that becomes available after the last permitted block.
3. Select a subgraph with a prize-collecting Steiner tree. Use edge costs of 0.01 for provenance, 1 for within-layer links and 2 × (1 − confidence) for attribution. Keep up to 800 nodes, prioritizing anchors and then higher-scoring nodes.

### Send the request

- **Both paths.** Start with the task system prompt. Add the exact-arithmetic calculator protocol, available tools and field-level citation instructions. Enable historical balance queries for T1. Keep model and decoding settings fixed across conditions and start a fresh conversation for each run.
- **In-context.** Put the evidence, admissible labels and any in-memory evidence-table instructions before the question block in the user message. Expose only retained rows through that table. Reserve space for tool history and the response. The seven open-weight models used a 204,800-token context and an evidence budget of about 170,000 characters. Shorten oversized evidence from the end and mark the cut consistently across conditions ([Appendix L](https://xhrisxavis23.github.io/chainqabench/ChainQABench.pdf#page=68)).
- **SQL.** Add the mounted schema and single-statement query rules to the system message. Send the question block followed by `First read the tables you need with SQL.` Require a successful query or enabled tool call before accepting the answer. If a population query reaches the row limit, request an aggregate. For each model, use the same SQL responses for +Units and +Retrieval.

### Convert responses to predictions

Save raw replies and tool results separately. Extract the inner dictionary from `{"answer": {...}}`, resolve calculator expressions and variables using the run's calculator, and store the resulting values under `predictions[qid]`. Preserve JSON types. Never convert a quoted Boolean into a Boolean or substitute a reference value for a missing answer. Use an empty dictionary for a failed or unparseable run. See [example_submission.json](example_submission.json) for the scorer format.

## Score predictions

Use v1.1.6 to score predictions under the camera-ready rules. The v1.0.0 source archive uses earlier scoring rules. The questions and reference answers are unchanged.

Use Python 3.10 or later. The [scorer](score.py) uses only the standard library. The example below uses a saved submission. It requires no Ethereum snapshot or provenance archive.

```bash
git clone --branch v1.1.6 https://github.com/xhrisxavis23/chainqabench.git
cd chainqabench
python3 benchmark/check.py
python3 benchmark/score.py benchmark/example_submission.json -o report.json
```

The consistency check tests file alignment and three submissions with all, one or no questions answered. The expected question counts are `160/160`, `1/160` and `0/160`. The [example submission](example_submission.json) intentionally answers only T1-01, so its score is **1/160 questions and 3/943 fields**.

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

Read `summary.item_accuracy` for the proportion of questions with **every required field correct** and `summary.field_accuracy` for the proportion of correct fields across all 943 fields. Boolean fields require JSON `true` or `false`, including inside arrays and objects. Quoted strings such as `"false"` and numbers such as `0` and `1` receive no credit for Boolean fields. Missing fields and JSON `null` values receive no credit. A `null` element in an array or a `null` value in an object makes the entire required field incorrect. Inspect `report` for individual comparisons and `unknown_items` for unrecognized IDs. The report also includes weighted scores, verdict scores and reference answers. To check the references against the original records, see the [independent verifier](../verifier/).

## Score all four conditions

For one model, put `raw.json`, `actions.json`, `units.json` and `retrieval.json` in `predictions/`. Each file should contain the same 160 question IDs. Run the following commands from the repository root. Use a separate reports directory for each model to preserve earlier results.

```bash
mkdir -p reports
for condition in raw actions units retrieval
do
  python3 benchmark/score.py "predictions/$condition.json" -o "reports/$condition.json"
done
```

Check `unknown_items` and `summary.items_answered` in each report. Compute question accuracy as `100 × items_correct / 160` and field accuracy as `100 × fields_correct / 943` using the counts in `summary`. For [Figure 4](https://xhrisxavis23.github.io/chainqabench/ChainQABench.pdf#page=9), sum `summary.by_task[task].correct` across the 11 models for each condition. Subtract the Raw count for the same task, multiply by 100 and divide by 440 (11 × 40). Round the final difference to two decimal places.
