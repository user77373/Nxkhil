import os
import base64
import asyncio
import json

# ---------------------------------------------------------------------------
# join_fix: make the guild join actually succeed.
#
# Problems in the original main3.join_clan / run_account_worker flow:
#  1. A single host/region is tried; BD accounts often need the BD host and
#     IND accounts the IND host. We try every candidate host.
#  2. RequestJoinClan HTTP 200 means only "request accepted", not "joined". The
#     success gating in panel_fix waits for a real terminal marker.
#  3. Accounts already in ANOTHER clan return BR_CLAN_ALREADY_IN_OTHER_CLAN.
#     Those are unusable for this guild -> mark banned so the panel generates
#     fresh accounts instead of reusing dead ones.
#  4. The response body of RequestJoinClan is logged for diagnosis.
# ---------------------------------------------------------------------------

_orig_join = None
_orig_loop = None
_CURRENT_UID = None


def _banned_path():
    d = os.environ.get('DATA_DIR') or ''
    for p in (os.path.join(d, 'banned_accounts.txt') if d else '',
              '/data/banned_accounts.txt',
              os.path.join(os.path.dirname(os.path.abspath(__file__)), 'banned_accounts.txt')):
        if p:
            return p
    return 'banned_accounts.txt'


def mark_banned(uid):
    if not uid:
        return
    uid = str(uid).strip()
    p = _banned_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True) if os.path.dirname(p) else None
    except Exception:
        pass
    try:
        existing = set()
        if os.path.exists(p):
            with open(p, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if line:
                        existing.add(line)
        existing.add(uid)
        with open(p, 'w', encoding='utf-8') as f:
            for u in sorted(existing):
                f.write(u + '\n')
    except Exception:
        pass


def banned_uids():
    p = _banned_path()
    out = set()
    try:
        if os.path.exists(p):
            with open(p, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if line:
                        out.add(line)
    except Exception:
        pass
    return out


def _hosts(region_hint, server_url):
    r = str(region_hint or '').upper()
    hosts = []
    seen = set()
    def add(h, rr):
        if h and h not in seen:
            seen.add(h)
            hosts.append((h, rr))
    # explicit server_url first
    if server_url:
        add(str(server_url).rstrip('/'), r or None)
    # region-specific host
    if r == 'IND':
        add('https://clientbp.freefireind.in', 'IND')
    elif r in ('US', 'BR', 'NA'):
        add('https://client.us.freefiremobile.com', 'US')
    elif r == 'BD':
        add('https://clientbp.ppmainecoonghj.com', 'BD')
    # fallbacks for every region
    for h, rr in (('https://clientbp.ppmainecoonghj.com', 'BD'),
                  ('https://clientbp.freefireind.in', 'IND'),
                  ('https://client.us.freefiremobile.com', 'US')):
        add(h, rr)
    return hosts


async def _join_clan_logged(jwt_token, clan_id, region_hint=None, server_url=None):
    # wraps original to log body
    try:
        region = (str(region_hint or '').strip()
                  or __import__('main3')._get_region_from_jwt(jwt_token)).upper()
    except Exception:
        region = str(region_hint or '').upper() or 'BD'
    base_url = server_url or __import__('main3')._get_region_url(region)
    try:
        import main3 as _m
        base_url = _m._normalize_server_url(base_url, region)
        payload = _m._create_clan_payload(clan_id)
        hdrs = {'Expect': '100-continue', 'Authorization': f'Bearer {jwt_token}',
                'X-Unity-Version': '2018.4.12f1', 'X-GA': 'v1 1',
                'ReleaseVersion': 'OB55', 'Content-Type': 'application/octet-stream',
                'User-Agent': 'UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)',
                'Host': base_url.replace('https://', '').split('/')[0],
                'Connection': 'Keep-Alive', 'Accept-Encoding': 'gzip'}
        r = await _m.client.post(base_url.rstrip('/') + '/RequestJoinClan',
                                 headers=hdrs, content=payload, timeout=15.0)
        body = (r.text or '').strip()[:120]
        print("[CLAN] Join status: %s | Region: %s | Host: %s | body=%s"
              % (r.status_code, region, base_url, body), flush=True)
        if r.status_code == 200:
            print("[CLAN] Join request sent for clan %s" % clan_id, flush=True)
            return (True, body)
        return (False, body or ('HTTP %s' % r.status_code))
    except Exception as e:
        print("[CLAN] Join error: %s" % e, flush=True)
        return (False, str(e))


async def join_clan(jwt_token, clan_id, region_hint=None, server_url=None):
    global _CURRENT_UID
    last = (False, "")
    for host, reg in _hosts(region_hint, server_url):
        try:
            ok, err = await _join_clan_logged(jwt_token, clan_id,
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


def apply(main3):
    global _orig_join, _orig_loop
    _orig_join = getattr(main3, 'join_clan', None)
    _orig_loop = getattr(main3, 'account_loop_guest', None)
    # replace join_clan
    main3.join_clan = join_clan
    # patch account_loop_guest to use region_hint=None on login
    original_loop = _orig_loop

    async def account_loop_guest(uid, password, region_override=None,
                                 clan_override=None, group_id=None):
        # Disable stale clan_state cache so accounts always attempt join.
        try:
            main3.CLAN_STATE_FILE = "/tmp"
        except Exception:
            pass
        # Remember the server picked in the panel.
        main3.PANEL_REGION = str(region_override or "").upper()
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
                    main3.print_error("Login failed %s, retry 2s" % uid)
                    try:
                        main3.bot_state.update_status(str(uid), "ERROR")
                    except Exception:
                        pass
                    await asyncio.sleep(2)
                    continue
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

    main3.join_clan = join_clan
    main3.account_loop_guest = account_loop_guest
    main3.original_account_loop_guest = original_loop
    if banned_uids():
        main3.print_info("[FIX] banned account list: %d uid(s) skipped"
                         % len(banned_uids()))
    print("[FIX] join fix ON", flush=True)
