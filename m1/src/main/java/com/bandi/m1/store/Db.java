package com.bandi.m1.store;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;

/**
 * SQLite 状态库。M1 是唯一写入方；所有事务在单连接上串行化，避免 SQLite 并发写锁。
 */
public final class Db implements AutoCloseable {
    @FunctionalInterface
    public interface TxFunction<T> {
        T apply(Connection connection) throws Exception;
    }

    private final Connection connection;

    public Db(Path file) {
        try {
            if (file.getParent() != null) {
                Files.createDirectories(file.getParent());
            }
            Class.forName("org.sqlite.JDBC");
            connection = DriverManager.getConnection("jdbc:sqlite:" + file.toAbsolutePath());
            try (Statement statement = connection.createStatement()) {
                statement.execute("PRAGMA journal_mode=WAL");
                statement.execute("PRAGMA busy_timeout=5000");
                statement.execute("PRAGMA foreign_keys=ON");
            }
            connection.setAutoCommit(true);
            initSchema();
        } catch (Exception exc) {
            throw new IllegalStateException("cannot open sqlite state db: " + file, exc);
        }
    }

    private void initSchema() throws SQLException {
        try (Statement statement = connection.createStatement()) {
            statement.executeUpdate("""
                    CREATE TABLE IF NOT EXISTS runs (
                      run_id TEXT PRIMARY KEY,
                      idempotency_key TEXT NOT NULL UNIQUE,
                      status TEXT NOT NULL,
                      assignee TEXT NOT NULL,
                      capability_tier INTEGER NOT NULL,
                      budget_micro_usd INTEGER NOT NULL,
                      spent_micro_usd INTEGER NOT NULL DEFAULT 0,
                      reserved_micro_usd INTEGER NOT NULL DEFAULT 0,
                      contract_version TEXT NOT NULL,
                      audit_head TEXT NOT NULL,
                      last_event_seq INTEGER NOT NULL DEFAULT 0,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL
                    )
                    """);
            statement.executeUpdate("""
                    CREATE TABLE IF NOT EXISTS run_events (
                      run_id TEXT NOT NULL,
                      seq_no INTEGER NOT NULL,
                      event_type TEXT NOT NULL,
                      payload_json TEXT NOT NULL,
                      prev_digest TEXT NOT NULL,
                      digest TEXT NOT NULL,
                      created_at TEXT NOT NULL,
                      PRIMARY KEY (run_id, seq_no)
                    )
                    """);
            statement.executeUpdate("""
                    CREATE TABLE IF NOT EXISTS budget_ledger (
                      id INTEGER PRIMARY KEY AUTOINCREMENT,
                      run_id TEXT NOT NULL,
                      entry_type TEXT NOT NULL,
                      amount_micro_usd INTEGER NOT NULL,
                      balance_micro_usd INTEGER NOT NULL,
                      idempotency_key TEXT NOT NULL UNIQUE,
                      created_at TEXT NOT NULL
                    )
                    """);
            statement.executeUpdate("""
                    CREATE TABLE IF NOT EXISTS side_effects (
                      id INTEGER PRIMARY KEY AUTOINCREMENT,
                      run_id TEXT NOT NULL,
                      attempt_no INTEGER NOT NULL,
                      tool_name TEXT NOT NULL,
                      attempt_status TEXT NOT NULL,
                      receipt_json TEXT NOT NULL,
                      capability_tier INTEGER NOT NULL,
                      approval_id TEXT,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL,
                      UNIQUE (run_id, attempt_no)
                    )
                    """);
            statement.executeUpdate("CREATE UNIQUE INDEX IF NOT EXISTS uk_side_effect_approval ON side_effects(approval_id) WHERE approval_id IS NOT NULL");
            statement.executeUpdate("""
                    CREATE TABLE IF NOT EXISTS approvals (
                      approval_id TEXT PRIMARY KEY,
                      run_id TEXT NOT NULL,
                      tool_name TEXT NOT NULL,
                      decision TEXT NOT NULL,
                      card_msg_id TEXT,
                      operator TEXT,
                      args_json TEXT,
                      args_digest TEXT,
                      expires_at TEXT,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL
                    )
                    """);
            ensureColumn(statement, "approvals", "args_json", "TEXT");
            ensureColumn(statement, "approvals", "args_digest", "TEXT");
            ensureColumn(statement, "approvals", "expires_at", "TEXT");
            ensureColumn(statement, "approvals", "approval_level", "INTEGER NOT NULL DEFAULT 1");
            ensureColumn(statement, "approvals", "required_approvals", "INTEGER NOT NULL DEFAULT 1");
            ensureColumn(statement, "approvals", "approvals_json", "TEXT");
            statement.executeUpdate("""
                    CREATE TABLE IF NOT EXISTS approval_trust (
                      assignee TEXT NOT NULL,
                      tool_name TEXT NOT NULL,
                      successes INTEGER NOT NULL DEFAULT 0,
                      updated_at TEXT NOT NULL,
                      PRIMARY KEY (assignee, tool_name)
                    )
                    """);
            statement.executeUpdate("""
                    CREATE TABLE IF NOT EXISTS idem (
                      scope TEXT NOT NULL,
                      key TEXT NOT NULL,
                      response_json TEXT NOT NULL,
                      created_at TEXT NOT NULL,
                      PRIMARY KEY (scope, key)
                    )
                    """);
            statement.executeUpdate("""
                    CREATE TABLE IF NOT EXISTS control_events (
                      id INTEGER PRIMARY KEY AUTOINCREMENT,
                      action TEXT NOT NULL,
                      operator TEXT NOT NULL,
                      reason TEXT,
                      created_at TEXT NOT NULL
                    )
                    """);
            statement.executeUpdate("""
                    CREATE TABLE IF NOT EXISTS run_capabilities (
                      run_id TEXT PRIMARY KEY,
                      tools_json TEXT,
                      read_roots_json TEXT NOT NULL,
                      write_roots_json TEXT NOT NULL,
                      workspace TEXT,
                      egress INTEGER NOT NULL DEFAULT 0,
                      created_at TEXT NOT NULL
                    )
                    """);
            statement.executeUpdate("""
                    CREATE TABLE IF NOT EXISTS run_taint (
                      run_id TEXT PRIMARY KEY,
                      source_tool TEXT NOT NULL,
                      attempt_no INTEGER NOT NULL,
                      created_at TEXT NOT NULL
                    )
                    """);
            statement.executeUpdate("CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status)");
            statement.executeUpdate("CREATE INDEX IF NOT EXISTS idx_side_effects_status ON side_effects(run_id, attempt_status)");
            statement.executeUpdate("CREATE INDEX IF NOT EXISTS idx_approvals_run ON approvals(run_id, decision)");
        }
    }

    /** 兼容已有库：只加列，不改旧数据；旧审批缺少参数摘要时会在消费侧失败关闭。 */
    private void ensureColumn(Statement statement, String table, String column, String definition)
            throws SQLException {
        boolean exists = false;
        try (ResultSet rows = statement.executeQuery("PRAGMA table_info(" + table + ")")) {
            while (rows.next()) {
                if (column.equals(rows.getString("name"))) {
                    exists = true;
                    break;
                }
            }
        }
        if (!exists) {
            statement.executeUpdate("ALTER TABLE " + table + " ADD COLUMN " + column + " " + definition);
        }
    }

    public synchronized <T> T tx(TxFunction<T> function) {
        try {
            connection.setAutoCommit(false);
            try {
                T result = function.apply(connection);
                connection.commit();
                return result;
            } catch (Exception exc) {
                connection.rollback();
                if (exc instanceof RuntimeException runtime) {
                    throw runtime;
                }
                throw new IllegalStateException("transaction failed", exc);
            } finally {
                connection.setAutoCommit(true);
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("sqlite transaction error", exc);
        }
    }

    public synchronized Connection connection() {
        return connection;
    }

    @Override
    public synchronized void close() {
        try {
            connection.close();
        } catch (SQLException ignored) {
            // 关闭失败不覆盖主流程异常
        }
    }
}
