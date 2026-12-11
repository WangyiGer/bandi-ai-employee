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
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class RunServiceTest {
    @TempDir
    Path temp;

    private Contracts contracts;
    private Db db;
    private RunService runs;
    private ToolPolicy tools;

    @BeforeEach
    void setUp() {
        contracts = TestSupport.contracts();
        db = TestSupport.db(temp);
        ApprovalService approvals = new ApprovalService(db, contracts);
        runs = new RunService(db, contracts);
        tools = new ToolPolicy(db, contracts, approvals);
    }

    @AfterEach
    void tearDown() {
        db.close();
    }

    private String create(String key) {
        Map<String, Object> response = runs.create(TestSupport.createBody(key));
        return String.valueOf(response.get("run_id"));
    }

    private void start(String runId, String key, long reserve) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("idempotency_key", key);
        body.put("reserve_micro_usd", reserve);
        runs.start(runId, body);
    }

    private Map<String, Object> finishBody(String key, String outcome, long charge) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("idempotency_key", key);
        body.put("outcome", outcome);
        body.put("charge_micro_usd", charge);
        body.put("attempts", java.util.List.of());
        return body;
    }

    @Test
    void createIsIdempotent() {
        Map<String, Object> first = runs.create(TestSupport.createBody("idem-create-0001"));
        Map<String, Object> second = runs.create(TestSupport.createBody("idem-create-0001"));
        assertEquals(first.get("run_id"), second.get("run_id"));
        assertEquals(true, first.get("created"));
        assertEquals(false, second.get("created"));
    }

    @Test
    void startAndFinishHappyPath() {
        String runId = create("create-happy-0001");
        start(runId, "start-happy-0001", 200000);
        Map<String, Object> running = runs.get(runId);
        assertEquals("running", running.get("status"));
        assertEquals(200000L, ((Map<?, ?>) running.get("budget")).get("reserved"));

        Map<String, Object> finished = runs.finish(runId, finishBody("finish-happy-0001", "succeeded", 132000));
        assertEquals("succeeded", finished.get("status"));
        assertEquals(132000L, finished.get("spent_micro_usd"));

        Map<String, Object> view = runs.get(runId);
        Map<?, ?> budget = (Map<?, ?>) view.get("budget");
        assertEquals(132000L, budget.get("spent"));
        assertEquals(0L, budget.get("reserved"));
        assertEquals(368000L, budget.get("remaining"));
    }

    @Test
    void startTwiceWithDifferentKeyConflicts() {
        String runId = create("create-twice-0001");
        start(runId, "start-twice-0001", 100000);
        ApiException error = assertThrows(ApiException.class,
                () -> start(runId, "start-twice-0002", 100000));
        assertEquals(409, error.status());
        assertEquals("illegal_transition", error.code());
    }

    @Test
    void startRequiresIdempotencyKey() {
        String runId = create("create-no-key-0001");
        ApiException error = assertThrows(ApiException.class,
                () -> runs.start(runId, new LinkedHashMap<>()));
        assertEquals(400, error.status());
        assertEquals("missing_field", error.code());
    }

    @Test
    void reserveBeyondBudgetIsRejected() {
        String runId = create("create-budget-0001");
        ApiException error = assertThrows(ApiException.class,
                () -> start(runId, "start-budget-0001", 600000));
        assertEquals(409, error.status());
        assertEquals("budget_exceeded", error.code());
    }

    @Test
    void unackedAttemptBecomesOutcomeUnknown() {
        String runId = create("create-unknown-0001");
        start(runId, "start-unknown-0001", 200000);
        Map<String, Object> call = new LinkedHashMap<>();
        call.put("tool", "fs.read");
        call.put("args", Map.of("path", "README.md"));
        tools.request(runId, call);

        Map<String, Object> finished = runs.finish(runId, finishBody("finish-unknown-0001", "succeeded", 1000));
        assertEquals("outcome_unknown", finished.get("status"));
        assertEquals("unacked_attempts", finished.get("reason"));
    }

    @Test
    void resumeRunningWithIssuedAttemptMarksOutcomeUnknown() {
        String runId = create("create-resume-0001");
        start(runId, "start-resume-0001", 200000);
        Map<String, Object> call = new LinkedHashMap<>();
        call.put("tool", "fs.read");
        call.put("args", Map.of("path", "README.md"));
        tools.request(runId, call);

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("idempotency_key", "resume-unknown-0001");
        Map<String, Object> resumed = runs.resume(runId, body);
        assertEquals("outcome_unknown", resumed.get("status"));
        assertEquals("unacked_attempts", resumed.get("reason"));

        Map<String, Object> secondResume = new LinkedHashMap<>();
        secondResume.put("idempotency_key", "resume-unknown-0002");
        ApiException error = assertThrows(ApiException.class, () -> runs.resume(runId, secondResume));
        assertEquals(409, error.status());
        assertEquals("already_terminal", error.code());
    }

    @Test
    void resumeRunningWithoutIssuedStaysRunning() {
        String runId = create("create-resume-0002");
        start(runId, "start-resume-0002", 200000);
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("idempotency_key", "resume-clean-0001");
        Map<String, Object> resumed = runs.resume(runId, body);
        assertEquals("running", resumed.get("status"));
        assertNotNull(resumed.get("resumed_from_seq"));
    }

    @Test
    void cancelOutcomeUnknownReleasesReservedBudget() {
        String runId = create("create-cancel-0001");
        start(runId, "start-cancel-0001", 200000);
        Map<String, Object> call = new LinkedHashMap<>();
        call.put("tool", "fs.read");
        call.put("args", Map.of("path", "README.md"));
        tools.request(runId, call);
        Map<String, Object> resume = new LinkedHashMap<>();
        resume.put("idempotency_key", "resume-cancel-0001");
        runs.resume(runId, resume);

        Map<String, Object> cancel = new LinkedHashMap<>();
        cancel.put("idempotency_key", "cancel-0001");
        Map<String, Object> result = runs.cancel(runId, cancel);
        assertEquals("cancelled", result.get("status"));
        assertEquals(200000L, result.get("released_micro_usd"));
        assertEquals("cancelled", runs.get(runId).get("status"));
    }

    @Test
    void cancelRunningWithoutIssuedAttemptReleasesBudget() {
        String runId = create("create-cancel-running-0001");
        start(runId, "start-cancel-running-0001", 200000);

        Map<String, Object> cancel = new LinkedHashMap<>();
        cancel.put("idempotency_key", "cancel-running-0001");
        Map<String, Object> result = runs.cancel(runId, cancel);
        assertEquals("cancelled", result.get("status"));
        assertEquals(200000L, result.get("released_micro_usd"));
        assertEquals("cancelled", runs.get(runId).get("status"));
        Map<?, ?> budget = (Map<?, ?>) runs.get(runId).get("budget");
        assertEquals(0L, budget.get("reserved"));
    }

    @Test
    void cancelRunningWithIssuedAttemptBecomesOutcomeUnknown() {
        String runId = create("create-cancel-running-0002");
        start(runId, "start-cancel-running-0002", 200000);
        Map<String, Object> call = new LinkedHashMap<>();
        call.put("tool", "fs.read");
        call.put("args", Map.of("path", "README.md"));
        tools.request(runId, call);

        Map<String, Object> cancel = new LinkedHashMap<>();
        cancel.put("idempotency_key", "cancel-running-0002");
        Map<String, Object> result = runs.cancel(runId, cancel);
        assertEquals("outcome_unknown", result.get("status"));
        assertEquals("unacked_attempts", result.get("reason"));
        assertEquals(200000L, result.get("released_micro_usd"));
        assertEquals("outcome_unknown", runs.get(runId).get("status"));
        Map<?, ?> budget = (Map<?, ?>) runs.get(runId).get("budget");
        assertEquals(0L, budget.get("reserved"));
    }

    @Test
    void finishIsIdempotent() {
        String runId = create("create-finish-idem-0001");
        start(runId, "start-finish-idem-0001", 200000);
        Map<String, Object> body = finishBody("finish-idem-0001", "succeeded", 5000);
        Map<String, Object> first = runs.finish(runId, body);
        Map<String, Object> second = runs.finish(runId, body);
        assertEquals(com.bandi.m1.contract.JsonCanon.canonical(first),
                com.bandi.m1.contract.JsonCanon.canonical(second));
        Map<?, ?> budget = (Map<?, ?>) runs.get(runId).get("budget");
        assertEquals(5000L, budget.get("spent"));
    }

    @Test
    void auditChainVerifiesAfterLifecycle() {
        String runId = create("create-audit-0001");
        start(runId, "start-audit-0001", 200000);
        runs.finish(runId, finishBody("finish-audit-0001", "succeeded", 1000));
        Map<String, Object> audit = runs.audit(runId);
        assertEquals(true, audit.get("ok"));
        assertTrue(((Number) audit.get("events")).intValue() >= 3);
        String head = String.valueOf(audit.get("head"));
        assertEquals(64, head.length());
        assertEquals(head, runs.get(runId).get("audit_head"));
    }

    @Test
    void differentIdempotencyKeysCreateDifferentRuns() {
        String first = create("create-many-0001");
        String second = create("create-many-0002");
        assertFalse(first.equals(second));
    }

    @Test
    void missingIdempotencyKeyReturns400() {
        Map<String, Object> body = TestSupport.createBody("create-missing-0001");
        body.remove("idempotency_key");
        ApiException error = assertThrows(ApiException.class, () -> runs.create(body));
        assertEquals(400, error.status());
    }

    @Test
    void wrongContractVersionIsRejected() {
        Map<String, Object> body = TestSupport.createBody("create-version-0001");
        body.put("contract_version", "v0.4.0");
        ApiException error = assertThrows(ApiException.class, () -> runs.create(body));
        assertEquals(400, error.status());
        assertEquals("contract_version_mismatch", error.code());
    }

    @Test
    void finishInTerminalStateReturns409() {
        String runId = create("create-terminal-0001");
        start(runId, "start-terminal-0001", 100000);
        runs.finish(runId, finishBody("finish-terminal-0001", "succeeded", 100));
        ApiException error = assertThrows(ApiException.class,
                () -> runs.finish(runId, finishBody("finish-terminal-0002", "failed", 100)));
        assertEquals(409, error.status());
        assertEquals("already_terminal", error.code());
    }

    @Test
    void evalSourceIsAcceptedAndUnknownSourceRejected() {
        Map<String, Object> eval = TestSupport.createBody("create-source-eval");
        eval.put("source", "eval");
        assertNotNull(runs.create(eval).get("run_id"));

        Map<String, Object> bad = TestSupport.createBody("create-source-bad");
        bad.put("source", "sms");
        ApiException error = assertThrows(ApiException.class, () -> runs.create(bad));
        assertEquals(400, error.status());
        assertEquals("invalid_source", error.code());
    }
}
