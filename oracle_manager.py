#!/usr/bin/env python3
"""
Oracle Cloud ARM Hunter v3.0
Escravo perfeito: cria 2 instâncias Ampere Always Free e notifica via SMTP.
Estado persistente em JSON, salvo a cada 15min para economizar IOPS.
"""

import os
import sys
import json
import time
import signal
import subprocess
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime, timedelta
from pathlib import Path

# ---------- Configurações ----------
BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "state.json"
ENV_FILE = BASE_DIR / ".env"

SAVE_INTERVAL = 15 * 60   # 15 minutos — salva RAM → disco
RETRY_INTERVAL = 300       # 5 minutos entre tentativas de launch
TARGET_INSTANCES = 2       # Meta: 2 instâncias ARM Always Free
OCI_BIN = "/root/bin/oci"

SMTP_SERVER = None  # Lidos do .env em runtime
SMTP_PORT = None
SMTP_USER = None
SMTP_PASS = None
RECIPIENT_EMAIL = None

SHAPE = "VM.Standard.A1.Flex"
OCPUS = 4
RAM_GB = 24
BOOT_VOL_GB = "50"

# ---------- Estado padrão ----------
DEFAULT_STATE = {
    "success": False,
    "total_runtime_seconds": 0,
    "total_attempts": 0,
    "instances_created": 0,
    "sessions": [],
    "last_save": None,
    "last_attempt": None,
    "last_success": None,
    "errors": [],
}


class OracleManager:
    def __init__(self):
        self._load_env()
        self._load_smtp_config()
        self._validate_env()
        self.state = self._load_state()
        self._session_start = time.time()
        self._last_disk_save = time.time()
        self._session_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._running = True

        # Graceful shutdown — salva estado no disco antes de morrer
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)
        # SIGUSR1 — força save imediato (usado pelo comando stats)
        signal.signal(signal.SIGUSR1, self._handle_sigusr1)

    # ── ENV ──────────────────────────────────────────────
    def _load_env(self):
        if not ENV_FILE.exists():
            self._die(f".env not found at {ENV_FILE}")
        with open(ENV_FILE) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, value = line.split("=", 1)
                    key = key.strip().strip("'\"")
                    value = value.strip().strip("'\"")
                    # Expandir $HOME e ~ em valores
                    value = os.path.expandvars(os.path.expanduser(value))
                    os.environ[key] = value

    def _load_smtp_config(self):
        global SMTP_SERVER, SMTP_PORT, SMTP_USER, SMTP_PASS, RECIPIENT_EMAIL
        SMTP_SERVER = os.environ.get("SMTP_SERVER", "smtp.zoho.com")
        SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
        SMTP_USER = os.environ.get("SMTP_USER", "")
        SMTP_PASS = os.environ.get("SMTP_PASS", "")
        RECIPIENT_EMAIL = os.environ.get("SMTP_TO", "")

    def _validate_env(self):
        required = ["TENANCY_ID", "IMAGE_ID", "SUBNET_ID",
                     "AVAILABILITY_DOMAIN", "PATH_TO_PUBLIC_SSH_KEY",
                     "SMTP_USER", "SMTP_PASS", "SMTP_TO"]
        missing = [k for k in required if not os.environ.get(k)]
        if missing:
            self._die(f"Missing env vars: {', '.join(missing)}")

        ssh_key = os.environ["PATH_TO_PUBLIC_SSH_KEY"]
        if not os.path.isfile(ssh_key):
            self._die(f"SSH public key not found: {ssh_key}")

        if not os.path.isfile(OCI_BIN):
            self._die(f"OCI CLI not found: {OCI_BIN}")

    # ── STATE (JSON persistente) ─────────────────────────
    def _load_state(self):
        if STATE_FILE.exists():
            try:
                with open(STATE_FILE) as f:
                    state = json.load(f)
                self._log("State loaded from disk")
                # Garantir que todas as chaves existam (upgrade de versão)
                for k, v in DEFAULT_STATE.items():
                    state.setdefault(k, v)
                return state
            except (json.JSONDecodeError, KeyError) as e:
                self._log(f"Corrupt state file, resetting: {e}")
        self._log("Creating fresh state")
        return json.loads(json.dumps(DEFAULT_STATE))  # deep copy

    def _save_state(self, force=False):
        """Acumula tempo na RAM. Só escreve no disco a cada SAVE_INTERVAL ou se force=True."""
        now = time.time()
        # Acumula runtime da sessão atual
        elapsed = now - self._session_start
        self._session_start = now
        self.state["total_runtime_seconds"] += elapsed
        self.state["last_save"] = datetime.now().isoformat()

        # Metadados do processo para o stats
        self.state["_pid"] = os.getpid()
        self.state["_next_save_in"] = max(0, int(SAVE_INTERVAL - (now - self._last_disk_save)))

        if force or (now - self._last_disk_save >= SAVE_INTERVAL):
            tmp = STATE_FILE.with_suffix(".tmp")
            with open(tmp, "w") as f:
                json.dump(self.state, f, indent=2, ensure_ascii=False)
            tmp.replace(STATE_FILE)  # atomic rename
            self._last_disk_save = now
            self._log("State flushed to disk")

    # ── OCI — Validação de credenciais ───────────────────
    def _validate_oci(self):
        """Testa se o OCI CLI consegue autenticar e listar instâncias."""
        self._log("Validating OCI credentials...")
        try:
            result = subprocess.run(
                [OCI_BIN, "iam", "tenancy", "get",
                 "--tenancy-id", os.environ["TENANCY_ID"],
                 "--auth", "api_key"],
                capture_output=True, text=True, timeout=30,
            )
            if result.returncode != 0:
                self._die(f"OCI auth failed: {result.stderr.strip()}")
            self._log("OCI credentials validated OK")
        except subprocess.TimeoutExpired:
            self._die("OCI CLI timeout — check network connectivity")

    # ── OCI — Listar instâncias ARM ──────────────────────
    def _get_arm_instances(self):
        """Retorna lista de instâncias ARM (RUNNING + PROVISIONING)."""
        instances = []
        for state in ("RUNNING", "PROVISIONING"):
            try:
                result = subprocess.run(
                    [OCI_BIN, "compute", "instance", "list",
                     "-c", os.environ["TENANCY_ID"],
                     "--auth", "api_key",
                     "--lifecycle-state", state],
                    capture_output=True, text=True, timeout=60,
                )
                if result.returncode == 0 and result.stdout.strip():
                    data = json.loads(result.stdout)
                    for inst in data.get("data", []):
                        if inst.get("shape") == SHAPE:
                            instances.append({
                                "name": inst.get("display-name"),
                                "state": inst.get("lifecycle-state"),
                                "ocid": inst.get("id"),
                                "shape": inst.get("shape"),
                            })
            except (subprocess.TimeoutExpired, json.JSONDecodeError) as e:
                self._log(f"Error listing {state} instances: {e}")
        return instances

    # ── OCI — Lançar instância ───────────────────────────
    def _attempt_launch(self, current_count):
        self.state["total_attempts"] += 1
        self.state["last_attempt"] = datetime.now().isoformat()
        attempt_num = self.state["total_attempts"]
        node_name = f"ampere-node-{current_count + 1}"

        self._log(f"Attempt #{attempt_num} — launching '{node_name}'...")

        cmd = [
            OCI_BIN, "compute", "instance", "launch", "--no-retry",
            "--auth", "api_key",
            "--display-name", node_name,
            "--compartment-id", os.environ["TENANCY_ID"],
            "--image-id", os.environ["IMAGE_ID"],
            "--subnet-id", os.environ["SUBNET_ID"],
            "--availability-domain", os.environ["AVAILABILITY_DOMAIN"],
            "--shape", SHAPE,
            "--shape-config", json.dumps({"ocpus": OCPUS, "memoryInGBs": RAM_GB}),
            "--boot-volume-size-in-gbs", BOOT_VOL_GB,
            "--ssh-authorized-keys-file", os.environ["PATH_TO_PUBLIC_SSH_KEY"],
        ]

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            stdout = result.stdout
            stderr = result.stderr

            if '"lifecycle-state"' in stdout and \
               ('"PROVISIONING"' in stdout or '"RUNNING"' in stdout):
                self.state["instances_created"] += 1
                self._log(f"Instance '{node_name}' launched! (PROVISIONING)")
                return True

            # Erros conhecidos
            if "Out of host capacity" in stderr or "Out of host capacity" in stdout:
                self._log("Out of capacity — will retry")
            elif "TooManyRequests" in stderr or "429" in stderr:
                self._log("Rate limited (429) — backing off")
            elif "LimitExceeded" in stderr:
                self._log("Limit exceeded — may already have max instances")
            else:
                error_msg = (stderr or stdout)[:200]
                self._log(f"Launch failed: {error_msg}")
                self._add_error(f"Attempt #{attempt_num}: {error_msg}")
            return False

        except subprocess.TimeoutExpired:
            self._log("Launch command timed out")
            return False

    # ── SMTP ─────────────────────────────────────────────
    def _send_success_email(self, instances):
        runtime = str(timedelta(seconds=int(self.state["total_runtime_seconds"])))
        instance_list = "\n".join(
            f"  • {i['name']} ({i['state']})" for i in instances
        )

        html = f"""\
<html>
<body style="font-family: Arial, sans-serif; color: #333; max-width: 600px;">
  <div style="background: #10b981; color: white; padding: 20px; border-radius: 8px 8px 0 0;">
    <h2 style="margin:0;">&#10004; Oracle ARM — Missão Completa</h2>
  </div>
  <div style="padding: 20px; border: 1px solid #e5e7eb; border-top: none; border-radius: 0 0 8px 8px;">
    <p>As <strong>{TARGET_INSTANCES} instâncias Ampere Always Free</strong> estão ativas.</p>
    <table style="width:100%; border-collapse: collapse;">
      <tr><td style="padding:6px 0; color:#666;">Tentativas</td>
          <td style="padding:6px 0; font-weight:bold;">{self.state['total_attempts']}</td></tr>
      <tr><td style="padding:6px 0; color:#666;">Tempo total</td>
          <td style="padding:6px 0; font-weight:bold;">{runtime}</td></tr>
      <tr><td style="padding:6px 0; color:#666;">Sessões</td>
          <td style="padding:6px 0; font-weight:bold;">{len(self.state['sessions'])}</td></tr>
      <tr><td style="padding:6px 0; color:#666;">Concluído em</td>
          <td style="padding:6px 0; font-weight:bold;">{datetime.now().strftime('%d/%m/%Y %H:%M:%S')}</td></tr>
    </table>
    <h3 style="margin-top:20px;">Instâncias Ativas</h3>
    <pre style="background:#f3f4f6; padding:12px; border-radius:6px;">{instance_list}</pre>
    <hr style="border:none; border-top:1px solid #e5e7eb; margin:20px 0;">
    <p style="color:#999; font-size:12px;">Oracle ARM Hunter v3.0 — O escravo completou sua missão.</p>
  </div>
</body>
</html>"""

        msg = MIMEMultipart("alternative")
        msg["From"] = SMTP_USER
        msg["To"] = RECIPIENT_EMAIL
        msg["Subject"] = "Oracle ARM — Missao Completa"

        # Versão texto puro como fallback
        plain = (
            f"Oracle ARM — Missão Completa\n\n"
            f"As {TARGET_INSTANCES} instâncias Ampere Always Free estão ativas.\n\n"
            f"Tentativas: {self.state['total_attempts']}\n"
            f"Tempo total: {runtime}\n"
            f"Sessões: {len(self.state['sessions'])}\n"
            f"Concluído em: {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}\n\n"
            f"Instâncias:\n{instance_list}\n"
        )
        msg.attach(MIMEText(plain, "plain"))
        msg.attach(MIMEText(html, "html"))

        try:
            server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=15)
            server.starttls()
            server.login(SMTP_USER, SMTP_PASS)
            server.send_message(msg)
            server.quit()
            self._log("Success email sent to " + RECIPIENT_EMAIL)
            return True
        except Exception as e:
            self._log(f"Failed to send email: {e}")
            return False

    def _validate_smtp(self):
        """Testa conexão SMTP sem enviar email."""
        self._log("Validating SMTP credentials...")
        try:
            server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=10)
            server.starttls()
            server.login(SMTP_USER, SMTP_PASS)
            server.quit()
            self._log("SMTP credentials validated OK")
        except Exception as e:
            self._die(f"SMTP validation failed: {e}")

    # ── LOOP PRINCIPAL ───────────────────────────────────
    def run(self):
        self._log("=" * 50)
        self._log("Oracle ARM Hunter v3.0 — Starting")
        self._log("=" * 50)

        # Validações iniciais
        self._validate_oci()
        self._validate_smtp()

        # Registrar sessão e salvar imediatamente (stats precisa do state.json)
        self.state["sessions"].append({
            "id": self._session_id,
            "started": datetime.now().isoformat(),
            "ended": None,
        })
        self._save_state(force=True)

        # Checar se já foi marcado como sucesso
        if self.state["success"]:
            self._log("State already marked as SUCCESS — verifying...")
            instances = self._get_arm_instances()
            if len(instances) >= TARGET_INSTANCES:
                self._log(f"Confirmed: {len(instances)} ARM instances active. Nothing to do.")
                self._send_success_email(instances)
                self._end_session()
                return
            else:
                self._log(f"Only {len(instances)}/{TARGET_INSTANCES} found — resuming work")
                self.state["success"] = False

        # Loop principal
        while self._running:
            instances = self._get_arm_instances()
            count = len(instances)
            self._log(f"ARM instances: {count}/{TARGET_INSTANCES}")

            if count >= TARGET_INSTANCES:
                self._log("TARGET REACHED!")
                self.state["success"] = True
                self.state["last_success"] = datetime.now().isoformat()
                self._save_state(force=True)
                self._send_success_email(instances)
                self._end_session()
                return

            # Precisa de mais instâncias — tentar lançar
            launched = self._attempt_launch(count)
            if launched:
                self._log("Waiting 60s for Oracle to process...")
                time.sleep(60)
                # Recheck imediato após launch bem-sucedido
                continue

            # Salvar estado (RAM → disco se passou 15min)
            self._save_state()
            self._log(f"Sleeping {RETRY_INTERVAL}s before next attempt...")
            self._interruptible_sleep(RETRY_INTERVAL)

    # ── UTILIDADES ───────────────────────────────────────
    def _interruptible_sleep(self, seconds):
        """Sleep que pode ser interrompido por SIGTERM/SIGINT."""
        end = time.time() + seconds
        while self._running and time.time() < end:
            time.sleep(min(1, end - time.time()))

    def _handle_signal(self, signum, frame):
        sig_name = signal.Signals(signum).name
        self._log(f"Received {sig_name} — shutting down gracefully")
        self._running = False
        self._end_session()
        sys.exit(0)

    def _handle_sigusr1(self, signum, frame):
        """SIGUSR1 — stats solicita um snapshot fresco do estado."""
        self._save_state(force=True)

    def _end_session(self):
        """Finaliza a sessão atual e salva estado."""
        for s in self.state["sessions"]:
            if s["id"] == self._session_id and s["ended"] is None:
                s["ended"] = datetime.now().isoformat()
        self._save_state(force=True)
        self._log("Session ended. State saved.")

    def _add_error(self, msg):
        """Guarda os últimos 50 erros no state."""
        self.state["errors"].append({
            "time": datetime.now().isoformat(),
            "msg": msg,
        })
        self.state["errors"] = self.state["errors"][-50:]

    def _log(self, msg):
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)

    def _die(self, msg):
        self._log(f"FATAL: {msg}")
        sys.exit(1)


if __name__ == "__main__":
    manager = OracleManager()
    manager.run()
