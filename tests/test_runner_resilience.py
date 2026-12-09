"""跨程序互斥、報告保全及 HTTP 200 連線回報的回歸。"""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from LINE通知 import run_and_notify as notify


ROOT = Path(__file__).resolve().parents[1]
LOCK_WORKER = r'''
import importlib
from pathlib import Path
import sys
import time

runner = importlib.import_module("LINE\u901a\u77e5.run_and_notify")
try:
    with runner.execution_lock(Path(sys.argv[1])):
        print("ACQUIRED", flush=True)
        if sys.argv[2] == "hold":
            time.sleep(60)
except RuntimeError:
    print("BLOCKED", flush=True)
    raise SystemExit(3)
'''


class RunnerResilienceTests(unittest.TestCase):
    @contextmanager
    def held_by_child(self, path):
        process = subprocess.Popen(
            [sys.executable, "-u", "-c", LOCK_WORKER, str(path), "hold"],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        ready = queue.Queue()
        reader = threading.Thread(target=lambda: ready.put(process.stdout.readline()), daemon=True)
        reader.start()
        try:
            self.assertEqual(ready.get(timeout=10).strip(), "ACQUIRED")
            yield process
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)
            reader.join(timeout=1)

    def run_contender(self, path):
        return subprocess.run(
            [sys.executable, "-u", "-c", LOCK_WORKER, str(path), "once"],
            cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", timeout=10, check=False,
        )

    def test_other_process_is_blocked_and_terminated_holder_releases_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "execution.lock"
            with self.held_by_child(path) as holder:
                blocked = self.run_contender(path)
                self.assertEqual(blocked.returncode, 3, blocked.stderr)
                self.assertEqual(blocked.stdout.strip(), "BLOCKED")
                holder.kill()
                holder.wait(timeout=10)
                acquired = self.run_contender(path)
                self.assertEqual(acquired.returncode, 0, acquired.stderr)
                self.assertEqual(acquired.stdout.strip(), "ACQUIRED")

    def test_replace_failure_preserves_previous_report_and_cleans_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "combined.json"
            previous = [{"name": "館藏查詢", "code": 0, "cases": []}]
            path.write_text(json.dumps(previous, ensure_ascii=False), encoding="utf-8")
            before = path.read_bytes()
            with patch.object(notify.os, "replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaisesRegex(OSError, "simulated replace failure"):
                    notify.save_combined_report(path, [{"name": "新結果"}])
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), previous)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_suite_timeout_keeps_checkpoint_and_marks_remaining_work_incomplete(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "圖書館" / "檢測功能"
            scripts.mkdir(parents=True)
            data = [{"language": "中文", "word": "心理", "errors": [],
                     "books": {str(p): {"name": f"Book {p}", "opened": True}
                               for p in (1, 5, 10)}}]
            source = (
                "import json, pathlib, sys, time\n"
                "report = pathlib.Path(sys.argv[sys.argv.index('--report-json')+1])\n"
                f"report.write_text(json.dumps({data!r}), encoding='utf-8')\n"
                "print('CHECKPOINT_SAVED', flush=True)\n"
                "time.sleep(30)\n"
            )
            (scripts / "館藏查詢.py").write_text(source, encoding="utf-8")
            with patch.object(notify, "ROOT", root), patch.object(notify, "REPORT_DIR", root), \
                 redirect_stdout(StringIO()):
                code, cases, log = notify.run_suite(notify.SUITES[0], None, 180, 1, "checkpoint")
            self.assertEqual(code, 1)
            self.assertEqual(len(cases), 2)
            self.assertTrue(cases[0]["passed"])
            self.assertEqual(cases[0]["name"], "中文 心理")
            self.assertEqual([book["name"] for book in cases[0]["books"]],
                             ["Book 1", "Book 5", "Book 10"])
            self.assertEqual(cases[1]["name"], "檢測未完成")
            self.assertFalse(cases[1]["passed"])
            self.assertEqual(cases[1]["reason"], "需要人工測試")
            self.assertIn("執行超過 1 秒", cases[1]["original_reason"])
            self.assertIn("已完成結果已保留", cases[1]["original_reason"])
            self.assertIn("CHECKPOINT_SAVED", log.read_text(encoding="utf-8"))
            self.assertEqual(json.loads((root / "checkpoint_館藏查詢.json").read_text(encoding="utf-8")), data)

    def test_later_suite_exception_keeps_previous_suite_in_combined_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reports = root / "reports"
            completed = {"suite": "館藏查詢", "name": "中文 心理", "passed": True,
                         "reason": "", "url": notify.SUITES[0][2]}
            with patch.object(notify, "ROOT", root), patch.object(notify, "REPORT_DIR", reports), \
                 patch.object(notify, "run_suite", side_effect=[
                     (0, [completed], reports / "first.log"), RuntimeError("simulated later failure")
                 ]) as run, patch.object(notify, "send_line_messages") as send, \
                 patch.object(sys, "argv", ["run_and_notify.py", "--no-line"]), \
                 redirect_stdout(StringIO()), redirect_stderr(StringIO()) as error:
                code = notify.main()
            self.assertEqual(code, 2)
            self.assertEqual(run.call_count, 2)
            send.assert_not_called()
            self.assertIn("simulated later failure", error.getvalue())
            combined = list(reports.glob("*_完整報告.json"))
            self.assertEqual(len(combined), 1)
            self.assertEqual(json.loads(combined[0].read_text(encoding="utf-8")),
                             [{"name": "館藏查詢", "code": 0, "cases": [completed]}])

    def test_http_200_conditions_remain_passed_with_explanatory_line_notes(self):
        conditions = {
            "資源登入未完成": "仍需資源登入",
            "目的頁沒有可讀內容": "目的頁沒有可讀內容",
        }
        for condition, note in conditions.items():
            with self.subTest(condition=condition):
                item = {"category": "電子書", "position": 38, "name": "Book",
                        "success": True, "status": "HTTP 200", "http_status": 200,
                        "page_condition": condition}
                cases = notify.normalize("電子資源列表", [item], 0, notify.SUITES[-1][2])
                self.assertEqual(len(cases), 1)
                self.assertTrue(cases[0]["passed"])
                self.assertEqual(cases[0]["reason"], f"HTTP 200 (連線成功；{note})")
                message = notify.detail_message("三 通過明細", cases)
                self.assertIn("✅", message)
                self.assertIn(f"連線註解：HTTP 200 (連線成功；{note})", message)

    def test_verification_reports_never_appear_as_passed_in_line(self):
        for status, condition in (("需要人工測試", ""), ("HTTP 200", "安全驗證未完成"),
                                  ("認證跳轉未完成", ""), ("HTTP 403", "機器人驗證")):
            with self.subTest(status=status, condition=condition):
                item = {"category": "資料庫", "position": 107, "name": "Ingenta",
                        "success": True, "status": status, "http_status": 200, "page_condition": condition}
                cases = notify.normalize("電子資源列表", [item], 0, notify.SUITES[-1][2])
                self.assertFalse(cases[0]["passed"])
                self.assertEqual(cases[0]["reason"], "需要人工測試")
                self.assertIn("連線註解：需要人工測試", notify.detail_message("未通過明細", cases))


if __name__ == "__main__":
    unittest.main()
