package com.bandi.m1;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.http.ApiException;
import com.bandi.m1.policy.ToolPolicy;
import com.bandi.m1.run.RunService;
import com.bandi.m1.store.Db;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

class ApprovalTest {
    @TempDir
    Path temp;
    private Contracts contracts;
    private Db db;
    private RunService runs;
    private ToolPolicy tools;
    private ApprovalService approvals;

    @BeforeEach
    void setUp() {
        contracts = TestSupport.contracts();
        db = TestSupport.db(temp);
        approvals = new ApprovalService(db, contracts);
        runs = new RunService(db, contracts);
        tools = new ToolPolicy(db, contracts, approvals);
    }

    @AfterEach
    void tearDown() {
        db.close();
    }

    private String startedRun(String suffix) {
        String runId = String.valueOf(runs.create(TestSupport.createBody("create-approval-" + suffix)).get("run_id"));
        Map<String, Object> start = new LinkedHashMap<>();
        start.put("idempotency_key", "start-approval-" + suffix);
        start.put("reserve_micro_usd", 200000);
        runs.start(runId, start);
        return runId;
    }

    private Map<String, Object> dangerousCall(String runId) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("tool", "fs.delete");
        body.put("args", Map.of("path", "old.log"));
        return tools.request(runId, body);
    }

    private Map<String, Object> resolveBody(String approvalId, String decision, String key) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("approval_id", approvalId);
        body.put("decision", decision);
        body.put("operator", "ou_owner_01");
        body.put("idempotency_key", key);
        return body;
    }

    @Test
    void dangerousToolEntersWaitingApproval() {
        String runId = startedRun("0001");
        Map<String, Object> response = dangerousCall(runId);
        assertEquals("approval_required", response.get("decision"));
        assertEquals("waiting_approval", runs.get(runId).get("status"));
        String approvalId = String.valueOf(response.get("approval_id"));
        assertEquals(true, approvals.findPending(db.connection(), runId).isPresent());
        assertNotEquals("", approvalId);
    }

    @Test
    void repeatedDangerousCallReusesPendingApproval() {
        String runId = startedRun("0002");
        String first = String.valueOf(dangerousCall(runId).get("approval_id"));
        String second = String.valueOf(dangerousCall(runId).get("approval_id"));
        assertEquals(first, second);
    }

    @Test
    void deniedApprovalCancelsRunWithZeroSideEffects() {
        String runId = startedRun("0003");
        String approvalId = String.valueOf(dangerousCall(runId).get("approval_id"));
        Map<String, Object> response = approvals.resolve(runId,
                resolveBody(approvalId, "denied", "approval-deny-0001"));
        assertEquals("cancelled", response.get("run_status"));
        assertEquals(0, response.get("side_effects"));
        assertEquals("cancelled", runs.get(runId).get("status"));
    }

    @Test
    void approvedToolCanBeIssuedOnceAndFinished() {
        String runId = startedRun("0004");
        String approvalId = String.valueOf(dangerousCall(runId).get("approval_id"));
        Map<String, Object> resolved = approvals.resolve(runId,
                resolveBody(approvalId, "approved", "approval-approve-0001"));
        assertEquals("running", resolved.get("run_status"));

        Map<String, Object> retry = new LinkedHashMap<>();
        retry.put("tool", "fs.delete");
        retry.put("args", Map.of("path", "old.log"));
        retry.put("approval_id", approvalId);
        Map<String, Object> first = tools.request(runId, retry);
        Map<String, Object> second = tools.request(runId, retry);
        assertEquals("allowed", first.get("decision"));
        assertEquals(first.get("attempt_no"), second.get("attempt_no"));

        Map<String, Object> ack = new LinkedHashMap<>();
        ack.put("receipt", Map.of("deleted", 1));
        tools.ack(runId, ((Number) first.get("attempt_no")).intValue(), ack);

        Map<String, Object> finish = new LinkedHashMap<>();
        finish.put("idempotency_key", "finish-approval-0001");
        finish.put("outcome", "succeeded");
        finish.put("charge_micro_usd", 5000);
        finish.put("attempts", List.of(Map.of(
                "attempt_no", first.get("attempt_no"),
                "receipt", Map.of("deleted", 1))));
        Map<String, Object> result = runs.finish(runId, finish);
        assertEquals("succeeded", result.get("status"));
    }

    @Test
    void conflictingDecisionIsRejected() {
        String runId = startedRun("0005");
        String approvalId = String.valueOf(dangerousCall(runId).get("approval_id"));
        approvals.resolve(runId, resolveBody(approvalId, "approved", "approval-conflict-0001"));
        ApiException error = assertThrows(ApiException.class,
                () -> approvals.resolve(runId, resolveBody(approvalId, "denied", "approval-conflict-0002")));
        assertEquals(409, error.status());
        assertEquals("already_decided", error.code());
    }

    @Test
    void sameDecisionWithAnotherKeyIsIdempotent() {
        String runId = startedRun("0006");
        String approvalId = String.valueOf(dangerousCall(runId).get("approval_id"));
        Map<String, Object> first = approvals.resolve(runId,
                resolveBody(approvalId, "approved", "approval-idem-0001"));
        Map<String, Object> second = approvals.resolve(runId,
                resolveBody(approvalId, "approved", "approval-idem-0002"));
        assertEquals(first.get("run_status"), second.get("run_status"));
    }

    @Test
    void approvalCannotBeUsedOnAnotherRun() {
        String runId = startedRun("0007");
        String otherRun = startedRun("0008");
        String approvalId = String.valueOf(dangerousCall(runId).get("approval_id"));
        approvals.resolve(runId, resolveBody(approvalId, "approved", "approval-cross-0001"));
        Map<String, Object> retry = new LinkedHashMap<>();
        retry.put("tool", "fs.delete");
        retry.put("args", Map.of("path", "old.log"));
        retry.put("approval_id", approvalId);
        ApiException error = assertThrows(ApiException.class, () -> tools.request(otherRun, retry));
        assertEquals(409, error.status());
        assertEquals("approval_run_mismatch", error.code());
    }

    @Test
    void deniedApprovalReleasesReservedBudget() {
        String runId = startedRun("0009");
        Map<String, Object> before = runs.get(runId);
        assertEquals(200000L, ((Map<?, ?>) before.get("budget")).get("reserved"));
        String approvalId = String.valueOf(dangerousCall(runId).get("approval_id"));
        approvals.resolve(runId, resolveBody(approvalId, "denied", "approval-release-0001"));
        Map<String, Object> after = runs.get(runId);
        assertEquals(0L, ((Map<?, ?>) after.get("budget")).get("reserved"));
        assertEquals("cancelled", after.get("status"));
    }
}
