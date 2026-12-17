"""Kiểm tra gateway trên PostgreSQL riêng, không ghi lại dữ liệu sau kiểm thử."""

from contextlib import closing
from decimal import Decimal
import os
import unittest

import psycopg2

from src.experiments.benchbase_gateway import bridge_table
from src.experiments.replay_benchbase_routes import gateway_sql


@unittest.skipUnless(os.environ.get("TPCC_TEST_DSN"), "Cần PostgreSQL thử nghiệm trống")
class GatewayRoutingTest(unittest.TestCase):
    def test_delivery_and_payment(self):
        with closing(psycopg2.connect(os.environ["TPCC_TEST_DSN"])) as conn, conn.cursor() as cur:
            cur.execute("""
                CREATE SCHEMA tpcc_source;
                CREATE SCHEMA tpcc_fragments;
                CREATE TABLE tpcc_source.fragment_routes(site int,source_table text,tuple_key text,attrs text[],serves_reads bool);
                CREATE TABLE tpcc_source.new_order(no_w_id bigint,no_d_id bigint,no_o_id bigint,placement_site bigint);
                INSERT INTO tpcc_source.new_order VALUES(2,1,2203,2),(2,1,3125,1);
                CREATE TABLE tpcc_fragments.site_1(source_table text,tuple_key text,attrs jsonb);
                CREATE TABLE tpcc_fragments.site_2(LIKE tpcc_fragments.site_1);
                CREATE FUNCTION public.record_accessed_site(site bigint) RETURNS boolean LANGUAGE plpgsql VOLATILE AS $mark$
                BEGIN PERFORM set_config('tpcc.accessed_sites',(current_setting('tpcc.accessed_sites')::int | site::int)::text,true); RETURN true; END $mark$;
                CREATE TABLE tpcc_source.warehouse(w_id bigint, w_ytd numeric,w_tax numeric,placement_site bigint);
                INSERT INTO tpcc_source.warehouse VALUES (1,NULL,NULL,1);
                INSERT INTO tpcc_source.fragment_routes VALUES(1,'warehouse','[1]',ARRAY['w_ytd'],true),(2,'warehouse','[1]',ARRAY['w_tax'],true);
                INSERT INTO tpcc_fragments.site_1 VALUES ('warehouse','[1]','{"w_ytd":1}');
                INSERT INTO tpcc_fragments.site_2 VALUES ('warehouse','[1]','{"w_tax":0.1}');
            """)
            bridge_table(cur, "new_order", ["no_w_id", "no_d_id", "no_o_id"], "tpcc_fragments", trace_routes=True)
            bridge_table(cur, "warehouse", ["w_id", "w_ytd", "w_tax"], "tpcc_fragments", trace_routes=True)

            def check(query, mask, result):
                cur.execute("SET LOCAL tpcc.accessed_sites = '0'")
                cur.execute(gateway_sql(query, None))
                self.assertEqual(cur.fetchall() if cur.description else cur.rowcount, result)
                cur.execute("SELECT current_setting('tpcc.accessed_sites')::int")
                self.assertEqual(cur.fetchone()[0], mask)

            check("SELECT NO_O_ID FROM new_order WHERE NO_D_ID = ('1'::int4) "
                  "AND NO_W_ID = ('2'::int4) ORDER BY NO_O_ID ASC LIMIT 1", 2, [(2203,)])
            check("UPDATE warehouse SET w_ytd=w_ytd+1 WHERE w_id=1", 1, 1)
            check("SELECT w_ytd FROM warehouse WHERE w_id=1", 1, [(2,)])
            check("SELECT w_tax FROM warehouse WHERE w_id=1", 3, [(Decimal("0.1"),)])
            check("SELECT * FROM warehouse", 3, [(1, 2, Decimal("0.1"))])
            # Khi có bản sao, cập nhật cả hai site và giữ nguyên cột còn lại.
            cur.execute("""UPDATE tpcc_source.fragment_routes SET attrs=ARRAY['w_tax','w_ytd'] WHERE site=2;
                           UPDATE tpcc_fragments.site_2 SET attrs='{"w_tax":0.1,"w_ytd":2}'""")
            check("UPDATE warehouse SET w_ytd=w_ytd+1 WHERE w_id=1", 3, 1)
            cur.execute("SELECT attrs FROM tpcc_fragments.site_2")
            self.assertEqual(cur.fetchone()[0], {"w_ytd": 3, "w_tax": 0.1})
            conn.rollback()
