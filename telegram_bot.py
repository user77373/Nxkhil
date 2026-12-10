"""Telegram bot for NXKHIL.

The bot runs inside the web app (long polling), so the admin only has to
paste the BotFather token in the Admin Panel. Users get two buttons
(Launch Bot, Add Funds). The admin gets full access to users, credits,
prices and fund requests.
"""

import asyncio
import json
import os
import time

import aiohttp

DATA_DIR = os.environ.get("DATA_DIR") or ("/data" if os.path.isdir("/data") else os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.path.join(DATA_DIR, "telegram.json")

DEFAULT_SITE = (os.environ.get("PUBLIC_URL") or "https://nxkhil-production.up.railway.app").rstrip("/")
API_URL = "https://api.telegram.org/bot{token}/{method}"


def _defaults() -> dict:
    return {
        "token": "",
        "enabled": True,
        "admins": [],
        "site_url": DEFAULT_SITE,
        "offset": 0,
        "updated": 0,
    }


def _clean_admins(raw) -> list:
    out = []
    if isinstance(raw, str):
        raw = raw.replace(";", ",").replace(" ", ",").split(",")
    if not isinstance(raw, (list, tuple)):
        return out
    for item in raw:
        try:
            value = int(str(item).strip())
        except (TypeError, ValueError):
            continue
        if value > 0 and value not in out:
            out.append(value)
    return out


def load_config() -> dict:
    cfg = _defaults()
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                cfg.update(saved)
        except Exception:
            pass
    cfg["token"] = str(cfg.get("token") or "").strip()
    cfg["site_url"] = str(cfg.get("site_url") or DEFAULT_SITE).strip().rstrip("/") or DEFAULT_SITE
    cfg["admins"] = _clean_admins(cfg.get("admins"))
    cfg["enabled"] = bool(cfg.get("enabled", True))
    try:
        cfg["offset"] = int(cfg.get("offset") or 0)
    except (TypeError, ValueError):
        cfg["offset"] = 0
    return cfg


def save_config(cfg: dict):
    cfg = dict(cfg)
    cfg["token"] = str(cfg.get("token") or "").strip()
    cfg["site_url"] = str(cfg.get("site_url") or DEFAULT_SITE).strip().rstrip("/") or DEFAULT_SITE
    cfg["admins"] = _clean_admins(cfg.get("admins"))
    cfg["enabled"] = bool(cfg.get("enabled", True))
    cfg["updated"] = time.time()
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def is_admin(uid) -> bool:
    try:
        return int(uid) in set(load_config()["admins"])
    except (TypeError, ValueError):
        return False


def _app():
    """Web app module (imported late to avoid a circular import)."""
    import app as webapp
    return webapp


def _user_keyboard(site: str) -> list:
    return [
        [{"text": "🚀 Launch Bot", "url": f"{site}/dashboard"}],
        [{"text": "💰 Add Funds", "url": f"{site}/dashboard#addfund"}],
        [{"text": "🌐 Website", "url": site}],
    ]


def _admin_keyboard(site: str) -> list:
    return [
        [{"text": "📊 Stats", "callback_data": "stats"}, {"text": "💳 Pending Funds", "callback_data": "funds"}],
        [{"text": "👥 Users", "callback_data": "users"}],
        [{"text": "🚀 Launch Bot", "url": f"{site}/dashboard"}],
        [{"text": "💰 Add Funds", "url": f"{site}/dashboard#addfund"}],
        [{"text": "🛠 Admin Panel", "url": f"{site}/admin-panel"}],
    ]


def _welcome(admin: bool, site: str) -> str:
    if not admin:
        return (
            "🚀 NXKHIL\n\n"
            "Yahan se apna bot launch karo aur credits add karo.\n\n"
            "🚀 Launch Bot — website dashboard kholo\n"
            "💰 Add Funds — UPI ya automatic payment se credits lo\n\n"
            "Apni Telegram ID dekhne ke liye /id bhejo."
        )
    return (
        "🚀 NXKHIL ADMIN\n\n"
        "Aapko pura access hai. Buttons se website chalao.\n\n"
        "Commands:\n"
        "/stats — site stats\n"
        "/users — user list\n"
        "/user <name> — ek user ki detail\n"
        "/add <name> <credits> — credits add\n"
        "/set <name> <credits> — credits set\n"
        "/price <name> <rupees> — user ka price (0 = default)\n"
        "/funds — pending Add Fund requests\n"
        "/approve <id> — fund request approve\n"
        "/reject <id> — fund request reject\n"
        "/notice <text> — website notice bhejo\n"
        "/id — apni Telegram ID"
    )


def _fmt_credits(value) -> str:
    try:
        num = float(value or 0)
    except (TypeError, ValueError):
        return "0"
    if abs(num - round(num)) < 0.005:
        return str(int(round(num)))
    return f"{num:.2f}".rstrip("0").rstrip(".")


def _stats_text() -> str:
    webapp = _app()
    users = webapp.load_users()
    fund = webapp.load_fund()
    accs = list(webapp.bot_state.accounts.values())
    online = 0
    for a in accs:
        if a.get("is_paused"):
            continue
        status = str(a.get("status", "")).upper()
        if any(k in status for k in ("ONLINE", "IN_MATCH", "SEARCHING", "IN_TEAM", "JOINING", "CONNECTING")):
            online += 1
    pending = [r for r in fund.get("requests") or [] if r.get("status") == "pending"]
    credits = round(sum(float(u.get("credits", 0) or 0) for u in users.values()), 2)
    return (
        "📊 NXKHIL Stats\n\n"
        f"👥 Users: {len(users)}\n"
        f"💰 Credits: {_fmt_credits(credits)}\n"
        f"💳 Pending funds: {len(pending)}\n"
        f"🤖 Bots: {len(accs)} (online {online})\n"
        f"🏆 Matches: {webapp.bot_state.total_matches}"
    )


def _users_text(limit: int = 25) -> str:
    webapp = _app()
    users = webapp.load_users()
    fst = webapp.load_fund()["settings"]
    rows = sorted(users.items(), key=lambda kv: kv[1].get("created", 0), reverse=True)[:limit]
    if not rows:
        return "Koi user nahi hai."
    lines = [f"👥 Users ({len(users)} total, latest {len(rows)}):", ""]
    for name, u in rows:
        rate = webapp._user_rate(u, fst)
        tag = " (own price)" if u.get("credit_rate") else ""
        lines.append(f"• {name} — {_fmt_credits(u.get('credits', 0))} credits — Rs {_fmt_credits(rate)}/credit{tag}")
    return "\n".join(lines)


def _user_text(name: str) -> str:
    webapp = _app()
    users = webapp.load_users()
    fst = webapp.load_fund()["settings"]
    name = (name or "").strip().lower()
    u = users.get(name)
    if not u:
        return f"❌ User '{name}' nahi mila."
    rate = webapp._user_rate(u, fst)
    default_rate = webapp._fund_rate(fst)
    admin = " (admin)" if u.get("is_admin") else ""
    return (
        f"👤 {name}{admin}\n\n"
        f"💰 Credits: {_fmt_credits(u.get('credits', 0))}\n"
        f"🏷 Price: Rs {_fmt_credits(rate)} per credit"
        + (" (own price)" if u.get("credit_rate") else f" (default Rs {_fmt_credits(default_rate)})")
        + f"\n🏰 Squads: {len(u.get('guilds') or [])}"
    )


def _funds_text() -> str:
    webapp = _app()
    data = webapp.load_fund()
    pending = [r for r in data.get("requests") or [] if r.get("status") == "pending"]
    pending.sort(key=lambda r: r.get("created", 0), reverse=True)
    if not pending:
        return "✅ Koi pending fund request nahi hai."
    lines = [f"💳 Pending requests ({len(pending)}):", ""]
    for r in pending[:15]:
        lines.append(
            f"• {r.get('username')} — {_fmt_credits(r.get('credits'))} credits — Rs {r.get('amount')}\n"
            f"  UTR {r.get('utr')} · id {r.get('id')}"
        )
    lines.append("\nApprove: /approve <id>\nReject: /reject <id>")
    return "\n".join(lines)


class TelegramBot:
    def __init__(self):
        self.task = None
        self.http = None
        self.running = False
        self.username = ""
        self.error = ""
        self.last_poll = 0
        self.handled = 0
        self._key = None

    def status(self) -> dict:
        return {
            "running": bool(self.running and self.task and not self.task.done()),
            "username": self.username,
            "error": self.error,
            "last_poll": self.last_poll,
            "handled": self.handled,
        }

    async def apply(self):
        cfg = load_config()
        key = (cfg["token"], bool(cfg["enabled"]), tuple(cfg["admins"]), cfg["site_url"])
        if self.task and not self.task.done() and key == self._key:
            return
        await self.stop()
        self._key = key
        if cfg["enabled"] and cfg["token"]:
            self.task = asyncio.create_task(self._run(cfg["token"]))

    async def stop(self):
        task = self.task
        self.task = None
        self.running = False
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if self.http is not None:
            try:
                await self.http.close()
            except Exception:
                pass
            self.http = None

    async def _api(self, token: str, method: str, payload: dict, timeout: int = 20):
        if self.http is None or getattr(self.http, "closed", False):
            self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout + 10))
        try:
            async with self.http.post(API_URL.format(token=token, method=method), json=payload,
                                      timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                data = await resp.json(content_type=None)
                if not isinstance(data, dict):
                    return {"ok": False, "description": f"HTTP {resp.status}"}
                if resp.status == 401:
                    self.error = "Bot token galat hai (Unauthorized)."
                elif resp.status == 409:
                    self.error = "Is token par pehle se koi bot chal raha hai."
                return data
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.error = str(exc)[:200]
            return None

    async def _send(self, token: str, chat_id, text: str, keyboard=None):
        payload = {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True}
        if keyboard:
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        return await self._api(token, "sendMessage", payload)

    async def _run(self, token: str):
        self.running = True
        self.error = ""
        me = await self._api(token, "getMe", {})
        if not me or not me.get("ok"):
            self.error = (me or {}).get("description") or self.error or "Bot token check failed."
            self.running = False
            return
        self.username = str((me.get("result") or {}).get("username") or "")
        self.error = ""
        try:
            while True:
                cfg = load_config()
                if not cfg["enabled"] or cfg["token"] != token:
                    return
                updates = await self._api(
                    token,
                    "getUpdates",
                    {"offset": cfg["offset"] + 1, "timeout": 25, "allowed_updates": ["message", "callback_query"]},
                    timeout=40,
                )
                self.last_poll = time.time()
                if updates is None:
                    await asyncio.sleep(3)
                    continue
                if not updates.get("ok"):
                    self.error = str(updates.get("description") or "getUpdates failed")
                    await asyncio.sleep(5)
                    continue
                self.error = ""
                for upd in updates.get("result") or []:
                    try:
                        await self._on_update(token, upd)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        self.error = str(exc)[:200]
                    self.handled += 1
                    try:
                        cfg = load_config()
                        cfg["offset"] = max(int(cfg.get("offset") or 0), int(upd.get("update_id") or 0))
                        save_config(cfg)
                    except Exception:
                        pass
                await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            raise
        finally:
            self.running = False

    async def _on_update(self, token: str, upd: dict):
        if "message" in upd:
            await self._on_message(token, upd["message"])
        elif "callback_query" in upd:
            await self._on_callback(token, upd["callback_query"])

    async def _on_message(self, token: str, msg: dict):
        chat_id = (msg.get("chat") or {}).get("id")
        uid = (msg.get("from") or {}).get("id")
        if chat_id is None:
            return
        text = str(msg.get("text") or "").strip()
        site = load_config()["site_url"]
        if not text:
            await self._send(token, chat_id, "Sirf text commands chalti hain.", _user_keyboard(site))
            return
        parts = text.split()
        if parts[0].startswith("/"):
            cmd = parts[0].split("@")[0].lower()
            args = parts[1:]
        else:
            cmd, args = "", parts
        admin = is_admin(uid)

        if cmd in ("/start", "/help", ""):
            await self._send(token, chat_id, _welcome(admin, site),
                             _admin_keyboard(site) if admin else _user_keyboard(site))
            return
        if cmd == "/id":
            await self._send(token, chat_id, f"Aapki Telegram ID: {uid}\nChat ID: {chat_id}")
            return
        if not admin:
            await self._send(token, chat_id, "❌ Ye command sirf admin ke liye hai.", _user_keyboard(site))
            return

        webapp = _app()
        if cmd == "/stats":
            await self._send(token, chat_id, _stats_text(), _admin_keyboard(site))
            return
        if cmd == "/users":
            await self._send(token, chat_id, _users_text(), _admin_keyboard(site))
            return
        if cmd == "/user":
            if not args:
                await self._send(token, chat_id, "Use: /user <username>")
                return
            await self._send(token, chat_id, _user_text(args[0]))
            return
        if cmd in ("/add", "/set"):
            if len(args) < 2:
                await self._send(token, chat_id, f"Use: {cmd} <username> <credits>")
                return
            name = args[0].strip().lower()
            try:
                amount = round(float(args[1]), 2)
            except (TypeError, ValueError):
                await self._send(token, chat_id, "❌ Credits ki sahi number daalo.")
                return
            users = webapp.load_users()
            if name not in users:
                await self._send(token, chat_id, f"❌ User '{name}' nahi mila.")
                return
            if cmd == "/add":
                balance = webapp._fund_grant_credits(name, amount)
            else:
                users[name]["credits"] = max(0.0, amount)
                webapp.save_users(users)
                balance = users[name]["credits"]
            webapp.bot_state.log(f"[BOT] {cmd} {name}: {amount} credits (balance {balance})", "info")
            await self._send(token, chat_id, f"✅ {name} ka balance: {_fmt_credits(balance)} credits")
            return
        if cmd == "/price":
            if len(args) < 2:
                await self._send(token, chat_id, "Use: /price <username> <rupees per credit>\n0 = default price")
                return
            name = args[0].strip().lower()
            try:
                rate = round(float(args[1]), 2)
            except (TypeError, ValueError):
                await self._send(token, chat_id, "❌ Price ki sahi number daalo.")
                return
            if rate < 0:
                await self._send(token, chat_id, "❌ Price negative nahi ho sakta.")
                return
            users = webapp.load_users()
            if name not in users:
                await self._send(token, chat_id, f"❌ User '{name}' nahi mila.")
                return
            if rate > 0:
                users[name]["credit_rate"] = rate
            else:
                users[name].pop("credit_rate", None)
            webapp.save_users(users)
            fst = webapp.load_fund()["settings"]
            eff = webapp._user_rate(users[name], fst)
            webapp.bot_state.log(f"[BOT] Price {name}: 1 credit = Rs {eff}", "info")
            await self._send(token, chat_id, f"✅ {name}: 1 credit = Rs {_fmt_credits(eff)}")
            return
        if cmd == "/funds":
            await self._send(token, chat_id, _funds_text(), _admin_keyboard(site))
            return
        if cmd in ("/approve", "/reject"):
            if not args:
                await self._send(token, chat_id, f"Use: {cmd} <request id>")
                return
            result = webapp._handle_fund_request(args[0].strip(), "approve" if cmd == "/approve" else "reject",
                                                 f"tg:{uid}")
            if result.get("ok"):
                if cmd == "/approve":
                    await self._send(token, chat_id,
                                     f"✅ {result.get('username')} ko {_fmt_credits(result.get('credits'))} credits diye.\n"
                                     f"Naya balance: {_fmt_credits(result.get('new_balance'))}")
                else:
                    await self._send(token, chat_id, f"✅ {result.get('username')} ka request reject ho gaya.")
            else:
                await self._send(token, chat_id, f"❌ {result.get('error') or 'Failed'}")
            return
        if cmd == "/notice":
            message = " ".join(args).strip()
            if not message:
                await self._send(token, chat_id, "Use: /notice <message>")
                return
            notices = webapp.load_notices()
            notices.append({"id": webapp.secrets.token_hex(6), "title": "Admin Notice",
                            "message": message[:500], "active": True, "created": time.time()})
            webapp.save_notices(notices)
            await self._send(token, chat_id, "✅ Website par notice lag gaya.")
            return
        await self._send(token, chat_id, "❓ Command samajh nahi aayi. /help dekho.", _admin_keyboard(site))

    async def _on_callback(self, token: str, cb: dict):
        uid = (cb.get("from") or {}).get("id")
        chat_id = (((cb.get("message") or {}).get("chat")) or {}).get("id")
        data = str(cb.get("data") or "")
        try:
            await self._api(token, "answerCallbackQuery", {"callback_query_id": cb.get("id")})
        except Exception:
            pass
        if chat_id is None:
            return
        site = load_config()["site_url"]
        if not is_admin(uid):
            await self._send(token, chat_id, "❌ Sirf admin.", _user_keyboard(site))
            return
        webapp = _app()
        if data == "stats":
            await self._send(token, chat_id, _stats_text(), _admin_keyboard(site))
        elif data == "users":
            await self._send(token, chat_id, _users_text(), _admin_keyboard(site))
        elif data == "funds":
            await self._send(token, chat_id, _funds_text(), _admin_keyboard(site))
        elif data.startswith("ap:") or data.startswith("rj:"):
            action = "approve" if data.startswith("ap:") else "reject"
            rid = data[3:].strip()
            result = webapp._handle_fund_request(rid, action, f"tg:{uid}")
            if result.get("ok") and action == "approve":
                await self._send(token, chat_id,
                                 f"✅ {result.get('username')} ko {_fmt_credits(result.get('credits'))} credits diye.\n"
                                 f"Naya balance: {_fmt_credits(result.get('new_balance'))}")
            elif result.get("ok"):
                await self._send(token, chat_id, f"✅ {result.get('username')} ka request reject ho gaya.")
            else:
                await self._send(token, chat_id, f"❌ {result.get('error') or 'Failed'}")


CONTROLLER = TelegramBot()
