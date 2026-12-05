package com.bandi.m1.contract;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** 冻结契约的唯一加载入口：状态转移表 + 工具分级表。 */
public final class Contracts {
    private final Path root;
    private final String version;
    private final String initialState;
    private final Set<String> states;
    private final Set<String> terminal;
    private final List<Map<String, Object>> transitions;
    private final List<Map<String, Object>> forbidden;
    private final List<Map<String, Object>> tools;
    private final Map<String, Map<String, Object>> toolsByName;

    private Contracts(Path root, String version, String initialState, Set<String> states,
                      Set<String> terminal, List<Map<String, Object>> transitions,
                      List<Map<String, Object>> forbidden, List<Map<String, Object>> tools) {
        this.root = root;
        this.version = version;
        this.initialState = initialState;
        this.states = states;
        this.terminal = terminal;
        this.transitions = transitions;
        this.forbidden = forbidden;
        this.tools = tools;
        this.toolsByName = new LinkedHashMap<>();
        for (Map<String, Object> tool : tools) {
            this.toolsByName.put(String.valueOf(tool.get("name")), tool);
        }
    }

    @SuppressWarnings("unchecked")
    public static Contracts load(Path root) {
        try {
            Map<String, Object> status = Json.asObject(
                    Json.parse(Files.readString(root.resolve("status-transitions.json"), StandardCharsets.UTF_8)));
            Map<String, Object> toolContract = Json.asObject(
                    Json.parse(Files.readString(root.resolve("tools.json"), StandardCharsets.UTF_8)));
            Map<String, Object> manifest = Json.asObject(
                    Json.parse(Files.readString(root.resolve("manifest.json"), StandardCharsets.UTF_8)));

            String version = String.valueOf(status.get("version"));
            if (!version.equals(String.valueOf(toolContract.get("version")))
                    || !version.equals(String.valueOf(manifest.get("version")))) {
                throw new IllegalStateException("contract version mismatch across frozen files");
            }
            Set<String> states = new LinkedHashSet<>();
            for (Object state : (List<Object>) status.get("states")) {
                states.add(String.valueOf(state));
            }
            Set<String> terminal = new LinkedHashSet<>();
            for (Object state : (List<Object>) status.get("terminal")) {
                terminal.add(String.valueOf(state));
            }
            List<Map<String, Object>> transitions = new ArrayList<>();
            for (Object edge : (List<Object>) status.get("transitions")) {
                transitions.add(Json.asObject(edge));
            }
            List<Map<String, Object>> forbidden = new ArrayList<>();
            for (Object edge : (List<Object>) status.get("forbidden")) {
                forbidden.add(Json.asObject(edge));
            }
            List<Map<String, Object>> tools = new ArrayList<>();
            for (Object tool : (List<Object>) toolContract.get("tools")) {
                tools.add(Json.asObject(tool));
            }
            return new Contracts(root, version, String.valueOf(status.get("initial")), states,
                    terminal, transitions, forbidden, tools);
        } catch (IOException exc) {
            throw new IllegalStateException("cannot read contracts from " + root, exc);
        }
    }

    public Path root() {
        return root;
    }

    public String version() {
        return version;
    }

    public String initialState() {
        return initialState;
    }

    public Set<String> states() {
        return Set.copyOf(states);
    }

    public Set<String> terminal() {
        return Set.copyOf(terminal);
    }

    public List<Map<String, Object>> transitions() {
        return List.copyOf(transitions);
    }

    public List<Map<String, Object>> forbidden() {
        return List.copyOf(forbidden);
    }

    public List<Map<String, Object>> tools() {
        return List.copyOf(tools);
    }

    public Map<String, Object> tool(String name) {
        return toolsByName.get(name);
    }

    public boolean isTerminal(String status) {
        return terminal.contains(status);
    }

    public boolean isState(String status) {
        return states.contains(status);
    }

    public Map<String, Object> transitionDecision(String from, String to) {
        if (!states.contains(from) || !states.contains(to)) {
            return mapOf("allowed", false, "reason", "unknown_state");
        }
        for (Map<String, Object> edge : forbidden) {
            if (from.equals(edge.get("from")) && to.equals(edge.get("to"))) {
                return mapOf("allowed", false, "reason", "forbidden");
            }
        }
        for (Map<String, Object> edge : transitions) {
            if (from.equals(edge.get("from")) && to.equals(edge.get("to"))
                    && Boolean.TRUE.equals(edge.get("allowed"))) {
                return mapOf("allowed", true, "reason", "ok");
            }
        }
        return mapOf("allowed", false, "reason", "illegal");
    }

    public boolean isLegal(String from, String to) {
        return Boolean.TRUE.equals(transitionDecision(from, to).get("allowed"));
    }

    public List<String> allowedTools(int capabilityTier) {
        List<String> result = new ArrayList<>();
        for (Map<String, Object> tool : tools) {
            int minTier = ((Number) tool.get("min_tier")).intValue();
            boolean approval = Boolean.TRUE.equals(tool.get("requires_approval"))
                    || Boolean.TRUE.equals(tool.get("danger"));
            if (minTier <= capabilityTier && !approval) {
                result.add(String.valueOf(tool.get("name")));
            }
        }
        return result;
    }

    public Map<String, Object> pepDecision(int capabilityTier, String toolName) {
        Map<String, Object> tool = toolsByName.get(toolName);
        if (tool == null) {
            return mapOf("decision", "denied", "reason", "unknown_tool", "tool", toolName);
        }
        int minTier = ((Number) tool.get("min_tier")).intValue();
        if (minTier > capabilityTier) {
            return mapOf("decision", "denied", "reason", "capability_tier",
                    "tool", toolName, "min_tier", minTier);
        }
        if (Boolean.TRUE.equals(tool.get("requires_approval")) || Boolean.TRUE.equals(tool.get("danger"))) {
            return mapOf("decision", "approval_required", "tool", toolName, "min_tier", minTier);
        }
        return mapOf("decision", "allowed", "tool", toolName, "min_tier", minTier);
    }

    public static Map<String, Object> mapOf(Object... pairs) {
        Map<String, Object> result = new LinkedHashMap<>();
        for (int i = 0; i < pairs.length; i += 2) {
            result.put(String.valueOf(pairs[i]), pairs[i + 1]);
        }
        return result;
    }
}
