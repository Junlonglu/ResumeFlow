from __future__ import annotations

import atexit
import base64
import hashlib
import importlib.metadata
import json
import logging
import os
import queue
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from threading import Event, Lock, Semaphore, Thread
from typing import Iterator, Union
from urllib.parse import unquote, urlparse
from uuid import uuid4

import httpx
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core import metrics
from app.core.config import settings
from app.core.exceptions import AppException
from app.core.url_guard import probe_public_url
from app.models.export_record import ExportRecord
from app.models.resume import Resume
from app.services.preview_service import ALLOWED_FONT_FILES, render_resume_html
from app.services.storage.storage_service import (
    is_allowed_object_name,
    is_private_object_name,
    read_uploaded_file,
)


logger = logging.getLogger(__name__)

PDF_DEPENDENCY_MESSAGE = (
    "PDF preview/export requires WeasyPrint system libraries. "
    "Please install pango, cairo, gdk-pixbuf and related font libraries on the server."
)
PDF_CACHE_VERSION = "2026-07-01-ats-native-1"
PDF_RESOURCE_TIMEOUT = 3


# 每份简历一把渲染锁：两个人同时导出同一份简历时只渲染一次。
# 记账用 (锁, 持有+等待人数)，归零就把条目删掉——只放一个 Lock 的话，每份
# 被导出过的简历都会在进程里永久留一条，长期运行只增不减。
_pdf_locks: dict[str, tuple[Lock, int]] = {}
_pdf_locks_guard = Lock()
# 全局 Chromium 并发渲染上限：避免不同简历同时导出把容器内存打爆（可通过 PDF_RENDER_CONCURRENCY 调整）。
_CHROMIUM_RENDER_SEMAPHORE = Semaphore(settings.pdf_render_concurrency)
# 等锁与等信号量超时：避免高并发 PDF 无限阻塞把 FastAPI 40 线程池全部占死。
PDF_LOCK_WAIT_TIMEOUT_SECONDS = 15.0
PDF_SEMAPHORE_WAIT_TIMEOUT_SECONDS = 15.0


def _release_pdf_lock_entry(key: str, lock: Lock) -> None:
    # 计数包含还在等待的人，所以这里读到 1 才代表「没人持有也没人排队」。
    with _pdf_locks_guard:
        current, users = _pdf_locks.get(key, (lock, 1))
        if users <= 1:
            _pdf_locks.pop(key, None)
        else:
            _pdf_locks[key] = (current, users - 1)


@contextmanager
def _pdf_lock(key: str) -> Iterator[None]:
    with _pdf_locks_guard:
        lock, users = _pdf_locks.get(key, (Lock(), 0))
        _pdf_locks[key] = (lock, users + 1)
    # 队列深度只在这里能看见：同一份简历并发导出会串行，排队长度直接决定
    # 「点导出没反应」的时长，而日志里什么都看不出来。
    metrics.pdf_render_waiting()
    pending_since = time.perf_counter()
    acquired = lock.acquire(timeout=PDF_LOCK_WAIT_TIMEOUT_SECONDS)
    if not acquired:
        metrics.pdf_render_abandoned()
        _release_pdf_lock_entry(key, lock)
        raise AppException("当前 PDF 导出请求较多，请稍后再试", 503)
    metrics.pdf_wait.record(time.perf_counter() - pending_since)
    metrics.pdf_render_started()
    try:
        yield
    finally:
        metrics.pdf_render_finished()
        lock.release()
        _release_pdf_lock_entry(key, lock)

# 被拒绝的资源返回 1x1 透明 PNG，而不是抛异常：一张外链头像被挡不该让整份
# 简历导出失败。WeasyPrint 的 url_fetcher 抛错会中止整个渲染。
_BLANK_IMAGE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
# 不需要走网络的内部 scheme：data URI 是内联内容，about/blob 由浏览器自处理。
_OFFLINE_SCHEMES = frozenset({"data", "about", "blob"})


@lru_cache(maxsize=16)
def _package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return ""


def _get_weasyprint():
    try:
        from weasyprint import HTML, default_url_fetcher
    except OSError as exc:
        raise HTTPException(status_code=503, detail=PDF_DEPENDENCY_MESSAGE) from exc
    return HTML, default_url_fetcher


def _object_name_from_base_url(url: str, base_url: str, path_prefix: str = "") -> str | None:
    if not base_url:
        return None
    base = urlparse(base_url.rstrip("/"))
    current = urlparse(url)
    if current.scheme != base.scheme or current.netloc != base.netloc:
        return None
    prefix = f"{base.path.rstrip('/')}/{path_prefix.strip('/')}".rstrip("/")
    if not current.path.startswith(f"{prefix}/"):
        return None
    return unquote(current.path.removeprefix(f"{prefix}/"))


def _get_uploaded_object_name(url: str) -> str | None:
    for base_url, path_prefix in [
        (settings.pdf_base_url, "api/files"),
        (settings.minio_public_url, ""),
        (settings.aliyun_oss_public_url, ""),
    ]:
        object_name = _object_name_from_base_url(url, base_url, path_prefix)
        if object_name:
            return object_name
    return None


def _fetch_external_url(url: str, default_url_fetcher):
    try:
        return default_url_fetcher(url, timeout=PDF_RESOURCE_TIMEOUT)
    except TypeError:
        return default_url_fetcher(url)


def _is_renderable_asset(url: str) -> bool:
    """PDF 渲染允许取哪些 URL。

    简历里的 ``basics.avatar`` 是用户可写字段（schema 只限了长度），渲染时后端
    会替用户发请求，等于把出站能力开放给简历内容。这里只放行三类：

    * 内联 scheme（``data:`` / ``about:`` / ``blob:``）——不走网络；
    * 我们自己的上传对象——由存储直读，见 ``_get_uploaded_object_name``；
    * 公网 http(s) 地址——过 DNS 校验，且**不受** ``BYOK_ALLOW_PRIVATE_NETWORK``
      影响（那个开关是给自建网关用的，不该顺带放开简历外链）。
    """
    try:
        scheme = urlparse((url or "").strip()).scheme
    except ValueError:
        # 畸形 URL（如未闭合的 IPv6 括号）在 urlparse 里就会抛，按不可渲染处理。
        return False
    if scheme in _OFFLINE_SCHEMES:
        return True
    if scheme not in ("http", "https"):
        return False
    try:
        allowed, _ = probe_public_url(url, allow_private=False)
    except ValueError:
        return False
    return allowed


def _reject_asset(url: str) -> None:
    try:
        parsed = urlparse(url)
        logger.warning("PDF 渲染拒绝外部资源：%s://%s", parsed.scheme, parsed.hostname or "")
    except ValueError:
        logger.warning("PDF 渲染拒绝外部资源（URL 无法解析）")


def _blank_image(url: str) -> dict:
    _reject_asset(url)
    return {"string": _BLANK_IMAGE, "mime_type": "image/png", "redirected_url": url}


_MAX_EXTERNAL_ASSET_BYTES = 5 * 1024 * 1024
_ALLOWED_EXTERNAL_MIME_PREFIXES = ("image/", "font/", "application/font-", "application/octet-stream")


def _local_font_asset_path(url: str) -> Path | None:
    """识别本服务的白名单字体资源 URL，直接从本地 static/fonts 读取，避免误打对象存储。"""
    file_name = _object_name_from_base_url(url, settings.pdf_base_url, "api/files/font-assets")
    if not file_name or "/" in file_name or "\\" in file_name or ".." in file_name:
        return None
    if file_name not in ALLOWED_FONT_FILES:
        return None
    fonts_dir = (settings.backend_root / "app" / "static" / "fonts").resolve()
    file_path = (fonts_dir / file_name).resolve()
    if not file_path.is_relative_to(fonts_dir) or not file_path.is_file():
        return None
    return file_path


def _fetch_public_asset_bytes(url: str) -> tuple[bytes, str] | None:
    """在 Python 侧受控拉取公网静态资源：禁 302 跳转、限大小与类型，防重定向 SSRF。"""
    if not _is_renderable_asset(url):
        return None
    deadline = time.monotonic() + PDF_RESOURCE_TIMEOUT * 2
    try:
        with httpx.Client(timeout=PDF_RESOURCE_TIMEOUT, follow_redirects=False) as client:
            with client.stream("GET", url) as response:
                if response.status_code != 200:
                    return None
                content_type = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                if content_type and not content_type.startswith(_ALLOWED_EXTERNAL_MIME_PREFIXES):
                    return None
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    if time.monotonic() > deadline:
                        logger.warning("PDF 渲染拉取外部资源超时（超过总时长上限）")
                        return None
                    total += len(chunk)
                    if total > _MAX_EXTERNAL_ASSET_BYTES:
                        return None
                    chunks.append(chunk)
                return b"".join(chunks), content_type or "application/octet-stream"
    except Exception:
        logger.warning("PDF 渲染拉取外部资源失败", exc_info=True)
        return None


def _pdf_url_fetcher(url: str):
    font_path = _local_font_asset_path(url)
    if font_path is not None:
        return {"string": font_path.read_bytes(), "mime_type": "font/woff2", "redirected_url": url}
    object_name = _get_uploaded_object_name(url)
    if object_name:
        if not is_allowed_object_name(object_name) or is_private_object_name(object_name):
            logger.warning("PDF 渲染拒绝读取非公开或非法对象：%s", object_name)
            return _blank_image(url)
        try:
            content, content_type = read_uploaded_file(object_name)
            return {"string": content, "mime_type": content_type, "redirected_url": url}
        except Exception:
            # 这里不能再兜回真实请求：pdf_base_url 常是内网地址，读失败就发请求
            # 等于把 SSRF 从另一个口子放回来。
            logger.warning("PDF 渲染读取上传对象失败：%s", object_name, exc_info=True)
            return _blank_image(url)
    scheme = urlparse((url or "").strip()).scheme
    if scheme in _OFFLINE_SCHEMES:
        _, default_url_fetcher = _get_weasyprint()
        return _fetch_external_url(url, default_url_fetcher)
    fetched = _fetch_public_asset_bytes(url)
    if fetched is None:
        return _blank_image(url)
    content, content_type = fetched
    return {"string": content, "mime_type": content_type, "redirected_url": url}


def _fulfill_uploaded_file_route(route) -> None:
    url = route.request.url
    font_path = _local_font_asset_path(url)
    if font_path is not None:
        route.fulfill(status=200, body=font_path.read_bytes(), content_type="font/woff2")
        return
    object_name = _get_uploaded_object_name(url)
    if not object_name:
        scheme = urlparse((url or "").strip()).scheme
        if scheme in _OFFLINE_SCHEMES:
            route.continue_()
            return
        fetched = _fetch_public_asset_bytes(url)
        if fetched is not None:
            content, content_type = fetched
            route.fulfill(status=200, body=content, content_type=content_type)
        else:
            _reject_asset(url)
            route.abort()
        return
    if not is_allowed_object_name(object_name) or is_private_object_name(object_name):
        logger.warning("PDF 渲染拒绝读取非公开或非法对象：%s", object_name)
        route.abort()
        return
    try:
        content, content_type = read_uploaded_file(object_name)
        route.fulfill(status=200, body=content, content_type=content_type)
    except Exception:
        logger.warning("PDF 渲染读取上传对象失败：%s", object_name, exc_info=True)
        route.abort()


def _hash_directory(path: Path) -> str:
    digest = hashlib.sha256()
    if not path.exists():
        return ""
    for file_path in sorted(item for item in path.rglob("*") if item.is_file()):
        digest.update(str(file_path.relative_to(path)).encode("utf-8"))
        digest.update(file_path.read_bytes())
    return digest.hexdigest()


@lru_cache(maxsize=1)
def _renderer_signature() -> str:
    digest = hashlib.sha256()
    for path in [
        settings.backend_root / "app" / "templates" / "resume",
    ]:
        digest.update(str(path).encode("utf-8"))
        digest.update(_hash_directory(path).encode("utf-8"))
    return digest.hexdigest()


def _pdf_fingerprint(resume: Union[Resume, ResumeRenderSource], renderer: str) -> str:
    payload = {
        "cache_version": PDF_CACHE_VERSION,
        "pdf_base_url": settings.pdf_base_url,
        "renderer_name": renderer,
        "renderer": _renderer_signature(),
        "resume_data": resume.resume_data,
        "language": resume.language,
        "template_config": resume.template_config,
        "template_id": resume.template_id,
        "weasyprint_version": _package_version("weasyprint"),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _cache_dir() -> Path:
    path = settings.export_path / "pdf_cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def delete_cached_pdfs(resume_id: int) -> None:
    for path in _cache_dir().glob(f"resume_{resume_id}_*.pdf"):
        path.unlink(missing_ok=True)


def _renderer_order() -> list[str]:
    renderer = (settings.pdf_renderer or "chromium").strip().lower()
    if renderer == "auto":
        return ["chromium", "weasyprint"]
    if renderer == "weasyprint":
        return ["weasyprint"]
    return ["chromium"]


def _cache_path(resume: Union[Resume, ResumeRenderSource], renderer: str) -> Path:
    fingerprint = _pdf_fingerprint(resume, renderer)
    return _cache_dir() / f"resume_{resume.id}_{renderer}_{fingerprint}.pdf"


def _cleanup_old_cached_pdfs(resume_id: int, keep_path: Path) -> None:
    for path in _cache_dir().glob(f"resume_{resume_id}_*.pdf"):
        if path != keep_path:
            path.unlink(missing_ok=True)


def _render_pdf_with_weasyprint(html: str, file_path: Path) -> None:
    HTML, _ = _get_weasyprint()
    HTML(string=html, base_url=settings.pdf_base_url, url_fetcher=_pdf_url_fetcher).write_pdf(str(file_path))


# 每渲染一定次数后主动重建常驻 Chromium，防止长时间运行累积内存膨胀。
_CHROMIUM_MAX_RENDERS_PER_BROWSER = 100

_WAIT_ASSETS_JS = f"""async () => {{
    const waitAssets = (async () => {{
        if (document.fonts && document.fonts.ready) {{
            await document.fonts.ready;
        }}
        const imgs = Array.from(document.images || []);
        await Promise.all(imgs.map((img) => {{
            if (img.complete) {{
                return typeof img.decode === "function" ? img.decode().catch(() => undefined) : Promise.resolve();
            }}
            return new Promise((resolve) => {{
                img.addEventListener("load", resolve, {{ once: true }});
                img.addEventListener("error", resolve, {{ once: true }});
            }});
        }}));
    }})();
    const timeoutMs = {PDF_RESOURCE_TIMEOUT * 1000};
    await Promise.race([
        waitAssets,
        new Promise((resolve) => setTimeout(resolve, timeoutMs)),
    ]);
    return true;
}}"""


@dataclass
class _ChromiumRenderJob:
    html: str
    file_path: Path
    done: Event = field(default_factory=Event)
    error: BaseException | None = None
    cancelled: bool = False


def _chromium_launch_options() -> dict:
    options: dict = {
        "headless": True,
        "args": [
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--disable-background-networking",
            "--disable-default-apps",
            "--disable-extensions",
            "--disable-sync",
            "--no-first-run",
        ],
        "timeout": settings.pdf_render_timeout_ms,
    }
    if settings.pdf_chromium_executable_path:
        options["executable_path"] = settings.pdf_chromium_executable_path
    return options


class _ChromiumRenderPool:
    """常驻 Chromium 渲染池（按需拉起、空闲自动回收）。

    Playwright 同步 API 基于 greenlet 绑定线程，不能跨 FastAPI 线程池直接共享同一个
    Browser 实例。这里为每个并发槽位维护一条专用守护线程，线程内复用同一个
    Playwright/Browser，每次渲染仅创建和关闭轻量 BrowserContext；空闲超时后自动关闭
    浏览器释放内存，兼顾导出速度与 2C2G 内存预算。
    """

    def __init__(self, max_workers: int) -> None:
        self._max_workers = max(1, max_workers)
        self._jobs: queue.Queue[_ChromiumRenderJob | None] = queue.Queue()
        self._guard = Lock()
        self._workers: list[Thread] = []
        self._active_jobs = 0
        self._closed = False

    def _ensure_worker_locked(self) -> None:
        self._workers = [t for t in self._workers if t.is_alive()]
        # 仅在在途任务数超过现有 worker 数时才按需扩容，串行场景始终复用首个热实例。
        if self._active_jobs > len(self._workers) and len(self._workers) < self._max_workers:
            worker = Thread(
                target=self._worker_loop,
                name=f"chromium-pdf-worker-{len(self._workers) + 1}",
                daemon=True,
            )
            worker.start()
            self._workers.append(worker)

    def submit(self, html: str, file_path: Path) -> None:
        job = _ChromiumRenderJob(html=html, file_path=file_path)
        with self._guard:
            if self._closed:
                raise AppException("PDF 渲染服务正在关闭，请稍后重试", 503)
            self._active_jobs += 1
            self._ensure_worker_locked()
            self._jobs.put(job)
        # 兜底等待超时：即使 Chromium 底层 IPC 挂死未触发 Playwright 内部超时，也必须释放信号量与简历锁。
        wait_timeout = max(10.0, (settings.pdf_render_timeout_ms / 1000.0) * 2.0 + 10.0)
        try:
            finished = job.done.wait(timeout=wait_timeout)
            if not finished:
                job.cancelled = True
                raise TimeoutError(f"Chromium PDF 渲染等待超时（>{wait_timeout:.0f}s）")
        finally:
            with self._guard:
                self._active_jobs = max(0, self._active_jobs - 1)
        if job.error is not None:
            raise job.error

    def shutdown(self, timeout: float = 5.0) -> None:
        with self._guard:
            self._closed = True
            alive = [t for t in self._workers if t.is_alive()]
            for _ in alive:
                self._jobs.put(None)
            self._workers = []
        for worker in alive:
            worker.join(timeout=timeout)

    def _render_on_browser(self, browser, html: str, file_path: Path) -> None:
        t0 = time.perf_counter()
        context = browser.new_context(viewport={"width": 1280, "height": 1800})
        try:
            page = context.new_page()
            page.set_default_timeout(settings.pdf_render_timeout_ms)
            page.route("**/*", _fulfill_uploaded_file_route)
            # 先切换 print 媒体再写入 HTML，避免先按 screen 布局再切换 print 触发二次重排。
            page.emulate_media(media="print")
            # 去掉 wait_for_load_state("networkidle")（强制空等 500ms），改为等 load + 字体与图片就绪。
            t_set = time.perf_counter()
            page.set_content(html, wait_until="load", timeout=settings.pdf_render_timeout_ms)
            t_assets = time.perf_counter()
            page.evaluate(_WAIT_ASSETS_JS)
            t_pdf = time.perf_counter()
            # 使用 Chromium 原生 CSS @page 分页流（不传 margin，避免覆盖 @page / @page :first 页边距），
            # 保证多页 PDF 文本层零重复、可被 ATS 与 Ctrl+A 准确解析。
            page.pdf(
                path=str(file_path),
                format="A4",
                print_background=True,
                prefer_css_page_size=True,
            )
            t_done = time.perf_counter()
            logger.info(
                "Chromium PDF 渲染完成：context_ms=%d set_content_ms=%d assets_ms=%d pdf_ms=%d total_ms=%d",
                int((t_set - t0) * 1000),
                int((t_assets - t_set) * 1000),
                int((t_pdf - t_assets) * 1000),
                int((t_done - t_pdf) * 1000),
                int((t_done - t0) * 1000),
            )
        finally:
            try:
                context.close()
            except Exception:
                # 浏览器崩溃时 close() 也会抛错，吞掉以免覆盖原始渲染异常。
                logger.debug("关闭 Chromium BrowserContext 失败", exc_info=True)

    def _worker_loop(self) -> None:
        playwright = None
        browser = None
        launch_key: tuple[str, int] | None = None
        renders_since_launch = 0

        def close_browser() -> None:
            nonlocal playwright, browser, launch_key, renders_since_launch
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    logger.debug("关闭常驻 Chromium 失败", exc_info=True)
                browser = None
            if playwright is not None:
                try:
                    playwright.stop()
                except Exception:
                    logger.debug("停止 Playwright driver 失败", exc_info=True)
                playwright = None
            launch_key = None
            renders_since_launch = 0

        def ensure_browser():
            nonlocal playwright, browser, launch_key, renders_since_launch
            try:
                from playwright.sync_api import sync_playwright
            except ImportError as exc:
                raise RuntimeError("Playwright is not installed") from exc

            desired_key = (settings.pdf_chromium_executable_path or "", settings.pdf_render_timeout_ms)
            need_restart = (
                browser is None
                or launch_key != desired_key
                or renders_since_launch >= _CHROMIUM_MAX_RENDERS_PER_BROWSER
                or not browser.is_connected()
            )
            if need_restart:
                t_launch = time.perf_counter()
                close_browser()
                playwright = sync_playwright().start()
                try:
                    browser = playwright.chromium.launch(**_chromium_launch_options())
                except Exception:
                    close_browser()
                    raise
                launch_key = desired_key
                renders_since_launch = 0
                logger.info("常驻 Chromium 冷启动完成：launch_ms=%d", int((time.perf_counter() - t_launch) * 1000))
            return browser, not need_restart

        try:
            while True:
                idle_timeout = float(settings.pdf_chromium_idle_timeout_seconds)
                wait_timeout = idle_timeout if (browser is not None and idle_timeout > 0) else None
                try:
                    job = self._jobs.get(timeout=wait_timeout)
                except queue.Empty:
                    logger.info("常驻 Chromium 空闲超过 %ss，自动关闭以释放内存", int(idle_timeout))
                    close_browser()
                    continue

                if job is None:
                    break
                if job.cancelled:
                    job.done.set()
                    continue

                try:
                    current_browser, reused = ensure_browser()
                    try:
                        self._render_on_browser(current_browser, job.html, job.file_path)
                    except Exception as exc:
                        # 仅在复用了旧浏览器且非超时错误（如浏览器崩溃/断连）时重建并重试一次，
                        # 避免新启动浏览器或超时场景白白重跑一遍。
                        is_timeout = isinstance(exc, TimeoutError) or type(exc).__name__ == "TimeoutError"
                        if not reused or is_timeout:
                            if not reused or not current_browser.is_connected():
                                close_browser()
                            raise
                        logger.warning("复用 Chromium 渲染失败，正在重建浏览器重试", exc_info=True)
                        close_browser()
                        current_browser, _ = ensure_browser()
                        self._render_on_browser(current_browser, job.html, job.file_path)
                    renders_since_launch += 1
                    if settings.pdf_chromium_idle_timeout_seconds <= 0:
                        close_browser()
                except BaseException as exc:
                    job.error = exc
                finally:
                    job.done.set()
        finally:
            close_browser()


_CHROMIUM_POOL = _ChromiumRenderPool(settings.pdf_render_concurrency)


def shutdown_pdf_renderer() -> None:
    """释放常驻 Chromium 进程（应用退出或测试清理时调用）。"""
    _CHROMIUM_POOL.shutdown()


atexit.register(shutdown_pdf_renderer)


def _render_pdf_with_chromium(html: str, file_path: Path) -> None:
    if not _CHROMIUM_RENDER_SEMAPHORE.acquire(timeout=PDF_SEMAPHORE_WAIT_TIMEOUT_SECONDS):
        raise AppException("当前 PDF 导出服务繁忙，请稍后再试", 503)
    try:
        _CHROMIUM_POOL.submit(html, file_path)
    finally:
        _CHROMIUM_RENDER_SEMAPHORE.release()


def _render_pdf_file(renderer: str, html: str, file_path: Path) -> None:
    if renderer == "chromium":
        _render_pdf_with_chromium(html, file_path)
    else:
        _render_pdf_with_weasyprint(html, file_path)


@dataclass(frozen=True)
class ResumeRenderSource:
    """渲染所需的最小字段快照。

    渲染（Chromium 5–60s）期间不能占着数据库连接：请求级 Session 的只读事务
    会一直持有连接直到请求结束，15 个并发导出就能把连接池占满、全站排队
    （RF-053）。调用方先用 ``from_resume`` 取快照，再 ``db.rollback()`` 结束
    只读事务把连接还回池里，渲染阶段就与连接无关了。
    """

    id: int
    resume_data: dict
    template_id: str
    template_config: dict | None
    language: str

    @classmethod
    def from_resume(cls, resume: Resume) -> "ResumeRenderSource":
        return cls(
            id=resume.id,
            resume_data=resume.resume_data,
            template_id=resume.template_id,
            template_config=resume.template_config,
            language=resume.language,
        )


def _render_source(resume: Union[Resume, ResumeRenderSource]) -> ResumeRenderSource:
    if isinstance(resume, ResumeRenderSource):
        return resume
    return ResumeRenderSource.from_resume(resume)


def _touch_cached_pdf(file_path: Path) -> None:
    """命中缓存时顺手刷新 mtime，使热门简历缓存不被 30 天清扫器误淘汰。"""
    try:
        os.utime(file_path, None)
    except OSError:
        pass


def get_pdf_path(resume: Union[Resume, ResumeRenderSource]) -> Path:
    # 只读快照字段：渲染期间不再回表，也就不再释放/重借连接。
    source = _render_source(resume)
    candidates = [(renderer, _cache_path(source, renderer)) for renderer in _renderer_order()]
    for _, file_path in candidates:
        if file_path.exists() and file_path.stat().st_size > 0:
            _touch_cached_pdf(file_path)
            return file_path

    lock_key = f"resume-{source.id}"
    with _pdf_lock(lock_key):
        for _, file_path in candidates:
            if file_path.exists() and file_path.stat().st_size > 0:
                _touch_cached_pdf(file_path)
                return file_path

        html = render_resume_html(
            source.resume_data,
            source.template_id,
            source.template_config,
            source.language,
            # PDF 由服务端 Chromium/WeasyPrint 打开，图片与字体必须是绝对地址。
            absolute_assets=True,
        )
        errors = []
        rendered_path: Path | None = None
        rendered_by = ""
        for renderer, file_path in candidates:
            tmp_path = file_path.with_suffix(f".{uuid4().hex}.tmp")
            try:
                _render_pdf_file(renderer, html, tmp_path)
                tmp_path.replace(file_path)
                rendered_path = file_path
                rendered_by = renderer
                break
            except AppException:
                raise
            except Exception as exc:
                logger.warning("PDF 渲染器 %s 执行失败", renderer, exc_info=True)
                errors.append(f"{renderer}: {exc}")
            finally:
                tmp_path.unlink(missing_ok=True)

        if rendered_path is not None:
            try:
                size_kb = rendered_path.stat().st_size / 1024.0
            except OSError:
                size_kb = -1.0
            logger.info("PDF 生成完成：resume_id=%s renderer=%s size_kb=%.1f", source.id, rendered_by, size_kb)
            try:
                _cleanup_old_cached_pdfs(source.id, rendered_path)
            except OSError:
                logger.warning("清理旧 PDF 缓存失败：resume_id=%s", source.id, exc_info=True)
            return rendered_path

    detail = "PDF 生成失败，请稍后重试" if settings.is_production else f"PDF 生成失败：{'；'.join(errors)}"
    raise HTTPException(status_code=500, detail=detail)


def export_pdf(db: Session, user_id: int, resume: Resume) -> Path:
    # 渲染前先结束只读事务：`get_resume` 的 SELECT 已经把连接借出来了，而
    # Chromium 渲染要 5–60s。这段时间里连接一直挂在池外，并发导出会把池打满、
    # 全站接口跟着排队（RF-053）。快照到手后立刻 rollback 归还连接，渲染完
    # 再用一条短事务写导出流水。
    source = _render_source(resume)
    db.rollback()
    file_path = get_pdf_path(source)
    db.add(
        ExportRecord(
            user_id=user_id,
            resume_id=source.id,
            file_type="pdf",
            file_name=file_path.name,
            file_path=str(file_path),
            status="success",
        )
    )
    db.commit()
    return file_path
