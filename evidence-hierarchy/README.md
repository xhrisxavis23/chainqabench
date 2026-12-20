# Evidence hierarchy

[Download precomputed analytical units and links](https://github.com/xhrisxavis23/chainqabench/releases/tag/v1.0.0) · [Worked example](example/T3-06.json) · [Benchmark](../benchmark/)

The hierarchy connects analytical units to the Ethereum records that support them. Dated attribution evidence is available separately for questions that permit it.

| Layer | Builder | Objects and source links |
|---|---|---|
| L1 · Raw records | [build_l1.py](common/src/build_l1.py) | Transactions, logs, traces, frames and state responses indexed by source coordinates |
| L2 · Protocol actions | [build_l2.py](common/src/build_l2.py) | Transfers, swaps and calls linked to L1 by transaction hash and log index or trace path |
| L3 · Analytical units | [build_g3.py](C/src/build_g3.py) | Groups of actions with rulebook boundaries. Membership links identify the actions and their roles |
| L4 · Attribution context | [build_l4.py](common/src/build_l4.py) | Address-to-entity relations with source, method and availability block. Apply the temporal boundary before using a relation |

## Trace a real example

Run from this folder using Python 3.10 or later. The example works offline after installing dependencies.

```bash
python3 -m pip install -r requirements.txt
python3 example/trace.py
```

For T3-06 (Appendix G.3), the script decodes the three swap logs from block 25,376,136, checks their decoded fields, follows the two membership links of pair 2814146 to logs 10 and 19, and checks the date of the pool label. The middle swap is log 15. A candidate pair alone does not establish a sandwich. The [T3 rulebook](../benchmark/rulebook/T3_rulebook.md) sets the remaining criteria.

## Query the release

Download `chainqabench-provenance.zip` and `SHA256SUMS` from [v1.0.0](https://github.com/xhrisxavis23/chainqabench/releases/tag/v1.0.0). Run `sha256sum -c SHA256SUMS` and unzip the archive. It contains 9,667,793 units and 22,011,679 membership links from the June 22–28, 2026 Ethereum snapshot. The archive contains derived data. The raw ledger, full materialized graph and external attribution tables are separate inputs.

| File stem | Unit key in g3 | Units | Membership links |
|---|---|---:|---:|
| pair | pair_id | 8,406,546 | 16,813,092 |
| run | run_id | 479,146 | 552,129 |
| cycle_tx | tx_hash | 328,149 | 1,104,111 |
| liq_bundle | tx_hash | 2,109 | 4,149 |
| sweep_star | hub | 247 | 1,380,941 |
| pool_window | pool, vertical bar, w0 | 451,596 | 2,157,257 |

Use the string form of each unit key to join the corresponding `membership` file. Pair and run IDs belong to this snapshot. Match source coordinates across independent builds. For example, run this DuckDB query from the extraction directory.

```sql
SELECT p.pair_id, m.role, m.block, m.tx_hash, m.log_index
FROM 'g3/pair.parquet' AS p
JOIN 'membership/pair.parquet' AS m ON p.pair_id::VARCHAR = m.unit_id
WHERE p.pair_id = 2814146
ORDER BY m.ordinal;
```

For event actions, look up the transaction receipt by hash and match the log index. For calls and native transfers, follow the recorded trace address. Group membership describes a structural relationship. It does not establish real-world identity, intent, or wrongdoing.

## Rebuild from snapshot inputs

The full build requires external data and substantial CPU, disk and memory. The example above needs none of these inputs. Set `CHAINQA_DATA` to the absolute path of the input directory. The builders expect the following structure.

| Relative path | Required data |
|---|---|
| `rpc/w26_full/data/` | Archive responses for blocks 25,369,414–25,419,597. Include contracts, accounts, beacon, state, poolbal, fourbyte, statediff and calltrace |
| `rpc/w26_full/manifest.json` | [Chunk paths, counts and SHA-256 digests](data/rpc/w26_full/manifest.json) |
| `rpc_parquet/` | Block, transaction, log, transfer and trace tables from [rpc_to_parquet.py](data/rpc/rpc_to_parquet.py) |
| `Dune_data/` | Frozen labels_owner_addresses, labels_owner_details, and cex_addresses tables as Parquet |
| `w26_labeling/` | w26_labels_final.parquet and w26_entities.parquet with the structural labels and entities used in the study |

For raw collection, see [w26_collect.py](data/rpc/w26_collect.py) and [run_week.sh](data/rpc/run_week.sh). Collect into a fresh directory. Archive and beacon methods require a compatible provider. Supply credentials through the environment. Preserve the original manifest when comparing a fresh collection. The external labels are dated inputs, and a current export can produce different attribution results.

```bash
export CHAINQA_DATA=/absolute/path/to/snapshot
export CHAINQA_OUTPUT=/absolute/path/to/empty-output
python3 build.py --check
python3 build.py
python3 example/extract.py > rebuilt-example.json
```

The preflight checks input paths. The build runs L1, L2 and L4, checks the common tables, then builds and checks L3. [config.yaml](config.yaml) sets the block range and resource settings. Use a filesystem with symlink support. Outputs include `common/l1`, `common/l2`, `common/l4`, `C/g3`, `C/membership` and `C/edges`. Build checks concern graph integrity. The [independent verifier](../verifier/) checks benchmark references against source records.
