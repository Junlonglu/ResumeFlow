from collections.abc import Generator
import logging
import time

from sqlalchemy import BigInteger, Integer, create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core import metrics
from app.core.config import settings
from app.core.metrics import MeasuredQueuePool
from app.core.request_context import get_request_id

# 共享主键列类型：MySQL 下为 BIGINT，SQLite 单测下退回 INTEGER 以支持自增。
BIGINT_PK = BigInteger().with_variant(Integer, "sqlite")

logger = logging.getLogger(__name__)
_SQL_START_STACK_KEY = "_vf_sql_started"


def attach_sql_monitor(target_engine: Engine) -> None:
    """挂载 SQLAlchemy 语句执行耗时采集与慢 SQL 警告日志。

    日志走统一 logging 通道（RotatingFileHandler + Docker json-file 轮转），
    且只输出 SQL 骨架、不记录绑定参数，既防敏感数据泄露也无需额外定时清理。
    """
    if getattr(target_engine, "_vf_sql_monitor_attached", False):
        return

    @event.listens_for(target_engine, "before_cursor_execute")
    def _before_cursor_execute(conn, _cursor, _statement, _parameters, _context, _executemany):
        conn.info.setdefault(_SQL_START_STACK_KEY, []).append(time.perf_counter())

    @event.listens_for(target_engine, "after_cursor_execute")
    def _after_cursor_execute(conn, _cursor, statement, _parameters, _context, _executemany):
        stack = conn.info.get(_SQL_START_STACK_KEY)
        if not stack:
            return
        elapsed = time.perf_counter() - stack.pop()
        metrics.sql_exec.record(elapsed)
        threshold_ms = int(settings.db_slow_query_ms or 0)
        if threshold_ms > 0 and elapsed * 1000 >= threshold_ms:
            snippet = metrics.record_slow_query(elapsed, statement, request_id=get_request_id())
            logger.warning(
                "慢 SQL elapsed_ms=%.1f threshold_ms=%d sql=%s",
                elapsed * 1000,
                threshold_ms,
                snippet,
            )

    @event.listens_for(target_engine, "handle_error")
    def _handle_error(exception_context):
        conn = getattr(exception_context, "connection", None)
        if conn is None:
            return
        stack = conn.info.get(_SQL_START_STACK_KEY)
        if not stack:
            return
        elapsed = time.perf_counter() - stack.pop()
        metrics.sql_exec.record(elapsed)
        threshold_ms = int(settings.db_slow_query_ms or 0)
        statement = getattr(exception_context, "statement", "") or ""
        if threshold_ms > 0 and statement and elapsed * 1000 >= threshold_ms:
            snippet = metrics.record_slow_query(elapsed, statement, request_id=get_request_id())
            logger.warning(
                "慢 SQL（执行异常） elapsed_ms=%.1f threshold_ms=%d sql=%s",
                elapsed * 1000,
                threshold_ms,
                snippet,
            )

    @event.listens_for(target_engine, "checkin")
    def _on_checkin(_dbapi_conn, connection_record):
        # 归还连接到连接池时清空计时栈，防止 BaseException 绕过 handle_error 导致残留。
        connection_record.info.pop(_SQL_START_STACK_KEY, None)

    setattr(target_engine, "_vf_sql_monitor_attached", True)


def _pool_options() -> dict:
    """连接池参数，只在真数据库上给。

    SQLite 单测走 ``StaticPool``/``NullPool``，pymysql 之外的方言收到
    ``pool_size`` 会直接抛 TypeError；这里按 URL 前缀分流，避免测试环境必须
    跟着生产配置走。

    ``poolclass`` 换成带采样的一层：池等待时间没有别的观测点，而它正是
    「偶发变慢但日志干净」的头号嫌疑。SQLite 不换，它的池语义不同。
    """
    if settings.database_url.startswith("sqlite"):
        return {}
    return {
        "pool_size": settings.db_pool_size,
        "max_overflow": settings.db_max_overflow,
        "pool_timeout": settings.db_pool_timeout,
        "poolclass": MeasuredQueuePool,
    }


engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_recycle=3600,
    **_pool_options(),
)
attach_sql_monitor(engine)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    """请求级会话。**不要**把它传进 ``StreamingResponse``。

    FastAPI 在响应体开始发送之前就会执行依赖清理，所以生成器真正跑起来时这个
    会话已经 close 了；里面再 add/commit 等于复用一个已关闭的 Session——能跑，
    但事务边界和连接占用都不可预期，而且完全依赖 ``Session.close()`` 之后还能
    重新借用连接的实现细节。

    流式接口请让生成器自己持有会话：接收 ``db_factory=SessionLocal``，
    在生成器内 open、在 ``finally`` 里 close（见 ``ai_chat_service``）。
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
