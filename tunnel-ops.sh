#!/usr/bin/env bash
set -euo pipefail

BOOTSTRAP_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

source "${BOOTSTRAP_ROOT}/lib/xray.sh"
source "${BOOTSTRAP_ROOT}/lib/caddy.sh"
source "${BOOTSTRAP_ROOT}/lib/service.sh"
source "${BOOTSTRAP_ROOT}/lib/mtproxy.sh"
source "${BOOTSTRAP_ROOT}/lib/init.sh"

usage() {
  cat <<'USAGE'
Usage:
  ./tunnel-ops.sh init
  ./tunnel-ops.sh files
  ./tunnel-ops.sh gen
  ./tunnel-ops.sh xray install
  ./tunnel-ops.sh xray stop
  ./tunnel-ops.sh xray set -s server_name
  ./tunnel-ops.sh xray get -s server_name -u user_name [-i inbound_tag] [--json] [--link] [--qr]
  ./tunnel-ops.sh caddy install
  ./tunnel-ops.sh mtproxy install
  ./tunnel-ops.sh mtproxy stop
  ./tunnel-ops.sh mtproxy set -s server_name
  ./tunnel-ops.sh mtproxy get -s server_name
  ./tunnel-ops.sh status
USAGE
}

bootstrap_gen() {
  if [[ $# -gt 0 ]]; then
    echo "ERROR: unexpected arguments for 'gen': $*" >&2
    return 1
  fi

  if ! command -v xray >/dev/null 2>&1; then
    echo "ERROR: xray не найден в системе. Сначала выполните './tunnel-ops.sh xray install'." >&2
    return 1
  fi
  if ! command -v openssl >/dev/null 2>&1; then
    echo "ERROR: openssl не найден в системе." >&2
    return 1
  fi

  echo "Команда gen генерирует случайные параметры и ничего не меняет."
  echo ""

  # --- Xray ---
  local uuid x25519_output xray_private_key xray_public_key short_id
  uuid="$(cat /proc/sys/kernel/random/uuid)"
  x25519_output="$(xray x25519)"
  xray_private_key="$(
    printf '%s\n' "$x25519_output" |
      sed -nE 's/^[[:space:]]*(Private key|PrivateKey)[[:space:]]*:[[:space:]]*([^[:space:]]+)[[:space:]]*$/\2/p' |
      head -n1
  )"
  xray_public_key="$(
    printf '%s\n' "$x25519_output" |
      sed -nE 's/^[[:space:]]*(Public key|PublicKey|Password \(PublicKey\)|Password)[[:space:]]*:[[:space:]]*([^[:space:]]+)[[:space:]]*$/\2/p' |
      head -n1
  )"
  if [[ -z "${xray_private_key}" || -z "${xray_public_key}" ]]; then
    echo "ERROR: не удалось разобрать вывод 'xray x25519'." >&2
    return 1
  fi
  short_id="$(openssl rand -hex 8)"

  echo "Xray"
  echo "uuid: ${uuid}"
  echo "private_key: ${xray_private_key}"
  echo "public_key: ${xray_public_key}"
  echo "short_id: ${short_id}"
  echo ""

  # --- MTProxy ---
  local secret
  if command -v xxd >/dev/null 2>&1; then
    secret="$(head -c 16 /dev/urandom | xxd -ps)"
  else
    secret="$(head -c 16 /dev/urandom | od -An -tx1 -v | tr -d ' \n')"
  fi

  echo "MTProxy"
  echo "secret: ${secret}"
  echo ""

  # --- WireGuard ---
  local wg_output wg_private_key wg_public_key
  wg_output="$(xray wg)"
  wg_private_key="$(
    printf '%s\n' "$wg_output" |
      sed -nE 's/^PrivateKey:[[:space:]]*([^[:space:]]+)[[:space:]]*$/\1/p' |
      head -n1
  )"
  wg_public_key="$(
    printf '%s\n' "$wg_output" |
      sed -nE 's/^Password \(PublicKey\):[[:space:]]*([^[:space:]]+)[[:space:]]*$/\1/p' |
      head -n1
  )"
  if [[ -z "${wg_private_key}" || -z "${wg_public_key}" ]]; then
    echo "ERROR: не удалось разобрать вывод 'xray wg'." >&2
    return 1
  fi

  echo "WireGuard"
  echo "private_key (server): ${wg_private_key}"
  echo "public_key (server): ${wg_public_key}"
  echo "# Для каждого WG-юзера сгенерируйте отдельную пару ключей повторным вызовом 'xray wg'"
  echo "# и положите её в users.<name>.wg_private_key / wg_public_key."
}

bootstrap_init() {
  bootstrap_init_impl "${BOOTSTRAP_ROOT}" "$@"
}

bootstrap_files() {
  if [[ $# -gt 0 ]]; then
    echo "ERROR: unexpected arguments for 'files': $*" >&2
    return 1
  fi

  local target_home vimrc
  target_home="$(resolve_target_home)"
  vimrc="$(resolve_system_vimrc)"

  # Формируем полный список файлов, которые tunnel-ops создаёт или изменяет
  # в рамках init/xray/caddy/mtproxy сценариев.
  local -a files=(
    "${target_home}/.bashrc"
    "${vimrc}"
    "/etc/tunnel-ops/config.yaml"
    "/etc/tunnel-ops/mtproxy.env"
    "/etc/caddy/Caddyfile"
    "/etc/sing-box/config.json"
    "/etc/sysctl.d/99-mtproxy.conf"
    "/etc/systemd/system/mtproxy.service"
    "/etc/systemd/system/mtproxy-update.service"
    "/etc/systemd/system/mtproxy-update.timer"
    "/etc/apt/sources.list.d/caddy-stable.list"
    "/usr/local/etc/xray/config.json"
    "/usr/share/keyrings/caddy-stable-archive-keyring.gpg"
    "/var/www/example_sh_media/index.html"
    "/var/www/example_sh_media/styles.css"
    "/opt/MTProxy/mtproto-proxy"
    "/opt/MTProxy/proxy-secret"
    "/opt/MTProxy/proxy-multi.conf"
    "${BOOTSTRAP_ROOT}/debug.log"
  )

  printf '%s\n' "${files[@]}" | awk 'NF' | sort -u
}

main() {
  if [[ $# -lt 1 ]]; then
    usage
    exit 1
  fi

  local command="$1"
  shift

  case "${command}" in
    init)
      bootstrap_init "$@"
      ;;
    files)
      bootstrap_files "$@"
      ;;
    gen)
      bootstrap_gen "$@"
      ;;
    xray)
      bootstrap_xray "${BOOTSTRAP_ROOT}" "$@"
      ;;
    caddy)
      bootstrap_caddy "${BOOTSTRAP_ROOT}" "$@"
      ;;
    mtproxy)
      bootstrap_mtproxy "${BOOTSTRAP_ROOT}" "$@"
      ;;
    status)
      bootstrap_status
      ;;
    *)
      echo "ERROR: unknown command '${command}'" >&2
      usage
      exit 1
      ;;
  esac
}

main "$@"
