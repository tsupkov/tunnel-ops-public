# Разработка и архитектура

Документ для разработчиков по внутреннему устройству tunnel-ops.

> Пользовательские сценарии, полный справочник команд и спецификация `config.yaml` уже вынесены в отдельные документы: [docs/commands.md](commands.md), [docs/config.md](config.md), [docs/artifacts.md](artifacts.md).

## Структура проекта

Текущая структура небольшая и разделена по слоям ответственности:

- `tunnel-ops.sh` — единая точка входа CLI и диспетчер верхнеуровневых команд (включая встроенную логику `gen`).
- `lib/*.sh` — shell-модули по доменам (`xray`, `caddy`, `mtproxy`, `init`, `service`).
- `lib/runtime_config_builder.py` — Python-ядро генерации runtime-конфигов и клиентских артефактов.
- `config_example.yaml` — шаблон исходного конфигурационного дерева для первичной инициализации.
- `sites/` — статические файлы fallback-сайтов; каждая поддиректория `sites/<name>/` копируется Caddy-модулем в `/var/www/<name>/`.
- `examples/` — примеры клиентских/вспомогательных конфигов (референсы, неисполняемая логика).
- `port_forward.sh` — отдельный вспомогательный CLI для nftables port-forwarding (не часть основного `tunnel-ops.sh` pipeline).
- `docs/` — документация по интерфейсам и артефактам.

## Роль основных скриптов и модулей

### `tunnel-ops.sh`

- Подключает shell-модули из `lib/`.
- Выполняет маршрутизацию команд (`init`, `files`, `gen`, `xray ...`, `caddy ...`, `mtproxy ...`, `status`).
- Содержит только orchestration-уровень и не дублирует детальную бизнес-логику сервисов.

### `lib/init.sh`

- Выполняет первичную инициализацию системы (пакеты, базовые конфиги, вызов install-флоу модулей).
- Делает идемпотентные проверки перед установками.
- Настраивает shell/vim окружение и начальное состояние systemd-юнитов.

### `lib/xray.sh`

- Реализует жизненный цикл Xray (`install`, `set`, `get`, `stop`).
- На `set/get` делегирует генерацию Python-скрипту, оставляя shell-части запуск/остановку сервисов.

### `lib/caddy.sh`

- Устанавливает Caddy из официального apt-репозитория.
- Копирует fallback-статику из `sites/`: каждая поддиректория `sites/<name>/` уезжает в `/var/www/<name>/`.
- Управляет только install-потоком (активация Caddy определяется `xray set`).

### `lib/mtproxy.sh`

- Управляет установкой/сборкой MTProxy, runtime-артефактами и systemd-юнитами.
- Делегирует генерацию env/sing-box link-логики Python-скрипту на командах `mtproxy set/get`.
- Содержит атомарные операции обновления служебных файлов и подготовку окружения `mtproxy_user`.

### `lib/service.sh`

- Общий слой абстракции над `systemctl`.
- Централизует restart+enable / stop+disable с проверкой фактического состояния.
- Содержит `./tunnel-ops.sh status` (сводка статусов и последние строки `journalctl`).

### `lib/runtime_config_builder.py`

- Единый генератор для Xray/Caddy/MTProxy/sing-box и клиентских артефактов.
- Выполняет: чтение YAML -> нормализацию -> merge (`defaults + server`) -> resolve ссылок/режимов -> генерацию runtime файлов.
- Предоставляет CLI-команды, вызываемые shell-модулями.

## Как взаимодействуют shell-скрипты и Python-генератор

Базовый принцип: **shell отвечает за систему и сервисы**, **Python отвечает за данные и конфиги**.

### Поток для Xray

1. `tunnel-ops.sh xray set -s <server>` вызывает `lib/xray.sh`.
2. `xray_set()` запускает `python3 lib/runtime_config_builder.py set ...`.
3. Python генерирует `xray` (и при необходимости `Caddyfile`) на диск.
4. Shell включает/перезапускает `xray` и принимает решение по `caddy` через команду `has-caddy`.

### Поток для MTProxy

1. `tunnel-ops.sh mtproxy set -s <server>` вызывает `lib/mtproxy.sh`.
2. `mtproxy_set()` запускает `python3 lib/runtime_config_builder.py mtproxy-set ...`.
3. Python генерирует `/etc/tunnel-ops/mtproxy.env` и, если нужен `chain`, `sing-box` конфиг.
4. Shell читает `mtproxy.env` и управляет `sing-box`/`mtproxy` через общий service helper.

### Контракт между слоями

- Вход в Python-слой: валидный `config.yaml` + имя сервера/пользователя.
- Выход из Python-слоя:
  - файлы runtime-конфигов;
  - либо stdout-артефакты (`xray get`, `mtproxy-get`);
  - код возврата/исключение при ошибке валидации.
- Shell не знает деталей merge/resolve, а Python не управляет `systemctl`.

## Где находится основная логика генерации

Основная логика сосредоточена в `lib/runtime_config_builder.py` и разделена на слои:

1. **Нормализация и типизация YAML**
   - функции `load_yaml`, `normalize_config_tree` и семейство `_ensure_*`.
2. **Сборка моделей**
   - `build_merged_server_configs` (наследование `defaults`),
   - `build_resolved_server_configs` (разрешение ссылок `users/sites/pools`, валидация, проверка циклов).
3. **Генерация артефактов**
   - `generate_xray_config`, `generate_caddy_config`,
   - `write_mtproxy_env`, `write_sing_box_config`,
   - `generate_client_link/json`, `generate_mtproxy_link`.
4. **CLI-обработчики**
   - `command_set/get/has_caddy/mtproxy_set/mtproxy_get` + `argparse` parser.

Практический вывод: при любом изменении формата `config.yaml` или правил генерации точка правды — Python-модуль, а не shell-обвязка.

## Логирование

### Shell-уровень

- Используется структурированный `echo` с префиксами шагов (`[xray install]`, `[mtproxy set]`, `[service:...]`).
- Ошибки печатаются в `stderr` через `ERROR: ...`.
- Проверки статусов (`is-active`, `is-enabled`) всегда выводятся в консоль для диагностики.

### Python-уровень

- Используется модуль `logging`, инициализация выполняется в `setup_logging()`.
- `setup_logging()` вызывается из `main()` — то есть только при запуске через CLI. При программном импорте модуля (например, в тестах) вызовите `setup_logging()` явно, иначе `debug.log` не создаётся.
- Лог пишется в `debug.log` в корне репозитория.
- По умолчанию `LOG_LEVEL = logging.DEBUG`.
- Детальные данные (`ConfigTree`, merged/resolved-модели, сгенерированные payload) пишутся через `logger.debug`.

### Практика сопровождения

- Для production-инцидентов начинать с `./tunnel-ops.sh status` + `journalctl`.
- Для ошибок генератора анализировать traceback в CLI и `debug.log` для контекста входной модели.

## Зависимости

### Системные

- `bash`, `coreutils`, `sed`, `awk`, `curl`, `git`, `make`, `systemd` (`systemctl`, `journalctl`).
- `apt`/`apt-get` (поддерживаются Debian/Ubuntu-подобные системы).
- `openssl` (нужен для `gen`).
- `qrencode` (нужен для `xray get --qr`).
- `python3`.

### Python

- `PyYAML>=6,<7` (см. `requirements.txt`).
- Остальное — стандартная библиотека (`argparse`, `dataclasses`, `json`, `logging`, `pathlib`, и т.д.).

### Внешние источники при установке

- Xray install script,
- Caddy apt repo,
- MTProxy git repo,
- sing-box install script,
- Telegram proxy-служебные файлы.

Для разработки это означает: тесты/CI желательно проектировать так, чтобы сетевые операции можно было мокать или отключать.

## Принципы дальнейшей разработки

1. **Разделение ответственности**
   - Shell: orchestration и systemd/OS side effects.
   - Python: детерминированная трансформация `config.yaml` в артефакты.

2. **Идемпотентность и предсказуемость**
   - Повторный запуск не должен ломать состояние.
   - Файловые операции делать атомарными там, где возможно (пример уже есть в `mtproxy_atomic_download`).

3. **Явные контракты ошибок**
   - Ошибки валидации конфигурации — как можно раньше и с понятным path-полем.
   - Не скрывать критические ошибки systemd/установки.

4. **Расширение через model-first подход**
   - Сначала расширить dataclass-модели и resolve-слой.
   - Затем генераторы артефактов.
   - Только после этого shell-команды и документацию.

5. **Минимизация дублирования**
   - Общие операции держать в `lib/service.sh` и общих Python helper-функциях.
   - Не копировать logic ветвления mode в нескольких местах.

6. **Безопасность изменений**
   - Любая новая запись в `/etc`/`/usr` должна иметь понятные права/владельца.
   - Новые сетевые/удалённые install-пути сопровождать проверками результата.

## Идеи по тестированию

Ниже — инженерные идеи для развития тестового контура (без обязательной смены текущего стека).

### Unit-тесты для Python-ядра (приоритет №1)

- Тесты нормализации (`normalize_config_tree`) на корректные и некорректные YAML-кейсы.
- Тесты merge-правил (скаляры/списки/словари).
- Тесты resolve-ссылок и обнаружения циклов в `pools`.
- Golden-тесты генераторов:
  - `generate_xray_config`,
  - `generate_caddy_config`,
  - `write_mtproxy_env` / `write_sing_box_config` (через временную директорию).
- Property-like проверки: отсутствие `None` в обязательных полях на выходе генераторов для валидных входов.

### Интеграционные тесты shell-логики

- Запуск `tunnel-ops.sh ...` в контейнере с подменой `systemctl`/`apt` stub-скриптами.
- Проверка, что команды вызывают корректные Python subcommands и правильный порядок service-операций.
- Проверка идемпотентности повторного запуска ключевых сценариев (`init`, `xray set`, `mtproxy set`).

### Smoke/E2E на стенде

- Минимальный сценарий: `init` -> `xray set` -> `xray get` -> `mtproxy set` -> `status`.
- Проверка существования и синтаксической валидности генерируемых файлов.
- Проверка expected-состояния unit-ов (`active/enabled` vs `inactive/disabled`) по сценариям.

### Качество кода и tooling

- Shell: `shellcheck` для `*.sh`.
- Python: `ruff`/`flake8` + `mypy` (поэтапно, начиная с `runtime_config_builder.py`).
- Документация: простой link-checker для `docs/*.md`.

## Связанные документы

- Входная точка: [README.md](../README.md)
- Конфигурация: [Конфигурация (`config.yaml`)](config.md)
- Команды: [Команды (`tunnel-ops.sh`)](commands.md)
- Артефакты: [Артефакты и управляемые файлы](artifacts.md)
- Port forwarding: [Port forwarding (`port_forward.sh`)](port-forward.md)
