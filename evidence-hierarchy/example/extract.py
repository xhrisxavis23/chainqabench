"""Export the four layers for the T3-06 example from a full local build."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common/src'))
from store import Store

pool = '0x000dd0b1528a396c6ea2e09796a7b4a534e9e37b'
block = 25376136
store = Store(plan='C', threads=4, memory='4GB')
pair = store.one('''SELECT * FROM g3_pair WHERE contract = ? AND b_i = ? AND b_j = ?
                    AND n_between = 1''', [pool, block, block])
edges = store.q('''SELECT * FROM membership_pair WHERE unit_id = ? ORDER BY ordinal''',
                [str(pair['pair_id'])])
actions = store.q('''SELECT * FROM l2_event_action
                     WHERE block = ? AND contract = ? AND kind = 'swap' ORDER BY log_index''',
                  [block, pool])
logs = store.q('''SELECT block, tx_index, tx_hash, log_index, address, topics, data FROM l1_log
                  WHERE block = ? AND address = ? AND topic0 = ? ORDER BY log_index''',
               [block, pool, actions[0]['topic0']])
context = store.q('''SELECT address, entity_id, method, available_block, source_kind
                     FROM l4_attributed_to WHERE address = ? AND available_block <= ?
                     ORDER BY entity_id''', [pool, block])
assert len(edges) == 2 and len(actions) == len(logs) == 3 and context
print(json.dumps(dict(qid='T3-06', logs=logs, actions=actions, pair=pair,
                      membership=edges, attribution=context), indent=2))
