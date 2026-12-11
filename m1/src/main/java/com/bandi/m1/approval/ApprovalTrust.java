package com.bandi.m1.approval;

import com.bandi.m1.audit.AuditChain;
import com.bandi.m1.run.Run;
import com.bandi.m1.util.Time;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 渐进授权：双审危险动作连续成功后降为单审，失败一次立即收回。
 *
 * <p>只降“双审 -> 单审”，不把单审降成自动执行；自动档仍只给契约里的非危险工具。
 * 信任按 assignee + tool 记，只有真正经过双审、拿到 ack 且 run 成功的动作才计数。
 * 阈值由 BANDI_M1_TRUST_SUCCESSES 控制，默认 3，0 表示关闭渐进授权。</p>
 */
public final class ApprovalTrust {
    private static final int DEFAULT_SUCCESSES = 3;

    private ApprovalTrust() {
    }

    public static int configuredSuccesses() {
        String raw = System.getenv("BANDI_M1_TRUST_SUCCESSES");
        if (raw == null || raw.isBlank()) {
            return DEFAULT_SUCCESSES;
        }
        try {
            return Math.max(0, Integer.parseInt(raw.trim()));
        } catch (NumberFormatException ignored) {
            return DEFAULT_SUCCESSES;
        }
    }

    public static int levelFor(Connection connection, String assignee, String toolName,
                               int baseLevel, int successesRequired) {
        if (baseLevel < 2 || successesRequired <= 0) {
            return baseLevel;
        }
        int successes = successes(connection, assignee, toolName);
        return successes >= successesRequired ? 1 : baseLevel;
    }

    public static void recordOutcome(Connection connection, Run run, String status,
                                     int successesRequired) {
        if ("succeeded".equals(status)) {
            recordSuccess(connection, run, successesRequired);
        } else if ("failed".equals(status) || "degraded".equals(status)
                || "cancelled".equals(status) || "outcome_unknown".equals(status)) {
            recordFailure(connection, run, "run_" + status, successesRequired);
        }
    }

    /** 只统计经过双审且已 ack 的工具；低预算单审不建立信任。 */
    private static void recordSuccess(Connection connection, Run run, int successesRequired) {
        if (successesRequired <= 0) {
            return;
        }
        List<String> tools = new ArrayList<>();
        try (PreparedStatement statement = connection.prepareStatement("""
                SELECT DISTINCT s.tool_name
                FROM side_effects s JOIN approvals a ON a.approval_id = s.approval_id
                WHERE s.run_id = ? AND s.attempt_status = 'acked' AND a.required_approvals = 2
                """)) {
            statement.setString(1, run.runId());
            try (ResultSet rows = statement.executeQuery()) {
                while (rows.next()) {
                    tools.add(rows.getString("tool_name"));
                }
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("list trusted tools failed", exc);
        }
        for (String tool : tools) {
            int before = successes(connection, run.assignee(), tool);
            int after = before + 1;
            upsert(connection, run.assignee(), tool, after);
            if (before < successesRequired && after >= successesRequired) {
                Map<String, Object> payload = new LinkedHashMap<>();
                payload.put("assignee", run.assignee());
                payload.put("tool", tool);
                payload.put("from_level", 2);
                payload.put("to_level", 1);
                payload.put("successes", after);
                payload.put("required_successes", successesRequired);
                payload.put("reason", "consecutive_successes");
                AuditChain.append(connection, run.runId(), "trust_changed", payload);
            }
        }
    }

    /** 失败收回该 assignee 的全部信任，宁可回到双审也不保留跨任务信用。 */
    public static void recordFailure(Connection connection, Run run, String reason,
                                     int successesRequired) {
        List<String[]> rows = new ArrayList<>();
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT tool_name, successes FROM approval_trust WHERE assignee = ? AND successes > 0")) {
            statement.setString(1, run.assignee());
            try (ResultSet result = statement.executeQuery()) {
                while (result.next()) {
                    rows.add(new String[]{result.getString("tool_name"),
                            String.valueOf(result.getInt("successes"))});
                }
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("list trust reset failed", exc);
        }
        if (rows.isEmpty()) {
            return;
        }
        try (PreparedStatement statement = connection.prepareStatement(
                "UPDATE approval_trust SET successes = 0, updated_at = ? WHERE assignee = ?")) {
            statement.setString(1, Time.now());
            statement.setString(2, run.assignee());
            statement.executeUpdate();
        } catch (SQLException exc) {
            throw new IllegalStateException("reset trust failed", exc);
        }
        for (String[] row : rows) {
            int before = Integer.parseInt(row[1]);
            boolean wasDowngraded = successesRequired > 0 && before >= successesRequired;
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("assignee", run.assignee());
            payload.put("tool", row[0]);
            payload.put("from_level", wasDowngraded ? 1 : 2);
            payload.put("to_level", 2);
            payload.put("successes", before);
            payload.put("reason", reason);
            AuditChain.append(connection, run.runId(),
                    wasDowngraded ? "trust_changed" : "trust_reset", payload);
        }
    }

    private static int successes(Connection connection, String assignee, String tool) {
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT successes FROM approval_trust WHERE assignee = ? AND tool_name = ?")) {
            statement.setString(1, assignee);
            statement.setString(2, tool);
            try (ResultSet rows = statement.executeQuery()) {
                return rows.next() ? rows.getInt("successes") : 0;
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("read trust failed", exc);
        }
    }

    private static void upsert(Connection connection, String assignee, String tool, int successes) {
        try (PreparedStatement statement = connection.prepareStatement("""
                INSERT INTO approval_trust (assignee, tool_name, successes, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(assignee, tool_name) DO UPDATE SET successes = excluded.successes,
                                                              updated_at = excluded.updated_at
                """)) {
            statement.setString(1, assignee);
            statement.setString(2, tool);
            statement.setInt(3, successes);
            statement.setString(4, Time.now());
            statement.executeUpdate();
        } catch (SQLException exc) {
            throw new IllegalStateException("upsert trust failed", exc);
        }
    }
}
