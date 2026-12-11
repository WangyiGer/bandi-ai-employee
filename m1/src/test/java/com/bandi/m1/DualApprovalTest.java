package com.bandi.m1;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.audit.AuditChain;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.http.ApiException;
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
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/** 审批分级：高预算危险动作需要两名不同审批人，第一票不推进 run。 */
class DualApprovalTest {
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
        approvals = new ApprovalService(db, contracts, 1800, 1_000_000);
        runs = new RunService(db, contracts);
        tools = new ToolPolicy(db, contracts, approvals);
    }

    @AfterEach
    void tearDown() {
        db.close();
    }

    private String startedRun(String suffix, long budget) {
        Map<String, Object> body = TestSupport.createBody("dual-create-" + suffix);
        body.put("budget_micro_usd", budget);
        String runId = String.valueOf(runs.create(body).get("run_id"));
        Map<String, Object> start = new LinkedHashMap<>();
        start.put("idempotency_key", "dual-start-" + suffix);
        start.put("reserve_micro_usd", budget);
        runs.start(runId, start);
        return runId;
    }

    private String dangerousRequest(String runId, String path) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("tool", "fs.delete");
        body.put("args", Map.of("path", path));
        return String.valueOf(tools.request(runId, body).get("approval_id"));
    }

    private Map<String, Object> resolve(String runId, String approvalId, String operator,
                                        String decision, String key) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("approval_id", approvalId);
        body.put("decision", decision);
        body.put("operator", operator);
        body.put("idempotency_key", key);
        return approvals.resolve(runId, body);
    }

    @Test
    void highBudgetDangerNeedsTwoDistinctOperators() {
        String runId = startedRun("0001", 2_000_000);
        String approvalId = dangerousRequest(runId, "old.log");
        Map<String, Object> approval = approvals.get(db.connection(), approvalId).orElseThrow();
        assertEquals(2, approval.get("required_approvals"));
        assertEquals(2, approval.get("approval_level"));

        Map<String, Object> first = resolve(runId, approvalId, "alice", "approved", "dual-a-0001");
        assertEquals("pending", first.get("approval_status"));
        assertEquals(1, first.get("approved_count"));
        assertEquals("waiting_approval", runs.get(runId).get("status"));

        ApiException duplicate = assertThrows(ApiException.class,
                () -> resolve(runId, approvalId, "alice", "approved", "dual-a-0002"));
        assertEquals(409, duplicate.status());
        assertEquals("approval_operator_duplicate", duplicate.code());

        Map<String, Object> second = resolve(runId, approvalId, "bob", "approved", "dual-b-0001");
        assertEquals("approved", second.get("approval_status"));
        assertEquals(2, second.get("approved_count"));
        assertEquals("running", second.get("run_status"));
        assertEquals("alice,bob", approvals.get(db.connection(), approvalId).orElseThrow().get("operator"));
        List<Map<String, Object>> events = AuditChain.list(db.connection(), runId);
        assertTrue(hasEvent(events, "approval_partial"));
        assertTrue(hasEvent(events, "approval_resolved"));
    }

    @Test
    void oneRejectionAfterPartialApprovalCancelsImmediately() {
        String runId = startedRun("0002", 2_000_000);
        String approvalId = dangerousRequest(runId, "old.log");
        resolve(runId, approvalId, "alice", "approved", "dual-deny-a-0001");
        Map<String, Object> denied = resolve(runId, approvalId, "bob", "denied", "dual-deny-b-0001");
        assertEquals("cancelled", denied.get("run_status"));
        assertEquals(0, denied.get("side_effects"));
        assertEquals("cancelled", runs.get(runId).get("status"));
        assertEquals(0L, ((Map<?, ?>) runs.get(runId).get("budget")).get("reserved"));
    }

    @Test
    void firstApproverCanEditArgsButSecondCannotRewriteAfterPartial() {
        String runId = startedRun("0003", 2_000_000);
        String approvalId = dangerousRequest(runId, "old.log");

        Map<String, Object> edited = new LinkedHashMap<>();
        edited.put("path", "new.log");
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("approval_id", approvalId);
        body.put("decision", "approved");
        body.put("operator", "alice");
        body.put("idempotency_key", "dual-edit-a-0001");
        body.put("edited_args", edited);
        Map<String, Object> first = approvals.resolve(runId, body);
        assertEquals(true, first.get("edited_args"));
        assertEquals("waiting_approval", first.get("run_status"));

        Map<String, Object> secondBody = new LinkedHashMap<>();
        secondBody.put("approval_id", approvalId);
        secondBody.put("decision", "approved");
        secondBody.put("operator", "bob");
        secondBody.put("idempotency_key", "dual-edit-b-0001");
        secondBody.put("edited_args", Map.of("path", "other.log"));
        ApiException error = assertThrows(ApiException.class, () -> approvals.resolve(runId, secondBody));
        assertEquals(409, error.status());
        assertEquals("edited_args_after_partial_approval", error.code());

        resolve(runId, approvalId, "bob", "approved", "dual-edit-b-0002");
        Map<String, Object> retry = new LinkedHashMap<>();
        retry.put("tool", "fs.delete");
        retry.put("args", Map.of("path", "new.log"));
        retry.put("approval_id", approvalId);
        assertEquals("allowed", tools.request(runId, retry).get("decision"));
    }

    @Test
    void lowBudgetDangerStaysSingleApproval() {
        String runId = startedRun("0004", 500_000);
        String approvalId = dangerousRequest(runId, "old.log");
        Map<String, Object> approval = approvals.get(db.connection(), approvalId).orElseThrow();
        assertEquals(1, approval.get("required_approvals"));
        assertEquals(1, approval.get("approval_level"));
        Map<String, Object> resolved = resolve(runId, approvalId, "alice", "approved", "dual-single-0001");
        assertEquals("running", resolved.get("run_status"));
    }

    private boolean hasEvent(List<Map<String, Object>> events, String type) {
        for (Map<String, Object> event : events) {
            if (type.equals(event.get("event_type")) || type.equals(event.get("type"))) {
                return true;
            }
        }
        return false;
    }
}
