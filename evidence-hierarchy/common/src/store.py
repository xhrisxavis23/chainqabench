# -*- coding: utf-8 -*-
"""Common store access — DuckDB views. The ScopeCutters and builders of every plan read L1·L2·L4 (+ the plan's own L3) under the same names.
    st = Store(plan='C')  → st.q("SELECT ... FROM l2_event_action WHERE ...")
View names: l1_block l1_tx l1_log l1_trace l1_frame l1_state_change l1_pool_state_series l1_pool_balance_series l1_token_supply_series
        l1_account_snapshot l1_contract_meta l1_tx_selector_hist l1_block_consensus
        l2_event_action l2_call_action l2_call_action_liq_args l2_native_transfer l2_contract_create l2_pool_state_change l2_emits
        l4_entity l4_label l4_attributed_to  + the plan directory's l3/*.parquet, edges/*.parquet as l3_<name>, e_<name>."""
import os, sys, glob, duckdb
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from meta import CFG, P, ROOT

class Store:
    def __init__(self, plan=None, threads=None, memory=None):
        self.con = duckdb.connect()
        self.con.execute(f"PRAGMA threads={threads or min(16, CFG['build']['duckdb_threads'])}")
        self.con.execute(f"PRAGMA memory_limit='{memory or '64GB'}'")
        self.views = {}
        self._mount(os.path.join(ROOT, "common", "l1"), "l1_")
        self._mount(os.path.join(ROOT, "common", "l2"), "l2_")
        self._mount(os.path.join(ROOT, "common", "l4"), "l4_")
        self.plan = plan
        if plan:
            self._mount(os.path.join(ROOT, plan, "l3"), "l3_")
            self._mount(os.path.join(ROOT, plan, "edges"), "e_")
            for extra in ("slotmap", "l2_state", "g3", "membership"):
                self._mount(os.path.join(ROOT, plan, extra), f"{extra}_")
    def _mount(self, d, prefix):
        if not os.path.isdir(d): return
        for p in sorted(glob.glob(os.path.join(d, "*.parquet"))):
            name = prefix + os.path.basename(p)[:-8]
            try: self.con.execute(f"CREATE OR REPLACE VIEW {name} AS SELECT * FROM read_parquet('{p}')"); self.views[name] = p
            except Exception as e: self.skipped = getattr(self, "skipped", []) + [(name, str(e)[:80])]   # e.g. a file still being written
        for sub in sorted(os.listdir(d)):
            sp = os.path.join(d, sub)
            if os.path.isdir(sp) and glob.glob(os.path.join(sp, "*.parquet")) and not sub.startswith("_"):
                name = prefix + sub; self.con.execute(f"CREATE OR REPLACE VIEW {name} AS SELECT * FROM read_parquet('{sp}/*.parquet')"); self.views[name] = sp + "/*.parquet"
    def q(self, sql, params=None):
        r = self.con.execute(sql, params) if params else self.con.execute(sql)
        return r.fetch_arrow_table().to_pylist()
    def one(self, sql, params=None):
        r = self.q(sql, params); return r[0] if r else None
    def scalar(self, sql, params=None):
        r = self.con.execute(sql, params) if params else self.con.execute(sql); return r.fetchone()[0]
    def has(self, view): return view in self.views
    def pool_kinds(self):
        return {a: k for a, k in self.con.execute("SELECT address, pool_kind FROM l1_contract_meta WHERE pool_kind IS NOT NULL").fetchall()}
