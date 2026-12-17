"""Tạo bảng nhìn cho BenchBase trên một database PostgreSQL làm cầu nối tới CockroachDB."""

import argparse
from contextlib import closing
import os

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import parse_dsn

from .place_initial_tpcc import TABLES


def bridge_table(cur, table, columns, fragment_schema, *, trace_routes=False):
    base = sql.Identifier("tpcc_source", table)
    view = sql.Identifier("public", table)
    keys = TABLES[table]
    parts = [sql.Identifier(fragment_schema, f"site_{site}") for site in (1, 2)]
    ids = sql.SQL(", ").join(map(sql.Identifier, columns))
    source_route = sql.SQL(" WHERE public.record_accessed_site(source.placement_site)") if trace_routes else sql.SQL("")
    new_route = sql.SQL("PERFORM public.record_accessed_site(CASE WHEN NEW.{} % 2 = 0 THEN 2 ELSE 1 END);").format(
        sql.Identifier(keys[0])) if trace_routes else sql.SQL("")
    if table == "history":
        # BenchBase chỉ thêm history. Không có cột history nào được tối ưu riêng.
        cur.execute(sql.SQL("ALTER FOREIGN TABLE {} DROP COLUMN IF EXISTS rowid").format(base))
        cur.execute(sql.SQL("CREATE OR REPLACE VIEW {} AS SELECT {} FROM {}").format(view, ids, base))
        if trace_routes:
            values = sql.SQL(", ").join(sql.SQL("NEW.{}").format(sql.Identifier(col)) for col in columns)
            cur.execute(sql.SQL("""
                CREATE FUNCTION public.insert_and_trace_history() RETURNS trigger LANGUAGE plpgsql AS $bridge$
                BEGIN
                    PERFORM public.record_accessed_site(CASE WHEN NEW.h_w_id % 2 = 0 THEN 2 ELSE 1 END);
                    INSERT INTO {} ({}) VALUES ({});
                    RETURN NEW;
                END $bridge$;
                CREATE TRIGGER dispatch_tpcc_write INSTEAD OF INSERT ON {} FOR EACH ROW
                    EXECUTE FUNCTION public.insert_and_trace_history();
            """).format(base, ids, values, view))
        return

    key_for = lambda alias: sql.SQL("jsonb_build_array({})::text").format(
        sql.SQL(", ").join(sql.Identifier(alias, key) for key in keys))
    match = sql.SQL(" AND ").join(sql.SQL("target.{0} = OLD.{0}").format(sql.Identifier(key)) for key in keys)
    cur.execute("SELECT DISTINCT unnest(attrs) FROM tpcc_source.fragment_routes WHERE source_table = %s", (table,))
    fragmented_columns = {col for col, in cur} - set(keys)
    selected = sql.SQL(", ").join(
        sql.Identifier("merged" if col in fragmented_columns else "source", col) for col in columns
    )
    # Gateway chỉ phục vụ các câu TPC-C trực tiếp. Với SELECT * hoặc dạng
    # không nhận diện được, giữ cách ghép đầy đủ để không bỏ sót dữ liệu.
    lookups = []
    site_mark = [sql.SQL("PERFORM public.record_accessed_site({});").format(sql.Literal(site))
                 if trace_routes else sql.SQL("") for site in (1, 2)]
    for site, part in enumerate(parts, 1):
        route = sql.SQL(" AND public.record_accessed_site({})").format(sql.Literal(site)) if trace_routes else sql.SQL("")
        lookups.append(sql.SQL(r"""
            CASE WHEN EXISTS (SELECT 1 FROM tpcc_source.fragment_routes
                WHERE site = {} AND source_table = {} AND tuple_key = {} AND serves_reads
                  AND (current_query() !~* '^\s*(select|update)\s'
                       OR current_query() ~ '[*;]'
                       OR attrs && regexp_split_to_array(lower(current_query()), '[^a-z0-9_]+')))
            THEN (SELECT attrs FROM {} WHERE source_table = {} AND tuple_key = {}{}) END
        """).format(sql.Literal(site), sql.Literal(table), key_for("source"),
                    part, sql.Literal(table), key_for("source"), route))
    if fragmented_columns:
        # Lọc các cột nguyên vẹn ở CockroachDB trước khi đọc mảnh.
        cur.execute(sql.SQL("""
            CREATE OR REPLACE VIEW {} AS
            SELECT {}
            FROM {} AS source,
            LATERAL jsonb_populate_record(NULL::{}, to_jsonb(source)
                || COALESCE(({}), '{{}}'::jsonb)
                || COALESCE(({}), '{{}}'::jsonb)
            ) AS merged{}
        """).format(view, selected, base, base, *lookups, source_route))
    else:
        cur.execute(sql.SQL("CREATE OR REPLACE VIEW {} AS SELECT {} FROM {} AS source{}")
                    .format(view, ids, base, source_route))

    function = sql.Identifier("public", f"dispatch_{table}_write")
    cold_columns = sql.SQL(", ").join(sql.Identifier("replacement", col) for col in columns)
    key_unchanged = sql.SQL(" AND ").join(
        sql.SQL("NEW.{0} IS NOT DISTINCT FROM OLD.{0}").format(sql.Identifier(key)) for key in keys
    )
    cur.execute(sql.SQL("""
        CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS $bridge$
        DECLARE
            old_key text;
            site1 jsonb;
            site2 jsonb;
            patch jsonb;
            cold jsonb;
            setters text;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                {}
                INSERT INTO {} ({}) SELECT {} FROM jsonb_populate_record(NULL::{}, to_jsonb(NEW)) AS replacement;
                RETURN NEW;
            END IF;
            old_key := {};
            IF TG_OP = 'DELETE' THEN
                IF EXISTS (SELECT 1 FROM tpcc_source.fragment_routes
                    WHERE site = 1 AND source_table = TG_TABLE_NAME AND tuple_key = old_key) THEN
                    {}
                    DELETE FROM {} WHERE source_table = {} AND tuple_key = old_key;
                END IF;
                IF EXISTS (SELECT 1 FROM tpcc_source.fragment_routes
                    WHERE site = 2 AND source_table = TG_TABLE_NAME AND tuple_key = old_key) THEN
                    {}
                    DELETE FROM {} WHERE source_table = {} AND tuple_key = old_key;
                END IF;
                DELETE FROM {} AS target WHERE {};
                RETURN OLD;
            END IF;
            IF NOT ({}) THEN
                RAISE EXCEPTION 'BenchBase không được sửa khóa chính';
            END IF;
            SELECT COALESCE(jsonb_object_agg(key, value), '{{}}'::jsonb) INTO patch
              FROM jsonb_each(to_jsonb(NEW)) WHERE value IS DISTINCT FROM (to_jsonb(OLD) -> key);
            IF patch = '{{}}'::jsonb THEN RETURN NEW; END IF;
            IF EXISTS (SELECT 1 FROM tpcc_source.fragment_routes
                WHERE site = 1 AND source_table = TG_TABLE_NAME AND tuple_key = old_key
                    AND attrs && ARRAY(SELECT jsonb_object_keys(patch))) THEN
                {}
                SELECT attrs INTO site1 FROM {} WHERE source_table = {} AND tuple_key = old_key;
            END IF;
            IF EXISTS (SELECT 1 FROM tpcc_source.fragment_routes
                WHERE site = 2 AND source_table = TG_TABLE_NAME AND tuple_key = old_key
                    AND attrs && ARRAY(SELECT jsonb_object_keys(patch))) THEN
                {}
                SELECT attrs INTO site2 FROM {} WHERE source_table = {} AND tuple_key = old_key;
            END IF;
            site1 := COALESCE(site1, '{{}}'::jsonb);
            site2 := COALESCE(site2, '{{}}'::jsonb);
            IF site1 ?| ARRAY(SELECT jsonb_object_keys(patch)) THEN
                SELECT site1 || jsonb_object_agg(key, value) INTO site1
                    FROM jsonb_each(patch) WHERE site1 ? key;
                UPDATE {} SET attrs = site1 WHERE source_table = {} AND tuple_key = old_key;
            END IF;
            IF site2 ?| ARRAY(SELECT jsonb_object_keys(patch)) THEN
                SELECT site2 || jsonb_object_agg(key, value) INTO site2
                    FROM jsonb_each(patch) WHERE site2 ? key;
                UPDATE {} SET attrs = site2 WHERE source_table = {} AND tuple_key = old_key;
            END IF;
            cold := patch - ARRAY(SELECT jsonb_object_keys(site1 || site2));
            SELECT string_agg(format('%I = ($1).%I', key, key), ', ') INTO setters
                FROM jsonb_object_keys(cold) AS key;
            IF setters IS NOT NULL THEN
                EXECUTE {} || setters || {} USING NEW, OLD;
            END IF;
            RETURN NEW;
        END
        $bridge$
    """).format(function, new_route, base, ids, cold_columns, base, key_for("old"),
                site_mark[0], parts[0], sql.Literal(table), site_mark[1], parts[1], sql.Literal(table), base, match, key_unchanged,
                site_mark[0], parts[0], sql.Literal(table), site_mark[1], parts[1], sql.Literal(table),
                parts[0], sql.Literal(table), parts[1], sql.Literal(table),
                sql.Literal(f"UPDATE {base.as_string(cur)} AS target SET "),
                sql.Literal(" WHERE " + match.as_string(cur).replace("OLD.", "($2)."))))
    cur.execute(sql.SQL("CREATE OR REPLACE TRIGGER dispatch_tpcc_write INSTEAD OF INSERT OR UPDATE OR DELETE ON {} "
                        "FOR EACH ROW EXECUTE FUNCTION {}()").format(view, function))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--fragments", required=True, help="Schema chứa site_1 và site_2 của CockroachDB")
    cli.add_argument("--trace-routes", action="store_true", help="Ghi site được định tuyến trong từng giao dịch")
    args = cli.parse_args()
    target = parse_dsn(os.environ["TN2_FRAGMENT_DSN"])
    if target.get("user") != "root" or not target.get("dbname", "").startswith("tpcc_initial_"):
        cli.error("Dùng một bản sao thử nghiệm CockroachDB với user root")
    with closing(psycopg2.connect(os.environ["TN2_GATEWAY_DSN"])) as conn, conn, conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        db, = cur.fetchone()
        if not db.startswith("tpcc_gateway_"):
            cli.error("Dùng một database PostgreSQL mới có tên bắt đầu bằng tpcc_gateway_")
        cur.execute("CREATE EXTENSION IF NOT EXISTS postgres_fdw")
        cur.execute(sql.SQL("CREATE SERVER tpcc_data FOREIGN DATA WRAPPER postgres_fdw "
                            "OPTIONS (host {}, port {}, dbname {}, sslmode 'disable')").format(
                                sql.Literal(target["host"]), sql.Literal(target.get("port", "26257")),
                                sql.Literal(target["dbname"])))
        cur.execute("CREATE USER MAPPING FOR CURRENT_USER SERVER tpcc_data OPTIONS (user 'root')")
        cur.execute("CREATE SCHEMA tpcc_source")
        if args.trace_routes:
            cur.execute("""
                CREATE FUNCTION public.record_accessed_site(site bigint) RETURNS boolean LANGUAGE plpgsql VOLATILE AS $mark$
                BEGIN
                    IF site NOT IN (1, 2) OR site IS NULL THEN
                        RAISE EXCEPTION 'Không xác định được site dữ liệu: %', site;
                    END IF;
                    PERFORM set_config('tpcc.accessed_sites',
                        (COALESCE(NULLIF(current_setting('tpcc.accessed_sites', true), ''), '0')::int | site::int)::text,
                        true);
                    RETURN true;
                END $mark$;
            """)
        cur.execute(sql.SQL("IMPORT FOREIGN SCHEMA public LIMIT TO ({}) FROM SERVER tpcc_data INTO tpcc_source").format(
            sql.SQL(", ").join(map(sql.Identifier, TABLES)),
        ))
        fragment_schema = sql.Identifier(args.fragments)
        cur.execute(sql.SQL("CREATE SCHEMA {}").format(fragment_schema))
        for site in ("site_1", "site_2"):
            cur.execute(sql.SQL("CREATE FOREIGN TABLE {} (source_table text, tuple_key text, attrs jsonb) "
                                "SERVER tpcc_data OPTIONS (schema_name {}, table_name {})").format(
                sql.Identifier(args.fragments, site), sql.Literal(args.fragments), sql.Literal(site)))
        cur.execute("CREATE TABLE tpcc_source.fragment_routes (site integer, source_table text, tuple_key text, "
                    "attrs text[], serves_reads boolean DEFAULT true, PRIMARY KEY (site, source_table, tuple_key))")
        for site in (1, 2):
            cur.execute(sql.SQL("""
                INSERT INTO tpcc_source.fragment_routes (site, source_table, tuple_key, attrs)
                SELECT %s, source_table, tuple_key, ARRAY(SELECT jsonb_object_keys(attrs)) FROM {}
            """).format(sql.Identifier(args.fragments, f"site_{site}")), (site,))
        # Một bản sao đủ cột thì chỉ đọc bản đó. Khi cả hai cùng đủ, ưu tiên máy chính.
        cur.execute("""
            UPDATE tpcc_source.fragment_routes AS route SET serves_reads = false
            FROM tpcc_source.fragment_routes AS other
            WHERE route.source_table = other.source_table AND route.tuple_key = other.tuple_key
                AND route.site <> other.site AND route.attrs <@ other.attrs
                AND (NOT other.attrs <@ route.attrs OR route.site > other.site)
        """)
        for table in TABLES:
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = 'tpcc_source' "
                        "AND table_name = %s AND column_name NOT IN ('placement_site', 'rowid') "
                        "ORDER BY ordinal_position", (table,))
            bridge_table(cur, table, [name for name, in cur], args.fragments, trace_routes=args.trace_routes)
        print(f"Đã tạo các bảng nhìn BenchBase trong {db}.")


if __name__ == "__main__":
    main()
