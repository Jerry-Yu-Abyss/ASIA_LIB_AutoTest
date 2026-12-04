"""清單更新競態、重試安全性及真實瀏覽器等待的回歸測試。"""
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By

from 電子資源 import 列表檢測 as listing, 進度


class SafeRetryTests(unittest.TestCase):
    def run_batch(self, outcomes, keys):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            path = Path(directory) / "progress.json"
            for name in ("wait_ui_ready",):
                stack.enter_context(patch.object(listing, name))
            stack.enter_context(patch.object(listing, "prepare", return_value=10))
            stack.enter_context(patch.object(listing, "configured", return_value=True))
            stack.enter_context(patch.object(listing, "PER_RUN", 1))
            stack.enter_context(patch.object(listing, "item_at", side_effect=[
                (Mock(), "resource", key * 64) for key in keys]))
            check = stack.enter_context(patch.object(listing, "check_connection", side_effect=outcomes))
            results = []
            listing.check_category(Mock(current_url="https://erm.asia.edu.tw/er/browse/db/"),
                                   "資料庫", 進度.initial(), results, path)
            return results, 進度.load(path), check.call_count

    def test_stale_before_click_relocates_same_resource_and_advances_once(self):
        result, data, calls = self.run_batch([
            listing.BeforeClickStale(), {"success": True, "status": "HTTP 200"}], ["a", "a"])
        self.assertTrue(result[0]["success"])
        self.assertEqual(data["categories"]["資料庫"]["last_completed"], 1)
        self.assertEqual(calls, 2)

    def test_relocation_to_different_resource_stops_without_click_or_progress(self):
        result, data, calls = self.run_batch([listing.BeforeClickStale()], ["a", "b"])
        self.assertIn("資源識別不同", result[0]["reason"])
        self.assertEqual(data["categories"]["資料庫"]["last_completed"], 0)
        self.assertEqual(calls, 1)

    def test_preclick_retries_are_bounded(self):
        result, data, calls = self.run_batch([listing.BeforeClickStale()] * 3, ["a"] * 3)
        self.assertFalse(result[0]["success"])
        self.assertEqual(data["categories"]["資料庫"]["last_completed"], 0)
        self.assertEqual(calls, 3)

    def test_exception_after_click_does_not_resend_platform_request(self):
        result, data, calls = self.run_batch([RuntimeError("after click")], ["a"])
        self.assertFalse(result[0]["success"])
        self.assertEqual(calls, 1)
        self.assertEqual(data["categories"]["資料庫"]["last_completed"], 0)


@unittest.skipUnless(os.environ.get("RUN_BROWSER_TESTS") == "1", "以 RUN_BROWSER_TESTS=1 啟用 Chrome 回歸")
class BrowserReadinessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/er/slow":
                    time.sleep(0.8)
                    body = b"updated"
                else:
                    body = b"""<!doctype html><html><head><style>
                    html{scroll-behavior:smooth}#spacer{height:2000px}
                    #overlay{position:fixed;inset:0;z-index:999;background:white}
                    </style></head><body>
                    <button data-bs-toggle="collapse" data-bs-target="#menu"
                      onclick="document.querySelector('#menu').style.display='block'">menu</button>
                    <div id="menu" class="navbar-collapse" style="display:none"><div class="nav-item">
                      <a id="category" href="#category-done">E-Journals</a></div></div>
                    <div class="row g-2 g-lg-3 align-items-center">
                    <select id="sort"><option>old</option><option>new</option></select></div>
                    <div id="content-list">old</div><div id="spacer"></div>
                    <a id="target" href="#done">target</a>
                    <script>function update(){
                    document.querySelector('#sort').value='new';
                    fetch('/er/slow').then(r=>r.text()).then(t=>{
                      document.querySelector('#content-list').textContent=t;
                      document.querySelector('#sort').outerHTML='<select id="sort"><option>replaced</option></select>';
                    });}</script></body></html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *_args):
                pass
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        options = Options()
        options.add_argument("--headless=new")
        options.add_argument("--window-size=900,800")
        cls.driver = webdriver.Chrome(options=options)

    @classmethod
    def tearDownClass(cls):
        cls.driver.quit()
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.driver.get(f"http://127.0.0.1:{self.server.server_port}/")

    def test_wait_includes_slow_request_and_replaced_controls(self):
        listing.wait_ui_ready(self.driver, "初始化")
        start = time.perf_counter()
        self.driver.execute_script("update()")
        listing.wait_ui_ready(self.driver, "非同步清單更新")
        self.assertGreaterEqual(time.perf_counter() - start, 1.15)
        self.assertEqual(self.driver.find_element(By.ID, "content-list").text, "updated")
        self.assertEqual(self.driver.find_element(By.ID, "sort").text, "replaced")

    def test_native_click_waits_for_overlay_and_ignores_smooth_scroll(self):
        self.driver.execute_script("""
          const e=document.createElement('div');e.id='overlay';document.body.append(e);
          setTimeout(()=>e.remove(),700);
        """)
        link = self.driver.find_element(By.ID, "target")
        start = time.perf_counter()
        listing.prepare_click(self.driver, link, "有遮罩的目標")
        link.click()
        self.assertGreaterEqual(time.perf_counter() - start, 0.65)
        self.assertTrue(self.driver.current_url.endswith("#done"))

    def test_hidden_navigation_is_expanded_before_native_click(self):
        self.driver.execute_script("window.scrollTo({top:2000,behavior:'instant'})")
        listing.click_fresh(self.driver, "//*[@class='nav-item']//a[@id='category']", "電子期刊導覽列")
        self.assertTrue(self.driver.current_url.endswith("#category-done"))


if __name__ == "__main__":
    unittest.main()
