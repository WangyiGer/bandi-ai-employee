package com.bandi.m1.policy;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.audit.AuditChain;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.contract.Json;
import com.bandi.m1.contract.JsonCanon;
import com.bandi.m1.http.ApiException;
import com.bandi.m1.run.Run;
import com.bandi.m1.run.RunRepository;
import com.bandi.m1.sideeffect.SideEffectService;
import com.bandi.m1.store.Db;

import java.sql.Connection;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;

/**
 * PEP 策略执行点：工具调用先到这里，按 capability_tier 放行 / 审批 / 拒绝。
 * 红线 R3：危险动作必须经过 PEP，Python 侧绕不过去。
 */
public final class ToolPolicy {
    private final Db db;
    private final Contracts contracts;
    private final ApprovalService approvals;

    public ToolPolicy(Db db, Contracts contracts, ApprovalService approvals) {
        this.db = db;
        this.contracts = contracts;
        this.approvals = approvals;
    }

    public Map<String, Object> request(String runId, Map<String, Object> body) {
        return db.tx(connection -> {
            Run run = requireRun(connection, runId);
            String tool = requireText(body, "tool");
            String approvalId = optionalText(body, "approval_id");
            @SuppressWarnings("unchecked")
            Map<String, Object> args = body.get("args") instanceof Map<?, ?> map
                    ? Json.asObject(map) : new LinkedHashMap<>();
            String argsDigest = JsonCanon.sha256Hex(args);

            if (approvalId != null) {
                Map<String, Object> approval = approvals.get(connection, approvalId)
                        .orElseThrow(() -> new ApiException(404, "approval_not_found", "approval not found"));
                if (!runId.equals(approval.get("run_id"))) {
                    throw new ApiException(409, "approval_run_mismatch", "approval does not belong to this run");
                }
                if (!"approved".equals(approval.get("decision"))) {
                    throw new ApiException(403, "approval_not_granted", "approval is not approved");
                }
                if (!"running".equals(run.status())) {
                    throw new ApiException(409, "illegal_transition", "run is not running: " + run.status());
                }
                int attemptNo = SideEffectService.issue(connection, runId, tool,
                        run.capabilityTier(), null, approvalId);
                auditIssued(connection, runId, tool, attemptNo, run.capabilityTier(), argsDigest, approvalId);
                Map<String, Object> response = new LinkedHashMap<>();
                response.put("decision", "allowed");
                response.put("run_id", runId);
                response.put("tool", tool);
                response.put("attempt_no", attemptNo);
                response.put("approval_id", approvalId);
                return response;
            }

            if (!"running".equals(run.status())) {
                if ("waiting_approval".equals(run.status())) {
                    Optional<Map<String, Object>> pending = approvals.findPending(connection, runId);
                    if (pending.isPresent()) {
                        Map<String, Object> response = new LinkedHashMap<>();
                        response.put("decision", "approval_required");
                        response.put("run_id", runId);
                        response.put("tool", tool);
                        response.put("approval_id", pending.get().get("approval_id"));
                        response.put("run_status", "waiting_approval");
                        return response;
                    }
                }
                throw new ApiException(409, "illegal_transition", "run is not running: " + run.status());
            }
            Map<String, Object> decision = contracts.pepDecision(run.capabilityTier(), tool);
            String verdict = String.valueOf(decision.get("decision"));
            if ("denied".equals(verdict)) {
                throw new ApiException(403, "tool_denied",
                        "tool denied by PEP: " + decision.get("reason"), decision);
            }
            if ("approval_required".equals(verdict)) {
                Optional<Map<String, Object>> pending = approvals.findPending(connection, runId);
                if (pending.isPresent()) {
                    Map<String, Object> response = new LinkedHashMap<>();
                    response.put("decision", "approval_required");
                    response.put("run_id", runId);
                    response.put("tool", tool);
                    response.put("approval_id", pending.get().get("approval_id"));
                    response.put("run_status", "waiting_approval");
                    return response;
                }
                String newApprovalId = approvals.create(connection, run, tool);
                Map<String, Object> response = new LinkedHashMap<>();
                response.put("decision", "approval_required");
                response.put("run_id", runId);
                response.put("tool", tool);
                response.put("approval_id", newApprovalId);
                response.put("run_status", "waiting_approval");
                return response;
            }
            int attemptNo = SideEffectService.issue(connection, runId, tool,
                    run.capabilityTier(), null, null);
            auditIssued(connection, runId, tool, attemptNo, run.capabilityTier(), argsDigest, null);
            Map<String, Object> response = new LinkedHashMap<>();
            response.put("decision", "allowed");
            response.put("run_id", runId);
            response.put("tool", tool);
            response.put("attempt_no", attemptNo);
            return response;
        });
    }

    public Map<String, Object> ack(String runId, int attemptNo, Map<String, Object> body) {
        return db.tx(connection -> {
            requireRun(connection, runId);
            Object receiptValue = body.get("receipt");
            if (!(receiptValue instanceof Map<?, ?> map)) {
                throw new ApiException(400, "missing_field", "missing receipt object");
            }
            Map<String, Object> receipt = Json.asObject(map);
            SideEffectService.ack(connection, runId, attemptNo, receipt);
            Optional<Map<String, Object>> attempt = SideEffectService.find(connection, runId, attemptNo);
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("attempt_no", attemptNo);
            payload.put("tool", attempt.map(row -> row.get("tool_name")).orElse(null));
            payload.put("receipt_digest", JsonCanon.sha256Hex(receipt));
            AuditChain.append(connection, runId, "tool_acked", payload);
            Map<String, Object> response = new LinkedHashMap<>();
            response.put("run_id", runId);
            response.put("attempt_no", attemptNo);
            response.put("status", "acked");
            return response;
        });
    }

    private void auditIssued(Connection connection, String runId, String tool, int attemptNo,
                             int tier, String argsDigest, String approvalId) {
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("tool", tool);
        payload.put("attempt_no", attemptNo);
        payload.put("capability_tier", tier);
        payload.put("args_digest", argsDigest);
        if (approvalId != null) {
            payload.put("approval_id", approvalId);
        }
        AuditChain.append(connection, runId, "tool_issued", payload);
    }

    private static Run requireRun(Connection connection, String runId) {
        return RunRepository.findById(connection, runId)
                .orElseThrow(() -> new ApiException(404, "run_not_found", "run not found: " + runId));
    }

    private static String requireText(Map<String, Object> body, String key) {
        Object value = body.get(key);
        if (!(value instanceof String text) || text.isBlank()) {
            throw new ApiException(400, "missing_field", "missing or blank field: " + key);
        }
        return text;
    }

    private static String optionalText(Map<String, Object> body, String key) {
        Object value = body.get(key);
        if (value == null) {
            return null;
        }
        if (value instanceof String text && !text.isBlank()) {
            return text;
        }
        throw new ApiException(400, "invalid_field", "field must be a non-empty string: " + key);
    }
}
