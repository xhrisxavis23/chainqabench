"""Run the snapshot builders with local input paths. No network access."""
from pathlib import Path
import argparse
import subprocess
import sys

HERE = Path(__file__).resolve().parent
COMMON = HERE / 'common' / 'src'
sys.path.insert(0, str(COMMON))
from meta import P, ROOT, CFG


def missing_inputs():
    raw = Path(P['rpc_raw'])
    for dataset in ('contracts.jsonl.gz', 'accounts.jsonl.gz'):
        if not (raw / dataset).is_file():
            yield raw / dataset
    for dataset in ('beacon', 'state', 'poolbal', 'fourbyte', 'statediff', 'calltrace'):
        if not any((raw / dataset).glob(f'{dataset}_*.jsonl.gz')):
            yield raw / dataset
    blocks = CFG['range']
    suffix = f"_{blocks['first_block']}_{blocks['last_block']}"
    for folder, names in [
        ('rpc_parquet', ['eth_' + n + suffix for n in ['blocks', 'transactions', 'logs', 'traces', 'token_transfers']]),
        ('dune', ['labels_owner_addresses', 'labels_owner_details', 'cex_addresses']),
        ('labeling', ['w26_labels_final', 'w26_entities']),
        ('sig_registry', ['event_signature_registry', 'function_signature_registry'])
    ]:
        for name in names:
            f = Path(P[folder]) / (name + '.parquet')
            if not f.is_file():
                yield f
    for name in ['rpc_manifest', 'sample_blocks']:
        if not Path(P[name]).is_file():
            yield Path(P[name])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='check input paths without building')
    args = parser.parse_args()
    missing = list(missing_inputs())
    if missing:
        sys.exit('Missing inputs (see README.md)\n' + '\n'.join(map(str, missing)))
    print('All required input paths found.', flush=True)
    if args.check:
        return
    output = Path(ROOT)
    if output.exists() and any(output.iterdir()):
        sys.exit('Choose an empty CHAINQA_OUTPUT to keep previous builds intact.')
    for folder in ['common/l1', 'common/logs', 'C']:
        (output / folder).mkdir(parents=True, exist_ok=True)
    build = CFG['build']
    for script, params in [
        (COMMON / 'build_l1.py', ['all']),
        (COMMON / 'build_l2.py', ['all']),
        (COMMON / 'build_l4.py', []),
        (COMMON / 'validate_common.py', []),
        (HERE / 'C/src/build_g3.py', ['--threads', str(build['duckdb_threads']), '--memory', build['duckdb_memory']]),
        (HERE / 'C/src/verify_g3.py', [])
    ]:
        subprocess.run([sys.executable, str(script), *params], check=True)


if __name__ == '__main__':
    main()
