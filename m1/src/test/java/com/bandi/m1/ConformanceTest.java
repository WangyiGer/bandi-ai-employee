package com.bandi.m1;

import com.bandi.m1.contract.Conformance;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.contract.Json;
import com.bandi.m1.contract.JsonCanon;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.MethodSource;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.stream.Stream;

import static org.junit.jupiter.api.Assertions.assertEquals;

/** 双端 golden：Java 读同一份 fixtures，输出 JCS 字节，与 expected_sha256 逐字节对拍。 */
class ConformanceTest {
    private static final Contracts CONTRACTS = TestSupport.contracts();

    static Stream<Path> fixtures() throws IOException {
        Path dir = TestSupport.contractRoot().resolve("fixtures");
        try (Stream<Path> stream = Files.list(dir)) {
            return stream.filter(path -> path.toString().endsWith(".json"))
                    .sorted()
                    .toList()
                    .stream();
        }
    }

    @ParameterizedTest(name = "{0}")
    @MethodSource("fixtures")
    void matchesGoldenBytes(Path fixturePath) throws IOException {
        Map<String, Object> fixture = Json.asObject(
                Json.parse(Files.readString(fixturePath, StandardCharsets.UTF_8)));
        Map<String, Object> input = Json.asObject(fixture.get("input"));
        Map<String, Object> expected = Json.asObject(fixture.get("expected"));
        Map<String, Object> actual = compute(String.valueOf(fixture.get("op")), input);
        assertEquals(JsonCanon.canonical(expected), JsonCanon.canonical(actual));
        assertEquals(fixture.get("expected_sha256"), JsonCanon.sha256Hex(actual));
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> compute(String op, Map<String, Object> input) {
        return switch (op) {
            case "idempotency_key" -> Map.of("idempotency_key",
                    Conformance.idempotencyKey(Json.asObject(input.get("dispatch"))));
            case "canonical_echo" -> input;
            case "transition" -> CONTRACTS.transitionDecision(
                    String.valueOf(input.get("from")), String.valueOf(input.get("to")));
            case "budget_reserve" -> Conformance.budgetReserve(
                    number(input, "limit"), number(input, "spent"),
                    number(input, "reserved"), number(input, "request"));
            case "budget_charge" -> Conformance.budgetCharge(
                    number(input, "limit"), number(input, "spent"),
                    number(input, "reserved"), number(input, "charge"));
            case "pep" -> CONTRACTS.pepDecision(
                    (int) number(input, "capability_tier"), String.valueOf(input.get("tool")));
            case "finish_plan" -> {
                List<Map<String, Object>> attempts = new ArrayList<>();
                for (Object item : (List<Object>) input.get("attempts")) {
                    attempts.add(Json.asObject(item));
                }
                yield Conformance.finishPlan(attempts, String.valueOf(input.get("requested_outcome")));
            }
            case "audit_digest" -> {
                Map<String, Object> result = new LinkedHashMap<>();
                result.put("digest", Conformance.auditDigest(
                        String.valueOf(input.get("run_id")),
                        (int) number(input, "seq_no"),
                        String.valueOf(input.get("event_type")),
                        Json.asObject(input.get("payload")),
                        String.valueOf(input.get("prev_digest"))));
                yield result;
            }
            default -> throw new IllegalArgumentException("unknown op: " + op);
        };
    }

    private static long number(Map<String, Object> input, String key) {
        return ((Number) input.get(key)).longValue();
    }
}
