package com.bandi.m1;

import com.bandi.m1.approval.ApprovalService;
import com.bandi.m1.budget.SpendCaps;
import com.bandi.m1.contract.Contracts;
import com.bandi.m1.control.HaltService;
import com.bandi.m1.http.HttpApi;
import com.bandi.m1.policy.ToolPolicy;
import com.bandi.m1.run.RunService;
import com.bandi.m1.store.Db;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.CountDownLatch;

/** M1 控制面启动入口。 */
public final class Main {
    public static void main(String[] args) throws Exception {
        Map<String, String> options = parseArgs(args);
        int port = Integer.parseInt(options.getOrDefault("port",
                System.getenv().getOrDefault("BANDI_M1_PORT", "18080")));
        Path data = Path.of(options.getOrDefault("data",
                System.getenv().getOrDefault("BANDI_M1_DATA", "var/m1")));
        Path contractRoot = Path.of(options.getOrDefault("contracts",
                System.getenv().getOrDefault("BANDI_M1_CONTRACTS", defaultContractRoot())));
        String bearerToken = System.getenv().getOrDefault("BANDI_M1_TOKEN", "").trim();
        if (bearerToken.isBlank()) {
            throw new IllegalStateException(
                    "BANDI_M1_TOKEN is required; refusing to expose an unauthenticated control plane");
        }

        Contracts contracts = Contracts.load(contractRoot);
        Db db = new Db(data.resolve("m1.db"));
        HaltService halt = new HaltService(db);
        SpendCaps spendCaps = SpendCaps.from(options);
        RunService runs = new RunService(db, contracts, halt, spendCaps);
        ApprovalService approvals = new ApprovalService(db, contracts);
        ToolPolicy toolPolicy = new ToolPolicy(db, contracts, approvals, halt);
        HttpApi api = new HttpApi(port, runs, toolPolicy, approvals, contracts, bearerToken);
        api.start();
        System.out.println("M1 listening on http://127.0.0.1:" + api.port()
                + " data=" + data.toAbsolutePath() + " contract=" + contracts.version()
                + " auth=" + (bearerToken.isBlank() ? "off" : "on")
                + " budget_caps=" + (spendCaps.isUnlimited() ? "unlimited" : spendCaps.view()));
        System.out.flush();

        CountDownLatch latch = new CountDownLatch(1);
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            api.stop();
            db.close();
            latch.countDown();
        }));
        latch.await();
    }

    private static String defaultContractRoot() {
        Path local = Path.of("vendor", "m1-contract");
        if (Files.exists(local)) {
            return local.toString();
        }
        return Path.of("..", "vendor", "m1-contract").toString();
    }

    private static Map<String, String> parseArgs(String[] args) {
        Map<String, String> result = new HashMap<>();
        for (int i = 0; i < args.length; i++) {
            String arg = args[i];
            if (arg.startsWith("--")) {
                String key = arg.substring(2);
                if (i + 1 < args.length && !args[i + 1].startsWith("--")) {
                    result.put(key, args[++i]);
                } else {
                    result.put(key, "true");
                }
            }
        }
        return result;
    }
}
