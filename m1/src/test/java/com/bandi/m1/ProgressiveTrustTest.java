package com.bandi.m1;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.audit.AuditChain;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.policy.ToolPolicy;
import com.bandi.m1.run.RunService;
import com.bandi.m1.store.Db;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

/** 渐进授权：双审连续成功降单审，失败/拒绝立即收回。 */
class ProgressiveTrustTest {
    @TempDir
    Path temp;
    private Contracts contracts;
    private Db db;
    private RunService runs;
    private ApprovalService approvals;
    private ToolPolicy tools;

    @BeforeEach
    void setUp() {
        contracts = TestSupport.contracts();
        db = TestSupport.db(temp);
        approvals = new ApprovalService(db, contracts, 1800, 1_000_000, 3);
        runs = new RunService(db, contracts);
        tools = new ToolPolicy(db, contracts, approvals);
    }

    @AfterEach
    void tearDown() {
        db.close();
    }

    private String startRun(String suffix, long budget) {
        Map<String, Object> body = TestSupport.createBody("trust-create-" + suffix);
        body.put("budget_micro_usd", budget);
        String runId = String.valueOf(runs.create(body).get("run_id"));
        Map<String, Object> start = new LinkedHashMap<>();
        start.put("idempotency_key", "trust-start-" + suffix);
        start.put("reserve_micro_usd", budget);
        runs.start(runId, start);
        return runId;
    }

    private String requestDelete(String runId) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("tool", "fs.delete");
        body.put("args", Map.of("path", "old.log"));
        return String.valueOf(tools.request(runId, body).get("approval_id"));
    }

    private void approveTwice(String runId, String approvalId, String suffix) {
        approvals.resolve(runId, resolveBody(approvalId, "alice", "approved", "trust-a-" + suffix));
        approvals.resolve(runId, resolveBody(approvalId, "bob", "approved", "trust-b-" + suffix));
    }

    private Map<String, Object> resolveBody(String approvalId, String operator,
                                            String decision, String key) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("approval_id", approvalId);
        body.put("operator", operator);
        body.put("decision", decision);
        body.put("idempotency_key", key);
        return body;
    }

    private void successfulDelete(String suffix) {
        String runId = startRun(suffix, 2_000_000);
        String approvalId = requestDelete(runId);
        approveTwice(runId, approvalId, suffix);
        Map<String, Object> retry = new LinkedHashMap<>();
        retry.put("tool", "fs.delete");
        retry.put("args", Map.of("path", "old.log"));
        retry.put("approval_id", approvalId);
        Map<String, Object> first = tools.request(runId, retry);
        tools.ack(runId, ((Number) first.get("attempt_no")).intValue(),
                Map.of("receipt", Map.of("deleted", 1)));
        Map<String, Object> finish = new LinkedHashMap<>();
        finish.put("idempotency_key", "trust-finish-" + suffix);
        finish.put("outcome", "succeeded");
        finish.put("charge_micro_usd", 1000);
        finish.put("attempts", List.of(Map.of(
                "attempt_no", first.get("attempt_no"),
                "receipt", Map.of("deleted", 1))));
        runs.finish(runId, finish);
    }

    @Test
    void threeSuccessfulDualApprovalsDowngradeToSingleApproval() {
        for (int i = 1; i <= 3; i++) {
            successfulDelete("000" + i);
        }
        String runId = startRun("0004", 2_000_000);
        String approvalId = requestDelete(runId);
        Map<String, Object> approval = approvals.get(db.connection(), approvalId).orElseThrow();
        assertEquals(1, approval.get("approval_level"));
        assertEquals(1, approval.get("required_approvals"));
        assertEquals(3, trustRow("fs.delete"));
        List<Map<String, Object>> events = AuditChain.list(db.connection(), runId);
        assertTrue(events.stream().anyMatch(event -> "approval_requested".equals(event.get("event_type"))));
    }

    @Test
    void failedRunResetsTrustToDualApproval() {
        for (int i = 1; i <= 3; i++) {
            successfulDelete("100" + i);
        }
        String failed = startRun("2001", 500_000);
        Map<String, Object> finish = new LinkedHashMap<>();
        finish.put("idempotency_key", "trust-failed-finish");
        finish.put("outcome", "failed");
        finish.put("charge_micro_usd", 0);
        finish.put("attempts", List.of());
        runs.finish(failed, finish);

        String runId = startRun("2002", 2_000_000);
        String approvalId = requestDelete(runId);
        Map<String, Object> approval = approvals.get(db.connection(), approvalId).orElseThrow();
        assertEquals(2, approval.get("approval_level"));
        assertEquals(2, approval.get("required_approvals"));
        assertEquals(0, trustRow("fs.delete"));
        List<Map<String, Object>> events = AuditChain.list(db.connection(), failed);
        assertTrue(events.stream().anyMatch(event -> "trust_changed".equals(event.get("event_type"))));
    }

    @Test
    void deniedSingleApprovalAlsoResetsTrust() {
        for (int i = 1; i <= 3; i++) {
            successfulDelete("300" + i);
        }
        String runId = startRun("3004", 2_000_000);
        String approvalId = requestDelete(runId);
        Map<String, Object> denied = approvals.resolve(runId,
                resolveBody(approvalId, "alice", "denied", "trust-deny-0001"));
        assertEquals("cancelled", denied.get("run_status"));
        assertEquals(0, trustRow("fs.delete"));

        String next = startRun("3005", 2_000_000);
        String nextApproval = requestDelete(next);
        Map<String, Object> approval = approvals.get(db.connection(), nextApproval).orElseThrow();
        assertEquals(2, approval.get("required_approvals"));
    }

    private int trustRow(String tool) {
        try (var statement = db.connection().prepareStatement(
                "SELECT successes FROM approval_trust WHERE assignee = 'coder-01' AND tool_name = ?")) {
            statement.setString(1, tool);
            try (var rows = statement.executeQuery()) {
                return rows.next() ? rows.getInt("successes") : -1;
            }
        } catch (Exception exc) {
            throw new IllegalStateException("read trust row failed", exc);
        }
    }
}
