package com.bandi.m1.budget;

import com.bandi.m1.http.ApiException;
import com.bandi.m1.run.Run;
import com.bandi.m1.run.RunRepository;
import com.bandi.m1.util.Time;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;

/** 整数 micro-USD 预算账本：reserve -> charge + release，全程无浮点。 */
public final class BudgetService {
    private BudgetService() {
    }

    public static long reserve(Connection connection, Run run, long amount, String key) {
        if (amount < 0) {
            throw new ApiException(400, "invalid_amount", "reserve_micro_usd must be >= 0");
        }
        long available = run.remaining();
        if (amount > available) {
            throw new ApiException(409, "budget_exceeded",
                    "reserve exceeds available budget",
                    java.util.Map.of("available", available, "requested", amount));
        }
        long reservedAfter = run.reservedMicroUsd() + amount;
        long remaining = run.budgetMicroUsd() - run.spentMicroUsd() - reservedAfter;
        RunRepository.updateBudget(connection, run.runId(), run.spentMicroUsd(), reservedAfter, Time.now());
        insertEntry(connection, run.runId(), "reserve", amount, remaining, "reserve:" + key);
        return remaining;
    }

    public static long charge(Connection connection, Run run, long amount, String key) {
        if (amount < 0) {
            throw new ApiException(400, "invalid_amount", "charge_micro_usd must be >= 0");
        }
        long reserved = run.reservedMicroUsd();
        if (amount > reserved) {
            throw new ApiException(409, "budget_exceeded",
                    "charge exceeds reserved budget",
                    java.util.Map.of("available", reserved, "requested", amount));
        }
        long spentAfter = run.spentMicroUsd() + amount;
        long remaining = run.budgetMicroUsd() - spentAfter;
        RunRepository.updateBudget(connection, run.runId(), spentAfter, 0L, Time.now());
        insertEntry(connection, run.runId(), "charge", amount, remaining, key + ":charge");
        long released = reserved - amount;
        if (released > 0) {
            insertEntry(connection, run.runId(), "release", released, remaining, key + ":release");
        }
        return spentAfter;
    }

    public static long release(Connection connection, Run run, String key) {
        long reserved = run.reservedMicroUsd();
        if (reserved <= 0) {
            return 0;
        }
        long remaining = run.budgetMicroUsd() - run.spentMicroUsd();
        RunRepository.updateBudget(connection, run.runId(), run.spentMicroUsd(), 0L, Time.now());
        insertEntry(connection, run.runId(), "release", reserved, remaining, "cancel:" + key + ":release");
        return reserved;
    }

    private static void insertEntry(Connection connection, String runId, String type,
                                    long amount, long balance, String key) {
        try (PreparedStatement statement = connection.prepareStatement("""
                INSERT INTO budget_ledger (run_id, entry_type, amount_micro_usd, balance_micro_usd,
                                           idempotency_key, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """)) {
            statement.setString(1, runId);
            statement.setString(2, type);
            statement.setLong(3, amount);
            statement.setLong(4, balance);
            statement.setString(5, key);
            statement.setString(6, Time.now());
            statement.executeUpdate();
        } catch (SQLException exc) {
            if (isUniqueViolation(exc)) {
                verifyExisting(connection, runId, type, amount, key);
                return;
            }
            throw new IllegalStateException("insert budget ledger failed", exc);
        }
    }

    private static void verifyExisting(Connection connection, String runId, String type,
                                       long amount, String key) {
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT run_id, entry_type, amount_micro_usd FROM budget_ledger WHERE idempotency_key = ?")) {
            statement.setString(1, key);
            try (ResultSet rows = statement.executeQuery()) {
                if (rows.next()
                        && runId.equals(rows.getString("run_id"))
                        && type.equals(rows.getString("entry_type"))
                        && amount == rows.getLong("amount_micro_usd")) {
                    return;
                }
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("verify budget ledger failed", exc);
        }
        throw new ApiException(409, "idem_conflict", "budget ledger idempotency key reused with different payload");
    }

    private static boolean isUniqueViolation(SQLException exc) {
        String message = String.valueOf(exc.getMessage()).toLowerCase();
        return message.contains("unique") || message.contains("constraint");
    }
}
