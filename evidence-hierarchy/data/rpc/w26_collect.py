#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
w26_collect.py — Ethereum archive RPC collector for the W26 window (PublicNode API tokens)

Uses only the standard library; no pip install required.
Includes resume after interruption, retries with exponential backoff, integrity checks and a disk-space guard.

Basic usage
    export CHAINQA_ARCHIVE_TOKEN=...       # optional PublicNode API key(s), comma/space separated (none: public pool)
    python3 w26_collect.py --check                       # reachability check only
    python3 w26_collect.py --status --out w26_dump       # print progress only (no RPC)
    python3 w26_collect.py --datasets receipts --workers 16
    python3 w26_collect.py --datasets traces --sample 500 --seed 42
    python3 w26_collect.py --datasets all --yes          # everything (hundreds of GB; confirm the size warning)
    python3 w26_collect.py --datasets receipts --resume   # continue from where it stopped

Running in the background
    nohup python3 w26_collect.py --datasets receipts --workers 16 \
          > /dev/null 2>&1 &
    tail -f w26_dump/logs/collect.log

Outputs
    w26_dump/data/<dataset>/<dataset>_<from>_<to>.jsonl.gz   one block per line
    w26_dump/manifest.json                                    per-chunk rows, bytes, sha256
    w26_dump/state/<dataset>.progress                         completed chunks (for resume)
    w26_dump/state/progress.json                              progress, rate, ETA (read by --status)
    w26_dump/failed/<dataset>.failures.jsonl                  blocks given up on, with reasons

Running without a token
    Without a token, the collector rotates through the public endpoint pool below. Endpoints
    that do not support a method are excluded per (endpoint, method) pair, and 429s/timeouts
    move on to the next endpoint. Use --endpoints to specify the pool explicitly.
"""

import argparse, gzip, hashlib, json, os, random, signal, socket, sys, threading, time
import urllib.request, urllib.error, http.client
from concurrent.futures import ThreadPoolExecutor, as_completed

# ─────────────────────────── constants ───────────────────────────

W26_START, W26_END = 25_369_414, 25_419_597          # benchmark window
WEEKS = {                                             # selected with --week; same boundaries as the BigQuery extract
    "w26": (25_369_414, 25_419_597),                  # 2026-06-22 to 06-28, 50,184 blocks
    "w31": (25_620_418, 25_670_641),                  # 2026-07-27 to 08-02, 50,224 blocks
}
RUN_LO, RUN_HI = W26_START, W26_END                   # overwritten in main with the run range
RPC_HOST = "ethereum-rpc.publicnode.com"

# Public endpoint pool used when no token is given (capabilities measured on W26 blocks)
#   tatum      : blocks/receipts/trace_block/debug_trace all OK, stable up to about 5 concurrent requests
#   publicnode : blocks/receipts OK (trace needs a token → excluded automatically)
#   merkle     : debug_trace OK, trace_block succeeds intermittently (slow, fallback)
#   others     : fallback for blocks/receipts
PUBLIC_POOL = [
    "https://ethereum-rpc.publicnode.com",
    "https://rpc.mevblocker.io",
    "https://eth.rpc.blxrbdn.com",
    "https://eth-pokt.nodies.app",
    "https://ethereum-mainnet.gateway.tatum.io",          # trace OK, limited to 5 calls per minute
    "https://eth-mainnet.g.alchemy.com/v2/demo",           # trace OK, frequent 429s
    "https://eth.api.pocket.network",                      # trace on some nodes only (mixed)
    "https://eth.merkle.io",                               # debug OK, trace intermittent
]
# Additional (possibly keyed) endpoints are read from the environment only; they are never written to logs.
PUBLIC_POOL += [u.strip() for u in os.environ.get("CHAINQA_COLLECT_EXTRA_RPC", "").split(",") if u.strip()]
RATE_HINTS = ("rate limit", "too many", "exceeded", "maximum api usage", "429")
UNSUPPORTED_STRIKES = 3      # exclude a (url, method) pair after this many consecutive "unsupported" responses
COOLDOWN_MAX = 60.0
# If an error message contains one of these phrases, treat it as "this endpoint does not support this method" and exclude it
UNSUPPORTED_HINTS = ("does not exist", "not allowed", "not supported", "method not found",
                     "archive requests require", "requires a", "not whitelisted",
                     "not available", "unsupported")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0 Safari/537.36")

# Measured response size per block (at block 25,375,174). Used only for size estimates.
KB_PER_BLOCK = {"blocks": 437, "receipts": 653, "traces": 1673,
                "calltrace": 1259, "prestate": 4939, "logs": 335, "state": 60,
                "statediff": 349, "fourbyte": 33, "poolbal": 40, "beacon": 150}

DATASETS = {
    # name        method                         params(block_hex) -> list
    "blocks":    ("eth_getBlockByNumber",        lambda b: [b, True]),
    "receipts":  ("eth_getBlockReceipts",        lambda b: [b]),
    # One block per query. Wide ranges are avoided because public nodes cap the number of results.
    "logs":      ("eth_getLogs",                 lambda b: [{"fromBlock": b, "toBlock": b}]),
    "traces":    ("trace_block",                 lambda b: [b]),
    "calltrace": ("debug_traceBlockByNumber",    lambda b: [b, {"tracer": "callTracer"}]),
    "prestate":  ("debug_traceBlockByNumber",    lambda b: [b, {"tracer": "prestateTracer",
                                                  "tracerConfig": {"diffMode": True}}]),
    # Same information as prestate, 14x smaller (verified on 3 blocks / 1,274 tx)
    "statediff": ("trace_replayBlockTransactions", lambda b: [b, ["stateDiff"]]),
    # Per-transaction histogram of function selectors (33 KB/block)
    "fourbyte":  ("debug_traceBlockByNumber",    lambda b: [b, {"tracer": "4byteTracer"}]),
}
BLOCK_DATASETS = list(DATASETS)
# state: for each sampled block, query eth_getBalance / eth_getStorageAt / eth_call of the top pools in a batch.
#        Reuses per-block chunking, resume and progress, but the call pattern differs, so it is not in DATASETS.
# poolbal: per block, batch-query token0/token1 balanceOf(pool) for the state pools + each token's totalSupply
# beacon : the beacon block for the block's slot (execution_payload.transactions excluded — already in blocks)
# accounts: per address. getCode / nonce / balance at the block just before W26 starts and at its last block (incl. EIP-7702 delegation detection)
ALL_DATASETS = BLOCK_DATASETS + ["state", "poolbal", "beacon", "contracts", "accounts"]
POOLBAL_TARGETS = []          # [{"address","token0","token1"}]
POOLBAL_TOKENS = []           # totalSupply targets
BEACON_URLS = []              # beacon API base per token
GENESIS_TS = 1_606_824_023    # mainnet beacon genesis; 12-second slots
STATE_TARGETS = []            # filled in main: [{"address", "kind", "swaps"}]
STATE_SLOTS = ["0x0", "0x8"]  # univ3 slot0 is storage slot 0, univ2 reserves are slot 8

# State-query selectors per pool kind (eth_call, no arguments)
POOL_CALLS = {
    "univ3": {"slot0": "0x3850c7bd", "liquidity": "0x1a686502", "fee": "0xddca3f43"},
    "univ2": {"getReserves": "0x0902f1ac"},
    "univ4": {},                       # singleton PoolManager: no per-pool view functions
    "other": {},
}
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"  # Transfer(address,address,uint256)

# Selectors for contract metadata queries
SEL = {"token0": "0x0dfe1681", "token1": "0xd21220a7", "symbol": "0x95d89b41",
       "decimals": "0x313ce567", "name": "0x06fdde03", "totalSupply": "0x18160ddd",
       "balanceOf": "0x70a08231"}

# AMM swap event topic0 (to identify candidate pool addresses)
SWAP_TOPICS = {
    "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67": "univ3",
    "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822": "univ2",
    "0x40e9cecb9f5f1f1c5b9c97dec2917b7ee92e57ba5563708daca94dd84ad7112f": "univ4",
}

STOP = threading.Event()

# ─────────────────────────── logging ───────────────────────────

class Log:
    def __init__(self, path=None):
        self.path, self.lock = path, threading.Lock()
        if path:
            os.makedirs(os.path.dirname(path), exist_ok=True)
    def __call__(self, msg, level="INFO"):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{level}] {msg}"
        with self.lock:
            print(line, flush=True)
            if self.path:
                with open(self.path, "a") as f:
                    f.write(line + "\n")

log = Log()

# ─────────────────────────── RPC ───────────────────────────

class RpcError(RuntimeError):
    def __init__(self, code, message):
        self.code, self.message = code, message
        super().__init__(f"[{code}] {message}")

class Unsupported(RuntimeError):
    """This endpoint does not support this method → exclude only that pair and go elsewhere."""

def _short(url):
    host_path = url.split("//", 1)[-1]
    host = host_path.split("/", 1)[0].replace("ethereum-", "").replace("-mainnet", "")
    if host_path.startswith(RPC_HOST) and "/" in host_path:
        return f"{host}#{hashlib.sha256(url.encode()).hexdigest()[:6]}"   # keyed endpoint: digest only, never the key
    return host

class Rpc:
    """Thread-safe. Each call uses its own connection (urllib default).

    With several urls, calls are spread round-robin, and a failure moves on to the next endpoint.
    A (url, method) pair that returns 'unsupported' errors is excluded permanently from then on.
    """
    def __init__(self, urls, timeout=120, retries=5, backoff=1.6, sleep_ms=0):
        self.urls = [urls] if isinstance(urls, str) else list(urls)
        self.timeout = timeout
        self.retries, self.backoff, self.sleep_ms = retries, backoff, sleep_ms
        self.calls = 0
        self.retried = 0
        self.per_url = {u: [0, 0] for u in self.urls}      # url -> [ok, failed]
        self.unsupported = set()                          # {(url, method)}
        self._strikes = {}                                # (url, method) -> consecutive unsupported count
        self.cooldown = {u: 0.0 for u in self.urls}       # url -> resting until this time
        self._cool_n = {u: 0 for u in self.urls}          # consecutive rate-limit count
        self._rr = 0
        self._lock = threading.Lock()

    @property
    def url(self):                                         # for log display
        return self.urls[0]

    def _candidates(self, method):
        """List the urls that support this method, starting from the round-robin position."""
        with self._lock:
            start = self._rr
            self._rr += 1
        n = len(self.urls)
        able = [u for u in (self.urls[(start + i) % n] for i in range(n))
                if (u, method) not in self.unsupported]
        if not able:
            return []
        now = time.time()
        ready = [u for u in able if self.cooldown[u] <= now]
        if ready:
            return ready
        # If all are cooling down, wait for the one that frees up first and start there
        soonest = min(able, key=lambda u: self.cooldown[u])
        wait = max(0.0, self.cooldown[soonest] - now)
        if wait > 0:
            STOP.wait(min(wait, COOLDOWN_MAX))
        return [soonest] + [u for u in able if u != soonest]

    def _rate_limited(self, url, retry_after=None):
        """Rate limit (429 etc.): rest this url for a while (longer on repeats)."""
        with self._lock:
            self._cool_n[url] += 1
            base = float(retry_after) if retry_after else min(3.0 * 2 ** (self._cool_n[url] - 1), COOLDOWN_MAX)
            self.cooldown[url] = time.time() + min(base, COOLDOWN_MAX)

    def _ok(self, url, method):
        with self._lock:
            self._cool_n[url] = 0
            self._strikes.pop((url, method), None)

    def _strike(self, url, method):
        """One unsupported response. Excluded after UNSUPPORTED_STRIKES in a row. Returns True if newly excluded."""
        with self._lock:
            k = (url, method)
            self._strikes[k] = self._strikes.get(k, 0) + 1
            if self._strikes[k] >= UNSUPPORTED_STRIKES and k not in self.unsupported:
                self.unsupported.add(k)
                return True
            return False

    def _mark(self, url, ok):
        with self._lock:
            self.per_url[url][0 if ok else 1] += 1

    def _once(self, url, payload):
        body = json.dumps(payload).encode()
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type": "application/json", "Accept": "application/json",
            "User-Agent": UA, "Connection": "close"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data, status = r.read(), r.status
        except urllib.error.HTTPError as e:
            data, status = e.read(), e.code
            if status == 429:
                raise RateLimited(f"HTTP 429", e.headers.get("Retry-After"))
        except (urllib.error.URLError, socket.timeout, ConnectionError, OSError,
                http.client.HTTPException) as e:          # includes interrupted transfers such as IncompleteRead
            raise TransientError(f"connection failed: {type(e).__name__} {str(e)[:80]}") from None
        if status in (401, 403, 405, 406):
            raise Unsupported(f"HTTP {status}")
        if not data.strip():
            raise TransientError(f"HTTP {status}, empty response")
        try:
            return json.loads(data), len(data)
        except json.JSONDecodeError:
            raise TransientError(f"HTTP {status}, not JSON: {data[:120]!r}") from None

    def _interpret(self, j, method):
        """Turn a JSON-RPC response into a result or raise the appropriate exception."""
        if not isinstance(j, dict):
            raise TransientError(f"malformed response: {str(j)[:100]}")
        if "error" in j and j["error"]:
            e = j["error"] if isinstance(j["error"], dict) else {"message": str(j["error"])}
            code, msg = e.get("code"), str(e.get("message", ""))
            low = msg.lower()
            if code == -32005 or any(h in low for h in RATE_HINTS):
                raise RateLimited(f"[{code}] {msg[:80]}")
            if code == -32601 or any(h in low for h in UNSUPPORTED_HINTS):
                raise Unsupported(f"[{code}] {msg}")
            if code == -32602:                          # invalid params: retrying is pointless
                raise RpcError(code, msg)
            raise TransientError(f"RPC [{code}] {msg}")
        if "result" not in j:
            raise TransientError(f"no result: {str(j)[:100]}")
        r = j["result"]
        # some gateways put the error inside result as {"code":503,...}
        if isinstance(r, dict) and set(r) <= {"code", "message"} and "code" in r:
            raise TransientError(f"error inside result {r}")
        if isinstance(r, dict) and "statusCode" in r and "message" in r:   # tatum 429 format
            raise RateLimited(f"{r.get('statusCode')} {str(r.get('message'))[:80]}")
        return r

    def call(self, method, params, check=None):
        """Single call. Returns the result and the response size in bytes.

        If check(result) raises TransientError (null, block mismatch, etc.), it counts as a failure of that url and the next url is tried.
        A (url, method) pair that fails the check UNSUPPORTED_STRIKES times in a row is excluded as unsupported.
        """
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        delay = 1.0
        last = None
        for attempt in range(1, self.retries + 1):
            if STOP.is_set():
                raise TransientError("stop requested")
            cands = self._candidates(method)
            if not cands:
                raise RpcError(-32601, f"{method}: unsupported by every endpoint in the pool")
            # within one attempt, try the candidate endpoints in order
            for url in cands:
                try:
                    j, nbytes = self._once(url, payload)
                    with self._lock:
                        self.calls += 1
                    res = self._interpret(j, method)
                    if check is not None:
                        try:
                            check(res)
                        except TransientError as ce:
                            self._mark(url, False)
                            if self._strike(url, method):
                                log(f"  endpoint excluded: {_short(url)} × {method} (repeated check failures: {ce})", "WARN")
                            last = TransientError(f"{_short(url)}: {ce}")
                            continue
                    self._mark(url, True)
                    self._ok(url, method)
                    if self.sleep_ms:
                        time.sleep(self.sleep_ms / 1000.0)
                    return res, nbytes
                except RateLimited as rl:
                    self._rate_limited(url, rl.retry_after)
                    self._mark(url, False)
                    with self._lock:
                        self.retried += 1
                    last = TransientError(f"{_short(url)}: rate limited {rl}")
                except Unsupported as ue:
                    if self._strike(url, method):
                        log(f"  endpoint excluded: {_short(url)} × {method} ({ue})", "WARN")
                    last = TransientError(f"{_short(url)}: unsupported {ue}")
                except TransientError as te:
                    last = TransientError(f"{_short(url)}: {te}")
                    self._mark(url, False)
                    with self._lock:
                        self.retried += 1
                    time.sleep(0.2)                     # move straight on to another endpoint
            if attempt == self.retries:
                break
            time.sleep(delay + random.uniform(0, delay * 0.3))
            delay *= self.backoff
        raise last if last else TransientError("unknown failure")

    def batch(self, calls, timeout=None):
        """calls: [(method, params)]. One HTTP round trip. Returns [result or None]."""
        payload = [{"jsonrpc": "2.0", "id": i, "method": m, "params": p}
                   for i, (m, p) in enumerate(calls)]
        delay, last = 1.0, None
        for attempt in range(1, self.retries + 1):
            if STOP.is_set():
                raise TransientError("stop requested")
            cands = self._candidates("__batch__")
            if not cands:
                raise RpcError(-32601, "no endpoint in the pool accepts batch requests")
            for url in cands:
                try:
                    arr, nbytes = self._once(url, payload)
                    if isinstance(arr, dict):
                        # gateway that treats the batch as a single call and returns one error (429 etc.)
                        self._interpret(arr, "__batch__")
                        raise Unsupported("batch response is an object")
                    if not isinstance(arr, list):
                        raise TransientError(f"batch response is not a list: {str(arr)[:100]}")
                    out = [None] * len(calls)
                    n_ok, n_revert, other = 0, 0, None
                    for it in arr:
                        if not (isinstance(it, dict) and isinstance(it.get("id"), int)):
                            continue
                        if not (0 <= it["id"] < len(calls)):
                            continue
                        if "result" in it:
                            out[it["id"]] = it["result"]; n_ok += 1
                        elif it.get("error"):
                            msg = str(it["error"].get("message", "")).lower()
                            if any(h in msg for h in RATE_HINTS):
                                raise RateLimited(f"rate limited inside batch: {msg[:60]}")
                            # execution reverted / invalid opcode etc. are normal contract responses → left as None
                            if "revert" in msg or "invalid opcode" in msg or "out of gas" in msg:
                                n_revert += 1
                            else:
                                other = msg
                    # no results at all, and not because of reverts → treat as a gateway failure and retry
                    if n_ok == 0 and calls and n_revert < len(calls):
                        raise TransientError(f"all batch items failed: {other or 'no response'}"[:120])
                    with self._lock:
                        self.calls += len(calls)
                    self._mark(url, True)
                    self._ok(url, "__batch__")
                    return out
                except RateLimited as rl:
                    self._rate_limited(url, rl.retry_after)
                    self._mark(url, False)
                    with self._lock:
                        self.retried += 1
                    last = TransientError(f"{_short(url)}: rate limited {rl}")
                except Unsupported as ue:
                    if self._strike(url, "__batch__"):
                        log(f"  endpoint excluded: {_short(url)} × batch ({ue})", "WARN")
                    last = TransientError(f"{_short(url)}: batch unsupported {ue}")
                except TransientError as te:
                    self._mark(url, False)
                    with self._lock:
                        self.retried += 1
                    last = TransientError(f"{_short(url)}: {te}")
                    time.sleep(0.2)
            if attempt == self.retries:
                raise TransientError(f"batch failed: {last}") from None
            time.sleep(delay + random.uniform(0, delay * 0.3))
            delay *= self.backoff

    def summary(self):
        parts = [f"{_short(u)} ok {s:,}/failed {f:,}" for u, (s, f) in self.per_url.items()
                 if s or f]
        return " · ".join(parts) if parts else "no calls"

class TransientError(RuntimeError):
    pass

class RateLimited(TransientError):
    def __init__(self, msg, retry_after=None):
        super().__init__(msg)
        try:
            self.retry_after = float(retry_after) if retry_after else None
        except ValueError:
            self.retry_after = None

# ─────────────────────────── storage ───────────────────────────

class Store:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        for d in ("data", "state", "logs", "failed"):
            os.makedirs(os.path.join(self.root, d), exist_ok=True)
        self.manifest_path = os.path.join(self.root, "manifest.json")
        self._lock = threading.Lock()

    def progress_path(self, ds):
        return os.path.join(self.root, "state", f"{ds}.progress")

    def done_chunks(self, ds):
        p = self.progress_path(ds)
        if not os.path.exists(p):
            return set()
        with open(p) as f:
            return {line.strip() for line in f if line.strip()}

    def mark_done(self, ds, key):
        with self._lock:
            with open(self.progress_path(ds), "a") as f:
                f.write(key + "\n")

    def chunk_path(self, ds, lo, hi):
        d = os.path.join(self.root, "data", ds)
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, f"{ds}_{lo}_{hi}.jsonl.gz")

    def write_chunk(self, ds, lo, hi, records):
        """Atomic write: write to tmp, then rename."""
        path = self.chunk_path(ds, lo, hi)
        tmp = path + ".tmp"
        h = hashlib.sha256()
        n = 0
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as f:
            for blk, obj in records:
                line = json.dumps({"block": blk, "data": obj},
                                  ensure_ascii=False, separators=(",", ":"))
                f.write(line + "\n")
                h.update(line.encode())
                n += 1
        os.replace(tmp, path)
        return {"path": os.path.relpath(path, self.root), "rows": n,
                "bytes": os.path.getsize(path), "sha256_of_lines": h.hexdigest()}

    def add_manifest(self, ds, key, meta):
        import fcntl
        with self._lock, open(self.manifest_path + ".lock", "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)              # protects read-modify-write across parallel processes
            m = {}
            if os.path.exists(self.manifest_path):
                try:
                    m = json.load(open(self.manifest_path))
                except Exception:
                    m = {}
            m.setdefault("datasets", {}).setdefault(ds, {})[key] = meta
            m["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            tmp = self.manifest_path + ".tmp"
            json.dump(m, open(tmp, "w"), indent=1, ensure_ascii=False)
            os.replace(tmp, self.manifest_path)

    def record_failure(self, ds, block, reason):
        with self._lock:
            p = os.path.join(self.root, "failed", f"{ds}.failures.jsonl")
            with open(p, "a") as f:
                f.write(json.dumps({"block": block, "reason": str(reason)[:300],
                                    "ts": time.time()}) + "\n")

    def free_gb(self):
        st = os.statvfs(self.root)
        return st.f_bavail * st.f_frsize / 1024**3

# ─────────────────────────── collection ───────────────────────────

def fetch_block(rpc, ds, block):
    if ds == "state":
        return fetch_state(rpc, block)
    if ds == "poolbal":
        return fetch_poolbal(rpc, block)
    if ds == "beacon":
        return fetch_beacon(rpc, block)
    method, mk = DATASETS[ds]
    expected_logs = [None]                              # cache for cross-checking empty logs responses (queried at most once per block)
    def check(r):
        verify(ds, block, r)
        if ds == "logs" and r == []:
            # An empty result may be a block without logs or a silent node failure. Decide by the log count in the receipts.
            # A failed check is counted by rpc.call as a failure of that endpoint, which then asks another one.
            if expected_logs[0] is None:
                try:
                    rcpts, _ = rpc.call("eth_getBlockReceipts", [hex(block)],
                                        check=lambda x: verify("receipts", block, x))
                    expected_logs[0] = sum(len(x.get("logs", [])) for x in rcpts)
                except TransientError:
                    ntx, _ = rpc.call("eth_getBlockTransactionCountByNumber", [hex(block)])
                    expected_logs[0] = -1 if (ntx is None or int(ntx, 16) > 0) else 0
            if expected_logs[0] > 0:
                raise TransientError(f"0 logs, but receipts contain {expected_logs[0]} logs: incomplete response")
            if expected_logs[0] < 0:
                raise TransientError("0 logs but the block has txs; receipts unavailable to confirm")
    # Success only if the checks pass (null, block mismatch, empty response, malformed structure). On failure rpc.call moves to another endpoint.
    result, nbytes = rpc.call(method, mk(hex(block)), check=check)
    return result, nbytes

def verify(ds, block, result):
    """Check that the response belongs to the requested block."""
    if result is None:
        raise TransientError("result is null")
    try:
        if ds == "blocks":
            if not isinstance(result, dict):
                raise TransientError("block response is not an object")
            got = int(result["number"], 16)
            if got != block:
                raise TransientError(f"block mismatch: requested {block}, got {got}")
            if not isinstance(result.get("transactions"), list):
                raise TransientError("no transactions field (not a full-tx response)")
        elif ds == "receipts":
            if not isinstance(result, list):
                raise TransientError("receipts response is not a list")
            if result and int(result[0]["blockNumber"], 16) != block:
                raise TransientError("receipts block mismatch")
        elif ds == "state":
            if not isinstance(result, list) or len(result) != len(STATE_TARGETS):
                raise TransientError("state result count mismatch")
        elif ds == "statediff":
            if not isinstance(result, list) or any("stateDiff" not in t for t in result):
                raise TransientError("malformed stateDiff structure")
        elif ds == "fourbyte":
            if not isinstance(result, list) or any(not isinstance(t.get("result"), dict) for t in result):
                raise TransientError("malformed 4byteTracer structure")
        elif ds == "poolbal":
            if not isinstance(result, dict) or len(result.get("pools", [])) != len(POOLBAL_TARGETS):
                raise TransientError("poolbal result count mismatch")
        elif ds == "beacon":
            if not isinstance(result, dict) or int(result.get("exec_block_number", -1)) != block:
                raise TransientError("execution block number of the beacon block does not match")
        elif ds == "logs":
            if not isinstance(result, list):
                raise TransientError("logs response is not a list")
            for lg in (result[0], result[-1]) if result else ():
                if int(lg["blockNumber"], 16) != block:
                    raise TransientError("logs block mismatch")
        elif ds == "traces":
            if not isinstance(result, list):
                raise TransientError("traces response is not a list")
            if result and result[0].get("blockNumber") not in (block, hex(block)):
                raise TransientError("traces block mismatch")
        # calltrace/prestate responses carry no block number, so only the structure is checked
        elif ds in ("calltrace", "prestate"):
            if not isinstance(result, list):
                raise TransientError("not a list")
    except (KeyError, TypeError, ValueError) as e:
        raise TransientError(f"malformed response: {type(e).__name__} {e}") from None

# ─────────────────────────── progress ───────────────────────────

class Progress:
    """Writes overall and per-dataset progress to state/progress.json. Logs a milestone every 10%.

    --status reads only this file, so it can be queried independently of the collector process.
    """
    def __init__(self, store, datasets, nblocks):
        self.path = os.path.join(store.root, "state", "progress_" + "-".join(datasets) + ".json")
        self.t0 = time.time()
        self.total = {ds: nblocks for ds in datasets}
        self.done = {ds: 0 for ds in datasets}
        self.failed = {ds: 0 for ds in datasets}
        self.bytes = {ds: 0 for ds in datasets}
        self.status = {ds: "waiting" for ds in datasets}
        self.last_milestone = -1
        self.partial = {}              # {ds: (done within chunk, chunk size)}
        self._lock = threading.Lock()
        self.pid = os.getpid()
        self.write()

    def set_skipped(self, ds, n):
        """On resume, account for the blocks already done."""
        with self._lock:
            self.done[ds] = n

    def start(self, ds):
        with self._lock:
            self.status[ds] = "running"
        self.write()

    def finish(self, ds, status="done"):
        with self._lock:
            self.status[ds] = status
        self.write()

    def heartbeat(self, ds, in_chunk_done, chunk_len):
        """Record in-chunk progress (not yet checkpointed) in the progress file only."""
        with self._lock:
            self.partial = {ds: (in_chunk_done, chunk_len)}
        self.write()

    def add(self, ds, n_ok, n_fail, nbytes):
        with self._lock:
            self.partial = {}
            self.done[ds] += n_ok + n_fail
            self.failed[ds] += n_fail
            self.bytes[ds] += nbytes
        self.write()
        self._milestone()

    def snapshot(self):
        with self._lock:
            tot = sum(self.total.values())
            done = sum(self.done.values()) + sum(v[0] for v in self.partial.values())
            el = time.time() - self.t0
            rate = done / el if el > 0 else 0
            eta = (tot - done) / rate if rate else None
            return {
                "pid": self.pid,
                "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.t0)),
                "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                "elapsed_sec": round(el, 1),
                "overall": {"done": done, "total": tot,
                            "pct": round(100.0 * done / tot, 2) if tot else 0,
                            "blk_per_sec": round(rate, 2),
                            "eta_min": round(eta / 60, 1) if eta is not None else None},
                "in_chunk": {ds: {"done": v[0], "size": v[1]} for ds, v in self.partial.items()},
                "datasets": {ds: {"status": self.status[ds],
                                  "done": self.done[ds] + self.partial.get(ds, (0, 0))[0],
                                  "total": self.total[ds], "failed": self.failed[ds],
                                  "pct": round(100.0 * (self.done[ds] + self.partial.get(ds, (0, 0))[0])
                                               / self.total[ds], 2) if self.total[ds] else 0,
                                  "gz_mb": round(self.bytes[ds] / 1048576, 1)}
                             for ds in self.total},
            }

    def write(self):
        snap = self.snapshot()
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(snap, f, indent=1, ensure_ascii=False)
        os.replace(tmp, self.path)

    def _milestone(self):
        snap = self.snapshot()
        step = int(snap["overall"]["pct"] // 10) * 10
        if step > self.last_milestone:
            self.last_milestone = step
            o = snap["overall"]
            per = " ".join(f"{ds}:{d['pct']:.0f}%" for ds, d in snap["datasets"].items())
            log(f"[MILESTONE] overall {o['pct']:.1f}% ({o['done']:,}/{o['total']:,} blocks) · "
                f"{o['blk_per_sec']:.1f} blk/s · ETA {o['eta_min'] or 0:,.0f} min · {per}")

def print_status(out_dir):
    """--status: read and print all state/progress*.json files. No RPC calls."""
    import glob as _glob
    d = os.path.join(os.path.abspath(out_dir), "state")
    files = sorted(_glob.glob(os.path.join(d, "progress*.json")), key=os.path.getmtime)
    if not files:
        print(f"no progress files: {d}/progress*.json"); return 1
    for i, p in enumerate(files):
        s = json.load(open(p))
        o = s["overall"]
        alive = False
        try:
            os.kill(s["pid"], 0); alive = True
        except Exception:
            pass
        bar = "█" * int(o["pct"] // 5) + "░" * (20 - int(o["pct"] // 5))
        if i: print()
        print(f"[{os.path.basename(p)}]  PID {s['pid']} {'running' if alive else 'exited'}")
        print(f"  started {s['started']} · updated {s['updated']} · elapsed {s['elapsed_sec']/60:,.1f} min")
        print(f"  overall [{bar}] {o['pct']:.1f}%  {o['done']:,}/{o['total']:,} blocks · "
              f"{o['blk_per_sec']} blk/s · ETA {o['eta_min'] if o['eta_min'] is not None else '-'} min")
        for ds, dd in s["datasets"].items():
            print(f"  {ds:<10} {dd['status']:<3} {dd['pct']:6.1f}%  {dd['done']:>7,}/{dd['total']:<7,} "
                  f"failed {dd['failed']:<4} {dd['gz_mb']:>8,.1f} MB(gz)")
    return 0

def collect_blocks(rpc, store, ds, blocks, workers, chunk_size, min_free_gb, args, prog=None):
    """Collect a per-block dataset. Checkpoints are written only when a chunk completes."""
    chunks = [blocks[i:i + chunk_size] for i in range(0, len(blocks), chunk_size)]
    done = store.done_chunks(ds)
    todo = [c for c in chunks if f"{c[0]}_{c[-1]}" not in done]
    skipped = sum(len(c) for c in chunks) - sum(len(c) for c in todo)
    log(f"[{ds}] {len(chunks)} chunks, {len(todo)} remaining "
        f"(blocks {len(blocks):,}, {chunk_size} per chunk, {skipped:,} blocks already done)")
    if prog:
        prog.set_skipped(ds, skipped); prog.start(ds)

    t_start = time.perf_counter()
    total_rows = total_bytes = 0
    for ci, chunk in enumerate(todo, 1):
        if STOP.is_set():
            log(f"[{ds}] stopped on request. The next run will continue from here.", "WARN")
            if prog: prog.finish(ds, "stopped")
            return
        free = store.free_gb()
        if free < min_free_gb:
            log(f"[{ds}] free disk {free:.1f} GB < minimum {min_free_gb} GB. Stopping.", "ERROR")
            if prog: prog.finish(ds, "disk_full")
            STOP.set(); return

        key = f"{chunk[0]}_{chunk[-1]}"
        t0 = time.perf_counter()
        got, nbytes_sum, failed = {}, 0, []

        last_beat = time.perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(fetch_block, rpc, ds, b): b for b in chunk}
            for fu in as_completed(futs):
                b = futs[fu]
                try:
                    res, nb = fu.result()
                    got[b] = res
                    nbytes_sum += nb
                except Exception as e:
                    failed.append((b, e))
                # heartbeat every 2 minutes so progress is visible within large chunks
                now = time.perf_counter()
                if now - last_beat >= 120:
                    last_beat = now
                    n_done = len(got) + len(failed)
                    r = n_done / (now - t0)
                    log(f"[{ds}]   chunk {key} progress {n_done}/{len(chunk)} · {r:.2f} blk/s · "
                        f"ETA for this chunk {(len(chunk)-n_done)/r/60 if r else 0:,.0f} min"
                        + (f" · failed {len(failed)}" if failed else ""))
                    if prog: prog.heartbeat(ds, n_done, len(chunk))

        for b, e in failed:
            if "stop requested" not in str(e):           # a requested stop is not recorded as a failure
                store.record_failure(ds, b, e)
        if failed and not args.allow_gaps:
            log(f"[{ds}] chunk {key}: {len(failed)} blocks failed. "
                f"Without --allow-gaps this chunk is not marked as done.", "ERROR")

        records = [(b, got[b]) for b in chunk if b in got]
        meta = store.write_chunk(ds, chunk[0], chunk[-1], records)
        meta.update({"requested": len(chunk), "failed": len(failed),
                     "raw_bytes": nbytes_sum, "sec": round(time.perf_counter() - t0, 1)})
        store.add_manifest(ds, key, meta)
        if not failed or args.allow_gaps:
            store.mark_done(ds, key)

        total_rows += meta["rows"]; total_bytes += meta["bytes"]
        el = time.perf_counter() - t_start
        rate = total_rows / el if el else 0
        left = sum(len(c) for c in todo[ci:])
        eta = left / rate / 60 if rate else 0
        done_blocks = skipped + sum(len(c) for c in todo[:ci])
        pct = 100.0 * done_blocks / len(blocks) if blocks else 100.0
        log(f"[{ds}] {ci}/{len(todo)} ({pct:.1f}%) {key} · {meta['rows']} rows "
            f"· {meta['bytes']/1048576:.1f} MB · {meta['sec']}s "
            f"· {rate:.1f} blk/s · ETA {eta:,.0f} min"
            + (f" · failed {len(failed)}" if failed else ""))
        if prog:
            # If blocks failed and --allow-gaps is off, the chunk stays incomplete, but the blocks
            # processed in this run are still counted so that progress reaches 100%.
            prog.add(ds, meta["rows"], len(failed), meta["bytes"])

    log(f"[{ds}] done. Total {total_rows:,} rows / {total_bytes/1024**3:.2f} GB (compressed)")
    if prog: prog.finish(ds)

# ── contract metadata (state queries) ──

def scan_addresses(store, log_, force=False):
    """Extract addresses from the collected logs (full set, preferred) or receipts and cache them in state/addresses.json.

    Returns a dict:
      pools    {addr: {"kind": univ2|univ3|univ4, "swaps": n}}   addresses that emitted swap events
      tokens   {addr: n}                                          addresses that emitted ERC-20 Transfer
      emitters {addr: n}                                          all addresses that emitted logs
      source   "logs" | "receipts", files n
    """
    cache = os.path.join(store.root, "state", "addresses.json")
    if os.path.exists(cache) and not force:
        c = json.load(open(cache))
        log_(f"[scan] using cache {os.path.relpath(cache, store.root)} · source {c['source']} "
             f"{c['files']} files · pools {len(c['pools']):,} · tokens {len(c['tokens']):,} · log emitters {len(c['emitters']):,}")
        return c
    d_logs = os.path.join(store.root, "data", "logs")
    d_rcpt = os.path.join(store.root, "data", "receipts")
    if os.path.isdir(d_logs) and os.listdir(d_logs):
        d, source = d_logs, "logs"
    elif os.path.isdir(d_rcpt) and os.listdir(d_rcpt):
        d, source = d_rcpt, "receipts"
    else:
        raise SystemExit("logs or receipts are required first: run --datasets logs first.")
    pools, tokens, emitters = {}, {}, {}
    files = sorted(f for f in os.listdir(d) if f.endswith(".jsonl.gz"))
    def take(lg):
        a = lg["address"].lower()
        emitters[a] = emitters.get(a, 0) + 1
        t0 = lg["topics"][0] if lg["topics"] else None
        if t0 in SWAP_TOPICS:
            p = pools.setdefault(a, {"kind": SWAP_TOPICS[t0], "swaps": 0}); p["swaps"] += 1
        elif t0 == TRANSFER_TOPIC and len(lg["topics"]) == 3:      # ERC-20 (ERC-721 has 4 topics)
            tokens[a] = tokens.get(a, 0) + 1
    for i, fn in enumerate(files, 1):
        with gzip.open(os.path.join(d, fn), "rt") as f:
            for line in f:
                data = json.loads(line)["data"]
                if source == "logs":
                    for lg in data: take(lg)
                else:
                    for r in data:
                        for lg in r.get("logs", []): take(lg)
        if i % 10 == 0 or i == len(files):
            log_(f"[scan] {source} scan {i}/{len(files)} · pools {len(pools):,} · tokens {len(tokens):,} · log emitters {len(emitters):,}")
    c = {"source": source, "files": len(files), "scanned": time.strftime("%Y-%m-%dT%H:%M:%S"),
         "pools": pools, "tokens": tokens, "emitters": emitters}
    tmp = cache + ".tmp"; json.dump(c, open(tmp, "w")); os.replace(tmp, cache)
    log_(f"[scan] cache saved → {os.path.relpath(cache, store.root)}")
    return c

def collect_contracts(rpc, store, block, batch_size, args):
    sc = scan_addresses(store, log, force=args.rescan)
    pools = set(sc["pools"])
    if args.pools_only:
        targets = sorted(pools)
    elif args.all_emitters:
        targets = sorted(pools | set(sc["emitters"]))
    else:
        targets = sorted(pools | set(sc["tokens"]))      # default: pools + ERC-20 tokens
    out_path = os.path.join(store.root, "data", "contracts.jsonl.gz")
    seen = set()
    if os.path.exists(out_path) and args.resume:
        with gzip.open(out_path, "rt") as f:
            for line in f:
                try: seen.add(json.loads(line)["address"])
                except Exception: pass
        log(f"[contracts] resume: {len(seen):,} already done")
    todo = [a for a in targets if a not in seen]
    log(f"[contracts] targets {len(targets):,} · remaining {len(todo):,} · block {block:,} snapshot")

    blk = hex(block)
    fields = ["token0", "token1", "symbol", "decimals", "name", "totalSupply"]
    mode = "at" if seen else "wt"
    t0 = time.perf_counter()
    with gzip.open(out_path, mode, encoding="utf-8", compresslevel=6) as fo:
        for i in range(0, len(todo), batch_size):
            if STOP.is_set():
                log("[contracts] stopped on request.", "WARN"); break
            grp = todo[i:i + batch_size]
            calls = [("eth_call", [{"to": a, "data": SEL[fl]}, blk])
                     for a in grp for fl in fields]
            try:
                res = rpc.batch(calls)
            except TransientError as e:
                for a in grp: store.record_failure("contracts", a, e)
                log(f"[contracts] batch failed {i}: {e}", "ERROR")
                continue
            for k, a in enumerate(grp):
                vals = res[k * len(fields):(k + 1) * len(fields)]
                rec = {"address": a, "block": block,
                       "is_pool_candidate": a in pools,
                       "pool_kind": sc["pools"].get(a, {}).get("kind"),
                       "swaps_w26": sc["pools"].get(a, {}).get("swaps", 0),
                       "transfers_w26": sc["tokens"].get(a, 0)}
                for fl, v in zip(fields, vals):
                    rec[fl] = decode(fl, v)
                    rec[fl + "_raw"] = v if (v is None or len(v) <= 2 + 64 * 8) else v[:2 + 64 * 8] + "...(truncated)"
                fo.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n = i + len(grp)
            el = time.perf_counter() - t0
            log(f"[contracts] {n:,}/{len(todo):,} · {n/el:.0f} addr/s · "
                f"ETA {(len(todo)-n)/max(n/el,1e-9)/60:,.0f} min")
    log(f"[contracts] done → {os.path.relpath(out_path, store.root)}")

# ── state snapshots (state) ──

def build_state_targets(store, args):
    """Target addresses for the state dataset: the --state-addresses file if given, otherwise the top N pools by swap count."""
    if args.state_addresses:
        targets = []
        for line in open(os.path.expanduser(args.state_addresses)):
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            targets.append({"address": parts[0].lower(),
                            "kind": parts[1] if len(parts) > 1 else "other", "swaps": None})
        log(f"[state] target address file {args.state_addresses}: {len(targets):,} addresses")
        return targets
    sc = scan_addresses(store, log, force=args.rescan)
    ranked = sorted(sc["pools"].items(), key=lambda kv: -kv[1]["swaps"])[:args.state_top]
    targets = [{"address": a, "kind": p["kind"], "swaps": p["swaps"]} for a, p in ranked]
    kinds = {}
    for t in targets: kinds[t["kind"]] = kinds.get(t["kind"], 0) + 1
    log(f"[state] targets: top {len(targets):,} pools by swap count {kinds} · "
        f"min {targets[-1]['swaps'] if targets else 0} swaps")
    return targets

def fetch_state(rpc, block):
    """For one block, query balance / storage / call of every target address in batches."""
    blk = hex(block)
    calls, index = [], []                                     # index: (addr_i, field)
    for i, t in enumerate(STATE_TARGETS):
        a = t["address"]
        calls.append(("eth_getBalance", [a, blk])); index.append((i, "balance"))
        for sl in STATE_SLOTS:
            calls.append(("eth_getStorageAt", [a, sl, blk])); index.append((i, "storage:" + sl))
        for name, sel in POOL_CALLS.get(t["kind"], {}).items():
            calls.append(("eth_call", [{"to": a, "data": sel}, blk])); index.append((i, "call:" + name))
    out = [{"address": t["address"], "kind": t["kind"], "balance": None, "storage": {}, "calls": {}}
           for t in STATE_TARGETS]
    nbytes = 0
    bs = max(1, STATE_BATCH)
    for s0 in range(0, len(calls), bs):
        res = rpc.batch(calls[s0:s0 + bs])
        for (i, field), v in zip(index[s0:s0 + bs], res):
            if v is not None:
                nbytes += len(v)
            if field == "balance":
                out[i]["balance"] = v
            elif field.startswith("storage:"):
                out[i]["storage"][field[8:]] = v
            else:
                out[i]["calls"][field[5:]] = v                # eth_call may be None on revert
    # balance / storage must always have a value on an archive node.
    # If individual items in a batch come back empty (gateway-internal errors), re-query only those items, up to 3 times.
    for _retry in range(3):
        miss_idx = [k for k, (i, field) in enumerate(index)
                    if (field == "balance" and out[i]["balance"] is None)
                    or (field.startswith("storage:") and out[i]["storage"].get(field[8:]) is None)]
        if not miss_idx:
            break
        time.sleep(1.0 + _retry)
        res = rpc.batch([calls[k] for k in miss_idx])
        for k, v in zip(miss_idx, res):
            i, field = index[k]
            if v is None:
                continue
            nbytes += len(v)
            if field == "balance":
                out[i]["balance"] = v
            else:
                out[i]["storage"][field[8:]] = v
    miss = [(o["address"], k) for o in out
            for k, v in [("balance", o["balance"])] + list(o["storage"].items()) if v is None]
    if miss:
        raise TransientError(f"missing state values: {len(miss)} (e.g. {miss[0]})")
    return out, nbytes

STATE_BATCH = 100

# ── pool token balance and supply time series (poolbal) ──

def build_poolbal_targets(store, args):
    """State target pools (top N) with known token0/token1 → balanceOf targets. Requires contracts.jsonl.gz."""
    cpath = os.path.join(store.root, "data", "contracts.jsonl.gz")
    if not os.path.exists(cpath):
        raise SystemExit("poolbal: data/contracts.jsonl.gz is required (run --datasets contracts first).")
    meta = {}
    with gzip.open(cpath, "rt") as f:
        for line in f:
            r = json.loads(line); meta[r["address"]] = r
    st = build_state_targets(store, args)
    targets, tokens = [], []
    for t in st:
        m = meta.get(t["address"], {})
        t0, t1 = m.get("token0"), m.get("token1")
        if t0 and t1:
            targets.append({"address": t["address"], "kind": t["kind"], "token0": t0.lower(), "token1": t1.lower()})
            for tk in (t0.lower(), t1.lower()):
                if tk not in tokens: tokens.append(tk)
    log(f"[poolbal] target pools {len(targets):,} (token0/token1 known) · tokens {len(tokens):,} · "
        f"calls per block {2*len(targets)+len(tokens):,}")
    return targets, tokens

def fetch_poolbal(rpc, block):
    blk = hex(block)
    calls, index = [], []
    for i, t in enumerate(POOLBAL_TARGETS):
        pad = "0" * 24 + t["address"][2:]
        calls.append(("eth_call", [{"to": t["token0"], "data": SEL["balanceOf"] + pad}, blk])); index.append(("p", i, "bal0"))
        calls.append(("eth_call", [{"to": t["token1"], "data": SEL["balanceOf"] + pad}, blk])); index.append(("p", i, "bal1"))
    for j, tk in enumerate(POOLBAL_TOKENS):
        calls.append(("eth_call", [{"to": tk, "data": SEL["totalSupply"]}, blk])); index.append(("t", j, "supply"))
    pools = [{"address": t["address"], "token0": t["token0"], "token1": t["token1"], "bal0": None, "bal1": None}
             for t in POOLBAL_TARGETS]
    supply = {tk: None for tk in POOLBAL_TOKENS}
    nbytes = 0
    def put(k, v):
        kind, i, fld = index[k]
        if kind == "p": pools[i][fld] = v
        else: supply[POOLBAL_TOKENS[i]] = v
    bs = max(1, STATE_BATCH)
    for s0 in range(0, len(calls), bs):
        res = rpc.batch(calls[s0:s0 + bs])
        for k, v in enumerate(res, start=s0):
            if v is not None: nbytes += len(v); put(k, v)
    # Re-query only empty items, up to 3 times (eth_call can be None due to a revert; such items stay None)
    for _retry in range(3):
        miss = [k for k, (kind, i, fld) in enumerate(index)
                if (kind == "p" and pools[i][fld] is None) or (kind == "t" and supply[POOLBAL_TOKENS[i]] is None)]
        if not miss: break
        time.sleep(1.0 + _retry)
        res = rpc.batch([calls[k] for k in miss])
        for k, v in zip(miss, res):
            if v is not None: nbytes += len(v); put(k, v)
    return {"pools": pools, "supply": supply}, nbytes

# ── beacon blocks (beacon) ──

def _http_get_json(url, timeout=120):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data, status = r.read(), r.status
    except urllib.error.HTTPError as e:
        data, status = e.read(), e.code
        if status == 404:
            return None, 0
        if status == 429:
            raise RateLimited("HTTP 429", e.headers.get("Retry-After"))
    except (urllib.error.URLError, socket.timeout, ConnectionError, OSError, http.client.HTTPException) as e:
        raise TransientError(f"connection failed: {type(e).__name__} {str(e)[:60]}") from None
    if status != 200:
        raise TransientError(f"HTTP {status} {data[:80]!r}")
    try:
        return json.loads(data), len(data)
    except json.JSONDecodeError:
        raise TransientError("beacon response is not JSON") from None

def fetch_beacon(rpc, block):
    """Block timestamp → slot → beacon block. The raw transaction list of the execution payload is dropped (count only)."""
    hdr, n1 = rpc.call("eth_getBlockByNumber", [hex(block), False])
    if not hdr:
        raise TransientError("no header")
    slot = (int(hdr["timestamp"], 16) - GENESIS_TS) // 12
    if not BEACON_URLS:
        raise RpcError(-1, "no beacon API URL (token required)")
    delay, last = 1.0, None
    for attempt in range(1, rpc.retries + 1):
        if STOP.is_set():
            raise TransientError("stop requested")
        base = BEACON_URLS[(block + attempt) % len(BEACON_URLS)]
        try:
            j, n2 = _http_get_json(f"{base}/eth/v2/beacon/blocks/{slot}")
            break
        except TransientError as te:
            last = te
            time.sleep(delay + random.uniform(0, delay * 0.3)); delay *= rpc.backoff
    else:
        raise last or TransientError("beacon query failed")
    if j is None:
        raise TransientError(f"no beacon block at slot {slot} (execution block exists)")
    msg = j["data"]["message"]
    ep = msg["body"].get("execution_payload", {})
    txs = ep.pop("transactions", [])
    out = {"slot": int(msg["slot"]), "proposer_index": int(msg["proposer_index"]),
           "exec_block_number": int(ep.get("block_number", -1)), "exec_block_hash": ep.get("block_hash"),
           "exec_tx_count": len(txs), "version": j.get("version"),
           "finalized": j.get("finalized"), "message": msg, "signature": j["data"].get("signature")}
    if hdr.get("hash") and ep.get("block_hash") and hdr["hash"].lower() != ep["block_hash"].lower():
        raise TransientError("beacon execution payload hash differs from the execution block hash")
    return out, n1 + n2

# ── account snapshots (accounts, per address) ──

def collect_accounts(rpc, store, batch_size, args):
    """code / nonce / balance of all pool + ERC-20 token addresses at the block just before W26 starts and at its last block."""
    sc = scan_addresses(store, log, force=args.rescan)
    targets = sorted(set(sc["pools"]) | set(sc["tokens"]))
    if args.all_emitters:
        targets = sorted(set(targets) | set(sc["emitters"]))
    blocks = [RUN_LO - 1, RUN_HI]
    out_path = os.path.join(store.root, "data", "accounts.jsonl.gz")
    seen = set()
    if os.path.exists(out_path) and args.resume:
        with gzip.open(out_path, "rt") as f:
            for line in f:
                try: seen.add(json.loads(line)["address"])
                except Exception: pass
        log(f"[accounts] resume: {len(seen):,} already done")
    todo = [a for a in targets if a not in seen]
    log(f"[accounts] targets {len(targets):,} · remaining {len(todo):,} · blocks {blocks}")
    fields = ["code", "nonce", "balance"]
    mode = "at" if seen else "wt"
    t0 = time.perf_counter()
    with gzip.open(out_path, mode, encoding="utf-8", compresslevel=6) as fo:
        for i in range(0, len(todo), batch_size):
            if STOP.is_set():
                log("[accounts] stopped on request.", "WARN"); break
            grp = todo[i:i + batch_size]
            calls = []
            for a in grp:
                for b in blocks:
                    calls += [("eth_getCode", [a, hex(b)]), ("eth_getTransactionCount", [a, hex(b)]),
                              ("eth_getBalance", [a, hex(b)])]
            try:
                res = rpc.batch(calls)
            except TransientError as e:
                for a in grp: store.record_failure("accounts", a, e)
                log(f"[accounts] batch failed {i}: {e}", "ERROR"); continue
            per = len(blocks) * len(fields)
            # re-query only the items that come back empty inside a batch, up to 3 times
            for _retry in range(3):
                miss = [k for k, v in enumerate(res) if v is None]
                if not miss: break
                time.sleep(1.0 + _retry)
                try:
                    again = rpc.batch([calls[k] for k in miss])
                except TransientError:
                    continue
                for k, v in zip(miss, again):
                    if v is not None: res[k] = v
            for k, a in enumerate(grp):
                vals = res[k * per:(k + 1) * per]
                if any(v is None for v in vals):
                    store.record_failure("accounts", a, "missing values"); continue
                rec = {"address": a, "is_pool_candidate": a in sc["pools"],
                       "pool_kind": sc["pools"].get(a, {}).get("kind"), "transfers_w26": sc["tokens"].get(a, 0)}
                snaps = {}
                for bi, b in enumerate(blocks):
                    code, nonce, bal = vals[bi * 3:(bi + 1) * 3]
                    raw = bytes.fromhex(code[2:]) if code and code != "0x" else b""
                    snap = {"block": b, "nonce": int(nonce, 16), "balance": str(int(bal, 16)),
                            "code_size": len(raw), "code_sha256": hashlib.sha256(raw).hexdigest() if raw else None,
                            "is_7702_delegation": raw[:3] == b"\xef\x01\x00",
                            "delegate": ("0x" + raw[3:23].hex()) if raw[:3] == b"\xef\x01\x00" and len(raw) >= 23 else None}
                    snaps[b] = (snap, code)
                start, end = snaps[blocks[0]], snaps[blocks[-1]]
                rec["start"], rec["end"] = start[0], dict(end[0])
                rec["end"]["code"] = end[1]                       # raw code at the end block
                rec["code_changed"] = start[0]["code_sha256"] != end[0]["code_sha256"]
                if rec["code_changed"]:
                    rec["start"]["code"] = start[1]                # keep the start code only if it changed
                fo.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n = i + len(grp); el = time.perf_counter() - t0
            if (i // batch_size) % 20 == 0 or n == len(todo):
                log(f"[accounts] {n:,}/{len(todo):,} · {n/el:.0f} addr/s · ETA {(len(todo)-n)/max(n/el,1e-9)/60:,.0f} min")
    log(f"[accounts] done → {os.path.relpath(out_path, store.root)}")

def decode(field, word):
    if not word or word == "0x":
        return None
    try:
        if field in ("token0", "token1"):
            return "0x" + word[-40:]
        if field in ("decimals",):
            if len(word) != 66:                 # uint8 is exactly one word (32 bytes)
                return None
            v = int(word, 16)
            return v if v <= 255 else None
        if field in ("totalSupply",):
            if len(word) != 66:                 # not a single uint256 word → non-standard response
                return None
            return str(int(word, 16))          # uint256 as a string (preserves precision)
        if field in ("symbol", "name"):
            h = word[2:]
            if len(h) >= 128:                   # dynamic string
                n = int(h[64:128], 16)
                if 0 < n <= 256:
                    return bytes.fromhex(h[128:128 + n * 2]).decode("utf8", "replace")
            b = bytes.fromhex(h[:64]).rstrip(b"\x00")   # bytes32 style (MKR etc.)
            return b.decode("utf8", "replace") or None
    except Exception:
        return None
    return None

# ─────────────────────────── entry point ───────────────────────────

def load_tokens(args):
    """API keys from CHAINQA_ARCHIVE_TOKEN (comma/space separated). None: [] (public pool mode).

    Keys are read from the environment only (never from the command line, where `ps` would expose them).
    """
    if args.no_token:
        return []
    raw = os.environ.get("CHAINQA_ARCHIVE_TOKEN", "").replace(",", " ").split()
    toks = []
    for t in raw:
        t = t.strip()
        if t and t not in toks:
            toks.append(t)
    bad = [t for t in toks if len(t) != 64]
    if bad:
        raise SystemExit(f"tokens with length != 64: {len(bad)} (e.g. length {len(bad[0])}). "
                         f"Check CHAINQA_ARCHIVE_TOKEN. To use only the public pool, pass --no-token")
    return toks

def preflight(rpc, datasets):
    """Check reachability and access level by layer. Only the items needed by the requested datasets are required."""
    W26_START = RUN_LO                                # check block = first block of the run range
    need_trace = "traces" in datasets
    need_debug = bool({"calltrace", "prestate"} & set(datasets))
    need_state = bool({"contracts", "state", "poolbal", "accounts"} & set(datasets))
    need_trace = need_trace or "statediff" in datasets
    need_debug = need_debug or "fourbyte" in datasets
    checks = [
        ("JSON-RPC",   "eth_blockNumber", [], True),
        ("block",       "eth_getBlockByNumber", [hex(W26_START), False], True),
        ("receipts",    "eth_getBlockReceipts", [hex(W26_START)], "receipts" in datasets),
        ("logs",        "eth_getLogs", [{"fromBlock": hex(W26_START), "toBlock": hex(W26_START)}],
            "logs" in datasets),
        ("archive state", "eth_getBalance",
            ["0xdAC17F958D2ee523a2206206994597C13D831ec7", hex(W26_START)], need_state),
        ("trace_block", "trace_block", [hex(W26_START)], need_trace),
        ("debug_trace", "debug_traceBlockByNumber",
            [hex(W26_START), {"tracer": "callTracer"}], need_debug),
    ]
    ok = True
    for name, m, p, required in checks:
        try:
            r, nb = rpc.call(m, p)
            extra = f" ({len(r):,} items, {nb/1024:,.0f} KB)" if isinstance(r, list) else ""
            log(f"  {name:<14} OK{extra}")
        except Exception as e:
            if required:
                log(f"  {name:<14} FAILED {e}", "ERROR")
                ok = False
            else:
                log(f"  {name:<14} unavailable (not needed for this run) {str(e)[:80]}", "WARN")
    return ok

def estimate(datasets, nblocks):
    lines, total = [], 0.0
    for ds in datasets:
        if ds not in KB_PER_BLOCK:
            continue
        gb = KB_PER_BLOCK[ds] * nblocks / 1024**2
        total += gb
        lines.append(f"  {ds:<11} raw {gb:>8,.1f} GB  →  about {gb/6:>6,.1f} GB after gzip")
    return lines, total

def main():
    ap = argparse.ArgumentParser(
        description="W26 archive RPC collector",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--datasets", default="receipts",
        help=f"comma-separated. {','.join(ALL_DATASETS)} or all (default: receipts)")
    ap.add_argument("--out", default="./w26_dump", help="output directory")
    ap.add_argument("--blocks", default=None, help="override the range as 'A-B' (default: all of W26)")
    ap.add_argument("--sample", type=int, default=0, help="randomly sample only N blocks from the range")
    ap.add_argument("--seed", type=int, default=42, help="seed for a reproducible --sample")
    ap.add_argument("--limit", type=int, default=0, help="only the first N blocks (for test runs)")
    ap.add_argument("--workers", type=int, default=8, help="number of concurrent requests")
    ap.add_argument("--chunk", type=int, default=500, help="blocks per checkpoint chunk")
    ap.add_argument("--batch-size", type=int, default=100,
        help="contracts: number of addresses per HTTP round trip")
    ap.add_argument("--contracts-block", type=int, default=None,
        help="contracts: block at which to query state (default: last block of the run range)")
    ap.add_argument("--week", default="w26", choices=sorted(WEEKS),
        help="collection window (default w26). --blocks takes precedence if given")
    ap.add_argument("--pools-only", action="store_true",
        help="contracts: only addresses that emitted AMM swap logs")
    ap.add_argument("--all-emitters", action="store_true",
        help="contracts: all addresses that emitted logs (default: pools + ERC-20 tokens)")
    ap.add_argument("--rescan", action="store_true",
        help="ignore the state/addresses.json cache and rescan logs/receipts")
    ap.add_argument("--state-top", type=int, default=200,
        help="state: target the top N pools by swap count (default 200)")
    ap.add_argument("--state-addresses", default=None,
        help="state: target address file (one 'address [univ2|univ3|univ4|other]' per line). Overrides --state-top")
    ap.add_argument("--state-slots", default="0x0,0x8",
        help="state: eth_getStorageAt slots (comma-separated, default 0x0,0x8)")
    ap.add_argument("--retries", type=int, default=5)
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--sleep-ms", type=int, default=0, help="delay between calls (politeness throttle)")
    ap.add_argument("--min-free-gb", type=float, default=20.0, help="minimum free disk space")
    ap.add_argument("--allow-gaps", action="store_true",
        help="mark a chunk as done even if some blocks failed (default: leave it for retry)")
    ap.add_argument("--resume", action="store_true", help="(default behavior) skip completed chunks")
    ap.add_argument("--no-token", action="store_true", help="use only the public pool even if a token is set")
    ap.add_argument("--endpoints", default=None,
        help="comma-separated list of RPC URLs; used instead of the default public pool (token URLs are prepended)")
    ap.add_argument("--check", action="store_true", help="check reachability and exit")
    ap.add_argument("--status", action="store_true",
        help="print progress from state/progress.json and exit (no RPC calls)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan only")
    ap.add_argument("--yes", "-y", action="store_true", help="skip the size-warning confirmation")
    args = ap.parse_args()

    if args.status:
        raise SystemExit(print_status(args.out))

    req = [d.strip() for d in args.datasets.split(",") if d.strip()]
    if "all" in req:
        req = ALL_DATASETS
    for d in req:
        if d not in ALL_DATASETS:
            raise SystemExit(f"unknown dataset: {d}. Available: {ALL_DATASETS}")

    tokens = load_tokens(args)
    urls = ([u.strip() for u in args.endpoints.split(",") if u.strip()]
            if args.endpoints else list(PUBLIC_POOL))
    if tokens:
        # token URLs go first in the pool (spread round-robin); the free publicnode endpoint is removed
        urls = [f"https://{RPC_HOST}/{t}" for t in tokens] + [u for u in urls if RPC_HOST not in u]

    store = Store(args.out)
    global log
    log = Log(os.path.join(store.root, "logs", "collect.log"))

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *a: (STOP.set(),
            log("stop signal received. Finishing the current chunk, then exiting.", "WARN")))

    rpc = Rpc(urls, timeout=args.timeout, retries=args.retries, sleep_ms=args.sleep_ms)

    log("=" * 64)
    log(f"W26 collector start · PID {os.getpid()}")
    if tokens:
        log(f"tokens: {len(tokens)}, publicnode first · output {store.root}")
    else:
        log(f"no token → public pool mode · output {store.root}")
    log(f"endpoints ({len(urls)}): " +", ".join(_short(u) for u in urls))
    lo, hi = WEEKS[args.week]
    if args.blocks:
        lo, hi = (int(x) for x in args.blocks.split("-"))
    global RUN_LO, RUN_HI
    RUN_LO, RUN_HI = lo, hi
    if args.contracts_block is None:
        args.contracts_block = hi
    log(f"window {args.week}: {lo:,} ~ {hi:,}")
    log("preflight check")
    if not preflight(rpc, req):
        raise SystemExit("preflight check failed. Fix the errors above first.")
    if args.check:
        log("--check given, exiting here."); return

    blocks = list(range(lo, hi + 1))
    if args.sample:
        random.Random(args.seed).shuffle(blocks)
        blocks = sorted(blocks[:args.sample])
        log(f"random sample of {len(blocks):,} blocks (seed={args.seed})")
        # save the sample list so that the BigQuery comparison can pick the same blocks
        sp = os.path.join(store.root, "state", f"sample_blocks_seed{args.seed}_n{len(blocks)}.json")
        json.dump({"range": [lo, hi], "seed": args.seed, "n": len(blocks), "blocks": blocks},
                  open(sp, "w"))
        log(f"sample block list → {os.path.relpath(sp, store.root)}")
    if args.limit:
        blocks = blocks[:args.limit]

    log(f"range {blocks[0]:,} ~ {blocks[-1]:,} · {len(blocks):,} blocks")
    log(f"datasets {req} · concurrency {args.workers} · chunk {args.chunk}")
    est_lines, est_total = estimate(req, len(blocks))
    for l in est_lines:
        log(l)
    log(f"free disk {store.free_gb():,.1f} GB")

    if est_total / 6 > store.free_gb() - args.min_free_gb:
        log("estimated compressed size exceeds free disk space. Reduce the datasets.", "ERROR")
        if not args.yes:
            raise SystemExit(1)
    if est_total > 50 and not args.yes and not args.dry_run:
        ans = input(f"\nabout {est_total:,.0f} GB raw. Continue? [y/N] ")
        if ans.strip().lower() not in ("y", "yes"):
            raise SystemExit("cancelled.")

    if args.dry_run:
        log("--dry-run given, no data will be collected."); return

    global STATE_TARGETS, STATE_SLOTS, STATE_BATCH, POOLBAL_TARGETS, POOLBAL_TOKENS, BEACON_URLS
    if "state" in req:
        STATE_TARGETS = build_state_targets(store, args)
        STATE_SLOTS = [x.strip() for x in args.state_slots.split(",") if x.strip()]
        STATE_BATCH = args.batch_size
        if not STATE_TARGETS:
            raise SystemExit("state: no target addresses.")
        per_blk = sum(1 + len(STATE_SLOTS) + len(POOL_CALLS.get(t["kind"], {})) for t in STATE_TARGETS)
        log(f"[state] {per_blk:,} calls per block (batch {STATE_BATCH}) · slots {STATE_SLOTS} · "
            f"total {per_blk * len(blocks):,} calls")
        json.dump({"blocks": blocks, "slots": STATE_SLOTS, "targets": STATE_TARGETS},
                  open(os.path.join(store.root, "state", "state_targets.json"), "w"))

    if "poolbal" in req:
        POOLBAL_TARGETS, POOLBAL_TOKENS = build_poolbal_targets(store, args)
        STATE_BATCH = args.batch_size
        if not POOLBAL_TARGETS:
            raise SystemExit("poolbal: no target pools.")
        json.dump({"blocks": blocks, "pools": POOLBAL_TARGETS, "tokens": POOLBAL_TOKENS},
                  open(os.path.join(store.root, "state", "poolbal_targets.json"), "w"))
    if "beacon" in req:
        BEACON_URLS = [f"https://ethereum-beacon-api.publicnode.com/{t}" for t in tokens]
        if not BEACON_URLS:
            raise SystemExit("beacon: a PublicNode token is required.")

    block_dsets = [d for d in req if d not in ("contracts", "accounts")]
    prog = Progress(store, block_dsets, len(blocks)) if block_dsets else None
    if prog:
        log(f"progress file {prog.path}  (query: python3 {os.path.basename(sys.argv[0])} "
            f"--status --out {args.out})")

    t0 = time.perf_counter()
    for ds in req:
        if STOP.is_set():
            break
        if ds == "contracts":
            collect_contracts(rpc, store, args.contracts_block, args.batch_size, args)
        elif ds == "accounts":
            collect_accounts(rpc, store, args.batch_size, args)
        else:
            collect_blocks(rpc, store, ds, blocks, args.workers,
                           args.chunk, args.min_free_gb, args, prog)

    el = time.perf_counter() - t0
    log(f"finished · elapsed {el/60:,.1f} min · RPC calls {rpc.calls:,} · retries {rpc.retried:,}")
    log(f"per endpoint: {rpc.summary()}")
    if rpc.unsupported:
        log("pairs excluded as unsupported: " + ", ".join(
            f"{_short(u)}×{m}" for u, m in sorted(rpc.unsupported)))
    log(f"manifest {store.manifest_path}")
    fails = [f for f in os.listdir(os.path.join(store.root, "failed"))]
    if fails:
        log(f"failure records: {fails}. Re-running the same command retries those chunks.", "WARN")

if __name__ == "__main__":
    main()
