# ChainQABench questions and scoring

Use [questions.jsonl](questions.jsonl) for the model-facing portion of the benchmark. Each line includes the item ID, task, item type, difficulty, rulebook selector (`source_dataset`), path to the system prompt, English question, and required field names. Pair each question with the [task prompt](prompts/) and the [evidence](../evidence-hierarchy/) for the condition being tested.

The 160 items comprise 58 computational and 102 adjudicative questions. The observation window covers Ethereum blocks 25,369,414 through 25,419,597.

| Task and rulebook | Questions | Fields |
|---|---:|---:|
| [T1 · Asset flows](rulebook/T1_rulebook.md) | 40 | 231 |
| [T2 · Exchange attribution](rulebook/T2_rulebook.md) | 40 | 185 |
| [T3 · MEV-related interactions](rulebook/T3_rulebook.md) | 40 | 262 |
| [T4 · AMM wash-trading patterns](rulebook/T4_rulebook.md) | 40 | 265 |

## Select the rulebook

Load the system prompt from `system_prompt_path` relative to this directory. For each row of `questions.jsonl`, build the question block as follows.

```python
question = f"[Question]\nsource_dataset: {row['source_dataset']}\n{row['instruction']}"
```

Each task contains 20 questions with `20_QA` (v1) and 20 with `30_QA` (v2.1), for 80 questions per version overall. Apply only the selected rules and keep the question block unchanged across evidence conditions.

## References

Keep both CSV files out of model inputs. Join on `qid`.

- [Item records](ChainQABench_160_item.csv) contain the original questions, answers, evidence summaries, computational notes and metadata.
- [Answer key](ChainQABench_160_answer_key.csv) contains typed values in `answer_json` and field matching rules, tolerances and weights in `validation_json`.

## Scoring

Use Python 3.10 or later from the repository root. The scorer uses only the standard library.

```bash
python3 benchmark/check.py
python3 benchmark/score.py benchmark/example_submission.json -o report.json
```

Submit a JSON object mapping each item ID to a dictionary of field names and plain values. The [example](example_submission.json) answers T1-01 only. It scores 1/160 questions and 3/943 fields. Replace that file with your own predictions.

Question accuracy counts items where all required fields match. Field accuracy counts individual correct fields across all 943 fields. Boolean fields require JSON `true` or `false`, including inside arrays and objects. Quoted strings such as `"false"` and numbers such as `0` and `1` receive no credit for Boolean fields. Missing fields and JSON `null` values receive no credit. A `null` element in an array or a `null` value in an object makes the entire required field incorrect. The scorer also reports weighted and verdict scores. See [score.py](score.py) for the exact comparison rules. The consistency check tests file alignment and scoring, without re-deriving references from Ethereum. To recompute reference values from source data, see the [independent verifier](../verifier/).
