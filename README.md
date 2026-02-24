# Oracle ARM Hunter v3.0

Automação para aquisição de instâncias **Ampere A1 (Always Free)** na Oracle Cloud. Opera como serviço systemd contínuo, tentando criar instâncias até atingir a meta de **2 VMs ARM**.

## Como funciona

1. Valida credenciais OCI e SMTP ao iniciar
2. Verifica quantas instâncias `VM.Standard.A1.Flex` estão ativas
3. Se < 2, tenta criar uma nova a cada 5 minutos
4. Ao atingir 2 instâncias, envia email de sucesso e encerra
5. Estado salvo em RAM, persistido no disco a cada 15min (economia de IOPS)
6. Sobrevive a reboots — timer continua de onde parou

## Pré-requisitos

- **Python 3.8+**
- **OCI CLI** configurado com API Key (`~/.oci/config`)
- **Conta SMTP** para notificações (Zoho, Gmail, etc.)
- **Chave SSH** pública para acesso às instâncias

## Instalação

```bash
# 1. Clonar o repositório
git clone git@github.com:AlphaOrionisWKG/arm-hunter.git
cd arm-hunter

# 2. Criar e configurar o .env
cp .env.example .env
nano .env  # Preencher com seus dados

# 3. Executar o instalador (faz tudo automaticamente)
sudo bash install.sh
```

O `install.sh` executa automaticamente:
- Cria virtualenv Python
- Valida credenciais OCI (autenticação com a API)
- Valida credenciais SMTP (teste de login)
- Instala o comando `oracle-stats` globalmente
- Configura e inicia o serviço systemd

## Configuração do .env

```bash
# Oracle Cloud
TENANCY_ID="ocid1.tenancy.oc1..aaaaaa..."
IMAGE_ID="ocid1.image.oc1.REGION.aaaaaa..."
SUBNET_ID="ocid1.subnet.oc1.REGION.aaaaaa..."
AVAILABILITY_DOMAIN="XXXX:REGION-AD-1"
PATH_TO_PUBLIC_SSH_KEY="$HOME/.ssh/id_ed25519.pub"

# SMTP (notificação por email)
SMTP_SERVER="smtp.zoho.com"
SMTP_PORT="587"
SMTP_USER="seu-email@dominio.com"
SMTP_PASS="sua-senha"
SMTP_TO="destino@email.com"
```

## Monitoramento

```bash
# Dashboard em tempo real (dados sempre frescos via SIGUSR1)
oracle-stats
```

```
  Oracle ARM Hunter v3.0
  ────────────────────────────────────────────────────

  Processo       PID 4231    ATIVO
  Início         19/02/2026 17:00:42 (4d 17h atrás)
  Tempo total    4d 16h 58m
  Tentativas     1296
  Criadas        0 / 2
  Sessões        1
  Próximo save   7m 53s
```

## Comandos úteis

```bash
oracle-stats                          # Dashboard de métricas
systemctl status oracle-creator       # Status do serviço
systemctl stop oracle-creator         # Parar
systemctl start oracle-creator        # Iniciar
systemctl restart oracle-creator      # Reiniciar
journalctl -u oracle-creator -f       # Logs em tempo real
```

## Estrutura

```
.env.example          # Template de configuração
.env                  # Suas credenciais (não versionado)
oracle_manager.py     # Manager principal
stats                 # Dashboard CLI
install.sh            # Instalador autônomo
oracle-creator.service # Unit systemd
state.json            # Estado persistente (não versionado)
```

## Detalhes técnicos

| Parâmetro | Valor |
|---|---|
| Shape | `VM.Standard.A1.Flex` |
| OCPUs | 4 por instância |
| RAM | 24 GB por instância |
| Boot volume | 50 GB |
| Retry | 5 minutos |
| Save | 15 minutos (RAM → disco) |
| Meta | 2 instâncias |

## Licença

MIT
