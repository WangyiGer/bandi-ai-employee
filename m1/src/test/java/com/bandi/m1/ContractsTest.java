package com.bandi.m1;

import com.bandi.m1.contract.Contracts;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ContractsTest {
    private static Contracts contracts;

    @BeforeAll
    static void load() {
        contracts = TestSupport.contracts();
    }

    @Test
    void versionIsFrozen() {
        assertEquals("v0.5.1", contracts.version());
        assertEquals("created", contracts.initialState());
    }

    @Test
    void hasNineStatesAndFiveTerminalStates() {
        assertEquals(9, contracts.states().size());
        assertEquals(5, contracts.terminal().size());
        assertTrue(contracts.terminal().contains("outcome_unknown"));
        assertTrue(contracts.terminal().contains("degraded"));
    }

    @Test
    void hasTwelveLegalTransitionsAndOneForbidden() {
        assertEquals(12, contracts.transitions().size());
        assertEquals(1, contracts.forbidden().size());
    }

    @Test
    void allowsRunningToCancelledForOperatorStop() {
        assertTrue(contracts.isLegal("running", "cancelled"));
    }

    @Test
    void allowsCreatedToRunning() {
        assertTrue(contracts.isLegal("created", "running"));
    }

    @Test
    void forbidsOutcomeUnknownBackToRunning() {
        Map<String, Object> decision = contracts.transitionDecision("outcome_unknown", "running");
        assertEquals(false, decision.get("allowed"));
        assertEquals("forbidden", decision.get("reason"));
    }

    @Test
    void rejectsIllegalTransitionFromSucceeded() {
        Map<String, Object> decision = contracts.transitionDecision("succeeded", "running");
        assertEquals(false, decision.get("allowed"));
        assertEquals("illegal", decision.get("reason"));
    }

    @Test
    void unknownStateIsRejected() {
        assertEquals("unknown_state", contracts.transitionDecision("nope", "running").get("reason"));
    }

    @Test
    void allowedToolsExcludeDangerousTools() {
        List<String> tier2 = contracts.allowedTools(2);
        assertTrue(tier2.contains("fs.read"));
        assertTrue(tier2.contains("fs.write"));
        assertTrue(tier2.contains("shell.test"));
        assertFalse(tier2.contains("fs.delete"));
        assertFalse(tier2.contains("shell.exec"));
    }

    @Test
    void pepDecidesAllowApprovalAndDeny() {
        assertEquals("allowed", contracts.pepDecision(2, "fs.write").get("decision"));
        assertEquals("approval_required", contracts.pepDecision(2, "fs.delete").get("decision"));
        Map<String, Object> denied = contracts.pepDecision(0, "shell.exec");
        assertEquals("denied", denied.get("decision"));
        assertEquals("capability_tier", denied.get("reason"));
    }

    @Test
    void unknownToolIsDenied() {
        Map<String, Object> decision = contracts.pepDecision(3, "nope");
        assertEquals("denied", decision.get("decision"));
        assertEquals("unknown_tool", decision.get("reason"));
    }

    @Test
    void toolRegistryHasTenTools() {
        assertEquals(10, contracts.tools().size());
        assertEquals(2, contracts.tool("fs.delete").get("min_tier"));
    }
}
