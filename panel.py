#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Midxpar Control panel.

Railway-ready web panel for the MIDxCYBERZONE bot. Serves ``index.html``
(``templates/index.html`` if present) and the JSON API the dashboard
frontend expects.

Start it with::

    python panel.py                 # PORT env var (default 8080), host 0.0.0.0

Every path is resolved from ``Path(__file__).resolve().parent`` so the server
works from any working directory.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

HOST = "0.0.0.0"
PORT = int(os.environ.get("PORT", "8080"))

TEMPLATE_DIR = BASE_DIR / "templates"
INDEX_FILE = TEMPLATE_DIR / "index.html"
if not INDEX_FILE.exists():
    INDEX_FILE = BASE_DIR / "index.html"

ACCOUNTS_TXT_FILE = BASE_DIR / "accounts.txt"
ACCOUNTS_FILE = BASE_DIR / "accounts.json"
TOKEN_CACHE_FILE = BASE_DIR / "token_cache.json"
DEVICES_FILE = BASE_DIR / "devices.json"
GLORY_FILE = BASE_DIR / "glory.json"
CLAN_STATE_FILE = BASE_DIR / "clan_state.json"
RUNTIME_DIR = BASE_DIR / "runtime"
LOG_DIR = RUNTIME_DIR / "logs"

ACCOUNTS_PER_GUILD = int(os.environ.get("ACCOUNTS_PER_GUILD", "4"))
MAX_LOG_LINES = 800


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def read_json(path: Path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path: Path, data) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except Exception:
        pass


def load_accounts() -> list:
    """Read accounts from accounts.txt first, then accounts.json."""
    accounts = []
    seen = set()
    try:
        if ACCOUNTS_TXT_FILE.exists():
            for raw in ACCOUNTS_TXT_FILE.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                uid = pwd = ""
                for sep in (":", "|", ","):
                    if sep in line:
                        uid, pwd = line.split(sep, 1)
                        break
                if not uid:
                    parts = line.split()
                    if len(parts) >= 2:
                        uid, pwd = parts[0], parts[1]
                uid, pwd = uid.strip(), pwd.strip()
                if uid and pwd and uid not in seen:
                    seen.add(uid)
                    accounts.append({"uid": uid, "password": pwd})
    except Exception:
        pass
    if accounts:
        return accounts
    data = read_json(ACCOUNTS_FILE, [])
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and item.get("uid") and item.get("password"):
                uid = str(item["uid"])
                if uid not in seen:
                    seen.add(uid)
                    accounts.append({"uid": uid, "password": str(item["password"])})
    return accounts


def memory_mb(pid: int | None) -> float:
    if not pid:
        return 0.0
    try:
        with open(f"/proc/{pid}/status", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 1)
    except Exception:
        pass
    return 0.0


def cpu_ticks(pid: int | None) -> int:
    if not pid:
        return 0
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        fields = stat.rsplit(")", 1)[1].split()
        return int(fields[11]) + int(fields[12])
    except Exception:
        return 0


class BotProcess:
    """One child process running all bot workers of a guild."""

    def __init__(self, name: str, guild_id: str, region: str, accounts: list):
        self.name = name
        self.guild_id = guild_id
        self.region = region
        self.accounts = accounts
        self.proc: asyncio.subprocess.Process | None = None
        self.pid: int | None = None
        self.status = "stopped"
        self.started_at = 0.0
        self.restarts = 0
        self.lines: deque = deque(maxlen=MAX_LOG_LINES)
        self.reader_task: asyncio.Task | None = None
        self._last_cpu_tick = 0
        self._last_cpu_time = 0.0
        self.cpu = 0.0
        self.glory_events = 0
        self.last_glory_time = ""

    # ---- runtime helpers -------------------------------------------------
    def glory_state(self) -> dict:
        data = read_json(RUNTIME_DIR / f"{self.name}_glory.json", {})
        if not isinstance(data, dict):
            return {}
        return data

    def refresh_usage(self) -> None:
        if not self.pid:
            self.cpu = 0.0
            return
        tick = cpu_ticks(self.pid)
        stamp = time.time()
        if self._last_cpu_time and tick >= self._last_cpu_tick:
            delta = tick - self._last_cpu_tick
            elapsed = stamp - self._last_cpu_time
            if elapsed > 0:
                self.cpu = round(min(100.0, (delta / os.sysconf("SC_CLK_TCK")) / elapsed * 100.0), 1)
        self._last_cpu_tick = tick
        self._last_cpu_time = stamp

    def as_dict(self) -> dict:
        self.refresh_usage()
        glory = self.glory_state()
        return {
            "name": self.name,
            "guild_id": self.guild_id,
            "region": self.region,
            "status": self.status,
            "pid": self.pid,
            "memory_mb": memory_mb(self.pid),
            "cpu": self.cpu,
            "uptime_s": int(time.time() - self.started_at) if self.started_at else 0,
            "glory_total": int(glory.get("glory") or 0),
            "glory_events": int(glory.get("events") or self.glory_events),
            "last_glory_time": glory.get("updated_at") or self.last_glory_time or "-",
            "accounts_count": len(self.accounts),
            "tokens_count": int(glory.get("tokens") or 0) or len(self.accounts),
            "clan_joins": int(glory.get("clan_joins") or 0),
            "restarts": self.restarts,
        }

    def log_response(self, lines: int, kind: str | None = None) -> list:
        data = list(self.lines)
        if kind and kind != "all":
            data = [ln for ln in data if match_kind(ln, kind)]
        return data[-lines:]


def match_kind(line: str, kind: str) -> bool:
    low = line.lower()
    if kind == "error":
        return "error" in low or "fail" in low or "traceback" in low
    if kind == "success":
        return "✓" in line or "ok" in low or "success" in low
    if kind == "warning":
        return "warn" in low
    if kind == "info":
        return "info" in low or "[login]" in low
    return True


class PanelState:
    def __init__(self):
        self.processes: dict[str, BotProcess] = {}
        self.timers: dict[str, dict] = {}
        self.api_logs: deque = deque(maxlen=250)
        self.gen_job = {
            "running": False,
            "requested": 0,
            "created": 0,
            "error": "",
            "logs": deque(maxlen=MAX_LOG_LINES),
        }
        self.gen_proc: asyncio.subprocess.Process | None = None
        self.gen_reader: asyncio.Task | None = None
        self._gen_before = 0

    # ---- bot lifecycle ---------------------------------------------------
    async def start_process(self, guild_id: str, region: str, name: str | None = None) -> dict:
        guild_id = str(guild_id or "").strip()
        region = str(region or "BD").upper()
        if not guild_id.isdigit():
            return {"ok": False, "error": "Guild UID numeric hona chahiye"}
        name = name or f"guild_{guild_id}"
        existing = self.processes.get(name)
        if existing and existing.status in ("online", "running") and existing.proc and existing.proc.returncode is None:
            # Re-launching the same guild restarts it with fresh workers.
            await self.stop_process(name)

        accounts = load_accounts()
        if not accounts:
            return {"ok": False, "error": "Koi account nahi mila — pehle Generate karein"}

        selected = accounts[-ACCOUNTS_PER_GUILD:]
        obj = BotProcess(name=name, guild_id=guild_id, region=region, accounts=selected)
        previous = self.processes.get(name)
        if previous:
            obj.restarts = previous.restarts + 1

        LOG_DIR.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        cmd = [
            sys.executable,
            str(BASE_DIR / "panel.py"),
            "--worker",
            "--name",
            name,
            "--guild",
            guild_id,
            "--region",
            region,
        ]
        try:
            obj.proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=str(BASE_DIR),
                env=env,
            )
        except Exception as exc:
            return {"ok": False, "error": f"Launch failed: {exc}"}

        obj.pid = obj.proc.pid
        obj.status = "online"
        obj.started_at = time.time()
        obj._last_cpu_tick = cpu_ticks(obj.pid)
        obj._last_cpu_time = time.time()
        self.processes[name] = obj
        obj.reader_task = asyncio.create_task(self._read_process(obj))
        return {"ok": True, "name": name, "pid": obj.pid, "accounts": len(selected)}

    async def _read_process(self, obj: BotProcess) -> None:
        assert obj.proc is not None and obj.proc.stdout is not None
        log_path = LOG_DIR / f"{obj.name}.log"
        try:
            with open(log_path, "a", encoding="utf-8", errors="replace") as log_file:
                while True:
                    raw = await obj.proc.stdout.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").rstrip()
                    if not line:
                        continue
                    obj.lines.append(line)
                    log_file.write(f"{now_str()} {line}\n")
                    log_file.flush()
        except Exception:
            pass
        try:
            await obj.proc.wait()
        except Exception:
            pass
        if obj.status != "deleted":
            obj.status = "stopped"
        obj.pid = None
        obj.refresh_glory()

    async def stop_process(self, name: str, keep: bool = True) -> dict:
        obj = self.processes.get(name)
        if not obj:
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
        if not keep:
            obj.status = "deleted"
            self.processes.pop(name, None)
            self.timers.pop(name, None)
        return {"ok": True, "name": name}

    async def delete_process(self, name: str) -> dict:
        return await self.stop_process(name, keep=False)

    async def reuse_process(self, name: str, region: str | None, guild_id: str | None) -> dict:
        obj = self.processes.get(name)
        guild = str(guild_id or (obj.guild_id if obj else "") or "")
        reg = str(region or (obj.region if obj else "BD") or "BD")
        if not guild.isdigit():
            return {"ok": False, "error": "Guild UID missing"}
        accounts = load_accounts()
        if not accounts:
            return {"ok": False, "error": "No accounts saved"}
        res = await self.start_process(guild, reg, name=name)
        if res.get("ok"):
            res["reused_accounts"] = len(accounts[-ACCOUNTS_PER_GUILD:])
        return res

    # ---- account generation ---------------------------------------------
    async def start_generation(self, count: int, region: str, prefix: str) -> dict:
        if self.gen_proc and self.gen_proc.returncode is None:
            return {"ok": False, "error": "Generation already running"}
        count = max(1, min(200, int(count or 4)))
        region = str(region or "BD").upper()
        prefix = str(prefix or "YDVxCH_")
        self._gen_before = len(load_accounts())
        self.gen_job.update({
            "running": True,
            "requested": count,
            "error": "",
        })
        self.gen_job["logs"].clear()
        cmd = [
            sys.executable,
            str(BASE_DIR / "panel.py"),
            "--generate",
            "--count",
            str(count),
            "--region",
            region,
            "--prefix",
            prefix,
        ]
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        try:
            self.gen_proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=str(BASE_DIR),
                env=env,
            )
        except Exception as exc:
            self.gen_job.update({"running": False, "error": str(exc)})
            return {"ok": False, "error": f"Generate failed: {exc}"}
        self.gen_reader = asyncio.create_task(self._read_generation())
        return {"ok": True}

    async def _read_generation(self) -> None:
        proc = self.gen_proc
        if not proc or not proc.stdout:
            return
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                self.gen_job["logs"].append(line)
        try:
            await proc.wait()
        except Exception:
            pass
        created = max(0, len(load_accounts()) - self._gen_before)
        self.gen_job.update({
            "running": False,
            "created": created,
            "error": "" if proc.returncode == 0 else f"Generator exit code {proc.returncode}",
        })

    # ---- timers ----------------------------------------------------------
    def set_timer(self, proc_name: str, minutes: float) -> dict:
        obj = self.processes.get(proc_name)
        if not obj:
            return {"ok": False, "error": f"Unknown process {proc_name}"}
        try:
            minutes = float(minutes)
        except Exception:
            return {"ok": False, "error": "Invalid minutes"}
        if minutes <= 0:
            return {"ok": False, "error": "Minutes must be > 0"}
        self.timers[proc_name] = {
            "proc_name": proc_name,
            "guild_id": obj.guild_id,
            "ends_at": time.time() + minutes * 60,
            "minutes": minutes,
            "last_action": f"set for {minutes:g} min",
            "last_action_at": now_str(),
        }
        return {"ok": True}

    def cancel_timer(self, proc_name: str) -> dict:
        if proc_name in self.timers:
            self.timers.pop(proc_name, None)
            return {"ok": True}
        return {"ok": False, "error": "Timer not found"}

    def timers_view(self) -> list:
        out = []
        stamp = time.time()
        for name, timer in self.timers.items():
            remaining = timer["ends_at"] - stamp
            out.append({
                "proc_name": name,
                "guild_id": timer.get("guild_id", ""),
                "active": remaining > 0,
                "remaining_sec": max(0, int(remaining)),
                "last_action": timer.get("last_action", ""),
                "last_action_at": timer.get("last_action_at", ""),
            })
        return out

    async def timer_loop(self) -> None:
        while True:
            try:
                stamp = time.time()
                for name, timer in list(self.timers.items()):
                    if timer["ends_at"] > stamp:
                        continue
                    obj = self.processes.get(name)
                    if obj and obj.status == "running" and obj.proc and obj.proc.returncode is None:
                        await self.stop_process(name)
                        timer["last_action"] = "timer expired - stopped"
                    else:
                        timer["last_action"] = "timer expired"
                    timer["last_action_at"] = now_str()
                    timer["ends_at"] = stamp  # keep row visible as done
            except Exception:
                pass
            await asyncio.sleep(1)

    # ---- state -----------------------------------------------------------
    def tokens(self) -> list:
        cache = read_json(TOKEN_CACHE_FILE, {})
        out = []
        if isinstance(cache, dict):
            for uid, entry in cache.items():
                if not isinstance(entry, dict):
                    continue
                out.append({
                    "uid": str(uid),
                    "nickname": entry.get("nickname") or "-",
                    "region": entry.get("region") or "-",
                    "level": entry.get("level") or "-",
                    "exp": entry.get("exp") or "-",
                    "account_id": entry.get("account_id") or "-",
                })
        return out

    def clan_uids(self) -> list:
        data = read_json(CLAN_STATE_FILE, {})
        if isinstance(data, dict):
            return [str(k) for k in data.keys()]
        if isinstance(data, list):
            return [str(x) for x in data]
        return []

    def state_payload(self) -> dict:
        procs = [p.as_dict() for p in self.processes.values()]
        running = [p for p in self.processes.values() if p.status == "running"]
        glory = read_json(GLORY_FILE, {})
        glory_total = int(glory.get("glory") or 0) if isinstance(glory, dict) else 0
        last_glory = glory.get("updated_at") if isinstance(glory, dict) else "-"
        devices = read_json(DEVICES_FILE, {})
        active = running[0] if running else (procs[0] if procs else None)

        if active:
            pm2 = {
                "status": active.get("status", "stopped"),
                "pm_id": 0,
                "pid": active.get("pid"),
                "cpu": active.get("cpu", 0),
                "memory_mb": active.get("memory_mb", 0),
                "uptime_s": active.get("uptime_s", 0),
                "restarts": active.get("restarts", 0),
            }
        else:
            pm2 = {
                "status": "stopped",
                "pm_id": 0,
                "pid": None,
                "cpu": 0,
                "memory_mb": 0,
                "uptime_s": 0,
                "restarts": 0,
            }

        return {
            "accounts": load_accounts(),
            "processes": procs,
            "pm2": pm2,
            "devices_count": len(devices) if isinstance(devices, (dict, list)) else 0,
            "tokens": self.tokens(),
            "clan_uids": self.clan_uids(),
            "total_glory": glory_total,
            "last_glory_time": last_glory or "-",
            "gen_job": {
                "running": bool(self.gen_job["running"]),
                "requested": self.gen_job["requested"],
                "created": self.gen_job["created"],
                "error": self.gen_job["error"],
                "logs": list(self.gen_job["logs"])[-60:],
            },
            "server_time": now_str(),
        }

    def all_logs(self, kind: str | None = None, lines: int = 200) -> list:
        merged = []
        for obj in self.processes.values():
            merged.extend(obj.lines)
        if not merged:
            merged = list(self.gen_job["logs"])
        if kind and kind != "all":
            merged = [ln for ln in merged if match_kind(ln, kind)]
        return merged[-lines:]


STATE = PanelState()


# ---------------------------------------------------------------------------
# Worker / generator subprocess modes
# ---------------------------------------------------------------------------
def run_worker(name: str, guild: str, region: str) -> int:
    import main3  # heavy import, only inside the child

    accounts = main3.load_accounts()[-ACCOUNTS_PER_GUILD:]
    if not accounts:
        print("[PANEL] No accounts available for worker - stopping", flush=True)
        return 1

    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    glory_path = RUNTIME_DIR / f"{name}_glory.json"

    def dump_glory(current: int, events: int) -> None:
        try:
            write_json(glory_path, {
                "glory": current,
                "events": events,
                "tokens": len(accounts),
                "clan_joins": 0,
                "updated_at": datetime.now().strftime("%H:%M:%S"),
            })
        except Exception:
            pass

    async def _glory_writer() -> None:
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

    async def _main() -> None:
        print(f"[PANEL] Worker {name} | guild={guild} region={region} accounts={len(accounts)}", flush=True)
        tasks = [
            asyncio.create_task(
                main3.account_loop_guest(
                    acc["uid"],
                    acc["password"],
                    region_override=region,
                    clan_override=guild,
                    group_id=name,
                )
            )
            for acc in accounts
        ]
        tasks.append(asyncio.create_task(_glory_writer()))
        await asyncio.gather(*tasks)

    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
    return 0


def run_generator(count: int, region: str, prefix: str) -> int:
    import main3

    main3.GEN_NAME_PREFIX = prefix
    try:
        created = asyncio.run(main3.auto_generate_accounts(count, region=region))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # pragma: no cover - network dependent
        print(f"[PANEL] Generation error: {exc}", flush=True)
        return 1
    return 0 if created else 1


# ---------------------------------------------------------------------------
# HTTP handlers
# ---------------------------------------------------------------------------
from aiohttp import web  # noqa: E402  (import after path setup)


def ok(**extra) -> web.Response:
    payload = {"ok": True}
    payload.update(extra)
    return web.json_response(payload)


def fail(message: str, status: int = 400) -> web.Response:
    return web.json_response({"ok": False, "error": message}, status=status)


async def json_body(request: web.Request) -> dict:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


async def handle_index(request: web.Request) -> web.Response:
    if not INDEX_FILE.exists():
        return web.Response(
            text=f"index.html not found. Looked for:\n{TEMPLATE_DIR / 'index.html'}\n{BASE_DIR / 'index.html'}",
            status=500,
        )
    return web.FileResponse(
        path=str(INDEX_FILE),
        headers={"Cache-Control": "no-store, max-age=0"},
    )


async def handle_state(request: web.Request) -> web.Response:
    response = web.json_response(STATE.state_payload())
    response.headers["Cache-Control"] = "no-store"
    return response


async def handle_timers(request: web.Request) -> web.Response:
    return web.json_response({"timers": STATE.timers_view()})


async def handle_timer_set(request: web.Request) -> web.Response:
    body = await json_body(request)
    return web.json_response(STATE.set_timer(str(body.get("proc_name") or ""), body.get("minutes", 60)))


async def handle_timer_cancel(request: web.Request) -> web.Response:
    body = await json_body(request)
    return web.json_response(STATE.cancel_timer(str(body.get("proc_name") or "")))


async def handle_bot_start(request: web.Request) -> web.Response:
    body = await json_body(request)
    result = await STATE.start_process(str(body.get("guild_id") or ""), str(body.get("region") or "BD"))
    return web.json_response(result)


async def handle_bot_stop(request: web.Request) -> web.Response:
    body = await json_body(request)
    return web.json_response(await STATE.stop_process(str(body.get("name") or "")))


async def handle_bot_delete(request: web.Request) -> web.Response:
    body = await json_body(request)
    return web.json_response(await STATE.delete_process(str(body.get("name") or "")))


async def handle_bot_delete_batch(request: web.Request) -> web.Response:
    body = await json_body(request)
    names = body.get("names") or []
    deleted = []
    for name in names:
        res = await STATE.delete_process(str(name))
        if res.get("ok"):
            deleted.append(str(name))
    return web.json_response({"ok": True, "deleted": deleted})


async def handle_bot_reuse(request: web.Request) -> web.Response:
    body = await json_body(request)
    result = await STATE.reuse_process(
        str(body.get("name") or ""),
        body.get("region"),
        body.get("guild_id"),
    )
    return web.json_response(result)


async def handle_bot_logs(request: web.Request) -> web.Response:
    name = request.match_info.get("name", "")
    obj = STATE.processes.get(name)
    if not obj:
        return web.json_response({"lines": [], "error": f"Unknown process {name}"}, status=404)
    lines = int(request.query.get("lines", "150") or 150)
    kind = request.query.get("type")
    return web.json_response({"lines": obj.log_response(lines, kind)})


async def handle_bots(request: web.Request) -> web.Response:
    return web.json_response({"bots": [p.as_dict() for p in STATE.processes.values()]})


async def handle_logs(request: web.Request) -> web.Response:
    lines = int(request.query.get("lines", "200") or 200)
    kind = request.query.get("type")
    return web.json_response({"lines": STATE.all_logs(kind, lines)})


async def handle_logs_clear(request: web.Request) -> web.Response:
    for obj in STATE.processes.values():
        obj.lines.clear()
    STATE.gen_job["logs"].clear()
    return ok()


async def handle_api_logs(request: web.Request) -> web.Response:
    return web.json_response({"logs": list(STATE.api_logs)})


async def handle_api_logs_clear(request: web.Request) -> web.Response:
    STATE.api_logs.clear()
    return ok()


async def handle_generate(request: web.Request) -> web.Response:
    body = await json_body(request)
    try:
        count = int(body.get("count") or 4)
    except Exception:
        count = 4
    result = await STATE.start_generation(
        count,
        str(body.get("region") or "BD"),
        str(body.get("prefix") or "YDVxCH_"),
    )
    return web.json_response(result)


async def handle_accounts_export(request: web.Request) -> web.Response:
    accounts = load_accounts()
    body = "\n".join(f"{a['uid']}:{a['password']}" for a in accounts)
    return web.Response(
        text=body or "",
        content_type="text/plain",
        headers={"Content-Disposition": 'attachment; filename="accounts.txt"'},
    )


async def handle_health(request: web.Request) -> web.Response:
    return web.json_response({
        "ok": True,
        "status": "healthy",
        "processes": len(STATE.processes),
        "panel": str(BASE_DIR),
    })


@web.middleware
async def api_log_middleware(request: web.Request, handler):
    if not request.path.startswith("/api"):
        return await handler(request)
    payload = {}
    if request.method in ("POST", "PUT", "PATCH"):
        try:
            raw = await request.text()
            if raw:
                try:
                    payload = json.loads(raw)
                except Exception:
                    payload = {"raw": raw[:200]}
        except Exception:
            payload = {}
    try:
        response = await handler(request)
    except Exception as exc:
        response = web.json_response({"ok": False, "error": str(exc)}, status=500)
    STATE.api_logs.append({
        "time": datetime.now().strftime("%H:%M:%S"),
        "method": request.method,
        "path": request.path,
        "ip": request.remote or "-",
        "payload": payload,
        "status": response.status,
        "ok": 200 <= response.status < 400,
    })
    return response


def build_app() -> web.Application:
    app = web.Application(middlewares=[api_log_middleware])
    app.router.add_get("/", handle_index)
    app.router.add_get("/index.html", handle_index)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/healthz", handle_health)
    app.router.add_get("/api/state", handle_state)
    app.router.add_get("/api/timers", handle_timers)
    app.router.add_post("/api/timers/set", handle_timer_set)
    app.router.add_post("/api/timers/cancel", handle_timer_cancel)
    app.router.add_post("/api/v1/bot/start", handle_bot_start)
    app.router.add_post("/api/v1/bot/stop", handle_bot_stop)
    app.router.add_post("/api/v1/bot/delete", handle_bot_delete)
    app.router.add_post("/api/v1/bot/delete-batch", handle_bot_delete_batch)
    app.router.add_post("/api/v1/bot/reuse", handle_bot_reuse)
    app.router.add_get("/api/v1/bot/{name}/logs", handle_bot_logs)
    app.router.add_get("/api/v1/bots", handle_bots)
    app.router.add_get("/api/logs", handle_logs)
    app.router.add_post("/api/logs/clear", handle_logs_clear)
    app.router.add_get("/api/v1/logs/requests", handle_api_logs)
    app.router.add_post("/api/v1/logs/requests/clear", handle_api_logs_clear)
    app.router.add_post("/api/accounts/generate", handle_generate)
    app.router.add_get("/api/accounts/export", handle_accounts_export)
    return app


async def serve() -> None:
    TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    app = build_app()
    app["shutdown_timer"] = asyncio.create_task(STATE.timer_loop())

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, HOST, PORT)
    await site.start()
    print(f"[PANEL] Midxpar Control listening on http://{HOST}:{PORT}", flush=True)
    print(f"[PANEL] Serving {INDEX_FILE}", flush=True)
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await runner.cleanup()
        for obj in list(STATE.processes.values()):
            await STATE.stop_process(obj.name)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Midxpar Control panel")
    parser.add_argument("--worker", action="store_true", help="run one guild bot worker")
    parser.add_argument("--generate", action="store_true", help="generate guest accounts")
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
