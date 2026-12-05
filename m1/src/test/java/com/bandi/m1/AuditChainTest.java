package com.bandi.m1;

import com.bandi.m1.audit.AuditChain;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.run.RunService;
import com.bandi.m1.store.Db;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.sql.PreparedStatement;
import java.util.LinkedHashMap;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class AuditChainTest {
    @TempDir
    Path temp;
    private Db db;
    private RunService runs;

    @BeforeEach
    void setUp() {
        Contracts contracts = TestSupport.contracts();
        db = TestSupport.db(temp);
        runs = new RunService(db, contracts);
    }

    @AfterEach
    void tearDown() {
        db.close();
    }

    @Test
    void digestIsDeterministic() {
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("b", 2);
        payload.put("a", 1);
        String first = AuditChain.digest("run-1", 1, "created", payload, AuditChain.GENESIS_DIGEST);
        String second = AuditChain.digest("run-1", 1, "created", payload, AuditChain.GENESIS_DIGEST);
        assertEquals(first, second);
        assertEquals(64, first.length());
    }

    @Test
    void chainVerifiesAfterAppends() {
        String runId = String.valueOf(runs.create(TestSupport.createBody("create-audit-chain-0001")).get("run_id"));
        Map<String, Object> start = new LinkedHashMap<>();
        start.put("idempotency_key", "start-audit-chain-0001");
        runs.start(runId, start);
        Map<String, Object> audit = runs.audit(runId);
        assertEquals(true, audit.get("ok"));
        assertEquals(2, audit.get("events"));
    }

    @Test
    void tamperedPayloadBreaksChain() {
        String runId = String.valueOf(runs.create(TestSupport.createBody("create-audit-tamper-0001")).get("run_id"));
        db.tx(connection -> {
            try (PreparedStatement statement = connection.prepareStatement(
                    "UPDATE run_events SET payload_json = ? WHERE run_id = ? AND seq_no = 1")) {
                statement.setString(1, "{\"tampered\":true}");
                statement.setString(2, runId);
                statement.executeUpdate();
            }
            return null;
        });
        Map<String, Object> audit = runs.audit(runId);
        assertEquals(false, audit.get("ok"));
        assertTrue(audit.get("first_bad_seq") != null);
    }

    @Test
    void auditHeadEqualsLastDigest() {
        String runId = String.valueOf(runs.create(TestSupport.createBody("create-audit-head-0001")).get("run_id"));
        Map<String, Object> audit = runs.audit(runId);
        String head = String.valueOf(audit.get("head"));
        assertEquals(head, runs.get(runId).get("audit_head"));
        assertFalse(head.equals(AuditChain.GENESIS_DIGEST));
    }
}
