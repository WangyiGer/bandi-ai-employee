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
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class HttpApiAuthTest {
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
        api = new HttpApi(0, runs, tools, approvals, contracts, "test-token");
        api.start();
        base = "http://127.0.0.1:" + api.port();
        client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(3)).build();
    }

    @AfterEach
    void tearDown() {
        api.stop();
        db.close();
    }

    private HttpResponse<String> request(String method, String path,
                                         Map<String, Object> body, String token) throws Exception {
        HttpRequest.Builder builder = HttpRequest.newBuilder(URI.create(base + path));
        if (token != null) {
            builder.header("Authorization", "Bearer " + token);
        }
        if ("POST".equals(method)) {
            builder.header("Content-Type", "application/json")
                    .POST(HttpRequest.BodyPublishers.ofString(
                            Json.canonical(body), StandardCharsets.UTF_8));
        } else {
            builder.GET();
        }
        return client.send(builder.build(), HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
    }

    @Test
    void healthStaysPublicWhenTokenConfigured() throws Exception {
        assertEquals(200, request("GET", "/health", null, null).statusCode());
    }

    @Test
    void protectedEndpointRejectsMissingOrWrongToken() throws Exception {
        HttpResponse<String> missing = request("POST", "/runs",
                TestSupport.createBody("auth-missing-0001"), null);
        assertEquals(401, missing.statusCode());
        assertTrue(missing.headers().firstValue("WWW-Authenticate").orElse("").contains("Bearer"));

        HttpResponse<String> wrong = request("POST", "/runs",
                TestSupport.createBody("auth-wrong-0001"), "wrong-token");
        assertEquals(401, wrong.statusCode());
    }

    @Test
    void protectedEndpointAcceptsBearerToken() throws Exception {
        HttpResponse<String> response = request("POST", "/runs",
                TestSupport.createBody("auth-ok-0001"), "test-token");
        assertEquals(201, response.statusCode());
        assertTrue(Json.asObject(Json.parse(response.body())).containsKey("run_id"));
    }
}
