package com.bandi.m1.run;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.Optional;

/** runs 表的唯一读写点（红线 R1 的落点：状态只在这里与 RunService 推进）。 */
public final class RunRepository {
    private RunRepository() {
    }

    public static Optional<Run> findById(Connection connection, String runId) {
        String sql = "SELECT * FROM runs WHERE run_id = ?";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, runId);
            try (ResultSet rows = statement.executeQuery()) {
                return rows.next() ? Optional.of(map(rows)) : Optional.empty();
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("find run failed", exc);
        }
    }

    public static Optional<Run> findByIdempotencyKey(Connection connection, String key) {
        String sql = "SELECT * FROM runs WHERE idempotency_key = ?";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, key);
            try (ResultSet rows = statement.executeQuery()) {
                return rows.next() ? Optional.of(map(rows)) : Optional.empty();
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("find run by idempotency key failed", exc);
        }
    }

    public static void insert(Connection connection, Run run) {
        String sql = """
                INSERT INTO runs (run_id, idempotency_key, status, assignee, capability_tier,
                                  budget_micro_usd, spent_micro_usd, reserved_micro_usd,
                                  contract_version, audit_head, last_event_seq, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """;
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, run.runId());
            statement.setString(2, run.idempotencyKey());
            statement.setString(3, run.status());
            statement.setString(4, run.assignee());
            statement.setInt(5, run.capabilityTier());
            statement.setLong(6, run.budgetMicroUsd());
            statement.setLong(7, run.spentMicroUsd());
            statement.setLong(8, run.reservedMicroUsd());
            statement.setString(9, run.contractVersion());
            statement.setString(10, run.auditHead());
            statement.setInt(11, run.lastEventSeq());
            statement.setString(12, run.createdAt());
            statement.setString(13, run.updatedAt());
            statement.executeUpdate();
        } catch (SQLException exc) {
            throw new IllegalStateException("insert run failed", exc);
        }
    }

    public static void updateStatus(Connection connection, String runId, String status, String updatedAt) {
        String sql = "UPDATE runs SET status = ?, updated_at = ? WHERE run_id = ?";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, status);
            statement.setString(2, updatedAt);
            statement.setString(3, runId);
            statement.executeUpdate();
        } catch (SQLException exc) {
            throw new IllegalStateException("update run status failed", exc);
        }
    }

    public static void updateBudget(Connection connection, String runId, long spent, long reserved, String updatedAt) {
        String sql = "UPDATE runs SET spent_micro_usd = ?, reserved_micro_usd = ?, updated_at = ? WHERE run_id = ?";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setLong(1, spent);
            statement.setLong(2, reserved);
            statement.setString(3, updatedAt);
            statement.setString(4, runId);
            statement.executeUpdate();
        } catch (SQLException exc) {
            throw new IllegalStateException("update run budget failed", exc);
        }
    }

    private static Run map(ResultSet rows) throws SQLException {
        return new Run(
                rows.getString("run_id"),
                rows.getString("idempotency_key"),
                rows.getString("status"),
                rows.getString("assignee"),
                rows.getInt("capability_tier"),
                rows.getLong("budget_micro_usd"),
                rows.getLong("spent_micro_usd"),
                rows.getLong("reserved_micro_usd"),
                rows.getString("contract_version"),
                rows.getString("audit_head"),
                rows.getInt("last_event_seq"),
                rows.getString("created_at"),
                rows.getString("updated_at"));
    }
}
