"""轻量运维告警（Webhook + 可选邮件），用于清扫失败与对账异常的主动通知。

设计约束：
- 未配置 `ALERT_WEBHOOK_URL` 与 `ALERT_EMAIL` 时完全空转，零额外开销；
- 同类告警按 `alert_cooldown_seconds` 冷却去重（优先 Redis，不可用时退回进程内存），
  防止异常持续期间每 5 分钟刷屏；
- 任何发送异常只记日志不抛出，绝不反向拖垮清扫或主业务流程。
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid
from threading import Lock
from typing import Any
from urllib.parse import urlparse

import httpx
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.redis import redis_client

logger = logging.getLogger(__name__)

_COOLDOWN_PREFIX = f"{settings.redis_key_prefix}:ops-alert-cooldown"
_LOCAL_COOLDOWN: dict[str, float] = {}
_LOCAL_COOLDOWN_LOCK = Lock()


def is_alert_configured() -> bool:
    has_webhook = bool((settings.alert_webhook_url or "").strip())
    has_email = bool(
        (settings.alert_email or "").strip()
        and (settings.smtp_host or "").strip()
        and (settings.smtp_from_email or "").strip()
    )
    return has_webhook or has_email


def _claim_cooldown(alert_key: str, cooldown_seconds: int) -> bool:
    """抢占冷却窗口：返回 True 表示本次允许发告警，False 表示仍在冷却期内。"""
    ttl = max(int(cooldown_seconds), 60)
    key = f"{_COOLDOWN_PREFIX}:{alert_key}"
    try:
        return bool(redis_client.set(key, "1", nx=True, ex=ttl))
    except RedisError:
        now = time.monotonic()
        with _LOCAL_COOLDOWN_LOCK:
            # 顺手清理过期项，避免长期运行积累无用 key。
            expired = [k for k, exp in _LOCAL_COOLDOWN.items() if exp <= now]
            for k in expired:
                _LOCAL_COOLDOWN.pop(k, None)
            if alert_key in _LOCAL_COOLDOWN:
                return False
            _LOCAL_COOLDOWN[alert_key] = now + ttl
            return True


def _release_cooldown(alert_key: str) -> None:
    """发送全部失败时撤销冷却占位，避免网络抖动导致半小时静默。"""
    key = f"{_COOLDOWN_PREFIX}:{alert_key}"
    try:
        redis_client.delete(key)
    except RedisError:
        pass
    with _LOCAL_COOLDOWN_LOCK:
        _LOCAL_COOLDOWN.pop(alert_key, None)


def _host_matches(host: str, *domains: str) -> bool:
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


def _build_webhook_payload(webhook_url: str, title: str, text: str, severity: str) -> dict[str, Any]:
    host = (urlparse(webhook_url).hostname or "").lower()
    if _host_matches(host, "feishu.cn", "larksuite.com"):
        return {"msg_type": "text", "content": {"text": f"{title}\n{text}"}}
    if _host_matches(host, "dingtalk.com", "weixin.qq.com"):
        return {"msgtype": "text", "text": {"content": f"{title}\n{text}"}}
    return {
        "app": settings.app_name,
        "env": settings.app_env,
        "severity": severity,
        "title": title,
        "text": text,
    }


def _send_webhook(webhook_url: str, title: str, text: str, severity: str) -> bool:
    payload = _build_webhook_payload(webhook_url, title, text, severity)
    try:
        with httpx.Client(timeout=httpx.Timeout(connect=3, read=5, write=5, pool=3)) as client:
            resp = client.post(webhook_url, json=payload)
        if resp.status_code >= 400:
            logger.warning("运维告警 Webhook 返回异常状态码：%s", resp.status_code)
            return False
        return True
    except Exception:
        logger.warning("运维告警 Webhook 发送失败", exc_info=True)
        return False


def _send_alert_email(to_email: str, title: str, text: str) -> bool:
    try:
        from app.services.email_service import _send_message

        message = EmailMessage()
        message["Subject"] = title
        message["From"] = formataddr((settings.smtp_from_name, settings.smtp_from_email))
        message["To"] = to_email
        message["Date"] = format_datetime(datetime.now(timezone.utc))
        message["Message-ID"] = make_msgid(domain=settings.smtp_from_email.partition("@")[2] or None)
        message.set_content(text)
        _send_message(message, "发送运维告警邮件失败")
        return True
    except Exception:
        logger.warning("运维告警邮件发送失败", exc_info=True)
        return False


def send_ops_alert(
    alert_key: str,
    title: str,
    lines: list[str],
    *,
    severity: str = "warning",
    cooldown_seconds: int | None = None,
) -> bool:
    """发送一条运维告警。未配置通道或在冷却期内返回 False。"""
    if not is_alert_configured():
        return False
    ttl = cooldown_seconds if cooldown_seconds is not None else int(settings.alert_cooldown_seconds)
    if not _claim_cooldown(alert_key, ttl):
        return False

    full_title = f"[{settings.app_name}/{settings.app_env}] {title}"
    body = "\n".join([f"时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", *lines])
    sent = False
    webhook_url = (settings.alert_webhook_url or "").strip()
    if webhook_url:
        sent = _send_webhook(webhook_url, full_title, body, severity) or sent
    alert_email = (settings.alert_email or "").strip()
    if alert_email and (settings.smtp_host or "").strip() and (settings.smtp_from_email or "").strip():
        sent = _send_alert_email(alert_email, full_title, body) or sent
    if not sent:
        _release_cooldown(alert_key)
    return sent


def notify_sweep_anomalies(db: Session, sweep_counts: dict[str, int]) -> None:
    """清扫收尾后的异常巡检：仅在配置了告警通道时触发，避免额外开销。"""
    if not is_alert_configured():
        return

    failed_steps = [name for name, count in sweep_counts.items() if count < 0]
    if failed_steps:
        send_ops_alert(
            "sweep_step_failed",
            "运维清扫子任务报错",
            [
                f"失败步骤：{', '.join(failed_steps)}",
                f"本轮计数：{sweep_counts}",
                "请登录后台「健康与对账」或查看后端日志排查。",
            ],
            severity="error",
        )

    # 全表余额对账成本高于常规清扫，按告警冷却周期（默认 30 分钟）节流，避免每 5 分钟全表扫库。
    reconcile_gate_key = "reconciliation_scan_gate"
    if not _claim_cooldown(reconcile_gate_key, max(int(settings.alert_cooldown_seconds), 1800)):
        return

    try:
        from app.services.reconciliation_service import reconcile

        report = reconcile(db, hours=24, limit=100)
        unhealthy = {k: v for k, v in (report.get("unhealthy") or {}).items() if v}
        # 仅对账目/结算/余额等真正需要人工介入的异常告警，避免正常进行中的短时抖动吵人。
        critical_keys = ("balance_mismatch", "billing_failed", "missing_billing", "delivered_unbilled", "overdue_pending")
        critical = {k: unhealthy[k] for k in critical_keys if unhealthy.get(k)}
        if critical:
            details = [f"- {k}: {v}" for k, v in critical.items()]
            send_ops_alert(
                "reconciliation_unhealthy",
                "账目对账发现异常",
                [
                    "最近 24 小时对账存在需关注项：",
                    *details,
                    "请登录后台「健康与对账」页面查看明细并处理。",
                ],
                severity="error" if critical.get("balance_mismatch") else "warning",
            )
    except Exception:
        _release_cooldown(reconcile_gate_key)
        logger.warning("清扫后对账告警检查失败", exc_info=True)
