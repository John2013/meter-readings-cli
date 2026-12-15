# Tasks

## 1. Единый ключ конфигурации `flat`

- [x] 1.1 Заменить `water_flat` на `flat` в `meter_readings/config.py` (датакласс `Config`, `REQUIRED_KEYS`), `config.example.toml` и локальном `config.toml`; обновить `tests/test_config.py` (успешная загрузка, отсутствие ключа, пустое значение) и проверить через `uv run python -m unittest tests.test_config`.
- [x] 1.2 Обновить использование `config.flat` в `create_provider_set` для воды и в примере конфигурации `README.md`; проверить, что `uv run python -m unittest tests.test_orchestrator tests.test_config` проходит.

## 2. Проверка показания электроэнергии

- [x] 2.1 Выделить в `meter_readings/models.py` проверку электроэнергии как неотрицательного целого числа до 10 цифр с нормализацией ведущих нулей; добавить в `tests/test_validation.py` случаи корректных и некорректных значений (дробное, отрицательное, длиннее 10 цифр, буквы, ведущие нули) и проверить через `uv run python -m unittest tests.test_validation`.
- [x] 2.2 Обновить справку `-e/--electricity` в `meter_readings/cli.py` и описание флага в `README.md`, убрав упоминание временной недоступности; проверить через `uv run python -m unittest tests.test_cli_args`.

## 3. Адаптер электроэнергии

- [x] 3.1 Реализовать в `meter_readings/providers/electricity.py` константы сайта, `GET` страницы для cookies и `fetch_last`: `POST /private/easy_pok/` с `ls`, `flat`, `source=site`, выбор услуги `Электроснабжение`, проверка единственного исправного счётчика и разбор `old_value` в `PreviousReading`; добавить в `tests/test_electricity_provider.py` тесты формата запросов, успешного разбора и ошибок (пустой `LS`, неверный ЛС/квартира, несколько полей, неисправный счётчик, ЕПД/ОКПУ, сетевые ошибки) и проверить через `uv run python -m unittest tests.test_electricity_provider`.
- [x] 3.2 Реализовать `submit` в `meter_readings/providers/electricity.py`: перезагрузка формы, формирование `fields[<label>][...]` и `value`, очистка HTML в сообщениях, разбор `errors`/`success`, возврат `SubmitResult` при успехе, ошибке, отсутствии показания и сетевой ошибке; добавить соответствующие тесты в `tests/test_electricity_provider.py` и проверить через `uv run python -m unittest tests.test_electricity_provider`.

## 4. Интеграция электроэнергии в CLI

- [x] 4.1 Создать `AsyncHttpClient("https://sevesk.ru")` и `ElectricityProvider(config.electricity_account, config.flat, client)` в `create_provider_set`, добавить клиент в список закрываемых; добавить/обновить тест создания провайдеров и проверить через `uv run python -m unittest tests.test_orchestrator`.
- [x] 4.2 Включить электроэнергию в `fetch_services` интерактивного режима, запрос `resolve_interactive` после воды, вывод `print_summary` с предыдущим значением и убрать сообщение о временной недоступности; обновить `tests/test_input_flow.py` и `tests/test_orchestrator.py` (интерактивный сценарий с электричеством, пропуск, ошибка получения предыдущего) и проверить через `uv run python -m unittest tests.test_input_flow tests.test_orchestrator`.
- [x] 4.3 Включить `MeterKind.ELECTRICITY` в `adjust_decreased_readings` и обновить тесты корректировки уменьшившегося показания электроэнергии в `tests/test_input_flow.py` и `tests/test_orchestrator.py`; проверить через `uv run python -m unittest tests.test_input_flow tests.test_orchestrator`.
- [x] 4.4 Обновить `README.md`: убрать статус временной недоступности, описать `flat`, передачу электроэнергии, капчу только для воды и ограничения (одна зона, без ЕПД/ОКПУ); проверить отсутствие устаревших упоминаний поиском по `README.md` и `meter_readings/`.

## 5. Итоговая проверка

- [x] 5.1 Запустить `uv run python -m unittest discover -s tests`, `uv run ruff check .`, `uv run ruff format --check .` и `uv run ty check`; убедиться, что все проверки проходят без ошибок.
- [x] 5.2 Проверить `openspec validate electricity-readings --strict` и убедиться, что change валиден перед архивированием.

## Workflow follow-up

- Архивировать change после выполнения задач и проверки поведения.
