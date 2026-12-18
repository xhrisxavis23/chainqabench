# -*- coding: utf-8 -*-
"""Runner that processes the raw jsonl.gz chunks (101 chunks × 500 blocks) in parallel and writes parquet parts.
Usage: run_chunks(dataset, fn_mod, fn_name, out_dir) — fn(block:int, data) -> list[dict] (rows) or dict[table]->list[dict]
In sample mode (config.build.sample_only) only the blocks listed in sample_blocks are processed."""
import gzip, json, os, glob, sys, time
from concurrent.futures import ProcessPoolExecutor, as_completed
import pyarrow as pa, pyarrow.parquet as pq
from meta import CFG, P, ROOT

RAW = P["rpc_raw"]
SAMPLE = set(json.load(open(P["sample_blocks"]))["blocks"])

def chunk_files(dataset):
    fs = glob.glob(f"{RAW}/{dataset}/{dataset}_*.jsonl.gz")
    return sorted(fs, key=lambda f: int(os.path.basename(f)[:-9].split("_")[-2]))

def chunk_key(path):
    b = os.path.basename(path)[:-9].split("_")
    return f"{b[-2]}_{b[-1]}"

def iter_chunk(path, sample_only):
    for line in gzip.open(path, "rt"):
        rec = json.loads(line)
        if sample_only and rec["block"] not in SAMPLE:
            continue
        yield rec["block"], rec["data"]

def _write(rows, path, schema=None):
    if not rows:
        return 0
    t = pa.Table.from_pylist(rows, schema=schema)
    pq.write_table(t, path, compression=CFG["build"]["parquet_compression"])
    return t.num_rows

def _work(args):
    path, fn_mod, fn_name, out_dir, sample_only, schemas = args
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    mod = __import__(fn_mod)
    fn = getattr(mod, fn_name)
    key = chunk_key(path)
    buckets = {}
    t0 = time.time()
    for block, data in iter_chunk(path, sample_only):
        out = fn(block, data)
        if isinstance(out, dict):
            for tbl, rows in out.items():
                buckets.setdefault(tbl, []).extend(rows)
        else:
            buckets.setdefault("_", []).extend(out)
    counts = {}
    for tbl, rows in buckets.items():
        sub = out_dir if tbl == "_" else os.path.join(out_dir, tbl)
        os.makedirs(sub, exist_ok=True)
        counts[tbl] = _write(rows, os.path.join(sub, f"part_{key}.parquet"), (schemas or {}).get(tbl))
    return key, counts, round(time.time() - t0, 1)

def run_chunks(dataset, fn_mod, fn_name, out_dir, workers=None, schemas=None, log=None):
    """fn must be a module-level function (the process pool imports it by name)."""
    sample_only = CFG["build"]["sample_only"]
    files = chunk_files(dataset)
    if sample_only:
        # only chunks that contain sample blocks
        def has_sample(f):
            a, b = map(int, chunk_key(f).split("_"))
            return any(a <= x <= b for x in SAMPLE)
        files = [f for f in files if has_sample(f)]
    workers = workers or CFG["build"]["workers"]
    os.makedirs(out_dir, exist_ok=True)
    total, done = {}, 0
    logf = open(log, "a") if log else None
    def emit(s):
        line = time.strftime("[%H:%M:%S] ") + s
        print(line, flush=True)
        if logf: logf.write(line + "\n"); logf.flush()
    emit(f"run_chunks {dataset} -> {out_dir} files={len(files)} workers={workers} sample_only={sample_only}")
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_work, (f, fn_mod, fn_name, out_dir, sample_only, schemas)) for f in files]
        for fu in as_completed(futs):
            key, counts, sec = fu.result()
            done += 1
            for k, v in counts.items():
                total[k] = total.get(k, 0) + v
            if done % 10 == 0 or done == len(files):
                emit(f"  {done}/{len(files)} last={key} {sec}s total={total}")
    emit(f"done {dataset} total={total}")
    return total
