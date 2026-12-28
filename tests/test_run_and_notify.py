import json
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from LINE通知 import run_and_notify as notify
from 圖書館.檢測功能 import 館藏查詢 as catalog_module
from 圖書館.調用子程式 import 帳號登入 as login_module
from 圖書館.調用子程式 import 查詢共用 as search_module
from 圖書館.調用子程式 import 網頁載入 as loading_module
from 圖書館.調用子程式.帳號登入 import login
from selenium.common.exceptions import TimeoutException, WebDriverException


USER_ID = "U" + "a" * 32


class LineRunnerTests(unittest.TestCase):
    def test_print_book_positions_skip_electronic_resources(self):
        class Driver:
            def __init__(self):
                self.types = ["書目-電子資源:單行本"] + [search_module.PRINT_BOOK_TYPE] * 10

            def find_elements(self, by, selector):
                if selector == search_module.RESULT_BOX_SELECTOR:
                    return [Box(book_type) for book_type in self.types]
                return []

        class Box:
            def __init__(self, book_type):
                self.book_type = book_type

            def find_elements(self, by, selector):
                return [Icon(self.book_type)] if selector == search_module.BOOK_TYPE_SELECTOR else []

        class Icon:
            def __init__(self, alt):
                self.alt = alt

            def get_attribute(self, name):
                return self.alt if name == "alt" else None

        driver = Driver()
        self.assertEqual(search_module.print_book_indices(driver), list(range(1, 11)))

    def test_runnable_scripts_include_electronic_resources(self):
        self.assertEqual(
            [script for _, script, _ in notify.SUITES],
            ["館藏查詢.py", "網路書店推薦.py", "我的書房.py", "新書輪播.py", "列表檢測.py"],
        )

    def test_resource_suite_passes_shared_csv_batch_only_when_report_is_specified(self):
        report = Path("reports") / "20261228_列表檢測.json"
        command = notify.suite_command(notify.SUITES[-1], report=report)
        self.assertEqual(command[command.index("--error-batch") + 1], report.stem)
        self.assertNotIn("--error-batch", notify.suite_command(notify.SUITES[-1]))
        for suite in notify.SUITES[:-1]:
            self.assertNotIn("--error-batch", notify.suite_command(suite, report=report))

    def test_only_one_suite_still_sends_three_line_messages(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(notify, "ROOT", Path(directory)), \
             patch.object(notify, "REPORT_DIR", Path(directory)), \
             patch.object(notify, "load_line_config", return_value=("token", USER_ID)), \
             patch.object(notify, "run_suite", return_value=(
                 1, [{"suite": "新書輪播", "name": "書名", "passed": False,
                      "reason": "缺圖", "classification": "不適用（封面測試）",
                      "url": notify.SUITES[3][2]}], Path(directory) / "test.log"
             )) as run, \
             patch.object(notify, "send_line_messages") as send, \
             patch.object(sys, "argv", ["run_and_notify.py", "--only", "新書輪播"]), \
             redirect_stdout(StringIO()):
            result = notify.main()
        self.assertEqual(result, 1)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][0], "新書輪播")
        messages = send.call_args.args[2]
        self.assertEqual(len(messages), 3)
        self.assertIn("整體：0/1 項通過", messages[0])
        self.assertIn("1-4 iNspire新書輪播❌", messages[0])
        self.assertNotIn("1-1 iNspire關鍵字", messages[0])
        self.assertIn("缺圖", messages[1])

    def test_load_config_from_local_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "line.local.json"
            path.write_text(json.dumps({"channel_access_token": "secret", "user_id": USER_ID}), encoding="utf-8")
            with patch.dict("os.environ", {"LINE_CHANNEL_ACCESS_TOKEN": "", "LINE_USER_ID": ""}):
                self.assertEqual(notify.load_line_config(path), ("secret", USER_ID))

    def test_broadcast_config_needs_token_but_no_user_id(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "line.local.json"
            path.write_text(json.dumps({"channel_access_token": "secret"}), encoding="utf-8")
            with patch.dict("os.environ", {"LINE_CHANNEL_ACCESS_TOKEN": "", "LINE_USER_ID": ""}):
                self.assertEqual(notify.load_line_config(path, broadcast=True), ("secret", None))

    def test_send_three_messages_in_one_request(self):
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

        with patch.object(notify, "urlopen", return_value=Response()) as call:
            notify.send_line_messages("secret", USER_ID, ["摘要", "失敗", "通過"])
        request = call.call_args.args[0]
        self.assertEqual(request.full_url, notify.LINE_PUSH_URL)
        self.assertEqual([m["text"] for m in json.loads(request.data)["messages"]], ["摘要", "失敗", "通過"])
        self.assertNotIn("secret", request.data.decode("utf-8"))

    def test_broadcast_sends_three_messages_without_recipient(self):
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

        with patch.object(notify, "urlopen", return_value=Response()) as call:
            notify.send_line_messages("secret", None, ["摘要", "失敗", "通過"], broadcast=True)
        request = call.call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(request.full_url, notify.LINE_BROADCAST_URL)
        self.assertNotIn("to", body)
        self.assertEqual([item["text"] for item in body["messages"]], ["摘要", "失敗", "通過"])

    def test_broadcast_line_test_uses_broadcast_mode(self):
        with patch.object(notify, "load_line_config", return_value=("token", None)) as config, \
             patch.object(notify, "send_line_messages") as send, \
             patch.object(sys, "argv", ["run_and_notify.py", "--send-test", "--broadcast"]), \
             redirect_stdout(StringIO()):
            self.assertEqual(notify.main(), 0)
        self.assertTrue(config.call_args.kwargs["broadcast"])
        self.assertTrue(send.call_args.kwargs["broadcast"])

    def test_line_messages_preserve_report_icons_and_clean_book_data(self):
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

        with patch.object(notify, "urlopen", return_value=Response()) as call:
            notify.send_line_messages("secret", USER_ID,
                                      ["一 摘要", "二 ❌ 未通過", "三 ✅ " + notify.line_text("新書📚｜書名🙂")])
        payload = json.loads(call.call_args.args[0].data)
        self.assertEqual([item["text"] for item in payload["messages"]],
                         ["一 摘要", "二 ❌ 未通過", "三 ✅ 新書｜書名"])

    def test_all_tests_show_browser_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "圖書館" / "檢測功能"
            scripts.mkdir(parents=True)
            (root / "電子資源").mkdir()
            (root / "電子資源" / "__init__.py").write_text("", encoding="utf-8")
            for _, script, _ in notify.SUITES:
                folder = root / "電子資源" if script in ("登入檢測.py", "列表檢測.py") else scripts
                (folder / script).write_text("import sys\nprint('PROGRESS', flush=True)\nprint(' '.join(sys.argv), flush=True)\n", encoding="utf-8")
            with patch.object(notify, "ROOT", root), patch.object(notify, "REPORT_DIR", root):
                for suite in notify.SUITES:
                    with redirect_stdout(StringIO()) as output:
                        code, _, log = notify.run_suite(suite, None, 180, 1800, "test")
                    self.assertEqual(code, 0, log.read_text(encoding="utf-8"))
                    self.assertIn("PROGRESS", output.getvalue())
                    self.assertNotIn("--headless", log.read_text(encoding="utf-8"))
                    self.assertIn("--non-interactive", log.read_text(encoding="utf-8"))
                    self.assertIn("--report-json", log.read_text(encoding="utf-8"))
                with redirect_stdout(StringIO()):
                    _, _, log = notify.run_suite(notify.SUITES[0], None, 180, 1800, "background", headless=True)
                self.assertIn("--headless", log.read_text(encoding="utf-8"))

    def test_runner_keeps_timeout_with_live_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "圖書館" / "檢測功能"
            scripts.mkdir(parents=True)
            (scripts / "館藏查詢.py").write_text(
                "import time\nprint('STARTED', flush=True)\ntime.sleep(3)\n", encoding="utf-8"
            )
            with patch.object(notify, "ROOT", root), patch.object(notify, "REPORT_DIR", root), redirect_stdout(StringIO()) as output:
                code, _, log = notify.run_suite(notify.SUITES[0], None, 180, 1, "timeout")
            self.assertEqual(code, 1)
            self.assertIn("STARTED", output.getvalue())
            self.assertIn("執行超過 1 秒", log.read_text(encoding="utf-8"))

    def test_connection_timeout_is_reported_clearly(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "圖書館" / "檢測功能"
            scripts.mkdir(parents=True)
            (scripts / "館藏查詢.py").write_text(
                "print('[FAIL] 圖書館網站連線逾時，請稍後再試或檢查網路')\nraise SystemExit(1)\n",
                encoding="utf-8",
            )
            with patch.object(notify, "ROOT", root), patch.object(notify, "REPORT_DIR", root), redirect_stdout(StringIO()):
                code, cases, _ = notify.run_suite(notify.SUITES[0], None, 180, 10, "offline")
        self.assertEqual(code, 1)
        self.assertIn("圖書館網站連線逾時", cases[0]["reason"])

    def test_all_suites_continue_after_failure_with_individual_limits(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(notify, "ROOT", Path(directory)), \
             patch.object(notify, "REPORT_DIR", Path(directory)), \
             patch.object(notify, "run_suite") as run, \
             patch.object(sys, "argv", ["run_and_notify.py", "--no-line"]), \
             redirect_stdout(StringIO()):
            run.side_effect = [
                (1 if suite[0] == "館藏查詢" else 0,
                 [{"suite": suite[0], "name": "檢測", "passed": suite[0] != "館藏查詢",
                   "reason": "網站錯誤頁" if suite[0] == "館藏查詢" else "",
                   "classification": "未取得", "url": suite[2]}],
                 Path(directory) / f"{suite[0]}.log")
                for suite in notify.SUITES
            ]
            self.assertEqual(notify.main(), 1)
            self.assertEqual(run.call_count, 5)
            self.assertEqual([call.args[3] for call in run.call_args_list],
                             [720, 1080, 480, 180, 1800])
            combined = list(Path(directory).glob("*_完整報告.json"))
            self.assertEqual(len(combined), 1)
            self.assertEqual(len(json.loads(combined[0].read_text(encoding="utf-8"))), 5)

    def test_bad_line_config_still_keeps_complete_local_report(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(notify, "ROOT", Path(directory)), \
             patch.object(notify, "REPORT_DIR", Path(directory)), \
             patch.object(notify, "run_suite") as run, \
             patch.object(notify, "load_line_config", side_effect=RuntimeError("LINE 設定錯誤")), \
             patch.object(sys, "argv", ["run_and_notify.py"]), \
             redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            run.side_effect = [
                (0, [{"suite": suite[0], "name": "檢測", "passed": True,
                      "reason": "", "classification": "不適用", "url": suite[2]}],
                 Path(directory) / f"{suite[0]}.log")
                for suite in notify.SUITES
            ]
            self.assertEqual(notify.main(), 2)
            self.assertEqual(run.call_count, 5)
            self.assertEqual(len(list(Path(directory).glob("*_完整報告.json"))), 1)

    def test_bookstore_failure_reports_failed_book_reason(self):
        cases = notify.normalize("網路書店推薦", [{
            "language": "中文", "word": "管理", "books": [
                {"position": 1, "name": "書一", "loaded": False, "reason": "書目視窗逾時"},
                {"position": 5, "name": "書五", "loaded": True},
                {"position": 10, "name": "書十", "loaded": True},
            ],
        }], 1, notify.SUITES[1][2])
        self.assertIn("第 1 筆：書目視窗逾時", cases[0]["reason"])

    def test_browser_connection_timeout_closes_driver(self):
        class Driver:
            closed = False
            attempts = 0

            def execute_script(self, *_):
                pass

            def set_page_load_timeout(self, *_):
                pass

            def get(self, *_):
                self.attempts += 1
                raise WebDriverException("net::ERR_CONNECTION_TIMED_OUT")

            def quit(self):
                self.closed = True

        driver = Driver()
        with patch.object(search_module.webdriver, "Chrome", return_value=driver), \
             patch.object(loading_module.time, "sleep"), \
             redirect_stdout(StringIO()):
            with self.assertRaisesRegex(RuntimeError, "圖書館網站連線逾時"):
                search_module.open_page()
        self.assertTrue(driver.closed)
        self.assertEqual(driver.attempts, 2)

    def test_connection_timeout_reloads_once(self):
        class Driver:
            attempts = 0

            def get(self, *_):
                self.attempts += 1
                if self.attempts < 2:
                    raise WebDriverException("net::ERR_CONNECTION_TIMED_OUT")

        driver = Driver()
        with patch.object(loading_module.time, "sleep") as sleep, redirect_stdout(StringIO()) as output:
            loading_module.get_with_retries(driver, "https://aulib.asia.edu.tw/webpac/search.cfm")
        self.assertEqual(driver.attempts, 2)
        self.assertIn("重新載入 1/1", output.getvalue())
        sleep.assert_called_once_with(loading_module.RETRY_DELAY)

    def test_other_browser_error_does_not_reload(self):
        class Driver:
            attempts = 0

            def get(self, *_):
                self.attempts += 1
                raise WebDriverException("invalid session id")

        driver = Driver()
        with self.assertRaises(WebDriverException):
            loading_module.get_with_retries(driver, "https://aulib.asia.edu.tw/webpac/search.cfm")
        self.assertEqual(driver.attempts, 1)

    def test_summary_and_details_include_codes_but_no_urls(self):
        from datetime import datetime, timezone
        cases = notify.normalize("館藏查詢", [{
            "language": "中文", "word": "歷史", "url": "https://aulib.asia.edu.tw/webpac/search.cfm?q=x",
            "books": {"1": {"classification": "123", "opened": True, "url": "https://aulib.asia.edu.tw/webpac/detail.cfm?id=1"},
                      "5": {"classification": "456", "opened": True, "url": "https://aulib.asia.edu.tw/webpac/detail.cfm?id=5"},
                      "10": {"classification": "789", "opened": True, "url": "https://aulib.asia.edu.tw/webpac/detail.cfm?id=10"}},
            "errors": []
        }], 0, notify.SUITES[0][2])
        messages = notify.build_messages([{"name": "館藏查詢", "code": 0, "cases": cases}], datetime.now(timezone.utc))
        self.assertEqual(len(messages), 3)
        self.assertIn("整體：1/1 項通過", messages[0])
        self.assertIn("1-1 iNspire關鍵字✅", messages[0])
        self.assertIn("[通過] 第 1 筆｜書名：未取得", messages[2])
        self.assertNotIn("分類號：", "\n".join(messages))
        self.assertNotIn("https://", "\n".join(messages))
        self.assertIn("detail.cfm?id=1", cases[0]["books"][0]["url"])
        self.assertIn("無", messages[1])

    def test_summary_lists_suite_statuses_in_standard_order(self):
        from datetime import datetime, timezone
        runs = [
            {"name": "我的書房", "code": 1, "cases": [{"suite": "我的書房", "name": "A", "passed": False, "reason": "",
                                                     "classification": "未取得", "url": notify.SUITES[0][2]}]},
            {"name": "館藏查詢", "code": 1, "cases": [{"suite": "館藏查詢", "name": "B", "passed": False, "reason": "",
                                                     "classification": "未取得", "url": notify.SUITES[1][2]}]},
            {"name": "網路書店推薦", "code": 0, "cases": [{"suite": "網路書店推薦", "name": "C", "passed": True, "reason": "",
                                                       "classification": "不適用", "url": notify.SUITES[2][2]}]},
            {"name": "新書輪播", "code": 0, "cases": [{"suite": "新書輪播", "name": "D", "passed": True, "reason": "",
                                                   "classification": "不適用", "url": notify.SUITES[3][2]}]},
        ]
        messages = notify.build_messages(runs, datetime.now(timezone.utc))
        summary = messages[0]
        self.assertEqual(len(summary.splitlines()), 7)
        self.assertIn("整體：2/4 項通過", summary)
        self.assertEqual(summary.splitlines()[3:],
                         ["1-1 iNspire關鍵字❌", "1-2 iNspire網路書店推薦✅", "1-3 iNspire我的書房❌", "1-4 iNspire新書輪播✅"])
        self.assertNotIn("分類號", "\n".join(messages))

    def test_summary_uses_requested_taipei_format(self):
        from datetime import datetime, timezone
        runs = [{"name": suite[0], "code": 0, "cases": [{"suite": suite[0],
                 "name": "檢測", "passed": True, "reason": "", "url": suite[2]}]}
                for suite in notify.SUITES]
        runs.append({"name": "電子資源登入", "code": 1, "cases": [{"suite": "電子資源登入",
                     "name": "登入診斷", "passed": False, "reason": "未能確認成功"}]})
        messages = notify.build_messages(runs, datetime(2026, 12, 7, 8, 59, tzinfo=timezone.utc))
        self.assertEqual(messages[0].split("\n電子資源本次報錯：", 1)[0], "一 圖書館 | 測試摘要\n時間：2026-12-07 16:59\n"
                                     "整體：5/5 項通過\n1-1 iNspire關鍵字✅\n1-2 iNspire網路書店推薦✅\n"
                                     "1-3 iNspire我的書房✅\n1-4 iNspire新書輪播✅\n2-1 ERM資源列表✅")
        self.assertNotIn("電子資源登入", "\n".join(messages))

    def test_opened_book_passes_and_omits_legacy_classification(self):
        cases = notify.normalize("館藏查詢", [{
            "language": "中文", "word": "歷史", "errors": [],
            "books": {"1": {"name": "台灣史", "classification": "查無館藏", "opened": True},
                      "5": {"name": "世界史", "classification": "200", "opened": True},
                      "10": {"name": "文化史", "classification": "300", "opened": True}},
        }], 0, notify.SUITES[0][2])
        self.assertTrue(cases[0]["passed"])
        message = notify.detail_message("通過", cases)
        self.assertIn("[通過] 第 1 筆｜書名：台灣史", message)
        self.assertNotIn("分類號", message)
        self.assertIn("[通過] 第 5 筆｜書名：世界史", message)
        self.assertNotIn("https://", message)

    def test_catalog_opened_without_classification_still_passes(self):
        cases = notify.normalize("館藏查詢", [{
            "language": "中文", "word": "歷史", "errors": [],
            "books": {str(position): {"name": f"書{position}", "opened": True,
                                      "classification": "查無館藏"}
                      for position in (1, 5, 10)},
        }], 0, notify.SUITES[1][2])
        self.assertTrue(cases[0]["passed"])
        self.assertIn("[通過] 第 1 筆", notify.detail_message("通過", cases))

    def test_catalog_report_uses_opened_status(self):
        results = [{"language": "中文", "word": "歷史", "errors": [],
                    "books": {position: {"name": f"書{position}", "opened": True}
                              for position in (1, 5, 10)}},
                   {"language": "英文", "word": "history", "errors": [],
                    "books": {position: {"name": f"Book{position}", "opened": True}
                              for position in (1, 5, 10)}}]
        with redirect_stdout(StringIO()):
            self.assertTrue(catalog_module.print_report(results))

    def test_open_failure_reason_remains_in_detail(self):
        case = {"suite": "館藏查詢", "name": "中文 科技", "passed": False, "reason": "第 5 筆：載入逾時",
                "books": [{"position": 1, "name": "台灣史", "opened": True, "reason": ""},
                          {"position": 5, "name": "世界史", "opened": False, "reason": "伺服器錯誤"}]}
        message = notify.detail_message("未通過", [case])
        self.assertIn("原因：第 5 筆：載入逾時", message)
        self.assertIn("原因：伺服器錯誤", message)
        self.assertIn("1 ❌【關鍵字】1 筆", message)
        self.assertIn("1-1 中文 科技", message)
        self.assertIn("第 5 筆｜書名：世界史", message)
        self.assertNotIn("台灣史", message)

    def test_report_matches_example_suite_counts_and_layout(self):
        from datetime import datetime, timezone

        catalog = notify.normalize("館藏查詢", [
            {"language": language, "word": word,
             "books": {str(p): {"name": f"書{p}", "opened": True} for p in (1, 5, 10)}}
            for language, word in (("中文", "管理"), ("英文", "history"))
        ], 0, notify.SUITES[0][2])
        bookstore = notify.normalize("網路書店推薦", [
            {"language": "中文", "word": "教育", "books": [
                {"position": p, "name": f"教育書{p}", "loaded": True} for p in (1, 5, 10)]},
            {"language": "英文", "word": "health", "books": [
                {"position": p, "name": f"Health {p}", "loaded": p != 1,
                 "reason": "書目視窗未在時間內載入" if p == 1 else ""} for p in (1, 5, 10)]},
        ], 1, notify.SUITES[1][2])
        resources = notify.normalize("電子資源列表", [
            {"category": "資料庫", "position": p, "name": f"ProQuest {p}",
             "success": True, "status": "HTTP 200", "connection_note": "連線成功。"}
            for p in range(41, 46)
        ] + [
            {"category": category, "position": 11 if category != "網路資源" else 1,
             "name": "清單或進度檢查", "success": False, "reason": "無法點擊導覽列"}
            for category in ("電子期刊", "電子書", "網路資源")
        ], 1, notify.SUITES[4][2])
        shelf = notify.normalize("我的書房", [{"success": True}], 0, notify.SUITES[2][2])
        covers = notify.normalize("新書輪播", [{"name": f"新書{p}", "success": True}
                                           for p in range(110)], 0, notify.SUITES[3][2])
        runs = [{"name": suite[0], "code": code, "cases": cases}
                for suite, code, cases in zip(notify.SUITES, (0, 1, 0, 0, 1),
                                              (catalog, bookstore, shelf, covers, resources))]
        summary, failed, passed = notify.build_messages(runs, datetime(2026, 11, 30, 7, 5, tzinfo=timezone.utc))
        self.assertEqual(summary.split("\n電子資源本次報錯：", 1)[0], "一 圖書館 | 測試摘要\n時間：2026-11-30 15:05\n"
                                  "整體：3/5 項通過\n1-1 iNspire關鍵字✅\n1-2 iNspire網路書店推薦❌\n"
                                  "1-3 iNspire我的書房✅\n1-4 iNspire新書輪播✅\n2-1 ERM資源列表❌")
        self.assertTrue(failed.startswith("二 未通過明細\n\n1 ❌【網路書店推薦】1 筆"))
        self.assertIn("1-1 英文 health", failed)
        self.assertIn("英文 health\n第 1 筆｜書名：Health 1\n原因：", failed)
        self.assertNotIn("Health 5", failed)
        self.assertNotIn("2 ❌【資源列表｜流程異常】3 件\n\n2-1 電子期刊\n第 11 筆 清單或進度檢查\n連線註解：", failed)
        self.assertNotIn("電子資源本次報錯：0 筆；流程異常：3 件", summary)
        self.assertNotIn("2-2 電子書", failed)
        self.assertNotIn("2-3 網路資源", failed)
        self.assertTrue(passed.startswith("三 通過明細\n\n1 ✅【關鍵字】2 筆"))
        self.assertIn("1-1 中文 管理\n[通過] 第 1 筆｜書名：書1", passed)
        self.assertIn("1-2 英文 history", passed)
        self.assertIn("2 ✅【網路書店推薦】1 筆\n\n2-1 中文 教育", passed)
        self.assertIn("4 ✅【資源列表】5 筆\n\n4-1 資料庫\n第 41 筆 ProQuest 41\n連線註解：HTTP 200 (連線成功)", passed)
        self.assertIn("4-5 資料庫\n第 45 筆 ProQuest 45", passed)
        self.assertTrue(passed.endswith("5 ✅【新書輪播】1 筆\n\n5-1 110 筆封面正常"))
        self.assertNotIn("1. ", passed)
        self.assertNotIn("（2/3）", failed)

    def test_repeated_resource_failures_keep_each_csv_sequence_and_separate_flow_errors(self):
        item = {"category": "資料庫", "position": 1, "name": "同一資源", "resource_key": "key-a",
                "success": False, "status": "HTTP 403", "http_status": 403}
        cases = notify.normalize("電子資源列表", [item, None,
            {**item, "success": True, "status": "HTTP 200"}, item,
            {"category": "資料庫", "name": "清單或進度檢查", "success": False, "reason": "清單失效"},
        ], 1, notify.SUITES[-1][2])
        failures = [case for case in cases if not case["passed"] and case["resource_record"]]
        self.assertEqual([case["result_sequence"] for case in failures], [1, 4])
        run = {"name": "電子資源列表", "code": 1, "cases": cases,
               "error_list": {"saved": True, "batch": "batch-a", "failure_count": 2,
                              "batch_rows": 2, "total_rows": 12}}
        summary, failed, passed = notify.build_messages([run], datetime.now(timezone.utc))
        self.assertNotIn("電子資源本次報錯：2 筆；流程異常：1 件", summary)
        self.assertNotIn("報錯批次：batch-a", summary)
        self.assertNotIn("CSV 本批次：2 列；CSV 累計：12 列", summary)
        self.assertNotIn("CSV 對帳：一致", summary)
        self.assertIn("【資源列表】2 筆", failed)
        self.assertNotIn("【資源列表｜流程異常】1 件", failed)
        self.assertEqual(failed.count("同一資源"), 2)
        self.assertNotIn("批次內序號：1", failed)
        self.assertNotIn("批次內序號：4", failed)
        self.assertNotIn("批次內序號：5", failed)
        self.assertIn("同一資源", passed)

    def test_runner_saves_csv_reconciliation_status_in_combined_report_and_line(self):
        item = {"category": "電子書", "position": 3, "name": "重複資源", "resource_key": "key-a",
                "success": False, "status": "HTTP 404", "http_status": 404}

        def start_process(command, **_kwargs):
            report = Path(command[command.index("--report-json") + 1])
            report.write_text(json.dumps([item, item]), encoding="utf-8")
            process = Mock()
            process.__enter__ = Mock(return_value=process)
            process.__exit__ = Mock(return_value=False)
            process.stdout = []
            process.wait.return_value = 1
            return process

        def save_csv(_data, batch, **_kwargs):
            return {"batch": batch, "failure_count": 2, "batch_rows": 2, "total_rows": 6}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(notify, "ROOT", root), patch.object(notify, "REPORT_DIR", root), \
                 patch.object(notify.subprocess, "Popen", side_effect=start_process), \
                 patch.object(notify, "Timer"), patch.object(notify.錯誤清單, "update", side_effect=save_csv) as update, \
                 patch.object(notify, "load_line_config", return_value=("token", USER_ID)), \
                 patch.object(notify, "send_line_messages") as send, \
                 patch.object(sys, "argv", ["run_and_notify", "--only", "電子資源列表"]), \
                 redirect_stdout(StringIO()):
                self.assertEqual(notify.main(), 1)
            run = json.loads(next(root.glob("*_完整報告.json")).read_text(encoding="utf-8"))[0]
            status = run["error_list"]
            self.assertEqual(status, {"saved": True, "batch": update.call_args.args[1],
                                      "failure_count": 2, "batch_rows": 2, "total_rows": 6})
            self.assertEqual(update.call_args.args[0], [item, item])
            messages = send.call_args.args[2]
            self.assertNotIn("電子資源本次報錯：2 筆", messages[0])
            self.assertNotIn("CSV 本批次：2 列", messages[0])
            self.assertNotIn(f"報錯批次：{status['batch']}", messages[0])
            self.assertNotIn("CSV 對帳：一致", messages[0])
            self.assertNotIn("批次內序號：2", messages[1])

    def test_csv_failure_is_local_only_and_keeps_failures_and_local_report(self):
        item = {"category": "電子期刊", "position": 4, "name": "期刊", "resource_key": "journal",
                "success": False, "status": "HTTP 403", "http_status": 403}

        def start_process(command, **_kwargs):
            report = Path(command[command.index("--report-json") + 1])
            report.write_text(json.dumps([item]), encoding="utf-8")
            process = Mock()
            process.__enter__ = Mock(return_value=process)
            process.__exit__ = Mock(return_value=False)
            process.stdout = []
            process.wait.return_value = 1
            return process

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(notify, "ROOT", root), patch.object(notify, "REPORT_DIR", root), \
                 patch.object(notify.subprocess, "Popen", side_effect=start_process), \
                 patch.object(notify, "Timer"), \
                 patch.object(notify.錯誤清單, "update", side_effect=PermissionError("CSV is open")), \
                 patch.object(notify, "load_line_config", return_value=("token", USER_ID)), \
                 patch.object(notify, "send_line_messages") as send, \
                 patch.object(sys, "argv", ["run_and_notify", "--only", "電子資源列表"]), \
                 redirect_stdout(StringIO()):
                self.assertEqual(notify.main(), 1)
            run = json.loads(next(root.glob("*_完整報告.json")).read_text(encoding="utf-8"))[0]
            self.assertFalse(run["error_list"]["saved"])
            self.assertIn("PermissionError", run["error_list"]["error"])
            messages = send.call_args.args[2]
            self.assertEqual(len(messages), 3)
            self.assertNotIn("電子資源本次報錯：1 筆", messages[0])
            self.assertNotIn("CSV 尚未同步", messages[0])
            self.assertNotIn("PermissionError", messages[0])
            self.assertNotIn("CSV 對帳：一致", messages[0])
            self.assertIn("期刊", messages[1])

    def test_missing_resource_report_is_unsynchronized_flow_error(self):
        process = Mock()
        process.__enter__ = Mock(return_value=process)
        process.__exit__ = Mock(return_value=False)
        process.stdout = []
        process.wait.return_value = 1
        status = {}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(notify, "ROOT", root), patch.object(notify, "REPORT_DIR", root), \
                 patch.object(notify.subprocess, "Popen", return_value=process), \
                 patch.object(notify, "Timer"), patch.object(notify.錯誤清單, "update") as update, \
                 redirect_stdout(StringIO()):
                _, cases, _ = notify.run_suite(notify.SUITES[-1], None, 180, 1800, "missing",
                                              error_list_status=status)
        update.assert_not_called()
        self.assertFalse(status["saved"])
        self.assertEqual(status["batch"], "missing_列表檢測")
        self.assertTrue(all(not case["resource_record"] for case in cases))
        summary, failed, _ = notify.build_messages([
            {"name": "電子資源列表", "code": 1, "cases": cases, "error_list": status}
        ], datetime.now(timezone.utc))
        self.assertNotIn("電子資源本次報錯：0 筆；流程異常：1 件", summary)
        self.assertNotIn("CSV 尚未同步", summary)
        self.assertNotIn("【資源列表｜流程異常】1 件", failed)

    def test_csv_count_mismatch_is_kept_out_of_line(self):
        item = {"category": "資料庫", "position": 1, "name": "資源", "success": False, "status": "HTTP 403"}
        cases = notify.normalize("電子資源列表", [item, item], 1, notify.SUITES[-1][2])
        for counts in ((1, 2), (2, 1)):
            with self.subTest(counts=counts):
                run = {"name": "電子資源列表", "code": 1, "cases": cases,
                       "error_list": {"saved": True, "batch": "batch", "batch_rows": counts[0],
                                      "failure_count": counts[1], "total_rows": 8}}
                summary = notify.build_messages([run], datetime.now(timezone.utc))[0]
                self.assertNotIn("CSV 筆數不一致", summary)
                self.assertNotIn("CSV 對帳：一致", summary)

    def test_local_reconciliation_logs_errors_and_line_preserves_original_format(self):
        item = {"category": "電子書", "position": 120, "name": "測試電子書", "success": False,
                "status": "HTTP 503", "http_status": 503}
        cases = notify.normalize("電子資源列表", [item], 1, notify.SUITES[-1][2])
        run = {"name": "電子資源列表", "code": 1, "cases": cases,
               "error_list": {"batch": "private-batch", "saved": False, "error": "PermissionError"}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / "run.log"
            notify.write_reconciliation_log(run, log)
            saved = json.loads(log.read_text(encoding="utf-8").split("[RECONCILE] ")[1])
            self.assertFalse(saved["counts_match"])
            self.assertEqual(saved["csv"]["error"], "PermissionError")
            command = notify.suite_command(notify.SUITES[-1], progress_file=root / "progress.json")
            self.assertEqual(command[command.index("--progress-file") + 1], str(root / "progress.json"))
        messages = notify.build_messages([run], datetime(2026, 12, 28, 3, tzinfo=timezone.utc))
        self.assertEqual(messages[0], "一 圖書館 | 測試摘要\n時間：2026-12-28 11:00\n整體：0/1 項通過\n2-1 ERM資源列表❌")
        self.assertIn("【資源列表】1 筆", messages[1])
        self.assertIn("連線註解：HTTP 503 (服務暫時無法使用)", messages[1])
        for internal in ("private-batch", "PermissionError", "CSV", "批次內序號", "流程異常", "電子資源本次報錯"):
            self.assertNotIn(internal, "\n".join(messages))

    def test_truncated_resource_details_keep_total_counts_and_report_hint(self):
        item = {"category": "資料庫", "position": 1, "name": "長名稱" * 50,
                "success": False, "status": "HTTP 403"}
        cases = notify.normalize("電子資源列表", [item] * 100, 1, notify.SUITES[-1][2])
        run = {"name": "電子資源列表", "code": 1, "cases": cases,
               "error_list": {"saved": True, "batch": "batch", "failure_count": 100,
                              "batch_rows": 100, "total_rows": 150}}
        messages = notify.build_messages([run], datetime.now(timezone.utc))
        self.assertNotIn("電子資源本次報錯：100 筆", messages[0])
        self.assertNotIn("CSV 本批次：100 列", messages[0])
        self.assertIn("【資源列表】100 筆", messages[1])
        self.assertIn("超過 LINE 字數上限", messages[1])
        self.assertIn("JSON 報告", messages[1])
        self.assertTrue(all(notify.message_length(message) <= notify.LIMIT for message in messages))

    def test_report_limits_include_emoji_and_explain_omitted_cases(self):
        cases = [{"suite": "館藏查詢", "name": "書" * 100, "passed": True, "reason": ""}
                 for _ in range(100)]
        message = notify.detail_message("三 通過明細", cases)
        self.assertLessEqual(notify.message_length(message), notify.LIMIT)
        self.assertIn("超過 LINE 字數上限", message)
        self.assertIn("JSON 報告", message)
        with patch.object(notify, "urlopen") as send:
            with self.assertRaisesRegex(RuntimeError, "長度限制"):
                notify.send_line_messages("secret", USER_ID, ["😀" * (notify.LIMIT // 2 + 1)])
        send.assert_not_called()

    def test_failed_case_does_not_include_url(self):
        cases = notify.normalize("新書輪播", [{"section": "新書", "name": "A", "success": False,
            "reason": "缺圖", "url": "https://evil.example/?token=secret"}], 1, notify.SUITES[3][2])
        message = notify.detail_message("失敗", cases)
        self.assertIn("缺圖", message)
        self.assertNotIn("secret", message)
        self.assertNotIn("https://", message)
        self.assertIn(notify.SUITES[3][2], cases[0]["url"])

    def test_url_embedded_in_reason_is_removed_from_line(self):
        case = {"suite": "新書輪播", "name": "測試", "reason": "失敗 https://example.test/path",
                "classification": "未取得", "url": "https://aulib.asia.edu.tw/webpac/search.cfm"}
        message = notify.detail_message("失敗", [case])
        self.assertNotIn("https://", message)
        self.assertIn("失敗", message)

    def test_legacy_mode_uses_tesseract(self):
        self.assertEqual(login_module.resolve_captcha_mode({}, "gemini"), "tesseract")

    def test_tesseract_disagreement_retries_five_captcha_images(self):
        class Image:
            screenshot_as_png = b"png"

        events = []
        with patch.object(login_module, "open_login_form", return_value=Image()), \
             patch.object(login_module, "refresh_captcha", return_value=Image()) as refresh, \
             patch.object(login_module, "tesseract_command", return_value="tesseract"), \
             patch.object(login_module, "recognize_tesseract", return_value=["Y3F8", "X3F8", "Q3F8"]) as recognize, \
             redirect_stdout(StringIO()):
            with self.assertRaisesRegex(RuntimeError, "已達 5 次上限"):
                login(None, "https://aulib.asia.edu.tw/webpac/recommend.cfm", {}, "tesseract", False,
                      diagnostic=lambda event, image: events.append((event, image)))
        self.assertEqual(recognize.call_count, 5)
        self.assertEqual(refresh.call_count, 4)
        self.assertEqual([event[0]["stage"] for event in events].count("image_ready"), 5)
        self.assertEqual([event[0]["stage"] for event in events].count("recognition_error"), 5)
        self.assertTrue(all(image == b"png" for event, image in events if event["stage"] == "image_ready"))

    def test_tesseract_majority_submits_answer(self):
        from unittest.mock import Mock

        class Image:
            screenshot_as_png = b"png"

        driver = Mock()
        events = []
        with patch.object(login_module, "open_login_form", return_value=Image()), \
             patch.object(login_module, "tesseract_command", return_value="tesseract"), \
             patch.object(login_module, "recognize_tesseract", return_value=["Y3F8", "Y3F8", "X3F8"]), \
             patch.object(login_module, "WebDriverWait") as wait, \
             patch.object(login_module, "get_with_retries"), redirect_stdout(StringIO()):
            wait.return_value.until.return_value = True
            login(driver, "https://aulib.asia.edu.tw/webpac/recommend.cfm", {}, "tesseract", False,
                  diagnostic=lambda event, image: events.append(event))
        driver.find_element.return_value.send_keys.assert_called_once_with("Y3F8")
        self.assertIn("recognition", [event["stage"] for event in events])
        self.assertIn("accepted", [event["stage"] for event in events])

    def test_tesseract_disagreement_does_not_submit(self):
        class Image:
            screenshot_as_png = b"png"

        with patch.object(login_module, "MAX_CAPTCHA_ATTEMPTS", 1), \
             patch.object(login_module, "open_login_form", return_value=Image()), \
             patch.object(login_module, "tesseract_command", return_value="tesseract"), \
             patch.object(login_module, "recognize_tesseract", return_value=["Y3F8", "X3F8", "Q3F8"]), \
             redirect_stdout(StringIO()):
            with self.assertRaisesRegex(RuntimeError, "三次辨識未能"):
                login(None, "https://aulib.asia.edu.tw/webpac/recommend.cfm", {}, "tesseract", False)

    def test_tesseract_verifies_target_without_resubmitting_when_first_indicator_is_missing(self):
        from unittest.mock import Mock

        class Image:
            screenshot_as_png = b"png"

        driver = Mock()
        driver.switch_to.alert.text = ""
        events = []
        with patch.object(login_module, "open_login_form", return_value=Image()) as open_form, \
             patch.object(login_module, "tesseract_command", return_value="tesseract"), \
             patch.object(login_module, "recognize_tesseract", return_value=["Y3F8"] * 3), \
             patch.object(login_module, "WebDriverWait") as wait, \
             patch.object(login_module, "get_with_retries"), redirect_stdout(StringIO()):
            wait.return_value.until.side_effect = [TimeoutException(), True]
            login(driver, "https://aulib.asia.edu.tw/webpac/recommend.cfm", {}, "tesseract", False,
                  diagnostic=lambda event, image: events.append(event))
        open_form.assert_called_once()
        self.assertEqual([event["stage"] for event in events].count("submitted"), 1)
        self.assertEqual(events[-1]["stage"], "accepted")

    def test_captcha_waits_for_nonzero_loaded_image(self):
        class Image:
            def __init__(self, width):
                self.size = {"width": width, "height": 20}

            def is_displayed(self):
                return True

            def get_property(self, name):
                return {"complete": True, "naturalWidth": self.size["width"]}[name]

        first, second = Image(0), Image(40)

        class Driver:
            def __init__(self):
                self.images = iter((first, second))

            def find_element(self, *_):
                return next(self.images)

        class Wait:
            def __init__(self, driver, _timeout):
                self.driver = driver

            def until(self, condition):
                self.assertion = condition(self.driver)
                if self.assertion:
                    raise AssertionError("零寬圖片不應被接受")
                return condition(self.driver)

        with patch.object(login_module, "WebDriverWait", Wait):
            self.assertIs(login_module.wait_for_captcha_image(Driver()), second)

    def test_refresh_reopens_login_when_new_image_does_not_load(self):
        class Driver:
            def find_element(self, *_):
                return self

            def click(self):
                return None

        class Wait:
            def __init__(self, *_):
                pass

            def until(self, *_):
                return True

        marker = object()
        with patch.object(login_module, "WebDriverWait", Wait), \
             patch.object(login_module, "wait_for_captcha_image", side_effect=login_module.CaptchaImageTimeout("未載入")), \
             patch.object(login_module, "open_login_form", return_value=marker) as reopen:
            result = login_module.refresh_captcha(Driver(), object(), "https://aulib.asia.edu.tw/webpac/recommend.cfm", {})
        self.assertIs(result, marker)
        reopen.assert_called_once()

    def test_non_interactive_manual_captcha_stops_before_browser(self):
        with self.assertRaisesRegex(RuntimeError, "無人值守模式不可使用手動驗證碼"):
            login(None, "https://aulib.asia.edu.tw/webpac/recommend.cfm", {}, "manual", False)


if __name__ == "__main__":
    unittest.main()
