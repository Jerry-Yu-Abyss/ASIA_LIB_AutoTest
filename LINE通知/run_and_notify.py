"""執行圖書館及電子資源測試，分三則回報 LINE。"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Event, Timer
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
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
                              (("甲", "關鍵字"), ("乙", "網路書店推薦"), ("丙", "我的書房"),
                               ("丁", "新書輪播"), ("戊", "資源列表"))))
ELECTRONIC_LOGIN_SUITE = ("電子資源登入", "登入檢測.py", "https://erm.asia.edu.tw/user/login/")
SUITE_RUNTIME_LIMITS = {"館藏查詢": 240, "網路書店推薦": 480, "我的書房": 300, "新書輪播": 180,
                        "電子資源列表": 1200}
DEFAULT_TIMEOUT = 180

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

def normalize(name: str, data: object, code: int, fallback: str) -> list[dict]:
    if not isinstance(data, list) or not data:
        return [{"suite": name, "name": "執行或資料擷取", "passed": False,
                 "reason": "未產生完整報告，請查本機紀錄", "url": fallback}]
    cases = []
    for item in data:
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
            label = f"{item.get('category', '')} 第 {item.get('position', '?')} 筆 {item.get('name', '')}"
            passed = bool(item.get("success"))
            note = item.get("connection_note")
            state = item.get("connection_state") or ("可連線" if passed else "連線失敗")
            reason, books = (f"{state}（{item.get('status', '未取得狀態')}）：{note}" if note else
                             item.get("reason") or f"連線：{item.get('status', '未取得狀態')}"), []
        else:
            label = f"{item.get('section', '')} {item.get('name', '未知書名')}"
            reason, books, passed = item.get("reason", ""), [], bool(item.get("success"))
        case = {"suite": name, "name": short(label, 65), "passed": passed,
                "reason": short(reason, 120), "url": safe_url(item.get("url"), fallback)}
        if name == "電子資源列表":
            case.update(category=short(item.get("category"), 30), position=item.get("position", "?"),
                        resource_name=short(item.get("name"), 65))
            if passed and item.get("status"):
                case["reason"] = short(item["status"], 120)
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
    return cases or normalize(name, None, code, fallback)

def suite_command(suite: tuple[str, str, str], *, headless: bool = False, report: Path | None = None,
                 seed: int | None = None, timeout: int = DEFAULT_TIMEOUT, captcha_dialog: bool = False) -> list[str]:
    name, script, _ = suite
    module = f"{'電子資源' if name.startswith('電子資源') else '圖書館.檢測功能'}.{Path(script).stem}"
    cmd = [sys.executable, "-u", "-m", module,
           "--captcha-dialog" if captcha_dialog and name == "電子資源登入" else "--non-interactive"]
    if report is not None:
        cmd += ["--report-json", str(report)]
    if headless:
        cmd.append("--headless")
    if name in ("網路書店推薦", "我的書房", "電子資源列表", "電子資源登入"):
        cmd += ["--timeout", str(timeout)]
    if seed is not None and script in ("館藏查詢.py", "網路書店推薦.py"):
        cmd += ["--seed", str(seed)]
    return cmd


def run_suite(suite: tuple[str, str, str], seed: int | None, timeout: int,
              max_runtime: int, stamp: str, headless: bool = False) -> tuple[int, list[dict], Path]:
    name, script, fallback = suite
    stem = f"{stamp}_{Path(script).stem}"
    report = REPORT_DIR / f"{stem}.json"
    log = REPORT_DIR / f"{stem}.log"
    cmd = suite_command(suite, headless=headless, report=report, seed=seed, timeout=timeout)
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    connection_error = False
    try:
        with subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace", bufsize=1) as process:
            timed_out = Event()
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
                        message = f"[FAIL] 執行超過 {max_runtime} 秒\n"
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
    cases = normalize(name, data, code, fallback)
    if data is None and connection_error:
        cases[0]["reason"] = "圖書館網站連線逾時，請稍後再試或檢查網路"
    elif data is None and log.exists():
        failures = [line.removeprefix("[FAIL] ").strip() for line in log.read_text(encoding="utf-8").splitlines()
                    if line.startswith("[FAIL] ")]
        if failures:
            cases[0]["reason"] = short(failures[-1], 120)
    return code, cases, log

def detail_message(title: str, cases: list[dict]) -> str:
    if not cases:
        return title + "\n\n無"
    lines = [title]
    grouped = {}
    for case in cases:
        grouped.setdefault(case["suite"], []).append(case)
    suite_labels = {suite: chr(ord("A") + index) for index, suite in enumerate(grouped)}
    cases = [case for group in grouped.values() for case in group]
    current_suite = None
    position_in_suite = 0
    for index, case in enumerate(cases):
        if case["suite"] != current_suite:
            current_suite = case["suite"]
            position_in_suite = 0
            mark = "✅" if case.get("passed", True) else "❌"
            display_name = SUITE_REPORT_LABELS.get(current_suite, ("", current_suite))[1]
            heading = f"{suite_labels[current_suite]} {mark}【{line_text(display_name)}】{len(grouped[current_suite])} 筆"
        else:
            heading = ""
        position_in_suite += 1
        if current_suite == "電子資源列表" and "category" in case:
            entry = [line_text(case["category"]),
                     f"第 {line_text(case['position'])} 筆 {line_text(case['resource_name']) or '未取得名稱'}"]
        else:
            entry = [line_text(case["name"])]
        entry[0] = f"{suite_labels[current_suite]}-{position_in_suite} {entry[0]}"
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
        "1️⃣ 圖書館｜測試摘要",
        f"時間：{when.astimezone(TAIPEI_TIMEZONE).strftime('%Y-%m-%d %H:%M')}",
        f"整體：{sum(suite_passed)}/{len(runs)} 項通過",
        *(f"{SUITE_REPORT_LABELS[run['name']][0]} {SUITE_REPORT_LABELS[run['name']][1]}{'✅' if passed else '❌'}"
          for run, passed in zip(runs, suite_passed)),
    ])
    return [summary, detail_message(f"2️⃣ 未通過明細｜{len({c['suite'] for c in failed})} 項", failed),
            detail_message(f"3️⃣ 通過明細｜{len({c['suite'] for c in passed})} 項", passed)]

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
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        runs = []
        selected_suites = [suite for suite in SUITES if args.only is None or suite[0] == args.only]
        for suite in selected_suites:
            runtime_limit = args.max_runtime or max(
                SUITE_RUNTIME_LIMITS[suite[0]], 2 * args.timeout + 120 if suite[0] in
                ("網路書店推薦", "我的書房", "電子資源列表") else 0
            )
            print(f"正在執行：{suite[0]}（最多 {runtime_limit} 秒）...", flush=True)
            code, cases, log = run_suite(suite, args.seed, args.timeout, runtime_limit, stamp, args.headless)
            runs.append({"name": suite[0], "code": code, "cases": cases})
            print(f"{suite[0]}：{'通過' if code == 0 else '失敗'}；紀錄：{log}", flush=True)
        messages = build_messages(runs, datetime.now().astimezone())
        combined = REPORT_DIR / f"{stamp}_完整報告.json"
        combined.write_text(json.dumps(runs, ensure_ascii=False, indent=2), encoding="utf-8")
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
    except RuntimeError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
