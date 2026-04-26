#!/usr/bin/env bash
set -euo pipefail

# Определяем пользователя, под которым изначально залогинились.
# Если скрипт вызван через sudo, используем домашнюю директорию SUDO_USER,
# иначе работаем с текущим HOME.
resolve_target_home() {
  if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
    local sudo_home
    sudo_home="$(getent passwd "${SUDO_USER}" | cut -d: -f6 || true)"
    if [[ -n "${sudo_home}" ]]; then
      echo "${sudo_home}"
      return
    fi
  fi

  echo "${HOME}"
}

resolve_target_user() {
  if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
    echo "${SUDO_USER}"
    return
  fi

  id -un
}

TARGET_HOME="$(resolve_target_home)"
TARGET_USER="$(resolve_target_user)"

run_as_target_user() {
  if [[ "${EUID}" -eq 0 && "${TARGET_USER}" != "root" ]]; then
    sudo -u "${TARGET_USER}" -- "$@"
  else
    "$@"
  fi
}

# Определяем системный vimrc в /etc.
# В разных дистрибутивах путь может отличаться.
resolve_system_vimrc() {
  if [[ -f "/etc/vim/vimrc" ]]; then
    echo "/etc/vim/vimrc"
  elif [[ -f "/etc/vimrc" ]]; then
    echo "/etc/vimrc"
  else
    # Дефолтный путь (Debian/Ubuntu-совместимые системы).
    echo "/etc/vim/vimrc"
  fi
}

# Файлы конфигурации.
BASHRC="${TARGET_HOME}/.bashrc"
VIMRC="$(resolve_system_vimrc)"

# Включаем цветной prompt для bash.
# Логика:
# 1) если force_color_prompt=yes уже есть — ничего не меняем;
# 2) если есть активная строка force_color_prompt=... с другим значением — заменяем на yes;
# 3) если строка закомментирована (# force_color_prompt=...) — раскомментируем и ставим yes;
# 4) если строки нет — добавим в конец файла.
ensure_color_bash() {
  # Создаем ~/.bashrc, если файл отсутствует.
  if [[ ! -f "${BASHRC}" ]]; then
    run_as_target_user touch "${BASHRC}"
  fi

  # Если файл был создан/перезаписан от root ранее, возвращаем владельца целевому пользователю.
  if [[ "${EUID}" -eq 0 && "${TARGET_USER}" != "root" ]]; then
    chown "${TARGET_USER}:$(id -gn "${TARGET_USER}")" "${BASHRC}"
  fi

  if run_as_target_user grep -q '^force_color_prompt=yes$' "${BASHRC}"; then
    echo "force_color_prompt уже включен в ${BASHRC}"
  elif run_as_target_user grep -q '^force_color_prompt=' "${BASHRC}"; then
    run_as_target_user sed -i -E 's/^force_color_prompt=.*/force_color_prompt=yes/' "${BASHRC}"
    echo "Обновлен force_color_prompt до yes в ${BASHRC}"
  elif run_as_target_user grep -q '^#[[:space:]]*force_color_prompt=' "${BASHRC}"; then
    run_as_target_user sed -i -E 's/^#[[:space:]]*force_color_prompt=.*/force_color_prompt=yes/' "${BASHRC}"
    echo "Раскомментирован force_color_prompt и установлен yes в ${BASHRC}"
  else
    printf '\nforce_color_prompt=yes\n' | run_as_target_user tee -a "${BASHRC}" >/dev/null
    echo "Добавлен force_color_prompt в ${BASHRC}"
  fi
}

# Включаем подсветку синтаксиса в системном vimrc (/etc/...).
ensure_color_vi() {
  # Создаем vimrc, если файл отсутствует.
  if [[ ! -f "${VIMRC}" ]]; then
    mkdir -p "$(dirname "${VIMRC}")"
    touch "${VIMRC}"
  fi

  # Комментируем активные строки colorscheme только вне нашего блока desert fix.
  sed -i -E '/^" --- desert console fix start ---$/,/^" --- desert console fix end ---$/! s/^([[:space:]]*)colorscheme([[:space:]]+)/\1" colorscheme\2/' "${VIMRC}"

  # Добавляем кастомную схему desert и фиксы для консоли (один раз).
  if grep -q '^" --- desert console fix start ---$' "${VIMRC}"; then
    echo "Блок desert console fix уже есть в ${VIMRC}"
  else
    cat <<'EOF' >> "${VIMRC}"

" --- desert console fix start ---
colorscheme desert

augroup DesertConsoleFix
  autocmd!
  autocmd ColorScheme desert call s:desert_console_fix()
augroup END

function! s:desert_console_fix() abort
  if &t_Co >= 256
    " 256 цветов: убираем синеватые акценты
    highlight Comment    ctermfg=LightGray ctermbg=NONE cterm=NONE
    highlight Directory  ctermfg=LightGreen ctermbg=NONE cterm=NONE
    highlight NonText    ctermfg=DarkGray  ctermbg=NONE cterm=NONE
    highlight SpellCap   ctermfg=Yellow    ctermbg=NONE cterm=underline
    highlight DiffChange ctermfg=White     ctermbg=DarkCyan cterm=NONE
    highlight VisualNOS  ctermfg=NONE      ctermbg=DarkGray cterm=NONE
  else
    " 8/16 цветов: убираем blue/darkblue полностью
    highlight Directory  ctermfg=LightGreen ctermbg=NONE     cterm=bold
    highlight Folded     ctermfg=Yellow     ctermbg=DarkGray cterm=NONE
    highlight NonText    ctermfg=DarkGray   ctermbg=NONE     cterm=NONE
    highlight SpellCap   ctermfg=Yellow     ctermbg=NONE     cterm=underline
    highlight Underlined ctermfg=Yellow     ctermbg=NONE     cterm=underline
    highlight DiffChange ctermfg=White      ctermbg=DarkCyan cterm=NONE
  endif
endfunction

call s:desert_console_fix()
" --- desert console fix end ---
EOF
    echo "Добавлен блок desert console fix в ${VIMRC}"
  fi
}

bootstrap_init_impl() {
  local bootstrap_root="$1"
  shift

  if [[ $# -gt 0 ]]; then
    echo "ERROR: unexpected arguments for 'init': $*" >&2
    return 1
  fi

  # Директория/файл для хранения YAML-конфига tunnel-ops в /etc.
  local bootstrap_etc_dir="/etc/tunnel-ops"
  local bootstrap_config_src="${bootstrap_root}/config_example.yaml"
  local bootstrap_config_dst="${bootstrap_etc_dir}/config.yaml"

  # Шаг 1: обновляем индекс пакетов apt.
  echo "[tunnel-ops init] Шаг 1/14: запускаю apt update..."
  apt update
  echo "[tunnel-ops init] Текущее состояние: apt update завершен."
  echo

  # Шаг 2: обновляем установленные пакеты.
  echo "[tunnel-ops init] Шаг 2/14: запускаю apt upgrade..."
  apt upgrade -y
  echo "[tunnel-ops init] Текущее состояние: apt upgrade завершен."
  echo

  # Шаг 3: в начале init устанавливаем необходимые системные пакеты.
  echo "[tunnel-ops init] Шаг 3/14: устанавливаю пакеты python3-yaml и qrencode..."
  apt install -y python3-yaml qrencode
  echo "[tunnel-ops init] Текущее состояние: python3-yaml и qrencode установлены."
  echo

  # Шаг 4: проверяем, существует ли директория tunnel-ops в /etc.
  echo "[tunnel-ops init] Шаг 4/14: проверяю директорию ${bootstrap_etc_dir}..."
  if [[ -d "${bootstrap_etc_dir}" ]]; then
    echo "[tunnel-ops init] Текущее состояние: директория уже существует."
  else
    mkdir -p "${bootstrap_etc_dir}"
    echo "[tunnel-ops init] Текущее состояние: директория создана."
  fi
  echo

  # Шаг 5: копируем репозиторный config_example.yaml в /etc/tunnel-ops/config.yaml.
  echo "[tunnel-ops init] Шаг 5/14: копирую репозиторный config_example.yaml в ${bootstrap_config_dst}..."
  if [[ ! -f "${bootstrap_config_src}" ]]; then
    echo "ERROR: исходный YAML-конфиг не найден: ${bootstrap_config_src}" >&2
    return 1
  fi

  cp "${bootstrap_config_src}" "${bootstrap_config_dst}"
  chown root:root "${bootstrap_config_dst}"
  chmod 644 "${bootstrap_config_dst}"
  echo "[tunnel-ops init] Текущее состояние: config.yaml скопирован, владелец root:root, права 644."
  echo

  # Шаг 6: настраиваем цветной prompt в ~/.bashrc целевого пользователя.
  echo "[tunnel-ops init] Шаг 6/14: настраиваю цветной bash..."
  ensure_color_bash
  echo "[tunnel-ops init] Текущее состояние: цветной bash настроен."
  echo

  # Шаг 7: настраиваем colorscheme/fix-блок в системном vimrc.
  echo "[tunnel-ops init] Шаг 7/14: настраиваю цветной vi..."
  ensure_color_vi
  echo "[tunnel-ops init] Текущее состояние: цветной vi настроен."
  echo

  # Шаг 8: выполняем установку Xray тем же код-путем, что и команда
  # `./tunnel-ops.sh xray install`, чтобы поведение init было идентичным отдельному запуску.
  echo "[tunnel-ops init] Шаг 8/14: запускаю установку xray (эквивалент ./tunnel-ops.sh xray install)..."
  # Делаем init идемпотентным: если xray уже установлен, не падаем, а пропускаем шаг.
  if command -v xray >/dev/null 2>&1 || [[ -x /usr/local/bin/xray ]]; then
    echo "[tunnel-ops init] Текущее состояние: xray уже установлен, шаг установки пропущен."
  else
    bootstrap_xray "${bootstrap_root}" install
    echo "[tunnel-ops init] Текущее состояние: xray установлен через ./tunnel-ops.sh xray install."
  fi
  echo

  # Шаг 9: выполняем установку Caddy тем же код-путем, что и команда
  # `./tunnel-ops.sh caddy install`, чтобы не дублировать логику и проверки.
  echo "[tunnel-ops init] Шаг 9/14: запускаю установку caddy (эквивалент ./tunnel-ops.sh caddy install)..."
  # Делаем init идемпотентным: если caddy уже установлен, не падаем, а пропускаем шаг.
  if command -v caddy >/dev/null 2>&1 || [[ -x /usr/bin/caddy ]]; then
    echo "[tunnel-ops init] Текущее состояние: caddy уже установлен, шаг установки пропущен."
  else
    bootstrap_caddy "${bootstrap_root}" install
    echo "[tunnel-ops init] Текущее состояние: caddy установлен через ./tunnel-ops.sh caddy install."
  fi
  echo

  # Шаг 10: выполняем установку sing-box перед установкой MTProxy.
  # Выносим установку из `./tunnel-ops.sh mtproxy install`, чтобы команда mtproxy install
  # не управляла зависимостью sing-box.
  echo "[tunnel-ops init] Шаг 10/14: проверяю и при необходимости устанавливаю sing-box..."
  mtproxy_install_sing_box
  echo "[tunnel-ops init] Текущее состояние: sing-box приведён к требуемой версии."
  echo

  # Шаг 11: выполняем установку MTProxy тем же код-путем, что и команда
  # `./tunnel-ops.sh mtproxy install`, чтобы не дублировать логику и проверки.
  echo "[tunnel-ops init] Шаг 11/14: запускаю установку mtproxy (эквивалент ./tunnel-ops.sh mtproxy install)..."
  # Делаем init идемпотентным: если mtproxy уже установлен, не падаем, а пропускаем шаг.
  if [[ -x /opt/MTProxy/mtproto-proxy ]]; then
    echo "[tunnel-ops init] Текущее состояние: mtproxy уже установлен, шаг установки пропущен."
  else
    bootstrap_mtproxy "${bootstrap_root}" install
    echo "[tunnel-ops init] Текущее состояние: mtproxy установлен через ./tunnel-ops.sh mtproxy install."
  fi
  echo

  # Шаг 12: отдельным шагом приводим runtime-артефакты MTProxy в актуальное состояние.
  echo "[tunnel-ops init] Шаг 12/14: подготавливаю служебные файлы и runtime-настройки MTProxy..."
  mtproxy_prepare_runtime_artifacts
  echo "[tunnel-ops init] Текущее состояние: служебные файлы, unit-файлы, права и sysctl-настройка MTProxy актуализированы."
  echo

  # Шаг 13: в конце init принудительно останавливаем и отключаем сервисы xray/sing-box/mtproxy/caddy.
  # Используем общий helper для каждого сервиса — он логирует фактический is-active/is-enabled
  # и не падает на отсутствующих юнитах (через is-active/is-enabled || true).
  echo "[tunnel-ops init] Шаг 13/14: принудительно останавливаю и отключаю xray, sing-box, mtproxy.service и caddy..."
  local svc
  for svc in xray sing-box mtproxy.service caddy; do
    if systemctl list-unit-files --no-legend "${svc}" 2>/dev/null | grep -q .; then
      bootstrap_service_stop_and_disable "${svc}"
    else
      echo "[tunnel-ops init] Юнит '${svc}' не зарегистрирован в systemd, шаг для него пропущен."
    fi
  done
  echo "[tunnel-ops init] Текущее состояние: xray, sing-box, mtproxy.service и caddy переведены в inactive/disabled."
  echo

  # Шаг 14: принудительно включаем и запускаем update-юниты MTProxy.
  echo "[tunnel-ops init] Шаг 14/14: принудительно включаю и запускаю mtproxy-update.service и mtproxy-update.timer..."
  bootstrap_service_restart_and_enable "mtproxy-update.service"
  bootstrap_service_restart_and_enable "mtproxy-update.timer"
  echo "[tunnel-ops init] Текущее состояние: mtproxy-update.service и mtproxy-update.timer переведены в active/enabled."
  echo
}
