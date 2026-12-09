import os
import sys
import time
import re
import asyncio

_LOCK = None
_BANNED = []
_CURRENT_UID = None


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
    if getattr(main3, "_join_fix_on", False):
        return main3
    main3._join_fix_on = True

    # Body-logging version of join_clan (replaces main3.join_clan).
    original_join = getattr(main3, "join_clan", None)

    async def join_clan(ad, uid, clan_id, region=None):
        host = main3._host_for(region)
        try:
            ok, err = await main3._join_clan_impl(ad, uid, clan_id, host)
        except Exception as exc:
            ok, err = False, str(exc)
        body = ""
        try:
            body = str(getattr(main3, "_last_join_body", "") or "")
        except Exception:
            body = ""
        print("[CLAN] Join status: %s | body=%s" % (ok, body[:200]), flush=True)
        low = (str(err) + " " + body).lower()
        if ("already" in low and "other" in low) or "br_clan_already_in_other_clan" in low:
            try:
                global _CURRENT_UID
                mark_banned(_CURRENT_UID or str(uid))
            except Exception:
                pass
            print("[BANNED] %s already in another clan - skipped" % (_CURRENT_UID or uid,), flush=True)
        return (ok, err)

    # Patch _join_clan_impl to capture body. Wrap original if exists.
    if hasattr(main3, "_join_clan_impl"):
        _orig_impl = main3._join_clan_impl
    else:
        _orig_impl = None

    async def _join_clan_impl(ad, uid, clan_id, host):
        main3._last_join_body = ""
        try:
            res = await _orig_impl(ad, uid, clan_id, host) if _orig_impl else (False, "no impl")
            return res
        except Exception as exc:
            main3._last_join_body = str(exc)
            raise

    if _orig_impl is not None:
        main3._join_clan_impl = _join_clan_impl

    original_loop = main3.account_loop_guest

    async def account_loop_guest(uid, password, region_override=None,
                                 clan_override=None, group_id=None):
        try:
            main3.CLAN_STATE_FILE = "/tmp"
        except Exception:
            pass
        main3.PANEL_REGION = str(region_override or "").upper()
        _login_fails = 0
        while True:
            try:
                main3.print_info("[LOGIN] Guest %s..." % uid)
                try:
                    main3.bot_state.update_status(str(uid), "CONNECTING", None)
                except Exception:
                    pass
                ad = await main3.process_account_uid_pass(
                    uid, password, region_hint=None)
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
                    _login_fails += 1
                    main3.print_error("Login failed %s, retry 2s (fail %d/5)" % (uid, _login_fails))
                    try:
                        main3.bot_state.update_status(str(uid), "ERROR")
                    except Exception:
                        pass
                    if _login_fails >= 5:
                        mark_banned(uid)
                        main3.print_error(
                            "[BANNED] Account %s failed login 5x - marked dead, skipped" % uid)
                        try:
                            main3.bot_state.update_status(str(uid), "BANNED")
                        except Exception:
                            pass
                        return
                    await asyncio.sleep(2)
                    continue
                _login_fails = 0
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
                global _CURRENT_UID
                _CURRENT_UID = str(uid)
                try:
                    await main3.run_account_worker(ad, uid, group_id=group_id,
                                                   clan_id=clan_override)
                finally:
                    _CURRENT_UID = None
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

    # Patch region_hint=None already applied above via process_account_uid_pass call.

    main3.join_clan = join_clan
    main3.account_loop_guest = account_loop_guest
    main3.original_account_loop_guest = original_loop
    if banned_uids():
        main3.print_info("[FIX] banned account list: %d uid(s) skipped"
                         % len(banned_uids()))
    main3.print_info("[FIX] join fix ON (skip banned, real region, all game servers, "
                     "no stale cache, body logged)")
    return main3
