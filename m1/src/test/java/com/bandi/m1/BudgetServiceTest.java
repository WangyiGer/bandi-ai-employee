package com.bandi.m1;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.http.ApiException;
import com.bandi.m1.policy.ToolPolicy;
import com.bandi.m1.run.RunService;
import com.bandi.m1.store.Db;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

class BudgetServiceTest {
    @TempDir
    Path temp;
    private Contracts contracts;
    private Db db;
    private RunService runs;

    @BeforeEach
    void setUp() {
        contracts = TestSupport.contracts();
        db = TestSupport.db(temp);
        ApprovalService approvals = new ApprovalService(db, contracts);
        runs = new RunService(db, contracts);
        new ToolPolicy(db, contracts, approvals);
    }

    @AfterEach
    void tearDown() {
        db.close();
    }

    private String createAndStart(String reserveKey, long reserve) {
        String runId = String.valueOf(runs.create(TestSupport.createBody("create-" + reserveKey)).get("run_id"));
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("idempotency_key", "start-" + reserveKey);
        body.put("reserve_micro_usd", reserve);
        runs.start(runId, body);
        return runId;
    }

    private Map<String, Object> finish(String runId, String key, long charge) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("idempotency_key", key);
        body.put("outcome", "succeeded");
        body.put("charge_micro_usd", charge);
        body.put("attempts", List.of());
        return runs.finish(runId, body);
    }

    @Test
    void writesReserveChargeAndReleaseEntries() throws Exception {
        String runId = createAndStart("ledger-0001", 200000);
        finish(runId, "finish-ledger-0001", 132000);
        db.tx(connection -> {
            try (PreparedStatement statement = connection.prepareStatement(
                    "SELECT entry_type, amount_micro_usd, balance_micro_usd FROM budget_ledger " +
                            "WHERE run_id = ? ORDER BY id")) {
                statement.setString(1, runId);
                try (ResultSet rows = statement.executeQuery()) {
                    rows.next();
                    assertEquals("reserve", rows.getString("entry_type"));
                    assertEquals(200000L, rows.getLong("amount_micro_usd"));
                    assertEquals(300000L, rows.getLong("balance_micro_usd"));
                    rows.next();
                    assertEquals("charge", rows.getString("entry_type"));
                    assertEquals(132000L, rows.getLong("amount_micro_usd"));
                    assertEquals(368000L, rows.getLong("balance_micro_usd"));
                    rows.next();
                    assertEquals("release", rows.getString("entry_type"));
                    assertEquals(68000L, rows.getLong("amount_micro_usd"));
                    assertEquals(368000L, rows.getLong("balance_micro_usd"));
                }
                return null;
            }
        });
    }

    @Test
    void chargeBeyondReservedIsRejected() {
        String runId = createAndStart("overcharge-0001", 100000);
        ApiException error = assertThrows(ApiException.class,
                () -> finish(runId, "finish-overcharge-0001", 150000));
        assertEquals(409, error.status());
        assertEquals("budget_exceeded", error.code());
        assertEquals("running", runs.get(runId).get("status"));
    }

    @Test
    void zeroChargeIsAllowed() {
        String runId = createAndStart("zero-0001", 200000);
        Map<String, Object> result = finish(runId, "finish-zero-0001", 0);
        assertEquals("succeeded", result.get("status"));
        assertEquals(0L, result.get("spent_micro_usd"));
    }

    @Test
    void reserveZeroIsAllowedButLeavesBudgetUnheld() {
        String runId = createAndStart("reserve-zero-0001", 0);
        ApiException error = assertThrows(ApiException.class,
                () -> finish(runId, "finish-reserve-zero-0001", 1));
        assertEquals(409, error.status());
    }
}
