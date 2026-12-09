"""Fast guest-account generation for the panel.

Garena answers code 1006 (error_too_many_requests) when one IP asks for many
guest accounts too quickly. This module replaces the registration part of
main3.py with a version that:

  * waits (shared cooldown) when the limit is hit instead of firing 20 tries,
  * retries slowly for up to GEN_MAX_SECONDS, which is what gets past the
    limit in practice,
  * uses a proxy pool when one is set, so each account comes from a fresh IP,
  * makes several accounts in parallel when proxies are set,
  * stops quickly with a clear reason when nothing works.

It is switched on by sitecustomize.py (or by calling gen_fix.apply(main3)).
"""

import asyncio
import json
import os
import random
import threading
import time
from typing import Dict, List

import requests

try:
    import urllib3
    urllib3.disable_warnings()
except Exception:
    pass

GEN_LAST_ERROR = ''
GEN_PROXIES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'proxies.txt')
GEN_WORKERS = int(os.environ.get('GEN_WORKERS', '3') or 3)
GEN_MAX_SECONDS = int(os.environ.get('GEN_MAX_SECONDS', '180') or 180)
GEN_REG_TRIES = int(os.environ.get('GEN_REG_TRIES', '3') or 3)
NAME_PREFIX = os.environ.get('GEN_NAME_PREFIX', 'Nxkhil')

_PROXIES: List[str] = []
_PROXY_BAD: Dict[str, float] = {}
_PROXY_LOCK = threading.Lock()
_PROXY_IDX = [0]
_COOLDOWN_LOCK = threading.Lock()
_COOLDOWN_UNTIL = [0.0]
_LIMIT_STREAK = [0]
_PROXY_FAIL_STREAK = [0]

_URL_REGISTER = 'https://100067.connect.garena.com/api/v2/oauth/guest:register'
_URL_TOKEN = 'https://100067.connect.garena.com/api/v2/oauth/guest/token:grant'
_NAME_CHARS = '\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079\u2070'


class GuestRateLimited(Exception):
    pass


# ---------------------------------------------------------------------------
# Proxy pool
# ---------------------------------------------------------------------------
def _norm_proxy(raw):
    p = str(raw or '').strip()
    if not p or p.startswith('#'):
        return ''
    if '://' in p:
        return p
    parts = p.split(':')
    if len(parts) == 2:
        return 'http://%s:%s' % (parts[0], parts[1])
    if len(parts) == 4:
        return 'http://%s:%s@%s:%s' % (parts[2], parts[3], parts[0], parts[1])
    if '@' in p:
        return 'http://' + p
    return 'http://' + p


def set_gen_proxies(text_or_list=None):
    """Load proxies from panel text, GUEST_PROXIES env and proxies.txt."""
    items = []
    if isinstance(text_or_list, (list, tuple, set)):
        items.extend(text_or_list)
    else:
        items.extend(str(text_or_list or '').replace(';', ' ').replace(',', ' ').split())
    items.extend(str(os.environ.get('GUEST_PROXIES') or '').replace(';', ' ').replace(',', ' ').split())
    try:
        if os.path.exists(GEN_PROXIES_FILE):
            with open(GEN_PROXIES_FILE, 'r', encoding='utf-8', errors='replace') as f:
                for line in f:
                    items.extend(line.replace(',', ' ').split())
    except Exception:
        pass
    seen = set()
    out = []
    for item in items:
        proxy = _norm_proxy(item)
        if proxy and proxy not in seen:
            seen.add(proxy)
            out.append(proxy)
    with _PROXY_LOCK:
        _PROXIES[:] = out
    return out


def get_proxies():
    with _PROXY_LOCK:
        return list(_PROXIES)


def _pick_proxy():
    with _PROXY_LOCK:
        pool = list(_PROXIES)
        if not pool:
            return None
        now = time.time()
        good = [p for p in pool if _PROXY_BAD.get(p, 0) <= now]
        use = good or pool
        _PROXY_IDX[0] = (_PROXY_IDX[0] + 1) % len(use)
        return use[_PROXY_IDX[0]]


def _mark_proxy_bad(proxy, seconds=300):
    if not proxy:
        return
    with _PROXY_LOCK:
        _PROXY_BAD[proxy] = time.time() + seconds


def _req_kwargs(proxy):
    if not proxy:
        return {}
    return {'proxies': {'http': proxy, 'https': proxy}}


def _cooldown_wait():
    while True:
        with _COOLDOWN_LOCK:
            wait = _COOLDOWN_UNTIL[0] - time.time()
        if wait <= 0:
            return
        time.sleep(min(wait, 2.0))


def _limit_hit():
    with _COOLDOWN_LOCK:
        _LIMIT_STREAK[0] += 1
        base = min(2 ** _LIMIT_STREAK[0], 3)
        _COOLDOWN_UNTIL[0] = max(_COOLDOWN_UNTIL[0], time.time() + base + random.uniform(0.3, 1.2))


def _limit_ok():
    with _COOLDOWN_LOCK:
        _LIMIT_STREAK[0] = 0


# ---------------------------------------------------------------------------
# Registration steps (patched into main3)
# ---------------------------------------------------------------------------
def make_gen_reg(main3):
    def _gen_reg(app_ver):
        global GEN_LAST_ERROR
        last = None
        for attempt in range(max(1, GEN_REG_TRIES)):
            _cooldown_wait()
            password = main3._gen_pwd()
            data = {'app_id': 100067, 'client_type': 2, 'password': password, 'source': 2}
            text = json.dumps(data, separators=(',', ':'))
            sig = main3._gen_sig(text)
            headers = {
                'User-Agent': random.choice(main3.GEN_UserAgents),
                'Authorization': 'Signature %s' % sig,
                'Accept': 'application/json',
                'Content-Type': 'application/json; charset=utf-8',
                'Host': '100067.connect.garena.com',
                'Connection': 'Keep-Alive',
                'Accept-Encoding': 'gzip',
            }
            proxy = _pick_proxy()
            timeout = (8, 22) if proxy else 25
            try:
                resp = requests.post(_URL_REGISTER, headers=headers, data=text, verify=False,
                                     timeout=timeout, **_req_kwargs(proxy))
            except Exception as exc:
                if proxy:
                    _mark_proxy_bad(proxy, 120)
                    _PROXY_FAIL_STREAK[0] += 1
                    GEN_LAST_ERROR = 'Proxy connect failed. Proxy list check karein: %s' % proxy
                else:
                    GEN_LAST_ERROR = 'Garena connect failed: %s' % exc
                last = GEN_LAST_ERROR
                print('[GEN] register error (%s): %s' % (proxy or 'direct', exc), flush=True)
                if proxy and _PROXY_FAIL_STREAK[0] >= max(3, len(get_proxies() or [1])):
                    GEN_LAST_ERROR = 'Proxy list kaam nahi kar rahi. Working proxy add karein.'
                    main3.GEN_LAST_ERROR = GEN_LAST_ERROR
                    raise GuestRateLimited(GEN_LAST_ERROR)
                time.sleep(0.4 + random.uniform(0, 0.4))
                continue
            try:
                body = resp.json()
            except Exception:
                body = {'status': resp.status_code, 'raw': str(resp.text)[:120]}
            if isinstance(body, dict) and isinstance(body.get('data'), dict) and body['data'].get('uid'):
                _limit_ok()
                _PROXY_FAIL_STREAK[0] = 0
                return (body['data']['uid'], password, sig, proxy)
            err = str((body or {}).get('error', '')).lower()
            code = (body or {}).get('code')
            last = body
            if code == 1006 or 'too_many' in err or resp.status_code == 429:
                GEN_LAST_ERROR = ('Garena IP block (error_too_many_requests). Thodi der '
                                  'intezaar karein ya proxy add karein.')
                _limit_hit()
                _mark_proxy_bad(proxy, 300)
                if proxy:
                    print('[GEN] proxy rate limited, next proxy try ho raha hai', flush=True)
                else:
                    print('[GEN] IP rate limited (1006) try %d/%d, waiting...'
                          % (attempt + 1, GEN_REG_TRIES), flush=True)
                continue
            GEN_LAST_ERROR = 'Reg failed: %s' % body
            raise Exception('Reg failed: %s' % body)
        GEN_LAST_ERROR = GEN_LAST_ERROR or ('Garena rate limit: %s' % last)
        main3.GEN_LAST_ERROR = GEN_LAST_ERROR
        raise GuestRateLimited(GEN_LAST_ERROR)

    return _gen_reg


def make_gen_accs(main3):
    def _gen_accs(uid, pwd, app_ver, proxy=None):
        headers = {
            'User-Agent': random.choice(main3.GEN_UserAgents),
            'Accept': 'application/json',
            'Content-Type': 'application/json; charset=utf-8',
            'Host': '100067.connect.garena.com',
            'Connection': 'Keep-Alive',
            'Accept-Encoding': 'gzip',
        }
        params = {'client_id': 100067, 'client_secret': main3.GEN_Hkey, 'client_type': 2,
                  'device_id': '', 'password': pwd, 'response_type': 'token', 'uid': uid}
        payload = json.dumps(params, separators=(',', ':'))
        resp = requests.post(_URL_TOKEN, headers=headers, data=payload, verify=False,
                             timeout=(8, 22) if proxy else 25, **_req_kwargs(proxy))
        body = resp.json()
        if 'data' in body and 'access_token' in body['data']:
            return (body['data']['access_token'], body['data']['open_id'])
        raise Exception('Token grant failed: %s' % body)

    return _gen_accs


def make_gen_one(main3, gen_reg, gen_accs):
    def _gen_one_account(ver, ob, host):
        prefix = str(getattr(main3, 'GEN_NAME_PREFIX', '') or NAME_PREFIX).rstrip('_') or NAME_PREFIX
        uid, pwd, sig, proxy = gen_reg(ver)
        print('  1) guest:register -> OK | UID: %s' % uid, flush=True)
        access_tok, open_id = gen_accs(uid, pwd, ver, proxy=proxy)
        print('  2) token:grant    -> OK', flush=True)
        reg_ok = False
        nick = prefix
        for _ in range(3):
            need = max(1, 12 - len(prefix))
            cand = prefix + ''.join(random.choice(_NAME_CHARS) for _ in range(need))
            resp = main3._gen_majreg(cand, access_tok, open_id, pwd, host, ob)
            if resp.status_code == 200:
                nick = cand
                reg_ok = True
                print('  3) MajorRegister  -> OK | Name: %s' % cand, flush=True)
                break
            try:
                err_txt = resp.text[:100]
            except Exception:
                err_txt = '<no body>'
            print('  3) MajorRegister  -> Rejected (%s): %s | %s' % (cand, resp.status_code, err_txt), flush=True)
            if 'DIRTY_NAME' not in err_txt.upper():
                break
        return (uid, pwd, nick, reg_ok)

    return _gen_one_account


def make_auto_generate(main3, gen_one):
    async def auto_generate_accounts(count=4, region='BD'):
        global GEN_LAST_ERROR
        reg = str(region or 'BD').upper()
        GEN_LAST_ERROR = ''
        try:
            count = max(1, int(count or 1))
        except Exception:
            count = 1
        if not get_proxies():
            set_gen_proxies()
        has_proxy = bool(get_proxies())
        workers = 1 if not has_proxy else max(1, min(int(GEN_WORKERS or 1), count, 4))
        main3.print_info('Generating %d %s accounts (%sxxxx, %d parallel)...'
                         % (count, reg, getattr(main3, 'GEN_NAME_PREFIX', ''), workers))
        loop = asyncio.get_running_loop()
        try:
            ver, ob, host = await loop.run_in_executor(None, main3._gen_veraddr, reg)
        except Exception as exc:
            GEN_LAST_ERROR = 'Version config failed: %s' % exc
            main3.GEN_LAST_ERROR = GEN_LAST_ERROR
            main3.print_error(GEN_LAST_ERROR)
            return 0
        saved = [0]
        deadline = time.time() + max(30, int(GEN_MAX_SECONDS or 300))

        async def _create(idx):
            attempt = 0
            while time.time() < deadline and attempt < 15:
                attempt += 1
                try:
                    uid, pwd, nick, reg_ok = await loop.run_in_executor(None, gen_one, ver, ob, host)
                except GuestRateLimited as exc:
                    main3.print_error('[%d/%d] Attempt #%d rate limited: %s' % (idx, count, attempt, exc))
                    if str(exc).startswith('Proxy list kaam nahi'):
                        return False
                    await asyncio.sleep(0.5 + random.uniform(0, 0.5))
                    continue
                except Exception as exc:
                    main3.print_error('[%d/%d] Attempt #%d Error: %s' % (idx, count, attempt, exc))
                    await asyncio.sleep(0.3 + random.uniform(0, 0.3))
                    continue
                main3.print_success('[%d/%d] UID: %s | PASS: %s' % (idx, count, uid, pwd))
                try:
                    acc = await main3.process_account_uid_pass(str(uid), str(pwd), region_hint=reg)
                except Exception as exc:
                    main3.print_error('[%d/%d] login error: %s' % (idx, count, exc))
                    acc = None
                if isinstance(acc, dict):
                    saved[0] += 1
                    main3._gen_save_account(str(uid), str(pwd))
                    main3.print_success('[%d/%d] saved OK (%d/%d)' % (idx, count, saved[0], count))
                    return True
                if acc == 'BANNED':
                    main3.print_error('[%d/%d] Generated account banned, retrying...' % (idx, count))
                else:
                    main3.print_error('[%d/%d] Login failed, retrying...' % (idx, count))
                await asyncio.sleep(0.3)
            return False

        try:
            await asyncio.gather(*[_create(i + 1) for i in range(count)])
        finally:
            main3.GEN_LAST_ERROR = GEN_LAST_ERROR
        main3.print_success('Account generation complete: %d/%d (%s) saved'
                            % (saved[0], count, reg))
        return saved[0]

    return auto_generate_accounts


def apply(main3):
    """Patch main3 with the patient, proxy-aware generator."""
    if not getattr(main3, 'GEN_LAST_ERROR', None):
        main3.GEN_LAST_ERROR = ''
    gen_reg = make_gen_reg(main3)
    gen_accs = make_gen_accs(main3)
    gen_one = make_gen_one(main3, gen_reg, gen_accs)
    main3._gen_reg = gen_reg
    main3._gen_accs = gen_accs
    main3._gen_one_account = gen_one
    main3.auto_generate_accounts = make_auto_generate(main3, gen_one)
    main3.set_gen_proxies = set_gen_proxies
    current_prefix = str(getattr(main3, 'GEN_NAME_PREFIX', '') or '')
    if not current_prefix or current_prefix.upper().startswith('YDVXCH'):
        main3.GEN_NAME_PREFIX = NAME_PREFIX + '_'
    return main3
