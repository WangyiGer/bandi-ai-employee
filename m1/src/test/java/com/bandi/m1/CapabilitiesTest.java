package com.bandi.m1;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.audit.AuditChain;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.contract.Json;
import com.bandi.m1.http.ApiException;
import com.bandi.m1.policy.ToolPolicy;
import com.bandi.m1.run.RunService;
import com.bandi.m1.store.Db;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/** run 级能力声明：白名单、读写根、外发闸与拒绝留痕。 */
class CapabilitiesTest {
    @TempDir
    Path temp;
    private Contracts contracts;
    private Db db;
    private RunService runs;
    private ToolPolicy tools;
    private ApprovalService approvals;

    @BeforeEach
    void setUp() {
        contracts = TestSupport.contracts();
        db = TestSupport.db(temp);
        approvals = new ApprovalService(db, contracts);
        runs = new RunService(db, contracts);
        tools = new ToolPolicy(db, contracts, approvals);
    }

    @AfterEach
    void tearDown() {
        db.close();
    }

    private String startedRun(String suffix, Map<String, Object> capabilities) {
        Map<String, Object> body = TestSupport.createBody("create-caps-" + suffix);
        if (capabilities != null) {
            body.put("capabilities", capabilities);
        }
        String runId = String.valueOf(runs.create(body).get("run_id"));
        Map<String, Object> start = new LinkedHashMap<>();
        start.put("idempotency_key", "start-caps-" + suffix);
        start.put("reserve_micro_usd", 200000);
        runs.start(runId, start);
        return runId;
    }

    private Map<String, Object> call(String runId, String tool, Map<String, Object> args) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("tool", tool);
        body.put("args", args);
        return tools.request(runId, body);
    }

    private Map<String, Object> capabilities(List<String> declaredTools, Path workspace, boolean egress) {
        Map<String, Object> caps = new LinkedHashMap<>();
        caps.put("tools", declaredTools);
        caps.put("read_roots", List.of(workspace.toString()));
        caps.put("write_roots", List.of(workspace.toString()));
        caps.put("workspace", workspace.toString());
        caps.put("egress", egress);
        return caps;
    }

    @Test
    void declaredToolsAndRootsAreEnforced() throws Exception {
        Path workspace = temp.resolve("sandbox");
        Files.createDirectories(workspace);
        String runId = startedRun("0001", capabilities(
                List.of("fs.read", "fs.write", "fs.delete", "http.get"), workspace, false));

        assertEquals("allowed", call(runId, "fs.read", Map.of("path", "notes.txt")).get("decision"));
        assertEquals("allowed", call(runId, "fs.write",
                Map.of("path", "src/Main.java", "content", "x")).get("decision"));
        assertEquals("approval_required",
                call(runId, "fs.delete", Map.of("path", "src/Main.java")).get("decision"));

        ApiException toolDenied = assertThrows(ApiException.class,
                () -> call(runId, "fs.list", Map.of("path", ".")));
        assertEquals(403, toolDenied.status());
        assertEquals("capability_tool_denied", toolDenied.code());

        ApiException egressDenied = assertThrows(ApiException.class,
                () -> call(runId, "http.get", Map.of("url", "https://example.com")));
        assertEquals(403, egressDenied.status());
        assertEquals("capability_egress_denied", egressDenied.code());

        ApiException outside = assertThrows(ApiException.class,
                () -> call(runId, "fs.read", Map.of("path", temp.resolve("secret.txt").toString())));
        assertEquals(403, outside.status());
        assertEquals("capability_path_denied", outside.code());

        assertEquals(true, AuditChain.verify(db.connection(), runId).get("ok"));
        assertTrue(hasEvent(runId, "capability_denied"));
    }

    @Test
    void relativePathWithoutWorkspaceIsDenied() {
        String runId = startedRun("0002", capabilities(List.of("fs.read"), temp, false));
        Map<String, Object> caps = new LinkedHashMap<>();
        caps.put("tools", List.of("fs.read"));
        caps.put("read_roots", List.of(temp.toString()));
        String noWorkspaceRun = startedRun("0003", caps);

        assertEquals("allowed", call(runId, "fs.read", Map.of("path", "inside.txt")).get("decision"));
        ApiException unresolved = assertThrows(ApiException.class,
                () -> call(noWorkspaceRun, "fs.read", Map.of("path", "inside.txt")));
        assertEquals(403, unresolved.status());
        assertEquals("capability_path_unresolved", unresolved.code());
    }

    @Test
    void emptyCapabilitiesFailClosed() throws Exception {
        Path workspace = temp.resolve("sandbox");
        Files.createDirectories(workspace);
        String runId = startedRun("0004", Map.of("workspace", workspace.toString()));

        ApiException readDenied = assertThrows(ApiException.class,
                () -> call(runId, "fs.read", Map.of("path", "a.txt")));
        assertEquals("capability_path_denied", readDenied.code());

        ApiException egressDenied = assertThrows(ApiException.class,
                () -> call(runId, "http.get", Map.of("url", "https://example.com")));
        assertEquals("capability_egress_denied", egressDenied.code());
    }

    @Test
    void unknownToolIsRejectedAtCreate() {
        Map<String, Object> body = TestSupport.createBody("create-caps-0005");
        Map<String, Object> caps = new LinkedHashMap<>();
        caps.put("tools", List.of("fs.teleport"));
        body.put("capabilities", caps);
        ApiException error = assertThrows(ApiException.class, () -> runs.create(body));
        assertEquals(400, error.status());
        assertEquals("unknown_capability_tool", error.code());
    }

    @Test
    void capabilitiesAreVisibleOnRunViewAndAuditedOnCreate() {
        Path workspace = temp.resolve("sandbox");
        String runId = startedRun("0006", capabilities(List.of("fs.read"), workspace, false));
        Map<String, Object> run = runs.get(runId);
        Map<String, Object> view = Json.asObject(run.get("capabilities"));
        assertEquals(List.of("fs.read"), view.get("tools"));
        assertEquals(false, view.get("egress"));
        assertEquals(workspace.normalize().toString(), view.get("workspace"));

        Map<String, Object> created = payloadOf(runId, "created");
        Map<String, Object> audited = Json.asObject(created.get("capabilities"));
        assertEquals(workspace.normalize().toString(), audited.get("workspace"));
        assertEquals(false, audited.get("egress"));
    }

    @Test
    void runWithoutCapabilitiesKeepsLegacyBehavior() {
        String runId = startedRun("0007", null);
        assertEquals("allowed", call(runId, "fs.read", Map.of("path", "a.txt")).get("decision"));
        Map<String, Object> run = runs.get(runId);
        assertFalse(run.containsKey("capabilities"));
        assertEquals("unrestricted", payloadOf(runId, "created").get("capabilities"));
    }

    @Test
    void startAdvertisesOnlyDeclaredTools() throws Exception {
        Path workspace = temp.resolve("sandbox");
        Files.createDirectories(workspace);
        Map<String, Object> create = TestSupport.createBody("create-caps-0008");
        create.put("capabilities", capabilities(List.of("fs.read"), workspace, false));
        String runId = String.valueOf(runs.create(create).get("run_id"));
        Map<String, Object> start = new LinkedHashMap<>();
        start.put("idempotency_key", "start-caps-0008");
        start.put("reserve_micro_usd", 100000);
        Map<String, Object> response = runs.start(runId, start);
        assertEquals(List.of("fs.read"), response.get("allowed_tools"));
    }

    @Test
    void junctionEscapeIsDenied() throws Exception {
        Path sandbox = temp.resolve("sandbox-junction");
        Path outside = temp.resolve("outside-junction");
        Files.createDirectories(sandbox);
        Files.createDirectories(outside);
        Files.writeString(outside.resolve("secret.txt"), "secret");
        Path link = sandbox.resolve("escape");
        Assumptions.assumeTrue(createJunction(link, outside), "junction unavailable");
        try {
            String runId = startedRun("0009", capabilities(
                    List.of("fs.read", "fs.write"), sandbox, false));
            assertEquals("allowed", call(runId, "fs.read", Map.of("path", "notes.txt")).get("decision"));
            ApiException denied = assertThrows(ApiException.class,
                    () -> call(runId, "fs.read", Map.of("path", "escape/secret.txt")));
            assertEquals(403, denied.status());
            assertEquals("capability_path_denied", denied.code());
        } finally {
            try {
                Files.deleteIfExists(link);
            } catch (IOException ignored) {
                // TempDir cleanup will handle a junction that Windows still holds.
            }
        }
    }

    private boolean createJunction(Path link, Path target) throws Exception {
        if (!System.getProperty("os.name", "").toLowerCase().contains("win")) {
            return false;
        }
        String command = "mklink /J \"" + link + "\" \"" + target + "\"";
        Process process = new ProcessBuilder("cmd.exe", "/c", command)
                .redirectErrorStream(true)
                .start();
        if (!process.waitFor(10, TimeUnit.SECONDS)) {
            process.destroyForcibly();
            return false;
        }
        return process.exitValue() == 0;
    }

    private boolean hasEvent(String runId, String type) {
        for (Map<String, Object> event : AuditChain.list(db.connection(), runId)) {
            if (type.equals(event.get("event_type"))) {
                return true;
            }
        }
        return false;
    }

    private Map<String, Object> payloadOf(String runId, String type) {
        for (Map<String, Object> event : AuditChain.list(db.connection(), runId)) {
            if (type.equals(event.get("event_type"))) {
                return Json.asObject(event.get("payload"));
            }
        }
        throw new AssertionError("no " + type + " event for " + runId);
    }
}
