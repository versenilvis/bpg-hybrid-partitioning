ALTER TABLE warehouse PARTITION BY NOTHING;
ALTER TABLE warehouse CONFIGURE ZONE USING constraints = '[+site=1]';
ALTER TABLE stock PARTITION BY NOTHING;
ALTER TABLE stock CONFIGURE ZONE USING constraints = '[+site=1]';
ALTER TABLE district PARTITION BY NOTHING;
ALTER TABLE district CONFIGURE ZONE USING constraints = '[+site=1]';
ALTER TABLE customer PARTITION BY LIST (c_w_id, c_d_id) (
  PARTITION p_site1 VALUES IN ((1, 1), (1, 2), (1, 3), (1, 4), (1, 5), (1, 6), (1, 7), (1, 8), (1, 9), (1, 10), (2, 9)),
  PARTITION p_site2 VALUES IN ((2, 1), (2, 2), (2, 3), (2, 4), (2, 5), (2, 6), (2, 7), (2, 8), (2, 10), (DEFAULT, DEFAULT))
);
ALTER PARTITION p_site1 OF TABLE customer CONFIGURE ZONE USING constraints = '[+site=1]';
ALTER PARTITION p_site2 OF TABLE customer CONFIGURE ZONE USING constraints = '[+site=2]';
ALTER TABLE oorder PARTITION BY NOTHING;
ALTER TABLE oorder CONFIGURE ZONE USING constraints = '[+site=1]';
ALTER TABLE new_order PARTITION BY NOTHING;
ALTER TABLE new_order CONFIGURE ZONE USING constraints = '[+site=1]';
ALTER TABLE order_line PARTITION BY NOTHING;
ALTER TABLE order_line CONFIGURE ZONE USING constraints = '[+site=1]';
ALTER TABLE item PARTITION BY NOTHING;
ALTER TABLE item CONFIGURE ZONE USING constraints = '[+site=1]';
ALTER TABLE history CONFIGURE ZONE USING constraints = '[+site=1]';