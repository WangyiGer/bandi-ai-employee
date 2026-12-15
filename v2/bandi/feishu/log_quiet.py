"""压掉 lark-oapi 对未订阅事件的重复报错。

飞书默认会向应用推送 `im.message.message_read_v1`、
`im.chat.access_event.bot_p2p_chat_entered_v1` 这类与业务无关的事件；
lark-oapi 把它们当成「找不到处理器」的异常，每条都打 ERROR。
日志被噪声淹没后，真正的连接失败反而看不见。

只丢弃消息里带 `processor not found` 的记录，其它 Lark 日志（连接断开、
重连、发送失败）保持原样。
"""

from __future__ import annotations

import logging

NOISE_MARKER = "processor not found"


class DropUnsubscribedEventNoise(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - 格式化失败时不要吞掉原记录
            return True
        return NOISE_MARKER not in message


def install(logger_name: str = "Lark") -> DropUnsubscribedEventNoise:
    """幂等安装；重复调用返回同一个过滤器。"""
    target = logging.getLogger(logger_name)
    for existing in target.filters:
        if isinstance(existing, DropUnsubscribedEventNoise):
            return existing
    noise_filter = DropUnsubscribedEventNoise()
    target.addFilter(noise_filter)
    return noise_filter