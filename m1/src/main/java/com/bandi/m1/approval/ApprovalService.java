package com.bandi.m1.approval;

import com.bandi.m1.audit.AuditChain;
import com.bandi.m1.budget.BudgetService;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.contract.Json;
import com.bandi.m1.contract.JsonCanon;
import com.bandi.m1.http.ApiException;
import com.bandi.m1.run.Run;
import com.bandi.m1.run.RunRepository;
import com.bandi.m1.sideeffect.SideEffectService;
import com.bandi.m1.store.Db;
import com.bandi.m1.store.IdempotencyStore;
import com.bandi.m1.util.Ids;
import com.bandi.m1.util.Time;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

/** 人工审批：危险工具进入 waiting_approval，老板拍板后回写 M1；触达层不存 run 状态。 */
public final class ApprovalService {
    private static final long DEFAULT_TTL_SECONDS = 1800L;
    private static final long DEFAULT_DUAL_APPROVAL_MICRO_USD = 2_000_000L;

    private final Db db;
    private final Contracts contracts;
    private final long ttlSeconds;
    private final long dualApprovalMicroUsd;
    private final int trustSuccesses;

    public ApprovalService(Db db, Contracts contracts) {
        this(db, contracts, configuredTtlSeconds(), configuredDualThreshold(),
                ApprovalTrust.configuredSuccesses());
    }

    public ApprovalService(Db db, Contracts contracts, long ttlSeconds) {
        this(db, contracts, ttlSeconds, configuredDualThreshold(), ApprovalTrust.configuredSuccesses());
    }

    public ApprovalService(Db db, Contracts contracts, long ttlSeconds, long dualApprovalMicroUsd) {
        this(db, contracts, ttlSeconds, dualApprovalMicroUsd, ApprovalTrust.configuredSuccesses());
    }

    public ApprovalService(Db db, Contracts contracts, long ttlSeconds,
                          long dualApprovalMicroUsd, int trustSuccesses) {
        this.db = db;
        this.contracts = contracts;
        this.ttlSeconds = Math.max(0L, ttlSeconds);
        this.dualApprovalMicroUsd = Math.max(0L, dualApprovalMicroUsd);
        this.trustSuccesses = Math.max(0, trustSuccesses);
    }

    public long dualApprovalMicroUsd() {
        return dualApprovalMicroUsd;
    }

    public int trustSuccesses() {
        return trustSuccesses;
    }

    private static long configuredTtlSeconds() {
        String raw = System.getenv("BANDI_APPROVAL_TTL_SECONDS");
        if (raw == null || raw.isBlank()) {
            return DEFAULT_TTL_SECONDS;
        }
        try {
            return Math.max(0L, Long.parseLong(raw.trim()));
        } catch (NumberFormatException ignored) {
            return DEFAULT_TTL_SECONDS;
        }
    }

    private static long configuredDualThreshold() {
        String raw = System.getenv("BANDI_M1_DUAL_APPROVAL_MICRO_USD");
        if (raw == null || raw.isBlank()) {
            return DEFAULT_DUAL_APPROVAL_MICRO_USD;
        }
        try {
            return Math.max(0L, Long.parseLong(raw.trim()));
        } catch (NumberFormatException ignored) {
            return DEFAULT_DUAL_APPROVAL_MICRO_USD;
        }
    }

    /** 在 ToolPolicy 的事务里调用：建审批单 + running -> waiting_approval + 审计。 */
    public String create(Connection connection, Run run, String toolName, Map<String, Object> args) {
        if (!contracts.isLegal("running", "waiting_approval")) {
            throw new IllegalStateException("contract missing running -> waiting_approval");
        }
        Map<String, Object> normalizedArgs = args == null ? Map.of() : args;
        String argsJson = JsonCanon.canonical(normalizedArgs);
        String argsDigest = JsonCanon.sha256Hex(normalizedArgs);
        String approvalId = Ids.approvalId();
        String now = Time.now();
        String expiresAt = Time.plusSeconds(ttlSeconds);
        int baseLevel = levelFor(run, toolName);
        int level = ApprovalTrust.levelFor(connection, run.assignee(), toolName,
                baseLevel, trustSuccesses);
        int required = level >= 2 ? 2 : 1;
        boolean trustDowngraded = level < baseLevel;
        try (PreparedStatement statement = connection.prepareStatement("""
                INSERT INTO approvals (approval_id, run_id, tool_name, decision, card_msg_id, operator,
                                       args_json, args_digest, expires_at, created_at, updated_at,
                                       approval_level, required_approvals, approvals_json)
                VALUES (?, ?, ?, 'pending', NULL, NULL, ?, ?, ?, ?, ?, ?, ?, '[]')
                """)) {
            statement.setString(1, approvalId);
            statement.setString(2, run.runId());
            statement.setString(3, toolName);
            statement.setString(4, argsJson);
            statement.setString(5, argsDigest);
            statement.setString(6, expiresAt);
            statement.setString(7, now);
            statement.setString(8, now);
            statement.setInt(9, level);
            statement.setInt(10, required);
            statement.executeUpdate();
        } catch (SQLException exc) {
            throw new IllegalStateException("create approval failed", exc);
        }
        RunRepository.updateStatus(connection, run.runId(), "waiting_approval", now);
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("approval_id", approvalId);
        payload.put("tool", toolName);
        payload.put("args_digest", argsDigest);
        payload.put("expires_at", expiresAt);
        payload.put("approval_level", level);
        payload.put("required_approvals", required);
        payload.put("trust_downgraded", trustDowngraded);
        payload.put("from_status", run.status());
        payload.put("to_status", "waiting_approval");
        AuditChain.append(connection, run.runId(), "approval_requested", payload);
        return approvalId;
    }

    /** 风险 × 成本两档：tier 3 或预算达到阈值走双审，其余危险工具单审。 */
    private int levelFor(Run run, String toolName) {
        Map<String, Object> tool = contracts.tool(toolName);
        int minTier = tool == null || tool.get("min_tier") == null
                ? 0 : ((Number) tool.get("min_tier")).intValue();
        if (minTier >= 3) {
            return 2;
        }
        if (dualApprovalMicroUsd > 0 && run.budgetMicroUsd() >= dualApprovalMicroUsd) {
            return 2;
        }
        return 1;
    }

    public Map<String, Object> resolve(String runId, Map<String, Object> body) {
        String approvalId = requireText(body, "approval_id", "approval_id");
        String decision = requireText(body, "decision", "decision");
        String operator = requireText(body, "operator", "operator");
        String idemKey = requireText(body, "idempotency_key", "idempotency_key");
        if (!"approved".equals(decision) && !"denied".equals(decision)) {
            throw new ApiException(400, "invalid_decision", "decision must be approved or denied");
        }
        Map<String, Object> editedArgs = null;
        Object editedValue = body.get("edited_args");
        if (editedValue != null) {
            if (!"approved".equals(decision)) {
                throw new ApiException(400, "edited_args_not_allowed",
                        "edited_args is only valid with decision=approved");
            }
            if (!(editedValue instanceof Map<?, ?> map)) {
                throw new ApiException(400, "invalid_edited_args", "edited_args must be an object");
            }
            editedArgs = Json.asObject(map);
        }
        final Map<String, Object> edited = editedArgs;
        return db.tx(connection -> {
            Optional<Map<String, Object>> stored = IdempotencyStore.get(connection, "approval", idemKey);
            if (stored.isPresent()) {
                return stored.get();
            }
            sweepExpired(connection);
            Map<String, Object> approval = get(connection, approvalId)
                    .orElseThrow(() -> new ApiException(404, "approval_not_found", "approval not found"));
            if (!runId.equals(approval.get("run_id"))) {
                throw new ApiException(409, "approval_run_mismatch", "approval does not belong to this run");
            }
            Run run = RunRepository.findById(connection, runId)
                    .orElseThrow(() -> new ApiException(404, "run_not_found", "run not found"));
            String current = String.valueOf(approval.get("decision"));
            if ("expired".equals(current)) {
                throw new ApiException(409, "approval_expired",
                        "approval expired before a decision; run was cancelled");
            }
            if (!"pending".equals(current)) {
                if (edited != null) {
                    throw new ApiException(409, "approval_already_decided",
                            "edited_args only apply while the approval is pending");
                }
                if (current.equals(decision)) {
                    Map<String, Object> response = responseFor(connection, run, decision, false, null);
                    IdempotencyStore.put(connection, "approval", idemKey, response);
                    return response;
                }
                throw new ApiException(409, "already_decided", "approval already decided as " + current);
            }
            if (!"waiting_approval".equals(run.status())) {
                throw new ApiException(409, "illegal_transition",
                        "run is not waiting_approval: " + run.status());
            }
            int required = intValue(approval.get("required_approvals"), 1);
            int level = intValue(approval.get("approval_level"), 1);
            List<Map<String, Object>> records = approvalRecords(approval.get("approvals"));
            if ("approved".equals(decision) && containsOperator(records, operator)) {
                throw new ApiException(409, "approval_operator_duplicate",
                        "the same operator cannot approve the same request twice");
            }
            if (edited != null && !records.isEmpty()) {
                throw new ApiException(409, "edited_args_after_partial_approval",
                        "edited_args must be decided before any partial approval is recorded");
            }
            String now = Time.now();
            String effectiveDigest = edited == null
                    ? (approval.get("args_digest") instanceof String text ? text : null)
                    : JsonCanon.sha256Hex(edited);
            if (edited != null) {
                try (PreparedStatement statement = connection.prepareStatement(
                        "UPDATE approvals SET args_json = ?, args_digest = ?, updated_at = ? WHERE approval_id = ?")) {
                    statement.setString(1, JsonCanon.canonical(edited));
                    statement.setString(2, effectiveDigest);
                    statement.setString(3, now);
                    statement.setString(4, approvalId);
                    statement.executeUpdate();
                } catch (SQLException exc) {
                    throw new IllegalStateException("update approval args failed", exc);
                }
            }
            Map<String, Object> record = new LinkedHashMap<>();
            record.put("operator", operator);
            record.put("decision", decision);
            record.put("at", now);
            record.put("args_digest", effectiveDigest);
            records.add(record);
            int approvedCount = 0;
            List<String> approvers = new ArrayList<>();
            for (Map<String, Object> item : records) {
                if ("approved".equals(item.get("decision"))) {
                    approvedCount++;
                    approvers.add(String.valueOf(item.get("operator")));
                }
            }
            if ("approved".equals(decision) && approvedCount < required) {
                updateApprovalState(connection, approvalId, "pending",
                        String.join(",", approvers), records, now, false);
                Map<String, Object> payload = new LinkedHashMap<>();
                payload.put("approval_id", approvalId);
                payload.put("decision", "pending");
                payload.put("operator", operator);
                payload.put("tool", approval.get("tool_name"));
                payload.put("approval_level", level);
                payload.put("required_approvals", required);
                payload.put("approved_count", approvedCount);
                payload.put("next", "another distinct operator must approve");
                AuditChain.append(connection, runId, "approval_partial", payload);
                Map<String, Object> response = partialResponse(run, approvalId, level, required,
                        approvedCount, edited != null, effectiveDigest);
                IdempotencyStore.put(connection, "approval", idemKey, response);
                return response;
            }

            updateApprovalState(connection, approvalId, decision,
                    String.join(",", approvers), records, now, true);
            if ("approved".equals(decision)) {
                RunRepository.updateStatus(connection, runId, "running", now);
            } else {
                RunRepository.updateStatus(connection, runId, "cancelled", now);
                BudgetService.release(connection, run, idemKey);
                ApprovalTrust.recordFailure(connection, run, "approval_denied", trustSuccesses);
            }
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("approval_id", approvalId);
            payload.put("decision", decision);
            payload.put("operator", operator);
            payload.put("tool", approval.get("tool_name"));
            payload.put("approval_level", level);
            payload.put("required_approvals", required);
            payload.put("approved_count", approvedCount);
            payload.put("approvers", approvers);
            if (edited != null) {
                payload.put("edited_args", true);
                payload.put("original_args_digest", approval.get("args_digest"));
                payload.put("args_digest", effectiveDigest);
                payload.put("edited_args_json", edited);
            }
            AuditChain.append(connection, runId, "approval_resolved", payload);
            Map<String, Object> response = responseFor(connection,
                    RunRepository.findById(connection, runId).orElse(run), decision, edited != null, effectiveDigest);
            response.put("approval_status", decision);
            response.put("approval_level", level);
            response.put("required_approvals", required);
            response.put("approved_count", approvedCount);
            response.put("approvers", approvers);
            IdempotencyStore.put(connection, "approval", idemKey, response);
            return response;
        });
    }

    private void updateApprovalState(Connection connection, String approvalId, String decision,
                                     String operator, List<Map<String, Object>> records,
                                     String now, boolean finalDecision) {
        try (PreparedStatement statement = connection.prepareStatement(
                "UPDATE approvals SET decision = ?, operator = ?, approvals_json = ?, updated_at = ? " +
                        "WHERE approval_id = ? AND (? = 0 OR decision = 'pending')")) {
            statement.setString(1, decision);
            statement.setString(2, operator);
            statement.setString(3, JsonCanon.canonical(records));
            statement.setString(4, now);
            statement.setString(5, approvalId);
            statement.setInt(6, finalDecision ? 0 : 1);
            statement.executeUpdate();
        } catch (SQLException exc) {
            throw new IllegalStateException("update approval state failed", exc);
        }
    }

    private Map<String, Object> partialResponse(Run run, String approvalId, int level,
                                                int required, int approvedCount,
                                                boolean editedArgs, String argsDigest) {
        Map<String, Object> card = new LinkedHashMap<>();
        card.put("toast", "已记录第 " + approvedCount + "/" + required + " 票，等待另一名审批人");
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("run_id", run.runId());
        response.put("run_status", "waiting_approval");
        response.put("approval_id", approvalId);
        response.put("approval_status", "pending");
        response.put("approval_level", level);
        response.put("required_approvals", required);
        response.put("approved_count", approvedCount);
        response.put("edited_args", editedArgs);
        if (editedArgs) {
            response.put("args_digest", argsDigest);
        }
        response.put("card", card);
        return response;
    }

    private static int intValue(Object value, int fallback) {
        return value instanceof Number number ? number.intValue() : fallback;
    }

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> approvalRecords(Object raw) {
        Object source = raw;
        if (source instanceof String text) {
            if (text.isBlank()) {
                return new ArrayList<>();
            }
            try {
                source = Json.parse(text);
            } catch (IllegalArgumentException ignored) {
                return new ArrayList<>();
            }
        }
        if (!(source instanceof List<?> list)) {
            return new ArrayList<>();
        }
        List<Map<String, Object>> records = new ArrayList<>();
        for (Object item : list) {
            if (item instanceof Map<?, ?> map) {
                records.add(Json.asObject(map));
            }
        }
        return records;
    }

    private static boolean containsOperator(List<Map<String, Object>> records, String operator) {
        for (Map<String, Object> record : records) {
            if (operator.equals(record.get("operator"))) {
                return true;
            }
        }
        return false;
    }

    private Map<String, Object> responseFor(Connection connection, Run run, String decision,
                                            boolean editedArgs, String argsDigest) {
        Map<String, Object> card = new LinkedHashMap<>();
        String toast;
        if ("approved".equals(decision)) {
            toast = editedArgs ? "已按修改后的参数放行，继续执行" : "已放行，继续执行";
        } else {
            toast = "已取消，零副作用";
        }
        card.put("toast", toast);
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("run_id", run.runId());
        response.put("run_status", run.status());
        response.put("side_effects", "denied".equals(decision) ? 0 : SideEffectService.count(connection, run.runId()));
        response.put("edited_args", editedArgs);
        if (editedArgs) {
            response.put("args_digest", argsDigest);
        }
        response.put("card", card);
        return response;
    }

    public Optional<Map<String, Object>> get(Connection connection, String approvalId) {
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT approval_id, run_id, tool_name, decision, card_msg_id, operator, args_digest, expires_at, " +
                        "created_at, updated_at, approval_level, required_approvals, approvals_json " +
                        "FROM approvals WHERE approval_id = ?")) {
            statement.setString(1, approvalId);
            try (ResultSet rows = statement.executeQuery()) {
                if (!rows.next()) {
                    return Optional.empty();
                }
                Map<String, Object> result = new LinkedHashMap<>();
                result.put("approval_id", rows.getString("approval_id"));
                result.put("run_id", rows.getString("run_id"));
                result.put("tool_name", rows.getString("tool_name"));
                result.put("decision", rows.getString("decision"));
                result.put("card_msg_id", rows.getString("card_msg_id"));
                result.put("operator", rows.getString("operator"));
                result.put("args_digest", rows.getString("args_digest"));
                result.put("approval_level", rows.getInt("approval_level"));
                result.put("required_approvals", rows.getInt("required_approvals"));
                result.put("approvals", approvalRecords(rows.getString("approvals_json")));
                result.put("expires_at", rows.getString("expires_at"));
                result.put("created_at", rows.getString("created_at"));
                result.put("updated_at", rows.getString("updated_at"));
                return Optional.of(result);
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("get approval failed", exc);
        }
    }

    public Optional<Map<String, Object>> findPending(Connection connection, String runId) {
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT approval_id FROM approvals WHERE run_id = ? AND decision = 'pending' " +
                        "AND (expires_at IS NULL OR expires_at > ?) " +
                        "ORDER BY created_at DESC LIMIT 1")) {
            statement.setString(1, runId);
            statement.setString(2, Time.nowFixed());
            try (ResultSet rows = statement.executeQuery()) {
                if (!rows.next()) {
                    return Optional.empty();
                }
                return get(connection, rows.getString("approval_id"));
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("find pending approval failed", exc);
        }
    }

    /** 由 HTTP 入口在每次请求前调用；过期未批视为拒绝，并把 run 收尾为 cancelled。 */
    public void sweepExpired() {
        db.tx(connection -> {
            sweepExpired(connection);
            return null;
        });
    }

    private void sweepExpired(Connection connection) {
        List<String> expired = new ArrayList<>();
        String now = Time.nowFixed();
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT approval_id FROM approvals WHERE decision = 'pending' " +
                        "AND expires_at IS NOT NULL AND expires_at <= ?")) {
            statement.setString(1, now);
            try (ResultSet rows = statement.executeQuery()) {
                while (rows.next()) {
                    expired.add(rows.getString("approval_id"));
                }
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("find expired approvals failed", exc);
        }
        for (String approvalId : expired) {
            expireOne(connection, approvalId, now);
        }
    }

    private void expireOne(Connection connection, String approvalId, String now) {
        int updated;
        try (PreparedStatement statement = connection.prepareStatement(
                "UPDATE approvals SET decision = 'expired', operator = 'system:timeout', updated_at = ? " +
                        "WHERE approval_id = ? AND decision = 'pending'")) {
            statement.setString(1, now);
            statement.setString(2, approvalId);
            updated = statement.executeUpdate();
        } catch (SQLException exc) {
            throw new IllegalStateException("expire approval failed", exc);
        }
        if (updated == 0) {
            return;
        }
        Optional<Map<String, Object>> approval = get(connection, approvalId);
        if (approval.isEmpty()) {
            return;
        }
        String runId = String.valueOf(approval.get().get("run_id"));
        Optional<Run> stored = RunRepository.findById(connection, runId);
        if (stored.isEmpty()) {
            return;
        }
        Run run = stored.get();
        String toStatus = run.status();
        if ("waiting_approval".equals(run.status()) && contracts.isLegal("waiting_approval", "cancelled")) {
            RunRepository.updateStatus(connection, runId, "cancelled", now);
            BudgetService.release(connection, run, "approval-expired:" + approvalId);
            ApprovalTrust.recordFailure(connection, run, "approval_expired", trustSuccesses);
            toStatus = "cancelled";
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("approval_id", approvalId);
        payload.put("tool", approval.get().get("tool_name"));
        payload.put("expires_at", approval.get().get("expires_at"));
        payload.put("from_status", run.status());
        payload.put("to_status", toStatus);
        payload.put("reason", "approval_timeout");
        AuditChain.append(connection, runId, "approval_expired", payload);
    }

    private static String requireText(Map<String, Object> body, String key, String label) {
        Object value = body.get(key);
        if (!(value instanceof String text) || text.isBlank()) {
            throw new ApiException(400, "missing_field", "missing or blank field: " + label);
        }
        return text;
    }
}
