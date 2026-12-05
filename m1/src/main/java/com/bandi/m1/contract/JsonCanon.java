package com.bandi.m1.contract;

import java.math.BigDecimal;
import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Map;

/**
 * RFC 8785 风格的最小 JCS 实现。
 *
 * <p>约束：只允许整数，float/BigDecimal 直接拒绝；对象键按 UTF-16 code unit 排序；
 * 输出 UTF-8、无 BOM、无多余空白。Java 的 String.compareTo 与 UTF-16 排序一致。
 */
public final class JsonCanon {
    private JsonCanon() {
    }

    public static String canonical(Object value) {
        StringBuilder out = new StringBuilder(256);
        write(out, value);
        return out.toString();
    }

    public static byte[] canonicalBytes(Object value) {
        return canonical(value).getBytes(StandardCharsets.UTF_8);
    }

    public static String sha256Hex(Object value) {
        return sha256Hex(canonicalBytes(value));
    }

    public static String sha256Hex(String value) {
        return sha256Hex(value.getBytes(StandardCharsets.UTF_8));
    }

    public static String sha256Hex(byte[] value) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] bytes = digest.digest(value);
            StringBuilder hex = new StringBuilder(64);
            for (byte b : bytes) {
                hex.append(Character.forDigit((b >> 4) & 0xF, 16));
                hex.append(Character.forDigit(b & 0xF, 16));
            }
            return hex.toString();
        } catch (NoSuchAlgorithmException exc) {
            throw new IllegalStateException("SHA-256 unavailable", exc);
        }
    }

    @SuppressWarnings("unchecked")
    private static void write(StringBuilder out, Object value) {
        if (value == null) {
            out.append("null");
            return;
        }
        if (value instanceof String text) {
            writeString(out, text);
            return;
        }
        if (value instanceof Boolean flag) {
            out.append(flag ? "true" : "false");
            return;
        }
        if (value instanceof Byte || value instanceof Short || value instanceof Integer
                || value instanceof Long || value instanceof BigInteger) {
            out.append(value);
            return;
        }
        if (value instanceof Float || value instanceof Double || value instanceof BigDecimal) {
            throw new IllegalArgumentException("floats are forbidden by contract; use integer micro-USD");
        }
        if (value instanceof Map<?, ?> map) {
            List<Map.Entry<?, ?>> entries = new ArrayList<>(map.entrySet());
            for (Map.Entry<?, ?> entry : entries) {
                if (!(entry.getKey() instanceof String)) {
                    throw new IllegalArgumentException("object key must be String");
                }
            }
            entries.sort(Comparator.comparing(entry -> (String) entry.getKey()));
            out.append('{');
            boolean first = true;
            for (Map.Entry<?, ?> entry : entries) {
                if (!first) {
                    out.append(',');
                }
                first = false;
                writeString(out, (String) entry.getKey());
                out.append(':');
                write(out, entry.getValue());
            }
            out.append('}');
            return;
        }
        if (value instanceof Iterable<?> iterable) {
            out.append('[');
            boolean first = true;
            for (Object item : iterable) {
                if (!first) {
                    out.append(',');
                }
                first = false;
                write(out, item);
            }
            out.append(']');
            return;
        }
        throw new IllegalArgumentException("unsupported type: " + value.getClass().getName());
    }

    private static void writeString(StringBuilder out, String text) {
        validateSurrogates(text);
        out.append('"');
        for (int i = 0; i < text.length(); i++) {
            char ch = text.charAt(i);
            switch (ch) {
                case '"' -> out.append("\\\"");
                case '\\' -> out.append("\\\\");
                case '\b' -> out.append("\\b");
                case '\f' -> out.append("\\f");
                case '\n' -> out.append("\\n");
                case '\r' -> out.append("\\r");
                case '\t' -> out.append("\\t");
                default -> {
                    if (ch < 0x20) {
                        out.append("\\u");
                        out.append(Character.forDigit((ch >> 12) & 0xF, 16));
                        out.append(Character.forDigit((ch >> 8) & 0xF, 16));
                        out.append(Character.forDigit((ch >> 4) & 0xF, 16));
                        out.append(Character.forDigit(ch & 0xF, 16));
                    } else {
                        out.append(ch);
                    }
                }
            }
        }
        out.append('"');
    }

    private static void validateSurrogates(String text) {
        for (int i = 0; i < text.length(); i++) {
            char ch = text.charAt(i);
            if (Character.isHighSurrogate(ch)) {
                if (i + 1 >= text.length() || !Character.isLowSurrogate(text.charAt(i + 1))) {
                    throw new IllegalArgumentException("lone surrogate is not allowed");
                }
                i++;
            } else if (Character.isLowSurrogate(ch)) {
                throw new IllegalArgumentException("lone surrogate is not allowed");
            }
        }
    }
}
