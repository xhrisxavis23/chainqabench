"""Replay one provenance path without a network connection or an external snapshot."""
from pathlib import Path
import json
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'common/src'))
from build_l2 import decode_log


def key(row):
    return row['block'], row['tx_hash'], row['log_index']


data = json.loads((HERE / 'T3-06.json').read_text())
pair = data['pair']
print(f"T3-06 · Block {pair['b_i']} · pool {pair['contract']}")
actions = [decode_log(log, {}) for log in data['logs']]
assert actions == data['actions'], 'Decoded actions differ from the snapshot'
assert len(actions) == pair['n_between'] + 2 == 3
assert all(a['contract'] == pair['contract'] for a in actions)
for edge, action, side in zip(data['membership'], (actions[0], actions[-1]), ('i', 'j'), strict=True):
    assert edge['unit_id'] == str(pair['pair_id'])
    assert edge['role'] == 'swap_' + side
    assert key(edge) == key(action) == (pair['b_' + side], pair['tx_' + side], pair['li_' + side])
    print(f"L3 pair {edge['unit_id']} → L2 {action['protocol']} {action['name']} → "
          f"L1 tx {action['tx_hash']} log {action['log_index']}")
for edge in data['attribution']:
    assert edge['address'] == pair['contract'] and edge['available_block'] <= pair['b_i']
    print(f"L4 context · {edge['method']} → {edge['entity_id']}")
