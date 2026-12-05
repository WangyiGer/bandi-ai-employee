package com.bandi.m1.util;

import java.time.Instant;

/** 统一时间口径：UTC ISO-8601，审计与状态落盘都用它。 */
public final class Time {
    private Time() {
    }

    public static String now() {
        return Instant.now().toString();
    }
}
