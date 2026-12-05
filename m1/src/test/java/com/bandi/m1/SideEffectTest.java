package com.bandi.m1;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.http.ApiException;
import com.bandi.m1.policy.ToolPolicy;
import com.bandi.m1.run.RunService;
import com.bandi.m1.sideeffect.SideEffectService;
import com.bandi.m1.store.Db;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SideEffectTest {
    @TempDir
    Path temp;
    private Db db;
    private RunService runs;
    private ToolPolicy tools;

    @BeforeEach
    void setUp() {
        Contracts contracts = TestSupport.contracts();
        db = TestSupport.db(temp);
        ApprovalService approvals = new ApprovalService(db, contracts);
        runs = new RunService(db, contracts);
        tools = new ToolPolicy(db, contracts, approvals);
    }

    @AfterEach
    void tearDown() {
        db.close();
    }

    private String startedRun() {
        String runId = String.valueOf(runs.create(TestSupport.createBody("create-side-0001")).get("run_id"));
        Map<String, Object> start = new LinkedHashMap<>();
        start.put("idempotency_key", "start-side-0001");
        start.put("reserve_micro_usd", 200000);
        runs.start(runId, start);
        return runId;
    }

    private Map<String, Object> call(String runId, String tool) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("tool", tool);
        body.put("args", Map.of("path", "README.md"));
        return tools.request(runId, body);
    }

    @Test
    void issueSetsIssuedAndAckClearsIt() {
        String runId = startedRun();
        Map<String, Object> response = call(runId, "fs.read");
        int attemptNo = ((Number) response.get("attempt_no")).intValue();
        db.tx(connection -> {
            assertTrue(SideEffectService.hasIssued(connection, runId));
            return null;
        });
        Map<String, Object> ack = new LinkedHashMap<>();
        ack.put("receipt", Map.of("ok", true, "bytes", 12));
        tools.ack(runId, attemptNo, ack);
        db.tx(connection -> {
            assertFalse(SideEffectService.hasIssued(connection, runId));
            assertEquals(1, SideEffectService.count(connection, runId));
            return null;
        });
    }

    @Test
    void ackWithSameReceiptIsIdempotent() {
        String runId = startedRun();
        int attemptNo = ((Number) call(runId, "fs.read").get("attempt_no")).intValue();
        Map<String, Object> ack = new LinkedHashMap<>();
        ack.put("receipt", Map.of("ok", true));
        tools.ack(runId, attemptNo, ack);
        tools.ack(runId, attemptNo, ack);
    }

    @Test
    void ackWithDifferentReceiptConflicts() {
        String runId = startedRun();
        int attemptNo = ((Number) call(runId, "fs.read").get("attempt_no")).intValue();
        Map<String, Object> first = new LinkedHashMap<>();
        first.put("receipt", Map.of("ok", true, "n", 1));
        tools.ack(runId, attemptNo, first);
        Map<String, Object> second = new LinkedHashMap<>();
        second.put("receipt", Map.of("ok", true, "n", 2));
        ApiException error = assertThrows(ApiException.class, () -> tools.ack(runId, attemptNo, second));
        assertEquals(409, error.status());
        assertEquals("receipt_conflict", error.code());
    }

    @Test
    void ackUnknownAttemptReturns400() {
        String runId = startedRun();
        Map<String, Object> ack = new LinkedHashMap<>();
        ack.put("receipt", Map.of("ok", true));
        ApiException error = assertThrows(ApiException.class, () -> tools.ack(runId, 99, ack));
        assertEquals(400, error.status());
        assertEquals("unknown_attempt", error.code());
    }

    @Test
    void processRestartStillSeesIssuedAttempt() {
        String runId = startedRun();
        call(runId, "fs.read");
        db.tx(connection -> {
            assertTrue(SideEffectService.hasIssued(connection, runId));
            return null;
        });
        Map<String, Object> resume = new LinkedHashMap<>();
        resume.put("idempotency_key", "resume-side-0001");
        assertEquals("outcome_unknown", runs.resume(runId, resume).get("status"));
    }
}
