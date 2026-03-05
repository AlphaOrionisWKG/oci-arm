# OCI ARM Hunter v3.0

Automação contínua para aquisição de instâncias **Ampere A1 Always Free** na Oracle Cloud. Roda como serviço systemd, tenta criar instâncias a cada 5 minutos até atingir a meta de **2 VMs ARM**, e envia um e-mail de confirmação ao concluir.

---

## Como funciona

```
Iniciar → Validar OCI + SMTP → Loop:
  ├─ Contar instâncias ARM ativas
  ├─ Se >= 2 → Enviar e-mail → Encerrar
  └─ Se < 2  → Tentar criar → Aguardar 5min → Repetir
```

- Estado salvo em RAM, persistido no disco a cada **15 minutos** (economia de IOPS)
- Sobrevive a reboots — o timer e contadores continuam de onde pararam
- Notificação via **SMTP** (HTML + texto puro) ao atingir a meta

---

## Pré-requisitos

| Requisito | Detalhe |
|---|---|
| Python 3.8+ | `apt install python3 python3-venv` |
| OCI CLI | Instalado em `/root/bin/oci` com API Key configurada em `~/.oci/config` |
| Chave SSH | Par de chaves para acesso às instâncias |
| Conta SMTP | Zoho, Gmail ou outro com suporte a STARTTLS |

---

## Instalação

```bash
# 1. Clonar
git clone git@github.com:AlphaOrionisWKG/oci-arm.git
cd oci-arm

# 2. Configurar credenciais
cp .env.example .env
nano .env

# 3. Instalar (único comando — faz tudo)
sudo bash install.sh
```

O `install.sh` executa automaticamente:
- Detecta Python e valida versão
- Verifica OCI CLI
- Valida todas as variáveis do `.env`
- Cria virtualenv Python isolado
- Testa autenticação OCI via API
- Testa login SMTP
- Instala comando `oracle-stats` globalmente
- Configura e inicia serviço systemd com auto-restart

---

## Configuração do `.env`

Copie `.env.example` para `.env` e preencha:

```bash
# ── Oracle Cloud ─────────────────────────────────────
# Identity > Tenancy Details
TENANCY_ID="ocid1.tenancy.oc1..aaaaaa..."

# Compute > Images (selecione imagem ARM aarch64)
IMAGE_ID="ocid1.image.oc1.REGION.aaaaaa..."

# Networking > VCN > Subnets
SUBNET_ID="ocid1.subnet.oc1.REGION.aaaaaa..."

# Identity > Availability Domains
AVAILABILITY_DOMAIN="XXXX:REGION-AD-1"

# Chave SSH pública para acesso às instâncias
PATH_TO_PUBLIC_SSH_KEY="$HOME/.ssh/id_ed25519.pub"

# ── SMTP ─────────────────────────────────────────────
SMTP_SERVER="smtp.zoho.com"
SMTP_PORT="587"
SMTP_USER="seu-email@dominio.com"
SMTP_PASS="sua-senha"
SMTP_TO="destino@email.com"
```

---

## Monitoramento

```bash
oracle-stats
```

```
  Oracle ARM Hunter v3.0
  ────────────────────────────────────────────────────

  Processo       PID 4231    ATIVO
  Início         19/02/2026 16:48:59 (13d 14h atrás)
  Tempo total    13d 14h 5m
  Tentativas     3728
  Criadas        0 / 2
  Sessões        2
  Próximo save   7m 12s

  ────────────────────────────────────────────────────
  Datas
  ────────────────────────────────────────────────────
  Último save    05/03/2026 07:29:21 (0s atrás)
  Última tent.   05/03/2026 07:28:34 (48s atrás)
  Último sucesso nunca

  Taxa: ~11.4 tentativas/hora
```

> O `oracle-stats` envia `SIGUSR1` ao processo para forçar um flush do estado antes de ler — os dados são sempre frescos.

---

## Comandos

```bash
oracle-stats                           # Dashboard de métricas
systemctl status oracle-creator        # Status do serviço
systemctl start oracle-creator         # Iniciar
systemctl stop oracle-creator          # Parar
systemctl restart oracle-creator       # Reiniciar
journalctl -u oracle-creator -f        # Logs em tempo real
```

---

## Especificações das instâncias criadas

| Parâmetro | Valor |
|---|---|
| Shape | `VM.Standard.A1.Flex` |
| OCPUs | 4 por instância |
| RAM | 24 GB por instância |
| Boot volume | 50 GB |
| Arquitetura | ARM (Ampere Altra) |

---

## Estrutura do projeto

```
oci-arm/
├── oracle_manager.py      # Manager principal — loop, OCI, SMTP, estado
├── stats                  # Dashboard CLI (oracle-stats)
├── install.sh             # Instalador autônomo
├── oracle-creator.service # Unit systemd
├── .env.example           # Template de configuração
├── .env                   # Suas credenciais (não versionado)
└── state.json             # Estado de execução (não versionado)
```

---

## Licença

MIT © 2026 Carlos Eduardo Oliveira
