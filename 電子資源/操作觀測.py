"""電子資源操作的時間軸；不保存帳密、Cookie、頁面本文或網址參數。"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from functools import wraps
import json
from pathlib import Path
import time
from urllib.parse import urlsplit, urlunsplit


ACTIVE = ContextVar("resource_operation_trace", default=None)


def clean_url(value: str) -> str:
    parts = urlsplit(value)
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


class OperationTrace:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("", encoding="utf-8")
        self.started = time.perf_counter()
        self.counts = Counter()
        self.durations = {}
        self.last_click = None

    def emit(self, event: str, **fields):
        record = {"at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="milliseconds"),
                  "elapsed_s": round(time.perf_counter() - self.started, 3), "event": event, **fields}
        self.counts[event] += 1
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        if event in ("operation_end", "operation_error", "recovery", "wait_timeout"):
            print("[OBS] " + json.dumps(record, ensure_ascii=False), flush=True)

    def save_summary(self):
        summary = {"elapsed_s": round(time.perf_counter() - self.started, 3),
                   "counts": dict(self.counts), "operations": self.durations}
        self.path.with_suffix(".summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary


def event(name: str, **fields):
    trace = ACTIVE.get()
    if trace is not None:
        trace.emit(name, **fields)


def observed(name: str):
    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            with operation(name):
                return function(*args, **kwargs)
        return wrapped
    return decorate


@contextmanager
def operation(name: str, **fields):
    trace = ACTIVE.get()
    start = time.perf_counter()
    event("operation_start", operation=name, **fields)
    try:
        yield
    except Exception as exc:
        event("operation_error", operation=name, duration_s=round(time.perf_counter()-start, 3),
              error_type=type(exc).__name__, **fields)
        raise
    else:
        duration = round(time.perf_counter()-start, 3)
        if trace is not None:
            trace.durations.setdefault(name, []).append(duration)
        event("operation_end", operation=name, duration_s=duration, **fields)


@contextmanager
def click_event(description: str, method: str = "native"):
    trace = ACTIVE.get()
    now = time.perf_counter()
    interval = None
    if trace is not None:
        interval = None if trace.last_click is None else round(now - trace.last_click, 3)
        trace.last_click = now
    event("click", description=description, method=method, interval_s=interval)
    with operation("點擊", description=description, method=method):
        yield
