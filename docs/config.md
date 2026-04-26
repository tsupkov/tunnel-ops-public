# Конфигурация (`config.yaml`)

`/etc/tunnel-ops/config.yaml` — центральный конфиг проекта. На его основе генерируются runtime-конфиги Xray, Caddy, MTProxy и клиентские данные.

## Корневые разделы

| Раздел | Назначение |
|--------|-----------|
| `defaults` | Базовый шаблон: значения, общие для всех серверов |
| `users` | Справочник пользователей — параметры по протоколам (VLESS, WireGuard) |
| `sites` | Справочник алиасов доменов (`alias → host`) |
| `pools` | Группы серверов для маршрутизации |
| `servers` | Серверные профили с переопределениями поверх `defaults` |

Любой неизвестный ключ в корне или во вложенных блоках — ошибка валидации.

## `defaults` и наследование

`defaults` имеет ту же форму, что и один элемент `servers.<name>` (поля `ip`, `caddy`, `xray`, `mtproxy`). При merge действуют следующие правила:

| Тип поля | Правило |
|----------|---------|
| Скаляр (`str / int / null`) | Серверное значение, если не `null`; иначе значение из `defaults` |
| Вложенный объект | Рекурсивный merge по каждому полю |
| Список | Серверный список, если непустой; иначе список из `defaults` |
| Словарь `dict[str, dataclass]` (`xray.inbounds`, `xray.outbounds`) | **Opt-in по присутствию ключа**: в итоговый конфиг попадают **только** теги, явно упомянутые в `servers.<name>`; теги, объявленные только в `defaults`, **не наследуются автоматически**. Если значение упомянутого тега — `null`/пустой объект, поля наследуются из `defaults` целиком. Если тег упомянут с переопределениями — поля смерджатся field-by-field с `defaults`. |
| Словарь скаляров | Серверный словарь, если непустой; иначе словарь из `defaults` |

> **Зачем opt-in.** `defaults.xray.inbounds` и `defaults.xray.outbounds` играют роль «библиотеки заготовок»: один раз описали `vless_in`/`wg_in`/`socks_in` в `defaults`, а каждый сервер берёт только нужные ему. Это исключает ситуацию, когда WG-роутер автоматически получает VLESS-инбаунд (с обязательными полями reality), а VLESS-edge — лишний WG-порт.

> **Правила-only-в-сервере:** `xray.rules` — список, специфичный для конкретного сервера. В `defaults.xray` поле `rules` запрещено, чтобы не происходило неожиданного «склеивания» правил между серверами.

## Секция `users`

Справочник пользователей. Каждый ключ — произвольное имя пользователя; значение — объект с полями, специфичными для протоколов.

| Поле | Протокол | Описание |
|------|----------|----------|
| `vless_email` | VLESS | Идентификатор пользователя в Xray |
| `vless_uuid` | VLESS | UUID для аутентификации в VLESS; сгенерируйте командой: `xray uuid` |
| `wg_ip` | WireGuard | IP-адрес клиента в сети WireGuard |
| `wg_private_key` | WireGuard | Приватный ключ клиента WireGuard; сгенерируйте: `xray wg`. Используется в клиентских артефактах (`xray get`) |
| `wg_public_key` | WireGuard | Публичный ключ клиента WireGuard (парный к `wg_private_key`); попадает в `peers[].publicKey` серверного xray-конфига |

Все поля **опциональны** при разборе конфига. Ошибка возникает только при генерации артефакта для протокола, которому не хватает нужного поля (например, `vless_uuid` обязателен при генерации Xray-конфига для VLESS-сервера; `wg_public_key` — для серверного wg-инбаунда; `wg_private_key` — для клиентских артефактов wg).

Один пользователь может содержать поля сразу нескольких протоколов.

```yaml
users:
  alice:
    vless_email: "alice@example.com"
    vless_uuid:  "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    wg_ip:       "10.8.0.2"
    wg_private_key: "ALICE_PRIVATE_KEY..."
    wg_public_key:  "ALICE_PUBLIC_KEY..."
  bob_wg_only:
    wg_ip: "10.8.0.3"
    wg_private_key: "BOB_PRIVATE_KEY..."
    wg_public_key:  "BOB_PUBLIC_KEY..."
```

## Секция `xray`: multi-форма

`xray` принимает три ключа: `inbounds`, `outbounds`, `rules`. Все три необязательны — пустой блок допустим.

```yaml
xray:
  inbounds:
    <inbound_tag>:   { ... }    # один или несколько inbound'ов
  outbounds:
    <outbound_tag>:  { ... }    # один или несколько outbound'ов
  rules:
    - { inbound: ..., match: { users: [...] }, outbound: ... }
```

### Грамматика тегов

Ключи в `inbounds`/`outbounds` (теги) — пользовательские имена. Регекс: `^[A-Za-z][A-Za-z0-9_-]{0,63}$` (латиница, цифры, `_`, `-`; первый символ — буква; до 64 символов).

Зарезервированы:
- точные имена `block`, `direct` — используются движком автоматически;
- префикс `__upstream__` — используется для авто-генерируемых upstream-outbound'ов внутри pool-балансировщика.

### `inbounds.<tag>`

Все поля inbound'а — те же, что были в singular-форме, плюс ключ-тег вокруг них.

| Поле | Тип | Описание |
|------|-----|----------|
| `listen_url` | `str` | Адрес, на котором слушает inbound (обычно `0.0.0.0`) |
| `listen_port` | `int` | Порт |
| `protocol` | `"vless" / "socks" / "wg"` | Протокол |
| `vless_param` | объект | См. ниже (для `protocol: "vless"`) |
| `wg_param` | объект | См. ниже (для `protocol: "wg"`) |

#### Режимы VLESS (`vless_param.mode`)

| mode | Транспорт | Caddy как destination |
|------|-----------|-----------------------|
| `raw-reality` | TCP | нет |
| `raw-reality-caddy` | TCP | да |
| `xhttp-reality` | HTTP/XHTTP | нет |
| `xhttp-reality-caddy` | HTTP/XHTTP | да |

**Без Caddy** (`raw-reality`, `xhttp-reality`): задаётся внешний маскировочный сайт через `reality.other_dest_name` + `reality.other_dest_port`.

**С Caddy** (`*-caddy`): Xray проксирует Reality-трафик в локально запущенный Caddy:
- `caddy_dest_addr` — сетевой адрес локального Caddy (обычно `127.0.0.1`);
- `caddy_dest_port` — порт Caddy (обычно `8443`);
- `caddy_dest_name` — алиас из `sites`, используемый как SNI при TLS-соединении с Caddy.

На одном сервере допускается **не более одного** vless-inbound с режимом, использующим caddy.

#### Режим WireGuard (`protocol: "wg"`)

При `protocol: "wg"` параметры задаются в блоке `wg_param`.

| Поле | Тип | Описание |
|------|-----|----------|
| `private_key_server` | `str` | Приватный ключ WireGuard-сервера (`secretKey` в конфиге Xray) |
| `public_key_server` | `str` | Публичный ключ сервера; используется в клиентских артефактах как `peers[].publicKey` |
| `mtu` | `int` | MTU |
| `users` | `list[str]` | Список имён пользователей (ссылки на `users.<name>`); каждый пользователь должен иметь `wg_ip`, `wg_private_key`, `wg_public_key` |

Серверный xray-конфиг для wg-инбаунда генерирует **по одному `peers[]` на каждого пользователя** из `wg_param.users`: `publicKey` берётся из `users.<name>.wg_public_key`, `allowedIPs` — `["{wg_ip}/32"]`. Клиентские артефакты (`xray get`) для конкретного пользователя используют его собственный `wg_private_key` и общий `public_key_server`.

#### Режим SOCKS (`protocol: "socks"`)

При `protocol: "socks"` Xray запускает локальный SOCKS5-прокси без авторизации (UDP включён). Применение — построение цепочек: MTProxy с `outbound.mode: chain` → этот SOCKS → upstream.

Обязательные поля: только `listen_url`, `listen_port`. Блоки `vless_param`/`wg_param` не нужны.

`xray get` для SOCKS-инбаунда не поддерживается (клиентские ссылки/JSON генерируются только для VLESS и WireGuard).

### `outbounds.<tag>`

Каждый outbound описывает, **куда** уходит трафик, попавший в него по правилам.

| Поле | Тип | Назначение |
|------|-----|-----------|
| `mode` | `"direct" / "pool" / "node"` | Тип outbound'а (см. ниже) |
| `user_vnext` | ссылка на `users.<name>` | Пользователь, чьим UUID/email подписывается upstream-соединение (для `pool` и `node`) |
| `pool_vnext` | ссылка на `pools.<name>` | Пул серверов, по которым балансирует `mode: pool` |
| `node` | ссылка на `servers.<name>` | Конкретный сервер для `mode: node` |

Совместимость полей по `mode`:

| mode | Обязательные поля | Запрещённые поля |
|------|------------------|------------------|
| `direct` | — | `user_vnext`, `pool_vnext`, `node` |
| `pool` | `user_vnext`, `pool_vnext` | `node` |
| `node` | `user_vnext`, `node` | `pool_vnext` |

Семантика:

- **`direct`** — прямой выход (xray-`freedom` outbound). Типично для edge-узлов: трафик уходит в интернет с этого сервера.
- **`pool`** — балансировщик (`leastPing`) по серверам пула. Внутри генерится один авто-тег `__upstream__<server>__<user_vnext>` на каждую уникальную пару (server, user_vnext) и `subjectSelector` для `burstObservatory`.
- **`node`** — фиксированное upstream-соединение к одному конкретному серверу (без балансировки и без burst-метрик).

### `rules[]`

Список правил (first-match-wins). Каждое правило связывает inbound с outbound, опционально фильтруя по пользователям.

| Поле | Описание |
|------|----------|
| `inbound` | Тег inbound'а (обязательно) |
| `match.users` | Список user-имён, к которым применяется правило (необязательно; пусто = catch-all для inbound'а) |
| `outbound` | Тег outbound'а (обязательно) |

В `match` сейчас поддерживается только поле `users`. Любые другие поля (`sourceIP`, `domain`, и т.п.) — ошибка валидации (отложено).

Пере-протокольная семантика `match.users`:
- **VLESS-inbound:** правило транслируется в xray-routing-rule с `user: [<vless_email>...]`.
- **WireGuard-inbound:** правило транслируется в `sourceIP: ["<wg_ip>/32"...]` (потому что WG не несёт user-identity на уровне пакетов).
- **SOCKS-inbound:** `match.users` запрещён — SOCKS5 без аутентификации не позволяет различать пользователей. Допустимы только catch-all правила.

В конец списка правил автоматически дописывается финальный block-rule, и в outbounds — `{tag: block, protocol: blackhole}`. Трафик, не подходящий ни под одно правило, уходит в blackhole.

## Секция `mtproxy`

Без изменений относительно базовой схемы. Кратко:

| Поле | Тип | Назначение |
|------|-----|-----------|
| `inbound.mode` | `"classic" / "secure" / "fake"` | Режим MTProxy |
| `inbound.secret` | hex(16) | Секрет (`openssl rand -hex 16`) |
| `inbound.port` | `int` | Порт |
| `inbound.domain` | ссылка на `sites` | Маскировочный домен (для `secure`/`fake`) |
| `outbound.mode` | `"direct" / "chain"` | Прямой выход или цепочка через локальный SOCKS |
| `outbound.chain_ip` / `chain_port` | `str` / `int` | Адрес локального SOCKS (для `chain`) |

## Ссылочные поля

Поля, которые проверяются как ссылки на разделы `users` / `sites` / `pools` / `servers`:

**На `users`:**
- `xray.inbounds.<tag>.vless_param.users[]`
- `xray.inbounds.<tag>.wg_param.users[]`
- `xray.outbounds.<tag>.user_vnext`
- `xray.rules[i].match.users[]`

**На `sites`:**
- `xray.inbounds.<tag>.vless_param.reality.other_dest_name`
- `xray.inbounds.<tag>.vless_param.reality.caddy_dest_name`
- `mtproxy.inbound.domain`

**На `pools`:**
- `xray.outbounds.<tag>.pool_vnext`

**На `servers`:**
- `pools.<name>[]`
- `xray.outbounds.<tag>.node`

## Зависимости и циклы

Каждый элемент `pools.<name>[]` должен ссылаться на существующий `servers.<name>`. Граф зависимостей `server → pool_vnext-серверы ∪ outbound.node`-серверы строится для всех серверов; циклы (включая self-loop через `node`) запрещены.

## Валидация

1. **Структура и типы** — `dict/list/str/int/null`; `bool` не принимается как `int`; перечисления (mode, protocol) проверяются по whitelist.
2. **Грамматика тегов** — каждый ключ `inbounds`/`outbounds` валидируется regex'ом и не должен совпадать с зарезервированными именами/префиксами.
3. **Совместимость outbound `mode` ↔ полей** — direct/pool/node допускают только свой набор полей.
4. **Ссылочная целостность** — все references (`users/sites/pools/servers`) должны существовать.
5. **Семантика правил** — `match.users` несовместим с socks-инбаундом; `rule.inbound`/`rule.outbound` существуют на сервере.
6. **Циклы** — DFS по графу `server → pool/node-server`.
7. **Семантика генераторов** — при генерации runtime-файлов проверяются обязательные поля (например, `reality.private_key` для vless-inbound).

## Что меняется при resolve

При построении resolved-модели (используется генераторами):
- `users[]` в inbound превращаются из имён в объекты `{name, vless_email, vless_uuid, wg_ip}`;
- `outbound.user_vnext` — из имени в объект пользователя;
- `outbound.pool_vnext` — добавляется список целевых серверов (`pool_vnext_servers`);
- `sites`-алиасы заменяются реальными host-строками;
- `vless_param.mode` раскладывается в признаки `transport`, `has_reality`, `has_caddy`;
- `rule.match.users` — из списка имён в список объектов пользователей;
- каждому resolved-inbound и resolved-outbound присваивается поле `tag` (равное YAML-ключу).

## Примеры

### Пример 1: opt-in с переопределениями (field-by-field merge)

```yaml
defaults:
  xray:
    inbounds:
      vless_in:
        listen_url: "0.0.0.0"
        listen_port: 443
        protocol: "vless"
        vless_param:
          mode: "raw-reality"
          reality:
            private_key: "AAAA..."
            public_key:  "BBBB..."
            short_id:    "0000000000000000"

servers:
  edge_1:
    xray:
      inbounds:
        # Сервер явно упомянул `vless_in` — opt-in. Поля смерджатся с defaults
        # field-by-field: listen_url/listen_port/protocol/reality.* унаследуются,
        # users и reality.other_dest_* — серверные.
        vless_in:
          vless_param:
            users: ["user_all"]
            reality:
              other_dest_name: "fake_de"
              other_dest_port: 443
```

После merge у `edge_1` будет `inbounds.vless_in` со всеми полями из defaults плюс `users` и `reality.other_dest_*` из сервера.

### Пример 2: opt-in без переопределений (`<tag>: null`)

```yaml
defaults:
  xray:
    inbounds:
      socks_in:
        listen_url: "127.0.0.1"
        listen_port: 1080
        protocol: "socks"

servers:
  node:
    xray:
      inbounds:
        socks_in:           # значение опущено (null) — все поля из defaults
      outbounds:
        direct_out: { mode: "direct" }
      rules:
        - { inbound: "socks_in", outbound: "direct_out" }
```

`socks_in:` без значения (или с явным `null`) — это валидный opt-in: тег попадёт в итоговый конфиг со всеми полями из defaults.

### Пример 3: defaults как библиотека заготовок

```yaml
defaults:
  xray:
    inbounds:
      vless_in: { listen_port: 443,   protocol: "vless" }
      wg_in:    { listen_port: 51820, protocol: "wg" }
      socks_in: { listen_port: 1080,  protocol: "socks" }

servers:
  vless_edge:
    xray:
      inbounds:
        vless_in:
          vless_param: { users: ["alice"], reality: { ... } }
        # wg_in и socks_in НЕ попадают в итог — сервер их не упомянул.

  wg_router:
    xray:
      inbounds:
        wg_in:
          wg_param: { private_key_server: "...", users: ["alice"] }
        # vless_in и socks_in НЕ попадают в итог.
```

Каждый сервер получает только те inbound'ы, которые ему нужны. Поля, обязательные для одного протокола (например, `reality.*` для VLESS), не «утекают» в серверы других протоколов.

### Пример 4: рутер с балансировкой и фиксированным узлом

```yaml
servers:
  router:
    xray:
      inbounds:
        vless_in: { protocol: "vless", listen_port: 443, vless_param: { ... } }
      outbounds:
        edge_pool:
          mode: "pool"
          user_vnext: "user_inner"
          pool_vnext: "pool_eu_edge"
        next_de:
          mode: "node"
          node: "edge_de"
          user_vnext: "user_inner"
        local:
          mode: "direct"
      rules:
        - inbound: "vless_in"
          match: { users: ["user_local"] }
          outbound: "local"
        - inbound: "vless_in"
          match: { users: ["user_eu"] }
          outbound: "next_de"
        - inbound: "vless_in"
          outbound: "edge_pool"
```

Семантика: `user_local` → прямой выход с router'а; `user_eu` → жёстко через `edge_de`; все остальные пользователи `vless_in` → балансируются по `pool_eu_edge`. Любой трафик, не попавший ни в одно правило, уходит в blackhole (авто-block).

Полные конфиги с реальными значениями ключей — см. [`examples/`](../examples/), особенно [`xray-multi-inbound`](../examples/xray-multi-inbound).
