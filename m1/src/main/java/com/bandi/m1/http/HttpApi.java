package com.bandi.m1.http;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.contract.Json;
import com.bandi.m1.contract.JsonCanon;
import com.bandi.m1.control.HaltService;
import com.bandi.m1.policy.ToolPolicy;
import com.bandi.m1.run.RunService;
import com.bandi.m1.util.Time;
import com.sun.net.httpserver.Headers;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** M1 HTTP 入口：JDK HttpServer + Jackson，不引 Spring；默认只绑 127.0.0.1。 */
public final class HttpApi {
    private static final int MAX_BODY = 1_048_576;

    private final int requestedPort;
    private final RunService runs;
    private final ToolPolicy toolPolicy;
    private final ApprovalService approvals;
    private final Contracts contracts;
    private final HaltService halt;
    private final String bearerToken;
    private HttpServer server;
    private final ExecutorService executor = Executors.newFixedThreadPool(8);

    public HttpApi(int port, RunService runs, ToolPolicy toolPolicy,
                   ApprovalService approvals, Contracts contracts) {
        this(port, runs, toolPolicy, approvals, contracts, "");
    }

    public HttpApi(int port, RunService runs, ToolPolicy toolPolicy,
                   ApprovalService approvals, Contracts contracts, String bearerToken) {
        this.requestedPort = port;
        this.runs = runs;
        this.toolPolicy = toolPolicy;
        this.approvals = approvals;
        this.contracts = contracts;
        this.halt = runs.halt();
        this.bearerToken = bearerToken == null ? "" : bearerToken.trim();
    }

    public void start() throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", requestedPort), 0);
        server.createContext("/", this::handle);
        server.setExecutor(executor);
        server.start();
    }

    public int port() {
        return server.getAddress().getPort();
    }

    public void stop() {
        if (server != null) {
            server.stop(0);
        }
        executor.shutdownNow();
    }

    private void handle(HttpExchange exchange) throws IOException {
        try {
            String method = exchange.getRequestMethod();
            String path = exchange.getRequestURI().getPath();
            if (!authorized(exchange, method, path)) {
                Map<String, Object> error = new LinkedHashMap<>();
                error.put("error", "unauthorized");
                error.put("message", "missing or invalid bearer token");
                exchange.getResponseHeaders().set("WWW-Authenticate", "Bearer");
                send(exchange, 401, error);
                return;
            }
            Map<String, Object> body = readBody(exchange);
            approvals.sweepExpired();
            Route route = route(method, path, body);
            send(exchange, route.status, route.body);
        } catch (ApiException exc) {
            Map<String, Object> error = new LinkedHashMap<>();
            error.put("error", exc.code());
            error.put("message", exc.getMessage());
            if (exc.detail() != null) {
                error.put("detail", exc.detail());
            }
            send(exchange, exc.status(), error);
        } catch (IllegalArgumentException exc) {
            Map<String, Object> error = new LinkedHashMap<>();
            error.put("error", "invalid_request");
            error.put("message", exc.getMessage());
            send(exchange, 400, error);
        } catch (Exception exc) {
            Map<String, Object> error = new LinkedHashMap<>();
            error.put("error", "internal_error");
            error.put("message", exc.getClass().getSimpleName() + ": " + exc.getMessage());
            send(exchange, 500, error);
        } finally {
            exchange.close();
        }
    }

    private Route route(String method, String path, Map<String, Object> body) {
        String[] parts = path.split("/");
        if ("GET".equals(method) && "/health".equals(path)) {
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("status", "ok");
            payload.put("contract_version", contracts.version());
            payload.put("time", Time.now());
            payload.put("halted", halt.status().get("halted"));
            payload.put("budget_caps", runs.spendCaps().view());
            return new Route(200, payload);
        }
        if ("GET".equals(method) && "/".equals(path)) {
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("service", "bandi-m1");
            payload.put("contract_version", contracts.version());
            payload.put("docs", List.of("POST /runs", "GET /runs/{id}", "POST /runs/{id}/start",
                    "POST /runs/{id}/resume", "POST /runs/{id}/finish", "POST /runs/{id}/tool-calls",
                    "POST /admin/halt", "POST /admin/resume", "GET /admin/halt"));
            return new Route(200, payload);
        }
        if (parts.length == 3 && "admin".equals(parts[1])) {
            if ("halt".equals(parts[2]) && "POST".equals(method)) {
                return new Route(200, halt.halt(body));
            }
            if ("halt".equals(parts[2]) && "GET".equals(method)) {
                return new Route(200, halt.status());
            }
            if ("resume".equals(parts[2]) && "POST".equals(method)) {
                return new Route(200, halt.resume(body));
            }
        }
        if (parts.length >= 2 && "runs".equals(parts[1])) {
            if (parts.length == 2 && "POST".equals(method)) {
                Map<String, Object> response = runs.create(body);
                boolean created = Boolean.TRUE.equals(response.get("created"));
                return new Route(created ? 201 : 200, response);
            }
            if (parts.length == 2 && "GET".equals(method)) {
                Map<String, Object> error = new LinkedHashMap<>();
                error.put("error", "not_wired");
                error.put("message", "GET /runs list endpoint is not part of v0.5.0; use fallback");
                return new Route(404, error);
            }
            if (parts.length >= 3) {
                String runId = parts[2];
                if (parts.length == 3 && "GET".equals(method)) {
                    return new Route(200, runs.get(runId));
                }
                if (parts.length == 3 && "POST".equals(method)) {
                    throw new ApiException(404, "not_found", "unknown endpoint");
                }
                if (parts.length == 4) {
                    String action = parts[3];
                    if ("start".equals(action) && "POST".equals(method)) {
                        return new Route(200, runs.start(runId, body));
                    }
                    if ("resume".equals(action) && "POST".equals(method)) {
                        return new Route(200, runs.resume(runId, body));
                    }
                    if ("finish".equals(action) && "POST".equals(method)) {
                        return new Route(200, runs.finish(runId, body));
                    }
                    if ("cancel".equals(action) && "POST".equals(method)) {
                        return new Route(200, runs.cancel(runId, body));
                    }
                    if ("audit".equals(action) && "GET".equals(method)) {
                        return new Route(200, runs.audit(runId));
                    }
                    if ("tool-calls".equals(action) && "POST".equals(method)) {
                        Map<String, Object> response = toolPolicy.request(runId, body);
                        int status = "approval_required".equals(response.get("decision")) ? 202 : 200;
                        return new Route(status, response);
                    }
                }
                if (parts.length == 6 && "tool-calls".equals(parts[3]) && "ack".equals(parts[5])
                        && "POST".equals(method)) {
                    int attemptNo = Integer.parseInt(parts[4]);
                    return new Route(200, toolPolicy.ack(runId, attemptNo, body));
                }
            }
        }
        if (parts.length == 4 && "approvals".equals(parts[1]) && "resolve".equals(parts[3])
                && "POST".equals(method)) {
            return new Route(200, approvals.resolve(parts[2], body));
        }
        throw new ApiException(404, "not_found", "unknown endpoint: " + method + " " + path);
    }

    private boolean authorized(HttpExchange exchange, String method, String path) {
        if (bearerToken.isBlank()) {
            return true;
        }
        // Health remains public for probes; every other endpoint requires the token.
        if ("GET".equals(method) && "/health".equals(path)) {
            return true;
        }
        String header = exchange.getRequestHeaders().getFirst("Authorization");
        if (header == null) {
            return false;
        }
        int space = header.indexOf(' ');
        if (space <= 0 || !"Bearer".equalsIgnoreCase(header.substring(0, space))) {
            return false;
        }
        String supplied = header.substring(space + 1).trim();
        return MessageDigest.isEqual(
                bearerToken.getBytes(StandardCharsets.UTF_8),
                supplied.getBytes(StandardCharsets.UTF_8));
    }

    private Map<String, Object> readBody(HttpExchange exchange) throws IOException {
        String declared = exchange.getRequestHeaders().getFirst("Content-Length");
        if (declared != null) {
            try {
                long length = Long.parseLong(declared.trim());
                if (length < 0) {
                    throw new ApiException(400, "invalid_content_length", "negative Content-Length");
                }
                if (length > MAX_BODY) {
                    throw new ApiException(413, "body_too_large", "request body exceeds 1 MiB");
                }
            } catch (NumberFormatException exc) {
                throw new ApiException(400, "invalid_content_length", "invalid Content-Length");
            }
        }
        InputStream input = exchange.getRequestBody();
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buffer = new byte[8192];
        int read;
        while ((read = input.read(buffer)) != -1) {
            if (out.size() + read > MAX_BODY) {
                throw new ApiException(413, "body_too_large", "request body exceeds 1 MiB");
            }
            out.write(buffer, 0, read);
        }
        byte[] bytes = out.toByteArray();
        if (bytes.length == 0) {
            return new LinkedHashMap<>();
        }
        String text = new String(bytes, StandardCharsets.UTF_8);
        if (text.isBlank()) {
            return new LinkedHashMap<>();
        }
        return Json.asObject(Json.parse(text));
    }

    private void send(HttpExchange exchange, int status, Map<String, Object> payload) throws IOException {
        byte[] bytes = JsonCanon.canonicalBytes(payload);
        Headers headers = exchange.getResponseHeaders();
        headers.set("Content-Type", "application/json; charset=utf-8");
        headers.set("X-Content-Type-Options", "nosniff");
        exchange.sendResponseHeaders(status, bytes.length);
        try (OutputStream output = exchange.getResponseBody()) {
            output.write(bytes);
        }
    }

    private record Route(int status, Map<String, Object> body) {
    }
}
