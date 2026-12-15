"""Локальная конфигурация для тестов."""

from __future__ import annotations

from pathlib import Path

from meter_readings.config import Config, load_config

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.toml"
CONFIG: Config = load_config(CONFIG_PATH)
