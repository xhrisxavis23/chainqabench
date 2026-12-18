# -*- coding: utf-8 -*-
"""P3 — common L4 (shared by all plans).
  entity          entity nodes: Dune owner_key · CEX list · structural hubs (sweep/factory, w26_entities) · fingerprint clusters · block builders (builder_tag)
  label           address labels (only addresses with a label in w26_labels_final) + available_time/available_block (time guard)
  attributed_to   address → entity edges (method ∈ dune_direct | cex_list | sweep | factory | fingerprint | builder), conf, available_block
The three Dune MEV tables and the behavioral indicators derived from them (is_arbitrageur etc.) are NOT included — they are reserved for EVALUATION.
"""
import os, sys, duckdb
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from meta import CFG, P, ROOT, BuildMeta
OUT = os.path.join(ROOT, "common", "l4"); L1 = os.path.join(ROOT, "common", "l1")
B0, B1 = CFG["range"]["first_block"], CFG["range"]["last_block"]
D, W = P["dune"], P["labeling"]

def main():
    os.makedirs(OUT, exist_ok=True)
    con = duckdb.connect(); con.execute(f"PRAGMA threads={CFG['build']['duckdb_threads']}"); con.execute(f"PRAGMA memory_limit='{CFG['build']['duckdb_memory']}'")
    # block timestamps for the available_block conversion (from rpc_parquet blocks, so this can run before L1 block.parquet exists)
    con.execute(f"CREATE TABLE blk AS SELECT number AS block, timestamp AS ts FROM read_parquet('{P['rpc_parquet']}/eth_blocks_{B0}_{B1}.parquet')")
    con.execute("CREATE MACRO avail_block(t) AS (CASE WHEN t IS NULL THEN NULL WHEN t < (SELECT min(ts) FROM blk) THEN %d - 1 WHEN t > (SELECT max(ts) FROM blk) THEN %d + 1 ELSE (SELECT min(block) FROM blk WHERE ts >= t) END)" % (B0, B1))
    con.execute(f"""CREATE TABLE own AS SELECT lower(address) AS address, owner_key, custody_owner, account_owner, contract_name, contract_version,
                       try_cast(replace(created_at,' UTC','') AS TIMESTAMP) AS created_at, source, source_evidence, source_website, created_by
                    FROM read_parquet('{D}/labels_owner_addresses.parquet')""")
    con.execute(f"""CREATE TABLE det AS SELECT owner_key, name, primary_category, category_tags, country_name, website, description,
                       try_cast(replace(created_at,' UTC','') AS TIMESTAMP) AS created_at FROM read_parquet('{D}/labels_owner_details.parquet')""")
    con.execute(f"""CREATE TABLE cex AS SELECT lower(address) AS address, cex_name, distinct_name, try_cast(added_date AS TIMESTAMP) AS added_at FROM read_parquet('{D}/cex_addresses.parquet')""")
    con.execute(f"CREATE TABLE lab AS SELECT * FROM read_parquet('{W}/w26_labels_final.parquet')")
    con.execute(f"CREATE TABLE ent AS SELECT * FROM read_parquet('{W}/w26_entities.parquet')")
    bc = os.path.join(L1, "block_consensus", "*.parquet")
    # ── entity ──
    with BuildMeta("common", "l4/entity", inputs=[f"{D}/labels_owner_details.parquet", f"{D}/cex_addresses.parquet", f"{W}/w26_entities.parquet"]) as m:
        con.execute(f"""COPY (
          SELECT 'dune:' || owner_key AS entity_id, 'dune_owner' AS entity_kind, coalesce(name, owner_key) AS name, primary_category AS category,
                 category_tags, country_name, website, description, created_at AS available_time, avail_block(created_at) AS available_block,
                 NULL AS hub_address, NULL AS member_count, 'external' AS source_kind, 'Dune labels.owner_details' AS source
          FROM det
          UNION ALL
          SELECT 'cex:' || cex_name, 'cex', cex_name, 'CEX', NULL, NULL, NULL, NULL, min(added_at), avail_block(min(added_at)), NULL, count(*), 'external', 'Dune labels.cex_addresses'
          FROM cex GROUP BY cex_name
          UNION ALL
          SELECT 'hub:' || entity_address, 'structural_' || entity_method, coalesce(entity_name, entity_address), entity_method, NULL, NULL, NULL, NULL,
                 NULL, {B1} + 1, entity_address, feeder_count, 'derived', 'w26_labeling p6 (computed from the W26 ledger — time guard: available after the week ends)'
          FROM ent
          UNION ALL
          SELECT 'builder:' || builder_tag, 'block_builder', builder_tag, 'BUILDER', NULL, NULL, NULL, NULL, NULL, {B0} - 1, NULL, count(*), 'consensus', 'beacon extra_data'
          FROM read_parquet('{bc}') WHERE builder_tag IS NOT NULL AND builder_tag <> '' GROUP BY builder_tag
          UNION ALL
          SELECT 'fee_recipient:' || fee_recipient, 'fee_recipient', fee_recipient, 'FEE_RECIPIENT', NULL, NULL, NULL, NULL, NULL, {B0} - 1, fee_recipient, count(*), 'consensus', 'beacon execution_payload.fee_recipient'
          FROM read_parquet('{bc}') WHERE fee_recipient IS NOT NULL GROUP BY fee_recipient
        ) TO '{OUT}/entity.parquet' (FORMAT PARQUET, COMPRESSION ZSTD)""")
        m.rows = con.execute(f"SELECT count(*) FROM read_parquet('{OUT}/entity.parquet')").fetchone()[0]; print("entity", m.rows, flush=True)
    # ── label (address labels; addresses with at least one label) ──
    with BuildMeta("common", "l4/label", inputs=[f"{W}/w26_labels_final.parquet"]) as m:
        con.execute(f"""COPY (
          SELECT l.address, l.account_type, l.id_level, l.in_scope, l.w26_touches,
                 l.owner_key, l.owner_display_name, l.owner_category, l.cex_name, l.cex_distinct_name, l.type_hint,
                 l.dune_custody_owner, l.dune_contract_name, l.dune_account_owner,
                 try_cast(replace(l.dune_created_at,' UTC','') AS TIMESTAMP) AS dune_available_time,
                 avail_block(try_cast(replace(l.dune_created_at,' UTC','') AS TIMESTAMP)) AS dune_available_block,
                 l.entity_ref, l.entity_method, l.entity_confidence, l.entity_owner_key, l.entity_name,
                 l.sig_owner, l.sig_method, l.sig_type, l.sig_cluster_size,
                 'external' AS source_kind
          FROM lab l
          WHERE l.has_dune_label OR l.in_cex_addresses OR l.entity_ref IS NOT NULL OR l.sig_owner IS NOT NULL OR l.owner_key IS NOT NULL
        ) TO '{OUT}/label.parquet' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 1000000)""")
        m.rows = con.execute(f"SELECT count(*) FROM read_parquet('{OUT}/label.parquet')").fetchone()[0]; print("label", m.rows, flush=True)
    # ── attributed_to ──
    with BuildMeta("common", "l4/attributed_to") as m:
        con.execute(f"""COPY (
          SELECT address, 'dune:' || owner_key AS entity_id, 'dune_direct' AS method, 1.0 AS conf, created_at AS available_time, avail_block(created_at) AS available_block, 'external' AS source_kind
          FROM own WHERE owner_key IS NOT NULL
          UNION ALL
          SELECT address, 'cex:' || cex_name, 'cex_list', 1.0, added_at, avail_block(added_at), 'external' FROM cex
          UNION ALL
          SELECT address, 'hub:' || entity_ref, entity_method, coalesce(try_cast(entity_confidence AS DOUBLE), 0.5), NULL, {B1} + 1, 'derived'
          FROM lab WHERE entity_ref IS NOT NULL AND entity_ref <> address
          UNION ALL
          SELECT address, 'dune:' || sig_owner, 'fingerprint', 0.5, NULL, {B1} + 1, 'derived'
          FROM lab WHERE sig_owner IS NOT NULL AND (owner_key IS NULL OR owner_key <> sig_owner)
          UNION ALL
          SELECT fee_recipient, 'builder:' || builder_tag, 'builder', 1.0, NULL, {B0} - 1, 'consensus'
          FROM read_parquet('{bc}') WHERE builder_tag IS NOT NULL AND builder_tag <> '' GROUP BY fee_recipient, builder_tag
        ) TO '{OUT}/attributed_to.parquet' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 1000000)""")
        m.rows = con.execute(f"SELECT count(*) FROM read_parquet('{OUT}/attributed_to.parquet')").fetchone()[0]
        m.extra = {"by_method": dict(con.execute(f"SELECT method, count(*) FROM read_parquet('{OUT}/attributed_to.parquet') GROUP BY 1").fetchall())}
        print("attributed_to", m.rows, m.extra, flush=True)
    print(con.execute(f"SELECT entity_kind, count(*) FROM read_parquet('{OUT}/entity.parquet') GROUP BY 1").fetchall())
    print(con.execute(f"SELECT * FROM read_parquet('{OUT}/attributed_to.parquet') WHERE address='0x28c6c06298d514db089934071355e5743bf21d60'").fetchall())
    print(con.execute(f"SELECT address, owner_key, cex_name, dune_available_block, entity_method, id_level FROM read_parquet('{OUT}/label.parquet') WHERE address='0x28c6c06298d514db089934071355e5743bf21d60'").fetchall())

if __name__ == "__main__":
    main()
