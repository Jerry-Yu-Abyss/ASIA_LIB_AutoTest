"""我的書房登入後導覽與報告格式。"""

import sys
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from 圖書館.檢測功能 import 我的書房 as shelf
from LINE通知 import run_and_notify as notify


class ShelfTests(unittest.TestCase):
    def test_login_only_and_full_suite_use_the_same_login(self):
        for login_only, login_error in ((True, None), (False, None), (True, RuntimeError("登入失敗"))):
            with self.subTest(login_only=login_only, login_error=login_error):
                argv = ["我的書房.py", "--non-interactive", "--captcha-mode", "tesseract"] + (["--login-only"] if login_only else [])
                with patch.object(sys, "argv", argv), patch.object(shelf, "load_config", return_value={}), \
                     patch.object(shelf, "open_page") as open_page, \
                     patch.object(shelf, "login", side_effect=login_error) as login, \
                     patch.object(shelf, "check_shelf", return_value={"success": True, "reason": ""}) as check:
                    self.assertEqual(shelf.main(), int(login_error is not None))
                    driver = open_page.return_value
                    login.assert_called_once_with(driver, shelf.TARGET_URL, {}, "tesseract", allow_manual_fallback=False)
                    if login_only:
                        check.assert_not_called()
                    else:
                        check.assert_called_once_with(driver)
                    driver.quit.assert_called_once()

    def test_shelf_runs_after_bookstore_with_automatic_captcha(self):
        names = [suite[0] for suite in notify.SUITES]
        self.assertEqual(names, ["館藏查詢", "網路書店推薦", "我的書房", "新書輪播",
                                 "電子資源列表", "電子資源登入"])
        from contextlib import redirect_stdout
        from io import StringIO
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "圖書館" / "檢測功能"
            scripts.mkdir(parents=True)
            (scripts / "我的書房.py").write_text("import sys\nprint(' '.join(sys.argv))\n", encoding="utf-8")
            with patch.object(notify, "ROOT", root), patch.object(notify, "REPORT_DIR", root), redirect_stdout(StringIO()):
                _, _, log = notify.run_suite(notify.SUITES[2], None, 180, 480, "test")
            output = log.read_text(encoding="utf-8")
            self.assertNotIn("--captcha-mode", output)
            self.assertIn("--non-interactive", output)

    def test_clicks_shelf_link_and_confirms_logged_in_page(self):
        driver = Mock()
        driver.current_url = "https://aulib.asia.edu.tw/webpac/shelf_user.cfm"
        link = Mock()
        with patch.object(shelf, "WebDriverWait") as wait:
            wait.return_value.until.side_effect = [link, True, True]
            result = shelf.check_shelf(driver)
        link.click.assert_called_once_with()
        self.assertTrue(result["success"])
        self.assertEqual(result["url"], driver.current_url)

    def test_failure_is_reported_without_book_positions(self):
        cases = notify.normalize("我的書房", [{"success": False, "reason": "尚未登入",
            "url": "https://aulib.asia.edu.tw/webpac/shelf_user.cfm"}],
            1, "https://aulib.asia.edu.tw/webpac/shelf_user.cfm")
        self.assertFalse(cases[0]["passed"])
        self.assertEqual(cases[0]["reason"], "尚未登入")
        self.assertNotIn("books", cases[0])


if __name__ == "__main__":
    unittest.main()
