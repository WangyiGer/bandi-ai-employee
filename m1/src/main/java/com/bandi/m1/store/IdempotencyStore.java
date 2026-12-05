package com.bandi.m1.store;

import com.bandi.m1.contract.Json;
import com.bandi.m1.contract.JsonCanon;
import com.bandi.m1.util.Time;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.Map;
import java.util.Optional;

/** start / finish / resume / approval 的幂等响应账本。 */
public final class IdempotencyStore {
    private IdempotencyStore() {
    }

    public static Optional<Map<String, Object>> get(Connection connection, String scope, String key) {
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT response_json FROM idem WHERE scope = ? AND key = ?")) {
            statement.setString(1, scope);
            statement.setString(2, key);
            try (ResultSet rows = statement.executeQuery()) {
                if (!rows.next()) {
                    return Optional.empty();
                }
                return Optional.of(Json.asObject(Json.parse(rows.getString("response_json"))));
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("read idem record failed", exc);
        }
    }

    public static void put(Connection connection, String scope, String key, Map<String, Object> response) {
        try (PreparedStatement statement = connection.prepareStatement(
                "INSERT OR REPLACE INTO idem (scope, key, response_json, created_at) VALUES (?, ?, ?, ?)")) {
            statement.setString(1, scope);
            statement.setString(2, key);
            statement.setString(3, JsonCanon.canonical(response));
            statement.setString(4, Time.now());
            statement.executeUpdate();
        } catch (SQLException exc) {
            throw new IllegalStateException("write idem record failed", exc);
        }
    }
}
