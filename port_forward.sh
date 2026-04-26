#!/usr/bin/env bash
set -euo pipefail

SCRIPT_NAME="$(basename "$0")"
SYSCTL_PERSIST_FILE="/etc/sysctl.d/99-port-forward.conf"
PORT_FORWARD_NFT_CONFIG="/etc/port_forward.nft"
NFTABLES_CONF_FILE="/etc/nftables.conf"

print_help() {
  # Печатает справку по доступным командам и их синтаксису.
  cat <<'HELP'
Usage:
  sudo ./port_forward add-rule --proto tcp|udp SOURCE_PORT DESTINATION_IP DESTINATION_PORT
  sudo ./port_forward delete-rule --proto tcp|udp SOURCE_PORT DESTINATION_IP DESTINATION_PORT
  sudo ./port_forward show
  sudo ./port_forward save

Commands:
  add-rule      Добавить набор правил DNAT + FORWARD + MASQUERADE.
  delete-rule   Удалить один конкретный набор правил по точным параметрам.
  show          Показать текущий ruleset nftables (nft -n -a list ruleset).
  save          Сохранить текущие правила nftables.

Options:
  --proto tcp|udp      Протокол правила.
  -h, --help           Показать эту справку.
HELP
}

error() {
  # Единая точка вывода ошибок в stderr.
  echo "Error: $*" >&2
}

is_valid_port() {
  # Проверка TCP/UDP порта: целое число в диапазоне 1..65535.
  local port="$1"
  [[ "$port" =~ ^[0-9]+$ ]] && (( port >= 1 && port <= 65535 ))
}

is_valid_ipv4() {
  # Проверка IPv4 адреса в десятичном формате a.b.c.d, где каждый октет 0..255.
  local ip="$1"
  local IFS='.'
  local -a octets

  [[ "$ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || return 1

  read -r -a octets <<< "$ip"
  (( ${#octets[@]} == 4 )) || return 1

  local octet
  for octet in "${octets[@]}"; do
    [[ "$octet" =~ ^[0-9]+$ ]] || return 1
    (( octet >= 0 && octet <= 255 )) || return 1
  done

  return 0
}

is_valid_ipv6() {
  # Проверка IPv6 адреса (поддерживается сокращенная форма с ::, без IPv4-mapped записи).
  local ip="$1"
  local double_colon_count=0
  local -a parts=()
  local non_empty_count=0
  local part

  [[ "$ip" == *:* ]] || return 1
  [[ "$ip" =~ ^[0-9A-Fa-f:]+$ ]] || return 1
  [[ "$ip" != *:::* ]] || return 1

  double_colon_count="$(awk -F'::' '{print NF-1}' <<< "$ip")"
  (( double_colon_count <= 1 )) || return 1

  IFS=':' read -r -a parts <<< "$ip"

  for part in "${parts[@]}"; do
    if [[ -n "$part" ]]; then
      (( non_empty_count += 1 ))
      [[ "$part" =~ ^[0-9A-Fa-f]{1,4}$ ]] || return 1
    fi
  done

  if (( double_colon_count == 1 )); then
    (( non_empty_count <= 7 )) || return 1
  else
    (( non_empty_count == 8 )) || return 1
  fi

  return 0
}

is_valid_ip() {
  # Проверка IP назначения: допускается как IPv4, так и IPv6.
  local ip="$1"
  is_valid_ipv4 "$ip" || is_valid_ipv6 "$ip"
}

is_valid_proto() {
  # Проверка поддерживаемого протокола.
  local proto="$1"
  [[ "$proto" == "tcp" || "$proto" == "udp" ]]
}

validate_add_or_delete_rule_args() {
  # Валидация аргументов команд add-rule/delete-rule.
  (( $# == 5 )) || {
    error "requires: --proto tcp|udp SOURCE_PORT DESTINATION_IP DESTINATION_PORT"
    return 1
  }

  local flag_proto="$1"
  local proto="$2"
  local source_port="$3"
  local dest_ip="$4"
  local dest_port="$5"

  [[ "$flag_proto" == "--proto" ]] || {
    error "expected '--proto' as first option"
    return 1
  }

  is_valid_proto "$proto" || {
    error "invalid proto '$proto' (allowed: tcp|udp)"
    return 1
  }

  is_valid_port "$source_port" || {
    error "invalid SOURCE_PORT '$source_port'"
    return 1
  }

  is_valid_ip "$dest_ip" || {
    error "invalid DESTINATION_IP '$dest_ip'"
    return 1
  }

  is_valid_port "$dest_port" || {
    error "invalid DESTINATION_PORT '$dest_port'"
    return 1
  }

  return 0
}

validate_show_args() {
  # Валидация команды show: дополнительных аргументов быть не должно.
  (( $# == 0 )) || {
    error "'show' does not accept arguments"
    return 1
  }
}

validate_save_args() {
  # Валидация команды save: дополнительных аргументов быть не должно.
  (( $# == 0 )) || {
    error "'save' does not accept arguments"
    return 1
  }
}

ensure_no_prerouting_source_port_conflict() {
  # Проверяет в nftables (JSON), есть ли в prerouting-цепочках правило
  # с тем же протоколом и "входящим" портом.
  # В терминах prerouting этот порт представлен как dport (порт назначения).
  # При конфликте или ошибке завершает выполнение с ошибкой.
  local proto="$1"
  local source_port="$2"
  local ruleset_json

  command -v nft >/dev/null 2>&1 || {
    error "nft is not available"
    exit 1
  }

  command -v python3 >/dev/null 2>&1 || {
    error "python3 is not available"
    exit 1
  }

  ruleset_json="$(nft -j list ruleset)" || {
    error "failed to read nft ruleset"
    exit 1
  }

  # Парсинг делаем через Python standard library, чтобы не зависеть от jq.
  local rc=0
  RULESET_JSON="$ruleset_json" python3 - "$proto" "$source_port" <<'PY'
import json
import os
import sys

target_proto = sys.argv[1]
target_port = sys.argv[2]

# Весь JSON ruleset передается через переменную окружения, чтобы не смешивать
# stdin скрипта Python и stdin JSON данных.
try:
    data = json.loads(os.environ["RULESET_JSON"])
except json.JSONDecodeError as exc:
    print(f"port_forward: failed to parse `nft -j list ruleset` output: {exc}", file=sys.stderr)
    sys.exit(2)
except KeyError:
    print("port_forward: RULESET_JSON env var not set", file=sys.stderr)
    sys.exit(2)

if not isinstance(data, dict):
    print("port_forward: unexpected nft JSON structure (root must be object)", file=sys.stderr)
    sys.exit(2)

objects = data.get("nftables", [])
if not isinstance(objects, list):
    print("port_forward: unexpected nft JSON structure (.nftables must be array)", file=sys.stderr)
    sys.exit(2)

# Сначала собираем все цепочки, у которых hook == prerouting.
prerouting_chains = set()
for item in objects:
    if not isinstance(item, dict):
        continue
    chain = item.get("chain")
    if isinstance(chain, dict) and chain.get("hook") == "prerouting":
        prerouting_chains.add(
            (chain.get("family"), chain.get("table"), chain.get("name"))
        )

# Затем просматриваем только правила из найденных prerouting-цепочек.
for item in objects:
    if not isinstance(item, dict):
        continue
    rule = item.get("rule")
    if not isinstance(rule, dict):
        continue

    rule_key = (rule.get("family"), rule.get("table"), rule.get("chain"))
    if rule_key not in prerouting_chains:
        continue

    exprs = rule.get("expr", []) if isinstance(rule.get("expr"), list) else []
    rule_proto = None
    # Пробуем определить протокол правила из meta l4proto (если указан).
    for expr in exprs:
        if not isinstance(expr, dict):
            continue
        match = expr.get("match")
        if not isinstance(match, dict):
            continue
        left = match.get("left", {})
        if not isinstance(left, dict):
            continue
        meta = left.get("meta")
        if (
            isinstance(meta, dict)
            and meta.get("key") == "l4proto"
            and match.get("op") == "=="
        ):
            rule_proto = str(match.get("right"))

    # Ищем сравнение по dport (для сервера это входящий порт в prerouting)
    # и сверяем порт+протокол.
    for expr in exprs:
        if not isinstance(expr, dict):
            continue
        match = expr.get("match")
        if not isinstance(match, dict):
            continue

        left = match.get("left", {})
        if not isinstance(left, dict):
            continue
        payload = left.get("payload")
        if not isinstance(payload, dict):
            continue
        if payload.get("field") != "dport":
            continue
        if str(match.get("right")) != target_port:
            continue

        payload_proto = payload.get("protocol")
        # Конфликт: совпал порт и совпал протокол (из payload.protocol
        # или, если его нет, из ранее найденного meta l4proto).
        if payload_proto == target_proto or (
            payload_proto is None and rule_proto == target_proto
        ):
            sys.exit(0)

sys.exit(1)
PY
  || rc=$?

  if (( rc == 0 )); then
    # Не даем добавить дублирующий входящий порт для того же протокола
    # в любом prerouting-hook правиле (в nft это dport).
    error "incoming/source port '$source_port' with proto '$proto' already exists in prerouting chain"
    exit 1
  fi

  if (( rc != 1 )); then
    error "failed to parse nft ruleset"
    exit 1
  fi
}

ensure_no_local_listening_port_conflict() {
  # Проверяет конфликт с локально прослушиваемым портом и завершает выполнение
  # при ошибке/конфликте. Проверка намеренно игнорирует выбранный протокол:
  # конфликтом считается прослушивание порта по TCP или UDP.
  local source_port="$1"
  command -v ss >/dev/null 2>&1 || {
    error "ss is not available"
    exit 1
  }

  # -H: без заголовка, -l: только listening сокеты,
  # -n: не резолвить имена, -t/-u: TCP/UDP.
  if ss -H -lnt "sport = :$source_port" | grep -q . || \
     ss -H -lnu "sport = :$source_port" | grep -q .; then
    error "local port '$source_port' is already in use by a listening local process"
    exit 1
  fi
}

upsert_sysctl_persist_value() {
  # Идемпотентно обновляет (или добавляет) KEY=VALUE в файле sysctl.d.
  # Важно: функция меняет только указанный ключ и не трогает остальные строки.
  local key="$1"
  local value="$2"
  local file_path="$3"
  local tmp_file

  tmp_file="$(mktemp)" || {
    error "failed to create temporary file"
    exit 1
  }
  trap 'rm -f "$tmp_file"' RETURN

  if [[ -f "$file_path" ]]; then
    # Удаляем все строки с этим ключом (с или без пробелов вокруг '='),
    # затем добавляем ровно одну каноничную строку.
    awk -v key="$key" '
      $0 ~ "^[[:space:]]*" key "[[:space:]]*=" { next }
      { print }
    ' "$file_path" > "$tmp_file"
  fi

  echo "$key = $value" >> "$tmp_file"

  if [[ -f "$file_path" ]] && cmp -s "$tmp_file" "$file_path"; then
    echo "Persistent sysctl unchanged: $file_path already contains '$key = $value'."
    return 0
  fi

  install -m 0644 "$tmp_file" "$file_path" || {
    rm -f "$tmp_file"
    error "failed to write persistent sysctl file '$file_path'"
    exit 1
  }
  echo "Updated persistent sysctl: wrote '$key = $value' to $file_path."
}

ensure_packet_forwarding_enabled_for_ip() {
  # Для add-rule включает packet forwarding для IPv4/IPv6 (runtime + persist).
  # Требуемый sysctl выбирается строго по семейству DESTINATION_IP.
  local ip="$1"
  local sysctl_key
  local current_value

  if is_valid_ipv4 "$ip"; then
    sysctl_key="net.ipv4.ip_forward"
  else
    sysctl_key="net.ipv6.conf.all.forwarding"
  fi

  command -v sysctl >/dev/null 2>&1 || {
    error "sysctl is not available"
    exit 1
  }

  current_value="$(sysctl -n "$sysctl_key" 2>/dev/null)" || {
    error "failed to read sysctl '$sysctl_key'"
    exit 1
  }

  # Явно печатаем факт проверки текущего runtime-значения.
  echo "Checked $sysctl_key: current value is '$current_value'."

  if [[ "$current_value" == "1" ]]; then
    echo "Runtime packet forwarding already enabled for '$sysctl_key'."
  else
    # Включаем параметр в рантайме, чтобы правило заработало сразу без reboot.
    sysctl -w "$sysctl_key=1" >/dev/null || {
      error "failed to enable sysctl '$sysctl_key'"
      exit 1
    }
    echo "Enabled runtime packet forwarding: set '$sysctl_key=1'."
  fi

  # Сохраняем значение на диск, чтобы переживало перезагрузку.
  upsert_sysctl_persist_value "$sysctl_key" "1" "$SYSCTL_PERSIST_FILE"
}

ensure_nft_table_exists() {
  # Создает таблицу nftables при отсутствии.
  local family="$1"
  local table="$2"

  if nft list table "$family" "$table" >/dev/null 2>&1; then
    return 0
  fi

  nft add table "$family" "$table" >/dev/null || {
    error "failed to create nft table '$family $table'"
    exit 1
  }
}

ensure_nft_chain_exists() {
  # Создает базовую или обычную цепочку при отсутствии.
  local family="$1"
  local table="$2"
  local chain="$3"
  local chain_spec="${4:-}"

  if nft list chain "$family" "$table" "$chain" >/dev/null 2>&1; then
    return 0
  fi

  if [[ -n "$chain_spec" ]]; then
    nft add chain "$family" "$table" "$chain" "{$chain_spec;}" >/dev/null || {
      error "failed to create nft base chain '$family $table $chain'"
      exit 1
    }
  else
    nft add chain "$family" "$table" "$chain" >/dev/null || {
      error "failed to create nft chain '$family $table $chain'"
      exit 1
    }
  fi
}

ensure_nft_rule_exists() {
  # Добавляет правило в цепочку только если его еще нет.
  local family="$1"
  local table="$2"
  local chain="$3"
  local rule_expr="$4"
  local chain_dump

  # Используем "-n", чтобы в дампе были именно числовые IP/порты,
  # и строковое сравнение с rule_expr было стабильным.
  chain_dump="$(nft -n list chain "$family" "$table" "$chain" 2>/dev/null)" || {
    error "failed to read nft chain '$family $table $chain'"
    exit 1
  }

  if grep -Fq -- "$rule_expr" <<< "$chain_dump"; then
    return 0
  fi

  nft add rule "$family" "$table" "$chain" $rule_expr >/dev/null || {
    error "failed to add nft rule in '$family $table $chain': $rule_expr"
    exit 1
  }
}

find_nft_rule_handle() {
  # Ищет handle правила через JSON-вывод nft.
  #
  # Почему именно JSON:
  # - текстовый вывод nft может отличаться по форматированию/порядку частей;
  # - JSON дает структурированные поля (expr/match/dnat/masquerade/accept),
  #   поэтому проверка делается по сути правила, а не по строковому шаблону.
  #
  # Аргументы:
  #   1) family: ip|ip6
  #   2) table
  #   3) chain
  #   4) rule_kind: dnat|forward|masquerade
  #   5) proto: tcp|udp
  #   6) source_port
  #   7) dest_ip
  #   8) dest_port
  #
  # Возвращает:
  # - stdout: handle найденного правила или пустую строку.
  # - код 0 всегда; "не найдено" не считается ошибкой.
  local family="$1"
  local table="$2"
  local chain="$3"
  local rule_kind="$4"
  local proto="$5"
  local source_port="$6"
  local dest_ip="$7"
  local dest_port="$8"
  local chain_json

  chain_json="$(nft -a -j list chain "$family" "$table" "$chain" 2>/dev/null)" || {
    echo ""
    return 0
  }

  CHAIN_JSON="$chain_json" python3 - "$family" "$table" "$chain" "$rule_kind" "$proto" "$source_port" "$dest_ip" "$dest_port" <<'PY'
import json
import os
import sys

family, table, chain, rule_kind, proto, source_port, dest_ip, dest_port = sys.argv[1:9]
source_port = str(source_port)
dest_port = str(dest_port)

def _str(v):
    return "" if v is None else str(v)

def iter_chain_rules(data):
    # Возвращает только rule-объекты нужной family/table/chain.
    items = data.get("nftables", [])
    if not isinstance(items, list):
        return
    for item in items:
        if not isinstance(item, dict):
            continue
        rule = item.get("rule")
        if not isinstance(rule, dict):
            continue
        if rule.get("family") != family:
            continue
        if rule.get("table") != table:
            continue
        if rule.get("chain") != chain:
            continue
        yield rule

def parse_rule_features(exprs):
    # Извлекаем признаки правила, которые важны для наших 3 кейсов:
    # dport, daddr, l4proto, dnat(addr/port), accept, masquerade.
    feature = {
        "dports": set(),
        "daddrs": set(),
        "protos": set(),
        "has_dnat": False,
        "dnat_addr": None,
        "dnat_port": None,
        "has_accept": False,
        "has_masquerade": False,
    }

    for expr in exprs:
        match = expr.get("match")
        if match:
            left = match.get("left", {})
            right = _str(match.get("right"))
            # meta l4proto == tcp|udp
            meta = left.get("meta")
            if isinstance(meta, dict) and meta.get("key") == "l4proto" and match.get("op") == "==":
                feature["protos"].add(right)
            # payload comparisons (dport / daddr + payload protocol)
            payload = left.get("payload")
            if isinstance(payload, dict) and match.get("op") == "==":
                field = payload.get("field")
                payload_proto = payload.get("protocol")
                if payload_proto in ("tcp", "udp"):
                    feature["protos"].add(payload_proto)
                if field == "dport":
                    feature["dports"].add(right)
                elif field == "daddr":
                    feature["daddrs"].add(right)

        if "dnat" in expr:
            dnat = expr.get("dnat")
            feature["has_dnat"] = True
            # В зависимости от версии nft формат может быть строкой или объектом.
            if isinstance(dnat, str):
                # Пример: "10.0.0.2:8080" или "[2001:db8::1]:8080"
                value = dnat.strip("[]")
                if ":" in value:
                    addr, port = value.rsplit(":", 1)
                    feature["dnat_addr"] = addr.strip("[]")
                    feature["dnat_port"] = _str(port)
                else:
                    feature["dnat_addr"] = value.strip("[]")
            elif isinstance(dnat, dict):
                addr = dnat.get("addr")
                port = dnat.get("port")
                if addr is not None:
                    feature["dnat_addr"] = _str(addr).strip("[]")
                if port is not None:
                    feature["dnat_port"] = _str(port)

        if "masquerade" in expr:
            feature["has_masquerade"] = True

        if "accept" in expr:
            feature["has_accept"] = True

        verdict = expr.get("verdict")
        if isinstance(verdict, str) and verdict == "accept":
            feature["has_accept"] = True
        elif isinstance(verdict, dict) and verdict.get("accept") is not None:
            feature["has_accept"] = True

    return feature

def rule_matches(feature):
    proto_ok = proto in feature["protos"] or not feature["protos"]

    if rule_kind == "dnat":
        return (
            proto_ok
            and source_port in feature["dports"]
            and feature["has_dnat"]
            and _str(feature["dnat_addr"]).strip("[]") == dest_ip.strip("[]")
            and _str(feature["dnat_port"]) == dest_port
        )

    if rule_kind == "forward":
        return (
            proto_ok
            and dest_port in feature["dports"]
            and dest_ip in feature["daddrs"]
            and feature["has_accept"]
        )

    if rule_kind == "masquerade":
        return (
            proto_ok
            and dest_port in feature["dports"]
            and dest_ip in feature["daddrs"]
            and feature["has_masquerade"]
        )

    return False

try:
    data = json.loads(os.environ["CHAIN_JSON"])
except json.JSONDecodeError as exc:
    print(f"port_forward: failed to parse `nft -j list chain` output: {exc}", file=sys.stderr)
    raise SystemExit(2)
except KeyError:
    print("port_forward: CHAIN_JSON env var not set", file=sys.stderr)
    raise SystemExit(2)

if not isinstance(data, dict):
    print("port_forward: unexpected nft JSON structure (root must be object)", file=sys.stderr)
    raise SystemExit(2)

for rule in iter_chain_rules(data):
    exprs = rule.get("expr", []) if isinstance(rule.get("expr"), list) else []
    feature = parse_rule_features(exprs)
    if rule_matches(feature):
        handle = rule.get("handle")
        if handle is not None:
            print(handle)
            raise SystemExit(0)

print("")
PY
  return 0
}

delete_nft_rule_by_handle() {
  # Удаляет правило из цепочки по handle.
  # Функция используется только после предварительной валидации наличия
  # всех целевых правил, поэтому здесь любое падение считаем фатальной ошибкой.
  local family="$1"
  local table="$2"
  local chain="$3"
  local handle="$4"

  nft delete rule "$family" "$table" "$chain" handle "$handle" >/dev/null || {
    error "failed to delete nft rule '$family $table $chain' with handle '$handle'"
    exit 1
  }
}

resolve_nft_forward_params() {
  # Вычисляет семейство, имена таблиц и тексты правил для заданных параметров
  # проброса порта. Результат записывается в глобальные переменные NFT_*.
  # Используется совместно из add_nft_port_forward_rules и handle_delete_rule,
  # чтобы не дублировать логику выбора family/table/rule.
  local proto="$1"
  local source_port="$2"
  local dest_ip="$3"
  local dest_port="$4"

  if is_valid_ipv4 "$dest_ip"; then
    NFT_FAMILY="ip"
    NFT_NAT_TABLE="pf_ip_nat"
    NFT_FILTER_TABLE="pf_ip_filter"
    NFT_DNAT_RULE="$proto dport $source_port dnat to $dest_ip:$dest_port"
    NFT_FORWARD_RULE="$proto dport $dest_port ip daddr $dest_ip accept"
    NFT_MASQUERADE_RULE="ip daddr $dest_ip $proto dport $dest_port masquerade"
  else
    NFT_FAMILY="ip6"
    NFT_NAT_TABLE="pf_ip6_nat"
    NFT_FILTER_TABLE="pf_ip6_filter"
    NFT_DNAT_RULE="$proto dport $source_port dnat to [$dest_ip]:$dest_port"
    NFT_FORWARD_RULE="$proto dport $dest_port ip6 daddr $dest_ip accept"
    NFT_MASQUERADE_RULE="ip6 daddr $dest_ip $proto dport $dest_port masquerade"
  fi
}

add_nft_port_forward_rules() {
  # Добавляет правила DNAT + FORWARD + MASQUERADE для IPv4/IPv6.
  local proto="$1"
  local source_port="$2"
  local dest_ip="$3"
  local dest_port="$4"

  command -v nft >/dev/null 2>&1 || {
    error "nft is not available"
    exit 1
  }

  resolve_nft_forward_params "$proto" "$source_port" "$dest_ip" "$dest_port"
  local family="$NFT_FAMILY"
  local nat_table="$NFT_NAT_TABLE"
  local filter_table="$NFT_FILTER_TABLE"
  local dnat_rule="$NFT_DNAT_RULE"
  local forward_rule="$NFT_FORWARD_RULE"
  local masquerade_rule="$NFT_MASQUERADE_RULE"

  # NAT-цепочки: создаем как base chain с корректными hook/priority.
  ensure_nft_table_exists "$family" "$nat_table"
  ensure_nft_chain_exists "$family" "$nat_table" "prerouting" "type nat hook prerouting priority dstnat"
  ensure_nft_chain_exists "$family" "$nat_table" "postrouting" "type nat hook postrouting priority srcnat"
  ensure_nft_rule_exists "$family" "$nat_table" "prerouting" "$dnat_rule"
  ensure_nft_rule_exists "$family" "$nat_table" "postrouting" "$masquerade_rule"

  # Filter/forward: разрешаем форвардинг до адреса/порта назначения.
  ensure_nft_table_exists "$family" "$filter_table"
  ensure_nft_chain_exists "$family" "$filter_table" "forward" "type filter hook forward priority filter"
  ensure_nft_rule_exists "$family" "$filter_table" "forward" "$forward_rule"

  echo "Added nft rules for $proto/$source_port -> $dest_ip:$dest_port ($family)."
}

handle_add_rule() {
  # Основной блок add-rule: валидация, проверки конфликтов и добавление правил.
  validate_add_or_delete_rule_args "$@" || {
    print_help
    exit 1
  }

  local proto="$2"
  local source_port="$3"
  local dest_ip="$4"
  local dest_port="$5"

  # Сначала валидируем/проверяем конфликты, потом трогаем системные настройки.
  ensure_no_prerouting_source_port_conflict "$proto" "$source_port"
  ensure_no_local_listening_port_conflict "$source_port"
  ensure_packet_forwarding_enabled_for_ip "$dest_ip"
  add_nft_port_forward_rules "$proto" "$source_port" "$dest_ip" "$dest_port"
}

handle_delete_rule() {
  # Основной блок delete-rule:
  # 1) валидируем входные параметры;
  # 2) рассчитываем три целевых правила (DNAT/FORWARD/MASQUERADE);
  # 3) проверяем наличие всех трех правил именно в наших таблицах;
  # 4) если хотя бы одного нет — сообщаем, какого именно, и выходим с ошибкой;
  # 5) если все три есть — удаляем их (без сохранения в конфиг) и подсказываем
  #    пользователю вызвать команду save отдельно.
  validate_add_or_delete_rule_args "$@" || {
    print_help
    exit 1
  }

  local proto="$2"
  local source_port="$3"
  local dest_ip="$4"
  local dest_port="$5"

  resolve_nft_forward_params "$proto" "$source_port" "$dest_ip" "$dest_port"
  local family="$NFT_FAMILY"
  local nat_table="$NFT_NAT_TABLE"
  local filter_table="$NFT_FILTER_TABLE"
  local dnat_rule="$NFT_DNAT_RULE"
  local forward_rule="$NFT_FORWARD_RULE"
  local masquerade_rule="$NFT_MASQUERADE_RULE"

  local dnat_handle
  local forward_handle
  local masquerade_handle
  local missing=0

  echo "delete-rule: validating target rules for $proto/$source_port -> $dest_ip:$dest_port"

  echo "delete-rule: checking DNAT rule in '$family $nat_table prerouting'"
  dnat_handle="$(find_nft_rule_handle "$family" "$nat_table" "prerouting" "dnat" "$proto" "$source_port" "$dest_ip" "$dest_port")"
  if [[ -z "$dnat_handle" ]]; then
    echo "Missing rule: $family $nat_table prerouting :: $dnat_rule"
    missing=1
  else
    echo "Found DNAT rule handle: $dnat_handle"
  fi

  echo "delete-rule: checking FORWARD rule in '$family $filter_table forward'"
  forward_handle="$(find_nft_rule_handle "$family" "$filter_table" "forward" "forward" "$proto" "$source_port" "$dest_ip" "$dest_port")"
  if [[ -z "$forward_handle" ]]; then
    echo "Missing rule: $family $filter_table forward :: $forward_rule"
    missing=1
  else
    echo "Found FORWARD rule handle: $forward_handle"
  fi

  echo "delete-rule: checking MASQUERADE rule in '$family $nat_table postrouting'"
  masquerade_handle="$(find_nft_rule_handle "$family" "$nat_table" "postrouting" "masquerade" "$proto" "$source_port" "$dest_ip" "$dest_port")"
  if [[ -z "$masquerade_handle" ]]; then
    echo "Missing rule: $family $nat_table postrouting :: $masquerade_rule"
    missing=1
  else
    echo "Found MASQUERADE rule handle: $masquerade_handle"
  fi

  if (( missing != 0 )); then
    error "delete-rule aborted: at least one required rule is missing"
    exit 1
  fi

  # До этого места доходим только если найдены все три правила.
  echo "delete-rule: all 3 rules found, deleting..."
  echo "delete-rule: deleting DNAT handle $dnat_handle"
  delete_nft_rule_by_handle "$family" "$nat_table" "prerouting" "$dnat_handle"
  echo "delete-rule: deleting FORWARD handle $forward_handle"
  delete_nft_rule_by_handle "$family" "$filter_table" "forward" "$forward_handle"
  echo "delete-rule: deleting MASQUERADE handle $masquerade_handle"
  delete_nft_rule_by_handle "$family" "$nat_table" "postrouting" "$masquerade_handle"

  echo "delete-rule: rules deleted from runtime nftables."
  echo "delete-rule: changes are NOT saved to config."
  echo "delete-rule: run 'sudo ./port_forward save' to persist changes."
}

handle_show() {
  # Основной блок show: валидация отсутствия аргументов.
  validate_show_args "$@" || {
    print_help
    exit 1
  }

  show
}

handle_save() {
  # Основной блок save: валидация отсутствия аргументов.
  validate_save_args "$@" || {
    print_help
    exit 1
  }

  # 1) Гарантируем, что include-файл существует.
  ensure_port_forward_config_file_exists
  # 2) Перезаписываем include-файл актуальным декларативным дампом
  # только наших таблиц port_forward.
  save_port_forward_rules_to_config
  # 3) Подключаем include в /etc/nftables.conf (если еще не подключен).
  ensure_nftables_conf_includes_port_forward_config
  # 4) Применяем конфиг сразу, без ожидания перезагрузки сервера.
  restart_nftables
}

ensure_port_forward_config_file_exists() {
  # Проверяет наличие /etc/port_forward.nft и создает файл с комментариями,
  # если он отсутствует.
  local config_path="$PORT_FORWARD_NFT_CONFIG"

  if [[ -f "$config_path" ]]; then
    echo "Config already exists: $config_path"
  else
    cat > "$config_path" <<'EOF'
# port_forward nft include file
# Этот файл используется командой "port_forward save".
# В него будет сохраняться конфигурация правил nftables.
EOF

    echo "Config was created: $config_path"
  fi

}

save_port_forward_rules_to_config() {
  # Сохраняет в /etc/port_forward.nft только наши таблицы port-forwarding
  # в декларативном формате nftables-конфига.
  local config_path="$PORT_FORWARD_NFT_CONFIG"
  local tmp_file
  local found_tables=0
  local family
  local table
  local entry

  command -v nft >/dev/null 2>&1 || {
    error "nft is not available"
    exit 1
  }

  tmp_file="$(mktemp)" || {
    error "failed to create temporary file"
    exit 1
  }
  # Гарантированный cleanup tmp_file при любой ошибке/выходе функции.
  # shellcheck disable=SC2064
  trap "rm -f '$tmp_file'" RETURN

  # Формируем файл "с нуля": это снапшот текущего состояния правил,
  # а не накопление исторических строк.
  {
    echo "# port_forward nft include file"
    echo "# This file is managed by: port_forward save"
    echo "# Contains only port_forward-managed tables."
    echo
  } > "$tmp_file"

  for entry in \
    "ip pf_ip_nat" \
    "ip pf_ip_filter" \
    "ip6 pf_ip6_nat" \
    "ip6 pf_ip6_filter"
  do
    read -r family table <<< "$entry"

    # Пишем в конфиг только реально существующие таблицы, чтобы
    # итоговый include всегда парсился nft без ошибок.
    if nft list table "$family" "$table" >/dev/null 2>&1; then
      found_tables=1
      # -s (stateless) дает декларативный формат, пригодный для include.
      nft -s list table "$family" "$table" >> "$tmp_file" || {
        rm -f "$tmp_file"
        error "failed to dump nft table '$family $table'"
        exit 1
      }
      echo >> "$tmp_file"
    fi
  done

  if (( found_tables == 0 )); then
    # Явная отметка в файле помогает понять, что save прошел успешно,
    # но управляемых таблиц пока нет.
    echo "# No port_forward tables found in current nft ruleset." >> "$tmp_file"
  fi

  # Атомарно заменяем целевой файл подготовленным временным,
  # чтобы избежать частично записанного конфига.
  install -m 0644 "$tmp_file" "$config_path" || {
    rm -f "$tmp_file"
    error "failed to write config '$config_path'"
    exit 1
  }
  rm -f "$tmp_file"

  echo "Saved port_forward tables to $config_path"
}

ensure_nftables_conf_includes_port_forward_config() {
  # Добавляет include в каноничном виде:
  # include "/etc/port_forward.nft"
  # Проверка существующего include нечувствительна к одинарным/двойным кавычкам
  # и количеству пробелов вокруг ключевого слова.
  local nftables_conf="$NFTABLES_CONF_FILE"
  local config_path="$PORT_FORWARD_NFT_CONFIG"
  local include_line="include \"$config_path\""

  [[ -f "$nftables_conf" ]] || {
    error "nftables config '$nftables_conf' does not exist"
    exit 1
  }

  # Сравнение нечувствительно к одинарным/двойным кавычкам и пробелам:
  # `include "/etc/port_forward.nft"`, `include '/etc/port_forward.nft'` и
  # `include  "/etc/port_forward.nft"  ` считаются одной и той же include-строкой.
  if awk -v config_path="$config_path" '
    {
      line = $0
      sub(/^[[:space:]]+/, "", line)
      sub(/[[:space:]]+$/, "", line)
      pattern = "^include[[:space:]]+[\"\x27]" config_path "[\"\x27]$"
      if (line ~ pattern) found = 1
    }
    END { exit(found ? 0 : 1) }
  ' "$nftables_conf"; then
    echo "Config include already exists in $nftables_conf: $config_path"
    return 0
  fi

  printf '\n# port_forward managed include\n%s\n' "$include_line" >> "$nftables_conf" || {
    error "failed to append include to '$nftables_conf'"
    exit 1
  }

  echo "Added include to $nftables_conf: $include_line"
}

restart_nftables() {
  # Применяет конфиг nftables через systemd по безопасной последовательности:
  # 1) валидирует конфиг через `nft -c -f`, чтобы не применять битые правила;
  # 2) проверяет, что сервис nftables.service включен (enabled);
  # 3) проверяет, что сервис nftables.service активен (active);
  # 4) выполняет reload nftables.service.
  local nftables_conf="$NFTABLES_CONF_FILE"
  local nftables_unit="nftables.service"

  # Явно проверяем зависимости до выполнения шагов 1-4, чтобы получить
  # понятную ошибку вместо "command not found" из-за `set -e`.
  command -v nft >/dev/null 2>&1 || {
    error "nft is not available"
    exit 1
  }
  command -v systemctl >/dev/null 2>&1 || {
    error "systemctl is not available"
    exit 1
  }
  systemctl list-unit-files "$nftables_unit" >/dev/null 2>&1 || {
    error "$nftables_unit is not installed"
    exit 1
  }

  echo "[1/4] Validate nftables config: nft -c -f $nftables_conf"
  nft -c -f "$nftables_conf" >/dev/null || {
    error "nftables config validation failed: '$nftables_conf'"
    exit 1
  }
  echo "nftables config is valid: $nftables_conf"

  echo "[2/4] Check $nftables_unit is enabled"
  # Если unit не включен, не прерываем работу: пытаемся включить его автоматически.
  if systemctl is-enabled "$nftables_unit" >/dev/null 2>&1; then
    echo "$nftables_unit is enabled"
  else
    echo "Warning: $nftables_unit is not enabled, trying to enable it" >&2
    systemctl enable "$nftables_unit" >/dev/null 2>&1 || {
      error "failed to enable $nftables_unit"
      exit 1
    }
    echo "$nftables_unit has been enabled"
  fi

  echo "[3/4] Check $nftables_unit is active"
  # Если unit не активен, не прерываем работу: пытаемся запустить его автоматически.
  if systemctl is-active "$nftables_unit" >/dev/null 2>&1; then
    echo "$nftables_unit is active"
  else
    echo "Warning: $nftables_unit is not active, trying to start it" >&2
    systemctl start "$nftables_unit" || {
      error "failed to start $nftables_unit"
      exit 1
    }
    echo "$nftables_unit has been started"
  fi

  echo "[4/4] Reload $nftables_unit"
  systemctl reload "$nftables_unit" || {
    error "failed to reload $nftables_unit"
    exit 1
  }
  echo "Reloaded $nftables_unit"
}

show() {
  # Показывает полный ruleset nftables.
  command -v nft >/dev/null 2>&1 || {
    error "nft is not available"
    exit 1
  }

  nft -n -a list ruleset
}

main() {
  # Точка входа: диспетчеризация по подкомандам.
  local command="${1:-}"

  case "$command" in
    add-rule)
      shift
      handle_add_rule "$@"
      ;;
    delete-rule)
      shift
      handle_delete_rule "$@"
      ;;
    show)
      shift
      handle_show "$@"
      ;;
    save)
      shift
      handle_save "$@"
      ;;
    -h|--help|help)
      print_help
      ;;
    "")
      print_help
      exit 1
      ;;
    *)
      error "unknown command '$command'"
      print_help
      exit 1
      ;;
  esac
}

main "$@"
