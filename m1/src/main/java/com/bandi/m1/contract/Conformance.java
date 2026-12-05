package com.bandi.m1.contract;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** 与 Python bandi.conformance 逐函数对应；只做纯计算，用于 golden 双端对拍。 */
public final class Conformance {
    public static final String GENESIS_DIGEST = "0".repeat(64);

    private Conformance() {
    }

    public static Map<String, Object> idempotencyPayload(Map<String, Object> dispatch) {
        Map<String, Object> task = asMap(dispatch.get("task"));
        Map<String, Object> boundary = asMap(task.get("boundary"));
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("assignee", dispatch.get("assignee"));
        result.put("requester", dispatch.getOrDefault("requester", ""));
        result.put("source", dispatch.getOrDefault("source", ""));
        Map<String, Object> taskOut = new LinkedHashMap<>();
        Map<String, Object> boundaryOut = new LinkedHashMap<>();
        boundaryOut.put("allow", listOf(boundary.get("allow")));
        boundaryOut.put("deny", listOf(boundary.get("deny")));
        taskOut.put("boundary", boundaryOut);
        taskOut.put("text", task.getOrDefault("text", ""));
        taskOut.put("title", task.getOrDefault("title", ""));
        result.put("task", taskOut);
        return result;
    }

    public static String idempotencyKey(Map<String, Object> dispatch) {
        return JsonCanon.sha256Hex(idempotencyPayload(dispatch));
    }

    public static Map<String, Object> budgetReserve(long limit, long spent, long reserved, long request) {
        Map<String, Object> result = new LinkedHashMap<>();
        if (Math.min(Math.min(limit, spent), Math.min(reserved, request)) < 0) {
            result.put("ok", false);
            result.put("error", "invalid_amount");
            return result;
        }
        long available = limit - spent - reserved;
        if (request > available) {
            result.put("ok", false);
            result.put("error", "budget_exceeded");
            result.put("available", available);
            result.put("requested", request);
            return result;
        }
        long reservedAfter = reserved + request;
        result.put("ok", true);
        result.put("reserved_after", reservedAfter);
        result.put("remaining", limit - spent - reservedAfter);
        return result;
    }

    public static Map<String, Object> budgetCharge(long limit, long spent, long reserved, long charge) {
        Map<String, Object> result = new LinkedHashMap<>();
        if (Math.min(Math.min(limit, spent), Math.min(reserved, charge)) < 0) {
            result.put("ok", false);
            result.put("error", "invalid_amount");
            return result;
        }
        if (charge > reserved) {
            result.put("ok", false);
            result.put("error", "budget_exceeded");
            result.put("available", reserved);
            result.put("requested", charge);
            return result;
        }
        long spentAfter = spent + charge;
        result.put("ok", true);
        result.put("spent_after", spentAfter);
        result.put("reserved_after", 0);
        result.put("remaining", limit - spentAfter);
        result.put("released", reserved - charge);
        return result;
    }

    public static Map<String, Object> finishPlan(List<Map<String, Object>> attempts, String requestedOutcome) {
        List<Integer> unacked = new ArrayList<>();
        for (Map<String, Object> attempt : attempts) {
            if (!"acked".equals(attempt.get("status"))) {
                unacked.add(((Number) attempt.get("attempt_no")).intValue());
            }
        }
        unacked.sort(Integer::compareTo);
        Map<String, Object> result = new LinkedHashMap<>();
        if (!unacked.isEmpty()) {
            result.put("status", "outcome_unknown");
            result.put("reason", "unacked_attempts");
            result.put("unacked", unacked);
            return result;
        }
        result.put("status", requestedOutcome);
        result.put("reason", "all_receipts_acked");
        return result;
    }

    public static String auditDigest(String runId, int seqNo, String eventType,
                                     Map<String, Object> payload, String prevDigest) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("seq_no", seqNo);
        body.put("event_type", eventType);
        body.put("run_id", runId);
        body.put("payload", payload);
        body.put("prev_digest", prevDigest);
        return JsonCanon.sha256Hex(body);
    }

    @SuppressWarnings("unchecked")
    public static Map<String, Object> asMap(Object value) {
        if (value instanceof Map<?, ?> map) {
            return (Map<String, Object>) map;
        }
        return new LinkedHashMap<>();
    }

    @SuppressWarnings("unchecked")
    public static List<Object> listOf(Object value) {
        if (value instanceof List<?> list) {
            return (List<Object>) list;
        }
        return new ArrayList<>();
    }
}
