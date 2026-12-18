# -*- coding: utf-8 -*-
"""Build metadata — records, for every artifact, the script hash, input manifest hash, row count and timestamps.
A fingerprint that guards against long-running workers silently using stale code."""
import hashlib, json, os, sys, time, socket, yaml, inspect

CODE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # package code root (graph/)
CFG = yaml.safe_load(open(os.path.join(CODE_ROOT, "config.yaml")))
DATA = os.path.abspath(os.getenv("CHAINQA_DATA", os.path.join(CODE_ROOT, "data")))
ROOT = os.path.abspath(os.getenv("CHAINQA_OUTPUT", os.path.join(CODE_ROOT, "output")))
P = {key: os.path.join(DATA, value) for key, value in CFG["paths"].items()}
P.update(rulebook=os.path.join(CODE_ROOT, "..", "benchmark", "rulebook"),
         sig_registry=os.path.join(CODE_ROOT, "data", "sig_registry"),
         sample_blocks=os.path.join(CODE_ROOT, "data", "sample_blocks_seed42_n500.json"),
         graph_root=ROOT, code_root=CODE_ROOT)
CFG["paths"] = P

def sha256_file(path, limit=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        n = 0
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b); n += len(b)
            if limit and n >= limit: break
    return h.hexdigest()

def script_sha(frame_file=None):
    f = frame_file or inspect.stack()[1].filename
    return sha256_file(os.path.abspath(f))

_manifest_cache = None
def rpc_manifest_sha():
    global _manifest_cache
    if _manifest_cache is None:
        _manifest_cache = sha256_file(P["rpc_manifest"])
    return _manifest_cache

class BuildMeta:
    """with BuildMeta('common', 'l1/frame', inputs=[...]) as m: ... m.rows = n"""
    def __init__(self, plan, table, inputs=(), script=None, extra=None):
        self.plan, self.table, self.inputs = plan, table, list(inputs)
        self.script = script or inspect.stack()[1].filename
        self.extra = extra or {}
        self.rows = None
        self.dir = os.path.join(ROOT, plan, "_build_meta")
        os.makedirs(self.dir, exist_ok=True)
    def __enter__(self):
        self.started = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.t0 = time.time()
        return self
    def __exit__(self, et, ev, tb):
        rec = {
            "plan": self.plan, "table": self.table,
            "script": os.path.relpath(self.script, CODE_ROOT), "script_sha256": sha256_file(self.script),
            "config_sha256": sha256_file(os.path.join(CODE_ROOT, "config.yaml")),
            "rpc_manifest_sha256": rpc_manifest_sha(),
            "inputs": [{"path": p, "sha256_head1MB": sha256_file(p, 1 << 20)} for p in self.inputs if os.path.exists(p)],
            "rows": self.rows, "started": self.started,
            "finished": time.strftime("%Y-%m-%dT%H:%M:%S"), "sec": round(time.time() - self.t0, 1),
            "host": socket.gethostname(), "python": sys.version.split()[0],
            "status": "ok" if et is None else f"error: {ev}", **self.extra,
        }
        out = os.path.join(self.dir, self.table.replace("/", "__") + ".json")
        json.dump(rec, open(out, "w"), ensure_ascii=False, indent=1)
        return False
