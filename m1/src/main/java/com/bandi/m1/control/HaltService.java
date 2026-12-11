package com.bandi.m1.control;

import com.bandi.m1.http.ApiException;
import com.bandi.m1.store.Db;
import com.bandi.m1.util.Time;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * 全局停止权（kill switch）。
 *
 * <p>halt 之后只拒绝"新工作"：创建 run、start、resume、工具调用申请。
 * 仍然允许 cancel / finish / ack / 审批裁决，保证停机时能把在途的账平掉，
 * 不会因为一个开关把所有 run 卡在非终态。
 *
 * <p>状态落库而不是放内存：重启不会静默恢复派发。停机是操作员的决定，
 * 必须由人显式 resume 才能解除。
 */
public final class HaltService {
    static final String HALT = "halt";
    static final String RESUME = "resume";

    private final Db db;

    public HaltService(Db db) {
        this.db = db;
    }

    public Map<String, Object> halt(Map<String, Object> body) {
        return transition(body, HALT);
    }

    public Map<String, Object> resume(Map<String, Object> body) {
        return transition(body, RESUME);
    }

    public Map<String, Object> status() {
        return db.tx(this::status);
    }

    /** 事务内判定，不新开事务；给已经处在 db.tx 里的调用方用。 */
    public boolean isHalted(Connection connection) {
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT action FROM control_events ORDER BY id DESC LIMIT 1");
             ResultSet rows = statement.executeQuery()) {
            return rows.next() && HALT.equals(rows.getString("action"));
        } catch (SQLException exc) {
            throw new IllegalStateException("read control state failed", exc);
        }
    }

    /** 顶层入口用：停机时直接 409，不进入后续任何副作用。 */
    public void requireAdmission() {
        if (db.tx(this::isHalted)) {
            throw new ApiException(409, "halted",
                    "control plane is halted; resume before admitting new work");
        }
    }

    private Map<String, Object> transition(Map<String, Object> body, String action) {
        String operator = requireText(body, "operator");
        String reason = body.get("reason") == null ? "" : String.valueOf(body.get("reason")).trim();
        return db.tx(connection -> {
            boolean halted = isHalted(connection);
            boolean target = HALT.equals(action);
            Map<String, Object> result = new LinkedHashMap<>();
            if (halted == target) {
                result.put("changed", false);
                result.put("state", status(connection));
                return result;
            }
            try (PreparedStatement insert = connection.prepareStatement(
                    "INSERT INTO control_events (action, operator, reason, created_at) VALUES (?, ?, ?, ?)")) {
                insert.setString(1, action);
                insert.setString(2, operator);
                insert.setString(3, reason);
                insert.setString(4, Time.now());
                insert.executeUpdate();
            } catch (SQLException exc) {
                throw new IllegalStateException("write control event failed", exc);
            }
            result.put("changed", true);
            result.put("state", status(connection));
            return result;
        });
    }

    private Map<String, Object> status(Connection connection) {
        Map<String, Object> state = new LinkedHashMap<>();
        state.put("halted", isHalted(connection));
        try (PreparedStatement last = connection.prepareStatement(
                "SELECT action, operator, reason, created_at FROM control_events ORDER BY id DESC LIMIT 1");
             ResultSet rows = last.executeQuery()) {
            if (rows.next()) {
                state.put("last_action", rows.getString("action"));
                state.put("operator", rows.getString("operator"));
                state.put("reason", rows.getString("reason"));
                state.put("since", rows.getString("created_at"));
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("read control state failed", exc);
        }
        try (PreparedStatement count = connection.prepareStatement("SELECT COUNT(*) FROM control_events");
             ResultSet rows = count.executeQuery()) {
            state.put("events", rows.next() ? rows.getInt(1) : 0);
        } catch (SQLException exc) {
            throw new IllegalStateException("count control events failed", exc);
        }
        return state;
    }

    private String requireText(Map<String, Object> body, String field) {
        Object value = body.get(field);
        if (value == null || String.valueOf(value).isBlank()) {
            throw new ApiException(400, "invalid_" + field, field + " is required");
        }
        return String.valueOf(value).trim();
    }
}
