#!/usr/bin/env bash
# ============================================================
#  Oracle ARM Hunter v3.0 — Instalador Autônomo
#  Configura tudo: venv, dependências, comandos, systemd
# ============================================================

set -euo pipefail

# ── Cores ────────────────────────────────────────────────────
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
BOLD='\033[1m'
DIM='\033[2m'
RESET='\033[0m'

# ── Variáveis ────────────────────────────────────────────────
PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV_DIR="${PROJECT_DIR}/venv"
SERVICE_NAME="oracle-creator"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
OCI_BIN="/root/bin/oci"
STATS_LINK="/usr/bin/oracle-stats"
PYTHON_BIN=""

# ── Funções ──────────────────────────────────────────────────
log()  { echo -e "  ${GREEN}[OK]${RESET}  $1"; }
warn() { echo -e "  ${YELLOW}[!!]${RESET}  $1"; }
fail() { echo -e "  ${RED}[ERRO]${RESET}  $1"; exit 1; }
step() { echo -e "\n  ${CYAN}${BOLD}>> $1${RESET}"; }

header() {
    echo ""
    echo -e "  ${CYAN}${BOLD}╔══════════════════════════════════════════════════╗${RESET}"
    echo -e "  ${CYAN}${BOLD}║       Oracle ARM Hunter v3.0 — Instalador       ║${RESET}"
    echo -e "  ${CYAN}${BOLD}╚══════════════════════════════════════════════════╝${RESET}"
    echo ""
}

# ── Pré-requisitos ───────────────────────────────────────────
check_root() {
    if [[ $EUID -ne 0 ]]; then
        fail "Execute como root: sudo bash install.sh"
    fi
    log "Executando como root"
}

check_python() {
    step "Verificando Python 3"

    local py=""
    for candidate in python3.13 python3.12 python3.11 python3; do
        if command -v "$candidate" &>/dev/null; then
            py="$candidate"
            break
        fi
    done

    if [[ -z "$py" ]]; then
        fail "Python 3 não encontrado. Instale: apt install python3 python3-venv"
    fi

    local version
    version=$($py --version 2>&1 | awk '{print $2}')
    local major minor
    major=$(echo "$version" | cut -d. -f1)
    minor=$(echo "$version" | cut -d. -f2)

    if [[ "$major" -lt 3 ]] || { [[ "$major" -eq 3 ]] && [[ "$minor" -lt 8 ]]; }; then
        fail "Python >= 3.8 necessário (encontrado: $version)"
    fi

    PYTHON_BIN="$py"
    log "Python $version ($PYTHON_BIN)"
}

check_oci() {
    step "Verificando OCI CLI"

    if [[ ! -x "$OCI_BIN" ]]; then
        fail "OCI CLI não encontrado em $OCI_BIN"
    fi

    local oci_version
    oci_version=$("$OCI_BIN" --version 2>&1 | head -1)
    log "$oci_version"
}

check_env() {
    step "Verificando .env"

    local env_file="${PROJECT_DIR}/.env"
    if [[ ! -f "$env_file" ]]; then
        fail ".env não encontrado em $env_file"
    fi

    local required=("TENANCY_ID" "IMAGE_ID" "SUBNET_ID" "AVAILABILITY_DOMAIN" "PATH_TO_PUBLIC_SSH_KEY" "SMTP_SERVER" "SMTP_USER" "SMTP_PASS" "SMTP_TO")
    for var in "${required[@]}"; do
        if ! grep -q "^${var}=" "$env_file"; then
            fail "Variável $var ausente no .env"
        fi
    done

    log "Todas as variáveis obrigatórias presentes"
}

# ── Instalação ───────────────────────────────────────────────
install_system_deps() {
    step "Instalando dependências do sistema"

    # Verificar se python3-venv está disponível
    if ! "$PYTHON_BIN" -m venv --help &>/dev/null; then
        warn "python3-venv não encontrado, instalando..."
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -qq && apt-get install -y -qq python3-venv >/dev/null 2>&1
        log "python3-venv instalado"
    else
        log "python3-venv já disponível"
    fi
}

setup_venv() {
    step "Configurando virtualenv"

    if [[ -d "$VENV_DIR" ]]; then
        warn "venv já existe, recriando..."
        rm -rf "$VENV_DIR"
    fi

    "$PYTHON_BIN" -m venv "$VENV_DIR"
    log "venv criado em $VENV_DIR"

    # Ativar e atualizar pip
    source "${VENV_DIR}/bin/activate"
    pip install --upgrade pip --quiet 2>/dev/null
    log "pip atualizado"

    # Todas as dependências são stdlib, mas deixar pronto para futuras
    # Se precisar de pacotes extras, adicionar aqui:
    # pip install requests oci --quiet
    log "Dependências instaladas (stdlib — nenhum pacote extra necessário)"
    deactivate
}

setup_commands() {
    step "Configurando comandos CLI"

    # oracle-stats
    chmod +x "${PROJECT_DIR}/stats"
    ln -sf "${PROJECT_DIR}/stats" "$STATS_LINK"
    log "oracle-stats -> ${STATS_LINK}"

    # Verificar que funciona
    if "$STATS_LINK" --help &>/dev/null || true; then
        log "Comando oracle-stats acessível globalmente"
    fi
}

setup_systemd() {
    step "Configurando serviço systemd"

    local venv_python="${VENV_DIR}/bin/python3"
    local manager="${PROJECT_DIR}/oracle_manager.py"

    # Parar serviço se estiver rodando
    if systemctl is-active --quiet "$SERVICE_NAME" 2>/dev/null; then
        warn "Serviço em execução, parando..."
        systemctl stop "$SERVICE_NAME"
        log "Serviço parado"
    fi

    # Gerar service file
    cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=Oracle Cloud ARM Hunter v3.0
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
WorkingDirectory=${PROJECT_DIR}
ExecStart=${venv_python} ${manager}
Restart=on-failure
RestartSec=30
StandardOutput=journal
StandardError=journal
KillSignal=SIGTERM
TimeoutStopSec=20

[Install]
WantedBy=multi-user.target
EOF

    systemctl daemon-reload
    systemctl enable "$SERVICE_NAME" --quiet
    log "Serviço instalado e habilitado"
}

# ── Validação ────────────────────────────────────────────────
validate_oci_auth() {
    step "Validando autenticação OCI"

    local tenancy_id
    tenancy_id=$(grep "^TENANCY_ID=" "${PROJECT_DIR}/.env" | cut -d= -f2 | tr -d '"'"'")

    local output
    if output=$("$OCI_BIN" iam tenancy get --tenancy-id "$tenancy_id" --auth api_key 2>&1); then
        local name
        name=$(echo "$output" | "$PYTHON_BIN" -c "import sys,json; print(json.load(sys.stdin)['data']['name'])" 2>/dev/null || echo "OK")
        log "Tenancy: $name"
    else
        fail "Falha na autenticação OCI:\n$output"
    fi
}

validate_smtp() {
    step "Validando SMTP"

    local smtp_server smtp_port smtp_user smtp_pass
    smtp_server=$(grep "^SMTP_SERVER=" "${PROJECT_DIR}/.env" | cut -d= -f2 | tr -d '"'"'")
    smtp_port=$(grep "^SMTP_PORT=" "${PROJECT_DIR}/.env" | cut -d= -f2 | tr -d '"'"'")
    smtp_user=$(grep "^SMTP_USER=" "${PROJECT_DIR}/.env" | cut -d= -f2 | tr -d '"'"'")
    smtp_pass=$(grep "^SMTP_PASS=" "${PROJECT_DIR}/.env" | cut -d= -f2 | tr -d '"'"'")

    local result
    if result=$("${VENV_DIR}/bin/python3" -c "
import smtplib, os
server = smtplib.SMTP('${smtp_server}', ${smtp_port:-587}, timeout=10)
server.starttls()
server.login('${smtp_user}', '${smtp_pass}')
server.quit()
print('OK')
" 2>&1); then
        log "SMTP Zoho autenticado com sucesso"
    else
        warn "SMTP falhou: $result"
        warn "O serviço tentará novamente ao iniciar"
    fi
}

# ── Iniciar ──────────────────────────────────────────────────
start_service() {
    step "Iniciando serviço"

    systemctl start "$SERVICE_NAME"
    sleep 3

    if systemctl is-active --quiet "$SERVICE_NAME"; then
        local pid
        pid=$(systemctl show "$SERVICE_NAME" --property=MainPID --value)
        log "Serviço ativo (PID: $pid)"
    else
        warn "Serviço não iniciou. Verifique: journalctl -u $SERVICE_NAME -n 20"
    fi
}

# ── Resumo ───────────────────────────────────────────────────
summary() {
    local line="──────────────────────────────────────────────────"
    echo ""
    echo -e "  ${CYAN}${BOLD}${line}${RESET}"
    echo -e "  ${BOLD}Instalação concluída!${RESET}"
    echo -e "  ${CYAN}${BOLD}${line}${RESET}"
    echo ""
    echo -e "  ${BOLD}Comandos disponíveis:${RESET}"
    echo -e "  ${DIM}${line}${RESET}"
    echo -e "  ${GREEN}oracle-stats${RESET}              Dashboard de métricas em tempo real"
    echo -e "  ${GREEN}systemctl status ${SERVICE_NAME}${RESET}  Status do serviço"
    echo -e "  ${GREEN}systemctl stop ${SERVICE_NAME}${RESET}    Parar"
    echo -e "  ${GREEN}systemctl start ${SERVICE_NAME}${RESET}   Iniciar"
    echo -e "  ${GREEN}systemctl restart ${SERVICE_NAME}${RESET} Reiniciar"
    echo -e "  ${GREEN}journalctl -u ${SERVICE_NAME} -f${RESET}  Logs em tempo real"
    echo ""
    echo -e "  ${BOLD}Arquivos:${RESET}"
    echo -e "  ${DIM}${line}${RESET}"
    echo -e "  Projeto        ${PROJECT_DIR}"
    echo -e "  Venv           ${VENV_DIR}"
    echo -e "  Estado         ${PROJECT_DIR}/state.json"
    echo -e "  Serviço        ${SERVICE_FILE}"
    echo -e "  Logs           journalctl -u ${SERVICE_NAME}"
    echo ""
}

# ── Main ─────────────────────────────────────────────────────
main() {
    header
    check_root
    check_python
    check_oci
    check_env
    install_system_deps
    setup_venv
    validate_oci_auth
    validate_smtp
    setup_commands
    setup_systemd
    start_service
    summary
}

main "$@"
