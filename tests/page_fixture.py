"""Shared Playwright browser pool and disposable app-page fixture for tests."""
import atexit
import contextlib
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
except ImportError:  # pragma: no cover
    class PlaywrightError(Exception):
        pass

    sync_playwright = None

from tests.test_gui import RATE, SONG, sine
from vulturetracker import agent, gui, server
from vulturetracker.wavload import write_wav

skip_without_playwright = unittest.skipIf(sync_playwright is None, "playwright not installed")

_PW = None
_BROWSERS = {}


def close_browsers():
    """Close any cached Playwright Chromium instances and stop Playwright at exit."""
    global _PW
    for browser in list(_BROWSERS.values()):
        try:
            browser.close()
        except Exception:
            pass
    _BROWSERS.clear()
    if _PW is not None:
        try:
            _PW.stop()
        except Exception:
            pass
        _PW = None


atexit.register(close_browsers)


def get_browser(*, muted=False):
    """Return a connected process-shared Chromium browser for `(muted, headed, executable)`."""
    global _PW
    if sync_playwright is None:
        raise unittest.SkipTest("playwright not installed")
    headed = os.environ.get("VT_HEADED") == "1"
    exe = os.environ.get("VT_CHROMIUM") or None
    key = (bool(muted), headed, exe)
    browser = _BROWSERS.get(key)
    if browser is not None:
        try:
            if browser.is_connected():
                return browser
        except Exception:
            pass
        _BROWSERS.pop(key, None)
    if _PW is None:
        _PW = sync_playwright().start()
    options = {}
    if exe:
        options["executable_path"] = exe
    if muted:
        options["args"] = ["--mute-audio"]
    if headed:
        options["headless"] = False
    try:
        browser = _PW.chromium.launch(**options)
    except PlaywrightError as e:
        raise unittest.SkipTest(f"no browser to drive the page with: {str(e).splitlines()[0]}")
    _BROWSERS[key] = browser
    return browser


@contextlib.contextmanager
def browser_context(*, muted=False, **context_kwargs):
    """Yield an isolated BrowserContext on the shared Chromium instance and close it afterwards."""
    browser = get_browser(muted=muted)
    context = browser.new_context(**context_kwargs)
    try:
        yield context
    finally:
        try:
            context.close()
        except Exception:
            pass


def drain_state(state, timeout=15.0):
    """Wait for a closed State's background render jobs to finish before removing its temp dir."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not state.jobs.qsize() and not any(
            r["status"] in ("queued", "rendering") for r in state.renders.values()
        ):
            break
        time.sleep(0.02)


@contextlib.contextmanager
def open_page(
    text=SONG,
    width=1400,
    height=900,
    *,
    muted=False,
    token_in_url=True,
    extra_http_headers=None,
    permissions=None,
    patch_agent=False,
    extra_files=None,
    a_root_note=None,
    wait_for="typeof S !== 'undefined' && S && S.song && S.song.facts",
    clear_storage=("uiscale", "faustcode"),
    check_errors=True,
    sine_fn=None,
):
    """Yield `(page, state, folder)` for a disposable song served on loopback."""
    _sine = sine if sine_fn is None else sine_fn
    with contextlib.ExitStack() as stack:
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(mock.patch.object(gui, "remember_song"))
        if patch_agent:
            stack.enter_context(mock.patch.object(agent, "settings_path", lambda: Path(tmp) / "agent.json"))
        d = Path(tmp)
        a_kwargs = {"root_note": a_root_note} if a_root_note is not None else {}
        write_wav(d / "a.wav", RATE, [_sine(440)], **a_kwargs)
        write_wav(d / "b.wav", RATE, [_sine(880)])
        if callable(extra_files):
            extra_files(d)
        elif extra_files:
            for rel, content in extra_files.items():
                target = d / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content if isinstance(content, (bytes, bytearray)) else content.encode("utf-8"))
        (d / "song.yaml").write_bytes(text.encode("utf-8"))
        old_state = server.Handler.state
        st = server.Handler.state = gui.State(d / "song.yaml")
        srv = server._Server(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        errors = []
        try:
            ctx_kwargs = {"viewport": {"width": width, "height": height}}
            headers = dict(extra_http_headers or {})
            if not token_in_url:
                headers.setdefault("X-VT-Token", srv.token)
            if headers:
                ctx_kwargs["extra_http_headers"] = headers
            origin = f"http://127.0.0.1:{srv.server_address[1]}"
            with browser_context(muted=muted, **ctx_kwargs) as context:
                if permissions:
                    context.grant_permissions(list(permissions), origin=origin)
                page = context.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)))
                url = f"{origin}/?token={srv.token}" if token_in_url else f"{origin}/"
                page.goto(url)
                if wait_for:
                    page.wait_for_function(wait_for)
                if clear_storage:
                    page.evaluate(
                        "keys => keys.forEach(k => localStorage.removeItem(k))",
                        list(clear_storage),
                    )
                yield page, server.Handler.state, d
            if check_errors and errors:
                raise AssertionError(f"unexpected pageerror(s): {errors}")
        finally:
            srv.shutdown()
            srv.server_close()
            states = {s for s in (st, server.Handler.state) if s is not None}
            server.Handler.state = old_state
            for s in states:
                s.close()
                drain_state(s, timeout=10.0)
