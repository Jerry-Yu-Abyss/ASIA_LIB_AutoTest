"""本機驗證碼模型、選擇設定與多倍率辨識。"""

from functools import lru_cache
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from threading import Lock

from PIL import Image, ImageOps

MODEL_SETTINGS = Path(__file__).resolve().parents[2] / "config" / "captcha.local.json"
PADDLE_MODEL = "en_PP-OCRv5_mobile_rec"
PADDLE_LOCK = Lock()


def selected_model(default: str = "tesseract") -> str:
    if not MODEL_SETTINGS.exists():
        return default
    try:
        mode = json.loads(MODEL_SETTINGS.read_text(encoding="utf-8"))["mode"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("無法讀取驗證碼模型設定") from exc
    if mode not in ("tesseract", "paddleocr"):
        raise RuntimeError("驗證碼模型設定必須是 tesseract 或 paddleocr")
    return mode


def save_selected_model(mode: str) -> None:
    if mode not in ("tesseract", "paddleocr"):
        raise ValueError("請選擇 Tesseract 或 PaddleOCR")
    MODEL_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=MODEL_SETTINGS.parent,
                                         delete=False) as output:
            temporary = Path(output.name)
            json.dump({"mode": mode}, output)
        temporary.replace(MODEL_SETTINGS)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@lru_cache(maxsize=1)
def paddle_model():
    """第一次使用下載官方權重，之後重用本機快取。"""
    try:
        from paddleocr import TextRecognition
        return TextRecognition(model_name=PADDLE_MODEL, device="cpu", enable_mkldnn=False)
    except ImportError as exc:
        raise RuntimeError("PaddleOCR 尚未安裝，請重新執行環境設置的一鍵安裝") from exc
    except Exception as exc:
        raise RuntimeError("PaddleOCR 初始化失敗，請確認模型下載連線與本機環境") from exc


def recognize_paddleocr(png: bytes) -> list[str]:
    try:
        import numpy as np
        original = Image.open(BytesIO(png)).convert("RGB")
        images = [np.asarray(original.resize(
            (original.width * scale, original.height * scale), Image.Resampling.LANCZOS
        ))[:, :, ::-1].copy() for scale in (1, 2, 3)]
        with PADDLE_LOCK:
            results = list(paddle_model().predict(input=images, batch_size=3))
        answers = []
        for result in results:
            candidate = result["rec_text"].strip()
            answers.append(candidate if re.fullmatch(r"[A-Za-z0-9]{3,10}", candidate)
                           and float(result["rec_score"]) >= 0.6 else "")
        return answers
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("PaddleOCR 辨識失敗，請確認圖片與模型環境") from exc


def tesseract_command() -> str:
    configured = os.environ.get("TESSERACT_CMD")
    candidates = [configured, shutil.which("tesseract")]
    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(key)
        if base:
            candidates.append(str(Path(base) / "Tesseract-OCR" / "tesseract.exe"))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise RuntimeError("找不到 Tesseract；請安裝後設定 TESSERACT_CMD，或將其加入 PATH")


def recognize_tesseract(png: bytes) -> list[str]:
    """以三種放大倍率辨識；呼叫端須自行判定結果是否足夠一致。"""
    command = tesseract_command()
    try:
        original = Image.open(BytesIO(png)).convert("L")
    except (OSError, ValueError):
        raise RuntimeError("驗證碼圖片無法供 Tesseract 讀取") from None
    answers = []
    for scale in (3, 5, 8):
        image = ImageOps.expand(
            original.resize((original.width * scale, original.height * scale), Image.Resampling.LANCZOS),
            border=20, fill=255,
        )
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        try:
            result = subprocess.run(
                [command, "stdin", "stdout", "-l", "eng", "--psm", "8",
                 "-c", "tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"],
                input=buffer.getvalue(), capture_output=True, timeout=10, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise RuntimeError("Tesseract 無法執行或辨識逾時") from None
        if result.returncode:
            raise RuntimeError("Tesseract 辨識失敗；請確認英文語言資料已安裝")
        candidate = result.stdout.decode("utf-8", errors="replace").strip()
        answers.append(candidate if re.fullmatch(r"[A-Z0-9]{3,10}", candidate) else "")
    return answers
