# -*- coding: utf-8 -*-
"""Shared by all task modules: data access re-exports, a per-run memo, and the event/function
signatures fixed by the rulebooks. No verdict logic lives here.

Independence rules for the task modules:
  - never import answer-generation code or use released reference values or answer prose;
  - recompute everything from the raw parquet / RPC data;
  - write event signatures out as strings and hash them with keccak here instead of copying topic constants.
Task modules do not import one another; they only share this package.
"""
from fractions import Fraction

from .chain import (con, rows, one, topic0, words, u256, LOGS, TXS, XFERS, TRACES, CONTRACTS, BLOCKS,
                    ZERO, WETH, FIRST_BLOCK, LAST_BLOCK)
from . import config

# ── Signatures fixed by the rulebooks ───────────────────────────────────
VENUE_SIG = {                                         # swap surface (T3, T4)
    "univ2":     "Swap(address,uint256,uint256,uint256,uint256,address)",
    "univ3":     "Swap(address,address,int256,int256,uint160,uint128,int24)",
    "univ4":     "Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)",
    "curve":     "TokenExchange(address,int128,uint256,int128,uint256)",
    "curve_und": "TokenExchangeUnderlying(address,int128,uint256,int128,uint256)",
    "balancer":  "Swap(bytes32,address,address,uint256,uint256)",
}
PRIV = {                                              # T1 privilege events
    "paused":   ["Paused(address)", "Paused()"],
    "unpaused": ["Unpaused(address)", "Unpaused()"],
    "upgraded": ["Upgraded(address)"],
    "owner":    ["OwnershipTransferred(address,address)"],
}
CAP_SEL = {                                           # T1 static privilege capability selectors
    "0x40c10f19": "mint(address,uint256)", "0x9dc29fac": "burn(address,uint256)",
    "0x42966c68": "burn(uint256)",         "0x8456cb59": "pause()",
    "0x3f4ba83a": "unpause()",             "0x3659cfe6": "upgradeTo(address)",
    "0x4f1ef286": "upgradeToAndCall(address,bytes)",
    "0xf2fde38b": "transferOwnership(address)",
}

USDC  = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
USDT  = "0xdac17f958d2ee523a2206206994597c13d831ec7"
STETH = "0xae7ab96520de3a18e5e111b5eaab095312d7fe84"

CACHE_DIR = config.CACHE
L4_LABELS = config.L4_LABELS

# ── Memo valid within one run ───────────────────────────────────────────
_memo = {}


def cache(key, fn):
    if key not in _memo:
        _memo[key] = fn()
    return _memo[key]


def word(data, i):
    """Read ABI word i of a hex data string straight into an int (without words()/u256())."""
    return int(data[2 + 64 * i: 2 + 64 * (i + 1)], 16)


__all__ = ["Fraction", "con", "rows", "one", "topic0", "words", "u256", "LOGS", "TXS", "XFERS", "TRACES",
           "CONTRACTS", "BLOCKS", "ZERO", "WETH", "FIRST_BLOCK", "LAST_BLOCK", "VENUE_SIG", "PRIV", "CAP_SEL",
           "USDC", "USDT", "STETH", "CACHE_DIR", "L4_LABELS", "cache", "word"]
