# -*- coding: utf-8 -*-
"""NameBook — address·selector·topic0 → name. Reads from contract_meta (symbols·pools), the signature registries and slot maps (registered by the legacy plan B).
L4 labels are not included here (layer-isolation principle ③) — entity names appear only in L4 sentences."""
import os, sys, duckdb
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from meta import CFG, P, ROOT

PROTO = {"uniswap_v2": "Uniswap V2", "uniswap_v3": "Uniswap V3", "uniswap_v4": "Uniswap V4", "curve": "Curve", "balancer": "Balancer",
         "aave_v3": "Aave V3", "compound_v2": "Compound V2", "compound_v3": "Compound V3", "morpho_blue": "Morpho Blue", "maker": "Maker", "euler_v2": "Euler", "weth": "WETH", "cow": "CoW", "safe": "Safe"}

class NameBook:
    ZERO = "0x" + "0" * 40
    def __init__(self):
        con = duckdb.connect()
        cm = os.path.join(ROOT, "common", "l1", "contract_meta.parquet")
        if not os.path.exists(cm): raise FileNotFoundError(cm)
        self.meta = {}
        for a, sym, name, dec, pk, t0, t1 in con.execute(f"SELECT address, symbol, name, decimals, pool_kind, token0, token1 FROM read_parquet('{cm}')").fetchall():
            self.meta[a] = {"symbol": sym, "name": name, "decimals": dec, "pool_kind": pk, "token0": t0, "token1": t1}
        self.ev = {k: v for k, v in con.execute(f"SELECT observed_key, name FROM read_parquet('{P['sig_registry']}/event_signature_registry.parquet') WHERE resolved").fetchall()}
        self.fn = {k: v for k, v in con.execute(f"SELECT observed_key, name FROM read_parquet('{P['sig_registry']}/function_signature_registry.parquet') WHERE resolved").fetchall()}
        self.slots = {}   # (address, slot) -> meaning string; filled via register_slots (legacy plan-B slot map)
        self.slot_rules = []  # (fn(address, slot) -> str|None)
    # names
    def symbol(self, a):
        m = self.meta.get(a); return (m["symbol"] if m and m["symbol"] else None) or (a if a else "?")
    def token(self, a):
        m = self.meta.get(a)
        if m and m["symbol"]: return f"{m['symbol']}({a})"
        return f"token {a}" if a else "?"
    def tok(self, a):
        """(decimals, symbol) — arguments for amt()"""
        m = self.meta.get(a); return ((m["decimals"] if m else None), (m["symbol"] if m and m["symbol"] else None))
    def pool_meta(self, a):
        m = self.meta.get(a)
        if not m or not m["pool_kind"]: return None
        d0 = self.meta.get(m["token0"], {}).get("decimals"); d1 = self.meta.get(m["token1"], {}).get("decimals")
        return {"kind": m["pool_kind"], "token0": m["token0"], "token1": m["token1"], "dec0": d0, "dec1": d1}
    def pool(self, a):
        p = self.pool_meta(a)
        if p: return f"{p['kind']} pool {self.symbol(p['token0'])}/{self.symbol(p['token1'])}({a})"
        return f"pool {a}" if a else "?"
    def contract(self, a):
        if a is None: return "(none)"
        m = self.meta.get(a)
        if m and m["pool_kind"]: return self.pool(a)
        if m and (m["symbol"] or m["name"]): return f"{m['name'] or m['symbol']}({a})"
        return a
    def protocol_label(self, p): return PROTO.get(p, p or "")
    def event_name(self, t0): return self.ev.get(t0)
    def function_name(self, sel): return self.fn.get(sel)
    # slot semantics (registered by legacy plan B)
    def register_slots(self, mapping): self.slots.update(mapping)
    def register_slot_rule(self, fn): self.slot_rules.append(fn)
    def slot_semantics(self, address, slot):
        if (address, slot) in self.slots: return self.slots[(address, slot)]
        for fn in self.slot_rules:
            s = fn(address, slot)
            if s: return s
        m = self.meta.get(address)
        if m and m["pool_kind"] == "univ2" and slot == "0x" + "0" * 63 + "8": return "reserves(slot 8)"
        if m and m["pool_kind"] == "univ3" and slot == "0x" + "0" * 64: return "slot0(sqrtPrice·tick)"
        if m and m["pool_kind"] == "univ3" and slot == "0x" + "0" * 63 + "4": return "liquidity(slot 4)"
        return None
