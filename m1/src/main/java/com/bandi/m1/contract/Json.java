package com.bandi.m1.contract;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** 轻量 JSON 读写与入参取值。 */
public final class Json {
    public static final ObjectMapper MAPPER = new ObjectMapper();

    private Json() {
    }

    public static Object parse(String text) {
        try {
            return MAPPER.readValue(text, Object.class);
        } catch (JsonProcessingException exc) {
            throw new IllegalArgumentException("invalid json: " + exc.getOriginalMessage(), exc);
        }
    }

    public static String canonical(Object value) {
        return JsonCanon.canonical(value);
    }

    @SuppressWarnings("unchecked")
    public static Map<String, Object> asObject(Object value) {
        if (value == null) {
            return new LinkedHashMap<>();
        }
        if (value instanceof Map<?, ?> map) {
            Map<String, Object> result = new LinkedHashMap<>();
            for (Map.Entry<?, ?> entry : map.entrySet()) {
                result.put(String.valueOf(entry.getKey()), entry.getValue());
            }
            return result;
        }
        throw new IllegalArgumentException("expected json object");
    }

    public static String requireText(Map<String, Object> body, String key) {
        Object value = body.get(key);
        if (!(value instanceof String text) || text.isBlank()) {
            throw new IllegalArgumentException("missing or blank field: " + key);
        }
        return text;
    }

    public static String text(Map<String, Object> body, String key, String fallback) {
        Object value = body.get(key);
        return value instanceof String text ? text : fallback;
    }

    public static long requireLong(Map<String, Object> body, String key) {
        Object value = body.get(key);
        if (value instanceof Integer || value instanceof Long) {
            return ((Number) value).longValue();
        }
        throw new IllegalArgumentException("missing or non-integer field: " + key);
    }

    public static long longValue(Map<String, Object> body, String key, long fallback) {
        Object value = body.get(key);
        if (value instanceof Integer || value instanceof Long) {
            return ((Number) value).longValue();
        }
        return fallback;
    }

    public static int requireInt(Map<String, Object> body, String key) {
        long value = requireLong(body, key);
        if (value < Integer.MIN_VALUE || value > Integer.MAX_VALUE) {
            throw new IllegalArgumentException("integer out of range: " + key);
        }
        return (int) value;
    }

    @SuppressWarnings("unchecked")
    public static List<Object> requireList(Map<String, Object> body, String key) {
        Object value = body.get(key);
        if (!(value instanceof List<?> list)) {
            throw new IllegalArgumentException("missing or non-array field: " + key);
        }
        return (List<Object>) list;
    }
}
