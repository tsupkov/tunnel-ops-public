# Артефакты и управляемые файлы

Документ фиксирует, какие файлы создаёт/обновляет `tunnel-ops`, кто за это отвечает и как с ними обращаться.

> Подробные сценарии запуска команд (`init`, `xray set/get`, `caddy install`, `mtproxy set/get` и т.д.) см. в [Команды (`tunnel-ops.sh`)](commands.md).

## Как читать классификацию

- **Исходный** — хранится в репозитории, редактируется вручную и используется как вход.
- **Runtime (генерируемый)** — собирается из `config.yaml` или внешних данных, используется сервисами во время работы.
- **Служебный** — системные unit/env/репозиторные ключи, логи, вспомогательные системные файлы.

## Примеры сценариев (в репозитории)

В каталоге `examples/` собраны минимальные сценарии, где:

- `config.yaml` — **входной** файл для генератора;
- остальные файлы в папке — **ожидаемые артефакты**, которые создаются текущими командами (`xray set/get`, `mtproxy set/get`) для этого конкретного сценария.

Ссылки:

- [examples/xray-vless-xhttp-reality-caddy-direct](../examples/xray-vless-xhttp-reality-caddy-direct) — VLESS XHTTP + Reality + локальный Caddy (fallback-сайт)
- [examples/xray-vless-xhttp-reality-direct](../examples/xray-vless-xhttp-reality-direct) — VLESS XHTTP + Reality без Caddy (маскировка под внешний сайт через `other_dest_*`)
- [examples/xray-vless-raw-reality-pool](../examples/xray-vless-raw-reality-pool) — VLESS TCP raw Reality + балансировщик `mode: pool` (load-balancing по группе серверов)
- [examples/xray-vless-raw-reality-caddy-route](../examples/xray-vless-raw-reality-caddy-route) — VLESS TCP raw Reality + Caddy + правила маршрутизации (`xray.rules`)
- [examples/xray-multi-inbound](../examples/xray-multi-inbound) — несколько VLESS inbound'ов (multi-form) на одном сервере одновременно
- [examples/xray-wg-route](../examples/xray-wg-route) — WireGuard inbound + маршрутизация трафика wg-пользователей
- [examples/socks-mtproxy-fake-chain](../examples/socks-mtproxy-fake-chain) — Xray как локальный SOCKS5-прокси (`protocol: "socks"`, `127.0.0.1:1090`) + MTProxy с `outbound.mode: chain`, который направляет трафик через этот SOCKS
- [examples/mtproxy-classic-direct](../examples/mtproxy-classic-direct) — классический MTProxy с прямым выходом на Telegram

---

## Xray-конфиги

| Путь | Кто создаёт/обновляет | Назначение | Тип | Можно редактировать вручную |
|---|---|---|---|---|
| `/etc/tunnel-ops/config.yaml` | `./tunnel-ops.sh init` (копирует из `config_example.yaml`) | Главный входной конфиг инфраструктуры, из него строятся runtime-файлы | Исходный (в системе) | **Да**, это основной редактируемый файл |
| `/usr/local/etc/xray/config.json` | `runtime_config_builder.py set` (вызывается из `./tunnel-ops.sh xray set -s ...`) | Runtime-конфиг Xray под конкретный `server` | Runtime | **Нежелательно**; перезаписывается при следующем `xray set` |
| `debug.log` (в корне репозитория) | `runtime_config_builder.py` (логгер) | Отладочный лог генератора конфигов | Служебный | Да, но обычно только читать/чистить |

**Комментарий:** ручные изменения в `config.json` теряются после повторной генерации. Правки лучше вносить в `/etc/tunnel-ops/config.yaml`. Теги inbound'ов и outbound'ов в сгенерированном `config.json` — это пользовательские ключи из `xray.inbounds` / `xray.outbounds` в YAML; авто-генерируемые upstream-теги имеют префикс `__upstream__` и используются балансировщиком pool-режима.

---

## Caddy-конфиги

| Путь | Кто создаёт/обновляет | Назначение | Тип | Можно редактировать вручную |
|---|---|---|---|---|
| `/etc/caddy/Caddyfile` | `runtime_config_builder.py set` (когда mode сервера включает caddy) | Runtime-конфиг Caddy для fallback/reality-сценариев | Runtime | **Нежелательно**; перезаписывается `xray set` |
| `/var/www/example_sh_media/index.html` | `./tunnel-ops.sh caddy install` (`cp -a` из `sites/example_sh_media/`) | Статическая fallback-страница (SH-Media, дефолт; глобальный CDN-лендинг) | Runtime (контент) | Да, но изменения могут быть затёрты повторным `caddy install` |
| `/var/www/example_sh_media/styles.css` | `./tunnel-ops.sh caddy install` (`cp -a` из `sites/example_sh_media/`) | Стили fallback-сайта SH-Media | Runtime (контент) | Да, с тем же ограничением |
| `/etc/apt/sources.list.d/caddy-stable.list` | `./tunnel-ops.sh caddy install` | APT-источник для установки/обновления Caddy | Служебный | Обычно нет необходимости |
| `/usr/share/keyrings/caddy-stable-archive-keyring.gpg` | `./tunnel-ops.sh caddy install` | GPG-ключ репозитория Caddy | Служебный | Обычно нет необходимости |

---

## MTProxy-файлы

| Путь | Кто создаёт/обновляет | Назначение | Тип | Можно редактировать вручную |
|---|---|---|---|---|
| `/opt/MTProxy/mtproto-proxy` | `./tunnel-ops.sh mtproxy install` (сборка из исходников) | Исполняемый бинарник MTProxy | Runtime (бинарник) | Не рекомендуется |
| `/opt/MTProxy/proxy-secret` | `mtproxy_prepare_runtime_artifacts` (скачивает с `core.telegram.org`) | Telegram proxy secret для запуска MTProxy | Runtime | Обычно нет |
| `/opt/MTProxy/proxy-multi.conf` | `mtproxy_prepare_runtime_artifacts` + `mtproxy-update.service` | Список DC/маршрутов Telegram для MTProxy | Runtime | **Нет**, регулярно обновляется сервисом |
| `/etc/tunnel-ops/mtproxy.env` | `runtime_config_builder.py mtproxy-set` (через `./tunnel-ops.sh mtproxy set`) | Параметры запуска MTProxy (`MTPROXY_*`) | Runtime | **Нежелательно**; перегенерируется `mtproxy set` |
| `/etc/sing-box/config.json` | `runtime_config_builder.py mtproxy-set` (только для outbound `chain`) | Runtime-конфиг sing-box для цепочки MTProxy -> upstream | Runtime | **Нежелательно**; перегенерируется `mtproxy set` |

---

## Systemd unit/env/service-файлы

| Путь | Кто создаёт/обновляет | Назначение | Тип | Можно редактировать вручную |
|---|---|---|---|---|
| `/etc/systemd/system/mtproxy.service` | `mtproxy_write_systemd_units` | Основной unit MTProxy (читает `/etc/tunnel-ops/mtproxy.env`) | Служебный | Можно, но правки могут быть затёрты при `mtproxy install`/подготовке артефактов |
| `/etc/systemd/system/mtproxy-update.service` | `mtproxy_write_systemd_units` | oneshot-обновление `/opt/MTProxy/proxy-multi.conf` | Служебный | Аналогично: не рекомендуется |
| `/etc/systemd/system/mtproxy-update.timer` | `mtproxy_write_systemd_units` | Таймер ежедневного запуска `mtproxy-update.service` | Служебный | Аналогично: не рекомендуется |
| `/etc/tunnel-ops/mtproxy.env` | `runtime_config_builder.py mtproxy-set` | EnvironmentFile для `mtproxy.service` | Runtime + служебная связка | Лучше менять через `config.yaml` |
| `/etc/sysctl.d/99-mtproxy.conf` | `mtproxy_prepare_runtime_artifacts` | Системная настройка `kernel.pid_max=65535` для стабильного запуска MTProxy | Служебный | Можно, но тогда нужно осознанно сопровождать вручную |

---

## Клиентские артефакты

> Эти артефакты **не пишутся в файлы по умолчанию**: команды выводят их в stdout, а оператор сам сохраняет/передаёт клиенту.

| Путь/формат | Кто создаёт | Назначение | Тип | Можно редактировать вручную |
|---|---|---|---|---|
| stdout (`xray get --json`) | `runtime_config_builder.py get` | Клиентский JSON-профиль Xray/VLESS | Runtime (выход команды) | Да, если сохраняете в свой файл |
| stdout (`xray get --link`) | `runtime_config_builder.py get` | Share-link для клиента | Runtime (выход команды) | Да |
| stdout (`xray get --qr`) | `runtime_config_builder.py get` + `qrencode` | QR для быстрого импорта в клиент | Runtime (выход команды) | Да |
| stdout (`mtproxy get`) | `runtime_config_builder.py mtproxy-get` | Telegram-ссылка подключения к MTProxy | Runtime (выход команды) | Да |

> `xray get` применимо для серверов с `protocol: "vless"` или `protocol: "wg"`. При других значениях команда завершится с ошибкой.

---

## Другие важные файлы под управлением tunnel-ops

| Путь | Кто создаёт/обновляет | Назначение | Тип | Можно редактировать вручную |
|---|---|---|---|---|
| `config_example.yaml` (в репозитории) | поддерживается разработчиком | Шаблон, который `init` копирует в `/etc/tunnel-ops/config.yaml` | Исходный | Да |
| `sites/<name>/...` (в репозитории) | поддерживаются разработчиком | Исходники fallback-сайтов; каждая поддиректория `sites/<name>/` копируется в `/var/www/<name>/`. Сейчас в репо: `example_sh_media` (дефолт через `caddy.site_root`) | Исходный | Да |
| `~/.bashrc` целевого пользователя | `./tunnel-ops.sh init` (`ensure_color_bash`) | Включение `force_color_prompt=yes` | Служебный (пользовательская среда) | Да |
| `/etc/vim/vimrc` или `/etc/vimrc` | `./tunnel-ops.sh init` (`ensure_color_vi`) | Добавление/актуализация блока `desert console fix` | Служебный (системная среда) | Да |

---

## Что считать источником истины

1. **Для сетевых параметров и профилей** — `/etc/tunnel-ops/config.yaml`.
2. **Для runtime-конфигов (`xray`, `caddy`, `mtproxy.env`, `sing-box`)** — генератор; правки руками считаются временными.
3. **Для unit/таймера MTProxy** — функции генерации unit-файлов в tunnel-ops; ручные правки допустимы только как осознанное отклонение.

## Связанные документы

- Команды и когда что генерируется: [docs/commands.md](commands.md)
- Спецификация входного YAML: [docs/config.md](config.md)
- Внутреннее устройство и генератор: [docs/development.md](development.md)
