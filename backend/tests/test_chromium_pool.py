"""常驻 Chromium 渲染池（_ChromiumRenderPool）行为单测。"""
from __future__ import annotations

import sys
import time
import types
from pathlib import Path

import pytest

from app.core.config import settings
from app.core.exceptions import AppException
from app.services import pdf_export_service


class _FakePage:
    def __init__(self, *, fail_once_state: dict | None = None) -> None:
        self._fail_once_state = fail_once_state
        self.wait_for_load_state_called = False

    def set_default_timeout(self, _timeout: int) -> None:
        pass

    def route(self, _pattern: str, _handler) -> None:
        pass

    def set_content(self, _html: str, **_kwargs) -> None:
        pass

    def wait_for_load_state(self, *_args, **_kwargs) -> None:
        self.wait_for_load_state_called = True

    def emulate_media(self, **_kwargs) -> None:
        pass

    def evaluate(self, _script: str):
        if self._fail_once_state and self._fail_once_state.get("fail_next"):
            self._fail_once_state["fail_next"] = False
            exc = self._fail_once_state.get("error") or RuntimeError("browser crashed mid-render")
            raise exc
        return True

    def pdf(self, *, path: str, **_kwargs) -> None:
        Path(path).write_bytes(b"%PDF-1.4 fake")


class _FakeContext:
    def __init__(self, tracker: dict, fail_once_state: dict | None = None) -> None:
        self._tracker = tracker
        self._fail_once_state = fail_once_state
        self._tracker["contexts_opened"] += 1

    def new_page(self) -> _FakePage:
        return _FakePage(fail_once_state=self._fail_once_state)

    def close(self) -> None:
        self._tracker["contexts_closed"] += 1
        if self._fail_once_state and self._fail_once_state.get("fail_close"):
            raise RuntimeError("context close error should not mask original")


class _FakeBrowser:
    def __init__(self, tracker: dict, fail_once_state: dict | None = None) -> None:
        self._tracker = tracker
        self._fail_once_state = fail_once_state
        self._connected = True

    def is_connected(self) -> bool:
        return self._connected

    def new_context(self, **_kwargs) -> _FakeContext:
        return _FakeContext(self._tracker, self._fail_once_state)

    def close(self) -> None:
        if self._connected:
            self._connected = False
            self._tracker["browsers_closed"] += 1


def _install_fake_playwright(monkeypatch, tracker: dict, fail_once_state: dict | None = None) -> None:
    class _FakeChromium:
        def launch(self, **_kwargs) -> _FakeBrowser:
            tracker["launches"] += 1
            return _FakeBrowser(tracker, fail_once_state)

    class _FakePlaywright:
        def __init__(self) -> None:
            self.chromium = _FakeChromium()

        def stop(self) -> None:
            tracker["playwright_stops"] += 1

    class _FakeStarter:
        def start(self) -> _FakePlaywright:
            tracker["playwright_starts"] += 1
            return _FakePlaywright()

    fake_pkg = types.ModuleType("playwright")
    fake_sync = types.ModuleType("playwright.sync_api")
    fake_sync.sync_playwright = lambda: _FakeStarter()
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync)


def test_chromium_pool_reuses_browser_and_closes_on_idle(monkeypatch, tmp_path: Path):
    tracker = {
        "launches": 0,
        "browsers_closed": 0,
        "contexts_opened": 0,
        "contexts_closed": 0,
        "playwright_starts": 0,
        "playwright_stops": 0,
    }
    _install_fake_playwright(monkeypatch, tracker)
    monkeypatch.setattr(settings, "pdf_chromium_idle_timeout_seconds", 1)

    pool = pdf_export_service._ChromiumRenderPool(max_workers=1)
    try:
        out1 = tmp_path / "a.pdf"
        out2 = tmp_path / "b.pdf"
        pool.submit("<html><body>1</body></html>", out1)
        pool.submit("<html><body>2</body></html>", out2)

        assert out1.read_bytes().startswith(b"%PDF-")
        assert out2.read_bytes().startswith(b"%PDF-")
        # 两次渲染共享同一个常驻浏览器，但各自隔离并关闭 BrowserContext。
        assert tracker["launches"] == 1
        assert tracker["contexts_opened"] == 2
        assert tracker["contexts_closed"] == 2
        assert tracker["browsers_closed"] == 0

        # 空闲超过 1s 后自动关闭浏览器释放内存。
        deadline = time.monotonic() + 3.0
        while tracker["browsers_closed"] == 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert tracker["browsers_closed"] == 1
        assert tracker["playwright_stops"] == 1
    finally:
        pool.shutdown()


def test_chromium_pool_recovers_when_reused_browser_crashes(monkeypatch, tmp_path: Path):
    tracker = {
        "launches": 0,
        "browsers_closed": 0,
        "contexts_opened": 0,
        "contexts_closed": 0,
        "playwright_starts": 0,
        "playwright_stops": 0,
    }
    fail_once_state = {"fail_next": False}
    _install_fake_playwright(monkeypatch, tracker, fail_once_state)
    monkeypatch.setattr(settings, "pdf_chromium_idle_timeout_seconds", 60)

    pool = pdf_export_service._ChromiumRenderPool(max_workers=1)
    try:
        out1 = tmp_path / "first.pdf"
        out2 = tmp_path / "second.pdf"
        pool.submit("<html><body>ok</body></html>", out1)
        assert tracker["launches"] == 1

        # 模拟复用浏览器在第二次渲染中途崩溃：应自动销毁旧实例并重建重试成功。
        fail_once_state["fail_next"] = True
        pool.submit("<html><body>retry</body></html>", out2)

        assert out2.read_bytes().startswith(b"%PDF-")
        assert tracker["launches"] == 2
        assert tracker["browsers_closed"] == 1
    finally:
        pool.shutdown()
        assert tracker["browsers_closed"] == 2


def test_chromium_pool_closes_immediately_when_idle_timeout_is_zero(monkeypatch, tmp_path: Path):
    tracker = {
        "launches": 0,
        "browsers_closed": 0,
        "contexts_opened": 0,
        "contexts_closed": 0,
        "playwright_starts": 0,
        "playwright_stops": 0,
    }
    _install_fake_playwright(monkeypatch, tracker)
    monkeypatch.setattr(settings, "pdf_chromium_idle_timeout_seconds", 0)

    pool = pdf_export_service._ChromiumRenderPool(max_workers=1)
    try:
        pool.submit("<html><body>1</body></html>", tmp_path / "1.pdf")
        pool.submit("<html><body>2</body></html>", tmp_path / "2.pdf")
        assert tracker["launches"] == 2
        assert tracker["browsers_closed"] == 2
        assert tracker["playwright_stops"] == 2
    finally:
        pool.shutdown()


def test_chromium_pool_restarts_at_max_renders_and_does_not_retry_fresh_browser(monkeypatch, tmp_path: Path):
    tracker = {
        "launches": 0,
        "browsers_closed": 0,
        "contexts_opened": 0,
        "contexts_closed": 0,
        "playwright_starts": 0,
        "playwright_stops": 0,
    }
    fail_once_state: dict = {"fail_next": False, "fail_close": True}
    _install_fake_playwright(monkeypatch, tracker, fail_once_state)
    monkeypatch.setattr(settings, "pdf_chromium_idle_timeout_seconds", 60)
    monkeypatch.setattr(pdf_export_service, "_CHROMIUM_MAX_RENDERS_PER_BROWSER", 1)

    pool = pdf_export_service._ChromiumRenderPool(max_workers=1)
    try:
        pool.submit("<html><body>1</body></html>", tmp_path / "1.pdf")
        assert tracker["launches"] == 1

        # 第 2 次渲染因达到上限会先重建全新浏览器，此时失败不应误判为 reused 并重跑，
        # 且 context.close() 抛错不应覆盖原始渲染异常。
        fail_once_state["fail_next"] = True
        with pytest.raises(RuntimeError, match="browser crashed mid-render"):
            pool.submit("<html><body>2</body></html>", tmp_path / "2.pdf")
        assert tracker["launches"] == 2
    finally:
        pool.shutdown()


def test_chromium_pool_does_not_retry_timeout_and_rejects_after_shutdown(monkeypatch, tmp_path: Path):
    tracker = {
        "launches": 0,
        "browsers_closed": 0,
        "contexts_opened": 0,
        "contexts_closed": 0,
        "playwright_starts": 0,
        "playwright_stops": 0,
    }
    fail_once_state: dict = {"fail_next": False, "error": TimeoutError("render timed out")}
    _install_fake_playwright(monkeypatch, tracker, fail_once_state)
    monkeypatch.setattr(settings, "pdf_chromium_idle_timeout_seconds", 60)

    pool = pdf_export_service._ChromiumRenderPool(max_workers=1)
    try:
        pool.submit("<html><body>1</body></html>", tmp_path / "1.pdf")
        assert tracker["launches"] == 1

        # 复用浏览器发生超时错误时，不应重建浏览器白白重跑一遍。
        fail_once_state["fail_next"] = True
        with pytest.raises(TimeoutError, match="render timed out"):
            pool.submit("<html><body>2</body></html>", tmp_path / "2.pdf")
        assert tracker["launches"] == 1
    finally:
        pool.shutdown()

    with pytest.raises(AppException):
        pool.submit("<html><body>after-shutdown</body></html>", tmp_path / "3.pdf")
