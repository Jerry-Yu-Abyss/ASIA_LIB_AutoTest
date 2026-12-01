"""部署主機即使無法使用 webdriver-manager，也能進入 Chrome 啟動流程。"""

from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class BrowserStartupTests(unittest.TestCase):
    def test_all_entrypoints_start_without_webdriver_manager(self):
        # 使用獨立程序，避免其他測試預先匯入模組而掩蓋舊依賴。
        result = subprocess.run(
            [sys.executable, "-c", textwrap.dedent("""
                import importlib
                import sys
                from unittest.mock import patch

                sys.modules['webdriver_manager'] = None

                class BrowserStarted(Exception):
                    pass

                entrypoints = (
                    ('圖書館.調用子程式.查詢共用', 'open_page'),
                    ('圖書館.檢測功能.新書輪播', 'open_page'),
                    ('個人化書單分類號抓取.抓取分類號', 'collect_live_books'),
                )
                for name, function in entrypoints:
                    module = importlib.import_module(name)
                    with patch('selenium.webdriver.Chrome', side_effect=BrowserStarted):
                        try:
                            getattr(module, function)()
                        except BrowserStarted:
                            continue
                    raise AssertionError(f'{name} 未進入 Chrome 啟動流程')
            """)],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
