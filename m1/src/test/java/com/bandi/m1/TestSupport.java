package com.bandi.m1;

import com.bandi.m1.contract.Contracts;
import com.bandi.m1.store.Db;

import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.Map;

public final class TestSupport {
    private TestSupport() {
    }

    public static Path contractRoot() {
        String configured = System.getProperty("bandi.contracts");
        if (configured != null && !configured.isBlank()) {
            return Path.of(configured);
        }
        return Path.of("..", "vendor", "m1-contract");
    }

    public static Contracts contracts() {
        return Contracts.load(contractRoot());
    }

    public static Db db(Path tempDir) {
        return new Db(tempDir.resolve("m1.db"));
    }

    public static Map<String, Object> createBody(String key) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("idempotency_key", key);
        body.put("dispatch_id", "dsp-20261205-0001");
        body.put("assignee", "coder-01");
        body.put("capability_tier", 2);
        body.put("budget_micro_usd", 500000);
        body.put("contract_version", "v0.5.1");
        body.put("source", "verify");
        return body;
    }
}
