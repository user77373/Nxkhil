#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Modern premium control panel for the MIDxCYBERZONE bot.

Railway-ready: reads PORT, resolves all paths from Path(__file__).resolve().parent.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import sqlite3
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
HARDIK_DIR = BASE_DIR / "hardik_src"
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
if str(HARDIK_DIR) not in sys.path:
    sys.path.insert(0, str(HARDIK_DIR))

HOST = "0.0.0.0"
PORT = int(os.environ.get("PORT", "8080"))

TEMPLATE_DIR = BASE_DIR / "templates"
INDEX_FILE = TEMPLATE_DIR / "index.html"
if not INDEX_FILE.exists():
    INDEX_FILE = BASE_DIR / "index.html"

# Persistent data dir: use Railway volume mount if present, else local BASE_DIR
DATA_DIR = Path(os.environ.get("DATA_DIR") or os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or str(BASE_DIR))
DATA_DIR.mkdir(parents=True, exist_ok=True)
RUNTIME_DIR = DATA_DIR / "runtime"
LOG_DIR = RUNTIME_DIR / "logs"
DB_FILE = DATA_DIR / "panel.db"

ACCOUNTS_PER_GUILD = int(os.environ.get("ACCOUNTS_PER_GUILD", "4"))
MAX_LOG_LINES = 800
SESSION_TTL = 60 * 60 * 24 * 7


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def base_url() -> str:
    return (os.environ.get("FAMPAY_BASE_URL") or "").strip()


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
def db_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_FILE))
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = db_conn()
    c = conn.cursor()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        is_admin INTEGER DEFAULT 0,
        created_at TEXT
    );
    CREATE TABLE IF NOT EXISTS sessions (
        token TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        expires_at REAL NOT NULL,
        FOREIGN KEY(user_id) REFERENCES users(id)
    );
    CREATE TABLE IF NOT EXISTS wallets (
        user_id INTEGER PRIMARY KEY,
        balance REAL DEFAULT 0,
        FOREIGN KEY(user_id) REFERENCES users(id)
    );
    CREATE TABLE IF NOT EXISTS launches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        guild_id TEXT NOT NULL,
        region TEXT DEFAULT 'BD',
        status TEXT DEFAULT 'running',
        start_time TEXT,
        end_time TEXT,
        duration_s INTEGER DEFAULT 0,
        accounts INTEGER DEFAULT 0,
        pid INTEGER,
        FOREIGN KEY(user_id) REFERENCES users(id)
    );
    CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        order_id TEXT NOT NULL,
        amount REAL NOT NULL,
        status TEXT DEFAULT 'pending',
        utr TEXT,
        created_at TEXT,
        credited INTEGER DEFAULT 0,
        FOREIGN KEY(user_id) REFERENCES users(id)
    );
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    );
    """)
    defaults = {
        "fampay_base_url": "https://famgateway.in",
        "fampay_api_key": "",
        "fampay_gmail": "",
        "fampay_upi": "",
        "launch_price": "10",
        "credit_rate": "1",
    }
    for k, v in defaults.items():
        c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))
    # old FamGateway domain is dead: move saved value to the live domain
    c.execute("UPDATE settings SET value=? WHERE key='fampay_base_url' AND value LIKE '%aryanispe.in%'", ("https://famgateway.in",))
    conn.commit()
    # promote first user? handled on register if no admin exists
    conn.close()


def get_setting(key: str, default: str = "") -> str:
    conn = db_conn()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    conn = db_conn()
    conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    conn.commit()
    conn.close()


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    h = hashlib.sha256((salt + pw).encode()).hexdigest()
    return f"{salt}:{h}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        salt, h = stored.split(":", 1)
        return hashlib.sha256((salt + pw).encode()).hexdigest() == h
    except Exception:
        return False


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    conn = db_conn()
    conn.execute("INSERT INTO sessions (token, user_id, expires_at) VALUES (?,?,?)",
                 (token, user_id, time.time() + SESSION_TTL))
    conn.commit()
    conn.close()
    return token


def get_user_from_token(token: str):
    if not token:
        return None
    conn = db_conn()
    row = conn.execute(
        "SELECT u.id, u.username, u.is_admin FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.expires_at>?",
        (token, time.time())).fetchone()
    conn.close()
    if not row:
        return None
    return {"id": row["id"], "username": row["username"], "is_admin": bool(row["is_admin"])}


def get_wallet(user_id: int) -> float:
    conn = db_conn()
    row = conn.execute("SELECT balance FROM wallets WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        conn.execute("INSERT INTO wallets (user_id, balance) VALUES (?,0)", (user_id,))
        conn.commit()
        conn.close()
        return 0.0
    bal = float(row["balance"])
    conn.close()
    return bal


def credit_wallet(user_id: int, amount: float) -> float:
    conn = db_conn()
    row = conn.execute("SELECT balance FROM wallets WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        conn.execute("INSERT INTO wallets (user_id, balance) VALUES (?,?)", (user_id, amount))
    else:
        conn.execute("UPDATE wallets SET balance=balance+? WHERE user_id=?", (amount, user_id))
    conn.commit()
    new = conn.execute("SELECT balance FROM wallets WHERE user_id=?", (user_id,)).fetchone()["balance"]
    conn.close()
    return float(new)


def debit_wallet(user_id: int, amount: float) -> bool:
    conn = db_conn()
    row = conn.execute("SELECT balance FROM wallets WHERE user_id=?", (user_id,)).fetchone()
    if not row or float(row["balance"]) < amount:
        conn.close()
        return False
    conn.execute("UPDATE wallets SET balance=balance-? WHERE user_id=?", (amount, user_id))
    conn.commit()
    conn.close()
    return True


# ---------------------------------------------------------------------------
# Bot process management
# ---------------------------------------------------------------------------
from collections import deque as _deque


# ---------------------------------------------------------------------------
# Bot module helpers (accounts are kept on the persistent volume)
# ---------------------------------------------------------------------------
def prepare_main3():
    """Import the bot module and point its data files at DATA_DIR."""
    import main3
    main3.ACCOUNTS_TXT_FILE = str(DATA_DIR / "accounts.txt")
    main3.ACCOUNTS_FILE = str(DATA_DIR / "accounts.json")
    main3.CLAN_STATE_FILE = str(DATA_DIR / "clan_state.json")
    return main3


def load_bot_accounts() -> list:
    try:
        main3 = prepare_main3()
        return list(main3.load_accounts() or [])
    except Exception as exc:
        print(f"[PANEL] account load failed: {exc}", flush=True)
        return []


async def generate_bot_accounts(count: int, region: str) -> int:
    """Create new guest accounts. Returns how many were saved."""
    try:
        main3 = prepare_main3()
        created = await main3.auto_generate_accounts(count, region=region)
        return int(created or 0)
    except Exception as exc:
        print(f"[PANEL] account generation failed: {exc}", flush=True)
        return 0


class BotProcess:
    def __init__(self, name, guild_id, region, accounts, user_id):
        self.name = name
        self.guild_id = guild_id
        self.region = region
        self.accounts = accounts
        self.user_id = user_id
        self.proc = None
        self.pid = None
        self.status = "running"
        self.started_at = time.time()
        self.lines = _deque(maxlen=MAX_LOG_LINES)
        self.reader_task = None
        self.launch_id = None

    def as_dict(self):
        return {
            "name": self.name,
            "guild_id": self.guild_id,
            "region": self.region,
            "status": self.status,
            "pid": self.pid,
            "accounts_count": len(self.accounts),
            "uptime_s": int(time.time() - self.started_at) if self.started_at else 0,
            "start_time": datetime.fromtimestamp(self.started_at).strftime("%Y-%m-%d %H:%M:%S"),
        }


class PanelState:
    def __init__(self):
        self.processes: dict[str, BotProcess] = {}
        self.jobs: dict[str, dict] = {}
        self.job_tasks: dict[str, object] = {}

    def job_status(self, name: str) -> dict:
        return self.jobs.get(name) or {}

    async def start_process(self, user_id, guild_id, region="BD") -> dict:
        """Start the launch flow: accounts first, then guild join, then success."""
        guild_id = str(guild_id or "").strip()
        if not guild_id.isdigit():
            return {"ok": False, "error": "Guild UID numeric hona chahiye"}
        region = str(region or "BD").upper()
        name = f"u{user_id}_g{guild_id}"
        running_job = self.jobs.get(name)
        if running_job and not running_job.get("done"):
            return {"ok": True, "name": name, "stage": running_job.get("stage"),
                    "message": running_job.get("message")}
        existing = self.processes.get(name)
        if existing and existing.status == "running" and existing.proc and existing.proc.returncode is None:
            await self.stop_process(name)
        job = {"name": name, "guild_id": guild_id, "stage": "checking",
               "message": "Accounts check ho rahe hain...", "ok": False,
               "done": False, "error": "", "accounts": 0, "started_at": now_str()}
        self.jobs[name] = job
        self.job_tasks[name] = asyncio.create_task(
            self._launch_flow(user_id, name, guild_id, region, job))
        return {"ok": True, "name": name, "stage": job["stage"], "message": job["message"]}

    async def _launch_flow(self, user_id, name, guild_id, region, job):
        try:
            accounts = load_bot_accounts()
            if len(accounts) < ACCOUNTS_PER_GUILD:
                need = ACCOUNTS_PER_GUILD - len(accounts)
                job.update(stage="accounts",
                           message=f"{need} account bana rahe hain... ismein 1-3 minute lag sakte hain")
                await generate_bot_accounts(need, region)
                accounts = load_bot_accounts()
            if len(accounts) < ACCOUNTS_PER_GUILD:
                job.update(stage="error", done=True, message="Accounts nahi ban paye",
                           error=f"Accounts nahi ban paye ({len(accounts)}/{ACCOUNTS_PER_GUILD}). Thodi der baad try karein.")
                return
            price = float(get_setting("launch_price", "10") or 10)
            if not debit_wallet(user_id, price):
                job.update(stage="error", done=True, message="Balance kam hai",
                           error=f"Balance kam hai. Launch price ₹{price:g}.")
                return
            selected = accounts[-ACCOUNTS_PER_GUILD:]
            job.update(accounts=len(selected), stage="joining",
                       message=f"{len(selected)} accounts ready. Guild {guild_id} me join ho rahe hain...")
            obj = await self._spawn_worker(user_id, name, guild_id, region, selected)
            if obj is None:
                job.update(stage="error", done=True, message="Bot start nahi hua",
                           error=job.get("error") or "Bot start nahi hua.")
                return
            joined = await self._wait_for_join(obj)
            if joined:
                job.update(stage="success", done=True, ok=True,
                           message=f"Success! {len(selected)} accounts guild {guild_id} me join ho gaye.")
            else:
                job.update(stage="timeout", done=True, message="Join confirm nahi hua",
                           error="Accounts ready hain, par guild join confirm nahi hua. Bot logs dekhein.")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            job.update(stage="error", done=True, message="Error", error=f"Error: {exc}")
        finally:
            self.job_tasks.pop(name, None)

    async def _spawn_worker(self, user_id, name, guild_id, region, selected):
        obj = BotProcess(name=name, guild_id=guild_id, region=region, accounts=selected, user_id=user_id)
        conn = db_conn()
        cur = conn.execute(
            "INSERT INTO launches (user_id, name, guild_id, region, status, start_time, accounts) VALUES (?,?,?,?,?,?,?)",
            (user_id, name, guild_id, region, "running", now_str(), len(selected)))
        obj.launch_id = cur.lastrowid
        conn.commit()
        conn.close()

        LOG_DIR.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        cmd = [sys.executable, str(BASE_DIR / "panel.py"), "--worker", "--name", name, "--guild", guild_id, "--region", region]
        try:
            obj.proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                cwd=str(BASE_DIR), env=env)
        except Exception as exc:
            self._update_launch(obj.launch_id, "failed", None)
            self.jobs.get(name, {})["error"] = f"Launch failed: {exc}"
            return None
        obj.pid = obj.proc.pid
        self.processes[name] = obj
        obj.reader_task = asyncio.create_task(self._read_process(obj))
        return obj

    async def _wait_for_join(self, obj, timeout: int = 180) -> bool:
        markers = ("[clan] join request sent", "already in a clan", "already in clan (saved)")
        deadline = time.time() + timeout
        seen = 0
        while time.time() < deadline:
            lines = list(obj.lines)
            for line in lines[seen:]:
                low = line.lower()
                if any(marker in low for marker in markers):
                    return True
                if "[banned]" in low or "login failed" in low:
                    return False
            seen = len(lines)
            if obj.proc is None or obj.proc.returncode is not None:
                return False
            await asyncio.sleep(2)
        return False

    async def _read_process(self, obj: BotProcess):
        assert obj.proc is not None and obj.proc.stdout is not None
        log_path = LOG_DIR / f"{obj.name}.log"
        try:
            with open(log_path, "a", encoding="utf-8", errors="replace") as lf:
                while True:
                    raw = await obj.proc.stdout.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").rstrip()
                    if not line:
                        continue
                    obj.lines.append(line)
                    lf.write(f"{now_str()} {line}\n")
                    lf.flush()
        except Exception:
            pass
        try:
            await obj.proc.wait()
        except Exception:
            pass
        if obj.status != "deleted":
            obj.status = "completed" if (obj.proc and obj.proc.returncode == 0) else "stopped"
        obj.pid = None
        end = now_str()
        dur = int(time.time() - obj.started_at)
        self._update_launch(obj.launch_id, obj.status, end, dur)

    def _update_launch(self, launch_id, status, end_time, duration=None):
        if not launch_id:
            return
        conn = db_conn()
        if end_time:
            conn.execute("UPDATE launches SET status=?, end_time=?, duration_s=? WHERE id=?",
                         (status, end_time, duration or 0, launch_id))
        else:
            conn.execute("UPDATE launches SET status=? WHERE id=?", (status, launch_id))
        conn.commit()
        conn.close()

    async def stop_process(self, name: str) -> dict:
        obj = self.processes.get(name)
        if not obj:
            # maybe already removed; update db
            return {"ok": False, "error": f"Unknown process {name}"}
        obj.status = "stopped"
        proc = obj.proc
        if proc and proc.returncode is None:
            try:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=8)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
            except Exception:
                pass
        obj.proc = None
        obj.pid = None
        end = now_str()
        dur = int(time.time() - obj.started_at)
        self._update_launch(obj.launch_id, "stopped", end, dur)
        return {"ok": True, "name": name}

    def list_launches(self, user_id: int) -> list:
        conn = db_conn()
        rows = conn.execute(
            "SELECT id, guild_id, status, start_time, end_time, duration_s, accounts FROM launches WHERE user_id=? ORDER BY id DESC LIMIT 50",
            (user_id,)).fetchall()
        conn.close()
        out = []
        for r in rows:
            # if running process still alive, status running
            name = None
            for n, p in self.processes.items():
                if p.launch_id == r["id"]:
                    name = n
                    if p.status == "running" and p.proc and p.proc.returncode is None:
                        st = "running"
                    else:
                        st = p.status
                    break
            else:
                st = r["status"]
            dur = r["duration_s"] or 0
            if st == "running":
                # compute live duration
                pass
            out.append({
                "id": r["id"],
                "guild_id": r["guild_id"],
                "status": st,
                "start_time": r["start_time"],
                "end_time": r["end_time"] or "-",
                "duration_s": dur,
                "accounts": r["accounts"],
            })
        return out

    def is_running(self, user_id, guild_id):
        name = f"u{user_id}_g{guild_id}"
        obj = self.processes.get(name)
        return bool(obj and obj.status == "running" and obj.proc and obj.proc.returncode is None)


STATE = PanelState()


# ---------------------------------------------------------------------------
# FamPay helpers
# ---------------------------------------------------------------------------
import urllib.request
import urllib.error
import urllib.parse

FAMPAY_DEFAULT_BASE = "https://famgateway.in"
FAMPAY_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
_KEY_PREFIXES = (
    "Bearer ", "bearer ", "X-Api-Key:", "x-api-key:", "X-API-KEY:",
    "x-api-key=", "api_key=", "API_KEY=",
)


def clean_fampay_key(raw) -> str:
    """Normalize an API key pasted from a dashboard or a message."""
    value = str(raw or "").strip().strip('"\'`')
    changed = True
    while changed:
        changed = False
        for prefix in _KEY_PREFIXES:
            if value.startswith(prefix):
                value = value[len(prefix):].strip().strip('"\'`')
                changed = True
                break
    return value


def fampay_api_key() -> str:
    """DB key first, then environment variable."""
    stored = get_setting("fampay_api_key", "")
    env_key = os.environ.get("FAMGATEWAY_API_KEY") or os.environ.get("FAMPAY_API_KEY") or ""
    return clean_fampay_key(stored or env_key)


def fampay_base() -> str:
    b = (get_setting("fampay_base_url", FAMPAY_DEFAULT_BASE) or "").strip().rstrip("/")
    if not b or "aryanispe.in" in b:
        b = FAMPAY_DEFAULT_BASE
    if not b.lower().startswith("http"):
        b = "https://" + b
    return b


def _fampay_abs(url) -> str:
    """Make a returned QR/checkout link absolute."""
    url = str(url or "").strip()
    if url.startswith("//"):
        return "https:" + url
    if url and not url.lower().startswith("http"):
        return fampay_base() + "/" + url.lstrip("/")
    return url


def _fampay_nested(data) -> dict:
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        return data["data"]
    return data if isinstance(data, dict) else {}


def _fampay_status(data) -> str:
    if not isinstance(data, dict):
        return ""
    nested = _fampay_nested(data)
    raw = (data.get("status") or nested.get("status")
           or data.get("payment_status") or nested.get("payment_status"))
    return str(raw or "").strip().lower()


def _fampay_message(data, http_status: int) -> str:
    if isinstance(data, dict):
        nested = _fampay_nested(data)
        msg = data.get("message") or data.get("error") or nested.get("message")
        if msg:
            return str(msg)
    if http_status == 401:
        return "FamGateway ne API key reject ki (HTTP 401). Admin Settings me FamGateway dashboard ki active API Key dalein."
    if http_status == 403:
        return "FamGateway account ya API access blocked hai (HTTP 403)."
    if http_status == 404:
        return "FamGateway endpoint ya order nahi mila (HTTP 404). Base URL check karein."
    if http_status == 408:
        return "FamGateway payment session expire ho gaya (HTTP 408)."
    if http_status == 429:
        return "FamGateway rate limit. Kuch second baad try karein (HTTP 429)."
    return "FamGateway HTTP %s." % http_status


def _fampay_request(method: str, path: str, api_key: str, json_payload=None, params=None, timeout: int = 20):
    """Call FamGateway. Try header, bearer, body and query auth; retry only on 401."""
    api_key = clean_fampay_key(api_key)
    url = path if path.lower().startswith("http") else fampay_base() + path
    # Cloudflare (error 1010) blocks the default python-urllib user agent
    base_headers = {"Accept": "application/json", "User-Agent": FAMPAY_UA}
    if json_payload is not None:
        base_headers["Content-Type"] = "application/json"
    query = dict(params or {})
    attempts = [
        ("header", {**base_headers, "X-Api-Key": api_key}, json_payload, dict(query)),
        ("bearer", {**base_headers, "Authorization": "Bearer " + api_key}, json_payload, dict(query)),
    ]
    if json_payload is not None:
        body_with_key = dict(json_payload)
        body_with_key["api_key"] = api_key
        attempts.append(("body", dict(base_headers), body_with_key, dict(query)))
    query_with_key = dict(query)
    query_with_key["api_key"] = api_key
    attempts.append(("query", dict(base_headers), json_payload, query_with_key))

    last_status, last_data = 0, {}
    saved_401 = None
    for index, (_mode, headers, body, request_params) in enumerate(attempts):
        final_url = url
        if request_params:
            sep = "&" if "?" in final_url else "?"
            final_url = final_url + sep + urllib.parse.urlencode(request_params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(final_url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_text = resp.read().decode()
                status_code = resp.status
        except urllib.error.HTTPError as e:
            try:
                raw_text = e.read().decode()
            except Exception:
                raw_text = ""
            status_code = e.code
        except Exception as e:
            return 0, {"status": "error", "message": "FamGateway connection error: %s" % e}
        try:
            parsed = json.loads(raw_text) if raw_text else {}
        except Exception:
            parsed = {"raw_text": raw_text[:1000]}
        last_status, last_data = status_code, parsed
        if status_code == 401:
            # keep the clear "invalid api_key" answer, a later 403 means nothing
            if saved_401 is None:
                saved_401 = (status_code, parsed)
            continue
        if status_code == 403 and saved_401 is not None:
            continue
        return status_code, parsed
    return saved_401 or (last_status, last_data)


def fampay_create_order(amount: float, customer_name: str = "", customer_phone: str = "",
                        description: str = "Wallet Topup") -> dict:
    api_key = fampay_api_key()
    if not api_key:
        return {"status": "error",
                "message": "FamPay API key set nahi hai. Admin Settings me FamGateway API Key dalein."}
    try:
        amount = round(float(amount), 2)
    except (TypeError, ValueError):
        return {"status": "error", "message": "Amount galat hai."}
    if amount <= 0:
        return {"status": "error", "message": "Amount zero se bada hona chahiye."}
    payload = {
        "amount": amount,
        "customer_name": str(customer_name or "Customer")[:100],
        "customer_phone": str(customer_phone or "")[:20],
        "description": str(description or "Wallet Topup")[:120],
    }
    http_status, data = _fampay_request("POST", "/api/create-order", api_key, json_payload=payload, timeout=20)
    if http_status < 200 or http_status >= 300:
        return {"status": "error", "message": _fampay_message(data, http_status),
                "http_status": http_status, "raw": data}
    if not isinstance(data, dict):
        return {"status": "error", "message": "FamGateway ne galat response diya."}
    result = _fampay_nested(data)
    status = _fampay_status(data)
    if status not in ("success", "created", "pending"):
        return {"status": "error", "message": _fampay_message(data, http_status), "raw": data}
    order_id = result.get("order_id") or result.get("orderId") or data.get("order_id")
    payment_url = result.get("checkout_url") or result.get("payment_url") or result.get("qr_url")
    if not order_id:
        return {"status": "error", "message": "FamGateway ne order_id nahi diya.", "raw": data}
    if not payment_url:
        return {"status": "error", "message": "FamGateway ne QR ya checkout link nahi diya.", "raw": data}
    return {
        "status": "success",
        "order_id": str(order_id),
        "qr_url": _fampay_abs(result.get("qr_url") or ""),
        "checkout_url": _fampay_abs(result.get("checkout_url") or payment_url),
        "payment_url": _fampay_abs(result.get("payment_url") or payment_url),
        "upi_intent": result.get("upi_intent") or "",
        "payable_amount": result.get("payable_amount") or result.get("amount") or amount,
        "raw": data,
    }


def fampay_verify_order(order_id: str) -> dict:
    """Server-side status check from FamGateway."""
    api_key = fampay_api_key()
    order_id = str(order_id or "").strip()
    if not api_key:
        return {"status": "error", "message": "FamPay API key set nahi hai."}
    if not order_id:
        return {"status": "error", "message": "order_id missing hai."}
    http_status, data = _fampay_request("GET", "/api/verify-order.php", api_key,
                                        params={"order_id": order_id}, timeout=15)
    if http_status < 200 or http_status >= 300:
        return {"status": "error", "message": _fampay_message(data, http_status),
                "http_status": http_status, "raw": data}
    if not isinstance(data, dict):
        return {"status": "error", "message": "FamGateway ne galat verify response diya."}
    status = _fampay_status(data)
    nested = _fampay_nested(data)
    if status in ("success", "paid", "completed", "confirmed"):
        return {"status": "success", "data": nested, "raw": data}
    if status in ("pending", "processing", "initiated", "created", "awaiting_payment"):
        return {"status": "pending", "data": nested, "raw": data}
    if status in ("expired", "failed", "cancelled", "canceled", "error", "not_found"):
        return {"status": "expired" if status == "expired" else "failed",
                "message": data.get("message") or status, "raw": data}
    return {"status": "pending", "message": data.get("message") or "Payment abhi confirm nahi hua.", "raw": data}


def fampay_checkout_status(order_id: str) -> dict:
    """Extra status check used as a fallback when verify-order does not answer."""
    base = fampay_base()
    url = "%s/api/checkout-status.php?%s" % (base, urllib.parse.urlencode({"order_id": order_id}))
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": FAMPAY_UA})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode() or "{}")
    except Exception as e:
        return {"status": "error", "message": str(e)}
    if not isinstance(data, dict):
        return {"status": "error", "message": "invalid response"}
    status = _fampay_status(data)
    if status in ("paid", "completed", "confirmed"):
        status = "success"
    elif status not in ("success", "pending", "processing", "initiated", "created",
                        "awaiting_payment", "expired", "failed", "cancelled", "canceled"):
        status = "pending"
    nested = _fampay_nested(data)
    return {"status": status, "utr": data.get("utr") or nested.get("utr"), "raw": data}


# ---------------------------------------------------------------------------
# HTTP handlers
# ---------------------------------------------------------------------------
from aiohttp import web


def ok(**extra):
    payload = {"ok": True}
    payload.update(extra)
    return web.json_response(payload)


def fail(message, status=400):
    return web.json_response({"ok": False, "error": message}, status=status)


async def json_body(request):
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def auth_user(request):
    token = request.cookies.get("session")
    if not token:
        # also allow header
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            token = auth[7:]
    return get_user_from_token(token)


def require_auth(request):
    u = auth_user(request)
    if not u:
        return None
    return u


async def handle_index(request):
    if not INDEX_FILE.exists():
        return web.Response(text="index.html not found", status=500)
    return web.FileResponse(path=str(INDEX_FILE), headers={"Cache-Control": "no-store, max-age=0"})


async def handle_health(request):
    return web.json_response({"ok": True, "status": "healthy"})


# ---- auth ----
async def handle_register(request):
    body = await json_body(request)
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    if len(username) < 3 or len(password) < 4:
        return fail("Username >=3 aur password >=4 chars")
    conn = db_conn()
    # first user becomes admin
    cnt = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
    try:
        conn.execute("INSERT INTO users (username, password_hash, is_admin, created_at) VALUES (?,?,?,?)",
                     (username, hash_password(password), 1 if cnt == 0 else 0, now_str()))
        conn.commit()
        uid = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()["id"]
        conn.execute("INSERT INTO wallets (user_id, balance) VALUES (?,0)", (uid,))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return fail("Username already exists")
    conn.close()
    token = create_session(uid)
    resp = ok(username=username, is_admin=bool(cnt == 0))
    resp.set_cookie("session", token, httponly=True, samesite="Lax", max_age=SESSION_TTL, path="/")
    return resp


async def handle_login(request):
    body = await json_body(request)
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    conn = db_conn()
    row = conn.execute("SELECT id, password_hash, is_admin FROM users WHERE username=?", (username,)).fetchone()
    conn.close()
    if not row or not verify_password(password, row["password_hash"]):
        return fail("Invalid credentials", 401)
    token = create_session(row["id"])
    resp = ok(username=username, is_admin=bool(row["is_admin"]))
    resp.set_cookie("session", token, httponly=True, samesite="Lax", max_age=SESSION_TTL, path="/")
    return resp


async def handle_logout(request):
    token = request.cookies.get("session")
    if token:
        conn = db_conn()
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))
        conn.commit()
        conn.close()
    resp = ok()
    resp.del_cookie("session", path="/")
    return resp


async def handle_me(request):
    u = auth_user(request)
    if not u:
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    bal = get_wallet(u["id"])
    return ok(user=u, balance=bal)


# ---- state ----
async def handle_state(request):
    u = require_auth(request)
    if not u:
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    bal = get_wallet(u["id"])
    launches = STATE.list_launches(u["id"])
    running = [l for l in launches if l["status"] == "running"]
    price = float(get_setting("launch_price", "10") or 10)
    return web.json_response({
        "ok": True,
        "user": u,
        "balance": bal,
        "launch_price": price,
        "launches": launches,
        "running_count": len(running),
        "server_time": now_str(),
    })


# ---- bot launch ----
async def handle_bot_launch(request):
    u = require_auth(request)
    if not u:
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    body = await json_body(request)
    guild_id = str(body.get("guild_id") or "").strip()
    region = str(body.get("region") or "BD")
    price = float(get_setting("launch_price", "10") or 10)
    bal = get_wallet(u["id"])
    if bal < price:
        return web.json_response({"ok": False, "error": f"Insufficient balance. Need {price}, have {bal}. Please add funds first.", "insufficient_balance": True, "launch_price": price, "balance": bal}, status=400)
    if STATE.is_running(u["id"], guild_id):
        return fail("Already running for this guild")
    res = await STATE.start_process(u["id"], guild_id, region)
    return web.json_response(res)


async def handle_bot_launch_status(request):
    u = require_auth(request)
    if not u:
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    name = str(request.query.get("name") or "")
    if not name.startswith(f"u{u['id']}_g"):
        return fail("Not allowed", 403)
    job = STATE.job_status(name)
    if not job:
        return fail("Job not found", 404)
    return ok(job=job)


async def handle_bot_stop(request):
    u = require_auth(request)
    if not u:
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    body = await json_body(request)
    name = str(body.get("name") or "")
    # ensure ownership
    conn = db_conn()
    row = conn.execute("SELECT user_id FROM launches WHERE name=? ORDER BY id DESC LIMIT 1", (name,)).fetchone()
    conn.close()
    if not row or row["user_id"] != u["id"]:
        return fail("Not allowed", 403)
    res = await STATE.stop_process(name)
    return web.json_response(res)


async def handle_launches(request):
    u = require_auth(request)
    if not u:
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    return web.json_response({"launches": STATE.list_launches(u["id"])})


# ---- funds ----
async def handle_fund_create(request):
    u = require_auth(request)
    if not u:
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    body = await json_body(request)
    try:
        amount = float(body.get("amount") or 0)
    except Exception:
        amount = 0
    if amount <= 0:
        return fail("Amount galat hai")
    res = fampay_create_order(amount, u["username"])
    if res.get("status") != "success":
        msg = res.get("message") or res.get("error") or "Order create nahi hua"
        if str(res.get("status")).lower() in ("unauthorized", "forbidden") or "api_key" in str(msg).lower():
            msg = "FamPay API key galat ya missing hai. Admin Settings me sahi API key dalein."
        return fail(msg)
    order_id = res.get("order_id")
    if not order_id:
        return fail("FamGateway ne order_id nahi diya")
    order = {
        "order_id": order_id,
        "qr_url": res.get("qr_url") or "",
        "checkout_url": res.get("checkout_url") or res.get("payment_url") or "",
        "payment_url": res.get("payment_url") or "",
        "upi_intent": res.get("upi_intent") or "",
        "payable_amount": res.get("payable_amount") or amount,
    }
    conn = db_conn()
    conn.execute("INSERT INTO orders (user_id, order_id, amount, status, created_at) VALUES (?,?,?,?,?)",
                 (u["id"], order_id, amount, "pending", now_str()))
    conn.commit()
    conn.close()
    return ok(order=order)


async def handle_fund_status(request):
    u = require_auth(request)
    if not u:
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    order_id = request.query.get("order_id", "")
    conn = db_conn()
    row = conn.execute("SELECT id, amount, credited FROM orders WHERE user_id=? AND order_id=?", (u["id"], order_id)).fetchone()
    if not row:
        conn.close()
        return fail("Order not found", 404)
    credited = bool(row["credited"])
    if credited:
        conn.close()
        return web.json_response({"status": "success", "utr": row["utr"], "credited": True, "order_id": order_id})

    # verify-order is the authority; checkout-status is only a fallback
    v = fampay_verify_order(order_id)
    status = v.get("status") or "pending"
    utr = None
    if status == "error":
        st = fampay_checkout_status(order_id)
        status = st.get("status") or "pending"
        utr = st.get("utr")
        if status in ("success", "paid", "completed", "confirmed"):
            status = "success"
    if status == "success":
        amt = float(row["amount"])
        credit_wallet(u["id"], amt)
        conn.execute("UPDATE orders SET status='success', utr=?, credited=1 WHERE id=?", (utr, row["id"]))
        conn.commit()
        credited = True
    elif status in ("pending", "expired", "failed"):
        conn.execute("UPDATE orders SET status=? WHERE id=?", (status, row["id"]))
        conn.commit()
    conn.close()
    return web.json_response({"status": status, "utr": utr, "credited": credited, "order_id": order_id})


# ---- admin ----
async def handle_admin_settings_get(request):
    u = require_auth(request)
    if not u or not u["is_admin"]:
        return web.json_response({"ok": False, "error": "forbidden"}, status=403)
    keys = ["fampay_base_url", "fampay_api_key", "fampay_gmail", "fampay_upi", "launch_price", "credit_rate"]
    out = {}
    for k in keys:
        out[k] = get_setting(k, "")
    return ok(settings=out)


async def handle_admin_settings_post(request):
    u = require_auth(request)
    if not u or not u["is_admin"]:
        return web.json_response({"ok": False, "error": "forbidden"}, status=403)
    body = await json_body(request)
    settings = body.get("settings", body)
    if not isinstance(settings, dict):
        return fail("invalid")
    for k, v in settings.items():
        key = str(k)
        value = str(v)
        if key == "fampay_api_key":
            value = clean_fampay_key(value)
        set_setting(key, value)
    return ok()


async def handle_admin_users(request):
    u = require_auth(request)
    if not u or not u["is_admin"]:
        return web.json_response({"ok": False, "error": "forbidden"}, status=403)
    conn = db_conn()
    rows = conn.execute("SELECT id, username, is_admin, created_at FROM users ORDER BY id").fetchall()
    conn.close()
    return web.json_response({"users": [dict(r) for r in rows]})


def build_app():
    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/index.html", handle_index)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/healthz", handle_health)
    # auth
    app.router.add_post("/api/auth/register", handle_register)
    app.router.add_post("/api/auth/login", handle_login)
    app.router.add_post("/api/auth/logout", handle_logout)
    app.router.add_get("/api/auth/me", handle_me)
    # state
    app.router.add_get("/api/state", handle_state)
    app.router.add_get("/api/launches", handle_launches)
    app.router.add_post("/api/bot/launch", handle_bot_launch)
    app.router.add_get("/api/bot/launch/status", handle_bot_launch_status)
    app.router.add_post("/api/bot/stop", handle_bot_stop)
    # funds
    app.router.add_post("/api/fund/create-order", handle_fund_create)
    app.router.add_get("/api/fund/status", handle_fund_status)
    # admin
    app.router.add_get("/api/admin/settings", handle_admin_settings_get)
    app.router.add_post("/api/admin/settings", handle_admin_settings_post)
    app.router.add_get("/api/admin/users", handle_admin_users)
    return app


async def serve():
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
    init_db()
    app = build_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, HOST, PORT)
    await site.start()
    print(f"[PANEL] Listening on http://{HOST}:{PORT}", flush=True)
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await runner.cleanup()


def run_worker(name, guild, region):
    try:
        main3 = prepare_main3()
    except Exception as exc:
        print(f"[PANEL] bot module load failed: {exc}", flush=True)
        return 1
    accounts = main3.load_accounts()[-ACCOUNTS_PER_GUILD:]
    if not accounts:
        print("[PANEL] No accounts available for worker - stopping", flush=True)
        return 1
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    glory_path = RUNTIME_DIR / f"{name}_glory.json"

    def dump_glory(current, events):
        try:
            import json as _j
            with open(glory_path, "w") as f:
                _j.dump({"glory": current, "events": events, "tokens": len(accounts),
                         "clan_joins": 0, "updated_at": datetime.now().strftime("%H:%M:%S")}, f)
        except Exception:
            pass

    async def _glory_writer():
        last = int(getattr(main3, "GLORY_COUNT", 0) or 0)
        events = 0
        dump_glory(last, events)
        while True:
            await asyncio.sleep(3)
            count = int(getattr(main3, "GLORY_COUNT", 0) or 0)
            if count > last:
                events += count - last
                last = count
            dump_glory(count, events)

    async def _main():
        print(f"[PANEL] Worker {name} | guild={guild} region={region} accounts={len(accounts)}", flush=True)
        tasks = [asyncio.create_task(main3.account_loop_guest(
            acc["uid"], acc["password"], region_override=region, clan_override=guild, group_id=name))
            for acc in accounts]
        tasks.append(asyncio.create_task(_glory_writer()))
        await asyncio.gather(*tasks)

    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
    return 0


def run_generator(count, region, prefix):
    try:
        main3 = prepare_main3()
    except Exception as exc:
        print(f"[PANEL] bot module load failed: {exc}", flush=True)
        return 1
    main3.GEN_NAME_PREFIX = prefix
    try:
        created = asyncio.run(main3.auto_generate_accounts(count, region=region))
    except Exception as exc:
        print(f"[PANEL] Generation error: {exc}", flush=True)
        return 1
    return 0 if created else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="Control panel")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--generate", action="store_true")
    parser.add_argument("--name", default="")
    parser.add_argument("--guild", default="")
    parser.add_argument("--region", default="BD")
    parser.add_argument("--count", type=int, default=4)
    parser.add_argument("--prefix", default="YDVxCH_")
    args = parser.parse_args(argv)
    if args.worker:
        return run_worker(args.name or f"guild_{args.guild}", args.guild, args.region.upper())
    if args.generate:
        return run_generator(args.count, args.region.upper(), args.prefix)
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
