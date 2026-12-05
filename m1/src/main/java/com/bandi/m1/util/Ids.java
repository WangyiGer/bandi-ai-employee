package com.bandi.m1.util;

import java.security.SecureRandom;

/** ULID / run / approval 编号生成。 */
public final class Ids {
    private static final char[] CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ".toCharArray();
    private static final SecureRandom RANDOM = new SecureRandom();

    private Ids() {
    }

    private static String encode(long value, int length) {
        char[] chars = new char[length];
        for (int i = length - 1; i >= 0; i--) {
            chars[i] = CROCKFORD[(int) (value & 31)];
            value >>>= 5;
        }
        return new String(chars);
    }

    public static String ulid() {
        long now = System.currentTimeMillis() & ((1L << 48) - 1);
        StringBuilder out = new StringBuilder(26);
        out.append(encode(now, 10));
        for (int i = 0; i < 10; i++) {
            out.append(encode(RANDOM.nextInt(256), 2));
        }
        return out.toString();
    }

    public static String runId() {
        return "run-" + ulid().substring(10);
    }

    public static String approvalId() {
        return "apv-" + ulid().substring(10);
    }
}
