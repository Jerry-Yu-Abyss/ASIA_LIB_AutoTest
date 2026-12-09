"""認證跳轉、短暫 403 與 HTTP 200 驗證頁的判定回歸。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import threading
import unittest
from unittest.mock import Mock, patch

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.common.exceptions import InvalidSessionIdException, WebDriverException

from 電子資源 import 列表檢測 as listing


def page(**changes):
    return {"url": "https://publisher.example/book/123?ticket=private", "title": "Book title",
            "body": "Book details and chapters", "ready": "complete", "status": 200,
            "document_id": 1, **changes}


class ResourceAuthenticationTests(unittest.TestCase):
    def test_non_200_redirects_and_internal_list_are_not_success(self):
        cases = [page(title="請稍候...", status=403),
                 page(url="https://erm.asia.edu.tw/er/browse/db/"), page(status=404)]
        for status in (0, 302, 403, 503):
            cases.extend([page(url="https://erm.asia.edu.tw:8443/login/?token=secret", status=status),
                          page(url="https://doi.org/10.1000/123", status=status),
                          page(refresh=True, status=status),
                          page(title="Redirecting to publisher", status=status)])
        for state in cases:
            with self.subTest(state=state):
                result = listing.classify_connection_page(state)
                self.assertFalse(result["success"])
                self.assertNotIn("private", str(result))
                self.assertNotIn("secret", str(result))

    def test_unresolved_http_200_authentication_redirect_requires_manual_testing(self):
        states = [page(url="https://erm.asia.edu.tw:8443/login/?token=secret"),
                  page(url="https://erm.asia.edu.tw/er/geter/123/"),
                  page(url="https://dx-doi-org.erm.asia.edu.tw:8443/10.1000/123"),
                  page(url="https://doi.org/10.1000/123"), page(refresh=True),
                  page(title="Redirecting to publisher")]
        for state in states:
            with self.subTest(state=state):
                result = self.run_wait([state])
                self.assertFalse(result["success"])
                self.assertEqual(result["status"], "需要人工測試")
                self.assertEqual(result["page_condition"], "認證跳轉未完成")
                self.assertEqual(listing.connection_state(result["status"], result["success"]), "需要人工測試")
                self.assertEqual(listing.connection_note(result["status"], result["success"], result["page_condition"]),
                                 "需要人工測試")
                self.assertNotIn("private", str(result))
                self.assertNotIn("secret", str(result))

    def test_http_200_response_passes_and_retains_page_condition(self):
        cases = [(page(password=True), "資源登入未完成"),
                 (page(url="https://publisher.example/login/"), "資源登入未完成"),
                 (page(body=""), "目的頁沒有可讀內容"), (page(ready="interactive"), None)]
        for state, condition in cases:
            with self.subTest(state=state):
                result = listing.classify_connection_page(state)
                self.assertTrue(result["success"])
                self.assertEqual(result["status"], "HTTP 200")
                self.assertEqual(result.get("page_condition"), condition)
                self.assertNotIn("private", str(result))

    def run_wait(self, states, timeout=2, stable=0.4, expected_reloads=0):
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
        self.assertEqual(driver.execute_cdp_cmd.call_count, expected_reloads)
        return result

    def test_403_can_finish_authentication_without_reclick_or_reload(self):
        result = self.run_wait([page(status=403, title="Are you a robot?"),
                                page(url="https://erm.asia.edu.tw/login/"), page()])
        self.assertTrue(result["success"])
        self.assertEqual(result["http_status"], 200)
        self.assertGreaterEqual(result["authentication_wait_s"], 0.8)
        self.assertEqual(result["connection_observations"][0]["http_status"], 403)

    def test_http_200_captcha_requires_manual_testing_after_deadline(self):
        result = self.run_wait([page(title="Client Challenge", body="Answer CAPTCHA")], timeout=1)
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "需要人工測試")
        self.assertEqual(result["page_condition"], "安全驗證未完成")
        self.assertEqual(result["http_status"], 200)
        self.assertGreaterEqual(result["authentication_wait_s"], 1)

    def test_changing_http_200_challenge_text_still_requires_manual_testing(self):
        result = self.run_wait([page(title="Client Challenge", body=f"Checking {i}") for i in range(10)],
                               timeout=1)
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "需要人工測試")
        self.assertGreaterEqual(result["authentication_wait_s"], 1)

    def test_reload_or_navigation_error_resets_success_stability(self):
        for interrupt in (page(document_id=2), WebDriverException("execution context destroyed")):
            with self.subTest(interrupt=interrupt):
                result = self.run_wait([page(), interrupt, page(document_id=3)], timeout=0.7, stable=0.6)
                self.assertFalse(result["success"])
                self.assertEqual(result["status"], "需要人工測試")
                self.assertEqual(result["original_status"], "目的頁未穩定")

    def test_unresolved_200_redirect_still_requires_manual_testing_after_read_timeouts(self):
        result = self.run_wait([page(url="https://erm.asia.edu.tw/er/geter/123/"),
                                listing.TimeoutException("script timed out")], timeout=0.7, stable=0.6)
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "需要人工測試")
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["page_condition"], "認證跳轉未完成")

    def test_new_503_clears_confirmed_200_redirect(self):
        result = self.run_wait([page(url="https://erm.asia.edu.tw/er/geter/123/"),
                                page(status=503)], timeout=0.7, stable=0.6)
        self.assertFalse(result["success"])
        self.assertEqual(result["http_status"], 503)

    def test_new_403_challenge_does_not_reuse_previous_http_200(self):
        result = self.run_wait([page(), page(title="Client Challenge", status=403)], timeout=1)
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "需要人工測試")
        self.assertEqual(result["http_status"], 403)

    def test_plain_403_remains_http_failure_after_wait(self):
        result = self.run_wait([page(title="Forbidden", status=403)], timeout=1)
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "HTTP 403")

    def test_http_429_requires_manual_testing_and_retains_original_http_status(self):
        result = self.run_wait([page(status=429, title="Too Many Requests")], timeout=1)
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "需要人工測試")
        self.assertEqual(result["original_status"], "HTTP 429")
        self.assertEqual(result["http_status"], 429)

    def test_temporary_503_reloads_destination_once_and_requires_new_200(self):
        elapsed = [0.0]
        driver = Mock()
        state = [page(status=503)]
        driver.execute_script.side_effect = lambda _script: state[0]
        def reload(command, params):
            self.assertEqual((command, params), ("Page.reload", {"ignoreCache": True}))
            state[0] = page(document_id=2)
        driver.execute_cdp_cmd.side_effect = reload
        with patch.object(listing.time, "monotonic", side_effect=lambda: elapsed[0]), \
             patch.object(listing.time, "sleep", side_effect=lambda s: elapsed.__setitem__(0, elapsed[0]+s)), \
             patch.object(listing, "SERVICE_RETRY_SECONDS", 0.2):
            result = listing.wait_resource_result(driver, timeout=2, stable_seconds=0.4)
        self.assertTrue(result["success"])
        self.assertEqual(result["http_status"], 200)
        self.assertEqual([r["http_status"] for r in result["connection_observations"]], [503, 200])
        driver.execute_cdp_cmd.assert_called_once()

    def test_persistent_503_stays_failed_after_single_reload(self):
        with patch.object(listing, "SERVICE_RETRY_SECONDS", 0.2):
            result = self.run_wait([page(status=503)], timeout=2, expected_reloads=1)
        self.assertFalse(result["success"])
        self.assertEqual(result["http_status"], 503)

    def test_lost_browser_session_stops_waiting_immediately(self):
        driver = Mock()
        driver.execute_script.side_effect = InvalidSessionIdException("invalid session id")
        with patch.object(listing.time, "sleep") as sleep:
            with self.assertRaises(InvalidSessionIdException):
                listing.wait_resource_result(driver)
        sleep.assert_not_called()

    def test_challenge_state_and_note_both_require_manual_testing(self):
        result = listing.classify_connection_page(page(title="Client Challenge"))
        self.assertEqual(listing.connection_state(result["status"], result["success"]), "需要人工測試")
        self.assertEqual(listing.connection_note(result["status"], result["success"], result["page_condition"]),
                         "需要人工測試")

    def test_verification_messages_require_manual_testing_regardless_of_http_or_redirect(self):
        messages = ("驗證未通過", "機器人驗證", "抵禦惡意機器人", "安全驗證程序無法完成",
                    "正在執行安全驗證", "Verify you are human")
        for status in (0, 200, 403, 503):
            for body in messages:
                with self.subTest(status=status, body=body):
                    result = listing.classify_connection_page(page(status=status, body=body, refresh=True))
                    self.assertFalse(result["success"])
                    self.assertEqual(result["status"], "需要人工測試")
                    self.assertEqual(result["http_status"], status)
                    self.assertEqual(result["page_condition"], "安全驗證未完成")

    def test_internal_200_must_not_pass_before_later_bot_block(self):
        result = self.run_wait([page(url="https://erm.asia.edu.tw/er/geter/123/")] * 25 +
                               [page(title="請稍候...", body="抵禦惡意機器人", status=403)], timeout=7)
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "需要人工測試")
        self.assertEqual(result["http_status"], 403)

    def test_verification_can_recover_after_old_45_second_limit(self):
        result = self.run_wait([page(title="Client Challenge", status=403)] * 250 + [page()], timeout=100)
        self.assertTrue(result["success"])
        self.assertGreater(result["authentication_wait_s"], 50)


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
                elif self.path == "/redirect":
                    body = '<title>Redirecting to publisher</title><body>Authentication redirect pending'
                elif self.path == "/slow-resource":
                    body = '<title>Book title</title><body>Book details<script src="/slow.js"></script>'
                elif self.path == "/slow.js":
                    import time
                    time.sleep(2)
                    body = ''
                elif self.path == "/temporary-unavailable":
                    self.server.service_attempts += 1
                    status = 503 if self.server.service_attempts == 1 else 200
                    body = '<title>Service</title><body>Service response'
                else:
                    body = '<title>List</title><body><a id="resource" target="_blank" href="/login">Book title</a>'
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body.encode())
            def log_message(self, *_args):
                pass
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.service_attempts = 0
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        options = Options()
        options.page_load_strategy = "none"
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

    def test_real_http_200_captcha_requires_manual_testing(self):
        self.driver.get(self.base+"/captcha")
        result = listing.wait_resource_result(self.driver, timeout=0.6, stable_seconds=0.2)
        self.assertFalse(result["success"])
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["status"], "需要人工測試")
        self.assertEqual(result["page_condition"], "安全驗證未完成")

    def test_real_http_200_pending_redirect_requires_manual_testing(self):
        self.driver.get(self.base+"/redirect")
        result = listing.wait_resource_result(self.driver, timeout=0.6, stable_seconds=0.2)
        self.assertFalse(result["success"])
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["status"], "需要人工測試")
        self.assertEqual(result["page_condition"], "認證跳轉未完成")

    def test_pending_dom_does_not_block_reading_http_200_response(self):
        import time
        started = time.monotonic()
        self.driver.get(self.base+"/slow-resource")
        result = listing.wait_resource_result(self.driver, timeout=1, stable_seconds=0.2)
        self.assertTrue(result["success"])
        self.assertEqual(result["http_status"], 200)
        self.assertLess(time.monotonic()-started, 1.5)

    def test_real_503_recovers_with_one_reload(self):
        self.server.service_attempts = 0
        self.driver.get(self.base+"/temporary-unavailable")
        with patch.object(listing, "SERVICE_RETRY_SECONDS", 0.2):
            result = listing.wait_resource_result(self.driver, timeout=3, stable_seconds=0.2)
        self.assertTrue(result["success"])
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(self.server.service_attempts, 2)

    def test_shared_browser_reports_actual_chrome_version_in_header_and_javascript(self):
        driver = listing.open_page(headless=True, target_url=self.base)
        try:
            major = driver.capabilities["browserVersion"].split(".")[0]
            user_agent = driver.execute_script("return navigator.userAgent")
            self.assertIn(f"Chrome/{major}.", user_agent)
            self.assertEqual(self.server.last_user_agent, user_agent)
        finally:
            driver.quit()
