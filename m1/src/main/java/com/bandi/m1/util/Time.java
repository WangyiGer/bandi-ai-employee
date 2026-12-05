package com.bandi.m1.util;

import java.time.Instant;
import java.time.format.DateTimeFormatter;
import java.time.format.DateTimeFormatterBuilder;

/** 统一时间口径：UTC ISO-8601，审计与状态落盘都用它。 */
public final class Time {
    /** 固定 9 位小数，保证 ISO 字符串可按字典序比较时间。 */
    private static final DateTimeFormatter FIXED_INSTANT =
            new DateTimeFormatterBuilder().appendInstant(9).toFormatter();

    private Time() {
    }

    public static String now() {
        return Instant.now().toString();
    }

    public static String nowFixed() {
        return FIXED_INSTANT.format(Instant.now());
    }

    public static String plusSeconds(long seconds) {
        return FIXED_INSTANT.format(Instant.now().plusSeconds(seconds));
    }
}
