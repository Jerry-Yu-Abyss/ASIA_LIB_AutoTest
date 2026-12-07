"""暫時性查詢失敗、同次導覽等待及舊書目防誤判的回歸。"""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from selenium.common.exceptions import NoSuchElementException, StaleElementReferenceException, TimeoutException
from selenium.webdriver.common.by import By

from 圖書館.調用子程式 import 查詢共用 as shared
from 圖書館.調用子程式 import 網頁載入 as loading
from 圖書館.檢測功能 import 網路書店推薦 as bookstore


class Clock:
    now = 0

    def monotonic(self):
        return self.now


class SearchRecoveryTests(unittest.TestCase):
    def test_error_page_retries_with_backoff_and_keeps_diagnostics(self):
        operation = Mock(side_effect=[RuntimeError("搜尋失敗 error.html"),
                                     RuntimeError("Service Unavailable"), "https://library/results"])
        recoveries = []
        with patch.object(shared.time, "sleep") as sleep, redirect_stdout(StringIO()):
            self.assertEqual(shared.recover_search(operation, recoveries), "https://library/results")
        self.assertEqual(operation.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [5, 10])
        self.assertEqual(len(recoveries), 2)

    def test_permanent_input_error_does_not_retry(self):
        operation = Mock(side_effect=RuntimeError("搜尋框輸入內容不符"))
        with patch.object(shared.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "輸入內容"):
                shared.recover_search(operation, [])
        self.assertEqual(operation.call_count, 1)
        sleep.assert_not_called()

    def test_shared_deadline_prevents_retry_when_no_time_for_backoff(self):
        operation = Mock(side_effect=TimeoutException("查詢逾時"))
        with patch.object(shared.time, "monotonic", return_value=98), patch.object(shared.time, "sleep") as sleep:
            with self.assertRaises(TimeoutException):
                shared.recover_search(operation, [], deadline=100)
        self.assertEqual(operation.call_count, 1)
        sleep.assert_not_called()

    def test_existing_ten_print_books_avoid_another_hundred_result_request(self):
        driver = Mock(current_url="https://library/results")
        with patch.object(shared, "print_book_indices", return_value=list(range(10))), \
             patch.object(shared, "get_with_retries") as navigate:
            self.assertEqual(shared.show_more_results(driver), driver.current_url)
        navigate.assert_not_called()

    def test_already_expanded_short_list_does_not_repeat_same_request(self):
        driver = Mock(current_url="https://library/results?list_num=100&current_page=1")
        with patch.object(shared, "print_book_indices", return_value=[0]), \
             patch.object(shared, "get_with_retries") as navigate:
            self.assertEqual(shared.show_more_results(driver), driver.current_url)
        navigate.assert_not_called()

    def test_navigation_timeout_waits_original_request_without_clicking_again(self):
        driver = Mock()
        action = Mock(side_effect=TimeoutException("load 尚未結束"))
        with patch.object(shared, "WebDriverWait") as wait, redirect_stdout(StringIO()):
            shared.wait_after_action(driver, action, lambda _: False, 20)
        action.assert_called_once_with()
        wait.return_value.until.assert_called_once()

    def test_action_duration_is_deducted_from_remaining_wait(self):
        clock = Clock()

        def action():
            clock.now += 8

        with patch.object(shared.time, "monotonic", clock.monotonic), patch.object(shared, "WebDriverWait") as wait:
            shared.wait_after_action(Mock(), action, lambda _: False, 20)
        self.assertEqual(wait.call_args.args[1], 12)

    def test_ready_document_at_action_timeout_is_accepted_without_reclick(self):
        clock = Clock()

        def action():
            clock.now = 20
            raise TimeoutException()

        click = Mock(side_effect=action)
        with patch.object(shared.time, "monotonic", clock.monotonic), \
             patch.object(shared, "WebDriverWait") as wait, redirect_stdout(StringIO()):
            shared.wait_after_action(Mock(), click, lambda _: True, 20)
        click.assert_called_once()
        wait.assert_not_called()

    def test_new_detail_frame_not_inserted_at_first_check_keeps_waiting_without_reclick(self):
        # presence_of_element_located 會拋 NoSuchElement，並非回傳 False。
        # action 後的立即探測必須沿用 WebDriverWait 的暫態例外處理。
        for transient in (NoSuchElementException(), StaleElementReferenceException()):
            with self.subTest(exception=type(transient).__name__):
                action = Mock()
                ready = Mock(side_effect=[transient, True])
                shared.wait_after_action(Mock(), action, ready, 1)
                action.assert_called_once_with()
                self.assertEqual(ready.call_count, 2)

    def test_get_timeout_cannot_accept_ready_content_from_old_document(self):
        driver = Mock()
        driver.get.side_effect = TimeoutException("load timeout")
        driver.find_elements.return_value = [Mock()]
        ready = Mock(return_value=True)

        class OnceWait:
            def __init__(self, *_args, **_kwargs):
                pass

            def until(self, condition):
                if not condition(driver):
                    raise TimeoutException()

        with patch.object(loading, "WebDriverWait", OnceWait), \
             patch.object(loading.EC, "staleness_of", return_value=lambda _: False):
            with self.assertRaises(loading.ConnectionTimeout):
                loading.get_with_retries(driver, "https://library/search", max_reloads=0, ready=ready)
        ready.assert_not_called()

    def test_get_timeout_accepts_replaced_document_without_reloading(self):
        driver = Mock()
        driver.get.side_effect = TimeoutException("load timeout")
        driver.find_elements.return_value = [Mock()]
        with patch.object(loading.EC, "staleness_of", return_value=lambda _: True):
            loading.get_with_retries(driver, "https://library/search", ready=lambda _: True)
        driver.get.assert_called_once()

    def test_checkpoint_atomically_preserves_finished_word(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            shared.save_report(path, [{"word": "心理", "errors": []}])
            self.assertIn("心理", path.read_text(encoding="utf-8"))
            self.assertFalse(path.with_name("report.json.tmp").exists())

    def run_slow_bookstore_search(self, failures):
        clock, navigation_deadlines = Clock(), []
        driver = Mock(current_url=bookstore.BOOKSTORE_URL)
        keyword, submit, link = Mock(), Mock(), Mock(text="書目")
        driver.find_element.return_value = submit
        driver.find_elements.return_value = [link]

        def navigate(_driver, _url, **kwargs):
            navigation_deadlines.append(kwargs["deadline"])
            clock.now += 2

        def click():
            clock.now += 3

        submit.click.side_effect = click
        attempts = 0

        def wait_results(_driver, _keyword, _word, _before, wait, **_kwargs):
            nonlocal attempts
            attempts += 1
            if attempts <= failures:
                clock.now += wait
                raise TimeoutException("本次 POST 等待逾時")
            clock.now += 2

        with patch.object(bookstore.time, "monotonic", clock.monotonic), \
             patch.object(shared.time, "sleep", side_effect=lambda seconds: setattr(clock, "now", clock.now + seconds)), \
             patch.object(bookstore, "get_with_retries", side_effect=navigate), \
             patch.object(bookstore, "WebDriverWait") as wait, \
             patch.object(bookstore, "wait_search_results", side_effect=wait_results), \
             patch.object(bookstore, "pace_operation"), \
             patch.object(bookstore, "check_book", side_effect=lambda _driver, position: {"position": position, "name": "書目", "loaded": True, "reason": ""}), \
             redirect_stdout(StringIO()):
            wait.return_value.until.return_value = keyword
            result = bookstore.check_search(driver, "中文", "文學", 180)
        return result, clock.now, navigation_deadlines, submit.click.call_count

    def test_slow_post_timeout_reserves_budget_for_fresh_form_recovery(self):
        result, elapsed, deadlines, clicks = self.run_slow_bookstore_search(failures=1)
        self.assertEqual(result["error"], "")
        self.assertEqual(len(result["recoveries"]), 1)
        self.assertEqual(deadlines, [90, 180])
        self.assertEqual(clicks, 2)  # 每次新 GET 表單各提交一次，原 POST 不重點。
        self.assertLess(elapsed, 180)

    def test_repeated_slow_posts_do_not_extend_whole_word_deadline(self):
        result, elapsed, deadlines, clicks = self.run_slow_bookstore_search(failures=3)
        self.assertIn("逾時", result["error"])
        self.assertEqual(deadlines, [90, 180])
        self.assertEqual(clicks, 2)
        self.assertEqual(elapsed, 180)
        self.assertEqual(len(result["query_diagnostics"]), 2)

    def test_query_failure_snapshot_excludes_url_secrets_and_page_body(self):
        driver = Mock()
        driver.execute_cdp_cmd.return_value = {"result": {"value": {
            "current_url": "https://account:password@library.example/webpac/recommend_book.cfm?token=secret#private",
            "title": "網路書店", "ready_state": "interactive", "keyword_value": "文學", "book_count": 0,
            "body": "do not preserve this", "cookies": "do not preserve this",
        }}}
        with patch.object(bookstore.time, "monotonic", return_value=12):
            state = bookstore.query_failure_snapshot(driver, 2)
        self.assertEqual(state, {"elapsed_s": 10, "current_url": "https://library.example/webpac/recommend_book.cfm",
                                "title": "網路書店", "ready_state": "interactive", "keyword_value": "文學", "book_count": 0})

    def test_snapshot_driver_failure_preserves_elapsed_without_raising(self):
        driver = Mock()
        driver.execute_cdp_cmd.side_effect = TimeoutException("sensitive error detail")
        with patch.object(bookstore.time, "monotonic", return_value=20):
            state = bookstore.query_failure_snapshot(driver, 2)
        self.assertEqual(state, {"elapsed_s": 18, "diagnostic_error": "TimeoutException"})

    def run_bookstore_wait(self, *, changed=False, replaced_keyword=False, replaced_link=False):
        clock = Clock()

        class FastWait:
            def __init__(self, driver, timeout, **_kwargs):
                self.driver, self.timeout = driver, timeout

            def until(self, condition):
                while clock.now <= self.timeout:
                    if condition(self.driver):
                        return True
                    clock.now += 0.25
                raise TimeoutException()

        keyword = Mock()
        keyword.get_attribute.return_value = "心理"
        if replaced_keyword:
            keyword.is_enabled.side_effect = StaleElementReferenceException()
        previous = Mock()
        if replaced_link:
            previous.is_enabled.side_effect = StaleElementReferenceException()
        link = Mock(text="新書" if changed else "舊書")
        link.get_attribute.return_value = "https://library/detail"
        driver = Mock(current_url=bookstore.BOOKSTORE_URL, page_source="正常頁面")
        driver.find_elements.side_effect = lambda by, selector: [keyword] if selector == "keyword" else [link]
        # 無關背景請求即使完成，舊書目也不可成為新查詢的證據。
        driver.execute_script.return_value = "complete"
        before = (("舊書", "https://library/detail"),)
        with patch.object(bookstore, "WebDriverWait", FastWait), patch.object(bookstore.time, "monotonic", clock.monotonic):
            bookstore.wait_search_results(driver, keyword, "心理", before, 2, previous_link=previous)

    def test_unchanged_results_and_unrelated_background_activity_are_not_accepted(self):
        with self.assertRaises(TimeoutException):
            self.run_bookstore_wait()

    def test_ajax_result_change_does_not_require_replacing_keyword(self):
        self.run_bookstore_wait(changed=True)

    def test_same_result_ajax_must_replace_actual_result_node(self):
        self.run_bookstore_wait(replaced_link=True)

    def test_full_page_post_replacement_is_accepted_even_with_same_books(self):
        self.run_bookstore_wait(replaced_keyword=True)


@unittest.skipUnless(os.environ.get("RUN_BROWSER_TESTS") == "1", "set RUN_BROWSER_TESTS=1 for local Chrome checks")
class SearchBrowserTests(unittest.TestCase):
    """使用本機 HTTPServer 驗證真 POST、iframe 與背景請求，完全不連正式網站。"""

    @classmethod
    def setUpClass(cls):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        from urllib.parse import parse_qs, urlsplit
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options

        cls.submitted_queries = []
        cls.recommendations = 0
        cls.heartbeats = 0

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def respond(self, body, status=200):
                payload = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def page(self, word="", background=False):
                titles = [f"{word or '舊結果'}書目{i}" for i in range(1, 11)]
                links = "".join(
                    f'<a class="add-recommend" href="pop_recommend.cfm" onclick="openBook(event, {i})">{title}</a><br>'
                    for i, title in enumerate(titles, 1)
                )
                background_script = "setInterval(() => fetch('/heartbeat'), 50);" if background else ""
                return f'''<!doctype html><html><meta charset="utf-8"><body>
                    <form id="form1" method="post" action="/bookstore">
                    <input id="keyword" name="keyword" value="{word}"></form>
                    <a href="#" onclick='form1Submit();'>查詢</a><main>{links}</main>
                    <div id="colorbox" style="display:none"><div id="frame-holder"></div>
                    <button id="cboxClose" onclick="document.getElementById('colorbox').style.display='none'; document.getElementById('frame-holder').innerHTML=''">關閉</button></div>
                    <script>
                    function form1Submit() {{ document.getElementById('form1').submit(); }}
                    function openBook(event, position) {{
                        event.preventDefault();
                        const title = document.querySelectorAll('a.add-recommend')[position-1].textContent;
                        document.getElementById('colorbox').style.display='block';
                        // 真實平台會先開容器再非同步插入 iframe，不能假設 click 後立即存在。
                        setTimeout(() => {{
                            const frame = document.createElement('iframe');
                            frame.className='cboxIframe';
                            frame.src='/pop_recommend.cfm?name='+encodeURIComponent(title);
                            document.getElementById('frame-holder').replaceChildren(frame);
                        }}, 150);
                    }}
                    {background_script}
                    </script></body></html>'''

            def do_GET(self):
                path = urlsplit(self.path)
                if path.path == "/heartbeat":
                    cls.heartbeats += 1
                    self.respond("")
                elif path.path == "/pop_recommend.cfm":
                    name = parse_qs(path.query)["name"][0]
                    self.respond(f'''<!doctype html><meta charset="utf-8"><input id="title" value="{name}">
                        <button id="btn1" onclick="fetch('/recommend', {{method:'POST'}})">推薦</button>''')
                else:
                    self.respond(self.page("心理" if path.path == "/background" else "",
                                           background=path.path == "/background"))

            def do_POST(self):
                payload = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                if self.path == "/recommend":
                    cls.recommendations += 1
                    self.respond("")
                else:
                    word = parse_qs(payload)["keyword"][0]
                    cls.submitted_queries.append(word)
                    self.respond(self.page(word))

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.worker = Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        options = Options()
        options.add_argument("--headless=new")
        options.add_argument("--disable-gpu")
        options.add_argument("--no-sandbox")
        options.page_load_strategy = "eager"
        try:
            cls.driver = webdriver.Chrome(options=options)
            cls.driver.set_page_load_timeout(5)
        except Exception:
            cls.server.shutdown()
            cls.server.server_close()
            cls.worker.join(timeout=5)
            raise

    @classmethod
    def tearDownClass(cls):
        try:
            cls.driver.quit()
        finally:
            cls.server.shutdown()
            cls.server.server_close()
            cls.worker.join(timeout=5)

    def test_same_url_post_and_detail_iframe_finish_without_recommending(self):
        before = len(self.submitted_queries)
        with patch.object(bookstore, "BOOKSTORE_URL", self.base + "/bookstore"), \
             patch.object(bookstore, "pace_operation"), redirect_stdout(StringIO()):
            result = bookstore.check_search(self.driver, "中文", "心理", 8)
        self.assertEqual(result["error"], "")
        self.assertEqual(result["recoveries"], [])
        self.assertEqual([book["name"] for book in result["books"]], ["心理書目1", "心理書目5", "心理書目10"])
        self.assertTrue(all(book["loaded"] for book in result["books"]), result)
        self.assertEqual(len(self.submitted_queries) - before, 1)
        self.assertEqual(self.recommendations, 0)
        snapshot = bookstore.query_failure_snapshot(self.driver, bookstore.time.monotonic())
        self.assertEqual(snapshot["current_url"], self.base + "/bookstore")
        self.assertEqual(snapshot["keyword_value"], "心理")
        self.assertEqual(snapshot["book_count"], 10)

    def test_background_requests_cannot_validate_unchanged_old_results(self):
        self.driver.get(self.base + "/background")
        keyword = self.driver.find_element(By.ID, "keyword")
        signature = bookstore.result_signature(self.driver)
        previous = self.driver.find_elements(By.CSS_SELECTOR, bookstore.BOOK_LINKS)[0]
        before = self.heartbeats
        with self.assertRaises(TimeoutException):
            bookstore.wait_search_results(self.driver, keyword, "心理", signature, 0.8, previous_link=previous)
        self.assertGreater(self.heartbeats, before)
        self.assertEqual(self.recommendations, 0)


if __name__ == "__main__":
    unittest.main()
