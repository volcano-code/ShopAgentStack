package com.macro.mall.shopagentstack;

import com.macro.mall.common.exception.ApiException;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;

import java.util.List;
import java.util.Map;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.*;

class OrderEvidenceTest {
    private JdbcTemplate db;
    private AgentOperationService service;

    @BeforeEach void setup() {
        db=new JdbcTemplate(new DriverManagerDataSource(
                "jdbc:h2:mem:"+UUID.randomUUID()+";MODE=MySQL;DATABASE_TO_LOWER=TRUE;DB_CLOSE_DELAY=-1","sa",""));
        service=new AgentOperationService(db,null);
        db.execute("""
            CREATE TABLE oms_order(id BIGINT PRIMARY KEY,order_sn VARCHAR(64),member_id BIGINT,
                status INT,pay_amount DECIMAL(10,2),create_time TIMESTAMP,payment_time TIMESTAMP,
                freight_amount DECIMAL(10,2),delete_status INT,receiver_phone VARCHAR(64))
            """);
        db.execute("""
            CREATE TABLE oms_order_item(id BIGINT PRIMARY KEY,order_id BIGINT,product_name VARCHAR(64),
                product_quantity INT,product_price DECIMAL(10,2),product_id BIGINT,real_amount DECIMAL(10,2),
                product_sku_id BIGINT,product_sku_code VARCHAR(50))
            """);
        db.execute("""
            CREATE TABLE pms_product(id BIGINT PRIMARY KEY,name VARCHAR(64),publish_status INT,
                 delete_status INT,sub_title VARCHAR(255))
            """);
        db.execute("CREATE TABLE pms_sku_stock(id BIGINT PRIMARY KEY,product_id BIGINT,sku_code VARCHAR(50),sp_data VARCHAR(500))");
        db.update("INSERT INTO oms_order VALUES(11,'ORD',7,1,122.98,NOW(),NOW(),3,0,'private-phone')");
        db.update("INSERT INTO oms_order_item VALUES(100,11,'杯子',2,89.99,30,59.99,31,'cup-1')");
        db.update("INSERT INTO pms_product VALUES(30,'杯子',1,0,'1.2 L，蓝色')");
        db.update("INSERT INTO pms_sku_stock VALUES(31,30,'cup-1',?)","[{\"key\":\"规格\",\"value\":\"1200 mL，蓝色\"}]");
    }

    @SuppressWarnings("unchecked")
    private Map<String,Object> cup() {
        return ((List<Map<String,Object>>)service.order(7,11).get("items")).get(0);
    }

    @Test void reconcilesDiscountedUnitWithFreightAndQuantity() {
        var item=cup();
        assertEquals(5999L,item.get("item_paid_cents"));
        assertEquals(1200,item.get("capacity_ml"));
        assertEquals(30L,item.get("product_id"));
        assertEquals("cup-1",item.get("product_sku_code"));
        assertFalse(item.containsKey("sp_data"));
        assertFalse(item.containsKey("real_amount"));
        assertFalse(service.order(7,11).toString().contains("private-phone"));
    }

    @Test void standardCheckoutWithOptionalCartFieldsAndZeroFreight() throws Exception {
        db.execute("ALTER TABLE oms_order MODIFY COLUMN status TINYINT");
        db.update("UPDATE oms_order SET freight_amount=0,pay_amount=29");
        db.update("UPDATE oms_order_item SET product_sku_code=NULL,product_name=NULL,product_quantity=1,real_amount=29");
        db.update("UPDATE pms_product SET sub_title='300 mL，透明，单只'");
        db.update("UPDATE pms_sku_stock SET sp_data=?", "[{\"key\":\"规格\",\"value\":\"300 mL，透明，单只\"}]");
        var item=cup();
        assertEquals("杯子",item.get("product_name"));
        assertEquals("cup-1",item.get("product_sku_code"));
        assertEquals(300,item.get("capacity_ml"));
        assertEquals(2900L,item.get("item_paid_cents"));
        var mapper=new com.fasterxml.jackson.databind.ObjectMapper()
                .setSerializationInclusion(com.fasterxml.jackson.annotation.JsonInclude.Include.NON_NULL);
        var wire=mapper.readTree(mapper.writeValueAsBytes(service.order(7,11)));
        assertTrue(wire.get("status").isIntegralNumber());
        assertTrue(wire.get("items").get(0).get("item_paid_cents").isIntegralNumber());
        db.update("UPDATE oms_order_item SET product_sku_code='wrong'");
        assertNull(cup().get("capacity_ml"));
        db.update("UPDATE oms_order SET freight_amount=NULL");
        assertNull(cup().get("item_paid_cents"));
    }

    @Test void rejectsForeignOrDeletedOrdersBeforeDetail() {
        assertTrue(service.orders(8).isEmpty());
        assertThrows(ApiException.class,()->service.order(8,11));
        db.update("UPDATE oms_order SET delete_status=1");
        assertThrows(ApiException.class,()->service.order(7,11));
    }

    @Test void doesNotInferMissingAllocationOrUseUnpaidTotals() {
        db.update("INSERT INTO oms_order_item VALUES(101,11,'背包',1,50,40,10,41,'bag-1')");
        assertNull(cup().get("item_paid_cents"));
        db.update("UPDATE oms_order SET pay_amount=132.98");
        assertEquals(5999L,cup().get("item_paid_cents"));
        db.update("UPDATE oms_order_item SET real_amount=NULL WHERE id=101");
        assertNull(cup().get("item_paid_cents"));
        db.update("UPDATE oms_order_item SET real_amount=10 WHERE id=101");
        db.update("UPDATE oms_order SET status=0");
        assertNull(cup().get("item_paid_cents"));
        db.update("UPDATE oms_order SET status=1,payment_time=NULL");
        assertNull(cup().get("item_paid_cents"));
    }

    @Test void refusesAmbiguousOrChangedSpecificationAndHiddenProduct() {
        db.update("UPDATE pms_product SET sub_title='1.2 L 或 500 mL'");
        assertNull(cup().get("capacity_ml"));
        db.update("UPDATE pms_product SET sub_title='1.3 L'");
        assertNull(cup().get("capacity_ml"));
        db.update("UPDATE pms_product SET sub_title='1.2 L',publish_status=0");
        assertNull(cup().get("capacity_ml"));
        assertEquals(5999L,cup().get("item_paid_cents"));
        assertEquals("杯子",cup().get("product_name"));
    }
}
