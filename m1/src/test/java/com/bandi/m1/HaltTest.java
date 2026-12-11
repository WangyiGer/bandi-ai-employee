package com.bandi.m1;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.contract.Json;
import com.bandi.m1.control.HaltService;
import com.bandi.m1.http.ApiException;
import com.bandi.m1.policy.ToolPolicy;
import com.bandi.m1.run.RunService;
import com.bandi.m1.store.Db;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

/** 全局停止权：只冻结"新工作"，存量必须还能平账。 */
class HaltTest {
    @TempDir
    Path temp;
    private Contracts contracts;
    private Db db;
    private HaltService halt;
    private RunService runs;
    private ToolPolicy tools;

    @BeforeEach
    void setUp() {
        contracts = TestSupport.contracts();
        db = TestSupport.db(temp);
        halt = new HaltService(db);
        runs = new RunService(db, contracts, halt);
        ApprovalService approvals = new ApprovalService(db, contracts);
        tools = new ToolPolicy(db, contracts, approvals, halt);
    }

    @AfterEach
    void tearDown() {
        db.close();
    }

    private String created(String suffix) {
        return String.valueOf(runs.create(TestSupport.createBody("create-halt-" + suffix)).get("run_id"));
    }

    private void start(String runId, String suffix) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("idempotency_key", "start-halt-" + suffix);
        body.put("reserve_micro_usd", 200000);
        runs.start(runId, body);
    }

    private Map<String, Object> control(String operator, String reason) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("operator", operator);
        if (reason != null) {
            body.put("reason", reason);
        }
        return body;
    }

    @Test
    void haltBlocksNewWorkButExistingRunsCanStillDrain() {
        String running = created("0001");
        start(running, "0001");
        String pending = created("0002");

        halt.halt(control("ou_owner_01", "drill"));

        ApiException blocked = assertThrows(ApiException.class, () -> created("0003"));
        assertEquals(409, blocked.status());
        assertEquals("halted", blocked.code());

        ApiException blockedStart = assertThrows(ApiException.class, () -> start(pending, "0002"));
        assertEquals(409, blockedStart.status());
        assertEquals("halted", blockedStart.code());

        // 幂等重放不属于"新工作"，停机不应把已完成响应变成错误
        Map<String, Object> replay = runs.start(running, Map.of(
                "idempotency_key", "start-halt-0001", "reserve_micro_usd", 200000));
        assertEquals("running", replay.get("status"));

        Map<String, Object> cancelled = runs.cancel(running, Map.of(
                "idempotency_key", "cancel-halt-0001", "reason", "shutdown"));
        assertEquals("cancelled", cancelled.get("status"));
    }

    @Test
    void toolCallsAreRefusedWhileHalted() {
        String runId = created("0010");
        start(runId, "0010");
        halt.halt(control("ou_owner_01", null));

        Map<String, Object> call = new LinkedHashMap<>();
        call.put("tool", "fs.read");
        call.put("args", Map.of("path", "README.md"));
        ApiException blocked = assertThrows(ApiException.class, () -> tools.request(runId, call));
        assertEquals(409, blocked.status());
        assertEquals("halted", blocked.code());
    }

    @Test
    void haltIsIdempotentAndKeepsTheFirstOperator() {
        Map<String, Object> first = halt.halt(control("ou_owner_01", "drill"));
        assertEquals(true, first.get("changed"));

        Map<String, Object> second = halt.halt(control("ou_other", "second drill"));
        assertEquals(false, second.get("changed"));
        Map<String, Object> state = Json.asObject(second.get("state"));
        assertEquals(true, state.get("halted"));
        assertEquals("ou_owner_01", state.get("operator"));
        assertEquals("drill", state.get("reason"));
        assertEquals(1, ((Number) state.get("events")).intValue());
    }

    @Test
    void resumeRestoresAdmission() {
        halt.halt(control("ou_owner_01", "drill"));
        Map<String, Object> resumed = halt.resume(control("ou_owner_01", null));
        assertEquals(true, resumed.get("changed"));
        assertEquals(false, Json.asObject(resumed.get("state")).get("halted"));

        Map<String, Object> created = runs.create(TestSupport.createBody("create-halt-0020"));
        assertEquals(true, created.get("created"));
    }

    @Test
    void haltedStateSurvivesRestart() {
        halt.halt(control("ou_owner_01", "drill"));
        db.close();

        Db reopened = new Db(temp.resolve("m1.db"));
        try {
            Map<String, Object> state = new HaltService(reopened).status();
            assertEquals(true, state.get("halted"));
            assertEquals("ou_owner_01", state.get("operator"));
        } finally {
            reopened.close();
        }
    }
}
