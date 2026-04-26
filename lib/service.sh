#!/usr/bin/env bash
set -euo pipefail

# Общий модуль для управления systemd-сервисами.
#
# Цель: убрать дублирование из lib/caddy.sh, lib/xray.sh и будущих сервисов,
# чтобы все операции жизненного цикла выполнялись через единый API.
#
# Публичный API (для вызова из других модулей):
#   - bootstrap_service_restart_and_enable <service_name>
#   - bootstrap_service_stop_and_disable <service_name>
#
# Внутренние шаги (пока заглушки):
#   1) Проверка наличия systemctl
#   2) Выполнение действия (restart/stop + enable/disable)
#   3) Проверка итогового состояния через is-active/is-enabled

bootstrap_service_restart_and_enable() {
  local service_name="$1"

  if [[ -z "${service_name}" ]]; then
    echo "ERROR: service_name is required for restart_and_enable." >&2
    return 1
  fi

  # Без systemctl не можем управлять состоянием сервиса и проверить результат.
  if ! command -v systemctl >/dev/null 2>&1; then
    echo "ERROR: systemctl is not available; cannot restart/enable '${service_name}'." >&2
    return 1
  fi

  # Перезапускаем сервис и включаем автозапуск.
  echo "[service:${service_name}] Restarting service..."
  systemctl restart "${service_name}"

  echo "[service:${service_name}] Enabling autostart..."
  systemctl enable "${service_name}"

  # Всегда печатаем фактические статусы для прозрачной диагностики.
  local is_active is_enabled
  is_active="$(systemctl is-active "${service_name}" || true)"
  is_enabled="$(systemctl is-enabled "${service_name}" || true)"
  echo "systemctl is-active ${service_name} => ${is_active}"
  echo "systemctl is-enabled ${service_name} => ${is_enabled}"

  # Для restart+enable считаем успехом только active + enabled.
  if [[ "${is_active}" != "active" ]]; then
    echo "ERROR: service '${service_name}' should be active after restart." >&2
    return 1
  fi

  if [[ "${is_enabled}" != "enabled" ]]; then
    echo "ERROR: service '${service_name}' should be enabled after enable." >&2
    return 1
  fi

  echo "[service:${service_name}] Service is active and enabled."
}

bootstrap_service_stop_and_disable() {
  local service_name="$1"

  if [[ -z "${service_name}" ]]; then
    echo "ERROR: service_name is required for stop_and_disable." >&2
    return 1
  fi

  # Без systemctl не можем управлять состоянием сервиса и проверить результат.
  if ! command -v systemctl >/dev/null 2>&1; then
    echo "ERROR: systemctl is not available; cannot stop/disable '${service_name}'." >&2
    return 1
  fi

  # Останавливаем сервис и выключаем автозапуск.
  echo "[service:${service_name}] Stopping service..."
  systemctl stop "${service_name}"

  echo "[service:${service_name}] Disabling autostart..."
  systemctl disable "${service_name}"

  # Всегда печатаем фактические статусы для прозрачной диагностики.
  local is_active is_enabled
  is_active="$(systemctl is-active "${service_name}" || true)"
  is_enabled="$(systemctl is-enabled "${service_name}" || true)"
  echo "systemctl is-active ${service_name} => ${is_active}"
  echo "systemctl is-enabled ${service_name} => ${is_enabled}"

  # Для stop+disable допускаем inactive и failed.
  # Важно: состояние failed после is-active НЕ считаем ошибкой по требованию.
  if [[ "${is_active}" != "inactive" && "${is_active}" != "failed" ]]; then
    echo "ERROR: service '${service_name}' should be inactive or failed after stop." >&2
    return 1
  fi

  if [[ "${is_enabled}" != "disabled" && "${is_enabled}" != "static" ]]; then
    echo "ERROR: service '${service_name}' should be disabled after disable." >&2
    return 1
  fi

  echo "[service:${service_name}] Service is stopped and disabled."
}

bootstrap_status() {
  local services=(
    "xray"
    "caddy"
    "mtproxy.service"
    "sing-box"
    "mtproxy-update.service"
    "mtproxy-update.timer"
  )

  if ! command -v systemctl >/dev/null 2>&1; then
    echo "ERROR: systemctl is not available; cannot collect services status." >&2
    return 1
  fi

  if ! command -v journalctl >/dev/null 2>&1; then
    echo "ERROR: journalctl is not available; cannot collect service logs." >&2
    return 1
  fi

  printf "%-24s %-12s %-12s\n" "service" "active" "enabled"
  printf "%-24s %-12s %-12s\n" "------------------------" "------------" "------------"

  local service_name is_active is_enabled
  for service_name in "${services[@]}"; do
    is_active="$(systemctl is-active "${service_name}" 2>/dev/null || true)"
    is_enabled="$(systemctl is-enabled "${service_name}" 2>/dev/null || true)"
    printf "%-24s %-12s %-12s\n" "${service_name}" "${is_active}" "${is_enabled}"
  done

  local log_lines
  for service_name in "${services[@]}"; do
    case "${service_name}" in
      mtproxy.service|xray|sing-box) log_lines=10 ;;
      *) log_lines=5 ;;
    esac
    echo
    echo "===== journalctl: ${service_name} (last ${log_lines} lines) ====="
    journalctl -u "${service_name}" -n "${log_lines}" --no-pager || true
  done
}
