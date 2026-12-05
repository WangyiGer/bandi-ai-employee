package com.bandi.m1.run;

import java.util.LinkedHashMap;
import java.util.Map;

/** 一次 run 的权威快照。 */
public record Run(
        String runId,
        String idempotencyKey,
        String status,
        String assignee,
        int capabilityTier,
        long budgetMicroUsd,
        long spentMicroUsd,
        long reservedMicroUsd,
        String contractVersion,
        String auditHead,
        int lastEventSeq,
        String createdAt,
        String updatedAt) {

    public long remaining() {
        return budgetMicroUsd - spentMicroUsd - reservedMicroUsd;
    }

    public Map<String, Object> view() {
        Map<String, Object> budget = new LinkedHashMap<>();
        budget.put("limit", budgetMicroUsd);
        budget.put("spent", spentMicroUsd);
        budget.put("reserved", reservedMicroUsd);
        budget.put("remaining", remaining());
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("run_id", runId);
        result.put("status", status);
        result.put("assignee", assignee);
        result.put("capability_tier", capabilityTier);
        result.put("budget", budget);
        result.put("last_event_seq", lastEventSeq);
        result.put("audit_head", auditHead);
        result.put("contract_version", contractVersion);
        result.put("created_at", createdAt);
        result.put("updated_at", updatedAt);
        return result;
    }
}
