"""只執行所選平台在完整檢測中的登入步驟。"""

import argparse
import subprocess

from LINE通知.run_and_notify import ELECTRONIC_LOGIN_SUITE, ROOT, SUITES, suite_command


LOGIN_SUITES = {"圖書館": next(suite for suite in SUITES if suite[0] == "我的書房"),
                "電子資源": ELECTRONIC_LOGIN_SUITE}


def run(platform: str, headless: bool = False, captcha_dialog: bool = False) -> int:
    suite = LOGIN_SUITES[platform]
    command = suite_command(suite, headless=headless, captcha_dialog=captcha_dialog and platform == "電子資源")
    if platform == "圖書館":
        command.append("--login-only")
    return subprocess.run(command, cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=LOGIN_SUITES)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--captcha-dialog", action="store_true")
    args = parser.parse_args()
    raise SystemExit(run(args.platform, args.headless, args.captcha_dialog))
