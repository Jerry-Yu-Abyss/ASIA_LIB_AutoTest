"""確認雙擊視窗產生的檢測指令。"""

import importlib.machinery
import importlib.util
from pathlib import Path
import queue
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import 平台登入測試 as platform_login


ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("gui_launcher", str(ROOT / "啟動檢測.pyw"))
spec = importlib.util.spec_from_loader(loader.name, loader)
gui = importlib.util.module_from_spec(spec)
loader.exec_module(gui)


class GuiCommandTests(unittest.TestCase):
    def test_platform_login_launches_only_the_selected_platform(self):
        for platform in ("圖書館", "電子資源"):
            with self.subTest(platform=platform):
                window = Mock(running=False, login_buttons=[Mock(), Mock()])
                with patch.object(gui, "environment_ready", return_value=True), \
                     patch.object(gui.threading, "Thread") as thread:
                    gui.TestWindow.start(window, login_platform=platform)
                command, = thread.call_args.kwargs["args"]
                expected = [str(gui.PYTHON), "-u", "-m", "平台登入測試", platform]
                if platform == "電子資源":
                    expected.append("--captcha-dialog")
                self.assertEqual(command, expected)
                self.assertEqual(window.login_platform, platform)
                thread.return_value.start.assert_called_once()

    def test_quick_login_reuses_full_suite_and_propagates_result(self):
        for platform, name in (("圖書館", "我的書房"), ("電子資源", "電子資源登入")):
            suite = platform_login.LOGIN_SUITES[platform]
            self.assertEqual(suite[0], name)
            for headless, code in ((True, 1), (False, 0)):
                with self.subTest(platform=platform, headless=headless):
                    with patch.object(platform_login.subprocess, "run") as execute:
                        execute.return_value.returncode = code
                        self.assertEqual(platform_login.run(platform, headless), code)
                    expected = platform_login.suite_command(suite, headless=headless)
                    if platform == "圖書館":
                        expected.append("--login-only")
                    execute.assert_called_once_with(expected, cwd=ROOT, check=False)

    def test_electronic_login_button_enables_interactive_dialog_in_child(self):
        with patch.object(platform_login.subprocess, "run") as execute:
            platform_login.run("電子資源", headless=True, captcha_dialog=True)
        command = execute.call_args.args[0]
        self.assertIn("--captcha-dialog", command)
        self.assertIn("--headless", command)
        self.assertNotIn("--non-interactive", command)

    def test_single_suite_shows_browser_and_sends_line(self):
        command = gui.build_command("網路書店推薦", send_line=True, show_browser=True)
        self.assertEqual(command[-2:], ["--only", "網路書店推薦"])
        self.assertNotIn("--headless", command)
        self.assertNotIn("--no-line", command)

    def test_all_suites_without_line_and_browser(self):
        command = gui.build_command("全部", send_line=False, show_browser=False)
        self.assertNotIn("--only", command)
        self.assertIn("--no-line", command)
        self.assertIn("--headless", command)

    def test_electronic_resource_selection_and_all_checkbox_command(self):
        self.assertEqual(gui.FUNCTIONS["電子資源"][0], "電子資源列表")
        self.assertEqual(gui.SUITES[1:], ("館藏查詢", "網路書店推薦", "我的書房", "新書輪播", "電子資源列表"))
        with self.assertRaises(ValueError):
            gui.build_command("電子資源登入", False, True)
        self.assertEqual(gui.build_command("電子資源列表", False, True)[-3:],
                         ["--only", "電子資源列表", "--no-line"])
        self.assertNotIn("--only", gui.build_command("全部", False, True))

    def test_line_connection_button_only_sends_test(self):
        command = gui.build_command("全部", send_line=False, show_browser=False, line_test=True)
        self.assertEqual(command[-1], "--send-test")
        self.assertNotIn("--no-line", command)

    def test_broadcast_is_explicit_in_gui_command(self):
        command = gui.build_command("全部", send_line=True, show_browser=True, broadcast=True)
        self.assertIn("--broadcast", command)
        self.assertNotIn("--no-line", command)
        test_command = gui.build_command("全部", send_line=False, show_browser=True,
                                         line_test=True, broadcast=True)
        self.assertEqual(test_command[-2:], ["--send-test", "--broadcast"])

    def test_gui_decodes_unicode_output_when_parent_uses_cp950(self):
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "output.py"
            script.write_text("print('中文📚', flush=True)\n", encoding="utf-8")
            window = object.__new__(gui.TestWindow)
            window.events = queue.Queue()
            window.process = None
            window.stop_requested = False
            with patch.dict("os.environ", {"PYTHONIOENCODING": "cp950"}):
                window.worker([sys.executable, "-u", str(script)])
            events = []
            while not window.events.empty():
                events.append(window.events.get())
        self.assertIn(("output", "中文📚\n"), events)
        self.assertIn(("done", 0), events)


if __name__ == "__main__":
    unittest.main()
