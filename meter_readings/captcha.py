"""Распознавание капчи воды по шаблонам цифр."""

from __future__ import annotations

from collections import deque
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

TEMPLATE_PATH = Path(__file__).with_name("captcha_templates.npz")
TEMPLATE_WIDTH = 24
TEMPLATE_HEIGHT = 32
CAPTCHA_MIN_MARGIN = 0.02

_NEIGHBORS = 3
_MIN_COMPONENT_PIXELS = 40
_MIN_COMPONENT_HEIGHT = 18
_CROP_PADDING = 2
_COLOR_DIFF_THRESHOLD = 20
_BLUE_THRESHOLD = 45
_RED_MAX = 190
_CODE_LENGTH = 4
_CLASS_COUNT = 10


@lru_cache(maxsize=1)
def _load_templates() -> tuple[np.ndarray, np.ndarray]:
    with np.load(TEMPLATE_PATH) as data:
        vectors = np.asarray(data["vectors"], dtype=np.float32)
        labels = np.asarray(data["labels"], dtype=np.int32)
    return vectors, labels


def _erode(mask: np.ndarray) -> np.ndarray:
    padded = np.pad(mask, 1, constant_values=False)
    return (
        padded[1:-1, 1:-1]
        & padded[:-2, 1:-1]
        & padded[2:, 1:-1]
        & padded[1:-1, :-2]
        & padded[1:-1, 2:]
    )


def _components(mask: np.ndarray) -> list[tuple[int, int, int, int]]:
    height, width = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    boxes: list[tuple[int, int, int, int]] = []
    for y in range(height):
        for x in range(width):
            if not mask[y, x] or seen[y, x]:
                continue
            queue = deque([(x, y)])
            seen[y, x] = True
            min_x = max_x = x
            min_y = max_y = y
            pixels = 0
            while queue:
                cx, cy = queue.popleft()
                pixels += 1
                min_x = min(min_x, cx)
                max_x = max(max_x, cx)
                min_y = min(min_y, cy)
                max_y = max(max_y, cy)
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                    if 0 <= nx < width and 0 <= ny < height and mask[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        queue.append((nx, ny))
            box_width = max_x - min_x + 1
            box_height = max_y - min_y + 1
            if pixels >= _MIN_COMPONENT_PIXELS and box_height >= _MIN_COMPONENT_HEIGHT:
                boxes.append((min_x, min_y, box_width, box_height))
    boxes.sort(key=lambda box: box[0])
    return boxes


def _feature_vector(mask: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    x, y, box_width, box_height = box
    image_height, image_width = mask.shape
    x0 = max(0, x - _CROP_PADDING)
    y0 = max(0, y - _CROP_PADDING)
    x1 = min(image_width, x + box_width + _CROP_PADDING)
    y1 = min(image_height, y + box_height + _CROP_PADDING)
    crop = mask[y0:y1, x0:x1].astype(np.float32)
    image = Image.fromarray((crop * 255).astype(np.uint8)).resize(
        (TEMPLATE_WIDTH, TEMPLATE_HEIGHT), Image.Resampling.BILINEAR
    )
    vector = np.asarray(image, dtype=np.float32).ravel() / 255.0
    vector = (vector - vector.mean()) / (vector.std() + 1e-6)
    vector /= np.linalg.norm(vector) + 1e-6
    return vector.astype(np.float32)


def _classify_digit(
    vector: np.ndarray,
    vectors: np.ndarray,
    labels: np.ndarray,
) -> tuple[int, float]:
    similarities = vectors @ vector
    neighbors = np.argsort(-similarities)[:_NEIGHBORS]
    votes = np.bincount(labels[neighbors], minlength=_CLASS_COUNT)
    digit = int(np.argmax(votes))
    class_best = {
        label: float(similarities[labels == label].max())
        for label in range(_CLASS_COUNT)
        if np.any(labels == label)
    }
    best_other = max(value for label, value in class_best.items() if label != digit)
    return digit, class_best[digit] - best_other


def _extract_features(image_path: str | Path) -> list[np.ndarray] | None:
    try:
        with Image.open(image_path) as image:
            pixels = np.asarray(image.convert("RGB"), dtype=np.int16)
    except OSError, ValueError:
        return None
    red = pixels[..., 0]
    blue = pixels[..., 2]
    mask = (blue - red > _COLOR_DIFF_THRESHOLD) & (blue > _BLUE_THRESHOLD) & (red < _RED_MAX)
    boxes = _components(_erode(mask))
    if len(boxes) != _CODE_LENGTH:
        return None
    return [_feature_vector(mask, box) for box in boxes]


def recognize_captcha(image_path: str | Path) -> str | None:
    """Вернуть распознанный 4-значный код или None, если уверенности недостаточно."""
    features = _extract_features(image_path)
    if features is None:
        return None
    try:
        vectors, labels = _load_templates()
    except OSError, ValueError, KeyError:
        return None
    digits: list[str] = []
    for feature in features:
        digit, margin = _classify_digit(feature, vectors, labels)
        if margin < CAPTCHA_MIN_MARGIN:
            return None
        digits.append(str(digit))
    return "".join(digits)
