"""人工測試分類須保留診斷資訊，並保護已確認成功的登入頁。"""
import unittest

from 電子資源.連線結果 import normalize_manual_result
from LINE通知 import run_and_notify as notify


class ManualResultTests(unittest.TestCase):
    def test_incomplete_and_connection_failures_share_manual_report_and_preserve_details(self):
        for status in ("未檢查", "連線失敗", "操作未完成", "檢測未完成", "資源登入未完成",
                       "目的頁未穩定", "目的頁尚未完成載入", "點擊平台連結後未開啟頁面",
                       "瀏覽器連線錯誤：ERR_NAME_NOT_RESOLVED", "瀏覽器連線錯誤：ERR_CERT_DATE_INVALID",
                       "HTTP 429", "請求受限", "請求過於頻繁"):
            with self.subTest(status=status):
                original = {"success": False, "status": status, "reason": "原始原因", "http_status": 0}
                result = normalize_manual_result(original)
                self.assertEqual(result["status"], "需要人工測試")
                self.assertEqual(result["original_status"], status)
                self.assertEqual(result["original_reason"], "原始原因")
                self.assertEqual(result["http_status"], 0)
                self.assertEqual(normalize_manual_result(result), result)
                self.assertEqual(original["status"], status)
                case = notify.normalize("電子資源列表", [result], 1, notify.SUITES[-1][2])[0]
                self.assertEqual(case["reason"], "需要人工測試")
                self.assertEqual(case["original_reason"], "原始原因")

    def test_successful_http_200_login_and_empty_content_remain_connection_success(self):
        for condition in ("資源登入未完成", "目的頁沒有可讀內容"):
            item = {"success": True, "status": "HTTP 200", "page_condition": condition}
            self.assertEqual(normalize_manual_result(item), item)

    def test_confirmed_http_failures_keep_their_own_categories(self):
        for http in (401, 403, 404, 500, 502, 503, 504):
            item = {"success": False, "status": f"HTTP {http}", "http_status": http}
            self.assertEqual(normalize_manual_result(item), item)

    def test_missing_resource_report_requires_manual_testing_with_original_error(self):
        case = notify.normalize("電子資源列表", None, 1, notify.SUITES[-1][2])[0]
        self.assertEqual(case["reason"], "需要人工測試")
        self.assertIn("未產生完整報告", case["original_reason"])


if __name__ == "__main__":
    unittest.main()
