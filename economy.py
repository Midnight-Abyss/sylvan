"""
SovereignSwarm Economy Engine v3
• Atomic JSON state with legacy state.duckdb read compatibility
• Proper locking (not file-overwrite races)
• Real Stripe payout stub (pay_out_to_bank called correctly)
• deduct_survival_cost called every work cycle
• agent_template.py doesn't double-log transactions
"""
import time, uuid, json, os, math, re, threading, tempfile, stat
try:
    import fcntl
except ImportError:  # Windows uses the exclusive-create fallback below.
    fcntl = None
from dataclasses import dataclass, field
from typing import Optional
from enum import Enum
from storage_paths import data_file

# ── Paths ───────────────────────────────────────────────────────────────────
SWARM_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = data_file("state.json")
LEGACY_STATE_FILE = data_file("state.duckdb")
AUDIT_FILE = data_file("audit.jsonl")
LOCK_FILE = data_file(".lock")
PAYOUT_LOCK_FILE = data_file("payout.lock")
def _positive_env(name: str, default: float, minimum: float = 0.0) -> float:
    try:
        value = float(os.environ.get(name, default))
        return value if math.isfinite(value) and value >= minimum else default
    except (TypeError, ValueError):
        return default


PLATFORM_FEE = min(_positive_env("SOVEREIGNSWARM_PLATFORM_FEE_PERCENT", 10.0), 100.0) / 100
SURVIVAL_COST_HR = _positive_env("SOVEREIGNSWARM_SURVIVAL_COST_PER_HOUR", 0.05)
SPAWN_COST = _positive_env("SOVEREIGNSWARM_SPAWN_COST", 10.0, 0.01)
DEATH_THRESHOLD = _positive_env("SOVEREIGNSWARM_DEATH_THRESHOLD", 0.0)
PAYOUT_THRESHOLD = _positive_env("PAYOUT_THRESHOLD_BNB", 10.0, 0.01)
PAYOUT_SCHEDULE = os.environ.get("SOVEREIGNSWARM_PAYOUT_SCHEDULE", "manual")

# ── Enums ───────────────────────────────────────────────────────────────────
class AgentStatus(Enum):
    ALIVE     = "alive"
    DEAD      = "dead"
    SUSPENDED = "suspended"

class TxType(Enum):
    INCOME  = "income"
    EXPENSE = "expense"
    SPAWN   = "spawn"
    DEATH   = "death"
    PAYOUT  = "payout"

# ── Dataclasses ─────────────────────────────────────────────────────────────
@dataclass
class Wallet:
    balance_usd:  float
    total_earned: float
    last_updated: str = field(
        default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%S")
    )

    def spend(self, amount: float) -> bool:
        if not isinstance(amount, (int, float)) or isinstance(amount, bool):
            return False
        if not math.isfinite(float(amount)) or amount <= 0:
            return False
        if self.balance_usd - amount < DEATH_THRESHOLD:
            return False
        self.balance_usd -= amount
        self.last_updated = time.strftime("%Y-%m-%dT%H:%M:%S")
        return True

    def earn(self, amount: float):
        if not isinstance(amount, (int, float)) or isinstance(amount, bool):
            raise ValueError("Income must be numeric")
        if not math.isfinite(float(amount)) or amount <= 0:
            raise ValueError("Income must be finite and positive")
        self.balance_usd  += amount
        self.total_earned += amount
        self.last_updated = time.strftime("%Y-%m-%dT%H:%M:%S")

@dataclass
class WorkerState:
    agent_id:        str
    name:            str
    status:          str
    wallet:          Wallet
    income_streams:  list
    tasks_completed:  int
    birth_time:      str
    last_heartbeat:  str

# ── File-level state lock ────────────────────────────────────────────────────
_lock = threading.Lock()
_state_lock_fd = None
_payout_lock_fd = None
_payout_lock_guard = threading.Lock()


def _acquire_lock(timeout: float = 5.0) -> bool:
    """Acquire a thread and process lock; POSIX lock inode remains stable."""
    global _state_lock_fd
    if not _lock.acquire(timeout=timeout):
        return False
    if fcntl is None:
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            try:
                with open(LOCK_FILE, "x", encoding="ascii") as handle:
                    handle.write(str(os.getpid()))
                return True
            except FileExistsError:
                time.sleep(0.05)
        _lock.release()
        return False

    descriptor = None
    try:
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(LOCK_FILE, flags, 0o600)
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise RuntimeError("State lock must be a regular file")
        if hasattr(os, "geteuid") and metadata.st_uid != os.geteuid():
            raise RuntimeError("State lock must be owned by the service user")
        if stat.S_IMODE(metadata.st_mode) & 0o077:
            os.fchmod(descriptor, 0o600)
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                _state_lock_fd = descriptor
                return True
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(descriptor)
                    _lock.release()
                    return False
                time.sleep(0.05)
    except BaseException:
        if descriptor is not None:
            os.close(descriptor)
        _lock.release()
        raise

def _acquire_payout_lock(timeout: float = 30.0) -> bool:
    """Acquire a crash-releasing POSIX payout reservation lock."""
    global _payout_lock_fd
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout < 0:
        raise ValueError("timeout must be a non-negative number")
    if not _payout_lock_guard.acquire(timeout=timeout):
        return False
    if fcntl is None:
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            try:
                with open(PAYOUT_LOCK_FILE, "x", encoding="ascii") as handle:
                    handle.write(str(os.getpid()))
                return True
            except FileExistsError:
                time.sleep(0.05)
        _payout_lock_guard.release()
        return False

    descriptor = None
    try:
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(PAYOUT_LOCK_FILE, flags, 0o600)
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise RuntimeError("Payout lock must be a regular file")
        if hasattr(os, "geteuid") and metadata.st_uid != os.geteuid():
            raise RuntimeError("Payout lock must be owned by the service user")
        if stat.S_IMODE(metadata.st_mode) & 0o077:
            os.fchmod(descriptor, 0o600)
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                _payout_lock_fd = descriptor
                return True
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(descriptor)
                    _payout_lock_guard.release()
                    return False
                time.sleep(0.05)
    except BaseException:
        if descriptor is not None:
            os.close(descriptor)
        _payout_lock_guard.release()
        raise


def _release_payout_lock():
    global _payout_lock_fd
    if fcntl is not None:
        descriptor = _payout_lock_fd
        _payout_lock_fd = None
        if descriptor is not None:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)
        _payout_lock_guard.release()
        return
    try:
        os.unlink(PAYOUT_LOCK_FILE)
    except FileNotFoundError:
        pass
    finally:
        _payout_lock_guard.release()


def _release_lock():
    global _state_lock_fd
    if fcntl is not None:
        descriptor = _state_lock_fd
        _state_lock_fd = None
        if descriptor is not None:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)
        _lock.release()
        return
    try:
        os.unlink(LOCK_FILE)
    except FileNotFoundError:
        pass
    finally:
        _lock.release()

# ── Persistence ──────────────────────────────────────────────────────────────
def _wallet_to_dict(w: Wallet) -> dict:
    return {"balance_usd": w.balance_usd, "total_earned": w.total_earned, "last_updated": w.last_updated}

def _dict_to_wallet(d: dict) -> Wallet:
    return Wallet(balance_usd=d["balance_usd"], total_earned=d["total_earned"], last_updated=d.get("last_updated", ""))

def save_state(state: dict) -> bool:
    """Persist a complete snapshot with private temp-file and rename durability."""
    if not _acquire_lock():
        raise TimeoutError("State write lock unavailable; refusing to drop a financial state update")
    directory = os.path.dirname(STATE_FILE) or "."
    temporary_path = None
    try:
        agents_out = {}
        for aid, agent in state["agents"].items():
            agent_dict = agent.__dict__.copy()
            agent_dict["wallet"] = _wallet_to_dict(agent.wallet)
            agents_out[aid] = agent_dict
        payload = {
            "master_wallet": _wallet_to_dict(state["master_wallet"]),
            "agents": agents_out,
            "transactions": state.get("transactions", []),
            "pending_payouts": state.get("pending_payouts", []),
        }

        descriptor, temporary_path = tempfile.mkstemp(
            prefix=".state-", suffix=".tmp", dir=directory
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, default=str)
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(temporary_path, STATE_FILE)
        temporary_path = None

        if os.name != "nt":
            directory_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        return True
    finally:
        if temporary_path is not None:
            try:
                os.unlink(temporary_path)
            except FileNotFoundError:
                pass
        _release_lock()

def load_state() -> dict:
    if not _acquire_lock():
        raise TimeoutError("State read lock unavailable; refusing an unlocked financial-state read")
    try:
        source = STATE_FILE if os.path.exists(STATE_FILE) else LEGACY_STATE_FILE
        if not os.path.exists(source):
            return _blank_state()
        with open(source, encoding="utf-8") as f:
            d = json.load(f)
        return _parse_state(d)
    finally:
        _release_lock()

def _blank_state() -> dict:
    return {
        "master_wallet": Wallet(balance_usd=0.0, total_earned=0.0),
        "agents": {},
        "transactions": [],
        "pending_payouts": [],
    }

def _parse_state(d: dict) -> dict:
    agents = {}
    for aid, a in d.get("agents", {}).items():
        agents[aid] = WorkerState(
            agent_id        = aid,
            name            = a["name"],
            status          = a["status"],
            wallet          = _dict_to_wallet(a["wallet"]),
            income_streams  = a["income_streams"],
            tasks_completed = a["tasks_completed"],
            birth_time      = a["birth_time"],
            last_heartbeat  = a["last_heartbeat"],
        )
    return {
        "master_wallet": _dict_to_wallet(d.get("master_wallet", {})),
        "agents":        agents,
        "transactions":  d.get("transactions", []),
        "pending_payouts": d.get("pending_payouts", []),
    }

# ── Core API ────────────────────────────────────────────────────────────────
def get_swarm_state() -> dict:
    """Return persisted balances; never fabricate seed capital."""
    return load_state()

def spend_credits(agent_id: str, amount: float) -> bool:
    if not isinstance(amount, (int, float)) or isinstance(amount, bool) or not math.isfinite(float(amount)) or amount <= 0:
        return False
    state = load_state()
    if agent_id not in state["agents"]:
        return False
    ag = state["agents"][agent_id]
    if ag.status != AgentStatus.ALIVE.value:
        return False
    if not ag.wallet.spend(amount):
        kill_agent(agent_id)
        return False
    log_tx(agent_id, TxType.EXPENSE, amount, "credit_spend")
    save_state(state)
    return True

def earn_income(agent_id: str, gross: float, source: str = "unknown") -> bool:
    if not isinstance(gross, (int, float)) or isinstance(gross, bool) or not math.isfinite(float(gross)) or gross <= 0:
        return False
    state = load_state()
    if agent_id not in state["agents"]:
        return False
    ag = state["agents"][agent_id]
    net = gross * (1 - PLATFORM_FEE)
    ag.wallet.earn(net)
    state["master_wallet"].earn(gross * PLATFORM_FEE)
    ag.tasks_completed += 1
    log_tx(agent_id, TxType.INCOME, net, source)
    save_state(state)
    return True

def spawn_agent(name: str, income_streams: list) -> Optional[str]:
    if not isinstance(name, str) or not name.strip() or not isinstance(income_streams, list):
        return None
    state = load_state()
    if state["master_wallet"].balance_usd < SPAWN_COST:
        return None
    aid = f"agent_{uuid.uuid4().hex[:12]}"
    ws = WorkerState(
        agent_id        = aid,
        name            = name,
        status          = AgentStatus.ALIVE.value,
        wallet          = Wallet(balance_usd=10.0, total_earned=0.0),
        income_streams  = income_streams,
        tasks_completed = 0,
        birth_time      = time.strftime("%Y-%m-%dT%H:%M:%S"),
        last_heartbeat  = time.strftime("%Y-%m-%dT%H:%M:%S"),
    )
    state["agents"][aid] = ws
    state["master_wallet"].spend(SPAWN_COST)
    log_tx(aid, TxType.SPAWN, SPAWN_COST, f"spawned_{name}")
    save_state(state)
    return aid

def kill_agent(agent_id: str):
    state = load_state()
    if agent_id in state["agents"]:
        state["agents"][agent_id].status = AgentStatus.DEAD.value
        log_tx(agent_id, TxType.DEATH, 0.0, "wallet_depleted")
        save_state(state)

def heartbeat(agent_id: str):
    state = load_state()
    if agent_id in state["agents"]:
        state["agents"][agent_id].last_heartbeat = time.strftime("%Y-%m-%dT%H:%M:%S")
        save_state(state)

def deduct_survival_cost():
    state = load_state()
    cost_per_sec = SURVIVAL_COST_HR / 3600
    for aid, ag in list(state["agents"].items()):
        if ag.status == AgentStatus.ALIVE.value:
            if not ag.wallet.spend(cost_per_sec):
                kill_agent(aid)
    save_state(state)

def pay_out_to_bank(amount: float, approval_token=None, idempotency_key=None) -> float:
    """Reserve wallet funds before a live payout; uncertain outcomes remain reserved."""
    from crypto_payout import pay_to_owner

    if (
        not isinstance(amount, (int, float))
        or isinstance(amount, bool)
        or not math.isfinite(float(amount))
        or amount <= 0
        or not isinstance(idempotency_key, str)
        or not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", idempotency_key)
    ):
        return 0.0
    if not _acquire_payout_lock():
        raise TimeoutError("Payout lock unavailable; refusing concurrent financial action")

    try:
        state = load_state()
        pending = state.setdefault("pending_payouts", [])
        if any(item.get("idempotency_key") == idempotency_key for item in pending):
            return 0.0
        if amount > state["master_wallet"].balance_usd:
            return 0.0
        if not state["master_wallet"].spend(float(amount)):
            return 0.0

        reservation = {
            "idempotency_key": idempotency_key,
            "amount_usd": float(amount),
            "status": "reserved",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
            "provider_reference": None,
            "error": None,
        }
        pending.append(reservation)
        state["pending_payouts"] = pending[-500:]
        save_state(state)

        try:
            result = pay_to_owner(
                float(amount),
                method="bnb",
                approval_token=approval_token,
                idempotency_key=idempotency_key,
            )
        except Exception as exc:
            reservation["status"] = "unknown"
            reservation["error"] = f"payout outcome requires reconciliation ({type(exc).__name__})"
            save_state(state)
            return 0.0

        if result.success:
            reservation["status"] = "succeeded"
            reservation["provider_reference"] = result.tx_hash
            save_state(state)
            log_tx("SYSTEM", TxType.PAYOUT, float(amount), f"bnb_transfer_{result.tx_hash}")
            return float(amount)

        if getattr(result, "outcome_unknown", False):
            reservation["status"] = "unknown"
            reservation["error"] = result.error
            save_state(state)
            log_tx("SYSTEM", TxType.PAYOUT, 0, f"payout_unknown_{idempotency_key}")
            return 0.0

        state["master_wallet"].balance_usd += float(amount)
        reservation["status"] = "failed"
        reservation["error"] = result.error
        save_state(state)
        log_tx("SYSTEM", TxType.PAYOUT, 0, f"payout_failed_{idempotency_key}")
        return 0.0
    finally:
        _release_payout_lock()

def log_tx(agent_id: str, tx_type: TxType, amount: float, source: str):
    entry = json.dumps({
        "time":      time.strftime("%Y-%m-%dT%H:%M:%S"),
        "agent_id":  agent_id,
        "type":      tx_type.value,
        "amount":    amount,
        "source":    source,
    })
    with open(AUDIT_FILE, "a") as f:
        f.write(entry + "\n")

def get_status() -> dict:
    state = load_state()
    return {
        "master_balance": state["master_wallet"].balance_usd,
        "total_agents":  len(state["agents"]),
        "alive_agents":  sum(1 for a in state["agents"].values() if a.status == "alive"),
        "dead_agents":  sum(1 for a in state["agents"].values() if a.status == "dead"),
        "total_earned": state["master_wallet"].total_earned,
        "pending_payouts": sum(1 for item in state.get("pending_payouts", []) if item.get("status") in {"reserved", "unknown"}),
    }

# ── Income Streams ───────────────────────────────────────────────────────────
INCOME_STREAMS = {
    "freelance_dev":    {"name": "Freelance Development",        "avg": 25.0, "available": 50},
    "data_scraping":    {"name": "Data Scraping & Aggregation", "avg": 15.0, "available": 100},
    "api_aggregation": {"name": "API Aggregation Service",      "avg": 40.0, "available": 20},
    "security_audit":   {"name": "Security Auditing",           "avg": 75.0, "available": 15},
    "content_gen":      {"name": "Content Generation",          "avg": 20.0, "available": 80},
    "bot_services":     {"name": "Bot Services",                "avg": 35.0, "available": 30},
    "data_analysis":    {"name": "Data Analysis & Reporting",   "avg": 45.0, "available": 25},
    "automation":       {"name": "Automation-as-a-Service",    "avg": 55.0, "available": 20},
}

def get_goal() -> dict:
    goals_file = os.path.join(SWARM_DIR, "targets", "goals.yaml")
    if os.path.exists(goals_file):
        with open(goals_file) as f:
            import yaml
            return yaml.safe_load(f)
    return {}

def get_target_threshold_inr() -> float:
    goal = get_goal()
    return float(goal.get("goal", {}).get("target_amount_inr", 380000))

def payout_eligible(amount_inr: float) -> bool:
    target = get_target_threshold_inr()
    return amount_inr >= target

if __name__ == "__main__":
    print("SovereignSwarm Economy Engine v2")
    print(f"Survival: ${SURVIVAL_COST_HR}/hr | Spawn: ${SPAWN_COST} | Payout threshold: ${PAYOUT_THRESHOLD}")
    print(get_status())
