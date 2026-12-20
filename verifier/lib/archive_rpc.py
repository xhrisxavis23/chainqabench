# -*- coding: utf-8 -*-
"""Archive-node eth_call for absolute balance anchors.

A ledger sum of Transfer events is not guaranteed to equal the change in holdings (rebasing tokens,
WETH Deposit/Withdrawal, ERC-6909 claims). The verifier therefore reads balanceOf at the window
boundaries directly from an archive node.

Only public endpoints are used (configurable with CHAINQA_ARCHIVE_RPC); no API token is needed.
Requests are sent with curl. Endpoints are tried in order, twice, and the first non-empty result wins.
"""
import json
import subprocess
import time

from . import config

BALANCEOF = "0x70a08231"
ENDPOINTS = list(config.ARCHIVE_RPC)


def _rpc(url, payload, timeout=30):
    r = subprocess.run(["curl", "-s", "--max-time", str(timeout),
                        "-H", "content-type: application/json",
                        "-d", json.dumps(payload), url],
                       capture_output=True, text=True)
    try:
        j = json.loads(r.stdout)
    except Exception:
        return None
    return j.get("result")


def call(payload, endpoints=None, tries=2):
    """Return the raw JSON-RPC result, or None when no endpoint answered with a non-empty value."""
    eps = ENDPOINTS if endpoints is None else endpoints
    for _ in range(tries):
        for u in eps:
            v = _rpc(u, payload)
            if v not in (None, "0x"):
                return v
        time.sleep(0.4)
    return None


def eth_call(to, data, block):
    return call({"jsonrpc": "2.0", "id": 1, "method": "eth_call",
                 "params": [{"to": to, "data": data}, hex(block)]})
