package com.bandi.m1;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.audit.AuditChain;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.contract.Json;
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
import static org.junit.jupiter.api.Assertions.assertTrue;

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
        return dangerousCallWith(runId, "old.log");
    }

    private Map<String, Object> dangerousCallWith(String runId, String path) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("tool", "fs.delete");
        body.put("args", Map.of("path", path));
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
    void differentArgsCannotReusePendingApproval() {
        String runId = startedRun("0010");
        dangerousCallWith(runId, "old.log");
        ApiException error = assertThrows(ApiException.class,
                () -> dangerousCallWith(runId, "other.log"));
        assertEquals(409, error.status());
        assertEquals("approval_scope_mismatch", error.code());
    }

    @Test
    void approvalIsBoundToExactArgs() {
        String runId = startedRun("0011");
        String approvalId = String.valueOf(dangerousCallWith(runId, "old.log").get("approval_id"));
        approvals.resolve(runId, resolveBody(approvalId, "approved", "approval-args-0001"));

        Map<String, Object> changed = new LinkedHashMap<>();
        changed.put("tool", "fs.delete");
        changed.put("args", Map.of("path", "other.log"));
        changed.put("approval_id", approvalId);
        ApiException error = assertThrows(ApiException.class, () -> tools.request(runId, changed));
        assertEquals(409, error.status());
        assertEquals("approval_args_mismatch", error.code());

        Map<String, Object> same = new LinkedHashMap<>();
        same.put("tool", "fs.delete");
        same.put("args", Map.of("path", "old.log"));
        same.put("approval_id", approvalId);
        assertEquals("allowed", tools.request(runId, same).get("decision"));
    }

    @Test
    void approvalIsBoundToTool() {
        String runId = startedRun("0012");
        String approvalId = String.valueOf(dangerousCall(runId).get("approval_id"));
        approvals.resolve(runId, resolveBody(approvalId, "approved", "approval-tool-0001"));

        Map<String, Object> changed = new LinkedHashMap<>();
        changed.put("tool", "shell.exec");
        changed.put("args", Map.of("path", "old.log"));
        changed.put("approval_id", approvalId);
        ApiException error = assertThrows(ApiException.class, () -> tools.request(runId, changed));
        assertEquals(409, error.status());
        assertEquals("approval_tool_mismatch", error.code());
    }

    @Test
    void legacyApprovalWithoutDigestFailsClosed() {
        String runId = startedRun("0014");
        String approvalId = String.valueOf(dangerousCall(runId).get("approval_id"));
        approvals.resolve(runId, resolveBody(approvalId, "approved", "approval-legacy-0001"));
        try (var statement = db.connection().createStatement()) {
            statement.executeUpdate("UPDATE approvals SET args_digest = NULL WHERE approval_id = '" + approvalId + "'");
        } catch (Exception exc) {
            throw new IllegalStateException("clear args digest failed", exc);
        }

        Map<String, Object> retry = new LinkedHashMap<>();
        retry.put("tool", "fs.delete");
        retry.put("args", Map.of("path", "old.log"));
        retry.put("approval_id", approvalId);
        ApiException error = assertThrows(ApiException.class, () -> tools.request(runId, retry));
        assertEquals(409, error.status());
        assertEquals("approval_unbound", error.code());
    }

    @Test
    void expiredApprovalCancelsRunAndReleasesBudget() {
        ApprovalService expiring = new ApprovalService(db, contracts, 0);
        ToolPolicy expiringTools = new ToolPolicy(db, contracts, expiring);
        String runId = startedRun("0013");

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("tool", "fs.delete");
        body.put("args", Map.of("path", "old.log"));
        String approvalId = String.valueOf(expiringTools.request(runId, body).get("approval_id"));

        expiring.sweepExpired();
        Map<String, Object> after = runs.get(runId);
        assertEquals("cancelled", after.get("status"));
        assertEquals(0L, ((Map<?, ?>) after.get("budget")).get("reserved"));
        assertEquals("expired", expiring.get(db.connection(), approvalId).orElseThrow().get("decision"));

        ApiException error = assertThrows(ApiException.class,
                () -> expiring.resolve(runId, resolveBody(approvalId, "approved", "approval-expired-0001")));
        assertEquals(409, error.status());
        assertEquals("approval_expired", error.code());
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
        assertEquals("allowed", first.get("decision"));

        ApiException replay = assertThrows(ApiException.class, () -> tools.request(runId, retry));
        assertEquals(409, replay.status());
        assertEquals("approval_already_issued", replay.code());

        Map<String, Object> ack = new LinkedHashMap<>();
        ack.put("receipt", Map.of("deleted", 1));
        tools.ack(runId, ((Number) first.get("attempt_no")).intValue(), ack);

        ApiException afterAck = assertThrows(ApiException.class, () -> tools.request(runId, retry));
        assertEquals(409, afterAck.status());
        assertEquals("approval_already_issued", afterAck.code());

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

    /** 审批必须有"已请求"与"已裁决"两个可区分的审计事件；只有 requested 不构成放行证据。 */
    @Test
    void approvalLifecycleIsAuditedAsRequestedThenResolved() {
        String runId = startedRun("0020");
        String approvalId = String.valueOf(dangerousCall(runId).get("approval_id"));

        List<Map<String, Object>> beforeResolution = AuditChain.list(db.connection(), runId);
        assertTrue(hasEvent(beforeResolution, "approval_requested", approvalId));
        assertEquals(false, hasEvent(beforeResolution, "approval_resolved", approvalId));
        assertEquals("waiting_approval", payloadOf(beforeResolution, "approval_requested", approvalId).get("to_status"));
        assertEquals("fs.delete", payloadOf(beforeResolution, "approval_requested", approvalId).get("tool"));

        approvals.resolve(runId, resolveBody(approvalId, "approved", "approval-audit-0001"));

        List<Map<String, Object>> afterResolution = AuditChain.list(db.connection(), runId);
        Map<String, Object> resolved = payloadOf(afterResolution, "approval_resolved", approvalId);
        assertEquals("approved", resolved.get("decision"));
        assertEquals("ou_owner_01", resolved.get("operator"));
        assertEquals("fs.delete", resolved.get("tool"));
        assertTrue(seqOf(afterResolution, "approval_resolved", approvalId)
                > seqOf(afterResolution, "approval_requested", approvalId));
        assertEquals(true, AuditChain.verify(db.connection(), runId).get("ok"));
    }

    /** 过期只能留下 expired 事件，不得伪造成 resolved，也不得留下"成功"的口径。 */
    @Test
    void expiredApprovalIsAuditedAsExpiredAndNeverResolved() {
        ApprovalService expiring = new ApprovalService(db, contracts, 0);
        ToolPolicy expiringTools = new ToolPolicy(db, contracts, expiring);
        String runId = startedRun("0021");

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("tool", "fs.delete");
        body.put("args", Map.of("path", "old.log"));
        String approvalId = String.valueOf(expiringTools.request(runId, body).get("approval_id"));

        expiring.sweepExpired();

        List<Map<String, Object>> events = AuditChain.list(db.connection(), runId);
        assertTrue(hasEvent(events, "approval_expired", approvalId));
        assertEquals(false, hasEvent(events, "approval_resolved", approvalId));
        assertEquals("approval_timeout", payloadOf(events, "approval_expired", approvalId).get("reason"));
        assertEquals(true, AuditChain.verify(db.connection(), runId).get("ok"));
    }

    @Test
    void editedArgsAreApprovedAndBoundToNewDigest() {
        String runId = startedRun("0015");
        String approvalId = String.valueOf(dangerousCallWith(runId, "old.log").get("approval_id"));
        Map<String, Object> body = resolveBody(approvalId, "approved", "approval-edit-0001");
        body.put("edited_args", Map.of("path", "new.log"));
        Map<String, Object> resolved = approvals.resolve(runId, body);
        assertEquals(true, resolved.get("edited_args"));
        assertEquals("已按修改后的参数放行，继续执行",
                Json.asObject(resolved.get("card")).get("toast"));

        Map<String, Object> old = new LinkedHashMap<>();
        old.put("tool", "fs.delete");
        old.put("args", Map.of("path", "old.log"));
        old.put("approval_id", approvalId);
        ApiException stale = assertThrows(ApiException.class, () -> tools.request(runId, old));
        assertEquals(409, stale.status());
        assertEquals("approval_args_mismatch", stale.code());

        Map<String, Object> edited = new LinkedHashMap<>();
        edited.put("tool", "fs.delete");
        edited.put("args", Map.of("path", "new.log"));
        edited.put("approval_id", approvalId);
        assertEquals("allowed", tools.request(runId, edited).get("decision"));

        Map<String, Object> resolvedEvent = payloadOf(
                AuditChain.list(db.connection(), runId), "approval_resolved", approvalId);
        assertEquals(true, resolvedEvent.get("edited_args"));
        assertNotEquals(resolvedEvent.get("original_args_digest"), resolvedEvent.get("args_digest"));
        assertEquals(true, AuditChain.verify(db.connection(), runId).get("ok"));
    }

    @Test
    void editedArgsRequireApprovedDecisionAndObjectShape() {
        String runId = startedRun("0016");
        String approvalId = String.valueOf(dangerousCallWith(runId, "old.log").get("approval_id"));

        Map<String, Object> denied = resolveBody(approvalId, "denied", "approval-edit-deny-0001");
        denied.put("edited_args", Map.of("path", "new.log"));
        ApiException notApproved = assertThrows(ApiException.class, () -> approvals.resolve(runId, denied));
        assertEquals(400, notApproved.status());
        assertEquals("edited_args_not_allowed", notApproved.code());

        Map<String, Object> malformed = resolveBody(approvalId, "approved", "approval-edit-bad-0001");
        malformed.put("edited_args", "new.log");
        ApiException badShape = assertThrows(ApiException.class, () -> approvals.resolve(runId, malformed));
        assertEquals(400, badShape.status());
        assertEquals("invalid_edited_args", badShape.code());
    }

    @Test
    void editedArgsCannotBeAppliedAfterDecision() {
        String runId = startedRun("0017");
        String approvalId = String.valueOf(dangerousCallWith(runId, "old.log").get("approval_id"));
        approvals.resolve(runId, resolveBody(approvalId, "approved", "approval-edit-late-0001"));

        Map<String, Object> late = resolveBody(approvalId, "approved", "approval-edit-late-0002");
        late.put("edited_args", Map.of("path", "new.log"));
        ApiException error = assertThrows(ApiException.class, () -> approvals.resolve(runId, late));
        assertEquals(409, error.status());
        assertEquals("approval_already_decided", error.code());
    }

    private boolean hasEvent(List<Map<String, Object>> events, String type, String approvalId) {
        for (Map<String, Object> event : events) {
            if (type.equals(event.get("event_type")) && approvalId.equals(payload(event).get("approval_id"))) {
                return true;
            }
        }
        return false;
    }

    private Map<String, Object> payloadOf(List<Map<String, Object>> events, String type, String approvalId) {
        for (Map<String, Object> event : events) {
            if (type.equals(event.get("event_type")) && approvalId.equals(payload(event).get("approval_id"))) {
                return payload(event);
            }
        }
        throw new AssertionError("no " + type + " event for " + approvalId);
    }

    private int seqOf(List<Map<String, Object>> events, String type, String approvalId) {
        for (Map<String, Object> event : events) {
            if (type.equals(event.get("event_type")) && approvalId.equals(payload(event).get("approval_id"))) {
                return ((Number) event.get("seq_no")).intValue();
            }
        }
        throw new AssertionError("no " + type + " event for " + approvalId);
    }

    private Map<String, Object> payload(Map<String, Object> event) {
        return Json.asObject(event.get("payload"));
    }
}
