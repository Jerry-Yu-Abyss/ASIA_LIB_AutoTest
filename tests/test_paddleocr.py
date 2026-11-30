"""驗證模型選擇能傳入登入流程，以及低信心結果的處理。"""

from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from 圖書館.調用子程式 import 本機驗證碼 as ocr
from 圖書館.調用子程式 import 帳號登入 as library
from 電子資源 import 登入檢測 as electronic


class PaddleOCRTests(unittest.TestCase):
    def test_saved_model_and_explicit_override(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(ocr, "MODEL_SETTINGS", Path(directory) / "captcha.local.json"):
            self.assertEqual(library.resolve_captcha_mode({}), "tesseract")
            ocr.save_selected_model("paddleocr")
            self.assertEqual(library.resolve_captcha_mode({}), "paddleocr")
            self.assertEqual(library.resolve_captcha_mode({}, "tesseract"), "tesseract")
            self.assertEqual(library.resolve_captcha_mode({"captcha": {"mode": "manual"}}), "manual")
            with self.assertRaises(ValueError):
                ocr.save_selected_model("unknown")
            self.assertEqual(ocr.selected_model(), "paddleocr")

    def test_predictions_preserve_case_and_reject_uncertain_text(self):
        buffer = BytesIO()
        Image.new("RGB", (100, 30), "white").save(buffer, format="PNG")
        model = Mock()
        model.predict.return_value = [
            {"rec_text": " aB23 ", "rec_score": 0.95},
            {"rec_text": "AB23", "rec_score": 0.3},
            {"rec_text": "AB-23", "rec_score": 0.99},
        ]
        with patch.object(ocr, "paddle_model", return_value=model):
            self.assertEqual(ocr.recognize_paddleocr(buffer.getvalue()), ["aB23", "", ""])

    def test_library_paddle_result_reaches_submission(self):
        driver = Mock()
        with patch.object(library, "open_login_form"), \
             patch.object(library, "recognize_paddleocr", return_value=["aB23"] * 3), \
             patch.object(library, "tesseract_command") as tesseract, \
             patch.object(library, "get_with_retries"), patch.object(library, "WebDriverWait"):
            library.login(driver, "https://aulib.asia.edu.tw/webpac/search.cfm", {}, "paddleocr", False)
        tesseract.assert_not_called()
        driver.find_element.return_value.send_keys.assert_called_once_with("aB23")

    def test_electronic_paddle_result_reaches_submission(self):
        form, username, password, field, image = (Mock() for _ in range(5))
        with patch.object(electronic, "login_form", return_value=(form, username, password)), \
             patch.object(electronic, "captcha_controls", return_value=(field, image)), \
             patch.object(electronic, "recognize_paddleocr", return_value=["1234"] * 3), \
             patch.object(electronic, "tesseract_command") as tesseract, \
             patch.object(electronic, "WebDriverWait"):
            form.find_elements.return_value = [Mock()]
            electronic.submit_login(Mock(), {"username": "test", "password": "test"}, "paddleocr", False)
        tesseract.assert_not_called()
        field.send_keys.assert_called_once_with("1234")


if __name__ == "__main__":
    unittest.main()
