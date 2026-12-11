package com.bandi.m1;

import com.bandi.m1.budget.SpendCaps;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.http.ApiException;
import com.bandi.m1.run.RunService;
import com.bandi.m1.store.Db;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

/** 日 / 月 / agent 预算硬闸：创建即拒绝，不把账单留到事后。 */
class SpendCapsTest {
    @TempDir
    Path temp;
    private Contracts contracts;
    private Db db;

    @BeforeEach
    void setUp() {
        contracts = TestSupport.contracts();
        db = TestSupport.db(temp);
    }

    @AfterEach
    void tearDown() {
        db.close();
    }

    private RunService service(SpendCaps caps) {
        return new RunService(db, contracts, new com.bandi.m1.control.HaltService(db), caps);
    }

    private String create(RunService runs, String key, String assignee, long budget) {
        Map<String, Object> body = TestSupport.createBody(key);
        body.put("assignee", assignee);
        body.put("budget_micro_usd", budget);
        return String.valueOf(runs.create(body).get("run_id"));
    }

    private void charge(RunService runs, String key, String assignee, long budget, long charge) {
        String runId = create(runs, key, assignee, budget);
        Map<String, Object> start = new LinkedHashMap<>();
        start.put("idempotency_key", "start-" + key);
        start.put("reserve_micro_usd", charge);
        runs.start(runId, start);
        Map<String, Object> finish = new LinkedHashMap<>();
        finish.put("idempotency_key", "finish-" + key);
        finish.put("outcome", "succeeded");
        finish.put("charge_micro_usd", charge);
        finish.put("attempts", List.of());
        runs.finish(runId, finish);
    }

    private ApiException rejected(Runnable action) {
        ApiException exc = assertThrows(ApiException.class, action::run);
        assertEquals(409, exc.status());
        assertEquals("budget_cap_exceeded", exc.code());
        return exc;
    }

    @Test
    void dailyCapRejectsBeforeRunIsInserted() {
        RunService runs = service(new SpendCaps(150, 0, 0));
        charge(runs, "daily-charge-1", "coder-01", 100, 100);
        ApiException exc = rejected(() -> create(runs, "daily-create-2", "coder-01", 100));
        assertEquals("daily", ((Map<?, ?>) exc.detail()).get("scope"));
        assertEquals(100L, ((Map<?, ?>) exc.detail()).get("used_micro_usd"));
    }

    @Test
    void monthlyCapAppliesAcrossDays() {
        RunService runs = service(new SpendCaps(0, 150, 0));
        charge(runs, "month-charge-1", "coder-01", 100, 100);
        ApiException exc = rejected(() -> create(runs, "month-create-2", "coder-01", 100));
        assertEquals("monthly", ((Map<?, ?>) exc.detail()).get("scope"));
    }

    @Test
    void agentCapOnlyBlocksMatchingAssignee() {
        RunService runs = service(new SpendCaps(0, 0, 150));
        charge(runs, "agent-charge-1", "coder-01", 100, 100);
        rejected(() -> create(runs, "agent-create-2", "coder-01", 100));
        create(runs, "agent-create-3", "coder-02", 100);
    }

    @Test
    void activeRunRemainingBudgetCountsAgainstCap() {
        RunService runs = service(new SpendCaps(150, 0, 0));
        create(runs, "active-create-1", "coder-01", 100);
        ApiException exc = rejected(() -> create(runs, "active-create-2", "coder-01", 100));
        assertEquals(100L, ((Map<?, ?>) exc.detail()).get("used_micro_usd"));
    }

    @Test
    void zeroMeansUnlimited() {
        RunService runs = service(SpendCaps.unlimited());
        charge(runs, "free-charge-1", "coder-01", 100, 100);
        create(runs, "free-create-2", "coder-01", 100);
    }

    @Test
    void capsAreReadFromOptionsAndEnvFallback() {
        SpendCaps caps = SpendCaps.from(Map.of("daily-budget", "123",
                "monthly-budget", "456", "agent-daily-budget", "789"));
        assertEquals(123L, caps.view().get("daily_micro_usd"));
        assertEquals(456L, caps.view().get("monthly_micro_usd"));
        assertEquals(789L, caps.view().get("agent_daily_micro_usd"));
        assertThrows(IllegalArgumentException.class,
                () -> SpendCaps.from(Map.of("daily-budget", "-1")));
    }
}
