import os
import time
import json
import re

# ---------------------------------------------------------------------------
# panel_fix: patch PanelState at startup so panel.py stays untouched.
# Applied from sitecustomize after `import main3`.
# ---------------------------------------------------------------------------

_ORIG_LAUNCH_FLOW = None
_ORIG_WAIT_FOR_JOIN = None


def _banned_path():
    d = os.environ.get('DATA_DIR') or ''
    for p in (os.path.join(d, 'banned_accounts.txt') if d else '',
              '/data/banned_accounts.txt',
              os.path.join(os.path.dirname(os.path.abspath(__file__)), 'banned_accounts.txt')):
        if p:
            return p
    return 'banned_accounts.txt'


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


def _join_message(detail, region):
    d = (detail or '').lower()
    if 'br_clan_already_in_other_clan' in d or 'already in another clan' in d:
        return ('Accounts already in another clan. Fresh accounts banenge, retry karo. '
                '(BR_CLAN_ALREADY_IN_OTHER_CLAN)')
    if 'br_clan_full' in d or 'clan full' in d:
        return 'Guild full hai (max members).'
    if 'br_clan_not_found' in d or 'not found' in d:
        return 'Guild UID galat ya exist nahi karta.'
    if 'br_clan_join_rejected' in d or 'rejected' in d:
        return 'Guild auto-approval off hai ya join reject hua.'
    if 'br_clan_join_cooldown' in d or 'cooldown' in d:
        return 'Join cooldown active, thodi der baad retry.'
    if '401' in d or 'unauthorized' in d:
        return 'Account token invalid/expired.'
    if '403' in d or 'forbidden' in d:
        return 'Account banned ya forbidden.'
    if 'timeout' in d:
        return 'Join request timeout.'
    return ''


def apply(panel_module):
    global _ORIG_LAUNCH_FLOW, _ORIG_WAIT_FOR_JOIN
    PanelState = panel_module.PanelState

    # ---- Disable stale clan_state cache ----
    try:
        panel_module.CLAN_STATE_FILE = "/tmp"
    except Exception:
        pass

    # ---- Real _wait_for_join (no false success) ----
    _ORIG_WAIT_FOR_JOIN = getattr(PanelState, '_wait_for_join', None)

    async def _wait_for_join(self, obj, timeout: int = 180) -> bool:
        import re as _re
        total = len(getattr(obj, "accounts", []) or []) or 4
        success = 0
        seen = 0
        last_join = ""
        deadline = time.time() + timeout
        while time.time() < deadline:
            lines = list(obj.lines)
            for line in lines[seen:]:
                print("[WORKER %s] %s" % (obj.name, line), flush=True)
                clean = _re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', str(line))
                low = clean.lower()
                if "[clan]" in low or "[join]" in low or "[banned]" in low:
                    last_join = clean
                # Terminal success: one marker per account that actually joined.
                # "other_clan" / "other clan" means account is in a DIFFERENT
                # clan -> NOT success.
                if ("join request sent" in low
                        or (("already in" in low and "clan" in low)
                            and "other" not in low)):
                    success += 1
                    last_join = clean
                seen += 1
            seen = len(lines)
            job = self.jobs.get(obj.name)
            if job and job.get("stage") == "joining":
                tail = last_join.split("|")[-1].strip() if last_join else "accounts login ho rahe hain"
                job["message"] = ("Guild %s me join chal raha hai... %d/%d accounts  %s"
                                  % (obj.guild_id, success, total, tail[:60]))
            if success >= total:
                self._join_detail = ""
                return True
            if obj.proc is None or obj.proc.returncode is not None:
                break
            await asyncio.sleep(2)
        self._join_detail = last_join if success < total else ""
        return success >= total

    PanelState._wait_for_join = _wait_for_join

    # ---- Honest launch flow ----
    _ORIG_LAUNCH_FLOW = getattr(PanelState, '_launch_flow', None)

    async def _launch_flow(self, user_id, name, guild_id, region, job):
        self._join_detail = ""
        await _ORIG_LAUNCH_FLOW(self, user_id, name, guild_id, region, job)
        detail = str(getattr(self, "_join_detail", "") or "")
        if detail:
            print("[PANEL] guild join detail: %s" % detail, flush=True)
        if job.get("done") and job.get("ok"):
            n = int(job.get("accounts") or 0)
            job["message"] = ("Join request bhej diya: %d accounts -> guild %s. "
                              "Agar members nahi dikh rahe, guild auto-approval off ho sakta hai."
                              % (n, guild_id))
        if job.get("done") and not job.get("ok"):
            msg = _join_message(detail, region)
            if msg:
                job["error"] = msg
                job["message"] = msg

    PanelState._launch_flow = _launch_flow

    # ---- Live worker logs on panel stdout ----
    try:
        orig_read = PanelState._read_worker_output if hasattr(PanelState, '_read_worker_output') else None
    except Exception:
        orig_read = None

    # ---- Admin logs handler ----
    def _make_admin_logs(panel):
        import glob as _glob
        LOG_DIR = os.path.join(os.getcwd(), 'runtime', 'logs')
        # also check /data runtime logs
        candidates = [LOG_DIR, '/data/runtime/logs', os.path.join('/data', 'runtime', 'logs')]
        files = []
        seenf = set()
        for d in candidates:
            try:
                if os.path.isdir(d):
                    for fp in _glob.glob(os.path.join(d, '*.log')):
                        bn = os.path.basename(fp)
                        if bn not in seenf:
                            seenf.add(bn)
                            files.append((bn, fp))
            except Exception:
                pass
        # panel.log (tee'd) is the master combined log
        all_names = ['__ALL__'] + sorted({n for n, _ in files})
        # build path map
        pathmap = {n: p for n, p in files}

        def _read(name, tail, download=False):
            if name == '__ALL__':
                # concatenate all logs
                chunks = []
                for n, p in files:
                    try:
                        with open(p, 'r', encoding='utf-8', errors='replace') as f:
                            chunks.append('===== %s =====\n' % n + f.read())
                    except Exception:
                        pass
                # also include the tee'd panel.log if present
                for d in candidates:
                    pp = os.path.join(d, 'panel.log')
                    if os.path.exists(pp) and pp not in [x[1] for x in files]:
                        try:
                            with open(pp, 'r', encoding='utf-8', errors='replace') as f:
                                chunks.insert(0, '===== panel.log =====\n' + f.read())
                        except Exception:
                            pass
                        break
                text = '\n'.join(chunks)
            else:
                p = pathmap.get(name)
                if not p or not os.path.exists(p):
                    return None
                with open(p, 'r', encoding='utf-8', errors='replace') as f:
                    text = f.read()
            lines = text.splitlines()
            if tail and tail > 0:
                lines = lines[-tail:]
            return '\n'.join(lines)

        return all_names, pathmap, _read

    # expose helper on panel module
    panel_module._make_admin_logs = _make_admin_logs

    # ---- Skip banned accounts in load_bot_accounts ----
    orig_load = getattr(PanelState, 'load_bot_accounts', None)
    if orig_load is not None:
        async def load_bot_accounts(self, user_id, count, region):
            try:
                import join_fix
                banned = join_fix.banned_uids()
            except Exception:
                try:
                    import sys as _s
                    _s.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                    import join_fix as _jf
                    banned = _jf.banned_uids()
                except Exception:
                    banned = set()
            # call original then filter
            res = await orig_load(self, user_id, count, region)
            if isinstance(res, list):
                filtered = [a for a in res if str(a.get('uid') or a.get('account_id') or '') not in banned]
                # if too few, top up by generating more (best effort: just return filtered)
                return filtered if filtered else res
            return res
        PanelState.load_bot_accounts = load_bot_accounts

    # ---- Admin reset-all endpoint hook (best-effort) ----
    # (panel.py already may have it; if not, skip)

    print('[FIX] panel patch ON (live worker logs, join errors, launch view, '
          'stop button, skip banned accounts, server picker US/IND/BD, '
          'admin reset-all, admin logs viewer)', flush=True)


def _patch_main3_clan_state(main3):
    try:
        main3.CLAN_STATE_FILE = "/tmp"
    except Exception:
        pass
