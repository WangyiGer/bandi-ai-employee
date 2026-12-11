package com.bandi.m1.run;

import com.bandi.m1.approval.ApprovalTrust;
import com.bandi.m1.audit.AuditChain;
import com.bandi.m1.budget.BudgetService;
import com.bandi.m1.budget.SpendCaps;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.contract.Json;
import com.bandi.m1.control.HaltService;
import com.bandi.m1.http.ApiException;
import com.bandi.m1.policy.RunCapabilities;
import com.bandi.m1.policy.RunTaint;
import com.bandi.m1.sideeffect.SideEffectService;
import com.bandi.m1.store.Db;
import com.bandi.m1.store.IdempotencyStore;
import com.bandi.m1.util.Ids;
import com.bandi.m1.util.Time;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

/** run 生命周期：全仓唯一的状态推进点（红线 R1）。 */
public final class RunService {
    private final Db db;
    private final Contracts contracts;
    private final HaltService halt;
    private final SpendCaps spendCaps;

    public RunService(Db db, Contracts contracts) {
        this(db, contracts, new HaltService(db));
    }

    public RunService(Db db, Contracts contracts, HaltService halt) {
        this(db, contracts, halt, SpendCaps.unlimited());
    }

    public RunService(Db db, Contracts contracts, HaltService halt, SpendCaps spendCaps) {
        this.db = db;
        this.contracts = contracts;
        this.halt = halt;
        this.spendCaps = spendCaps;
    }

    public SpendCaps spendCaps() {
        return spendCaps;
    }

    /** HTTP 层与测试共用同一个停止权实例，避免两个开关读同一张表却各自为政。 */
    public HaltService halt() {
        return halt;
    }

    public Map<String, Object> create(Map<String, Object> body) {
        String key = requireText(body, "idempotency_key");
        if (!key.matches("[A-Za-z0-9:_-]{8,128}")) {
            throw new ApiException(400, "invalid_idempotency_key", "idempotency_key must match [A-Za-z0-9:_-]{8,128}");
        }
        String dispatchId = requireText(body, "dispatch_id");
        String assignee = requireText(body, "assignee");
        int tier = Json.requireInt(body, "capability_tier");
        if (tier < 0 || tier > 3) {
            throw new ApiException(400, "invalid_capability_tier", "capability_tier must be 0..3");
        }
        long budget = Json.requireLong(body, "budget_micro_usd");
        if (budget < 0) {
            throw new ApiException(400, "invalid_budget", "budget_micro_usd must be >= 0");
        }
        String contractVersion = Json.text(body, "contract_version", contracts.version());
        if (!contracts.version().equals(contractVersion)) {
            throw new ApiException(400, "contract_version_mismatch",
                    "only frozen contract " + contracts.version() + " is accepted");
        }
        String source = Json.text(body, "source", "unknown");
        if (!List.of("feishu", "desktop", "verify", "eval", "unknown").contains(source)) {
            throw new ApiException(400, "invalid_source", "source must be feishu/desktop/verify/eval");
        }
        int priority = (int) Json.longValue(body, "priority", 5);
        RunCapabilities capabilities = RunCapabilities.parse(body.get("capabilities"), contracts);

        return db.tx(connection -> {
            Optional<Run> existing = RunRepository.findByIdempotencyKey(connection, key);
            if (existing.isPresent()) {
                return createResponse(existing.get(), false);
            }
            if (halt.isHalted(connection)) {
                throw new ApiException(409, "halted",
                        "control plane is halted; resume before admitting new work");
            }
            spendCaps.checkCreate(connection, assignee, budget, contracts.terminal());
            String now = Time.now();
            String runId = Ids.runId();
            Run run = new Run(runId, key, contracts.initialState(), assignee, tier, budget, 0, 0,
                    contracts.version(), AuditChain.GENESIS_DIGEST, 0, now, now);
            RunRepository.insert(connection, run);
            if (capabilities != null) {
                capabilities.store(connection, runId, now);
            }
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("dispatch_id", dispatchId);
            payload.put("source", source);
            payload.put("assignee", assignee);
            payload.put("capability_tier", tier);
            payload.put("budget_micro_usd", budget);
            payload.put("priority", priority);
            payload.put("capabilities", capabilities == null ? "unrestricted" : capabilities.view());
            AuditChain.append(connection, runId, "created", payload);
            return createResponse(RunRepository.findById(connection, runId).orElse(run), true);
        });
    }

    public Map<String, Object> get(String runId) {
        return db.tx(connection -> {
            Map<String, Object> view = requireRun(connection, runId).view();
            RunCapabilities.load(connection, runId).ifPresent(caps -> view.put("capabilities", caps.view()));
            view.put("tainted", RunTaint.isTainted(connection, runId));
            RunTaint.load(connection, runId).ifPresent(taint -> view.put("taint", taint));
            return view;
        });
    }

    public Map<String, Object> start(String runId, Map<String, Object> body) {
        String key = requireText(body, "idempotency_key");
        return db.tx(connection -> {
            String scope = "start:" + runId;
            Optional<Map<String, Object>> stored = IdempotencyStore.get(connection, scope, key);
            if (stored.isPresent()) {
                return stored.get();
            }
            if (halt.isHalted(connection)) {
                throw new ApiException(409, "halted",
                        "control plane is halted; resume before starting runs");
            }
            Run run = requireRun(connection, runId);
            if (!"created".equals(run.status())) {
                throw illegalTransition(run, "running");
            }
            RunCapabilities capabilities = RunCapabilities.load(connection, runId).orElse(null);
            List<String> allowedTools = capabilities == null
                    ? contracts.allowedTools(run.capabilityTier())
                    : capabilities.filterAllowed(contracts.allowedTools(run.capabilityTier()));
            long reserve = Json.longValue(body, "reserve_micro_usd", run.remaining());
            if (reserve < 0) {
                throw new ApiException(400, "invalid_amount", "reserve_micro_usd must be >= 0");
            }
            long remaining = BudgetService.reserve(connection, run, reserve, key);
            RunRepository.updateStatus(connection, runId, "running", Time.now());
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("reserve_micro_usd", reserve);
            payload.put("allowed_tools", allowedTools);
            AuditChain.append(connection, runId, "started", payload);
            Map<String, Object> budget = new LinkedHashMap<>();
            budget.put("limit", run.budgetMicroUsd());
            budget.put("reserved", reserve);
            budget.put("remaining", remaining);
            Map<String, Object> response = new LinkedHashMap<>();
            response.put("run_id", runId);
            response.put("status", "running");
            response.put("allowed_tools", allowedTools);
            response.put("budget", budget);
            IdempotencyStore.put(connection, scope, key, response);
            return response;
        });
    }

    public Map<String, Object> resume(String runId, Map<String, Object> body) {
        String key = requireText(body, "idempotency_key");
        return db.tx(connection -> {
            String scope = "resume:" + runId;
            Optional<Map<String, Object>> stored = IdempotencyStore.get(connection, scope, key);
            if (stored.isPresent()) {
                return stored.get();
            }
            if (halt.isHalted(connection)) {
                throw new ApiException(409, "halted",
                        "control plane is halted; resume the control plane before resuming runs");
            }
            Run run = requireRun(connection, runId);
            if (contracts.isTerminal(run.status())) {
                throw new ApiException(409, "already_terminal", "run is already terminal: " + run.status());
            }
            if ("running".equals(run.status())) {
                if (SideEffectService.hasIssued(connection, runId)) {
                    transition(connection, run, "outcome_unknown");
                    Map<String, Object> payload = new LinkedHashMap<>();
                    payload.put("reason", "unacked_attempts");
                    payload.put("from_status", "running");
                    AuditChain.append(connection, runId, "outcome_unknown", payload);
                    Map<String, Object> response = new LinkedHashMap<>();
                    response.put("run_id", runId);
                    response.put("status", "outcome_unknown");
                    response.put("reason", "unacked_attempts");
                    IdempotencyStore.put(connection, scope, key, response);
                    return response;
                }
                Map<String, Object> payload = new LinkedHashMap<>();
                payload.put("from_status", "running");
                payload.put("resumed_from_seq", run.lastEventSeq());
                AuditChain.append(connection, runId, "resumed", payload);
                Map<String, Object> response = new LinkedHashMap<>();
                response.put("run_id", runId);
                response.put("status", "running");
                response.put("resumed_from_seq", run.lastEventSeq());
                IdempotencyStore.put(connection, scope, key, response);
                return response;
            }
            if ("paused".equals(run.status())) {
                transition(connection, run, "running");
                Map<String, Object> payload = new LinkedHashMap<>();
                payload.put("from_status", "paused");
                payload.put("resumed_from_seq", run.lastEventSeq());
                AuditChain.append(connection, runId, "resumed", payload);
                Map<String, Object> response = new LinkedHashMap<>();
                response.put("run_id", runId);
                response.put("status", "running");
                response.put("resumed_from_seq", run.lastEventSeq());
                IdempotencyStore.put(connection, scope, key, response);
                return response;
            }
            throw illegalTransition(run, "running");
        });
    }

    public Map<String, Object> finish(String runId, Map<String, Object> body) {
        String key = requireText(body, "idempotency_key");
        String outcome = requireText(body, "outcome");
        if (!List.of("succeeded", "failed", "degraded").contains(outcome)) {
            throw new ApiException(400, "invalid_outcome", "outcome must be succeeded/failed/degraded");
        }
        long charge = Json.requireLong(body, "charge_micro_usd");
        if (charge < 0) {
            throw new ApiException(400, "invalid_amount", "charge_micro_usd must be >= 0");
        }
        List<Map<String, Object>> attempts = parseAttempts(body);
        return db.tx(connection -> {
            String scope = "finish:" + runId;
            Optional<Map<String, Object>> stored = IdempotencyStore.get(connection, scope, key);
            if (stored.isPresent()) {
                return stored.get();
            }
            Run run = requireRun(connection, runId);
            if (contracts.isTerminal(run.status())) {
                throw new ApiException(409, "already_terminal", "run is already terminal: " + run.status());
            }
            if (!"running".equals(run.status())) {
                throw illegalTransition(run, outcome);
            }
            for (Map<String, Object> attempt : attempts) {
                int attemptNo = ((Number) attempt.get("attempt_no")).intValue();
                @SuppressWarnings("unchecked")
                Map<String, Object> receipt = (Map<String, Object>) attempt.get("receipt");
                SideEffectService.ack(connection, runId, attemptNo, receipt);
            }
            boolean unacked = SideEffectService.hasIssued(connection, runId);
            String finalStatus = unacked ? "outcome_unknown" : outcome;
            transition(connection, run, finalStatus);
            BudgetService.charge(connection, run, charge, key);
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("requested_outcome", outcome);
            payload.put("outcome", finalStatus);
            payload.put("charge_micro_usd", charge);
            payload.put("attempt_count", attempts.size());
            payload.put("unacked", unacked);
            AuditChain.append(connection, runId, "finished", payload);
            ApprovalTrust.recordOutcome(connection, run, finalStatus,
                    ApprovalTrust.configuredSuccesses());
            Run updated = requireRun(connection, runId);
            Map<String, Object> response = new LinkedHashMap<>();
            response.put("run_id", runId);
            response.put("status", finalStatus);
            response.put("spent_micro_usd", updated.spentMicroUsd());
            response.put("audit_head", updated.auditHead());
            if (unacked) {
                response.put("reason", "unacked_attempts");
            }
            IdempotencyStore.put(connection, scope, key, response);
            return response;
        });
    }

    public Map<String, Object> cancel(String runId, Map<String, Object> body) {
        String key = requireText(body, "idempotency_key");
        return db.tx(connection -> {
            String scope = "cancel:" + runId;
            Optional<Map<String, Object>> stored = IdempotencyStore.get(connection, scope, key);
            if (stored.isPresent()) {
                return stored.get();
            }
            Run run = requireRun(connection, runId);
            if ("running".equals(run.status()) && SideEffectService.hasIssued(connection, runId)) {
                // 已经发出的工具可能产生副作用，不能伪装成干净取消。
                transition(connection, run, "outcome_unknown");
                // The reserved amount is not a known charge. Release it so a
                // terminal run cannot keep budget frozen forever; the ledger
                // still records that the cost is unknown.
                long released = BudgetService.release(connection, run, key);
                Map<String, Object> payload = new LinkedHashMap<>();
                payload.put("reason", "unacked_attempts");
                payload.put("from_status", "running");
                payload.put("requested_status", "cancelled");
                payload.put("released_micro_usd", released);
                AuditChain.append(connection, runId, "outcome_unknown", payload);
                ApprovalTrust.recordFailure(connection, run, "run_outcome_unknown",
                        ApprovalTrust.configuredSuccesses());
                Map<String, Object> response = new LinkedHashMap<>();
                response.put("run_id", runId);
                response.put("status", "outcome_unknown");
                response.put("reason", "unacked_attempts");
                response.put("released_micro_usd", released);
                IdempotencyStore.put(connection, scope, key, response);
                return response;
            }
            if (!List.of("waiting_approval", "running", "outcome_unknown").contains(run.status())) {
                throw illegalTransition(run, "cancelled");
            }
            transition(connection, run, "cancelled");
            long released = BudgetService.release(connection, run, key);
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("reason", Json.text(body, "reason", "manual_cancel"));
            payload.put("from_status", run.status());
            payload.put("released_micro_usd", released);
            AuditChain.append(connection, runId, "cancelled", payload);
            ApprovalTrust.recordFailure(connection, run, "run_cancelled",
                    ApprovalTrust.configuredSuccesses());
            Map<String, Object> response = new LinkedHashMap<>();
            response.put("run_id", runId);
            response.put("status", "cancelled");
            response.put("released_micro_usd", released);
            IdempotencyStore.put(connection, scope, key, response);
            return response;
        });
    }

    public Map<String, Object> audit(String runId) {
        return db.tx(connection -> {
            requireRun(connection, runId);
            Map<String, Object> result = new LinkedHashMap<>(AuditChain.verify(connection, runId));
            result.put("items", AuditChain.list(connection, runId));
            return result;
        });
    }

    private Map<String, Object> createResponse(Run run, boolean created) {
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("run_id", run.runId());
        response.put("status", run.status());
        response.put("created", created);
        response.put("idempotency_key", run.idempotencyKey());
        return response;
    }

    private void transition(Connection connection, Run run, String to) {
        Map<String, Object> decision = contracts.transitionDecision(run.status(), to);
        if (!Boolean.TRUE.equals(decision.get("allowed"))) {
            throw new ApiException(409, "illegal_transition",
                    "illegal transition " + run.status() + " -> " + to, decision);
        }
        RunRepository.updateStatus(connection, run.runId(), to, Time.now());
    }

    private ApiException illegalTransition(Run run, String to) {
        Map<String, Object> detail = contracts.transitionDecision(run.status(), to);
        return new ApiException(409, "illegal_transition",
                "illegal transition " + run.status() + " -> " + to, detail);
    }

    private Run requireRun(Connection connection, String runId) {
        return RunRepository.findById(connection, runId)
                .orElseThrow(() -> new ApiException(404, "run_not_found", "run not found: " + runId));
    }

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> parseAttempts(Map<String, Object> body) {
        List<Map<String, Object>> attempts = new ArrayList<>();
        for (Object item : Json.requireList(body, "attempts")) {
            if (!(item instanceof Map<?, ?> map)) {
                throw new ApiException(400, "invalid_attempts", "attempts items must be objects");
            }
            Map<String, Object> attempt = Json.asObject(map);
            int attemptNo = Json.requireInt(attempt, "attempt_no");
            if (attemptNo <= 0) {
                throw new ApiException(400, "invalid_attempts", "attempt_no must be >= 1");
            }
            Object receiptValue = attempt.get("receipt");
            if (!(receiptValue instanceof Map<?, ?> receiptMap)) {
                throw new ApiException(400, "invalid_attempts", "receipt must be an object");
            }
            Map<String, Object> normalized = new LinkedHashMap<>();
            normalized.put("attempt_no", attemptNo);
            normalized.put("receipt", Json.asObject(receiptMap));
            if (attempt.get("tool") instanceof String tool) {
                normalized.put("tool", tool);
            }
            attempts.add(normalized);
        }
        return attempts;
    }

    private static String requireText(Map<String, Object> body, String key) {
        Object value = body.get(key);
        if (!(value instanceof String text) || text.isBlank()) {
            throw new ApiException(400, "missing_field", "missing or blank field: " + key);
        }
        return text;
    }
}
