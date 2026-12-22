package com.macro.mall.shopagentstack;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Nested;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.test.context.junit.jupiter.SpringJUnitConfig;
import org.springframework.transaction.annotation.EnableTransactionManagement;
import org.springframework.transaction.support.TransactionTemplate;
import javax.sql.DataSource;
import java.util.concurrent.*;
import org.springframework.jdbc.core.JdbcTemplate;
import com.macro.mall.common.exception.ApiException;
import java.sql.Timestamp;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import static org.awaitility.Awaitility.await;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

public class AgentOperationTest {
    private final JdbcTemplate db=mock(JdbcTemplate.class);
    private final AfterSaleService sales=mock(AfterSaleService.class);
    private final AgentOperationService service=new AgentOperationService(db,sales);

    @Test void expiredConfirmedOperationCannotSubmit() {
        when(db.queryForList(contains("FOR UPDATE"),eq("operation"),eq(1L)))
                .thenReturn(List.of(Map.of("status","CONFIRMED","order_id",11L,"amount",java.math.BigDecimal.TEN)));
        when(db.queryForList(anyString(),eq(11L),eq(1L)))
                .thenReturn(List.of(Map.of("pay_amount",java.math.BigDecimal.TEN)));
        when(db.queryForObject(contains("knowledge_epoch"),eq(Long.class))).thenReturn(1L);
        when(db.queryForList(contains("policy_changed"),eq("operation"),eq(1L)))
                .thenReturn(List.of(new java.util.HashMap<>(Map.of("policy_epoch",1L,"policy_changed",0,"expired",1,
                        "expires_at",Timestamp.from(Instant.now().minusSeconds(1))))));
        assertEquals(410,assertThrows(ApiException.class,()->service.execute(1,"operation")).getErrorCode().getCode());
        verifyNoInteractions(sales);
    }

    @Test void previewCannotSkipConfirmation() {
        when(db.queryForList(anyString(),eq("operation"),eq(1L))).thenReturn(List.of(Map.of("status","PREVIEW","expires_at",Timestamp.from(Instant.now().plusSeconds(60)))));
        assertThrows(ApiException.class,()->service.execute(1,"operation"));
        verifyNoInteractions(sales);
    }

    @Test void expiredOrUnknownGrantCannotResolveIdentity() {
        when(db.queryForList(anyString(),anyString())).thenReturn(List.of());
        assertThrows(ApiException.class,()->service.identify("expired-synthetic-token"));
        verifyNoInteractions(sales);
    }

    @Test void publicPolicyCheckpointUsesDatabaseEpochClockAndEarliestBoundary() {
        java.util.Map<String,Object> row=new java.util.HashMap<>();
        row.put("epoch", 97L);
        row.put("now_us", 1000000L);
        row.put("next_start_us", 2000000L);
        row.put("next_end_us", 1500000L);
        when(db.queryForMap(argThat(sql->
            sql.contains("shop_agent_stack_knowledge_epoch") &&
            sql.contains("m.visibility='CUSTOMER'") &&
            sql.contains("m.index_status='READY'") &&
            sql.contains("UNIX_TIMESTAMP(NOW(6))")))).thenReturn(row);
        PolicyService.CatalogCheckpoint result=new PolicyService(db).checkpoint();
        assertEquals(97L,result.epoch());
        assertEquals(1000000L,result.serverTimeUs());
        assertEquals(1500000L,result.nextTransitionUs());
        verify(db,times(1)).queryForMap(anyString());
    }

    @Test void publicPolicyCheckpointSupportsNoScheduledTransition() {
        java.util.Map<String,Object> row=new java.util.HashMap<>();
        row.put("epoch", 0L);
        row.put("now_us", 2000000L);
        row.put("next_start_us", null);
        row.put("next_end_us", null);
        when(db.queryForMap(anyString())).thenReturn(row);
        var result=new PolicyService(db).checkpoint();
        assertNull(result.nextTransitionUs());
    }

    @Test void stalePolicyBoundaryNeverGrantsCachedRead() {
        when(db.queryForMap(anyString())).thenReturn(Map.of(
            "epoch",17L,"now_us",2000000L,"next_start_us",1900000L));
        assertThrows(IllegalStateException.class,()->new PolicyService(db).checkpoint());
    }

    @Test void checkpointSerializationRetainsNullBoundaryUnderPortalGlobalObjectMapper() throws Exception {
        var mapper=new com.fasterxml.jackson.databind.ObjectMapper();
        mapper.setSerializationInclusion(com.fasterxml.jackson.annotation.JsonInclude.Include.NON_NULL);
        String json=mapper.writeValueAsString(new PolicyService.CatalogCheckpoint(97L,1234567L,null));
        assertTrue(json.contains("\"nextTransitionUs\":null"),
            "The Agent requires an explicit NULL boundary rather than an omitted field");
        assertTrue(json.contains("\"serverTimeUs\":1234567"));
    }

    @Configuration @EnableTransactionManagement
    static class Config {
        @Bean DataSource dataSource() {
            return new DriverManagerDataSource("jdbc:h2:mem:policy;MODE=MySQL;DATABASE_TO_LOWER=TRUE;DB_CLOSE_DELAY=-1;LOCK_TIMEOUT=5000", "sa", "");
        }
        @Bean JdbcTemplate jdbc(DataSource ds) { return new JdbcTemplate(ds); }
        @Bean DataSourceTransactionManager transactionManager(DataSource ds) { return new DataSourceTransactionManager(ds); }
        @Bean TransactionTemplate tx(DataSourceTransactionManager manager) { return new TransactionTemplate(manager); }
        @Bean AfterSaleService sales(JdbcTemplate jdbc) { return new AfterSaleService(jdbc); }
        @Bean AgentOperationService operations(JdbcTemplate jdbc, AfterSaleService sales) { return new AgentOperationService(jdbc,sales); }
        @Bean PolicyService policies(JdbcTemplate jdbc) { return new PolicyService(jdbc); }
    }

    // MySQL invokes SHA2 when publishing clauses. H2 lacks this SQL function.
    public static String sha2(String content, int bits) throws Exception {
        assertEquals(256,bits);
        return java.util.HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256")
                .digest(content.getBytes(java.nio.charset.StandardCharsets.UTF_8)));
    }

    // Simulate crossing a deadline after the case event was written but before
    // consuming its authorization, without relying on transaction clock behavior.
    public static class ExpireDuringSubmission implements org.h2.api.Trigger {
        @Override public void fire(java.sql.Connection connection,Object[] before,Object[] after) throws java.sql.SQLException {
            try(var update=connection.createStatement()) {
                update.executeUpdate("UPDATE shop_agent_stack_operation SET expires_at=NOW() WHERE status='CONFIRMED'");
            }
        }
    }

    @Nested @SpringJUnitConfig(Config.class)
    class Transactions {
        @Autowired JdbcTemplate jdbc;
        @Autowired AgentOperationService ops;
        @Autowired PolicyService policies;
        @Autowired TransactionTemplate tx;

        @BeforeEach void setup() {
            jdbc.execute("DROP ALL OBJECTS");
            jdbc.execute("CREATE DOMAIN UNSIGNED AS BIGINT");
            jdbc.execute("CREATE ALIAS SHA2 FOR 'com.macro.mall.shopagentstack.AgentOperationTest.sha2'");
            jdbc.execute("CREATE TABLE oms_order(id BIGINT PRIMARY KEY,member_id BIGINT,status INT,pay_amount DECIMAL(10,2),delete_status INT)");
            jdbc.update("INSERT INTO oms_order VALUES(11,7,1,49.90,0)");
            jdbc.execute("CREATE TABLE shop_agent_stack_after_sale(id BIGINT PRIMARY KEY AUTO_INCREMENT,order_id BIGINT UNIQUE,member_id BIGINT,reason VARCHAR(500),amount DECIMAL(10,2))");
            jdbc.execute("CREATE TABLE shop_agent_stack_after_sale_event(id BIGINT PRIMARY KEY AUTO_INCREMENT,case_id BIGINT,actor VARCHAR(80),action VARCHAR(40),note VARCHAR(500),created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)");
            jdbc.execute("CREATE TABLE shop_agent_stack_policy(id BIGINT PRIMARY KEY AUTO_INCREMENT,title VARCHAR(120),content TEXT,author_id BIGINT,version INT,status VARCHAR(20) DEFAULT 'DRAFT',created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,published_at TIMESTAMP)");
            jdbc.update("INSERT INTO shop_agent_stack_policy(title,content,author_id,version,status,published_at) VALUES('售后','整单申请',9,1,'PUBLISHED',NOW())");
            for(String name:List.of("004-p2","005-p3-policies","006-p3c-index-outbox","013-operation-policy"))
                jdbc.execute("RUNSCRIPT FROM '../../../deploy/mysql/migrations/"+name+".sql'");
        }

        @Test void oldUnboundConfirmationCannotSubmit() {
            jdbc.update("INSERT INTO shop_agent_stack_operation(id,member_id,order_id,reason,amount,confirmation_hash,expires_at,status) VALUES('legacy',7,11,'旧授权',49.90,'none',TIMESTAMPADD(MINUTE,10,NOW()),'CONFIRMED')");
            var rejection=assertThrows(ApiException.class,()->ops.execute(7,"legacy"));
            assertEquals(409,rejection.getErrorCode().getCode());
            assertEquals(true,ops.status(7,"legacy").get("policy_changed"));
            assertEquals(0,jdbc.queryForObject("SELECT COUNT(*) FROM shop_agent_stack_after_sale",Integer.class));
        }

        private record Preview(String id,String token) {}
        private Preview preview() {
            var op=ops.preview(7,11,"整单申请");
            assertEquals(false,op.get("expired"));
            assertEquals(false,op.get("policy_changed"));
            return new Preview(op.get("id").toString(),op.get("confirmationToken").toString());
        }
        private void confirm(Preview p) {
            assertEquals("CONFIRMED",ops.confirm(7,p.id,p.token).get("status"));
        }
        private void rejected(long code,org.junit.jupiter.api.function.Executable action) {
            assertEquals(code,assertThrows(ApiException.class,action).getErrorCode().getCode());
        }
        private void writes(int expected) {
            assertEquals(expected,jdbc.queryForObject("SELECT COUNT(*) FROM shop_agent_stack_after_sale",Integer.class));
            assertEquals(expected,jdbc.queryForObject("SELECT COUNT(*) FROM shop_agent_stack_after_sale_event WHERE action='SUBMITTED'",Integer.class));
            assertEquals(expected,jdbc.queryForObject("SELECT COUNT(*) FROM shop_agent_stack_operation WHERE consumed_at IS NOT NULL",Integer.class));
        }

        @Test void migrationKeepsOldReceiptsAndNeverBackfillsPendingAuthorization() {
            jdbc.update("INSERT INTO shop_agent_stack_operation(id,member_id,order_id,reason,amount,confirmation_hash,expires_at,status,case_id,consumed_at) VALUES('done',7,11,'已提交',49.90,'none',NOW(),'SUCCEEDED',42,NOW())");
            jdbc.execute("RUNSCRIPT FROM '../../../deploy/mysql/migrations/013-operation-policy.sql'");
            policies.withdraw(1);
            var receipt=ops.execute(7,"done");
            assertEquals("SUCCEEDED",receipt.get("status"));
            assertEquals(42L,receipt.get("case_id"));
            assertEquals(false,receipt.get("policy_changed"));
            assertNull(receipt.get("policy_epoch"));
            assertFalse(receipt.containsKey("confirmation_hash"));
            assertEquals(0,jdbc.queryForObject("SELECT COUNT(*) FROM shop_agent_stack_operation_policy",Integer.class));
        }

        @Test void onlyOwnerMayReadConfirmExecuteOrCancelAndCancellationIsFinal() {
            assertThrows(ApiException.class,()->ops.preview(8,11,"越权"));
            var p=preview();
            assertThrows(ApiException.class,()->ops.status(8,p.id));
            assertThrows(ApiException.class,()->ops.confirm(8,p.id,p.token));
            confirm(p);
            assertThrows(ApiException.class,()->ops.execute(8,p.id));
            ops.cancel(8,p.id);
            assertEquals("CONFIRMED",ops.status(7,p.id).get("status"));
            ops.cancel(7,p.id);
            assertThrows(ApiException.class,()->ops.confirm(7,p.id,p.token));
            assertThrows(ApiException.class,()->ops.execute(7,p.id));
            assertEquals("CANCELLED",ops.status(7,p.id).get("status"));
            writes(0);
        }

        @Test void expiryDuringSubmissionRollsBackCaseAndEvent() {
            var p=preview();
            confirm(p);
            jdbc.execute("CREATE TRIGGER expire_authorization AFTER INSERT ON shop_agent_stack_after_sale_event "
                    +"FOR EACH ROW CALL '"+ExpireDuringSubmission.class.getName()+"'");
            rejected(410,()->ops.execute(7,p.id));
            assertEquals("CONFIRMED",ops.status(7,p.id).get("status"));
            writes(0);
        }

        @Test void failedConsumptionRollsBackCaseAndEvent() {
            var p=preview();
            confirm(p);
            jdbc.execute("ALTER TABLE shop_agent_stack_operation ADD CONSTRAINT simulate_failure CHECK (status<>'SUCCEEDED')");
            assertThrows(org.springframework.dao.DataIntegrityViolationException.class,()->ops.execute(7,p.id));
            assertEquals("CONFIRMED",ops.status(7,p.id).get("status"));
            writes(0);
            jdbc.execute("ALTER TABLE shop_agent_stack_operation DROP CONSTRAINT simulate_failure");
            ops.execute(7,p.id);
            writes(1);
        }

        @Test void failedPublicationLeavesPolicyAndConfirmationIntact() {
            var p=preview();
            confirm(p);
            long replacement=policies.draft("售后","修订",9,"CUSTOMER",1L);
            jdbc.update("INSERT INTO shop_agent_stack_policy_index_job(revision) VALUES(2)");
            assertThrows(org.springframework.dao.DuplicateKeyException.class,()->policies.publish(replacement));
            assertEquals("PUBLISHED",jdbc.queryForObject("SELECT status FROM shop_agent_stack_policy WHERE id=1",String.class));
            assertEquals("DRAFT",jdbc.queryForObject("SELECT status FROM shop_agent_stack_policy WHERE id=?",String.class,replacement));
            assertEquals(0,jdbc.queryForObject("SELECT COUNT(*) FROM shop_agent_stack_policy_clause WHERE policy_id=?",Integer.class,replacement));
            assertEquals(1L,policies.checkpoint().epoch());
            assertEquals(false,ops.status(7,p.id).get("policy_changed"));
            ops.execute(7,p.id);
            writes(1);
        }

        @Test void scheduledPolicyBoundaryInvalidatesWithoutAnotherPublication() {
            jdbc.update("UPDATE shop_agent_stack_policy_meta SET effective_to=TIMESTAMPADD(SECOND,2,NOW()) WHERE policy_id=1");
            var checkpoint=policies.checkpoint();
            assertNotNull(checkpoint.nextTransitionUs());
            var p=preview();
            assertEquals(checkpoint.nextTransitionUs(),jdbc.queryForObject(
                    "SELECT next_transition_us FROM shop_agent_stack_operation_policy WHERE operation_id=?",Long.class,p.id));
            confirm(p);
            // H2 UNIX_TIMESTAMP has second resolution. Wait for the recorded
            // DATETIME(6) boundary before taking another catalogue checkpoint.
            await().atMost(5,TimeUnit.SECONDS).until(()->jdbc.queryForObject(
                    "SELECT COUNT(*) FROM shop_agent_stack_policy_meta WHERE effective_to<=NOW(6)",Integer.class)==1);
            assertEquals(true,ops.status(7,p.id).get("policy_changed"));
            assertEquals(checkpoint.epoch(),policies.checkpoint().epoch());
            assertEquals(false,ops.status(7,p.id).get("expired"));
            rejected(409,()->ops.execute(7,p.id));
            writes(0);
        }

        // Hold the first transaction open and verify the second actually reaches
        // a database lock wait before we commit. Never infer blocking from a sleep.
        private void interleave(Runnable first,Runnable second) throws Exception {
            var worker=Executors.newSingleThreadExecutor();
            try {
                var blocked=tx.execute(transaction->{
                    first.run();
                    var waiting=worker.submit(second);
                    await().pollInSameThread().atMost(3,TimeUnit.SECONDS).until(
                            ()->jdbc.queryForObject("SELECT COUNT(*) FROM INFORMATION_SCHEMA.SESSIONS WHERE BLOCKER_ID=SESSION_ID()",Integer.class)>0);
                    return waiting;
                });
                blocked.get(5,TimeUnit.SECONDS);
            } finally { worker.shutdownNow(); }
        }

        @Test void publicationWinsBeforeExecuteAndStaleConfirmationIsRejected() throws Exception {
            var p=preview();
            confirm(p);
            long replacement=policies.draft("售后","修订",9,"CUSTOMER",1L);
            interleave(()->policies.publish(replacement),()->rejected(409,()->ops.execute(7,p.id)));
            assertEquals(true,ops.status(7,p.id).get("policy_changed"));
            writes(0);
        }

        @Test void executeWinsBeforeWithdrawalAndReceiptStaysFinal() throws Exception {
            var p=preview();
            confirm(p);
            interleave(()->ops.execute(7,p.id),()->policies.withdraw(1));
            var receipt=ops.status(7,p.id);
            assertEquals("SUCCEEDED",receipt.get("status"));
            assertEquals(false,receipt.get("policy_changed"));
            assertEquals(receipt,ops.execute(7,p.id));
            writes(1);
        }

        @Test void previewWaitsForPublicationThenBindsNewRevision() throws Exception {
            long replacement=policies.draft("售后","修订",9,"CUSTOMER",1L);
            interleave(()->policies.publish(replacement),()->{
                var p=preview();
                assertEquals(2L,ops.status(7,p.id).get("policy_epoch"));
                confirm(p);
            });
            writes(0);
        }

        @Test void publicationRequiresNewPreviewAndNewCustomerConfirmation() {
            var old=preview();
            var id=policies.draft("售后","新增条件",9,"CUSTOMER",1L);
            assertEquals(false,ops.status(7,old.id).get("policy_changed"));
            policies.publish(id);
            assertEquals(true,ops.status(7,old.id).get("policy_changed"));
            assertEquals(1L,ops.status(7,old.id).get("policy_epoch"));
            rejected(409,()->ops.confirm(7,old.id,old.token));
            assertEquals("PREVIEW",ops.status(7,old.id).get("status"));
            assertEquals("SUPERSEDED",jdbc.queryForObject("SELECT status FROM shop_agent_stack_policy WHERE id=1",String.class));
            assertEquals("PUBLISHED",jdbc.queryForObject("SELECT status FROM shop_agent_stack_policy WHERE id=?",String.class,id));
            assertEquals(1,jdbc.queryForObject("SELECT COUNT(*) FROM shop_agent_stack_policy_index_job WHERE revision=2",Integer.class));
            var fresh=preview();
            assertEquals(2L,ops.status(7,fresh.id).get("policy_epoch"));
            assertThrows(ApiException.class,()->ops.confirm(7,fresh.id,old.token));
            assertThrows(ApiException.class,()->ops.execute(7,fresh.id));
            writes(0);
            confirm(fresh);
            ops.execute(7,fresh.id);
            writes(1);
        }

        @Test void withdrawalBetweenConfirmAndExecuteRejectsOldAuthorization() {
            var p=preview();
            confirm(p);
            policies.withdraw(1);
            rejected(409,()->ops.execute(7,p.id));
            rejected(409,()->ops.confirm(7,p.id,p.token));
            writes(0);
        }

        @Test void expiryBeforeAndAfterConfirmationRequiresNewPreview() {
            var expired=preview();
            var confirmed=preview();
            confirm(confirmed);
            jdbc.update("UPDATE shop_agent_stack_operation SET expires_at=NOW()");
            assertEquals(true,ops.status(7,expired.id).get("expired"));
            rejected(410,()->ops.confirm(7,expired.id,expired.token));
            rejected(410,()->ops.execute(7,confirmed.id));
            var fresh=preview();
            assertThrows(ApiException.class,()->ops.confirm(7,fresh.id,confirmed.token));
            writes(0);
            confirm(fresh);
            ops.execute(7,fresh.id);
            writes(1);
        }

        @Test void concurrentExecuteAndLostResponseReplayReturnOneReceipt() throws Exception {
            var p=preview();
            confirm(p);
            var workers=Executors.newFixedThreadPool(2);
            try {
                var calls=workers.invokeAll(List.<Callable<Map<String,Object>>>of(
                        ()->ops.execute(7,p.id),()->ops.execute(7,p.id)));
                var receipt=calls.get(0).get();
                assertEquals("SUCCEEDED",receipt.get("status"));
                assertNotNull(receipt.get("case_id"));
                assertEquals(receipt,calls.get(1).get());
                policies.withdraw(1);
                jdbc.update("UPDATE shop_agent_stack_operation SET expires_at=NOW()");
                assertEquals(receipt.get("case_id"),ops.status(7,p.id).get("case_id"));
                assertEquals(receipt.get("case_id"),ops.execute(7,p.id).get("case_id"));
                assertEquals(receipt.get("case_id"),ops.confirm(7,p.id,p.token).get("case_id"));
                assertFalse(receipt.containsKey("confirmationToken"));
                assertFalse(receipt.containsKey("confirmation_hash"));
                writes(1);
            } finally { workers.shutdownNow(); }
        }
    }
}
