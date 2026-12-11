package com.bandi.m1.budget;

import com.bandi.m1.http.ApiException;
import com.bandi.m1.util.Time;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 组织级花费硬闸：日 / 月 / 单 agent 日预算。
 *
 * <p>口径是“已确认支出 + 在途 run 的剩余授权 + 新 run 的预算上限”：
 * 已充值的花费按 UTC 日期从 budget_ledger 汇总；未终结 run 的 budget - spent
 * 视为今天仍可能花出去的钱。这样在创建时就 fail closed，而不是等账单。
 * 任一上限为 0 表示该维度不设闸。</p>
 */
public final class SpendCaps {
    private static final String DAILY_ENV = "BANDI_M1_DAILY_BUDGET_MICRO_USD";
    private static final String MONTHLY_ENV = "BANDI_M1_MONTHLY_BUDGET_MICRO_USD";
    private static final String AGENT_ENV = "BANDI_M1_AGENT_DAILY_BUDGET_MICRO_USD";

    private final long dailyMicroUsd;
    private final long monthlyMicroUsd;
    private final long agentDailyMicroUsd;

    public SpendCaps(long dailyMicroUsd, long monthlyMicroUsd, long agentDailyMicroUsd) {
        if (dailyMicroUsd < 0 || monthlyMicroUsd < 0 || agentDailyMicroUsd < 0) {
            throw new IllegalArgumentException("budget caps must be >= 0");
        }
        this.dailyMicroUsd = dailyMicroUsd;
        this.monthlyMicroUsd = monthlyMicroUsd;
        this.agentDailyMicroUsd = agentDailyMicroUsd;
    }

    public static SpendCaps unlimited() {
        return new SpendCaps(0, 0, 0);
    }

    /** CLI --daily-budget/--monthly-budget/--agent-daily-budget 优先，其次环境变量；非法值启动即拒绝。 */
    public static SpendCaps from(Map<String, String> options) {
        return new SpendCaps(
                readLong(options, "daily-budget", DAILY_ENV),
                readLong(options, "monthly-budget", MONTHLY_ENV),
                readLong(options, "agent-daily-budget", AGENT_ENV));
    }

    private static long readLong(Map<String, String> options, String option, String env) {
        String raw = options.getOrDefault(option, System.getenv().getOrDefault(env, "0")).trim();
        if (raw.isEmpty()) {
            return 0;
        }
        try {
            long value = Long.parseLong(raw);
            if (value < 0) {
                throw new IllegalArgumentException("budget cap must be >= 0: " + env + "=" + raw);
            }
            return value;
        } catch (NumberFormatException exc) {
            throw new IllegalArgumentException("budget cap is not an integer: " + env + "=" + raw);
        }
    }

    public boolean isUnlimited() {
        return dailyMicroUsd == 0 && monthlyMicroUsd == 0 && agentDailyMicroUsd == 0;
    }

    public Map<String, Object> view() {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("daily_micro_usd", dailyMicroUsd);
        result.put("monthly_micro_usd", monthlyMicroUsd);
        result.put("agent_daily_micro_usd", agentDailyMicroUsd);
        result.put("unlimited", isUnlimited());
        return result;
    }

    /** 在 run 落库前调用；超过任一上限抛 409，事务内不留下半个 run。 */
    public void checkCreate(Connection connection, String assignee, long requestedBudget,
                            Iterable<String> terminalStates) {
        if (isUnlimited()) {
            return;
        }
        String now = Time.now();
        String today = now.substring(0, 10);
        String month = now.substring(0, 7);
        long chargedToday = charged(connection, today, null);
        long chargedMonth = charged(connection, month, null);
        long chargedAgentToday = charged(connection, today, assignee);
        long activeAll = activeCommitted(connection, terminalStates, null);
        long activeAgent = activeCommitted(connection, terminalStates, assignee);

        check("daily", dailyMicroUsd, chargedToday + activeAll, requestedBudget);
        check("monthly", monthlyMicroUsd, chargedMonth + activeAll, requestedBudget);
        check("agent_daily", agentDailyMicroUsd, chargedAgentToday + activeAgent, requestedBudget);
    }

    private void check(String scope, long limit, long used, long requested) {
        if (limit == 0 || requested <= limit - used) {
            return;
        }
        Map<String, Object> detail = new LinkedHashMap<>();
        detail.put("scope", scope);
        detail.put("limit_micro_usd", limit);
        detail.put("used_micro_usd", used);
        detail.put("requested_micro_usd", requested);
        throw new ApiException(409, "budget_cap_exceeded",
                "run budget would exceed " + scope + " cap", detail);
    }

    /** budget_ledger 的 charge 行才是真花钱；reserve/release 不重复计。 */
    private long charged(Connection connection, String prefix, String assignee) {
        String sql = "SELECT COALESCE(SUM(l.amount_micro_usd), 0) FROM budget_ledger l"
                + (assignee == null ? "" : " JOIN runs r ON r.run_id = l.run_id")
                + " WHERE l.entry_type = 'charge' AND l.created_at LIKE ?"
                + (assignee == null ? "" : " AND r.assignee = ?");
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, prefix + "%");
            if (assignee != null) {
                statement.setString(2, assignee);
            }
            try (ResultSet rows = statement.executeQuery()) {
                return rows.next() ? rows.getLong(1) : 0L;
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("sum charged budget failed", exc);
        }
    }

    /** 未终结 run 的剩余授权额度；已终结的 run 不再可能继续花。 */
    private long activeCommitted(Connection connection, Iterable<String> terminalStates, String assignee) {
        List<String> terminal = new java.util.ArrayList<>();
        for (String state : terminalStates) {
            terminal.add(state);
        }
        if (terminal.isEmpty()) {
            throw new IllegalStateException("contract has no terminal states");
        }
        StringBuilder sql = new StringBuilder(
                "SELECT COALESCE(SUM(CASE WHEN budget_micro_usd > spent_micro_usd"
                        + " THEN budget_micro_usd - spent_micro_usd ELSE 0 END), 0) FROM runs WHERE status NOT IN (");
        for (int i = 0; i < terminal.size(); i++) {
            sql.append(i == 0 ? "?" : ", ?");
        }
        sql.append(")");
        if (assignee != null) {
            sql.append(" AND assignee = ?");
        }
        try (PreparedStatement statement = connection.prepareStatement(sql.toString())) {
            int index = 1;
            for (String state : terminal) {
                statement.setString(index++, state);
            }
            if (assignee != null) {
                statement.setString(index, assignee);
            }
            try (ResultSet rows = statement.executeQuery()) {
                return rows.next() ? rows.getLong(1) : 0L;
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("sum active committed budget failed", exc);
        }
    }
}
