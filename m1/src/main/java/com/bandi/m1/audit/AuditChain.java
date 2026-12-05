package com.bandi.m1.audit;

import com.bandi.m1.contract.Json;
import com.bandi.m1.contract.JsonCanon;
import com.bandi.m1.util.Time;

import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** 只追加审计链：每条事件用 prev_digest -> digest 串起来，可逐条重算校验。 */
public final class AuditChain {
    public static final String GENESIS_DIGEST = "0".repeat(64);

    private AuditChain() {
    }

    public static String digest(String runId, int seqNo, String eventType,
                                Map<String, Object> payload, String prevDigest) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("seq_no", seqNo);
        body.put("event_type", eventType);
        body.put("run_id", runId);
        body.put("payload", payload);
        body.put("prev_digest", prevDigest);
        return JsonCanon.sha256Hex(body);
    }

    public static String append(Connection connection, String runId, String eventType,
                                Map<String, Object> payload) {
        try {
            int seq = 1;
            String prev = GENESIS_DIGEST;
            try (PreparedStatement last = connection.prepareStatement(
                    "SELECT seq_no, digest FROM run_events WHERE run_id = ? ORDER BY seq_no DESC LIMIT 1")) {
                last.setString(1, runId);
                try (ResultSet rows = last.executeQuery()) {
                    if (rows.next()) {
                        seq = rows.getInt("seq_no") + 1;
                        prev = rows.getString("digest");
                    }
                }
            }
            String now = Time.now();
            String digest = digest(runId, seq, eventType, payload, prev);
            try (PreparedStatement insert = connection.prepareStatement("""
                    INSERT INTO run_events (run_id, seq_no, event_type, payload_json, prev_digest, digest, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """)) {
                insert.setString(1, runId);
                insert.setInt(2, seq);
                insert.setString(3, eventType);
                insert.setString(4, JsonCanon.canonical(payload));
                insert.setString(5, prev);
                insert.setString(6, digest);
                insert.setString(7, now);
                insert.executeUpdate();
            }
            try (PreparedStatement update = connection.prepareStatement(
                    "UPDATE runs SET audit_head = ?, last_event_seq = ?, updated_at = ? WHERE run_id = ?")) {
                update.setString(1, digest);
                update.setInt(2, seq);
                update.setString(3, now);
                update.setString(4, runId);
                update.executeUpdate();
            }
            return digest;
        } catch (SQLException exc) {
            throw new IllegalStateException("append audit event failed", exc);
        }
    }

    public static Map<String, Object> verify(Connection connection, String runId) {
        List<Map<String, Object>> events = list(connection, runId);
        String prev = GENESIS_DIGEST;
        boolean ok = true;
        Integer firstBad = null;
        int expectedSeq = 1;
        for (Map<String, Object> event : events) {
            int seq = ((Number) event.get("seq_no")).intValue();
            String eventType = String.valueOf(event.get("event_type"));
            Map<String, Object> payload = Json.asObject(event.get("payload"));
            String actualPrev = String.valueOf(event.get("prev_digest"));
            String actualDigest = String.valueOf(event.get("digest"));
            String expected = digest(runId, seq, eventType, payload, prev);
            if (seq != expectedSeq || !prev.equals(actualPrev) || !expected.equals(actualDigest)) {
                ok = false;
                if (firstBad == null) {
                    firstBad = seq;
                }
            }
            prev = actualDigest;
            expectedSeq++;
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("run_id", runId);
        result.put("ok", ok);
        result.put("events", events.size());
        result.put("head", prev);
        result.put("first_bad_seq", firstBad);
        return result;
    }

    public static List<Map<String, Object>> list(Connection connection, String runId) {
        List<Map<String, Object>> events = new ArrayList<>();
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT seq_no, event_type, payload_json, prev_digest, digest, created_at " +
                        "FROM run_events WHERE run_id = ? ORDER BY seq_no ASC")) {
            statement.setString(1, runId);
            try (ResultSet rows = statement.executeQuery()) {
                while (rows.next()) {
                    Map<String, Object> event = new LinkedHashMap<>();
                    event.put("seq_no", rows.getInt("seq_no"));
                    event.put("event_type", rows.getString("event_type"));
                    event.put("payload", Json.parse(rows.getString("payload_json")));
                    event.put("prev_digest", rows.getString("prev_digest"));
                    event.put("digest", rows.getString("digest"));
                    event.put("created_at", rows.getString("created_at"));
                    events.add(event);
                }
            }
            return events;
        } catch (SQLException exc) {
            throw new IllegalStateException("list audit events failed", exc);
        }
    }
}
