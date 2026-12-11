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

    private final Db db;
    private final Contracts contracts;
    private final long ttlSeconds;

    public ApprovalService(Db db, Contracts contracts) {
        this(db, contracts, configuredTtlSeconds());
    }

    public ApprovalService(Db db, Contracts contracts, long ttlSeconds) {
        this.db = db;
        this.contracts = contracts;
        this.ttlSeconds = Math.max(0L, ttlSeconds);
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
        try (PreparedStatement statement = connection.prepareStatement("""
                INSERT INTO approvals (approval_id, run_id, tool_name, decision, card_msg_id, operator,
                                       args_json, args_digest, expires_at, created_at, updated_at)
                VALUES (?, ?, ?, 'pending', NULL, NULL, ?, ?, ?, ?, ?)
                """)) {
            statement.setString(1, approvalId);
            statement.setString(2, run.runId());
            statement.setString(3, toolName);
            statement.setString(4, argsJson);
            statement.setString(5, argsDigest);
            statement.setString(6, expiresAt);
            statement.setString(7, now);
            statement.setString(8, now);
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
        payload.put("from_status", run.status());
        payload.put("to_status", "waiting_approval");
        AuditChain.append(connection, run.runId(), "approval_requested", payload);
        return approvalId;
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
            String now = Time.now();
            String effectiveDigest = edited == null
                    ? (approval.get("args_digest") instanceof String text ? text : null)
                    : JsonCanon.sha256Hex(edited);
            try (PreparedStatement statement = connection.prepareStatement(
                    "UPDATE approvals SET decision = ?, operator = ?, updated_at = ? WHERE approval_id = ?")) {
                statement.setString(1, decision);
                statement.setString(2, operator);
                statement.setString(3, now);
                statement.setString(4, approvalId);
                statement.executeUpdate();
            } catch (SQLException exc) {
                throw new IllegalStateException("update approval failed", exc);
            }
            if (edited != null) {
                try (PreparedStatement statement = connection.prepareStatement(
                        "UPDATE approvals SET args_json = ?, args_digest = ? WHERE approval_id = ?")) {
                    statement.setString(1, JsonCanon.canonical(edited));
                    statement.setString(2, effectiveDigest);
                    statement.setString(3, approvalId);
                    statement.executeUpdate();
                } catch (SQLException exc) {
                    throw new IllegalStateException("update approval args failed", exc);
                }
            }
            if ("approved".equals(decision)) {
                RunRepository.updateStatus(connection, runId, "running", now);
            } else {
                RunRepository.updateStatus(connection, runId, "cancelled", now);
                BudgetService.release(connection, run, idemKey);
            }
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("approval_id", approvalId);
            payload.put("decision", decision);
            payload.put("operator", operator);
            payload.put("tool", approval.get("tool_name"));
            if (edited != null) {
                payload.put("edited_args", true);
                payload.put("original_args_digest", approval.get("args_digest"));
                payload.put("args_digest", effectiveDigest);
                payload.put("edited_args_json", edited);
            }
            AuditChain.append(connection, runId, "approval_resolved", payload);
            Map<String, Object> response = responseFor(connection,
                    RunRepository.findById(connection, runId).orElse(run), decision, edited != null, effectiveDigest);
            IdempotencyStore.put(connection, "approval", idemKey, response);
            return response;
        });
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
                        "created_at, updated_at FROM approvals WHERE approval_id = ?")) {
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
