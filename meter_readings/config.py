"""Загрузка конфигурации."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("config.toml")
REQUIRED_KEYS = ("gas_account", "electricity_account", "water_account", "water_flat")


class ConfigError(Exception):
    """Ошибка чтения или проверки конфигурации."""


@dataclass(frozen=True)
class Config:
    gas_account: str
    electricity_account: str
    water_account: str
    water_flat: str


def load_config(path: Path | str = DEFAULT_CONFIG_PATH) -> Config:
    config_path = Path(path)
    try:
        with config_path.open("rb") as file:
            raw = tomllib.load(file)
    except FileNotFoundError as exc:
        raise ConfigError(f"Не найден файл конфигурации: {config_path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Некорректный TOML в файле {config_path}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"Не удалось прочитать файл {config_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"Ожидалась таблица параметров в {config_path}")

    values: dict[str, str] = {}
    missing: list[str] = []
    for key in REQUIRED_KEYS:
        value = raw.get(key)
        if value is None:
            missing.append(key)
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ConfigError(f"Параметр {key} должен быть строкой или числом")
        text = str(value).strip()
        if not text:
            raise ConfigError(f"Параметр {key} не должен быть пустым")
        values[key] = text

    if missing:
        raise ConfigError(
            "В конфигурации отсутствуют обязательные параметры: " + ", ".join(missing)
        )

    return Config(
        gas_account=values["gas_account"],
        electricity_account=values["electricity_account"],
        water_account=values["water_account"],
        water_flat=values["water_flat"],
    )
