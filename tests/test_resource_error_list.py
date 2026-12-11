"""CSV 累計、恢復、批次去重與保存失敗保護。"""
import csv
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from 電子資源 import 錯誤清單 as errors


class ErrorListTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.directory = self.root / "錯誤資源清單"
        patcher = patch.object(errors, "ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def update(self, items, batch="one", at="2026-12-08T14:00:00+08:00"):
        errors.update(items, batch, directory=self.directory, checked_at=at)

    def rows(self, category="資料庫"):
        with (self.directory / errors.FILENAME).open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        return rows if category is None else [row for row in rows if row["資源類型"] == category]

    def write_legacy(self, category, rows):
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{category}.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=errors.FIELDS)
            writer.writeheader()
            writer.writerows({field: row[field] for field in errors.FIELDS} for row in rows)
        return path

    def write_csv(self, fields, rows):
        path = self.directory / errors.FILENAME
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        return path

    def item(self, **changes):
        return {**dict(category="資料庫", name='資源, "A"\n第二行', position=1,
                       resource_key="key-a", success=False, status="HTTP 403", http_status=403,
                       reason="拒絕存取", connection_url="https://user:secret@example.org/a?token=secret#x"),
                **changes}

    def test_single_csv_roundtrip_includes_categories_and_excludes_non_resource_failures(self):
        self.update([self.item(), self.item(category="電子書", resource_key="book"),
                     self.item(category="電子期刊", success=True),
                     self.item(name="清單或進度檢查"), self.item(category="登入或進度")])
        self.assertEqual([path.name for path in self.directory.glob("*.csv")], [errors.FILENAME])
        self.assertEqual(len(self.rows(None)), 2)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows()[0]["資源名稱"], self.item()["name"])
        self.assertEqual(self.rows()[0]["目的網址"], "https://example.org/a")
        self.assertEqual(len(self.rows("電子書")), 1)
        self.assertEqual(self.rows("電子期刊"), [])
        self.assertTrue((self.directory / errors.FILENAME).read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_same_key_and_name_in_different_categories_are_tracked_separately(self):
        self.update([self.item(), self.item(category="電子書")])
        self.update([self.item(success=True)], "two", "2026-12-09T14:00:00+08:00")
        self.assertEqual(len(self.rows(None)), 2)
        self.assertEqual(self.rows()[0]["追蹤狀態"], "已恢復")
        self.assertEqual(self.rows("電子書")[0]["追蹤狀態"], "待確認")

    def test_updates_and_recovery_keep_manual_values_extra_columns_and_header_order(self):
        self.update([self.item()])
        rows = self.rows(None)
        rows[0].update({"人工測試": '已確認, "可用"\n待追蹤', "簽名": "測試人員", "備註": "請保留"})
        fields = ["簽名", *errors.FIELDS, "備註", "人工測試"]
        path = self.write_csv(fields, rows)

        self.update([self.item(position=2), self.item(name="新資源", resource_key="key-new")],
                    "two", "2026-12-09T14:00:00+08:00")
        self.update([self.item(success=True)], "three", "2026-12-10T14:00:00+08:00")
        self.update([self.item(success=True)], "three", "2026-12-10T14:00:00+08:00")

        actual_fields, actual = errors.read_csv(path)
        self.assertEqual(actual_fields, fields)
        self.assertEqual(actual[0]["人工測試"], rows[0]["人工測試"])
        self.assertEqual(actual[0]["簽名"], "測試人員")
        self.assertEqual(actual[0]["備註"], "請保留")
        self.assertEqual(actual[0]["報錯次數"], "2")
        self.assertEqual(actual[0]["追蹤狀態"], "已恢復")
        self.assertTrue(all(actual[1][field] == "" for field in (*errors.MANUAL_FIELDS, "備註")))

    def test_old_csv_gains_blank_manual_columns_without_losing_history(self):
        self.update([self.item()])
        old_rows = [{field: row[field] for field in errors.FIELDS} for row in self.rows(None)]
        path = self.write_csv(errors.FIELDS, old_rows)
        self.update([])
        fields, rows = errors.read_csv(path)
        self.assertEqual(fields, [*errors.FIELDS, *errors.MANUAL_FIELDS])
        self.assertEqual([{field: row[field] for field in errors.FIELDS} for row in rows], old_rows)
        self.assertTrue(all(rows[0][field] == "" for field in errors.MANUAL_FIELDS))

    def test_header_only_csv_keeps_extra_columns_when_first_resource_is_added(self):
        self.directory.mkdir()
        fields = [*errors.FIELDS, *errors.MANUAL_FIELDS, "備註"]
        path = self.write_csv(fields, [])
        self.update([self.item()])
        actual_fields, rows = errors.read_csv(path)
        self.assertEqual(actual_fields, fields)
        self.assertEqual(rows[0]["備註"], "")

    def test_malformed_csv_is_rejected_without_overwriting_it(self):
        self.directory.mkdir()
        for kind in ("missing", "duplicate", "extra_value", "missing_value"):
            with self.subTest(kind=kind):
                fields = list(errors.FIELDS)
                if kind == "missing":
                    fields.remove("資源識別碼")
                elif kind == "duplicate":
                    fields.append("簽名")
                    fields.append("簽名")
                path = self.write_csv(fields, [])
                if kind in ("extra_value", "missing_value"):
                    with path.open("a", encoding="utf-8", newline="") as stream:
                        csv.writer(stream).writerow([""] * (len(fields) + (1 if kind == "extra_value" else -1)))
                before = path.read_bytes()
                with self.assertRaises(ValueError):
                    self.update([self.item()])
                self.assertEqual(path.read_bytes(), before)

    def test_migrates_four_legacy_files_and_preserves_history_exactly(self):
        self.update([self.item(), self.item(category="電子書")])
        self.update([self.item()], "two", "2026-12-09T14:00:00+08:00")
        self.update([self.item(success=True)], "three", "2026-12-10T14:00:00+08:00")
        before = self.rows(None)
        legacy_paths = [self.write_legacy(category, self.rows(category)) for category in errors.CATEGORIES]
        (self.directory / errors.FILENAME).unlink()
        self.update([], "migration")
        self.assertEqual(self.rows(None), before)
        self.assertTrue(all(not path.exists() for path in legacy_paths))
        self.assertEqual([path.name for path in self.directory.glob("*.csv")], [errors.FILENAME])

    def test_migration_save_failure_keeps_legacy_files_and_cleans_temporary_file(self):
        self.update([self.item()])
        legacy = self.write_legacy("資料庫", self.rows())
        before = legacy.read_bytes()
        combined = self.directory / errors.FILENAME
        combined.unlink()
        with patch.object(errors.os, "replace", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                self.update([], "migration")
        self.assertEqual(legacy.read_bytes(), before)
        self.assertFalse(combined.exists())
        self.assertEqual(list(self.directory.glob("*.tmp")), [])

    def test_legacy_merge_keeps_manual_values_from_main_and_imports_extra_columns(self):
        self.update([self.item()])
        rows = self.rows(None)
        rows[0].update({"人工測試": "主清單確認", "簽名": "主清單簽名"})
        self.write_csv([*errors.FIELDS, *errors.MANUAL_FIELDS], rows)
        legacy = {**rows[0], "最近檢測時間": "2026-12-09T14:00:00+08:00",
                  "人工測試": "", "簽名": "舊清單簽名", "備註": "舊清單註記"}
        legacy_path = self.directory / "資料庫.csv"
        with legacy_path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=[*errors.FIELDS, *errors.MANUAL_FIELDS, "備註"])
            writer.writeheader()
            writer.writerow(legacy)
        self.update([], "migration")
        row = self.rows()[0]
        self.assertEqual(row["人工測試"], "主清單確認")
        self.assertEqual(row["簽名"], "主清單簽名")
        self.assertEqual(row["備註"], "舊清單註記")
        self.assertFalse(legacy_path.exists())

    def test_migration_cleanup_retry_keeps_latest_recovery_and_does_not_double_counts(self):
        self.update([self.item()])
        old = self.rows()
        self.update([self.item()], "two", "2026-12-09T14:00:00+08:00")
        self.update([self.item(success=True)], "three", "2026-12-10T14:00:00+08:00")
        before = self.rows(None)
        legacy = self.write_legacy("資料庫", old)
        unlink = Path.unlink
        def fail_cleanup(path, *args, **kwargs):
            if path == legacy:
                raise PermissionError("legacy file is open")
            return unlink(path, *args, **kwargs)
        with patch.object(Path, "unlink", fail_cleanup):
            with self.assertRaises(PermissionError):
                self.update([], "migration")
        self.assertTrue(legacy.exists())
        self.update([], "migration-retry")
        self.assertFalse(legacy.exists())
        self.assertEqual(self.rows(None), before)

    def test_deduplicates_batch_preserves_unchecked_and_marks_recovery(self):
        self.update([self.item(), self.item(name="另一資源", resource_key="key-b")])
        self.update([self.item()])
        self.assertEqual(self.rows()[0]["報錯次數"], "1")
        self.update([self.item(position=99)], "two", "2026-12-09T14:00:00+08:00")
        self.assertEqual(self.rows()[0]["報錯次數"], "2")
        self.assertEqual(self.rows()[0]["清單筆次"], "99")
        self.update([self.item(success=True)], "three", "2026-12-10T14:00:00+08:00")
        row, untouched = self.rows()
        self.assertEqual(row["追蹤狀態"], "已恢復")
        self.assertEqual(row["錯誤狀態"], "HTTP 403")
        self.assertEqual(row["報錯次數"], "2")
        self.assertEqual(untouched["最近檢測批次"], "one")
        self.update([self.item()], "older", "2026-12-08T14:00:00+08:00")
        self.assertEqual(self.rows()[0]["追蹤狀態"], "已恢復")

    def test_historical_resource_without_key_matches_future_check(self):
        self.update([self.item(resource_key="")])
        self.update([self.item(success=True)], "two", "2026-12-09T14:00:00+08:00")
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows()[0]["資源識別碼"], "key-a")
        self.assertEqual(self.rows()[0]["追蹤狀態"], "已恢復")

    def test_http_200_verification_is_tracked_as_manual_testing_instead_of_recovery(self):
        self.update([self.item()])
        self.update([self.item(success=True, status="HTTP 200", http_status=200,
                               reason="", page_condition="安全驗證未完成")],
                    "two", "2026-12-09T14:00:00+08:00")
        row = self.rows()[0]
        self.assertEqual(row["追蹤狀態"], "待確認")
        self.assertEqual(row["最近檢測結果"], "需要人工測試")
        self.assertEqual(row["錯誤狀態"], "需要人工測試")
        self.assertEqual(row["連線註解"], "需要人工測試")
        self.assertEqual(row["HTTP狀態"], "200")

    def test_atomic_write_failure_preserves_existing_csv(self):
        self.update([self.item()])
        before = (self.directory / errors.FILENAME).read_bytes()
        with patch.object(errors.os, "replace", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                self.update([self.item()], "two", "2026-12-09T14:00:00+08:00")
        self.assertEqual((self.directory / errors.FILENAME).read_bytes(), before)
        self.assertEqual(list(self.directory.glob("*.tmp")), [])

    def test_listing_completion_updates_csv_without_line_or_json_report(self):
        from 電子資源 import 列表檢測 as listing

        def check_category(_driver, category, _data, results, _progress, _report):
            results.append(self.item(category=category))

        with patch.object(errors, "DIRECTORY", self.directory), \
             patch.object(listing.sys, "argv", ["列表檢測", "--progress-file", str(self.root / "progress.json"),
                                               "--operation-log", str(self.root / "operations.jsonl")]), \
             patch.object(listing, "open_page", return_value=Mock()), \
             patch.object(listing, "load_config", return_value={}), \
             patch.object(listing, "resolve_captcha_mode", return_value="tesseract"), \
             patch.object(listing, "submit_login"), patch.object(listing, "authenticated", return_value=True), \
             patch.object(listing, "check_category", side_effect=check_category), patch("builtins.print"):
            self.assertEqual(listing.main(), 1)
        self.assertEqual(self.rows()[0]["報錯次數"], "1")
        self.assertEqual(len(list(self.directory.glob("*.csv"))), 1)

    def test_runner_imports_saved_resource_results_after_process_timeout(self):
        from LINE通知 import run_and_notify as notify
        report = self.root / "timeout_列表檢測.json"
        report.write_text(json.dumps([self.item()]), encoding="utf-8")
        process = Mock()
        process.__enter__ = Mock(return_value=process)
        process.__exit__ = Mock(return_value=False)
        process.stdout = []
        process.poll.return_value = 1
        process.wait.return_value = 1

        def start_timer(_seconds, callback):
            # 模擬強制終止後已保存部分逐筆報告的情況。
            timer = Mock()
            timer.start.side_effect = callback
            process.poll.return_value = None
            return timer

        with patch.object(errors, "DIRECTORY", self.directory), \
             patch.object(notify, "ROOT", self.root), patch.object(notify, "REPORT_DIR", self.root), \
             patch.object(notify.subprocess, "Popen", return_value=process), \
             patch.object(notify.subprocess, "run"), patch.object(notify, "Timer", side_effect=start_timer), \
             patch("builtins.print"):
            code, cases, _log = notify.run_suite(notify.SUITES[-1], None, 180, 1, "timeout")
        self.assertEqual(code, 1)
        self.assertEqual(self.rows()[0]["報錯次數"], "1")
        self.assertTrue(any(case["name"] == "檢測未完成" for case in cases))

    def test_listing_csv_failure_keeps_json_results_and_cleans_up_browser(self):
        from 電子資源 import 列表檢測 as listing

        def check_category(_driver, category, _data, results, _progress, _report):
            results.append(self.item(category=category, success=True, status="HTTP 200", http_status=200))

        for failure in (PermissionError("CSV is open"), ValueError("bad columns"), RuntimeError("lock failed")):
            with self.subTest(failure=type(failure).__name__):
                driver = Mock()
                report = self.root / "report.json"
                trace_before = listing.ACTIVE.get()
                with patch.object(errors, "update", side_effect=failure), \
                     patch.object(listing.sys, "argv", ["列表檢測", "--report-json", str(report),
                         "--progress-file", str(self.root / "progress.json"),
                         "--operation-log", str(self.root / "operations.jsonl")]), \
                     patch.object(listing, "open_page", return_value=driver), \
                     patch.object(listing, "load_config", return_value={}), \
                     patch.object(listing, "resolve_captcha_mode", return_value="tesseract"), \
                     patch.object(listing, "submit_login"), patch.object(listing, "authenticated", return_value=True), \
                     patch.object(listing, "PER_RUN", 1), \
                     patch.object(listing, "check_category", side_effect=check_category), \
                     redirect_stdout(StringIO()) as output:
                    self.assertEqual(listing.main(), 0)
                self.assertEqual(len(json.loads(report.read_text(encoding="utf-8"))), len(errors.CATEGORIES))
                self.assertIn("[WARN] 錯誤資源清單 CSV 更新失敗", output.getvalue())
                self.assertIn(type(failure).__name__, output.getvalue())
                driver.quit.assert_called_once()
                self.assertIs(listing.ACTIVE.get(), trace_before)

    def test_runner_csv_failure_still_saves_complete_report_and_sends_three_messages(self):
        from LINE通知 import run_and_notify as notify

        def start_process(command, **_kwargs):
            report = Path(command[command.index("--report-json") + 1])
            report.write_text(json.dumps([self.item(success=True, status="HTTP 200", http_status=200,
                                                    reason="")]), encoding="utf-8")
            process = Mock()
            process.__enter__ = Mock(return_value=process)
            process.__exit__ = Mock(return_value=False)
            process.stdout = ["[PASS] 資源連線成功\n"]
            process.wait.return_value = 0
            return process

        for failure in (PermissionError("CSV is open"), ValueError("bad columns"), RuntimeError("lock failed")):
            with self.subTest(failure=type(failure).__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with patch.object(notify, "ROOT", root), patch.object(notify, "REPORT_DIR", root), \
                     patch.object(notify.subprocess, "Popen", side_effect=start_process), \
                     patch.object(notify, "Timer"), patch.object(errors, "update", side_effect=failure), \
                     patch.object(notify, "load_line_config", return_value=("test-token", None)), \
                     patch.object(notify, "send_line_messages") as send, \
                     patch.object(notify.sys, "argv", ["run_and_notify", "--only", "電子資源列表", "--broadcast"]), \
                     redirect_stdout(StringIO()) as output:
                    self.assertEqual(notify.main(), 0)
                send.assert_called_once()
                messages = send.call_args.args[2]
                self.assertEqual(len(messages), 3)
                self.assertTrue(send.call_args.kwargs["broadcast"])
                self.assertIn("2-1 ERM資源列表✅", messages[0])
                combined = next(root.glob("*_完整報告.json"))
                runs = json.loads(combined.read_text(encoding="utf-8"))
                self.assertEqual(len(runs), 1)
                self.assertEqual(runs[0]["name"], "電子資源列表")
                self.assertTrue(runs[0]["cases"][0]["passed"])
                log = next(root.glob("*_列表檢測.log")).read_text(encoding="utf-8")
                self.assertIn("CSV 更新失敗", log)
                self.assertIn(type(failure).__name__, log)
                self.assertIn("CSV 更新失敗", output.getvalue())


if __name__ == "__main__":
    unittest.main()
