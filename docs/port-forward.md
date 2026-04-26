# Port forwarding (`port_forward.sh`)

Документ описывает утилиту `port_forward.sh`: зачем она нужна, как её запускать и какие системные изменения она делает.

> Все примеры предполагают запуск из корня репозитория и с правами root (`sudo`), так как утилита меняет `sysctl`, `nftables` и `systemd`.

## Назначение

`port_forward.sh` — это утилита для управляемого проброса входящего TCP/UDP-порта на целевой IP/порт через `nftables`.

Что именно она делает:

- добавляет/удаляет связку правил **DNAT + FORWARD + MASQUERADE**;
- поддерживает как IPv4, так и IPv6 назначения;
- проверяет конфликты перед добавлением (занятый локальный порт, уже используемый входящий порт в `prerouting`);
- включает packet forwarding (`sysctl`) для нужного семейства адресов;
- умеет сохранить только свои таблицы в include-файл и подключить его к `/etc/nftables.conf`.

Практическая цель: быстро и предсказуемо настроить port forwarding без ручного редактирования ruleset и с возможностью сохранить изменения между перезагрузками.

## Синтаксис

### Общий формат

```bash
sudo ./port_forward.sh <command> [options]
```

Поддерживаемые команды:

- `add-rule --proto tcp|udp SOURCE_PORT DESTINATION_IP DESTINATION_PORT`
- `delete-rule --proto tcp|udp SOURCE_PORT DESTINATION_IP DESTINATION_PORT`
- `show`
- `save`

Также доступны `-h`, `--help`, `help`.

### Параметры

- `--proto tcp|udp` — протокол правила (`tcp` или `udp`).
- `SOURCE_PORT` — входящий порт на сервере (1..65535).
- `DESTINATION_IP` — IP назначения (поддерживаются IPv4 и IPv6).
- `DESTINATION_PORT` — порт на целевом хосте (1..65535).

### Валидация

Утилита завершится с ошибкой, если:

- нарушен формат команды;
- порт вне диапазона 1..65535;
- IP-адрес невалиден;
- `--proto` не `tcp|udp`;
- для `show/save` переданы лишние аргументы.

## Основные сценарии использования

### 1) Добавить новое правило проброса

Команда `add-rule`:

1. валидирует аргументы;
2. проверяет, что в `prerouting` ещё нет правила с таким же `proto + SOURCE_PORT`;
3. проверяет, что локальный процесс не слушает этот порт (`ss`);
4. включает runtime + persistent packet forwarding (`sysctl`);
5. создаёт (при необходимости) таблицы/цепочки и добавляет 3 правила в `nftables`.

> Важно: после `add-rule` изменения сразу применены в runtime ruleset, но ещё не сохранены в конфиг для перезагрузки. Для сохранения нужен `save`.

### 2) Удалить конкретное правило

Команда `delete-rule`:

1. валидирует аргументы;
2. ищет точные правила DNAT/FORWARD/MASQUERADE в «своих» таблицах;
3. если хотя бы одного правила нет — удаление прерывается с ошибкой;
4. если все 3 найдены — удаляет их по `handle`.

Поведение безопасное: частичное удаление не выполняется, если комплект правил неполный.

> После удаления, как и после добавления, для персистентности нужно отдельно выполнить `save`.

### 3) Посмотреть текущий ruleset

Команда `show` выводит полный `nft -n -a list ruleset` (числовой формат + handle).

### 4) Сохранить изменения на диск и применить через systemd

Команда `save`:

1. создаёт `/etc/port_forward.nft` (если его нет);
2. перезаписывает его актуальным дампом только таблиц, которыми управляет утилита;
3. добавляет include в `/etc/nftables.conf`, если его ещё нет;
4. проверяет конфиг (`nft -c -f`), проверяет/поднимает `nftables.service` и делает `systemctl reload nftables.service`.

## Примеры

### Проброс TCP 443 на внутренний 8443 (IPv4)

```bash
sudo ./port_forward.sh add-rule --proto tcp 443 10.10.0.5 8443
sudo ./port_forward.sh save
```

### Проброс UDP 443 на IPv6-адрес

```bash
sudo ./port_forward.sh add-rule --proto udp 443 2001:db8::10 443
sudo ./port_forward.sh save
```

### Удаление ранее добавленного правила

```bash
sudo ./port_forward.sh delete-rule --proto tcp 443 10.10.0.5 8443
sudo ./port_forward.sh save
```

### Диагностика

```bash
sudo ./port_forward.sh show
sudo nft -n -a list ruleset | less
sudo sysctl net.ipv4.ip_forward
sudo sysctl net.ipv6.conf.all.forwarding
```

## Какие правила и настройки утилита создаёт или меняет

### `nftables` (runtime)

При `add-rule` утилита работает с таблицами:

- IPv4:
  - `ip pf_ip_nat`
  - `ip pf_ip_filter`
- IPv6:
  - `ip6 pf_ip6_nat`
  - `ip6 pf_ip6_filter`

Создаёт/использует цепочки:

- `prerouting` (nat, hook prerouting, priority dstnat)
- `postrouting` (nat, hook postrouting, priority srcnat)
- `forward` (filter, hook forward, priority filter)

Добавляет правила:

- **DNAT**: `SOURCE_PORT -> DESTINATION_IP:DESTINATION_PORT`
- **FORWARD accept**: разрешение транзита к `DESTINATION_IP:DESTINATION_PORT`
- **MASQUERADE**: маскарадинг для трафика к целевому адресу/порту

При `delete-rule` удаляются те же 3 правила (если все найдены).

### `sysctl`

При `add-rule` включается forwarding:

- для IPv4-назначения: `net.ipv4.ip_forward = 1`
- для IPv6-назначения: `net.ipv6.conf.all.forwarding = 1`

Изменения вносятся:

- в runtime (`sysctl -w ...`), если ещё не включено;
- в persistent-файл `/etc/sysctl.d/99-port-forward.conf` (идемпотентно).

### Файлы конфигурации

При `save` утилита:

- создаёт/перезаписывает `/etc/port_forward.nft` (только управляемые таблицы);
- при необходимости добавляет строку `include "/etc/port_forward.nft"` в `/etc/nftables.conf`;
- перезагружает `nftables.service`, чтобы конфиг применился немедленно.

## Ограничения и замечания

- Нужны системные зависимости: `nft`, `python3`, `ss`, `sysctl`, `systemctl`.
- Нужны привилегии root (иначе изменения в `/etc`, `sysctl` и сервисах не пройдут).
- Проверка конфликта входящего порта выполняется для `prerouting`-цепочек; правило с тем же `proto + source_port` в таком hook будет считаться конфликтом.
- Проверка занятого локального порта намеренно не разделяет TCP/UDP: если порт слушается локально любым из протоколов, `add-rule` завершится ошибкой.
- `save` работает с systemd-сервисом `nftables.service`; на системах без него команда не сможет завершиться успешно.
- Утилита сохраняет только свои таблицы (`pf_*`) и не управляет «чужими» таблицами/правилами.
- `show` выводит весь ruleset сервера, а не только правила `port_forward`.
- Команды `add-rule`/`delete-rule` меняют runtime-состояние сразу; для переживания reboot всегда выполняйте `save`.

## Связанные документы

- Команды проекта: [Команды (`tunnel-ops.sh`)](commands.md)
- Артефакты и файлы: [Артефакты и управляемые файлы](artifacts.md)
- Внутренняя архитектура: [Разработка и архитектура](development.md)
