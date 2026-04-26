#!/usr/bin/env bash
set -euo pipefail

mtproxy_usage() {
  cat <<'USAGE'
Usage:
  ./tunnel-ops.sh mtproxy install
  ./tunnel-ops.sh mtproxy stop
  ./tunnel-ops.sh mtproxy set -s server_name
  ./tunnel-ops.sh mtproxy get -s server_name
USAGE
}

bootstrap_mtproxy() {
  local bootstrap_root="$1"
  shift

  if [[ $# -lt 1 ]]; then
    mtproxy_usage
    return 1
  fi

  local subcommand="$1"
  shift

  case "${subcommand}" in
    install)
      mtproxy_install "$@"
      ;;
    stop)
      mtproxy_stop "$@"
      ;;
    set)
      mtproxy_set "${bootstrap_root}" "$@"
      ;;
    get)
      mtproxy_get "${bootstrap_root}" "$@"
      ;;
    *)
      echo "ERROR: unknown mtproxy subcommand '${subcommand}'" >&2
      mtproxy_usage
      return 1
      ;;
  esac
}

mtproxy_install() {
  if [[ $# -gt 0 ]]; then
    echo "ERROR: unexpected arguments for 'mtproxy install': $*" >&2
    return 1
  fi

  local mtproxy_dir="/opt/MTProxy"
  local mtproxy_repo_url="https://github.com/TelegramMessenger/MTProxy.git"
  local proxy_secret_url="https://core.telegram.org/getProxySecret"
  local proxy_config_url="https://core.telegram.org/getProxyConfig"
  local mtproxy_bin_src="${mtproxy_dir}/objs/bin/mtproto-proxy"
  local mtproxy_bin_dst="${mtproxy_dir}/mtproto-proxy"
  local unit_service="/etc/systemd/system/mtproxy.service"
  local unit_update_service="/etc/systemd/system/mtproxy-update.service"
  local unit_update_timer="/etc/systemd/system/mtproxy-update.timer"
  local mtproxy_user="mtproxy_user"
  local apt_packages=(
    git
    curl
    build-essential
    libssl-dev
    zlib1g-dev
  )

  echo "[mtproxy install] Шаг: устанавливаю зависимости для сборки MTProxy..."
  apt-get update
  apt-get install -y "${apt_packages[@]}"

  echo "[mtproxy install] Шаг: подготавливаю исходники в ${mtproxy_dir}..."
  if [[ -d "${mtproxy_dir}/.git" ]]; then
    echo "[mtproxy install] Репозиторий уже установлен в ${mtproxy_dir}, пропускаю скачивание/переустановку."
  else
    rm -rf "${mtproxy_dir}"
    git clone "${mtproxy_repo_url}" "${mtproxy_dir}"
  fi

  echo "[mtproxy install] Шаг: собираю MTProxy..."
  make -C "${mtproxy_dir}"
  if [[ ! -x "${mtproxy_bin_src}" ]]; then
    echo "ERROR: бинарник MTProxy не найден после сборки: ${mtproxy_bin_src}" >&2
    return 1
  fi
  install -m 0755 "${mtproxy_bin_src}" "${mtproxy_bin_dst}"

  mtproxy_prepare_runtime_artifacts

  echo "[mtproxy install] Шаг: останавливаю и отключаю mtproxy.service..."
  bootstrap_service_stop_and_disable "mtproxy"

  echo "[mtproxy install] Шаг: включаю и запускаю mtproxy-update.service и mtproxy-update.timer..."
  bootstrap_service_restart_and_enable "mtproxy-update.service"
  bootstrap_service_restart_and_enable "mtproxy-update.timer"

  echo "[mtproxy install] Готово: MTProxy установлен, update-сервисы активированы."
}

mtproxy_prepare_runtime_artifacts() {
  local mtproxy_dir="/opt/MTProxy"
  local proxy_secret_url="https://core.telegram.org/getProxySecret"
  local proxy_config_url="https://core.telegram.org/getProxyConfig"
  local unit_service="/etc/systemd/system/mtproxy.service"
  local unit_update_service="/etc/systemd/system/mtproxy-update.service"
  local unit_update_timer="/etc/systemd/system/mtproxy-update.timer"
  local mtproxy_user="mtproxy_user"

  echo "[mtproxy install] Скачиваю служебные файлы Telegram (proxy-secret, proxy-multi.conf)..."
  mtproxy_atomic_download "${proxy_secret_url}" "${mtproxy_dir}/proxy-secret"
  mtproxy_atomic_download "${proxy_config_url}" "${mtproxy_dir}/proxy-multi.conf"
  echo

  echo "[mtproxy install] Создаю systemd unit-файлы..."
  mtproxy_write_systemd_units "${unit_service}" "${unit_update_service}" "${unit_update_timer}"
  systemctl daemon-reload
  echo

  echo "[mtproxy install] Создаю системного пользователя ${mtproxy_user} и настраиваю права..."
  mtproxy_ensure_system_user "${mtproxy_user}"
  mtproxy_fix_runtime_permissions "${mtproxy_dir}" "${mtproxy_user}"
  mtproxy_prepare_env_file "${mtproxy_user}"
  echo

  echo "[mtproxy install] Применяю sysctl-настройку для MTProxy (без неё MTProxy запускается с ошибкой)..."
  printf 'kernel.pid_max=65535\n' > /etc/sysctl.d/99-mtproxy.conf
  sysctl --system
  echo
}

mtproxy_ensure_system_user() {
  local mtproxy_user="$1"

  if id -u "${mtproxy_user}" >/dev/null 2>&1; then
    echo "[mtproxy install] Пользователь ${mtproxy_user} уже существует, пропускаю создание."
    return 0
  fi

  # Создаём отдельного системного пользователя без shell и домашнего каталога.
  adduser \
    --system \
    --group \
    --no-create-home \
    --home /nonexistent \
    --shell /usr/sbin/nologin \
    "${mtproxy_user}"
}

mtproxy_fix_runtime_permissions() {
  local mtproxy_dir="$1"
  local mtproxy_user="$2"
  local mtproxy_group="$2"

  # Привязываем каталог MTProxy к отдельному сервисному пользователю.
  chown -R "${mtproxy_user}:${mtproxy_group}" "${mtproxy_dir}"

  # Бинарник должен запускаться от systemd-сервиса.
  chmod 0755 "${mtproxy_dir}/mtproto-proxy"
  # Конфиги MTProxy оставляем читаемыми для процесса и root.
  chmod 0644 "${mtproxy_dir}/proxy-multi.conf" "${mtproxy_dir}/proxy-secret"

}

mtproxy_prepare_env_file() {
  local mtproxy_user="$1"
  local mtproxy_group="$1"
  local mtproxy_env="/etc/tunnel-ops/mtproxy.env"

  # Создаём пустой env-файл на install и сразу фиксируем владельца/права.
  install -o "${mtproxy_user}" -g "${mtproxy_group}" -m 0644 /dev/null "${mtproxy_env}"
}

mtproxy_install_sing_box() {
  local required_version="1.12.4"
  local current_version=""

  # Явно фиксируем версию, т.к. другие релизы могут некорректно обрабатывать DNS.
  # Отдельно подсвечиваем, что в 1.13.6 есть баг, поэтому пин на 1.12.4 обязателен.
  echo "[mtproxy install] Требуемая версия sing-box: ${required_version}."
  echo "[mtproxy install] Устанавливаем именно ${required_version}, потому что другие версии неправильно обрабатывают DNS; в 1.13.6 есть баг."

  if command -v sing-box >/dev/null 2>&1; then
    # Получаем версию в формате, который пользователь проверяет вручную.
    current_version="$(sing-box version | awk '/^sing-box version / {print $3; exit}')"
    echo "[mtproxy install] Текущая версия sing-box: ${current_version:-не удалось определить}."
  else
    echo "[mtproxy install] sing-box не установлен."
  fi

  if [[ "${current_version}" == "${required_version}" ]]; then
    echo "[mtproxy install] Нужная версия sing-box уже установлена (${required_version}), переустановка не требуется."
  else
    echo "[mtproxy install] Будет выполнена установка/переустановка sing-box до версии ${required_version}..."
    curl -fsSL https://sing-box.app/install.sh | sh -s -- --version "${required_version}"

    current_version="$(sing-box version | awk '/^sing-box version / {print $3; exit}')"
    echo "[mtproxy install] Версия sing-box после установки: ${current_version:-не удалось определить}."
    if [[ "${current_version}" != "${required_version}" ]]; then
      echo "ERROR: после установки ожидалась версия sing-box ${required_version}, но получена '${current_version:-unknown}'." >&2
      return 1
    fi
  fi

  echo "[mtproxy install] Фиксирую пакет sing-box через apt-mark hold..."
  apt-mark hold sing-box

  echo "[mtproxy install] Привожу sing-box.service к состоянию inactive/disabled..."
  bootstrap_service_stop_and_disable "sing-box"
  echo "[mtproxy install] Готово: sing-box версии ${required_version} установлен, пакет зафиксирован (hold), сервис остановлен и disabled."
}

mtproxy_atomic_download() {
  local url="$1"
  local dst="$2"
  local dst_dir tmp_file

  if [[ -z "${url}" || -z "${dst}" ]]; then
    echo "ERROR: mtproxy_atomic_download expects: <url> <dst>" >&2
    return 1
  fi

  dst_dir="$(dirname "${dst}")"
  mkdir -p "${dst_dir}"
  tmp_file="$(mktemp "${dst}.tmp.XXXXXX")"
  # Используем trap, чтобы не оставлять мусорный временный файл при ошибках сети.
  trap 'rm -f "${tmp_file}"' RETURN

  curl -fsSL "${url}" -o "${tmp_file}"
  chmod 0644 "${tmp_file}"
  # Атомарная замена целевого файла через rename(2).
  mv -f "${tmp_file}" "${dst}"
  trap - RETURN
}

mtproxy_write_systemd_units() {
  local unit_service="$1"
  local unit_update_service="$2"
  local unit_update_timer="$3"

  mkdir -p /etc/systemd/system
  mkdir -p /etc/tunnel-ops

  cat >"${unit_service}" <<'EOF'
[Unit]
Description=Telegram MTProxy
After=network-online.target
Wants=network-online.target
ConditionPathExists=/opt/MTProxy/mtproto-proxy
ConditionPathExists=/opt/MTProxy/proxy-secret
ConditionPathExists=/opt/MTProxy/proxy-multi.conf
ConditionPathExists=/etc/tunnel-ops/mtproxy.env

[Service]
Type=simple
User=mtproxy_user
Group=mtproxy_user
EnvironmentFile=-/etc/tunnel-ops/mtproxy.env
ExecStart=/bin/bash -lc '\
  set -euo pipefail; \
  cmd=( \
    /opt/MTProxy/mtproto-proxy \
    -u mtproxy_user \
    -p 8888 \
    -H "$${MTPROXY_INBOUND_PORT}" \
    -S "$${MTPROXY_INBOUND_SECRET}" \
    --aes-pwd /opt/MTProxy/proxy-secret /opt/MTProxy/proxy-multi.conf \
    -M 1 \
  ); \
  if [[ "$${MTPROXY_INBOUND_MODE}" == "fake" ]]; then \
    cmd+=(-D "$${MTPROXY_INBOUND_DOMAIN}"); \
  fi; \
  exec "$${cmd[@]}"'
Restart=always
RestartSec=5s
NoNewPrivileges=true
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE

[Install]
WantedBy=multi-user.target
EOF

  cat >"${unit_update_service}" <<'EOF'
[Unit]
Description=Update Telegram MTProxy proxy-multi.conf
After=network-online.target
Wants=network-online.target
ConditionPathExists=/opt/MTProxy

[Service]
Type=oneshot
User=mtproxy_user
Group=mtproxy_user
ExecStart=/bin/bash -lc '\
  set -euo pipefail; \
  tmp="$$(mktemp /opt/MTProxy/proxy-multi.conf.tmp.XXXXXX)"; \
  trap '\''rm -f "$$tmp"'\'' EXIT; \
  curl -fsSL https://core.telegram.org/getProxyConfig -o "$$tmp"; \
  chmod 0644 "$$tmp"; \
  mv -f "$$tmp" /opt/MTProxy/proxy-multi.conf'
RemainAfterExit=true

[Install]
WantedBy=multi-user.target
EOF

  cat >"${unit_update_timer}" <<'EOF'
[Unit]
Description=Daily MTProxy config updater timer

[Timer]
OnCalendar=daily
Persistent=true
Unit=mtproxy-update.service

[Install]
WantedBy=timers.target
EOF
}

mtproxy_stop() {
  if [[ $# -gt 0 ]]; then
    echo "ERROR: unexpected arguments for 'mtproxy stop': $*" >&2
    return 1
  fi

  echo "[mtproxy stop] Шаг 1/2: останавливаю и отключаю mtproxy.service..."
  # Используем общий helper из lib/service.sh, чтобы проверять disabled/inactive.
  bootstrap_service_stop_and_disable "mtproxy.service"

  echo "[mtproxy stop] Шаг 2/2: останавливаю и отключаю sing-box.service..."
  bootstrap_service_stop_and_disable "sing-box.service"

  echo "[mtproxy stop] Готово: mtproxy.service и sing-box.service остановлены и отключены."
}

mtproxy_set() {
  local bootstrap_root="$1"
  shift

  if [[ $# -ne 2 ]]; then
    echo "ERROR: mtproxy set expects exactly: -s server_name" >&2
    return 1
  fi
  if [[ "$1" != "-s" && "$1" != "--server-name" ]]; then
    echo "ERROR: mtproxy set expects -s/--server-name as first argument" >&2
    return 1
  fi

  local server_name="$2"
  if [[ -z "${server_name}" ]]; then
    echo "ERROR: mtproxy set requires non-empty server_name" >&2
    return 1
  fi

  local config_helper="${bootstrap_root}/lib/runtime_config_builder.py"
  local mtproxy_env="/etc/tunnel-ops/mtproxy.env"

  echo "[mtproxy set] Шаг 1/4: генерирую /etc/tunnel-ops/mtproxy.env и (для chain) конфиг sing-box из config.yaml..."
  python3 "${config_helper}" mtproxy-set -s "${server_name}" || return 1

  if [[ ! -f "${mtproxy_env}" ]]; then
    echo "ERROR: после mtproxy-set не найден env-файл ${mtproxy_env}" >&2
    return 1
  fi
  # shellcheck disable=SC1090
  source "${mtproxy_env}"

  if [[ "${MTPROXY_OUTBOUND_MODE:-}" == "chain" ]]; then
    echo "[mtproxy set] Шаг 2/4: режим chain, перезапускаю и включаю sing-box..."
    bootstrap_service_restart_and_enable "sing-box"
  elif [[ "${MTPROXY_OUTBOUND_MODE:-}" == "direct" ]]; then
    echo "[mtproxy set] Шаг 2/4: режим direct, останавливаю и отключаю sing-box..."
    bootstrap_service_stop_and_disable "sing-box"
  else
    echo "ERROR: неизвестный MTPROXY_OUTBOUND_MODE='${MTPROXY_OUTBOUND_MODE:-}' в ${mtproxy_env}" >&2
    return 1
  fi

  echo "[mtproxy set] Шаг 3/4: перезапускаю и включаю mtproxy.service..."
  bootstrap_service_restart_and_enable "mtproxy"

  echo "[mtproxy set] Шаг 4/4: готово (server_name=${server_name})."

  echo ""
  # echo "Жду 1 секунду для обновления журнала mtproxy..."
  sleep 1
  if [[ "${MTPROXY_INBOUND_MODE:-}" == "fake" ]]; then
    echo ""
    echo "Внимание, убедитесь, что в режиме Fake TLS нет ошибки проверки домена."
    echo "  journalctl -u mtproxy -n 15"
    echo "-------------------------------------------------------"
    journalctl -u mtproxy -n 15 --no-pager --output=short
    echo "-------------------------------------------------------"
  fi
}

mtproxy_get() {
  local bootstrap_root="$1"
  shift

  if [[ $# -ne 2 ]]; then
    echo "ERROR: mtproxy get expects exactly: -s server_name" >&2
    return 1
  fi
  if [[ "$1" != "-s" && "$1" != "--server-name" ]]; then
    echo "ERROR: mtproxy get expects -s/--server-name as first argument" >&2
    return 1
  fi

  local server_name="$2"
  if [[ -z "${server_name}" ]]; then
    echo "ERROR: mtproxy get requires non-empty server_name" >&2
    return 1
  fi

  local config_helper="${bootstrap_root}/lib/runtime_config_builder.py"
  python3 "${config_helper}" mtproxy-get -s "${server_name}" || return 1
}
