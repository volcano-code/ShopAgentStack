package com.macro.mall.shopagentstack;

import com.macro.mall.common.api.IErrorCode;
import com.macro.mall.common.api.ResultCode;
import com.macro.mall.common.exception.Asserts;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import java.math.BigDecimal;
import java.util.regex.Pattern;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.*;

/** Original ShopAgentStack: Java owns identity, action parameters, expiry and one-time confirmation. */
@Service
public class AgentOperationService {
    private final JdbcTemplate db;
    private final AfterSaleService sales;
    public AgentOperationService(JdbcTemplate db, AfterSaleService sales) { this.db=db; this.sales=sales; }
    private static String secret() { byte[] b=new byte[32]; new SecureRandom().nextBytes(b); return Base64.getUrlEncoder().withoutPadding().encodeToString(b); }
    private static String hash(String value) {
        try { return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.UTF_8))); }
        catch(Exception e) { throw new IllegalStateException("Digest unavailable"); }
    }
    public Map<String,Object> grant(long memberId) {
        String token=secret();
        db.update("DELETE FROM shop_agent_stack_grant WHERE expires_at<NOW() LIMIT 1000");
        db.update("INSERT INTO shop_agent_stack_grant VALUES(?,?,DATE_ADD(NOW(),INTERVAL 15 MINUTE))",hash(token),memberId);
        return Map.of("memberId",memberId,"executionToken",token,"expiresIn",900);
    }
    public long identify(String token) {
        if(token==null || token.length()>200) Asserts.fail(ResultCode.UNAUTHORIZED);
        var rows=db.queryForList("SELECT member_id FROM shop_agent_stack_grant WHERE token_hash=? AND expires_at>NOW()",hash(token));
        if(rows.isEmpty()) Asserts.fail(ResultCode.UNAUTHORIZED);
        return ((Number)rows.get(0).get("member_id")).longValue();
    }
    public List<Map<String,Object>> orders(long memberId) {
        return db.queryForList("SELECT id,order_sn,status,pay_amount,create_time FROM oms_order WHERE member_id=? AND delete_status=0 ORDER BY id DESC LIMIT 20",memberId);
    }
    @Transactional(readOnly=true)
    public Map<String,Object> order(long memberId,long id) {
        var rows=db.queryForList("""
            SELECT id,order_sn,status,pay_amount,create_time,payment_time,freight_amount
            FROM oms_order WHERE id=? AND member_id=? AND delete_status=0
            """,id,memberId);
        if(rows.isEmpty()) Asserts.fail("订单不存在或无权访问");
        var order=rows.get(0);
        // Retain the original order fields even when a product has been retired.
        // Only public catalogue data tied to the same SKU can establish its capacity.
        var items=db.queryForList("""
            SELECT COALESCE(NULLIF(i.product_name,''),p.name) AS product_name,
                   i.product_quantity,i.product_price,i.product_id,i.real_amount,
                   s.sku_code AS product_sku_code,p.sub_title,s.sp_data
            FROM oms_order_item i
            LEFT JOIN pms_product p ON p.id=i.product_id AND p.delete_status=0 AND p.publish_status=1
                 AND (NULLIF(i.product_name,'') IS NULL OR p.name=i.product_name)
            LEFT JOIN pms_sku_stock s ON s.id=i.product_sku_id AND s.product_id=p.id
                 AND (NULLIF(i.product_sku_code,'') IS NULL OR s.sku_code=i.product_sku_code)
            WHERE i.order_id=? ORDER BY i.id
            """,id);
        boolean paid=order.remove("payment_time")!=null;
        BigDecimal freight=(BigDecimal)order.remove("freight_amount");
        boolean verified=paid && order.get("status") instanceof Number status
                && status.intValue()>=1 && status.intValue()<=3
                && reconciles(items,freight,(BigDecimal)order.get("pay_amount"));
        for(var item:items) {
            BigDecimal unit=(BigDecimal)item.remove("real_amount");
            item.put("item_paid_cents",verified ? unit.movePointRight(2).longValueExact() : null);
            Integer detail=capacity(item.remove("sub_title"));
            Integer sku=capacity(item.remove("sp_data"));
            item.put("capacity_ml",detail!=null && detail.equals(sku) ? detail : null);
        }
        order.put("items",items);
        return order;
    }

    // Portal checkout stores real_amount per unit after promotions, coupons and points.
    // The order total only verifies the allocation. Never divide it to fill missing rows.
    private static boolean reconciles(List<Map<String,Object>> items,BigDecimal freight,BigDecimal total) {
        if(items.isEmpty() || freight==null || freight.signum()<0 || total==null) return false;
        BigDecimal sum=freight;
        for(var item:items) {
            if(!(item.get("product_quantity") instanceof Number qty) || qty.longValue()<=0
                    || !(item.get("real_amount") instanceof BigDecimal unit) || unit.signum()<=0
                    || unit.scale()>2) return false;
            sum=sum.add(unit.multiply(BigDecimal.valueOf(qty.longValue())));
        }
        return sum.compareTo(total)==0;
    }

    private static final Pattern VOLUME=Pattern.compile(
            "(?<![.+0-9-])([0-9]{1,6}(?:\\.[0-9]{1,3})?)\\s*(ml|l|毫升|升)(?![a-z])",
            Pattern.CASE_INSENSITIVE);

    private static Integer capacity(Object data) {
        if(!(data instanceof String text)) return null;
        var match=VOLUME.matcher(text);
        if(!match.find()) return null;
        BigDecimal value=new BigDecimal(match.group(1));
        String unit=match.group(2);
        if(match.find() || value.signum()<=0) return null;
        if(unit.equalsIgnoreCase("l") || unit.equals("升")) value=value.movePointRight(3);
        try { return value.intValueExact(); }
        catch(ArithmeticException e) { return null; }
    }

    private enum PreviewError implements IErrorCode {
        POLICY_CHANGED(409,"政策已变化，请重新核实政策并重新预览、确认"),
        EXPIRED(410,"预览已过期，请重新预览并确认");

        private final long code;
        private final String message;
        PreviewError(long code,String message) { this.code=code; this.message=message; }
        public long getCode() { return code; }
        public String getMessage() { return message; }
    }

    private Map<String,Object> lockOrder(long memberId,long orderId) {
        var rows=db.queryForList("SELECT status,pay_amount FROM oms_order WHERE id=? AND member_id=? AND delete_status=0 FOR UPDATE",orderId,memberId);
        if(rows.isEmpty()) Asserts.fail("订单不存在或无权访问");
        return rows.get(0);
    }

    // Publication and withdrawal increment this same row before committing. Acquire it
    // after operation/order locks, before the first consistent read under InnoDB RR.
    private long lockPolicy() {
        return db.queryForObject("SELECT revision FROM shop_agent_stack_knowledge_epoch WHERE id=1 FOR UPDATE",Long.class);
    }

    private void requireNewCase(long orderId) {
        if(db.queryForObject("SELECT COUNT(*) FROM shop_agent_stack_after_sale WHERE order_id=?",Integer.class,orderId)>0)
            Asserts.fail("该订单已有售后申请，请查询进度");
    }

    @Transactional
    public Map<String,Object> preview(long memberId,long orderId,String reason) {
        if(reason==null || reason.isBlank() || reason.length()>500) Asserts.fail("请提供 1–500 字的售后原因");
        var order=lockOrder(memberId,orderId);
        int status=((Number)order.get("status")).intValue();
        if(status<1 || status>3) Asserts.fail("该订单当前不可申请售后");
        long revision=lockPolicy();
        requireNewCase(orderId);
        var policy=PolicyService.readCheckpoint(db);
        if(revision!=policy.epoch()) Asserts.fail(PreviewError.POLICY_CHANGED);
        String id=UUID.randomUUID().toString(),confirmation=secret();
        db.update("""
                INSERT INTO shop_agent_stack_operation(id,member_id,order_id,reason,amount,confirmation_hash,expires_at)
                VALUES(?,?,?,?,?,?,TIMESTAMPADD(MINUTE,10,NOW()))
                """,id,memberId,orderId,reason.trim(),order.get("pay_amount"),hash(confirmation));
        db.update("INSERT INTO shop_agent_stack_operation_policy(operation_id,policy_epoch,next_transition_us) VALUES(?,?,?)",
                id,revision,policy.nextTransitionUs());
        var result=status(memberId,id);
        requireCurrent(result,revision);
        result.put("confirmationToken",confirmation);
        return result;
    }

    public Map<String,Object> status(long memberId,String id) {
        var rows=db.queryForList("""
                SELECT o.id,o.order_id,o.reason,o.amount,o.status,o.case_id,o.expires_at,o.consumed_at,b.policy_epoch,
                       CASE WHEN o.expires_at<=NOW(6) THEN 1 ELSE 0 END AS expired,
                       CASE WHEN o.status IN ('PREVIEW','CONFIRMED') AND
                          (b.policy_epoch IS NULL OR e.revision IS NULL OR b.policy_epoch<>e.revision
                           OR b.next_transition_us<=CAST(UNIX_TIMESTAMP(NOW(6))*1000000.0 AS UNSIGNED))
                       THEN 1 ELSE 0 END AS policy_changed
                FROM shop_agent_stack_operation o
                LEFT JOIN shop_agent_stack_operation_policy b ON b.operation_id=o.id
                LEFT JOIN shop_agent_stack_knowledge_epoch e ON e.id=1
                WHERE o.id=? AND o.member_id=?
                """,id,memberId);
        if(rows.isEmpty()) Asserts.fail("操作不存在或无权访问");
        var result=rows.get(0);
        for(String field:List.of("expired","policy_changed"))
            result.put(field,((Number)result.get(field)).intValue()!=0);
        result.put("expires_at",((java.sql.Timestamp)result.get("expires_at")).toInstant().toString());
        return result;
    }

    private Map<String,Object> lockOperation(long memberId,String id) {
        var rows=db.queryForList("SELECT * FROM shop_agent_stack_operation WHERE id=? AND member_id=? FOR UPDATE",id,memberId);
        if(rows.isEmpty()) Asserts.fail("操作不存在或无权访问");
        return rows.get(0);
    }

    private void requireCurrent(Map<String,Object> op,long revision) {
        if(Boolean.TRUE.equals(op.get("policy_changed")) || !Objects.equals(revision,op.get("policy_epoch")))
            Asserts.fail(PreviewError.POLICY_CHANGED);
        if(Boolean.TRUE.equals(op.get("expired"))) Asserts.fail(PreviewError.EXPIRED);
    }

    @Transactional
    public Map<String,Object> confirm(long memberId,String id,String confirmation) {
        var op=lockOperation(memberId,id);
        if(confirmation==null || !MessageDigest.isEqual(hash(confirmation).getBytes(StandardCharsets.UTF_8),op.get("confirmation_hash").toString().getBytes(StandardCharsets.UTF_8))) Asserts.fail("确认凭据不匹配");
        if("SUCCEEDED".equals(op.get("status"))) return status(memberId,id);
        if(!Set.of("PREVIEW","CONFIRMED").contains(op.get("status"))) Asserts.fail("预览已失效或已取消，请重新发起");
        long revision=lockPolicy();
        db.update("UPDATE shop_agent_stack_operation SET status='CONFIRMED' WHERE id=?",id);
        var result=status(memberId,id);
        requireCurrent(result,revision);
        return result;
    }

    @Transactional
    public Map<String,Object> execute(long memberId,String id) {
        var op=lockOperation(memberId,id);
        if("SUCCEEDED".equals(op.get("status"))) return status(memberId,id);
        if(!"CONFIRMED".equals(op.get("status"))) Asserts.fail("需要客户确认");
        long orderId=((Number)op.get("order_id")).longValue();
        var current=lockOrder(memberId,orderId);
        if(((BigDecimal)current.get("pay_amount")).compareTo((BigDecimal)op.get("amount"))!=0) Asserts.fail("订单金额已变化，请重新预览");
        long revision=lockPolicy();
        requireCurrent(status(memberId,id),revision);
        requireNewCase(orderId);
        var sale=sales.submit(memberId,orderId,op.get("reason").toString());
        // Check the database clock at consumption. A missed deadline rolls back
        // the case, event and confirmation consumption in the same transaction.
        int consumed=db.update("""
                UPDATE shop_agent_stack_operation SET status='SUCCEEDED',case_id=?,consumed_at=NOW()
                WHERE id=? AND status='CONFIRMED' AND consumed_at IS NULL AND expires_at>NOW(6)
                AND EXISTS (SELECT 1 FROM shop_agent_stack_operation_policy
                            WHERE operation_id=? AND policy_epoch=?
                              AND (next_transition_us IS NULL OR
                                   next_transition_us>CAST(UNIX_TIMESTAMP(NOW(6))*1000000.0 AS UNSIGNED)))
                """,sale.get("id"),id,id,revision);
        if(consumed!=1) {
            requireCurrent(status(memberId,id),revision);
            Asserts.fail("操作状态已变化，请重新核实");
        }
        return status(memberId,id);
    }
    public void cancel(long memberId,String id) {
        db.update("UPDATE shop_agent_stack_operation SET status='CANCELLED' WHERE id=? AND member_id=? AND status IN ('PREVIEW','CONFIRMED')",id,memberId);
    }
}
