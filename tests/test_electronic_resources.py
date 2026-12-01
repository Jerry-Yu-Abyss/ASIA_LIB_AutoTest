"""電子資源登入與報告的關鍵判定。"""

import unittest
from unittest.mock import Mock, patch

from LINE通知 import run_and_notify as notify
from 電子資源 import 登入檢測 as erm


class ElectronicResourcesTests(unittest.TestCase):
    def test_redirect_to_member_page_without_password_confirms_login(self):
        driver = Mock(current_url="https://erm.asia.edu.tw/user/profile/")
        driver.find_elements.return_value = []
        self.assertTrue(erm.authenticated(driver))
        driver.current_url = "https://erm.asia.edu.tw/user/login/"
        self.assertFalse(erm.authenticated(driver))
        driver.current_url = "https://example.org/user/profile/"
        self.assertFalse(erm.authenticated(driver))

    def test_waits_for_captcha_field_and_rendered_image(self):
        form, field, image = Mock(), Mock(), Mock()
        field.is_displayed.return_value = field.is_enabled.return_value = True
        image.is_displayed.return_value = True
        image.get_property.side_effect = {"complete": True, "naturalWidth": 80}.__getitem__

        def check_readiness(ready):
            form.find_elements.return_value = []
            self.assertFalse(ready(form))
            form.find_elements.side_effect = lambda _, selector: [field] if selector == erm.CAPTCHA_INPUT else [image]
            image.size = {"width": 80, "height": 0}
            self.assertFalse(ready(form))
            image.size = {"width": 80, "height": 24}
            return ready(form)

        with patch.object(erm, "WebDriverWait") as wait:
            wait.return_value.until.side_effect = check_readiness
            self.assertEqual(erm.captcha_controls(form), (field, image))

    def test_captcha_load_timeout_stops_before_submission(self):
        form = Mock()
        with patch.object(erm, "login_form", return_value=(form, Mock(), Mock())), \
             patch.object(erm, "tesseract_command") as ocr, patch.object(erm, "WebDriverWait") as wait:
            wait.return_value.until.side_effect = erm.TimeoutException()
            with self.assertRaisesRegex(RuntimeError, "未送出登入"):
                erm.submit_login(Mock(), {"username": "example", "password": "example"}, "tesseract", False)
            ocr.assert_not_called()
            form.find_elements.assert_not_called()

    def test_manual_captcha_rejected_before_opening_form_in_scheduled_run(self):
        with patch.object(erm, "login_form") as form:
            with self.assertRaisesRegex(RuntimeError, "無人值守模式"):
                erm.submit_login(None, {}, "manual", False)
        form.assert_not_called()

    def test_final_ocr_timeout_prompts_only_when_manual_input_is_allowed(self):
        config = {"username": "example", "password": "example"}
        for allow_manual in (True, False):
            with self.subTest(allow_manual=allow_manual):
                field, image, form, button = Mock(), Mock(), Mock(), Mock()
                form.find_elements.return_value = [button]
                prompt = Mock(return_value="0123")
                results = [[] for _ in range(4)] + [RuntimeError("Tesseract 辨識逾時")]
                with patch.object(erm, "login_form", return_value=(form, Mock(), Mock())), \
                     patch.object(erm, "captcha_controls", return_value=(field, image)), \
                     patch.object(erm, "tesseract_command"), patch.object(erm, "get_with_retries"), \
                     patch.object(erm, "recognize_tesseract", side_effect=results), patch.object(erm, "WebDriverWait"):
                    if allow_manual:
                        erm.submit_login(Mock(), config, "tesseract", True, prompt)
                        prompt.assert_called_once()
                        self.assertIs(prompt.call_args.args[0], image)
                        self.assertIn("第 5 輪", prompt.call_args.args[1])
                        field.send_keys.assert_called_once_with("0123")
                        button.click.assert_called_once()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "辨識逾時"):
                            erm.submit_login(Mock(), config, "tesseract", False, prompt)
                        prompt.assert_not_called()
                        button.click.assert_not_called()

    def test_login_accepts_nonempty_captcha_input(self):
        config = {"username": "example", "password": "example"}
        for mode in ("manual", "tesseract"):
            for answer in ("0123", "123", "12345", "1A23", "１２３４", "  "):
                with self.subTest(mode=mode, answer=answer):
                    form, field, button = Mock(), Mock(), Mock()
                    form.find_elements.return_value = [button]
                    with patch.object(erm, "login_form", return_value=(form, Mock(), Mock())), \
                         patch.object(erm, "captcha_controls", return_value=(field, Mock())), \
                         patch.object(erm, "tesseract_command"), \
                         patch.object(erm, "recognize_tesseract", return_value=[answer] * 3), \
                         patch.object(erm, "WebDriverWait"):
                        prompt = Mock(return_value=answer)
                        if answer.strip():
                            erm.submit_login(Mock(), config, mode, True, prompt)
                            field.send_keys.assert_called_once_with(answer)
                            button.click.assert_called_once()
                        else:
                            with self.assertRaisesRegex(RuntimeError, "尚未輸入"):
                                erm.submit_login(Mock(), config, mode, True, prompt)
                            field.send_keys.assert_not_called()
                            button.click.assert_not_called()

    def test_invalid_ocr_consensus_can_be_corrected_only_in_interactive_mode(self):
        for interactive in (True, False):
            with self.subTest(interactive=interactive):
                form, field, image, button = Mock(), Mock(), Mock(), Mock()
                form.find_elements.return_value = [button]
                prompt = Mock(return_value="0123")
                with patch.object(erm, "login_form", return_value=(form, Mock(), Mock())), \
                     patch.object(erm, "captcha_controls", return_value=(field, image)), \
                     patch.object(erm, "tesseract_command"), patch.object(erm, "WebDriverWait"), \
                     patch.object(erm, "recognize_tesseract", return_value=["1A23"] * 3):
                    config = {"username": "example", "password": "example"}
                    if interactive:
                        erm.submit_login(Mock(), config, "tesseract", True, prompt)
                        prompt.assert_called_once()
                        self.assertIs(prompt.call_args.args[0], image)
                        field.send_keys.assert_called_once_with("0123")
                        button.click.assert_called_once()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "自動辨識結果"):
                            erm.submit_login(Mock(), config, "tesseract", False, prompt)
                        prompt.assert_not_called()
                        field.send_keys.assert_not_called()
                        button.click.assert_not_called()

    def test_report_and_url_use_electronic_resource_suite(self):
        suite = notify.ELECTRONIC_LOGIN_SUITE
        self.assertEqual(suite[0], "電子資源登入")
        cases = notify.normalize("電子資源登入", [{"success": True, "url": "https://erm.asia.edu.tw/user/profile/"}], 0, suite[2])
        self.assertTrue(cases[0]["passed"])
        self.assertEqual(cases[0]["url"], "https://erm.asia.edu.tw/user/profile/")
        self.assertEqual(notify.safe_url("https://example.org/", suite[2]), suite[2])


if __name__ == "__main__":
    unittest.main()
