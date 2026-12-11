package com.bandi.m1;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.audit.AuditChain;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.contract.Json;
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

/** 不可信输入标记：读过外部内容后，同一 run 的外发必须重新审批。 */
class TaintTest {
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

    private String startedRun(String suffix, boolean egress) {
        Map<String, Object> body = TestSupport.createBody("create-taint-" + suffix);
        body.put("capabilities", Map.of(
                "tools", List.of("http.get"),
                "egress", egress,
                "read_roots", List.of(),
                "write_roots", List.of()));
        String runId = String.valueOf(runs.create(body).get("run_id"));
        Map<String, Object> start = new LinkedHashMap<>();
        start.put("idempotency_key", "start-taint-" + suffix);
        start.put("reserve_micro_usd", 100000);
        runs.start(runId, start);
        return runId;
    }

    private Map<String, Object> get(String runId, String url) {
        return get(runId, url, null);
    }

    private Map<String, Object> get(String runId, String url, String approvalId) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("tool", "http.get");
        body.put("args", Map.of("url", url));
        if (approvalId != null) {
            body.put("approval_id", approvalId);
        }
        return tools.request(runId, body);
    }

    private void ack(String runId, int attemptNo, boolean untrusted) {
        Map<String, Object> body = new LinkedHashMap<>();
        Map<String, Object> receipt = new LinkedHashMap<>();
        receipt.put("ok", true);
        receipt.put("tool", "http.get");
        if (untrusted) {
            receipt.put("untrusted", true);
        }
        body.put("receipt", receipt);
        tools.ack(runId, attemptNo, body);
    }

    @Test
    void untrustedReadForcesApprovalForLaterEgress() {
        String runId = startedRun("0001", true);
        Map<String, Object> first = get(runId, "https://example.com/a");
        assertEquals("allowed", first.get("decision"));
        ack(runId, ((Number) first.get("attempt_no")).intValue(), true);
        assertEquals(true, runs.get(runId).get("tainted"));

        Map<String, Object> second = get(runId, "https://example.com/b");
        assertEquals("approval_required", second.get("decision"));
        assertEquals("run_tainted_egress", second.get("reason"));
        String approvalId = String.valueOf(second.get("approval_id"));

        Map<String, Object> resolve = new LinkedHashMap<>();
        resolve.put("approval_id", approvalId);
        resolve.put("decision", "approved");
        resolve.put("operator", "ou_owner_01");
        resolve.put("idempotency_key", "resolve-taint-0001");
        approvals.resolve(runId, resolve);

        Map<String, Object> third = get(runId, "https://example.com/b", approvalId);
        assertEquals("allowed", third.get("decision"));

        Map<String, Object> view = runs.get(runId);
        Map<String, Object> taint = Json.asObject(view.get("taint"));
        assertEquals("http.get", taint.get("source_tool"));
        assertTrue(hasEvent(runId, "taint_recorded"));
        assertEquals(true, AuditChain.verify(db.connection(), runId).get("ok"));
    }

    @Test
    void cleanRunKeepsEgressAllowedWithoutApproval() {
        String runId = startedRun("0002", true);
        Map<String, Object> first = get(runId, "https://example.com/a");
        ack(runId, ((Number) first.get("attempt_no")).intValue(), false);
        assertEquals(false, runs.get(runId).get("tainted"));
        assertEquals("allowed", get(runId, "https://example.com/b").get("decision"));
    }

    private boolean hasEvent(String runId, String type) {
        for (Map<String, Object> event : AuditChain.list(db.connection(), runId)) {
            if (type.equals(event.get("event_type"))) {
                return true;
            }
        }
        return false;
    }
}
