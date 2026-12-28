"""執行圖書館及電子資源測試，分三則回報 LINE。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Event, Timer
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from 電子資源 import 錯誤清單
from 電子資源.連線結果 import MANUAL_TEST, manual_test_required, normalize_manual_result

LINE_CONFIG = ROOT / "config" / "line.local.json"
REPORT_DIR = ROOT / ".local" / "reports"
LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"
LINE_BROADCAST_URL = "https://api.line.me/v2/bot/message/broadcast"
USER_ID_PATTERN = re.compile(r"U[0-9a-f]{32}")
LIMIT = 5000
TAIPEI_TIMEZONE = timezone(timedelta(hours=8))
EMOJI_PATTERN = re.compile(r"[\U0001F000-\U0001FAFF\u2300-\u23FF\u2600-\u27BF\ufe0f\u200d\u20e3]")
SUITES = (
    ("館藏查詢", "館藏查詢.py", "https://aulib.asia.edu.tw/webpac/search.cfm"),
    ("網路書店推薦", "網路書店推薦.py", "https://aulib.asia.edu.tw/webpac/recommend_book.cfm"),
    ("我的書房", "我的書房.py", "https://aulib.asia.edu.tw/webpac/shelf_user.cfm"),
    ("新書輪播", "新書輪播.py", "https://aulib.asia.edu.tw/webpac/search.cfm"),
    ("電子資源列表", "列表檢測.py", "https://erm.asia.edu.tw/user/login/"),
)
SUITE_REPORT_LABELS = dict(zip((suite[0] for suite in SUITES),
                              (("1-1", "關鍵字"), ("1-2", "網路書店推薦"), ("1-3", "我的書房"),
                               ("1-4", "新書輪播"), ("2-1", "資源列表"))))
ELECTRONIC_LOGIN_SUITE = ("電子資源登入", "登入檢測.py", "https://erm.asia.edu.tw/user/login/")
SUITE_RUNTIME_LIMITS = {"館藏查詢": 720, "網路書店推薦": 1080, "我的書房": 300, "新書輪播": 180,
                        "電子資源列表": 1800}
DEFAULT_TIMEOUT = 180


@contextmanager
def execution_lock(path: Path):
    """跨 GUI、命令列及排程互斥；程序退出後由作業系統釋放。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as file:
        if path.stat().st_size == 0:
            file.write(b"0")
            file.flush()
        file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("已有檢測正在執行，請待該次完成後再啟動，避免同時查詢增加平台負載") from exc
        try:
            yield
        finally:
            file.seek(0)
            if os.name == "nt":
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(file.fileno(), fcntl.LOCK_UN)


def save_combined_report(path: Path, runs: list[dict]) -> None:
    """每項完成即保存；中斷或寫入失敗仍保留前一次完整 JSON。"""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".tmp",
                                         prefix="report_", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            json.dump(runs, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def suite_runtime_limit(name: str, timeout: int) -> int:
    if name == "網路書店推薦":
        # 中英文查詢各共用 timeout；另留六筆詳情及登入、啟動的有界預算。
        return max(SUITE_RUNTIME_LIMITS[name], 2 * timeout + 720)
    if name in ("我的書房", "電子資源列表"):
        return max(SUITE_RUNTIME_LIMITS[name], 2 * timeout + 120)
    return SUITE_RUNTIME_LIMITS[name]

def load_line_config(path: Path = LINE_CONFIG, *, broadcast: bool = False) -> tuple[str, str | None]:
    settings = {}
    if path.exists():
        try:
            settings = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise RuntimeError("LINE 設定檔無法讀取") from exc
        if not isinstance(settings, dict):
            raise RuntimeError("LINE 設定檔必須是 JSON 物件")
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN") or settings.get("channel_access_token")
    user_id = os.environ.get("LINE_USER_ID") or settings.get("user_id")
    if not isinstance(token, str) or not token.strip():
        raise RuntimeError("缺少 LINE Channel access token")
    if not broadcast and (not isinstance(user_id, str) or not USER_ID_PATTERN.fullmatch(user_id.strip())):
        raise RuntimeError("缺少有效的 LINE User ID")
    return token.strip(), None if broadcast else user_id.strip()

def send_line_messages(token: str, user_id: str | None, messages: list[str], *, broadcast: bool = False) -> None:
    if not 1 <= len(messages) <= 5 or any(message_length(m) > LIMIT for m in messages):
        raise RuntimeError("LINE 訊息超過筆數或長度限制")
    body = {"messages": [{"type": "text", "text": m} for m in messages]}
    if not broadcast:
        if not isinstance(user_id, str) or not USER_ID_PATTERN.fullmatch(user_id):
            raise RuntimeError("缺少有效的 LINE User ID")
        body["to"] = user_id
    request = Request(LINE_BROADCAST_URL if broadcast else LINE_PUSH_URL,
                      data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(request, timeout=30) as response:
            if response.status != 200:
                raise RuntimeError(f"LINE API 回傳 HTTP {response.status}")
    except HTTPError as exc:
        raise RuntimeError(f"LINE API 回傳 HTTP {exc.code}；請檢查 token 與訊息額度") from None
    except (URLError, TimeoutError):
        raise RuntimeError("無法連線至 LINE API") from None

def safe_url(value: object, fallback: str) -> str:
    if isinstance(value, str):
        parsed = urlsplit(value)
        if parsed.scheme == "https" and parsed.hostname in ("aulib.asia.edu.tw", "erm.asia.edu.tw") and not parsed.username:
            return value
    return fallback

def short(value: object, limit: int = 90) -> str:
    value = " ".join(str(value or "").split())
    return value[:limit] + ("…" if len(value) > limit else "")

def line_text(value: object) -> str:
    """清理網站欄位；回報本身的編號與狀態圖示保留。"""
    return EMOJI_PATTERN.sub("", re.sub(r"https?://\S+", "（網址已省略）", str(value if value is not None else "")))


def message_length(message: str) -> int:
    return len(message.encode("utf-16-le")) // 2


def connection_comment(item: dict) -> str:
    """驗證受阻只顯示需要人工測試，其餘結果保留狀態及簡短註解。"""
    if manual_test_required(item):
        return MANUAL_TEST
    status = short(item.get("status") or "未取得狀態", 80)
    if item.get("success"):
        conditions = {"資源登入未完成": "仍需資源登入",
                      "目的頁沒有可讀內容": "目的頁沒有可讀內容"}
        condition = conditions.get(item.get("page_condition"))
        note = f"連線成功；{condition}" if condition else "連線成功"
        return f"{status} ({note})" if status.startswith("HTTP ") else "HTTP 狀態未取得 (頁面已載入)"
    http = item.get("http_status")
    if (status == "資源登入未完成"
            and isinstance(http, (int, float)) and 100 <= http <= 599):
        return f"HTTP {int(http)} ({status}，需人工確認)"
    descriptions = {
        "HTTP 401": "需要登入或身分驗證", "HTTP 403": "拒絕存取", "HTTP 404": "目的頁不存在",
        "HTTP 408": "請求逾時", "HTTP 500": "伺服器內部錯誤",
        "HTTP 502": "閘道錯誤", "HTTP 503": "服務暫時無法使用", "HTTP 504": "閘道連線逾時",
        "平台連線逾時": "等待平台回應逾時", "點擊平台連結後未開啟頁面": "未開啟目的頁",
        "連線後仍停留館內網站": "未連至資源平台", "重新導向至登入頁": "需要登入",
        "目的頁沒有可讀內容": "無法確認頁面內容",
        "資源登入未完成": "等待後仍需登入，請人工確認",
        "目的頁尚未完成載入": "等待後頁面仍未載入完成",
        "目的頁未穩定": "等待後頁面仍持續變動",
    }
    note = descriptions.get(status)
    if note is None:
        network_errors = {"ERR_CONNECTION_REFUSED": "目的伺服器拒絕連線",
                          "ERR_CONNECTION_TIMED_OUT": "連線逾時", "ERR_TIMED_OUT": "連線逾時",
                          "ERR_NAME_NOT_RESOLVED": "無法解析網站位址", "ERR_CERT_": "網站憑證驗證失敗"}
        note = next((description for error, description in network_errors.items() if error in status), None)
    if note is None:
        note = item.get("connection_note") or item.get("reason") or item.get("connection_state")
        if not note or note == status or str(note).strip().rstrip("。") in ("連線成功", "可連線"):
            note = "頁面未正常開啟" if status == "HTTP 200" else "平台未能正常開啟"
    return f"{status} ({short(note, 90).rstrip('。')})"


def normalize(name: str, data: object, code: int, fallback: str) -> list[dict]:
    if not isinstance(data, list) or not data:
        case = {"suite": name, "name": "執行或資料擷取", "passed": False,
                "reason": "未產生完整報告，請查本機紀錄", "url": fallback}
        if name == "電子資源列表":
            case.update(status=MANUAL_TEST, original_reason=case["reason"], reason=MANUAL_TEST,
                        resource_record=False, result_sequence=None)
        return [case]
    cases = []
    for result_sequence, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            continue
        if name == "館藏查詢":
            label = f"{item.get('language', '')} {item.get('word', '')}"
            reason, books = "；".join(item.get("errors") or []), item.get("books", {})
            passed = not reason and all(
                books.get(str(p), {}).get("opened")
                for p in (1, 5, 10))
        elif name == "網路書店推薦":
            label = f"{item.get('language', '')} {item.get('word', '')}"
            reason, books = item.get("error", ""), item.get("books", [])
            passed = not reason and len(books) == 3 and all(b.get("loaded") for b in books)
            if not passed and not reason:
                reason = "；".join(
                    f"第 {book.get('position', '?')} 筆：{book.get('reason') or '推薦按鈕未載入'}"
                    for book in books if not book.get("loaded")
                ) or "推薦書目未完整載入"
        elif name in ("我的書房", "電子資源登入"):
            label, passed = ("登入與我的書房" if name == "我的書房" else "電子資源登入"), bool(item.get("success"))
            reason, books = item.get("reason", ""), []
        elif name == "電子資源列表":
            if not item.get("success") and not item.get("status") and item.get("name") in ("清單或進度檢查", "檢測準備"):
                item = {**item, "status": "操作未完成"}
            item = normalize_manual_result(item)
            label = f"{item.get('category', '')} 第 {item.get('position', '?')} 筆 {item.get('name', '')}"
            passed = bool(item.get("success"))
            reason, books = connection_comment(item), []
        else:
            label = f"{item.get('section', '')} {item.get('name', '未知書名')}"
            reason, books, passed = item.get("reason", ""), [], bool(item.get("success"))
        case = {"suite": name, "name": short(label, 65), "passed": passed,
                "reason": short(reason, 120), "url": safe_url(item.get("url"), fallback)}
        if name == "電子資源列表":
            for field in ("original_status", "original_reason", "original_connection_note"):
                if field in item:
                    case[field] = item[field]
            case.update(category=short(item.get("category"), 30), position=item.get("position", "?"),
                        resource_name=short(item.get("name"), 65),
                        resource_record=錯誤清單.is_resource_result(item), result_sequence=result_sequence)
        if name in ("館藏查詢", "網路書店推薦"):
            case["books"] = []
            for position in (1, 5, 10):
                book = books.get(str(position), {}) if isinstance(books, dict) else next(
                    (b for b in books if b.get("position") == position), {})
                case["books"].append({"position": position,
                                      "name": short(book.get("name"), 45),
                                      "opened": bool(book.get("opened")),
                                      "loaded": bool(book.get("loaded")),
                                      "url": safe_url(book.get("url"), case["url"]),
                                      "reason": short(book.get("reason"), 70)})
        cases.append(case)
    if code != 0 and cases and all(c["passed"] for c in cases):
        cases.append({"suite": name, "name": "程式結束狀態", "passed": False,
                      "reason": "結束碼異常，請查本機紀錄", "url": fallback})
        if name == "電子資源列表":
            cases[-1].update(resource_record=False, result_sequence=None)
    return cases or normalize(name, None, code, fallback)

def suite_command(suite: tuple[str, str, str], *, headless: bool = False, report: Path | None = None,
                 seed: int | None = None, timeout: int = DEFAULT_TIMEOUT, captcha_dialog: bool = False,
                 progress_file: Path | None = None) -> list[str]:
    name, script, _ = suite
    module = f"{'電子資源' if name.startswith('電子資源') else '圖書館.檢測功能'}.{Path(script).stem}"
    cmd = [sys.executable, "-u", "-m", module,
           "--captcha-dialog" if captcha_dialog and name == "電子資源登入" else "--non-interactive"]
    if report is not None:
        cmd += ["--report-json", str(report)]
        if name == "電子資源列表":
            cmd += ["--error-batch", report.stem]
    if progress_file is not None and name == "電子資源列表":
        cmd += ["--progress-file", str(progress_file)]
    if headless:
        cmd.append("--headless")
    if name in ("網路書店推薦", "我的書房", "電子資源列表", "電子資源登入"):
        cmd += ["--timeout", str(timeout)]
    if seed is not None and script in ("館藏查詢.py", "網路書店推薦.py"):
        cmd += ["--seed", str(seed)]
    return cmd


def run_suite(suite: tuple[str, str, str], seed: int | None, timeout: int,
              max_runtime: int, stamp: str, headless: bool = False, *,
              error_list_status: dict | None = None, progress_file: Path | None = None) -> tuple[int, list[dict], Path]:
    name, script, fallback = suite
    stem = f"{stamp}_{Path(script).stem}"
    report = REPORT_DIR / f"{stem}.json"
    log = REPORT_DIR / f"{stem}.log"
    if name == "電子資源列表" and error_list_status is not None:
        error_list_status.clear()
        error_list_status.update(batch=report.stem, saved=False, error="未產生可同步的電子資源報告")
    cmd = suite_command(suite, headless=headless, report=report, seed=seed, timeout=timeout,
                        progress_file=progress_file)
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    connection_error = False
    timed_out = Event()
    try:
        with subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace", bufsize=1) as process:
            def stop_on_timeout() -> None:
                if process.poll() is None:
                    timed_out.set()
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                       capture_output=True, check=False)
                    if process.poll() is None:
                        process.kill()
            timer = Timer(max_runtime, stop_on_timeout)
            timer.start()
            try:
                with log.open("w", encoding="utf-8") as log_file:
                    for line in process.stdout:
                        if "圖書館網站連線逾時" in line or "ERR_CONNECTION_TIMED_OUT" in line:
                            connection_error = True
                        print(line, end="", flush=True)
                        log_file.write(line)
                        log_file.flush()
                    code = process.wait()
                    if timed_out.is_set():
                        code = 1
                        message = f"[MANUAL] {MANUAL_TEST}\n[OBS] 執行超過 {max_runtime} 秒\n"
                        print(message, end="", flush=True)
                        log_file.write(message)
            finally:
                timer.cancel()
    except OSError:
        code = 1
        message = "[FAIL] 無法啟動測試程式\n"
        print(message, end="", flush=True)
        log.write_text(message, encoding="utf-8")
    try:
        data = json.loads(report.read_text(encoding="utf-8")) if report.exists() else None
    except (OSError, ValueError):
        data = None
    if name == "電子資源列表" and isinstance(data, list):
        # 子程序被執行上限終止時，仍將已保存的逐筆結果更新至清單。
        # 正常結束時沿用相同批次，避免重複累計。
        try:
            checked_at = datetime.fromtimestamp(report.stat().st_mtime, TAIPEI_TIMEZONE).isoformat(timespec="seconds")
            saved = 錯誤清單.update(data, report.stem, checked_at=checked_at,
                                    source=str(report.relative_to(ROOT)))
            if error_list_status is not None:
                error_list_status.clear()
                error_list_status.update(saved, saved=True)
        except Exception as exc:
            if error_list_status is not None:
                error_list_status.update(saved=False, error=f"{type(exc).__name__}：{short(exc, 120)}")
            # 清單寫入或欄位驗證失敗，不得中斷完整報告與 LINE 通知。
            message = (f"[WARN] 錯誤資源清單 CSV 更新失敗（{type(exc).__name__}）：{exc}；"
                       "繼續產生報告及 LINE 回報。\n")
            print(message, end="", flush=True)
            try:
                with log.open("a", encoding="utf-8") as log_file:
                    log_file.write(message)
            except OSError as log_error:
                print(f"[WARN] 無法將 CSV 更新警告寫入日誌：{log_error}", file=sys.stderr)
    cases = normalize(name, data, code, fallback)
    if timed_out.is_set():
        # 部分報告可保留通過項目，但不能把尚未測完的項目當成整批完成。
        cases = [case for case in cases if case["name"] != "程式結束狀態"] if data is not None else []
        cases.append({"suite": name, "name": "檢測未完成", "passed": False,
                      "reason": MANUAL_TEST, "status": MANUAL_TEST,
                      "original_reason": f"執行超過 {max_runtime} 秒；已完成結果已保留，其餘項目未完成",
                      "url": fallback})
        if name == "電子資源列表":
            cases[-1].update(resource_record=False, result_sequence=None)
    if not timed_out.is_set() and data is None and connection_error:
        field = "original_reason" if cases[0].get("status") == MANUAL_TEST else "reason"
        cases[0][field] = "圖書館網站連線逾時，請稍後再試或檢查網路"
    elif not timed_out.is_set() and data is None and log.exists():
        failures = [line.removeprefix("[FAIL] ").strip() for line in log.read_text(encoding="utf-8").splitlines()
                    if line.startswith("[FAIL] ")]
        if failures:
            field = "original_reason" if cases[0].get("status") == MANUAL_TEST else "reason"
            cases[0][field] = short(failures[-1], 120)
    return code, cases, log

def detail_message(title: str, cases: list[dict]) -> str:
    cases = [case for case in cases if case["suite"] != "電子資源列表" or case.get("resource_record")]
    if not cases:
        return title + "\n\n無"
    lines = [title]
    grouped = {}
    for case in cases:
        group = (case["suite"], case["suite"] == "電子資源列表" and not case.get("resource_record"))
        grouped.setdefault(group, []).append(case)
    suite_labels = {group: str(index + 1) for index, group in enumerate(grouped)}
    cases = [case for group in grouped.values() for case in group]
    current_group = None
    position_in_suite = 0
    for index, case in enumerate(cases):
        current_suite = case["suite"]
        group = (current_suite, current_suite == "電子資源列表" and not case.get("resource_record"))
        if group != current_group:
            current_group = group
            position_in_suite = 0
            mark = "✅" if case.get("passed", True) else "❌"
            display_name = SUITE_REPORT_LABELS.get(current_suite, ("", current_suite))[1]
            if group[1]:
                display_name += "｜流程異常"
            unit = "件" if group[1] else "筆"
            heading = f"{suite_labels[group]} {mark}【{line_text(display_name)}】{len(grouped[group])} {unit}"
        else:
            heading = ""
        position_in_suite += 1
        if current_suite == "電子資源列表" and "category" in case:
            entry = [line_text(case["category"]),
                     f"第 {line_text(case['position'])} 筆 {line_text(case['resource_name']) or '未取得名稱'}"]
        else:
            entry = [line_text(case["name"])]
        entry[0] = f"{suite_labels[group]}-{position_in_suite} {entry[0]}"
        if case.get("books"):
            for book in case["books"]:
                book_name = line_text(book.get("name") or "未取得")
                if case["suite"] == "館藏查詢":
                    failed_book = not book.get("opened")
                else:
                    failed_book = not book.get("loaded") or bool(book.get("reason"))
                if case.get("passed") is False and not failed_book:
                    continue
                mark = "" if failed_book else "[通過] "
                entry.append(f"{mark}第 {book['position']} 筆｜書名：{book_name}")
                if book.get("reason") and book["reason"] not in case["reason"]:
                    entry.append(f"原因：{line_text(book['reason'])}")
        if case["reason"]:
            label = "連線註解" if current_suite == "電子資源列表" else "原因"
            entry.append(f"{label}：{line_text(case['reason'])}")
        addition = ([heading] if heading else []) + ["\n".join(entry)]
        if message_length("\n\n".join(lines + addition)) + 80 > LIMIT:
            lines.append(f"另有 {len(cases)-index} 筆超過 LINE 字數上限；完整資料見本機 .local/reports 的 JSON 報告。")
            break
        lines.extend(addition)
    return "\n\n".join(lines)

def build_messages(runs: list[dict], when: datetime) -> list[str]:
    suite_order = list(SUITE_REPORT_LABELS)
    runs = sorted((run for run in runs if run["name"] in SUITE_REPORT_LABELS),
                  key=lambda run: suite_order.index(run["name"]))
    cases = [case for run in runs for case in run["cases"]]
    failed = [case for case in cases if not case["passed"]]
    passed = [case for case in cases if case["passed"]]
    new_book_passed = [case for case in passed if case["suite"] == "新書輪播"]
    if new_book_passed:
        passed = [case for case in passed if case["suite"] != "新書輪播"]
        passed.append({"suite": "新書輪播", "name": f"{len(new_book_passed)} 筆封面正常",
                       "passed": True, "reason": "", "url": next(s[2] for s in SUITES if s[0] == "新書輪播")})
    suite_passed = [run["code"] == 0 and bool(run["cases"]) and all(c["passed"] for c in run["cases"])
                    for run in runs]
    summary = "\n".join([
        "一 圖書館 | 測試摘要",
        f"時間：{when.astimezone(TAIPEI_TIMEZONE).strftime('%Y-%m-%d %H:%M')}",
        f"整體：{sum(suite_passed)}/{len(runs)} 項通過",
        *(f"{SUITE_REPORT_LABELS[run['name']][0]} {'ERM' if run['name'] == '電子資源列表' else 'iNspire'}"
          f"{SUITE_REPORT_LABELS[run['name']][1]}{'✅' if passed else '❌'}"
          for run, passed in zip(runs, suite_passed)),
    ])
    return [summary, detail_message("二 未通過明細", failed),
            detail_message("三 通過明細", passed)]

def write_reconciliation_log(run: dict, log: Path) -> None:
    """對帳與流程診斷只寫本機日誌，不加入 LINE 訊息。"""
    failures = [case for case in run["cases"] if case.get("resource_record") and not case["passed"]]
    flow = [case for case in run["cases"] if not case.get("resource_record") and not case["passed"]]
    status = run["error_list"]
    matched = (status.get("saved") is True and status.get("failure_count") == len(failures)
               and status.get("batch_rows") == len(failures))
    entry = {"resource_failures": len(failures), "flow_errors": flow,
             "csv": status, "counts_match": matched}
    with log.open("a", encoding="utf-8") as stream:
        stream.write("\n[RECONCILE] " + json.dumps(entry, ensure_ascii=False) + "\n")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="執行圖書館測試並發送三則 LINE 回報")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--send-test", action="store_true")
    options.add_argument("--no-line", action="store_true")
    parser.add_argument("--line-config", type=Path, default=LINE_CONFIG)
    parser.add_argument("--broadcast", action="store_true", help="將 LINE 回報傳給所有官方帳號好友；預設只傳給設定的 User ID")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    parser.add_argument("--max-runtime", type=int, help="覆寫每項測試上限秒數；未指定時依項目設定")
    parser.add_argument("--progress-file", type=Path, help="電子資源列表使用獨立進度檔")
    parser.add_argument("--headless", action="store_true", help="背景執行 Chrome；預設顯示瀏覽器")
    parser.add_argument("--only", choices=[suite[0] for suite in SUITES],
                        help="只執行指定測試並回報 LINE；未指定時執行全部項目")
    args = parser.parse_args()
    if args.timeout < 30 or (args.max_runtime is not None and args.max_runtime < args.timeout):
        parser.error("--timeout 至少 30 秒，--max-runtime 不得小於 --timeout")
    if args.send_test and args.only:
        parser.error("--send-test 只測 LINE 連線，不能與 --only 同時使用")
    if args.no_line and args.broadcast:
        parser.error("--no-line 不能與 --broadcast 同時使用")
    try:
        if args.send_test:
            credentials = load_line_config(args.line_config, broadcast=args.broadcast)
            send_line_messages(*credentials, ["亞洲大學圖書館自動測試：LINE 連線測試成功。"], broadcast=args.broadcast)
            print("LINE 測試訊息已群發。" if args.broadcast else "LINE 測試訊息已送出。")
            return 0
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        # 各視窗與排程共用一把作業系統鎖，意外結束也不會留下假鎖。
        with execution_lock(ROOT / ".local" / "檢測執行.lock"):
            return run_tests(args)
    except (OSError, RuntimeError) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 2


def run_tests(args) -> int:
    """持鎖後依序檢測，任何後續中斷都保留先前完成的彙整報告。"""
    try:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        runs = []
        combined = REPORT_DIR / f"{stamp}_完整報告.json"
        selected_suites = [suite for suite in SUITES if args.only is None or suite[0] == args.only]
        for suite in selected_suites:
            runtime_limit = args.max_runtime or suite_runtime_limit(suite[0], args.timeout)
            print(f"正在執行：{suite[0]}（最多 {runtime_limit} 秒）...", flush=True)
            error_list_status = {} if suite[0] == "電子資源列表" else None
            options = {"error_list_status": error_list_status} if error_list_status is not None else {}
            if suite[0] == "電子資源列表" and getattr(args, "progress_file", None) is not None:
                options["progress_file"] = args.progress_file
            code, cases, log = run_suite(suite, args.seed, args.timeout, runtime_limit, stamp, args.headless,
                                        **options)
            run = {"name": suite[0], "code": code, "cases": cases}
            if error_list_status is not None:
                run["error_list"] = error_list_status
                write_reconciliation_log(run, log)
            runs.append(run)
            save_combined_report(combined, runs)
            print(f"{suite[0]}：{'通過' if code == 0 else '失敗'}；紀錄：{log}", flush=True)
        messages = build_messages(runs, datetime.now().astimezone())
        for message in messages:
            print("\n" + message)
        print(f"\n完整報告：{combined}")
        if args.no_line:
            print("未發送 LINE（--no-line）。")
        else:
            credentials = load_line_config(args.line_config, broadcast=args.broadcast)
            send_line_messages(*credentials, messages, broadcast=args.broadcast)
            print("LINE 三則測試結果已群發。" if args.broadcast else "LINE 三則測試結果已送出。")
        return int(any(run["code"] != 0 or any(not c["passed"] for c in run["cases"]) for run in runs))
    except (OSError, RuntimeError) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
