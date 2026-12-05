package com.bandi.m1;

import com.bandi.m1.contract.JsonCanon;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class JsonCanonTest {
    @Test
    void sortsKeysByUtf16CodeUnit() {
        Map<String, Object> value = new LinkedHashMap<>();
        value.put("b", 1);
        value.put("a", 2);
        assertEquals("{\"a\":2,\"b\":1}", JsonCanon.canonical(value));
    }

    @Test
    void writesNonAsciiAsUtf8() {
        String canonical = JsonCanon.canonical(Map.of("text", "中文🚀"));
        assertTrue(canonical.contains("中文🚀"));
        assertEquals("{\"text\":\"中文🚀\"}".getBytes(StandardCharsets.UTF_8).length,
                JsonCanon.canonicalBytes(Map.of("text", "中文🚀")).length);
    }

    @Test
    void escapesControlCharacters() {
        assertEquals("\"\\u0001\"", JsonCanon.canonical("\u0001"));
        assertEquals("\"a\\nb\"", JsonCanon.canonical("a\nb"));
        assertEquals("\"\\\"\"", JsonCanon.canonical("\""));
    }

    @Test
    void rejectsFloatAmounts() {
        assertThrows(IllegalArgumentException.class, () -> JsonCanon.canonical(1.0));
        assertThrows(IllegalArgumentException.class, () -> JsonCanon.canonical(Map.of("amount", 0.5)));
    }

    @Test
    void knowsEmptyObjectDigest() {
        assertEquals("44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a",
                JsonCanon.sha256Hex(Map.of()));
    }

    @Test
    void handlesNestedListsAndNulls() {
        Map<String, Object> value = new LinkedHashMap<>();
        value.put("a", java.util.Arrays.asList(1, true, null));
        value.put("b", Map.of("z", 0));
        assertEquals("{\"a\":[1,true,null],\"b\":{\"z\":0}}", JsonCanon.canonical(value));
    }

    @Test
    void rejectsLoneSurrogate() {
        assertThrows(IllegalArgumentException.class, () -> JsonCanon.canonical("\uD800"));
    }

    @Test
    void digestIsStableAcrossKeyOrder() {
        Map<String, Object> first = new LinkedHashMap<>();
        first.put("b", 2);
        first.put("a", 1);
        Map<String, Object> second = new LinkedHashMap<>();
        second.put("a", 1);
        second.put("b", 2);
        assertEquals(JsonCanon.sha256Hex(first), JsonCanon.sha256Hex(second));
    }
}
