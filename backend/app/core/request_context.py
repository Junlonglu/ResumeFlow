"""请求级上下文（request_id / client_ip），供日志、跨服务转发与审计共用。"""
from __future__ import annotations

import logging
import re
from contextvars import ContextVar, Token
from uuid import uuid4

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

_request_id_var: ContextVar[str] = ContextVar("vitaflow_request_id", default="-")
_client_ip_var: ContextVar[str] = ContextVar("vitaflow_client_ip", default="")


def sanitize_request_id(raw: str | None) -> str:
    """采信格式合法的入站 X-Request-ID，否则生成短 UUID，防止日志注入。"""
    value = (raw or "").strip()
    if value and _REQUEST_ID_RE.fullmatch(value):
        return value
    return uuid4().hex[:16]


def get_request_id() -> str:
    return _request_id_var.get()


def get_client_ip_ctx() -> str:
    return _client_ip_var.get()


def bind_request_context(request_id: str, client_ip: str = "") -> tuple[Token[str], Token[str]]:
    return _request_id_var.set(request_id or "-"), _client_ip_var.set(client_ip or "")


def reset_request_context(tokens: tuple[Token[str], Token[str]]) -> None:
    req_token, ip_token = tokens
    _request_id_var.reset(req_token)
    _client_ip_var.reset(ip_token)


class RequestContextFilter(logging.Filter):
    """给所有日志行注入 request_id 字段，无请求上下文时填 `-`。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "request_id") or not record.request_id:
            record.request_id = get_request_id() or "-"
        return True
