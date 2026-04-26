#!/usr/bin/env bash
set -euo pipefail

xray_usage() {
  cat <<'USAGE'
Usage:
  ./tunnel-ops.sh xray install
  ./tunnel-ops.sh xray stop
  ./tunnel-ops.sh xray set -s server_name
  ./tunnel-ops.sh xray get -s server_name -u user_name [-i inbound_tag] [--json] [--link] [--qr]
USAGE
}

bootstrap_xray() {
  local bootstrap_root="$1"
  shift

  if [[ $# -lt 1 ]]; then
    xray_usage
    return 1
  fi

  local subcommand="$1"
  shift

  case "${subcommand}" in
    install)
      if [[ $# -gt 0 ]]; then
        echo "ERROR: unexpected arguments for 'xray install': $*" >&2
        return 1
      fi
      xray_install
      ;;
    stop)
      if [[ $# -gt 0 ]]; then
        echo "ERROR: unexpected arguments for 'xray stop': $*" >&2
        return 1
      fi
      xray_stop
      ;;
    set)
      xray_set "${bootstrap_root}" "$@"
      ;;
    get)
      xray_get "${bootstrap_root}" "$@"
      ;;
    *)
      echo "ERROR: unknown xray subcommand '${subcommand}'" >&2
      xray_usage
      return 1
      ;;
  esac
}

xray_set() {
  local bootstrap_root="$1"
  shift

  # Для set поддерживаем только обязательный аргумент: -s server_name.
  if [[ $# -ne 2 ]]; then
    echo "ERROR: xray set expects exactly: -s server_name" >&2
    return 1
  fi
  if [[ "$1" != "-s" && "$1" != "--server-name" ]]; then
    echo "ERROR: xray set expects -s/--server-name as first argument" >&2
    return 1
  fi
  local server_name="$2"
  if [[ -z "${server_name}" ]]; then
    echo "ERROR: xray set requires non-empty server_name" >&2
    return 1
  fi

  # Шаг 1: Python-скрипт генерирует конфиги (права 0644 root:root выставляет сам).
  python3 "${bootstrap_root}/lib/runtime_config_builder.py" set -s "${server_name}" || return 1

  # Шаг 2: перезапускаем и включаем xray.
  bootstrap_service_restart_and_enable "xray"

  # Шаг 3: через python-скрипт проверяем по config.yaml, есть ли caddy в mode.
  if python3 "${bootstrap_root}/lib/runtime_config_builder.py" has-caddy -n "${server_name}" >/dev/null; then
    bootstrap_service_restart_and_enable "caddy"
  else
    bootstrap_service_stop_and_disable "caddy"
  fi
}

xray_get() {
  local bootstrap_root="$1"
  shift

  # Команда только генерирует клиентские артефакты в stdout.
  python3 "${bootstrap_root}/lib/runtime_config_builder.py" get "$@" || return 1
}

xray_stop() {
  echo "[xray stop] Шаг 1/2: останавливаю и отключаю xray..."
  # Используем общий helper из lib/service.sh, чтобы не дублировать логику.
  bootstrap_service_stop_and_disable "xray"

  echo
  echo "[xray stop] Шаг 2/2: останавливаю и отключаю caddy..."
  # Caddy останавливаем вместе с xray, чтобы полностью выключить связку прокси+fallback.
  bootstrap_service_stop_and_disable "caddy"

  echo "[xray stop] Готово: xray и caddy остановлены и отключены."
}

xray_install() {
  # Official installation docs:
  # https://xtls.github.io/en/document/install.html
  # Official script repo (basic usage):
  # https://github.com/XTLS/Xray-install
  local xray_bin_path="/usr/local/bin/xray"
  local install_cmd='bash -c "$(curl -L https://github.com/XTLS/Xray-install/raw/main/install-release.sh)" @ install'

  echo "[xray install] Шаг 1/4: проверяю, установлен ли xray..."
  if command -v xray >/dev/null 2>&1 || [[ -x "${xray_bin_path}" ]]; then
    echo "ERROR: xray уже установлен. Установка прервана." >&2
    return 1
  fi

  echo "[xray install] Шаг 2/4: запускаю официальный скрипт установки XTLS/Xray-install..."
  echo "[xray install] Команда: ${install_cmd}"
  bash -c "$(curl -L https://github.com/XTLS/Xray-install/raw/main/install-release.sh)" @ install

  echo "[xray install] Шаг 3/4: проверяю результат установки..."
  if command -v xray >/dev/null 2>&1 || [[ -x "${xray_bin_path}" ]]; then
    echo "[xray install] OK: xray успешно установлен."
  else
    echo "ERROR: официальный скрипт завершился, но xray не найден в системе." >&2
    return 1
  fi

  # По требованию tunnel-ops после установки Xray сервис должен быть выключен:
  # останавливаем активный процесс и отключаем автозапуск через systemd.
  echo "[xray install] Шаг 4/4: останавливаю xray и отключаю автозапуск..."
  # Используем общий helper из lib/service.sh, чтобы не дублировать логику.
  bootstrap_service_stop_and_disable "xray"

  echo "[xray install] Готово: xray установлен, сервис остановлен и disabled."
  return 0
}
