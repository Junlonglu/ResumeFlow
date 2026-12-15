import asyncio
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import httpx
from sqlalchemy import text

from app.api import (
    admin,
    ai,
    announcements,
    auth,
    avatars,
    exports,
    feedback,
    files,
    info_fragments,
    resume_starters,
    resumes,
    shares,
    templates,
    user_ai,
)
from app.core.config import settings
from app.core.crypto import ByokKeyError, validate_encryption_config
from app.core.database import SessionLocal, engine
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.redis import redis_client
from app.core.request_context import bind_request_context, get_request_id, reset_request_context, sanitize_request_id
from app.core.request_utils import get_client_ip
from app.core.response import success
from app.core.security import InsecureJwtSecretError, validate_jwt_secret
from app.core.startup_checks import StartupContractError, run_startup_checks
from app.services.maintenance_service import sweeper
from app.services.pdf_export_service import shutdown_pdf_renderer


configure_logging()

logger = logging.getLogger(__name__)
access_logger = logging.getLogger("vitaflow.access")


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info(
        "Starting %s backend env=%s debug=%s",
        settings.app_name,
        settings.app_env,
        settings.debug_enabled,
    )
    try:
        jwt_warning = validate_jwt_secret(strict=settings.is_production)
        if jwt_warning:
            logger.warning("JWT 配置不安全：%s", jwt_warning)
    except InsecureJwtSecretError as exc:
        logger.error("JWT 配置不安全，拒绝启动：%s", exc)
        raise
    try:
        warning = validate_encryption_config(strict=settings.is_production)
        if warning:
            logger.warning("BYOK 加密配置：%s", warning)
    except ByokKeyError as exc:
        logger.error("BYOK 加密配置校验失败，拒绝启动：%s", exc)
        raise
    # 组合约束：把「各自合法、凑一起就坏」的配置挡在启动之前。
    # 超时链 / 请求体预算 / 连接池 / 渲染基址 / Node 侧契约都在这一个入口核对，
    # 问题一次性列全，而不是第一个失败就把后面的遮住。
    try:
        await run_startup_checks()
    except StartupContractError as exc:
        logger.error("%s", exc)
        raise
    # 生命周期清扫：非终态都有租约，到期由它收尾（超时任务退款、过期提案失效、
    # 孤儿回合补账）。SIGTERM 时在 finally 里等当前一轮跑完再退出。
    sweeper.start()
    try:
        yield
    finally:
        await sweeper.stop()
        try:
            shutdown_pdf_renderer()
        except Exception:
            logger.warning("关闭 PDF 渲染浏览器失败", exc_info=True)
        try:
            engine.dispose()
        except Exception:
            logger.warning("关闭数据库连接池失败", exc_info=True)
        try:
            redis_client.close()
        except Exception:
            logger.warning("关闭 Redis 连接失败", exc_info=True)
        logger.info("Stopping %s backend", settings.app_name)


app = FastAPI(title=settings.app_name, debug=settings.debug_enabled, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)

register_exception_handlers(app)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    content_type = (response.headers.get("content-type") or "").lower()
    if content_type.startswith("text/html"):
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data: https: http:; font-src 'self' data:;",
        )
    return response


@app.middleware("http")
async def log_requests(request: Request, call_next):
    if not settings.log_access_enabled:
        return await call_next(request)

    start_time = time.perf_counter()
    response = None
    try:
        response = await call_next(request)
        return response
    finally:
        duration_ms = (time.perf_counter() - start_time) * 1000
        status_code = response.status_code if response else 500
        client_host = request.client.host if request.client else "-"
        access_logger.info(
            '%s %s "%s %s" %s %.2fms req_id=%s',
            client_host,
            request.headers.get("x-forwarded-for", "-"),
            request.method,
            request.url.path,
            status_code,
            duration_ms,
            get_request_id(),
        )


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    """最外层请求上下文：统一绑定 X-Request-ID 与客户端 IP，并原样回写响应头。"""
    req_id = sanitize_request_id(request.headers.get("x-request-id"))
    client_ip = get_client_ip(request)
    request.state.request_id = req_id
    tokens = bind_request_context(req_id, client_ip)
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = req_id
        return response
    finally:
        reset_request_context(tokens)


app.include_router(auth.router, prefix="/api")
app.include_router(resumes.router, prefix="/api")
app.include_router(resume_starters.router, prefix="/api")
app.include_router(shares.router, prefix="/api")
app.include_router(templates.router, prefix="/api")
app.include_router(files.router, prefix="/api")
app.include_router(avatars.router, prefix="/api")
app.include_router(ai.router, prefix="/api")
app.include_router(exports.router, prefix="/api")
app.include_router(feedback.router, prefix="/api")
app.include_router(admin.router, prefix="/api")
app.include_router(announcements.router, prefix="/api")
app.include_router(user_ai.router, prefix="/api")
app.include_router(info_fragments.router, prefix="/api")


@app.get("/")
def root():
    return success({"name": settings.app_name, "cn_name": settings.app_cn_name})


@app.get("/health/live")
def health_live():
    """存活探针：仅确认进程与事件循环响应，不触碰外部依赖。"""
    return success({"status": "ok"})


def _probe_mysql_sync() -> bool:
    db = SessionLocal()
    try:
        db.execute(text("SELECT 1"))
        return True
    finally:
        db.close()


def _probe_redis_sync() -> bool:
    redis_client.ping()
    return True


@app.get("/health/ready")
async def health_ready():
    """就绪探针：并发检查 MySQL（核心必填）、Redis 与 ai-service，同步 IO 卸载到线程避免阻塞事件循环。"""
    async def _check_mysql() -> bool:
        try:
            return await asyncio.wait_for(asyncio.to_thread(_probe_mysql_sync), timeout=2.0)
        except Exception as exc:
            logger.warning("就绪检查 MySQL 失败：%s", exc)
            return False

    async def _check_redis() -> str:
        try:
            await asyncio.wait_for(asyncio.to_thread(_probe_redis_sync), timeout=2.0)
            return "ok"
        except Exception as exc:
            logger.warning("就绪检查 Redis 失败：%s", exc)
            return "degraded"

    async def _check_ai_service() -> str:
        ai_url = f"{settings.ai_service_url.rstrip('/')}/health"
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(connect=1.5, read=2.0, write=2.0, pool=1.5)) as client:
                resp = await client.get(ai_url)
            return "ok" if resp.status_code == 200 else "degraded"
        except Exception:
            return "degraded"

    mysql_ok, redis_status, ai_status = await asyncio.gather(
        _check_mysql(),
        _check_redis(),
        _check_ai_service(),
    )
    checks: dict[str, dict[str, str]] = {
        "mysql": {"status": "ok" if mysql_ok else "error"},
        "redis": {"status": redis_status},
        "ai_service": {"status": ai_status},
    }

    overall = "ok" if mysql_ok and all(c["status"] == "ok" for c in checks.values()) else ("degraded" if mysql_ok else "error")
    body = {"code": 0 if mysql_ok else 503, "message": "ok" if mysql_ok else "核心依赖不可用", "data": {"status": overall, "checks": checks}}
    return JSONResponse(status_code=200 if mysql_ok else 503, content=body)
