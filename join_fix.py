"""Guild join fixes, loaded by sitecustomize.py for the panel and every worker.

Why the join failed in the logs:
  * ONE banned account stopped its whole worker, so the launch died before the
    join.
  * The panel forces region "BD", and that value replaced the real region of the
    account. The join then went to the wrong game server (401 / clan not found).

What this module does:
  1. A banned account is recorded and skipped. The other accounts keep going.
  2. The account keeps the region that its login returned.
  3. The join tries the server picked in the panel first, then the account's
     own server, then the other game servers.
  4. Banned UIDs are saved, and the panel will not pick them again.
"""

import asyncio
import os

_LOCK = None
_BANNED = []


def _banned_path():
    for base in (os.environ.get("DATA_DIR"), "/data",
                 os.path.dirname(os.path.abspath(__file__))):
        try:
            if base and os.path.isdir(base) and os.access(base, os.W_OK):
                return os.path.join(base, "banned_accounts.txt")
        except Exception:
            continue
    return os.path.join(os.getcwd(), "banned_accounts.txt")


def banned_uids():
    """Set of UIDs that must not be used again."""
    out = set(str(u) for u in _BANNED)
    try:
        with open(_banned_path(), "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    out.add(line)
    except Exception:
        pass
    return out


def mark_banned(uid):
    uid = str(uid or "").strip()
    if not uid:
        return
    if uid in _BANNED:
        return
    _BANNED.append(uid)
    try:
        with open(_banned_path(), "a", encoding="utf-8") as f:
            f.write(uid + "\n")
    except Exception:
        pass


def apply(main3):
    """Patch main3 in place. Safe to call more than once."""
    if getattr(main3, "_join_fix_on", False):
        return main3
    main3._join_fix_on = True

    orig_join = main3.join_clan

    def _hosts(region_hint, server_url):
        seen = []
        reg = str(region_hint or "").upper()
        try:
            jwt_reg = str(main3._get_region_from_jwt("") or "").upper()
        except Exception:
            jwt_reg = ""
        panel_reg = str(getattr(main3, "PANEL_REGION", "") or "").upper()
        order = []
        # The server picked in the panel goes first, then the account's own
        # server. A guild lives on one of those, so try the game servers last.
        for r in (panel_reg, reg, jwt_reg):
            if r:
                order.append((main3._get_region_url(r), r))
        if server_url:
            order.append((str(server_url).rstrip("/"), reg or jwt_reg))
        for r in ("US", "BD", "IND"):
            if r:
                order.append((main3._get_region_url(r), r))
        for host, r in order:
            host = str(host or "").rstrip("/")
            if host and host not in [h for h, _ in seen]:
                seen.append((host, r))
        return seen

    async def join_clan(jwt_token, clan_id, region_hint=None, server_url=None):
        last = (False, "")
        for host, reg in _hosts(region_hint, server_url):
            try:
                ok, err = await orig_join(jwt_token, clan_id,
                                          region_hint=reg, server_url=host)
            except Exception as exc:
                ok, err = False, str(exc)
            print("[JOIN] host=%s region=%s ok=%s %s"
                  % (host, reg, ok, str(err)[:80]), flush=True)
            if ok:
                return (True, err)
            if "already" in str(err).lower():
                return (True, err)
            last = (ok, err)
        return last

    original_loop = main3.account_loop_guest

    async def account_loop_guest(uid, password, region_override=None,
                                 clan_override=None, group_id=None):
        # Remember the server picked in the panel, so the guild join uses it.
        main3.PANEL_REGION = str(region_override or "").upper()
        while True:
            try:
                main3.print_info("[LOGIN] Guest %s..." % uid)
                try:
                    main3.bot_state.update_status(str(uid), "CONNECTING", None)
                except Exception:
                    pass
                ad = await main3.process_account_uid_pass(
                    uid, password, region_hint=region_override)
                if ad == "BANNED":
                    mark_banned(uid)
                    main3.print_error(
                        "[BANNED] Account %s banned - skipped, other accounts continue" % uid)
                    try:
                        main3.bot_state.update_status(str(uid), "BANNED")
                    except Exception:
                        pass
                    return
                if not ad:
                    main3.print_error("Login failed %s, retry 2s" % uid)
                    try:
                        main3.bot_state.update_status(str(uid), "ERROR")
                    except Exception:
                        pass
                    await asyncio.sleep(2)
                    continue
                # Keep the region that the login returned: the guild lives on
                # that server, not on the region picked in the panel.
                if ad.get("account_id"):
                    main3.bot_state.register_account(
                        uid=str(ad["account_id"]),
                        nickname=ad.get("nickname", "Player_%s" % ad["account_id"]),
                        region=ad.get("region", "BD"),
                        level=ad.get("level", 1),
                        exp=ad.get("exp", 0),
                        likes=ad.get("likes", 0),
                        token=ad.get("token"),
                        auth_uid=str(uid))
                await main3.run_account_worker(ad, uid, group_id=group_id,
                                               clan_id=clan_override)
                main3.print_warning("Session end %s, reconnect 0.15s" % uid)
                await asyncio.sleep(0.15)
            except asyncio.CancelledError:
                main3.print_warning("Worker %s stopped" % uid)
                try:
                    main3.cancel_matches_for_uid(uid)
                except Exception:
                    pass
                try:
                    main3.bot_state.update_status(str(uid), "OFFLINE", 0)
                except Exception:
                    pass
                break
            except Exception as exc:
                main3.print_error("Error %s: %s, retry 1.5s" % (uid, exc))
                await asyncio.sleep(1.5)

    main3.join_clan = join_clan
    main3.account_loop_guest = account_loop_guest
    main3.original_account_loop_guest = original_loop
    if banned_uids():
        main3.print_info("[FIX] banned account list: %d uid(s) skipped"
                         % len(banned_uids()))
    main3.print_info("[FIX] join fix ON (skip banned, real region, all game servers)")
    return main3
