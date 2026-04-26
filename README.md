# tunnel-ops

`tunnel-ops` — набор shell-скриптов для первичного развёртывания серверных компонентов (Xray, Caddy, MTProxy и служебных unit'ов).

## Что делает проект

- Подготавливает сервер (базовая инициализация).
- Устанавливает и настраивает Xray/Caddy/MTProxy/sing-box.
- Генерирует runtime-конфиги и клиентские данные из `config.yaml`.
- Управляет запуском/остановкой и проверкой статуса сервисов.

Xray поддерживает три типа inbound-протокола: **VLESS** (с Reality-маскировкой, для клиентских подключений), **WireGuard** (для wg-клиентов) и **SOCKS** (локальный SOCKS5-прокси без авторизации, используется как промежуточный hop для цепочки MTProxy → SOCKS → upstream). На одной машине можно совмещать несколько inbound'ов одновременно (например, VLESS на 443 + WireGuard на 51820) — секция `xray.inbounds` принимает map `<тег → конфиг>`.

## Быстрый старт

1. Подготовьте сервер (Ubuntu/Debian, доступ `sudo`): создайте пользователя, обновите систему, сгенерируйте SSH-ключ для GitHub Deploy keys и склонируйте репозиторий.
   ```bash
   USERNAME=<username>
   sudo adduser --disabled-password --gecos "" $USERNAME
   sudo passwd $USERNAME
   sudo usermod -aG sudo $USERNAME
   sudo apt update
   sudo apt upgrade
   ```

   Зайдите под пользователем `<username>`, затем:
   ```bash
   ssh-keygen -q -t ed25519 -C "git-tunnel-ops" -f ~/.ssh/id_ed25519 -N ""
   cat ~/.ssh/id_ed25519.pub
   ```
   Добавьте получившуюся публичную строку целиком в GitHub -> **Deploy keys**, затем склонируйте репозиторий:
   ```bash
   git clone git@github.com:tsupkov/tunnel-ops.git
   ```
2. Выполните первичную инициализацию (в `/etc/tunnel-ops/config.yaml` будет скопирован шаблон из `config_example.yaml`):
   ```bash
   cd tunnel-ops
   sudo ./tunnel-ops.sh init
   ```
3. Сгенерируйте криптографические параметры и заполните конфиг своими данными (IP-адреса серверов, ключи, пользователи):
   ```bash
   ./tunnel-ops.sh gen
   sudo $EDITOR /etc/tunnel-ops/config.yaml
   ```
4. Примените профиль сервера и проверьте состояние:
   ```bash
   sudo ./tunnel-ops.sh xray set -s <server_name>
   sudo ./tunnel-ops.sh mtproxy set -s <server_name>
   sudo ./tunnel-ops.sh status
   ```
5. Получите клиентские данные для подключения:
   ```bash
   ./tunnel-ops.sh xray get -s <server_name> -u <user_name> [-i <inbound_tag>] --link --qr
   ./tunnel-ops.sh mtproxy get -s <server_name>
   ```
   Флаг `-i/--inbound` нужен только если пользователь подписан на несколько inbound'ов одного сервера (см. [docs/commands.md](docs/commands.md)).

## Основные команды (верхний уровень)

- `./tunnel-ops.sh init` — первичная инициализация сервера.
- `./tunnel-ops.sh files` — список файлов, которые проект создаёт/меняет.
- `./tunnel-ops.sh gen` — генерация случайных параметров (Xray, MTProxy, WireGuard); ничего не меняет.
- `./tunnel-ops.sh xray ...` — операции с Xray.
- `./tunnel-ops.sh caddy ...` — операции с Caddy.
- `./tunnel-ops.sh mtproxy ...` — операции с MTProxy.
- `./tunnel-ops.sh status` — сводный статус сервисов.

Полный синтаксис и сценарии: [docs/commands.md](docs/commands.md).

## `config.yaml` (кратко)

`/etc/tunnel-ops/config.yaml` — центральный конфиг проекта с разделами:

- `defaults` — базовые значения для всех серверов;
- `users` — пользователи (vless email/uuid, wg ip/keys);
- `sites` — алиасы доменов;
- `pools` — группы серверов;
- `servers` — конкретные серверные профили и их override.

Полная схема и правила валидации: [docs/config.md](docs/config.md).

## Документация

- [Команды](docs/commands.md)
- [Конфигурация (`config.yaml`)](docs/config.md)
- [Артефакты и управляемые файлы](docs/artifacts.md)
- [Port forwarding (`port_forward.sh`)](docs/port-forward.md)
- [Разработка и устройство проекта](docs/development.md)

## Тесты

Python-тесты покрывают всю логику генерации конфигов в `lib/runtime_config_builder.py`.

### Запуск

```bash
pip install -r requirements-dev.txt
python3 -m pytest
```

> Используйте `python3 -m pytest`, а не просто `pytest` — это гарантирует корректный интерпретатор с нужным окружением.

### Состав

- `test_normalize` — нормализация и типизация значений `config.yaml`: неизвестные ключи, недопустимые типы, грамматика тегов, валидация совместимости `mode` ↔ полей в outbound, отказ от legacy singular-формы.
- `test_merge` — слияние `defaults` и серверных override: per-key merge для `xray.inbounds`/`outbounds`.
- `test_resolve` — разрешение ссылок на `users`, `sites`, `pools`, `servers`; обнаружение циклов через `pool_vnext` и `outbound.node`; CLI-дизамбигуация при multi-inbound; дедуп upstream-outbound'ов.
- `test_generate` — структура выходного `xray.config.json`: теги inbound'ов из YAML-ключей, балансировщики и `__upstream__`-теги, обязательный finalblock-rule/outbound.
- `test_migrate_yaml` — round-trip-тесты `scripts/migrate_yaml.py` (singular → multi).
- `test_golden` — golden-тесты: каждый пример из `examples/*/config.yaml` прогоняется через полный пайплайн генерации, результат сравнивается с эталонными файлами в том же каталоге.

## Строки в `config.yaml` — почему кавычки обязательны

YAML-парсер автоматически определяет тип скалярного значения. Без кавычек некоторые строки интерпретируются неверно:

| Значение без кавычек | Что видит парсер | Правильно |
|----------------------|-----------------|-----------|
| `short_id: 0000000000000000` | целое число `0` | `short_id: "0000000000000000"` |
| `secret: 00000000000000000000000000000000` | целое число `0` | `secret: "00000000000000000000000000000000"` |
| `ip: 0.0.0.0` | строка (здесь безопасно, но не гарантировано) | `ip: "0.0.0.0"` |
| `mode: yes` | булево `True` | `mode: "yes"` |

Особенно опасны ведущие нули: в YAML 1.1 `0777` — это восьмеричное число `511`, а не строка `"0777"`. Значения `short_id` и `secret` в формате Reality/MTProxy выглядят именно так — сплошные шестнадцатеричные символы без разделителей, которые YAML 1.1 может распознать как целое или восьмеричное число.

**Правило:** все строковые значения в `config.yaml` должны быть заключены в кавычки. Числами (без кавычек) оставляют только явные целые числа: `listen_port`, `port`, `caddy_dest_port`, `other_dest_port`, `chain_port`, `mtu`. Это соглашение распространяется на `config_example.yaml` и все примеры в `examples/`; `scripts/migrate_yaml.py` генерирует выходной YAML с этой конвенцией автоматически.

## Краткая структура проекта

- `tunnel-ops.sh` — основной CLI-скрипт.
- `lib/` — модули с логикой команд и генерации.
- `config_example.yaml` — пример стартового конфига.
- `requirements.txt` — Python-зависимости для production (PyYAML).
- `requirements-dev.txt` — зависимости для разработки (pytest, pytest-cov).
- `port_forward.sh` — вспомогательный скрипт port forwarding.
- `docs/` — подробная документация.
- `sites/` — статические файлы fallback-сайтов; каждая поддиректория `sites/<name>/` копируется в `/var/www/<name>/`.
- `examples/` — эталонные примеры для разных топологий (xray vless/xhttp, MTProxy, sing-box chain, socks+mtproxy); служат golden-фикстурами для тестов.
- `tests/` — Python-тесты для логики генерации конфигов.
