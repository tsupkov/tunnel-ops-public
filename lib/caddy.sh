#!/usr/bin/env bash
set -euo pipefail

caddy_usage() {
  cat <<'USAGE'
Usage:
  ./tunnel-ops.sh caddy install
USAGE
}

bootstrap_caddy() {
  local bootstrap_root="$1"
  shift

  if [[ $# -lt 1 ]]; then
    caddy_usage
    return 1
  fi

  local subcommand="$1"
  shift

  case "${subcommand}" in
    install)
      caddy_install "${bootstrap_root}" "$@"
      ;;
    *)
      echo "ERROR: unknown caddy subcommand '${subcommand}'" >&2
      caddy_usage
      return 1
      ;;
  esac
}

caddy_install() {
  local bootstrap_root="$1"
  shift

  if [[ $# -gt 0 ]]; then
    echo "ERROR: unexpected arguments for 'caddy install': $*" >&2
    return 1
  fi

  if command -v caddy >/dev/null 2>&1 || [[ -x /usr/bin/caddy ]]; then
    echo "ERROR: caddy is already installed." >&2
    return 1
  fi

  if ! command -v apt >/dev/null 2>&1; then
    echo "ERROR: './tunnel-ops.sh caddy install' currently supports only apt-based systems (Debian/Ubuntu)." >&2
    return 1
  fi

  echo "[caddy install] Step 1/8: installing apt dependencies..."
  apt install -y debian-keyring debian-archive-keyring apt-transport-https curl

  echo "[caddy install] Step 2/8: importing official Caddy repository key..."
  # Официальный ключ подписи репозитория Caddy:
  # https://caddyserver.com/docs/install#debian-ubuntu-raspbian
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' \
    | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg

  echo "[caddy install] Step 3/8: adding official Caddy apt repository..."
  # Официальный apt-репозиторий Caddy:
  # https://caddyserver.com/docs/install#debian-ubuntu-raspbian
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
    | tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null

  echo "[caddy install] Step 4/8: setting read permissions..."
  chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  chmod o+r /etc/apt/sources.list.d/caddy-stable.list

  echo "[caddy install] Step 5/8: apt update..."
  apt update

  echo "[caddy install] Step 6/8: installing Caddy..."
  apt install -y caddy

  echo "[caddy install] Step 7/8: copying fallback sites to /var/www/..."
  caddy_copy_fallback_sites "${bootstrap_root}"

  echo "[caddy install] Step 8/8: stopping and disabling caddy service..."
  # Используем общий helper из lib/service.sh, чтобы не дублировать логику.
  bootstrap_service_stop_and_disable "caddy"

  echo "caddy install: completed successfully."
}

caddy_copy_fallback_sites() {
  local bootstrap_root="$1"
  local sites_root="${bootstrap_root}/sites"

  # Проверяем, что в репозитории есть директория sites/ с поддиректориями сайтов.
  if [[ ! -d "${sites_root}" ]]; then
    echo "ERROR: sites root directory does not exist: ${sites_root}" >&2
    return 1
  fi

  # Включаем nullglob, чтобы пустой glob давал пустой список, а не литерал.
  shopt -s nullglob
  local site_dirs=("${sites_root}"/*/)
  shopt -u nullglob

  if [[ ${#site_dirs[@]} -eq 0 ]]; then
    echo "ERROR: no site subdirectories found in: ${sites_root}" >&2
    return 1
  fi

  # Копируем каждую поддиректорию sites/<name>/ в /var/www/<name>/.
  local copied=0
  local site_dir site_name destination_dir
  for site_dir in "${site_dirs[@]}"; do
    site_name="$(basename "${site_dir}")"
    destination_dir="/var/www/${site_name}"
    mkdir -p "${destination_dir}"
    cp -a "${site_dir}." "${destination_dir}/"
    copied=$((copied + 1))
  done

  echo "[caddy install] copied ${copied} fallback site(s) to /var/www/"
}
