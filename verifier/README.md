# ChainQABench independent verifier

Use this program to check the published references against Ethereum records. To evaluate model predictions, use the [scorer](../benchmark/README.md) instead.

Each of the four [task modules](tasks/) maps 40 question IDs to functions that compute quantities or apply the task rules. The functions use question inputs and source records. T3 also reads the registered `data_sources` metadata. The [runner](verify.py) compares the returned values with the published answer prose and structured answer key. No model API is required.

## Check the installation

Run these commands from the repository root with Python 3.10 or later.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r verifier/requirements.txt
python verifier/verify.py --check
```

The offline check imports all four modules and checks that each expected ID has a question record, a nonempty reference and a callable function. Expect 40 linked items per task. This step skips all source computations and network calls.

## Inputs

The two W26 benchmark CSVs are included in [benchmark/](../benchmark/). The default setting is `CHAINQA_WEEK=w26`. The code also supports W31 with a separate benchmark and snapshot. Set `CHAINQA_BENCHMARK` to use a different directory. For a full run, provide the following snapshot files separately under `CHAINQA_DATA` (default `data/` at the repository root). The provenance download contains source coordinates and cannot replace these files.

| Path under `CHAINQA_DATA` | Contents |
|---|---|
| `rpc_parquet/eth_<table>_25369414_25419597.parquet` | W26 Ethereum mainnet tables for June 22–28, 2026 UTC. Use `blocks`, `contracts`, `logs`, `token_transfers`, `tokens`, `traces` and `transactions`. T3 inspects the schema of every Parquet file here. |
| `rpc/w26_full/data/accounts.jsonl.gz` | W26 account snapshot for T1. |
| `rpc/univ4_initialize_21688329_25419597.json` | Uniswap v4 PoolManager `Initialize` logs for T3. The JSON object's `chunks` maps block ranges to arrays of RPC log records with `topics` and `data`. |
| `Dune_data/lending_borrow.parquet` | W26 export of Dune's `lending.borrow` for T3. Override the directory with `CHAINQA_DUNE`. |
| `w26_labeling/w26_labels_final.parquet` | Frozen W26 address labels for T2 and T4. Override the file path with `CHAINQA_L4_LABELS`. |

For ledger collection, see the [collector](../evidence-hierarchy/data/rpc/w26_collect.py), [manifest](../evidence-hierarchy/data/rpc/w26_full/manifest.json), [Parquet converter](../evidence-hierarchy/data/rpc/rpc_to_parquet.py) and [token builder](../evidence-hierarchy/data/rpc/make_tokens.py). The historical v4 log query uses PoolManager `0x000000000004444c5dc75cb358380d2e3de08a90` and topic 0 `0xdd466e674ea557f56295e2d0218a125ea4b4f0f6f3307b95f85e6110838d6438` over blocks 21,688,329–25,419,597.

T1 uses `curl` for historical `balanceOf` calls. The [default configuration](lib/config.py) lists three public Ethereum archive endpoints. T1 accepts a historical balance when two providers return the same value. To override the defaults, set `CHAINQA_ARCHIVE_RPC` to a comma-separated list of URLs from at least two distinct archive providers. If `archive_not_derived` appears in the report, check provider availability and rerun T1.

## Run the verifier

Set the snapshot path and adjust the DuckDB resource limits to fit your machine. The example uses 8 threads and 32 GB. The defaults are 32 threads and 160 GB. T4 caches expensive computations in `verifier/_cache/`. Set `CHAINQA_CACHE` to a fresh directory when changing snapshots.

```bash
export CHAINQA_DATA=/absolute/path/to/snapshot
export CHAINQA_DUCKDB_THREADS=8
export CHAINQA_DUCKDB_MEMORY=32GB
python verifier/verify.py --require-verdict --require-evidence
```

The full report goes to `verifier/reports/verify_report.json`. To run a subset and choose a report path, use the following command.

```bash
python verifier/verify.py T2 T4 -o verifier/reports/selected.json
```

## Read the report

**W26 reference check.** With the complete snapshot and archive responses, the expected result is 160 matching items, 102 matching verdict pairs and 253 derived nonnumeric evidence fields. The count includes the standalone `label_status` on T1-11. Both missing-field lists should be empty.

- A `match` means the comparisons found no disagreement. The runner checks top-level numeric results against the answer or evidence text, compares nonnumeric fields by name and checks `claim_verdict` and `label_status` together on adjudicative items.
- `numeric_fields_compared` counts numeric values compared by field name and, where applicable, list index or object key. The W26 run compares 448 values this way.
- `key_verified` counts numeric entries in the structured key that occur among the computed values, using the item's tolerance. Compare it with `key_numeric` for coverage. The same computed value can match multiple entries, so this count cannot establish field-by-field equality.
- Review `verdict_not_derived`, `evidence_not_derived` and `items_without_recomputed_values` for gaps.
- Inspect each item's `missing` list for disagreements or execution errors. The default run exits with status 1 for mismatches, errors or missing functions and 2 if an answer-generation module was loaded.

The command above uses both strict checks. Use `--require-verdict` to exit with status 3 for missing verdicts and `--require-evidence` to exit with status 4 for missing nonnumeric evidence fields. These optional checks can fail even when every compared value agrees. When both apply, status 3 takes precedence.
