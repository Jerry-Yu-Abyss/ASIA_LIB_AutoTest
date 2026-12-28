"""逐次報錯、同報告重讀、恢復、舊資料及保存失敗保護。"""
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
        return errors.update(items, batch, directory=self.directory, checked_at=at)

    def rows(self, category="資料庫"):
        _, rows = errors.read_csv(self.directory / errors.FILENAME)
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

    def test_date_separators_are_inserted_once_per_day_and_excluded_from_counts(self):
        self.update([self.item()], "first")
        self.update([self.item()], "same-day", "2026-12-08T18:00:00+08:00")
        stats = self.update([self.item()], "next-day", "2026-12-28T09:00:00+08:00")
        _, physical = errors.read_csv(self.directory / errors.FILENAME, include_separators=True)
        self.assertEqual([row["資源識別碼"] for row in physical],
                         ["以下為12/8 測試內容", "key-a", "key-a", "以下為12/28 測試內容", "key-a"])
        self.assertEqual(stats, {"batch": "next-day", "failure_count": 1, "batch_rows": 1, "total_rows": 3})
        self.assertEqual(len(self.rows(None)), 3)
        self.assertEqual([row["報錯次數"] for row in self.rows()], ["1", "2", "3"])
        before = (self.directory / errors.FILENAME).read_bytes()
        self.update([self.item()], "next-day", "2026-12-28T09:05:00+08:00")
        self.assertEqual((self.directory / errors.FILENAME).read_bytes(), before)

    def test_adding_separators_to_existing_csv_preserves_all_resource_data(self):
        self.update([self.item()])
        row = self.rows()[0]
        row.update({"人工測試": '已確認, "可用"\n待追蹤', "簽名": "測試人員", "備註": "需保留"})
        fields = ["簽名", *errors.FIELDS, "備註", *errors.EVENT_FIELDS, "人工測試"]
        self.write_csv(fields, [row])
        self.update([])
        actual_fields, actual = errors.read_csv(self.directory / errors.FILENAME)
        self.assertEqual(actual_fields, fields)
        self.assertEqual(actual, [row])
        _, physical = errors.read_csv(self.directory / errors.FILENAME, include_separators=True)
        self.assertEqual(physical[0]["簽名"], "以下為12/8 測試內容")
        self.assertTrue(all(not value for field, value in physical[0].items() if field != "簽名"))

    def test_recovery_does_not_move_original_failure_to_another_date(self):
        self.update([self.item()])
        stats = self.update([self.item(success=True)], "recovered", "2026-12-28T09:00:00+08:00")
        _, physical = errors.read_csv(self.directory / errors.FILENAME, include_separators=True)
        self.assertEqual(len(physical), 2)
        self.assertEqual(physical[0]["資源識別碼"], "以下為12/8 測試內容")
        self.assertEqual(physical[1]["追蹤狀態"], "已恢復")
        self.assertEqual(stats["batch_rows"], 0)
        self.assertEqual(stats["total_rows"], 1)

    def test_date_separators_use_taipei_dates_and_distinguish_years(self):
        self.update([self.item()], "one", "2026-12-27T17:00:00+00:00")
        self.update([self.item()], "two", "2026-12-28T10:00:00+08:00")
        self.update([self.item()], "three", "2027-12-28T10:00:00+08:00")
        _, physical = errors.read_csv(self.directory / errors.FILENAME, include_separators=True)
        self.assertEqual([row["資源識別碼"] for row in physical if errors.is_date_separator(row)],
                         ["以下為12/28 測試內容", "以下為12/28 測試內容"])
        self.assertEqual(len(self.rows()), 3)

    def test_separator_text_inside_a_resource_or_manual_note_is_not_removed(self):
        self.update([self.item(name="以下為12/28 測試內容")])
        row = self.rows()[0]
        row["人工測試"] = "以下為12/28 測試內容"
        fields = [*errors.FIELDS, *errors.MANUAL_FIELDS, *errors.EVENT_FIELDS]
        self.write_csv(fields, [row])
        self.update([])
        self.assertEqual(self.rows(), [row])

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
        fields = ["簽名", *errors.FIELDS, *errors.EVENT_FIELDS, "備註", "人工測試"]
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
        self.assertEqual(actual[0]["報錯次數"], "1")
        self.assertEqual(actual[0]["追蹤狀態"], "已恢復")
        self.assertEqual(actual[1]["報錯次數"], "2")
        self.assertEqual(actual[1]["追蹤狀態"], "已恢復")
        self.assertEqual(len(actual), 3)
        self.assertTrue(all(row[field] == "" for row in actual[1:]
                            for field in (*errors.MANUAL_FIELDS, "備註")))

    def test_old_csv_gains_blank_manual_columns_without_losing_history(self):
        self.update([self.item()])
        old_rows = [{field: row[field] for field in errors.FIELDS} for row in self.rows(None)]
        path = self.write_csv(errors.FIELDS, old_rows)
        self.update([])
        fields, rows = errors.read_csv(path)
        self.assertEqual(fields, [*errors.FIELDS, *errors.MANUAL_FIELDS, *errors.EVENT_FIELDS])
        self.assertEqual([{field: row[field] for field in errors.FIELDS} for row in rows], old_rows)
        self.assertTrue(all(rows[0][field] == "" for field in errors.MANUAL_FIELDS))
        self.assertTrue(all(rows[0][field] == "" for field in errors.EVENT_FIELDS))

    def test_header_only_csv_keeps_extra_columns_when_first_resource_is_added(self):
        self.directory.mkdir()
        fields = [*errors.FIELDS, *errors.MANUAL_FIELDS, "備註"]
        path = self.write_csv(fields, [])
        self.update([self.item()])
        actual_fields, rows = errors.read_csv(path)
        self.assertEqual(actual_fields, [*fields, *errors.EVENT_FIELDS])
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
        before = self.rows(None)
        # 模擬舊版彙總列：既有次數及恢復狀態不可因新規則重建或展開。
        before[0].update({"報錯次數": "5", "追蹤狀態": "已恢復", "最近檢測結果": "通過"})
        for row in before:
            for field in errors.EVENT_FIELDS:
                row[field] = ""
        self.write_csv([*errors.FIELDS, *errors.MANUAL_FIELDS, *errors.EVENT_FIELDS], before)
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
        for field in errors.EVENT_FIELDS:
            rows[0][field] = ""
        self.write_csv([*errors.FIELDS, *errors.MANUAL_FIELDS, *errors.EVENT_FIELDS], rows)
        legacy = {**{field: rows[0][field] for field in (*errors.FIELDS, *errors.MANUAL_FIELDS)},
                  "最近檢測時間": "2026-12-09T14:00:00+08:00",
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
        for field in errors.EVENT_FIELDS:
            old[0][field] = ""
        self.write_csv([*errors.FIELDS, *errors.MANUAL_FIELDS, *errors.EVENT_FIELDS], old)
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

    def test_appends_next_batch_preserves_unchecked_and_marks_all_occurrences_recovered(self):
        self.update([self.item(), self.item(name="另一資源", resource_key="key-b")])
        self.update([self.item()])
        self.assertEqual(self.rows()[0]["報錯次數"], "1")
        self.update([self.item(position=99)], "two", "2026-12-09T14:00:00+08:00")
        self.assertEqual(self.rows()[0]["報錯次數"], "1")
        self.assertEqual(self.rows()[2]["報錯次數"], "2")
        self.assertEqual(self.rows()[2]["清單筆次"], "99")
        self.update([self.item(success=True)], "three", "2026-12-10T14:00:00+08:00")
        row, untouched, later = self.rows()
        self.assertEqual(row["追蹤狀態"], "已恢復")
        self.assertEqual(row["錯誤狀態"], "HTTP 403")
        self.assertEqual(row["報錯次數"], "1")
        self.assertEqual(later["報錯次數"], "2")
        self.assertEqual(later["追蹤狀態"], "已恢復")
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
        row = self.rows()[-1]
        self.assertEqual(row["追蹤狀態"], "待確認")
        self.assertEqual(row["最近檢測結果"], "需要人工測試")
        self.assertEqual(row["錯誤狀態"], "需要人工測試")
        self.assertEqual(row["連線註解"], "需要人工測試")
        self.assertEqual(row["HTTP狀態"], "200")

    def test_repeated_failures_each_have_a_row_and_replaying_report_adds_nothing(self):
        items = [self.item(), self.item(success=True, resource_key="other"),
                 self.item(position=1, status="HTTP 404", http_status=404, reason="不存在"),
                 self.item(name="清單或進度檢查"), self.item(category="登入或進度")]
        stats = self.update(items)
        original = self.rows(None)
        self.assertEqual(stats, {"batch": "one", "failure_count": 2, "batch_rows": 2, "total_rows": 2})
        self.assertEqual([row["批次內序號"] for row in original], ["1", "3"])
        self.assertEqual([row["報錯次數"] for row in original], ["1", "2"])
        self.assertEqual([row["錯誤狀態"] for row in original], ["HTTP 403", "HTTP 404"])
        # 子程序在開始時記時間，父程序以檔案時間重讀，仍應辨識同一事件。
        self.assertEqual(self.update(items, at="2026-12-08T14:05:00+08:00"), stats)
        self.assertEqual(self.rows(None), original)
        stats = self.update([self.item()], "two", "2026-12-09T14:00:00+08:00")
        self.assertEqual(stats["batch_rows"], 1)
        self.assertEqual(stats["total_rows"], 3)
        self.assertEqual(self.rows(None)[:2], original)
        self.assertEqual(self.rows()[-1]["報錯次數"], "3")

    def test_success_between_failures_does_not_erase_events_or_recover_future_failure_on_replay(self):
        items = [self.item(), self.item(success=True), self.item(status="HTTP 404", http_status=404)]
        self.update(items)
        before = self.rows()
        self.assertEqual([row["追蹤狀態"] for row in before], ["已恢復", "待確認"])
        self.assertEqual([row["報錯次數"] for row in before], ["1", "2"])
        self.update(items, at="2026-12-08T14:05:00+08:00")
        after = self.rows()
        self.assertEqual([row["追蹤狀態"] for row in after], ["已恢復", "待確認"])
        for previous, row in zip(before, after):
            for field in ("報錯批次", "批次內序號", "錯誤狀態", "首次報錯時間", "最近報錯時間"):
                self.assertEqual(row[field], previous[field])

    def test_success_after_repeated_failures_keeps_both_events_and_original_source(self):
        errors.update([self.item(), self.item()], "one", directory=self.directory,
                      checked_at="2026-12-08T14:00:00+08:00", source="original.json")
        before = self.rows()
        self.update([self.item(success=True, position=20)], "two", "2026-12-09T14:00:00+08:00")
        after = self.rows()
        self.assertEqual(len(after), 2)
        self.assertTrue(all(row["追蹤狀態"] == "已恢復" for row in after))
        for previous, row in zip(before, after):
            for field in (*errors.EVENT_FIELDS, "來源報告", "清單筆次", "錯誤狀態", "報錯次數"):
                self.assertEqual(row[field], previous[field])

    def test_old_aggregate_is_preserved_and_new_event_continues_count(self):
        self.update([self.item()])
        row = self.rows()[0]
        row.update({"報錯次數": "7", "人工測試": "舊人工內容", "簽名": "原簽名"})
        old = {field: row[field] for field in (*errors.FIELDS, *errors.MANUAL_FIELDS)}
        self.write_csv(list(old), [old])
        self.update([self.item()], "two", "2026-12-09T14:00:00+08:00")
        historical, event = self.rows()
        self.assertEqual({field: historical[field] for field in old}, old)
        self.assertTrue(all(historical[field] == "" for field in errors.EVENT_FIELDS))
        self.assertEqual(event["報錯次數"], "8")
        self.assertTrue(all(event[field] == "" for field in errors.MANUAL_FIELDS))

    def test_same_name_with_distinct_keys_is_not_recovered_together(self):
        self.update([self.item(), self.item(resource_key="key-b")])
        self.update([self.item(success=True)], "two", "2026-12-09T14:00:00+08:00")
        self.assertEqual([row["追蹤狀態"] for row in self.rows()], ["已恢復", "待確認"])
        self.assertEqual([row["報錯次數"] for row in self.rows()], ["1", "1"])

    def test_unambiguous_keyed_success_recovers_both_keyless_history_and_new_event(self):
        self.update([self.item(resource_key="")])
        self.update([self.item()], "two", "2026-12-09T14:00:00+08:00")
        self.update([self.item(success=True)], "three", "2026-12-10T14:00:00+08:00")
        self.assertEqual([row["追蹤狀態"] for row in self.rows()], ["已恢復", "已恢復"])
        self.assertEqual([row["資源識別碼"] for row in self.rows()], ["key-a", "key-a"])

    def test_ambiguous_keyless_history_does_not_recover_with_one_of_two_distinct_keys(self):
        self.update([self.item(resource_key=""), self.item(resource_key="key-a"),
                     self.item(resource_key="key-b")])
        self.update([self.item(success=True)], "two", "2026-12-09T14:00:00+08:00")
        self.assertEqual([row["追蹤狀態"] for row in self.rows()], ["待確認", "已恢復", "待確認"])

    def test_older_report_inherits_latest_failure_when_latest_check_times_tie(self):
        self.update([self.item()])
        self.update([self.item(success=True), self.item()], "two", "2026-12-09T14:00:00+08:00")
        stats = self.update([self.item()], "older", "2026-12-07T14:00:00+08:00")
        row = self.rows()[-1]
        self.assertEqual(stats["batch_rows"], 1)
        self.assertEqual(row["追蹤狀態"], "待確認")
        self.assertEqual(row["最近檢測結果"], "未通過")
        self.assertEqual(row["最近檢測批次"], "two")
        self.assertEqual(row["報錯批次"], "older")
        self.assertEqual(row["最近報錯時間"], "2026-12-07T14:00:00+08:00")

    def test_invalid_and_non_resource_results_are_excluded_from_event_count(self):
        items = [None, {}, self.item(name=""), self.item(success="false"),
                 self.item(name="檢測準備"), self.item(category="登入或進度"), self.item()]
        stats = self.update(items)
        self.assertEqual(stats["failure_count"], 1)
        self.assertEqual(stats["batch_rows"], 1)
        self.assertEqual(self.rows()[0]["批次內序號"], "7")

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

    def test_independent_listing_runs_with_same_report_filename_have_distinct_batches(self):
        from 電子資源 import 列表檢測 as listing

        def check_category(_driver, category, _data, results, _progress, _report):
            results.append(self.item(category=category))

        report = self.root / "reused-report.json"
        with patch.object(errors, "DIRECTORY", self.directory), \
             patch.object(listing.sys, "argv", ["列表檢測", "--report-json", str(report),
                 "--progress-file", str(self.root / "progress.json"),
                 "--operation-log", str(self.root / "operations.jsonl")]), \
             patch.object(listing, "open_page", return_value=Mock()), \
             patch.object(listing, "load_config", return_value={}), \
             patch.object(listing, "resolve_captcha_mode", return_value="tesseract"), \
             patch.object(listing, "submit_login"), patch.object(listing, "authenticated", return_value=True), \
             patch.object(listing, "check_category", side_effect=check_category), patch("builtins.print"):
            listing.main()
            listing.main()
        self.assertEqual(len(self.rows(None)), len(errors.CATEGORIES) * 2)
        self.assertEqual(len({row["報錯批次"] for row in self.rows(None)}), 2)

    def test_runner_replay_reports_actual_csv_rows_matching_line_resource_failures(self):
        from datetime import datetime
        from LINE通知 import run_and_notify as notify

        data = [self.item(), self.item(success=True, resource_key="other"), self.item(),
                self.item(name="清單或進度檢查")]
        report = self.root / "repeat_列表檢測.json"
        report.write_text(json.dumps(data), encoding="utf-8")
        # 模擬子程序已先保存一次，再由 runner 匯入同報告。
        errors.update(data, report.stem, directory=self.directory)
        process = Mock()
        process.__enter__ = Mock(return_value=process)
        process.__exit__ = Mock(return_value=False)
        process.stdout = []
        process.wait.return_value = 1
        status = {}
        with patch.object(errors, "DIRECTORY", self.directory), \
             patch.object(notify, "ROOT", self.root), patch.object(notify, "REPORT_DIR", self.root), \
             patch.object(notify.subprocess, "Popen", return_value=process), \
             patch.object(notify, "Timer"), patch("builtins.print"):
            code, cases, _ = notify.run_suite(notify.SUITES[-1], None, 180, 1800, "repeat",
                                              error_list_status=status)
        self.assertEqual(len(self.rows(None)), 2)
        self.assertEqual(status["batch_rows"], 2)
        summary, failed, _ = notify.build_messages([
            {"name": "電子資源列表", "code": code, "cases": cases, "error_list": status}], datetime.now())
        self.assertNotIn("電子資源本次報錯：2 筆；流程異常：1 件", summary)
        self.assertNotIn("CSV 本批次：2 列", summary)
        self.assertNotIn("CSV 對帳：一致", summary)
        self.assertNotIn("批次內序號：1", failed)
        self.assertNotIn("批次內序號：3", failed)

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
