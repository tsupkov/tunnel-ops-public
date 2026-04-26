# Команды (`tunnel-ops.sh`)

Документ описывает команды `tunnel-ops.sh`: что они делают, какие файлы читают и когда их использовать.

> Все примеры предполагают запуск из корня репозитория: `./tunnel-ops.sh ...`.

## Общая схема CLI

### Формат вызова

```bash
./tunnel-ops.sh <command> [subcommand] [options]
```

Основные верхнеуровневые команды:

- `init`
- `files`
- `gen`
- `xray ...`
- `caddy ...`
- `mtproxy ...`
- `status`

### Общие требования к запуску

- Большинство команд управляют пакетами, systemd и файлами в `/etc`, `/usr/local`, `/opt`, поэтому обычно требуют root (`sudo`).
- Команды `gen`, `xray get ...` и `mtproxy get` могут использоваться без root, они не изменяют systemd-сервисы.
- При ошибке синтаксиса команда завершается с ненулевым кодом и печатает usage/error.

---

## `init`

### Назначение

Полная первичная инициализация сервера: базовые пакеты, конфиг tunnel-ops, установка Xray/Caddy/MTProxy (и sing-box), подготовка runtime-артефактов и приведение сервисов к ожидаемому стартовому состоянию.

### Синтаксис

```bash
./tunnel-ops.sh init
```

### Что команда читает

- Локальный шаблон `config_example.yaml` из репозитория.
- Текущее состояние системы:
  - наличие `apt`, `systemctl`;
  - наличие уже установленных бинарников (`xray`, `caddy`, `sing-box`, `mtproto-proxy`);
  - домашний каталог целевого пользователя (`$SUDO_USER` / `$HOME`).

### Что создаёт или меняет

`init` выполняет длинную последовательность шагов, в том числе:

- `apt update/upgrade`, установку `python3-yaml`, `qrencode`;
- создание `/etc/tunnel-ops` и копирование `/etc/tunnel-ops/config.yaml`;
- изменение `~/.bashrc` (цветной prompt) и системного `vimrc`;
- установку `xray`, `caddy`, `mtproxy` (если отсутствуют) и sing-box **строго версии 1.12.4** с последующим `apt-mark hold sing-box` (другие версии некорректно обрабатывают DNS; v1.13.6 содержит известный баг);
- подготовку MTProxy runtime-файлов (секреты, unit-файлы, env, sysctl);
- остановку и disable для `xray`, `caddy`, `sing-box`, `mtproxy.service`;
- запуск и enable `mtproxy-update.service` и `mtproxy-update.timer`.

### Когда использовать

- На «чистом» сервере для первичного развёртывания окружения.
- После ручных изменений системы, когда нужно привести базовые компоненты к ожидаемому состоянию tunnel-ops.

### Примеры запуска

```bash
sudo ./tunnel-ops.sh init
```

---

## `files`

### Назначение

Показывает **полный список известных путей**, которые tunnel-ops создаёт/меняет в разных сценариях (`init`, `xray`, `caddy`, `mtproxy`).

### Синтаксис

```bash
./tunnel-ops.sh files
```

### Что команда читает

- Переменные окружения пользователя (`$SUDO_USER`, `$HOME`) для расчёта пути к `~/.bashrc`.
- Наличие системного `vimrc` (`/etc/vim/vimrc` или `/etc/vimrc`) для вывода корректного пути.

### Что создаёт или меняет

- Ничего не изменяет.
- Печатает отсортированный список путей в stdout.

### Когда использовать

- Перед аудитом изменений.
- Для быстрого понимания «зоны ответственности» tunnel-ops по файлам.

### Примеры запуска

```bash
./tunnel-ops.sh files
./tunnel-ops.sh files | less
```

---

## `gen`

### Назначение

Генерирует случайные криптографические параметры для всех поддерживаемых протоколов и печатает их в stdout. **Ничего не меняет в системе.**

### Синтаксис

```bash
./tunnel-ops.sh gen
```

### Что читает

- Наличие `xray` и `openssl` в системе.
- `/proc/sys/kernel/random/uuid` — UUID для Xray.
- `/dev/urandom` — MTProxy secret.
- Вывод `xray x25519` — пара ключей Xray Reality (X25519).
- Вывод `xray wg` — пара ключей WireGuard.

### Что создаёт или меняет

Ничего не меняет. Печатает в stdout:

```
Команда gen генерирует случайные параметры и ничего не меняет.

Xray
uuid: <uuid>
private_key: <private_key>
public_key: <public_key>
short_id: <short_id>

MTProxy
secret: <32 hex символа>

WireGuard
private_key (server): <key>
public_key (server): <key>
# Для каждого WG-юзера сгенерируйте отдельную пару ключей повторным вызовом 'xray wg'
# и положите её в users.<name>.wg_private_key / wg_public_key.
```

### Когда использовать

- Перед заполнением `config.yaml` — чтобы быстро сгенерировать все необходимые ключи.
- Для замены скомпрометированных или устаревших ключей.

### Примеры запуска

```bash
./tunnel-ops.sh gen
```

---

## `xray ...`

### Назначение группы

Управление Xray-частью: установка, генерация runtime-конфига/клиентских артефактов, остановка сервиса.

### Подкоманды и синтаксис

```bash
./tunnel-ops.sh xray install
./tunnel-ops.sh xray stop
./tunnel-ops.sh xray set -s <server_name>
./tunnel-ops.sh xray get -s <server_name> -u <user_name> [-i <inbound_tag>] [--json] [--link] [--qr]
```

#### Выбор inbound в `xray get` (при multi-inbound)

С multi-form-конфигом на сервере может быть несколько inbound'ов (например, vless + wg одновременно). `xray get` всегда генерирует артефакт под **один конкретный** inbound, и выбор работает так:

- Ищутся inbound'ы (`vless` или `wg`), в `users:` которых присутствует `<user_name>`.
- **0 совпадений** → ошибка `User '...' не подписан ни на один inbound сервера '...'`.
- **1 совпадение** → авто-выбор, флаг `-i` не нужен.
- **≥2 совпадений** → требуется явный `-i <tag>`; иначе ошибка с подсказкой и списком доступных тегов.
- Если `-i <tag>` указан, проверяется, что тег существует на сервере и user в его `users:`.

### Что читает

- Для `install`: внешние ресурсы (официальный install script Xray).
- Для `set/get`: `/etc/tunnel-ops/config.yaml` через Python-генератор `lib/runtime_config_builder.py`.
- Для `set`: также текущий systemd-статус сервисов и признак `caddy` в mode (`has-caddy`).

### Что создаёт или меняет

- `xray install`:
  - устанавливает Xray;
  - затем останавливает и disable `xray`.
- `xray set -s ...`:
  - генерирует runtime-конфиг Xray (`/usr/local/etc/xray/config.json`);
  - при необходимости генерирует `/etc/caddy/Caddyfile`;
  - делает `restart + enable` для `xray`;
  - если серверный mode включает caddy — `restart + enable` для `caddy`, иначе `stop + disable`.
- `xray get ...`:
  - **ничего не пишет в систему**, печатает клиентские артефакты в stdout:
    - `--json` — JSON,
    - `--link` — share-ссылку,
    - `--qr` — QR (через `qrencode`).
  - Нужен хотя бы один из `--json|--link|--qr`.
  - Применимо к inbound'ам с `protocol: "vless"` или `protocol: "wg"`; для других протоколов (`socks` и т.д.) команда завершается с ошибкой.
  - Для `wg`: `--link` выводит два формата — V2RayN (`wireguard://`, содержит `&mtu=...`) и ShadowRocket (INI, содержит `MTU = ...` в `[Interface]`); `--qr` кодирует INI-конфиг (ShadowRocket-формат, с MTU); `--json` содержит поле `mtu` в секции `outbounds[0].settings`.
- `xray stop`:
  - останавливает и disable `xray` и `caddy`.

### Когда использовать

- `install` — отдельная установка Xray без полного `init`.
- `set` — применить серверный профиль из `config.yaml` на конкретный сервер.
- `get` — выдать клиенту готовые параметры подключения.
- `stop` — штатно выключить xray+caddy связку.

### Примеры запуска

```bash
sudo ./tunnel-ops.sh xray install
sudo ./tunnel-ops.sh xray set -s de-1
./tunnel-ops.sh xray get -s de-1 -u alice --link --qr
sudo ./tunnel-ops.sh xray stop
```

---

## `caddy ...`

### Назначение группы

Установка Caddy и подготовка fallback-сайта.

### Подкоманды и синтаксис

```bash
./tunnel-ops.sh caddy install
```

### Что читает

- Наличие `apt` и текущую установку `caddy`.
- Официальные URL репозитория Caddy (GPG key + apt source).
- Локальную директорию `sites/` в репозитории (поддиректории с файлами fallback-сайтов).

### Что создаёт или меняет

- Добавляет apt-репозиторий Caddy и ключ.
- Устанавливает пакет `caddy`.
- Копирует все поддиректории `sites/<name>/` в `/var/www/<name>/` (каждая директория — отдельный fallback-сайт; конкретный из них выбирается через `caddy.site_root`).
- В конце останавливает и disable `caddy` (до явного `xray set`, где caddy может быть включён по mode).

### Когда использовать

- Если нужно установить Caddy отдельно от `init`.
- При восстановлении Caddy-части после ручного удаления/повреждения.

### Примеры запуска

```bash
sudo ./tunnel-ops.sh caddy install
```

---

## `mtproxy ...`

### Назначение группы

Управление MTProxy-частью: установка, генерация секрета, применение server-профиля, получение клиентской ссылки, остановка MTProxy/sing-box.

### Подкоманды и синтаксис

```bash
./tunnel-ops.sh mtproxy install
./tunnel-ops.sh mtproxy stop
./tunnel-ops.sh mtproxy set -s <server_name>
./tunnel-ops.sh mtproxy get -s <server_name>
```

### Что читает

- `install`:
  - внешние источники: GitHub `TelegramMessenger/MTProxy`, `core.telegram.org/getProxySecret`, `.../getProxyConfig`;
  - наличие инструментов сборки/apt/systemctl.
- `set/get`:
  - `/etc/tunnel-ops/config.yaml` через `lib/runtime_config_builder.py`.
- `set`:
  - сгенерированный `/etc/tunnel-ops/mtproxy.env` для определения режима (`direct/chain`).

### Что создаёт или меняет

- `mtproxy install`:
  - ставит build-зависимости;
  - клонирует/собирает MTProxy в `/opt/MTProxy`, раскладывает бинарник;
  - обновляет `proxy-secret` и `proxy-multi.conf`;
  - создаёт/обновляет systemd unit-файлы:
    - `mtproxy.service`,
    - `mtproxy-update.service`,
    - `mtproxy-update.timer`;
  - создаёт системного пользователя `mtproxy_user`;
  - подготавливает `/etc/tunnel-ops/mtproxy.env`;
  - применяет `sysctl` (`/etc/sysctl.d/99-mtproxy.conf`);
  - останавливает/disable `mtproxy`, включает/запускает update-service/timer.
- `mtproxy set -s ...`:
  - генерирует `/etc/tunnel-ops/mtproxy.env`;
  - при `chain` генерирует `/etc/sing-box/config.json`;
  - управляет `sing-box`:
    - `chain` => restart+enable,
    - `direct` => stop+disable;
  - делает restart+enable `mtproxy.service`.
- `mtproxy get -s ...`:
  - **ничего не пишет**, печатает клиентскую `tg://proxy?...` ссылку.
- `mtproxy stop`:
  - останавливает и disable `mtproxy.service` и `sing-box.service`.

### Когда использовать

- `install` — отдельная установка MTProxy-компонента.
- `set` — применить профиль MTProxy для сервера из `config.yaml`.
- `get` — получить готовую ссылку для Telegram-клиента.
- `stop` — безопасно выключить MTProxy-цепочку.

### Примеры запуска

```bash
sudo ./tunnel-ops.sh mtproxy install
sudo ./tunnel-ops.sh mtproxy set -s nl-2
./tunnel-ops.sh mtproxy get -s nl-2
sudo ./tunnel-ops.sh mtproxy stop
```

---

## `status`

### Назначение

Показать оперативный статус ключевых systemd-юнитов tunnel-ops и последние строки их журналов.

### Синтаксис

```bash
./tunnel-ops.sh status
```

### Что команда читает

- `systemctl is-active/is-enabled` для:
  - `xray`
  - `caddy`
  - `mtproxy.service`
  - `sing-box`
  - `mtproxy-update.service`
  - `mtproxy-update.timer`
- `journalctl -u <unit> -n N` для тех же юнитов:
  - `mtproxy.service`, `xray`, `sing-box` — последние 10 строк (более «живые» сервисы);
  - `caddy`, `mtproxy-update.service`, `mtproxy-update.timer` — последние 5 строк.

### Что создаёт или меняет

- Ничего не меняет.
- Печатает таблицу `active/enabled` и диагностические хвосты логов.

### Когда использовать

- После `set`/`stop` для быстрой проверки фактического состояния сервисов.
- При первичной диагностике проблем до углублённого анализа.

### Примеры запуска

```bash
sudo ./tunnel-ops.sh status
```

---

## Связанные документы

- Параметры и структура `config.yaml`: [docs/config.md](config.md)
- Файлы/артефакты, которыми управляет tunnel-ops: [docs/artifacts.md](artifacts.md)
- Port forwarding для MTProxy: [docs/port-forward.md](port-forward.md)
