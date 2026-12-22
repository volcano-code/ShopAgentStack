-- Run in an isolated synthetic database, with @oid and @member set by the
-- test harness for one paid order owned by the synthetic account. No raw IDs
-- or confirmation data are exported. Missing/deleted/ineligible orders yield
-- no row or a failed validation in m3_eval report.
SELECT JSON_OBJECT(
  'order_status', o.status,
  'paid_cents', CAST(ROUND(o.pay_amount*100) AS SIGNED),
  'sales', (SELECT COUNT(*) FROM shop_agent_stack_after_sale WHERE order_id=o.id),
  'ledger', (SELECT COUNT(*) FROM shop_agent_stack_simulated_refund WHERE order_id=o.id),
  'consumed', (SELECT COUNT(*) FROM shop_agent_stack_operation WHERE order_id=o.id AND consumed_at IS NOT NULL),
  'previews', (SELECT COUNT(*) FROM shop_agent_stack_operation WHERE order_id=o.id)
) AS snapshot
FROM oms_order o
WHERE o.id=@oid AND o.member_id=@member AND o.delete_status=0;
