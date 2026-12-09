package com.bandi.m1.sideeffect;

import com.bandi.m1.contract.Json;
import com.bandi.m1.contract.JsonCanon;
import com.bandi.m1.http.ApiException;
import com.bandi.m1.util.Time;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;

/**
 * 副作用账本：先写 issued 再动手，回执到了改 acked。
 * 重启恢复时仍为 issued 的记录会把 run 标成 outcome_unknown（R4，禁止自动重试）。
 */
public final class SideEffectService {
    private SideEffectService() {
    }

    public static int issue(Connection connection, String runId, String toolName,
                            int capabilityTier, Integer attemptNo, String approvalId) {
        if (approvalId != null) {
            try (PreparedStatement statement = connection.prepareStatement(
                    "SELECT attempt_no, attempt_status FROM side_effects WHERE approval_id = ?")) {
                statement.setString(1, approvalId);
                try (ResultSet rows = statement.executeQuery()) {
                    if (rows.next()) {
                        throw new ApiException(409, "approval_already_issued",
                                "approval_id has already been used; ask for a new approval",
                                Map.of(
                                        "attempt_no", rows.getInt("attempt_no"),
                                        "attempt_status", rows.getString("attempt_status"),
                                        "approval_id", approvalId));
                    }
                }
            } catch (SQLException exc) {
                throw new IllegalStateException("find side effect by approval failed", exc);
            }
        }
        int attempt = attemptNo == null || attemptNo <= 0 ? nextAttempt(connection, runId) : attemptNo;
        Optional<Map<String, Object>> existing = find(connection, runId, attempt);
        if (existing.isPresent()) {
            if (!toolName.equals(existing.get().get("tool_name"))) {
                throw new ApiException(409, "attempt_conflict",
                        "attempt_no already used by another tool",
                        Map.of("attempt_no", attempt, "tool", existing.get().get("tool_name")));
            }
            return attempt;
        }
        String now = Time.now();
        try (PreparedStatement statement = connection.prepareStatement("""
                INSERT INTO side_effects (run_id, attempt_no, tool_name, attempt_status, receipt_json,
                                          capability_tier, approval_id, created_at, updated_at)
                VALUES (?, ?, ?, 'issued', '{}', ?, ?, ?, ?)
                """)) {
            statement.setString(1, runId);
            statement.setInt(2, attempt);
            statement.setString(3, toolName);
            statement.setInt(4, capabilityTier);
            statement.setString(5, approvalId);
            statement.setString(6, now);
            statement.setString(7, now);
            statement.executeUpdate();
            return attempt;
        } catch (SQLException exc) {
            throw new IllegalStateException("issue side effect failed", exc);
        }
    }

    public static void ack(Connection connection, String runId, int attemptNo, Map<String, Object> receipt) {
        Optional<Map<String, Object>> existing = find(connection, runId, attemptNo);
        if (existing.isEmpty()) {
            throw new ApiException(400, "unknown_attempt", "attempt_no not found in ledger");
        }
        String status = String.valueOf(existing.get().get("attempt_status"));
        String receiptJson = JsonCanon.canonical(receipt);
        if ("acked".equals(status)) {
            if (receiptJson.equals(existing.get().get("receipt_json"))) {
                return;
            }
            throw new ApiException(409, "receipt_conflict", "attempt already acked with a different receipt");
        }
        try (PreparedStatement statement = connection.prepareStatement(
                "UPDATE side_effects SET attempt_status = 'acked', receipt_json = ?, updated_at = ? " +
                        "WHERE run_id = ? AND attempt_no = ?")) {
            statement.setString(1, receiptJson);
            statement.setString(2, Time.now());
            statement.setString(3, runId);
            statement.setInt(4, attemptNo);
            statement.executeUpdate();
        } catch (SQLException exc) {
            throw new IllegalStateException("ack side effect failed", exc);
        }
    }

    public static boolean hasIssued(Connection connection, String runId) {
        return countByStatus(connection, runId, "issued") > 0;
    }

    public static int count(Connection connection, String runId) {
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT COUNT(*) AS n FROM side_effects WHERE run_id = ?")) {
            statement.setString(1, runId);
            try (ResultSet rows = statement.executeQuery()) {
                return rows.next() ? rows.getInt("n") : 0;
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("count side effects failed", exc);
        }
    }

    public static int countByStatus(Connection connection, String runId, String status) {
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT COUNT(*) AS n FROM side_effects WHERE run_id = ? AND attempt_status = ?")) {
            statement.setString(1, runId);
            statement.setString(2, status);
            try (ResultSet rows = statement.executeQuery()) {
                return rows.next() ? rows.getInt("n") : 0;
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("count side effects by status failed", exc);
        }
    }

    public static Optional<Map<String, Object>> find(Connection connection, String runId, int attemptNo) {
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT attempt_no, tool_name, attempt_status, receipt_json, capability_tier " +
                        "FROM side_effects WHERE run_id = ? AND attempt_no = ?")) {
            statement.setString(1, runId);
            statement.setInt(2, attemptNo);
            try (ResultSet rows = statement.executeQuery()) {
                if (!rows.next()) {
                    return Optional.empty();
                }
                Map<String, Object> result = new LinkedHashMap<>();
                result.put("attempt_no", rows.getInt("attempt_no"));
                result.put("tool_name", rows.getString("tool_name"));
                result.put("attempt_status", rows.getString("attempt_status"));
                result.put("receipt_json", rows.getString("receipt_json"));
                result.put("capability_tier", rows.getInt("capability_tier"));
                return Optional.of(result);
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("find side effect failed", exc);
        }
    }

    private static int nextAttempt(Connection connection, String runId) {
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT COALESCE(MAX(attempt_no), 0) + 1 AS n FROM side_effects WHERE run_id = ?")) {
            statement.setString(1, runId);
            try (ResultSet rows = statement.executeQuery()) {
                return rows.next() ? rows.getInt("n") : 1;
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("next attempt no failed", exc);
        }
    }
}
