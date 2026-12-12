package com.bandi.m1.policy;

import com.bandi.m1.contract.Contracts;
import com.bandi.m1.contract.Json;
import com.bandi.m1.contract.JsonCanon;
import com.bandi.m1.http.ApiException;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Optional;

/**
 * run 级能力声明：工具白名单、读写根、工作区基准、是否允许外发。
 * 缺省（无声明）保持旧行为；一旦声明，未列出的路径与外发默认拒绝（fail closed）。
 */
public final class RunCapabilities {
    private static final List<String> PATH_READ_TOOLS = List.of("fs.read", "fs.list");
    private static final List<String> PATH_WRITE_TOOLS = List.of("fs.write", "fs.delete");
    private static final List<String> EGRESS_TOOLS = List.of("http.get", "mail.send");

    private final List<String> tools;
    private final List<Path> readRoots;
    private final List<Path> writeRoots;
    private final Path workspace;
    private final boolean egress;

    private RunCapabilities(List<String> tools, List<Path> readRoots, List<Path> writeRoots,
                            Path workspace, boolean egress) {
        this.tools = tools;
        this.readRoots = readRoots;
        this.writeRoots = writeRoots;
        this.workspace = workspace;
        this.egress = egress;
    }

    @SuppressWarnings("unchecked")
    public static RunCapabilities parse(Object value, Contracts contracts) {
        if (value == null) {
            return null;
        }
        if (!(value instanceof Map<?, ?> raw)) {
            throw new ApiException(400, "invalid_capabilities", "capabilities must be an object");
        }
        Map<String, Object> map = Json.asObject(raw);
        for (String key : map.keySet()) {
            if (!List.of("tools", "read_roots", "write_roots", "workspace", "egress").contains(key)) {
                throw new ApiException(400, "invalid_capabilities",
                        "unknown capability key: " + key);
            }
        }

        List<String> tools = null;
        if (map.containsKey("tools")) {
            tools = stringList(map.get("tools"), "tools");
            for (String tool : tools) {
                if (contracts.tool(tool) == null) {
                    throw new ApiException(400, "unknown_capability_tool",
                            "unknown tool in capabilities: " + tool);
                }
            }
            tools = List.copyOf(new LinkedHashSet<>(tools));
        }

        List<Path> readRoots = rootList(map.get("read_roots"), "read_roots");
        List<Path> writeRoots = rootList(map.get("write_roots"), "write_roots");

        Path workspace = null;
        Object workspaceValue = map.get("workspace");
        if (workspaceValue != null) {
            if (!(workspaceValue instanceof String text) || text.isBlank()) {
                throw new ApiException(400, "invalid_capabilities", "workspace must be a non-empty string");
            }
            workspace = absolutePath(text, "workspace");
        }

        boolean egress = false;
        Object egressValue = map.get("egress");
        if (egressValue != null) {
            if (!(egressValue instanceof Boolean flag)) {
                throw new ApiException(400, "invalid_capabilities", "egress must be a boolean");
            }
            egress = flag;
        }
        return new RunCapabilities(tools, readRoots, writeRoots, workspace, egress);
    }

    private static List<String> stringList(Object value, String field) {
        if (!(value instanceof List<?> list)) {
            throw new ApiException(400, "invalid_capabilities", field + " must be an array of strings");
        }
        List<String> result = new ArrayList<>();
        for (Object item : list) {
            if (!(item instanceof String text) || text.isBlank()) {
                throw new ApiException(400, "invalid_capabilities", field + " items must be non-empty strings");
            }
            result.add(text.trim());
        }
        return result;
    }

    private static List<Path> rootList(Object value, String field) {
        if (value == null) {
            return List.of();
        }
        List<Path> result = new ArrayList<>();
        for (String text : stringList(value, field)) {
            result.add(absolutePath(text, field));
        }
        return List.copyOf(result);
    }

    private static Path absolutePath(String text, String field) {
        Path path;
        try {
            path = Path.of(text);
        } catch (Exception exc) {
            throw new ApiException(400, "invalid_capabilities", field + " contains an invalid path: " + text);
        }
        if (!path.isAbsolute()) {
            throw new ApiException(400, "invalid_capabilities", field + " must be an absolute path: " + text);
        }
        return path.normalize();
    }

    public void store(Connection connection, String runId, String now) {
        try (PreparedStatement statement = connection.prepareStatement("""
                INSERT INTO run_capabilities (run_id, tools_json, read_roots_json, write_roots_json,
                                              workspace, egress, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """)) {
            statement.setString(1, runId);
            statement.setString(2, tools == null ? null : JsonCanon.canonical(tools));
            statement.setString(3, JsonCanon.canonical(rootsJson(readRoots)));
            statement.setString(4, JsonCanon.canonical(rootsJson(writeRoots)));
            statement.setString(5, workspace == null ? null : workspace.toString());
            statement.setInt(6, egress ? 1 : 0);
            statement.setString(7, now);
            statement.executeUpdate();
        } catch (SQLException exc) {
            throw new IllegalStateException("store run capabilities failed", exc);
        }
    }

    public static Optional<RunCapabilities> load(Connection connection, String runId) {
        try (PreparedStatement statement = connection.prepareStatement(
                "SELECT tools_json, read_roots_json, write_roots_json, workspace, egress " +
                        "FROM run_capabilities WHERE run_id = ?")) {
            statement.setString(1, runId);
            try (ResultSet rows = statement.executeQuery()) {
                if (!rows.next()) {
                    return Optional.empty();
                }
                String toolsJson = rows.getString("tools_json");
                List<String> tools = null;
                if (toolsJson != null) {
                    @SuppressWarnings("unchecked")
                    List<Object> parsed = (List<Object>) Json.parse(toolsJson);
                    tools = new ArrayList<>();
                    for (Object item : parsed) {
                        tools.add(String.valueOf(item));
                    }
                }
                List<Path> readRoots = parseRoots(rows.getString("read_roots_json"));
                List<Path> writeRoots = parseRoots(rows.getString("write_roots_json"));
                String workspaceText = rows.getString("workspace");
                return Optional.of(new RunCapabilities(
                        tools == null ? null : List.copyOf(tools),
                        readRoots, writeRoots,
                        workspaceText == null ? null : Path.of(workspaceText).normalize(),
                        rows.getInt("egress") == 1));
            }
        } catch (SQLException exc) {
            throw new IllegalStateException("load run capabilities failed", exc);
        }
    }

    @SuppressWarnings("unchecked")
    private static List<Path> parseRoots(String json) {
        if (json == null) {
            return List.of();
        }
        List<Path> result = new ArrayList<>();
        for (Object item : (List<Object>) Json.parse(json)) {
            result.add(Path.of(String.valueOf(item)).normalize());
        }
        return List.copyOf(result);
    }

    public Map<String, Object> view() {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("tools", tools == null ? "all" : List.copyOf(tools));
        result.put("read_roots", rootsJson(readRoots));
        result.put("write_roots", rootsJson(writeRoots));
        if (workspace != null) {
            result.put("workspace", workspace.toString());
        }
        result.put("egress", egress);
        return result;
    }

    /** 把契约层 allowed_tools 裁剪成该 run 实际可无审批使用的工具集合。 */
    public List<String> filterAllowed(List<String> allowed) {
        List<String> result = new ArrayList<>();
        for (String tool : allowed) {
            if (tools != null && !tools.contains(tool)) {
                continue;
            }
            if (!egress && EGRESS_TOOLS.contains(tool)) {
                continue;
            }
            result.add(tool);
        }
        return List.copyOf(result);
    }

    /** 返回 null 表示放行；否则返回可审计的拒绝理由。 */
    public Map<String, Object> violation(String tool, Map<String, Object> args) {
        if (tools != null && !tools.contains(tool)) {
            return violationOf("capability_tool_denied", "tool is not declared for this run",
                    Map.of("tool", tool, "declared_tools", tools));
        }
        if (!egress && EGRESS_TOOLS.contains(tool)) {
            return violationOf("capability_egress_denied", "run is not allowed to send data out",
                    Map.of("tool", tool));
        }
        List<Path> roots;
        if (PATH_READ_TOOLS.contains(tool)) {
            roots = readRoots;
        } else if (PATH_WRITE_TOOLS.contains(tool)) {
            roots = writeRoots;
        } else {
            return null;
        }
        if (roots.isEmpty()) {
            return violationOf("capability_path_denied", "no roots declared for this run",
                    Map.of("tool", tool));
        }
        Object raw = args == null ? null : args.get("path");
        if (!(raw instanceof String text) || text.isBlank()) {
            return violationOf("capability_path_missing", "path is required for a path-bound tool",
                    Map.of("tool", tool));
        }
        Path requested;
        try {
            requested = Path.of(text);
        } catch (Exception exc) {
            return violationOf("capability_path_unresolved", "path cannot be parsed",
                    Map.of("tool", tool, "path", text));
        }
        if (!requested.isAbsolute()) {
            if (workspace == null) {
                return violationOf("capability_path_unresolved",
                        "relative path needs capabilities.workspace",
                        Map.of("tool", tool, "path", text));
            }
            requested = workspace.resolve(requested);
        }
        requested = requested.toAbsolutePath().normalize();
        for (Path root : roots) {
            if (within(root, requested)) {
                return null;
            }
        }
        return violationOf("capability_path_denied", "path is outside declared roots",
                Map.of("tool", tool, "path", requested.toString(), "roots", rootsJson(roots)));
    }

    /**
     * 路径包含判断必须基于真实路径，否则 root 内的符号链接/junction 可以把读写带到 root 外。
     * 目标不存在时解析最近的已存在祖先，再拼回不存在的尾部；任一段无法解析就 fail closed。
     */
    private static boolean within(Path root, Path requested) {
        try {
            Path realRoot = root.toRealPath();
            return resolveForContainment(requested).startsWith(realRoot);
        } catch (IOException | RuntimeException exc) {
            return false;
        }
    }

    private static Path resolveForContainment(Path path) throws IOException {
        Path absolute = path.toAbsolutePath().normalize();
        if (Files.exists(absolute, LinkOption.NOFOLLOW_LINKS)) {
            return absolute.toRealPath();
        }
        Path parent = absolute.getParent();
        Path name = absolute.getFileName();
        if (parent == null || name == null) {
            throw new IOException("cannot resolve path: " + absolute);
        }
        return resolveForContainment(parent).resolve(name).normalize();
    }

    private static Map<String, Object> violationOf(String code, String message, Map<String, Object> detail) {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("code", code);
        result.put("message", message);
        result.put("detail", detail);
        return result;
    }

    private static List<String> rootsJson(List<Path> roots) {
        List<String> result = new ArrayList<>();
        for (Path root : roots) {
            result.add(root.toString());
        }
        return List.copyOf(result);
    }
}
