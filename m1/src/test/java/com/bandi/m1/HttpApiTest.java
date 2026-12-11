package com.bandi.m1;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.contract.Json;
import com.bandi.m1.http.HttpApi;
import com.bandi.m1.policy.ToolPolicy;
import com.bandi.m1.run.RunService;
import com.bandi.m1.store.Db;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class HttpApiTest {
    @TempDir
    Path temp;
    private Db db;
    private HttpApi api;
    private HttpClient client;
    private String base;

    @BeforeEach
    void setUp() throws Exception {
        Contracts contracts = TestSupport.contracts();
        db = TestSupport.db(temp);
        RunService runs = new RunService(db, contracts);
        ApprovalService approvals = new ApprovalService(db, contracts);
        ToolPolicy tools = new ToolPolicy(db, contracts, approvals);
        api = new HttpApi(0, runs, tools, approvals, contracts);
        api.start();
        base = "http://127.0.0.1:" + api.port();
        client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(3)).build();
    }

    @AfterEach
    void tearDown() {
        api.stop();
        db.close();
    }

    private HttpResponse<String> get(String path) throws Exception {
        return client.send(HttpRequest.newBuilder(URI.create(base + path)).GET().build(),
                HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
    }

    private HttpResponse<String> post(String path, Map<String, Object> body) throws Exception {
        String json = Json.canonical(body);
        return client.send(HttpRequest.newBuilder(URI.create(base + path))
                        .header("Content-Type", "application/json")
                        .POST(HttpRequest.BodyPublishers.ofString(json, StandardCharsets.UTF_8))
                        .build(),
                HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
    }

    private Map<String, Object> body(HttpResponse<String> response) {
        return Json.asObject(Json.parse(response.body()));
    }

    @Test
    void healthReturnsOk() throws Exception {
        HttpResponse<String> response = get("/health");
        assertEquals(200, response.statusCode());
        assertEquals("ok", body(response).get("status"));
        assertEquals("v0.5.1", body(response).get("contract_version"));
    }

    @Test
    void createReturns201Then200OnIdempotentHit() throws Exception {
        HttpResponse<String> first = post("/runs", TestSupport.createBody("http-create-0001"));
        assertEquals(201, first.statusCode());
        assertEquals(true, body(first).get("created"));
        HttpResponse<String> second = post("/runs", TestSupport.createBody("http-create-0001"));
        assertEquals(200, second.statusCode());
        assertEquals(false, body(second).get("created"));
        assertEquals(body(first).get("run_id"), body(second).get("run_id"));
    }

    @Test
    void getRunReturnsView() throws Exception {
        String runId = String.valueOf(body(post("/runs", TestSupport.createBody("http-get-0001"))).get("run_id"));
        HttpResponse<String> response = get("/runs/" + runId);
        assertEquals(200, response.statusCode());
        Map<String, Object> view = body(response);
        assertEquals(runId, view.get("run_id"));
        assertEquals("created", view.get("status"));
        assertTrue(view.containsKey("budget"));
    }

    @Test
    void listEndpointIsDeliberatelyNotWired() throws Exception {
        HttpResponse<String> response = get("/runs");
        assertEquals(404, response.statusCode());
        assertEquals("not_wired", body(response).get("error"));
    }

    @Test
    void missingIdempotencyKeyReturns400() throws Exception {
        Map<String, Object> request = TestSupport.createBody("http-missing-0001");
        request.remove("idempotency_key");
        HttpResponse<String> response = post("/runs", request);
        assertEquals(400, response.statusCode());
        assertEquals("missing_field", body(response).get("error"));
    }

    @Test
    void fullLifecycleOverHttp() throws Exception {
        String runId = String.valueOf(body(post("/runs", TestSupport.createBody("http-life-0001"))).get("run_id"));
        Map<String, Object> start = new LinkedHashMap<>();
        start.put("idempotency_key", "http-start-life-0001");
        start.put("reserve_micro_usd", 200000);
        assertEquals(200, post("/runs/" + runId + "/start", start).statusCode());

        Map<String, Object> finish = new LinkedHashMap<>();
        finish.put("idempotency_key", "http-finish-life-0001");
        finish.put("outcome", "succeeded");
        finish.put("charge_micro_usd", 1000);
        finish.put("attempts", List.of());
        HttpResponse<String> done = post("/runs/" + runId + "/finish", finish);
        assertEquals(200, done.statusCode());
        assertEquals("succeeded", body(done).get("status"));
    }

    @Test
    void cancelRunningRunOverHttp() throws Exception {
        String runId = String.valueOf(body(post("/runs", TestSupport.createBody("http-cancel-run-0001"))).get("run_id"));
        Map<String, Object> start = new LinkedHashMap<>();
        start.put("idempotency_key", "http-start-cancel-run-0001");
        start.put("reserve_micro_usd", 100000);
        assertEquals(200, post("/runs/" + runId + "/start", start).statusCode());

        Map<String, Object> cancel = new LinkedHashMap<>();
        cancel.put("idempotency_key", "http-cancel-running-0001");
        HttpResponse<String> response = post("/runs/" + runId + "/cancel", cancel);
        assertEquals(200, response.statusCode());
        assertEquals("cancelled", body(response).get("status"));
        assertEquals(100000L, ((Number) body(response).get("released_micro_usd")).longValue());
    }

    @Test
    void dangerousToolReturns202AndApprovalCardData() throws Exception {
        String runId = String.valueOf(body(post("/runs", TestSupport.createBody("http-approval-0001"))).get("run_id"));
        Map<String, Object> start = new LinkedHashMap<>();
        start.put("idempotency_key", "http-start-approval-0001");
        post("/runs/" + runId + "/start", start);

        Map<String, Object> call = new LinkedHashMap<>();
        call.put("tool", "fs.delete");
        call.put("args", Map.of("path", "old.log"));
        HttpResponse<String> response = post("/runs/" + runId + "/tool-calls", call);
        assertEquals(202, response.statusCode());
        assertEquals("approval_required", body(response).get("decision"));
        assertTrue(body(response).containsKey("approval_id"));
    }

    @Test
    void auditEndpointReturnsChainOk() throws Exception {
        String runId = String.valueOf(body(post("/runs", TestSupport.createBody("http-audit-0001"))).get("run_id"));
        HttpResponse<String> response = get("/runs/" + runId + "/audit");
        assertEquals(200, response.statusCode());
        assertEquals(true, body(response).get("ok"));
    }

    @Test
    void adminHaltBlocksNewRunsAndResumeRestoresThem() throws Exception {
        HttpResponse<String> halted = post("/admin/halt",
                Map.of("operator", "ou_owner_01", "reason", "drill"));
        assertEquals(200, halted.statusCode());
        Map<String, Object> haltedState = Json.asObject(body(halted).get("state"));
        assertEquals(true, haltedState.get("halted"));
        assertEquals("ou_owner_01", haltedState.get("operator"));
        assertEquals(true, body(get("/health")).get("halted"));

        HttpResponse<String> rejected = post("/runs", TestSupport.createBody("http-halt-0001"));
        assertEquals(409, rejected.statusCode());
        assertEquals("halted", body(rejected).get("error"));

        HttpResponse<String> resumed = post("/admin/resume", Map.of("operator", "ou_owner_01"));
        assertEquals(200, resumed.statusCode());
        assertEquals(false, Json.asObject(body(resumed).get("state")).get("halted"));
        assertEquals(201, post("/runs", TestSupport.createBody("http-halt-0002")).statusCode());
    }
}
