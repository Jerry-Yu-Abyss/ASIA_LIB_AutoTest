"""認證跳轉、短暫 403 與 HTTP 200 驗證頁的判定回歸。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import threading
import unittest
from unittest.mock import Mock, patch

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.common.exceptions import WebDriverException

from 電子資源 import 列表檢測 as listing
from LINE通知 import run_and_notify as notify


def page(**changes):
    return {"url": "https://publisher.example/book/123?ticket=private", "title": "Book title",
            "body": "Book details and chapters", "ready": "complete", "status": 200,
            "document_id": 1, **changes}


class ResourceAuthenticationTests(unittest.TestCase):
    def test_challenge_login_blank_and_doi_are_not_resources(self):
        cases = [page(title="Client Challenge", body=""),
                 page(body="Enter the characters seen in the image below:"),
                 page(title="請稍候...", status=403), page(password=True),
                 page(url="https://erm.asia.edu.tw:8443/login/?token=secret"),
                 page(url="https://dx-doi-org.erm.asia.edu.tw:8443/10.1000/123"),
                 page(url="https://publisher.example/login/"),
                 page(body=""), page(ready="interactive"), page(status=404)]
        for state in cases:
            with self.subTest(state=state):
                result = listing.classify_connection_page(state)
                self.assertFalse(result["success"])
                self.assertNotIn("private", str(result))
                self.assertNotIn("secret", str(result))

    def run_wait(self, states, timeout=2, stable=0.4):
        elapsed = [0.0]
        driver = Mock()
        snapshots = iter(states)
        latest = [states[-1]]
        def read(_script):
            value = next(snapshots, latest[0])
            if isinstance(value, Exception):
                raise value
            latest[0] = value
            return value
        driver.execute_script.side_effect = read
        with patch.object(listing.time, "monotonic", side_effect=lambda: elapsed[0]), \
             patch.object(listing.time, "sleep", side_effect=lambda seconds: elapsed.__setitem__(0, elapsed[0]+seconds)):
            result = listing.wait_resource_result(driver, timeout, stable)
        driver.get.assert_not_called()
        driver.refresh.assert_not_called()
        driver.close.assert_not_called()
        return result

    def test_403_can_finish_authentication_without_reclick_or_reload(self):
        result = self.run_wait([page(status=403, title="Are you a robot?"),
                                page(url="https://erm.asia.edu.tw/login/"), page()])
        self.assertTrue(result["success"])
        self.assertEqual(result["http_status"], 200)
        self.assertGreaterEqual(result["authentication_wait_s"], 0.8)
        self.assertEqual(result["connection_observations"][0]["http_status"], 403)

    def test_http_200_captcha_stays_unconfirmed_at_deadline(self):
        result = self.run_wait([page(title="Client Challenge", body="Answer CAPTCHA")], timeout=1)
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "安全驗證未完成")
        self.assertEqual(result["http_status"], 200)

    def test_reload_or_navigation_error_resets_success_stability(self):
        for interrupt in (page(document_id=2), WebDriverException("execution context destroyed")):
            with self.subTest(interrupt=interrupt):
                result = self.run_wait([page(), interrupt, page(document_id=3)], timeout=0.7, stable=0.6)
                self.assertFalse(result["success"])
                self.assertEqual(result["status"], "目的頁未穩定")

    def test_new_challenge_resets_apparent_success(self):
        result = self.run_wait([page(), page(title="Client Challenge")], timeout=1)
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "安全驗證未完成")

    def test_plain_403_remains_http_failure_after_wait(self):
        result = self.run_wait([page(title="Forbidden", status=403)], timeout=1)
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "HTTP 403")

    def test_line_report_calls_challenge_unconfirmed_not_connection_success(self):
        result = listing.classify_connection_page(page(title="Client Challenge"))
        self.assertEqual(listing.connection_state(result["status"], False), "認證未完成")
        self.assertIn("人工確認", notify.connection_comment(result))
        self.assertEqual(notify.connection_comment(result), "HTTP 200 (安全驗證未完成，需人工確認)")


@unittest.skipUnless(os.environ.get("RUN_BROWSER_TESTS") == "1", "以 RUN_BROWSER_TESTS=1 啟用 Chrome 回歸")
class ResourceAuthenticationBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.last_user_agent = self.headers.get("User-Agent", "")
                status = 200
                if self.path == "/login":
                    body = '<title>Signing in</title><body>Authentication<script>document.cookie="auth=ready;path=/";setTimeout(()=>location.href="/challenge",600)</script>'
                elif self.path == "/challenge":
                    status = 403
                    body = '<title>Are you a robot?</title><body>Checking your browser<script>setTimeout(()=>location.href="/resource",900)</script>'
                elif self.path == "/resource":
                    if "auth=ready" in self.headers.get("Cookie", ""):
                        body = '<title>Book title</title><body><h1>Book title</h1><p>Chapters and book details</p>'
                    else:
                        status = 403
                        body = '<title>Forbidden</title><body>Authentication cookie required'
                elif self.path == "/captcha":
                    body = '<title>Client Challenge</title><body>Enter the characters seen in the image below:'
                else:
                    body = '<title>List</title><body><a id="resource" target="_blank" href="/login">Book title</a>'
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body.encode())
            def log_message(self, *_args):
                pass
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        options = Options()
        options.add_argument("--headless=new")
        cls.driver = webdriver.Chrome(options=options)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.driver.quit()
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def test_popup_waits_through_login_and_403_before_closing(self):
        self.driver.get(self.base)
        handles = self.driver.window_handles
        result = listing.check_connection(self.driver, self.driver.find_element(By.ID, "resource"), "Book title")
        self.assertTrue(result["success"])
        self.assertEqual(result["connection_url"], self.base+"/resource")
        self.assertTrue(any(row.get("http_status") == 403 for row in result["connection_observations"]))
        self.assertGreaterEqual(result["authentication_wait_s"], 4)
        self.assertEqual(self.driver.window_handles, handles)

    def test_real_http_200_captcha_is_not_success(self):
        self.driver.get(self.base+"/captcha")
        result = listing.wait_resource_result(self.driver, timeout=0.6, stable_seconds=0.2)
        self.assertFalse(result["success"])
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["status"], "安全驗證未完成")

    def test_shared_browser_reports_actual_chrome_version_in_header_and_javascript(self):
        driver = listing.open_page(headless=True, target_url=self.base)
        try:
            major = driver.capabilities["browserVersion"].split(".")[0]
            user_agent = driver.execute_script("return navigator.userAgent")
            self.assertIn(f"Chrome/{major}.", user_agent)
            self.assertEqual(self.server.last_user_agent, user_agent)
        finally:
            driver.quit()
