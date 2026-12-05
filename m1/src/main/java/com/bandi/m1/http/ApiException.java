package com.bandi.m1.http;

/** HTTP 业务异常：带状态码与稳定错误码，便于 Python 侧分类。 */
public class ApiException extends RuntimeException {
    private final int status;
    private final String code;
    private final Object detail;

    public ApiException(int status, String code, String message) {
        this(status, code, message, null);
    }

    public ApiException(int status, String code, String message, Object detail) {
        super(message);
        this.status = status;
        this.code = code;
        this.detail = detail;
    }

    public int status() {
        return status;
    }

    public String code() {
        return code;
    }

    public Object detail() {
        return detail;
    }
}
