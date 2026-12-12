WITH recent AS (
    SELECT OL_I_ID
    FROM order_line
    WHERE OL_W_ID = ?
      AND OL_D_ID = ?
      AND OL_O_ID < ?
      AND OL_O_ID >= ?
)
SELECT COUNT(*) AS STOCK_COUNT
FROM stock
WHERE S_W_ID = ?
  AND S_I_ID = ANY (ARRAY(SELECT OL_I_ID FROM recent))
  AND S_QUANTITY < ?
