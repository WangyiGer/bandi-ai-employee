package com.bandi.m1.approval;

import com.bandi.m1.audit.AuditChain;
import com.bandi.m1.budget.BudgetService;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.contract.Json;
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
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;

/** 人工审批：危险工具进入 waiting_approval，老板拍板后回写 M1；触达层不存 run 状态。 */
public final class ApprovalService {
    private final Db db;
    private final Contracts contracts;

    public ApprovalService(Db db, Contracts contracts) {
        this.db = db;
        this.contracts = contracts;
    }

    /** 在 ToolPolicy 的事务里调用：建审批单 + running -> waiting_approval + 审计。 */
    public String create(Connection connection, Run run, String toolName) {
        if (!contracts.isLegal("running", "waiting_approval")) {
            throw new IllegalStateException("contract missing running -> waiting_approval");
        }
        String approvalId = Ids.approvalId();
        String now = Time.now();
        try (PreparedStatement statement = connection.prepareStatement("""
                INSERT INTO approvals (approval_id, run_id, tool_name, decision, card_msg_id, operator,
                                       created_at, updated_at)
                VALUES (?, ?, ?, 'pending', NULL, NULL, ?, ?)
                """)) {
            statement.setString(1, approvalId);
            statement.setString(2, run.runId());
            statement.setString(3, toolName);
            statement.setString(4, now);
            statement.setString(5, now);
            statement.executeUpdate();
        } catch (SQLException exc) {
            throw new IllegalStateException("create approval failed", exc);
        }
        RunRepository.updateStatus(connection, run.runId(), "waiting_approval", now);
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("approval_id", approvalId);
        payload.put("tool", toolName);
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
        return db.tx(connection -> {
            Optional<Map<String, Object>> stored = IdempotencyStore.get(connection, "approval", idemKey);
            if (stored.isPresent()) {
                return stored.get();
            }
            Map<String, Object> approval = get(connection, approvalId)
                    .orElseThrow(() -> new ApiException(404, "approval_not_found", "approval not found"));
            if (!runId.equals(approval.get("run_id"))) {
                throw new ApiException(409, "approval_run_mismatch", "approval does not belong to this run");
            }
            Run run = RunRepository.findById(connection, runId)
                    .orElseThrow(() -> new ApiException(404, "run_not_found", "run not found"));
            String current = String.valueOf(approval.get("decision"));
            if (!"pending".equals(current)) {
                if (current.equals(decision)) {
                    Map<String, Object> response = responseFor(connection, run, decision);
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
            AuditChain.append(connection, runId, "approval_resolved", payload);
            Map<String, Object> response = responseFor(connection, RunRepository.findById(connection, runId).orElse(run), decision);
            IdempotencyStore.put(connection, "approval", idemKey, response);
            return response;
        });
    }

    private Map<String, Object> responseFor(Connection connection, Run run, String decision) {
        Map<String, Object> card = new LinkedHashMap<>();
        card.put("toast", "approved".equals(decision) ? "已放行，继续执行" : "已取消，零副作用");
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("run_id", run.runId());
        response.put("run_status", run.status());
        response.put("side_effects", "denied".equals(decision) ? 0 : SideEffectService.count(connection, run.runId()));
        response.put("card", card);
        return response;
    }

    public Optional<Map<String, Object>> get(Connection connection, String approvalId) {
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT approval_id, run_id, tool_name, decision, card_msg_id, operator, created_at, updated_at " +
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
                        "ORDER BY created_at DESC LIMIT 1")) {
            statement.setString(1, runId);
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

    private static String requireText(Map<String, Object> body, String key, String label) {
        Object value = body.get(key);
        if (!(value instanceof String text) || text.isBlank()) {
            throw new ApiException(400, "missing_field", "missing or blank field: " + label);
        }
        return text;
    }
}
