"""Тесты распознавания капчи воды."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from meter_readings import captcha
from meter_readings.captcha import recognize_captcha

FIXTURES = Path(__file__).parent / "fixtures" / "captcha"
SAMPLES = (
    ("01.jpg", "2866"),
    ("05.jpg", "0772"),
    ("12.jpg", "5855"),
    ("31.jpg", "5212"),
)


class CaptchaRecognitionTests(unittest.TestCase):
    def test_recognizes_sample_captchas(self) -> None:
        for name, expected in SAMPLES:
            with self.subTest(name=name):
                self.assertEqual(recognize_captcha(FIXTURES / name), expected)

    def test_invalid_or_missing_image_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            corrupt = root / "corrupt.jpg"
            corrupt.write_bytes(b"not an image")
            blank = root / "blank.jpg"
            Image.new("RGB", (160, 50), "white").save(blank)

            self.assertIsNone(recognize_captcha(corrupt))
            self.assertIsNone(recognize_captcha(blank))
            self.assertIsNone(recognize_captcha(root / "missing.jpg"))

    def test_low_confidence_returns_none(self) -> None:
        with mock.patch.object(captcha, "CAPTCHA_MIN_MARGIN", 1.1):
            self.assertIsNone(recognize_captcha(FIXTURES / "01.jpg"))


if __name__ == "__main__":
    unittest.main()
