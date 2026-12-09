"""Guild join fixes, loaded by sitecustomize.py for the panel and every worker.

Why the join failed in the logs:
  * ONE banned account stopped its whole worker, so the launch died before the
    join.
  * The panel forces region "BD", and that value replaced the real region of the
    account. The join then went to the wrong game server (401 / clan not found).
  * RequestJoinClan HTTP 200 means only "request accepted", not "joined". The
    panel must wait for every account to report a terminal result.
  * The clan_state cache made accounts skip re-joining, so stale "joined"
    records produced false success.

What this module does:
  1. A banned account is recorded and skipped. The other accounts keep going.
  2. The account keeps the region that its login returned.
  3. The join tries the server picked in the panel first, then the account's
     own server, then the other game servers.
  4. The response body of RequestJoinClan is logged for diagnosis.
  5. The stale clan_state cache is disabled, so accounts always attempt join.
  6. Banned UIDs are saved, and the panel will not pick them again.
"""

import asyncio
import os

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
    _HDRS_TEMPLATE = None

    async def _join_clan_logged(jwt_token, clan_id, region_hint=None, server_url=None):
        try:
            region = (str(region_hint or "").strip() or main3._get_region_from_jwt(jwt_token)).upper()
            base_url = main3._normalize_server_url(server_url or main3._get_region_url(region), region)
            payload = main3._create_clan_payload(clan_id)
            if not payload:
                return (False, "payload build failed")
            hdrs = {'Expect': '100-continue', 'Authorization': 'Bearer %s' % jwt_token,
                    'X-Unity-Version': '2018.4.12f1', 'X-GA': 'v1 1', 'ReleaseVersion': 'OB55',
                    'Content-Type': 'application/octet-stream',
                    'User-Agent': 'UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)',
                    'Host': base_url.replace('https://', '').split('/')[0],
                    'Connection': 'Keep-Alive', 'Accept-Encoding': 'gzip'}
            r = await main3.client.post(base_url.rstrip('/') + '/RequestJoinClan',
                                        headers=hdrs, content=payload, timeout=15.0)
            body = ""
            try:
                body = (r.text or "").strip()[:200]
            except Exception:
                try:
                    body = repr((r.content or b"")[:80])
                except Exception:
                    body = ""
            print("[CLAN] Join status: %s | Region: %s | Host: %s | body=%s"
                  % (r.status_code, region, base_url, body), flush=True)
            if r.status_code == 200:
                print("[CLAN] Join request sent for clan %s" % clan_id, flush=True)
                return (True, "")
            return (False, (r.text or body).strip()[:120])
        except Exception as e:
            print("[CLAN] Join error: %s" % e, flush=True)
            return (False, str(e))

    main3.join_clan = _join_clan_logged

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
            err_str = str(err or "")
            low = err_str.lower()
            # Account is already in a DIFFERENT clan -> cannot join this guild.
            # Treat as unusable (banned) so panel generates a fresh account.
            if "other_clan" in low or "other clan" in low:
                try:
                    mark_banned(_CURRENT_UID)
                except Exception:
                    pass
                print("[BANNED] Account %s already in another clan - skipped"
                      % (_CURRENT_UID,), flush=True)
                return (False, "already in another clan - account unusable")
            print("[JOIN] host=%s region=%s ok=%s %s"
                  % (host, reg, ok, err_str[:80]), flush=True)
            if ok:
                return (True, err)
            if "already" in low:
                return (True, err)
            last = (ok, err)
        return last

    original_loop = main3.account_loop_guest

    async def account_loop_guest(uid, password, region_override=None,
                                 clan_override=None, group_id=None):
        # Disable stale clan_state cache so accounts always attempt join.
        try:
            main3.CLAN_STATE_FILE = "/tmp"
        except Exception:
            pass
        # Remember the server picked in the panel.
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
                    main3.print_error("Login failed %s, retry 1s (fail %d/5)" % (uid, _login_fails))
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
                    await asyncio.sleep(1)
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

    # Filter banned accounts out of load_accounts so the worker and panel
    # never try to log in dead accounts (already in another clan).
    _orig_load = getattr(main3, "load_accounts", None)
    if callable(_orig_load):
        def _filtered_load():
            try:
                accs = _orig_load() or []
            except Exception:
                return []
            bad = banned_uids()
            keep = [a for a in accs
                    if str(a.get("uid") or a.get("account_id") or "") not in bad]
            if len(keep) != len(accs):
                print("[FIX] load_accounts: skipped %d banned account(s), %d left"
                      % (len(accs) - len(keep), len(keep)), flush=True)
            return keep
        main3.load_accounts = _filtered_load

    main3.join_clan = join_clan
    main3.account_loop_guest = account_loop_guest
    main3.original_account_loop_guest = original_loop
    if banned_uids():
        main3.print_info("[FIX] banned account list: %d uid(s) skipped"
                         % len(banned_uids()))
    main3.print_info("[FIX] join fix ON (skip banned, real region, all game servers, "
                     "no stale cache, body logged)")
    return main3