package com.bandi.m1.policy;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;

/** run 级不可信输入标记：一次外读回执即可把 run 标脏，此后外发必须走审批。 */
public final class RunTaint {
    private RunTaint() {
    }

    /** 返回 true 表示这是本 run 的第一次标记。 */
    public static boolean mark(Connection connection, String runId, String tool,
                              int attemptNo, String now) {
        if (load(connection, runId).isPresent()) {
            return false;
        }
        try (PreparedStatement statement = connection.prepareStatement(
                "INSERT INTO run_taint (run_id, source_tool, attempt_no, created_at) VALUES (?, ?, ?, ?)")) {
            statement.setString(1, runId);
            statement.setString(2, tool);
            statement.setInt(3, attemptNo);
            statement.setString(4, now);
            statement.executeUpdate();
            return true;
        } catch (SQLException exc) {
            throw new IllegalStateException("mark run taint failed", exc);
        }
    }

    public static boolean isTainted(Connection connection, String runId) {
        return load(connection, runId).isPresent();
    }

    public static Optional<Map<String, Object>> load(Connection connection, String runId) {
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT run_id, source_tool, attempt_no, created_at FROM run_taint WHERE run_id = ?")) {
            statement.setString(1, runId);
            try (ResultSet rows = statement.executeQuery()) {
                if (!rows.next()) {
                    return Optional.empty();
                }
                Map<String, Object> result = new LinkedHashMap<>();
                result.put("source_tool", rows.getString("source_tool"));
                result.put("attempt_no", rows.getInt("attempt_no"));
                result.put("created_at", rows.getString("created_at"));
                return Optional.of(result);
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("load run taint failed", exc);
        }
    }
}
