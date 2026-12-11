package com.bandi.m1.policy;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.audit.AuditChain;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.contract.Json;
import com.bandi.m1.contract.JsonCanon;
import com.bandi.m1.control.HaltService;
import com.bandi.m1.http.ApiException;
import com.bandi.m1.run.Run;
import com.bandi.m1.run.RunRepository;
import com.bandi.m1.sideeffect.SideEffectService;
import com.bandi.m1.store.Db;
import com.bandi.m1.util.Time;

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
    private final HaltService halt;

    public ToolPolicy(Db db, Contracts contracts, ApprovalService approvals) {
        this(db, contracts, approvals, new HaltService(db));
    }

    public ToolPolicy(Db db, Contracts contracts, ApprovalService approvals, HaltService halt) {
        this.db = db;
        this.contracts = contracts;
        this.approvals = approvals;
        this.halt = halt;
    }

    public Map<String, Object> request(String runId, Map<String, Object> body) {
        try {
            return requestOnce(runId, body);
        } catch (ApiException exc) {
            if (exc.code() != null && exc.code().startsWith("capability_")) {
                auditCapabilityDenied(runId, body, exc);
            }
            throw exc;
        }
    }

    private Map<String, Object> requestOnce(String runId, Map<String, Object> body) {
        return db.tx(connection -> {
            if (halt.isHalted(connection)) {
                throw new ApiException(409, "halted",
                        "control plane is halted; no new tool calls are admitted");
            }
            Run run = requireRun(connection, runId);
            String tool = requireText(body, "tool");
            String approvalId = optionalText(body, "approval_id");
            @SuppressWarnings("unchecked")
            Map<String, Object> args = body.get("args") instanceof Map<?, ?> map
                    ? Json.asObject(map) : new LinkedHashMap<>();
            String argsDigest = JsonCanon.sha256Hex(args);

            RunCapabilities capabilities = RunCapabilities.load(connection, runId).orElse(null);
            if (capabilities != null) {
                Map<String, Object> violation = capabilities.violation(tool, args);
                if (violation != null) {
                    throw new ApiException(403, String.valueOf(violation.get("code")),
                            String.valueOf(violation.get("message")), violation.get("detail"));
                }
            }

            if (approvalId != null) {
                Map<String, Object> approval = approvals.get(connection, approvalId)
                        .orElseThrow(() -> new ApiException(404, "approval_not_found", "approval not found"));
                if (!runId.equals(approval.get("run_id"))) {
                    throw new ApiException(409, "approval_run_mismatch", "approval does not belong to this run");
                }
                if ("expired".equals(approval.get("decision"))) {
                    throw new ApiException(409, "approval_expired",
                            "approval expired before a decision; run was cancelled");
                }
                if ("pending".equals(approval.get("decision"))
                        && approval.get("expires_at") instanceof String expiresAt
                        && expiresAt.compareTo(com.bandi.m1.util.Time.nowFixed()) <= 0) {
                    throw new ApiException(409, "approval_expired",
                            "approval expired before a decision; wait for M1 to sweep it");
                }
                if (!"approved".equals(approval.get("decision"))) {
                    throw new ApiException(403, "approval_not_granted", "approval is not approved");
                }
                if (!tool.equals(approval.get("tool_name"))) {
                    throw new ApiException(409, "approval_tool_mismatch",
                            "approval was granted for a different tool",
                            Map.of("approved_tool", approval.get("tool_name"), "requested_tool", tool));
                }
                String approvedDigest = approval.get("args_digest") instanceof String text ? text : null;
                if (approvedDigest == null) {
                    throw new ApiException(409, "approval_unbound",
                            "approval has no args digest (legacy approval); request a new approval");
                }
                if (!approvedDigest.equals(argsDigest)) {
                    throw new ApiException(409, "approval_args_mismatch",
                            "approval was granted for different args",
                            Map.of("approved_args_digest", approvedDigest, "requested_args_digest", argsDigest));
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
                        requirePendingScope(pending.get(), tool, argsDigest);
                        return approvalRequired(runId, tool, pending.get());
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
            boolean taintEscalation = RunTaint.isTainted(connection, runId) && isEgress(tool);
            if ("approval_required".equals(verdict) || taintEscalation) {
                Optional<Map<String, Object>> pending = approvals.findPending(connection, runId);
                if (pending.isPresent()) {
                    requirePendingScope(pending.get(), tool, argsDigest);
                    return approvalRequired(runId, tool, pending.get());
                }
                String newApprovalId = approvals.create(connection, run, tool, args);
                Map<String, Object> response = new LinkedHashMap<>();
                response.put("decision", "approval_required");
                response.put("run_id", runId);
                response.put("tool", tool);
                response.put("approval_id", newApprovalId);
                response.put("run_status", "waiting_approval");
                approvals.get(connection, newApprovalId).ifPresent(created -> {
                    response.put("approval_level", created.get("approval_level"));
                    response.put("required_approvals", created.get("required_approvals"));
                });
                if (taintEscalation) {
                    response.put("reason", "run_tainted_egress");
                }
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
            if (Boolean.TRUE.equals(receipt.get("untrusted"))) {
                Optional<Map<String, Object>> attempt = SideEffectService.find(connection, runId, attemptNo);
                String sourceTool = attempt.map(row -> String.valueOf(row.get("tool_name"))).orElse("unknown");
                if (RunTaint.mark(connection, runId, sourceTool, attemptNo, Time.now())) {
                    Map<String, Object> taintPayload = new LinkedHashMap<>();
                    taintPayload.put("source_tool", sourceTool);
                    taintPayload.put("attempt_no", attemptNo);
                    taintPayload.put("reason", "untrusted_read");
                    AuditChain.append(connection, runId, "taint_recorded", taintPayload);
                }
            }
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

    /** 能力拒绝也要留痕；主事务已回滚，这里单独开事务写审计。 */
    private void auditCapabilityDenied(String runId, Map<String, Object> body, ApiException exc) {
        Object tool = body == null ? null : body.get("tool");
        try {
            db.tx(connection -> {
                requireRun(connection, runId);
                Map<String, Object> payload = new LinkedHashMap<>();
                payload.put("tool", tool);
                payload.put("code", exc.code());
                payload.put("message", exc.getMessage());
                if (exc.detail() != null) {
                    payload.put("detail", exc.detail());
                }
                AuditChain.append(connection, runId, "capability_denied", payload);
                return null;
            });
        } catch (RuntimeException ignored) {
            // 拒绝审计写不进去时不能掩盖原始 403。
        }
    }

    private static boolean isEgress(String tool) {
        return "http.get".equals(tool) || "mail.send".equals(tool);
    }

    private static void requirePendingScope(Map<String, Object> pending, String tool, String argsDigest) {
        String pendingTool = String.valueOf(pending.get("tool_name"));
        String pendingDigest = pending.get("args_digest") instanceof String text ? text : null;
        if (!tool.equals(pendingTool) || pendingDigest == null || !pendingDigest.equals(argsDigest)) {
            Map<String, Object> detail = new LinkedHashMap<>();
            detail.put("pending_tool", pendingTool);
            detail.put("requested_tool", tool);
            if (pendingDigest != null) {
                detail.put("pending_args_digest", pendingDigest);
                detail.put("requested_args_digest", argsDigest);
            }
            throw new ApiException(409, "approval_scope_mismatch",
                    "a different tool/args is already waiting for approval; finish that decision first", detail);
        }
    }

    private static Map<String, Object> approvalRequired(String runId, String tool, Map<String, Object> pending) {
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("decision", "approval_required");
        response.put("run_id", runId);
        response.put("tool", tool);
        response.put("approval_id", pending.get("approval_id"));
        response.put("run_status", "waiting_approval");
        if (pending.get("approval_level") != null) {
            response.put("approval_level", pending.get("approval_level"));
        }
        if (pending.get("required_approvals") != null) {
            response.put("required_approvals", pending.get("required_approvals"));
        }
        return response;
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
