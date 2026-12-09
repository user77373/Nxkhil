"""Startup hook: switch on the fast guest generator.

Python imports this file automatically before it runs panel.py, so the panel
gets the proxy-aware generator without any change to panel.py or main3.py.

Proxies come from (any of these works):
  * Railway variable GUEST_PROXIES  ->  "host:port host:port ..."
  * a file proxies.txt next to this file, or /data/proxies.txt
  * admin setting guest_proxies (written to /data/proxies.txt by the panel)

If anything fails, the panel still starts with its normal generator.
"""

import builtins
import os
import sys
import base64

# Repair any module file that was accidentally stored as base64 text (a bad commit).
for _name in ("join_fix.py", "panel_fix.py", "gen_fix.py"):
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), _name)
    if not os.path.exists(_p):
        continue
    try:
        _src = open(_p, "r", encoding="utf-8", errors="replace").read()
        if "def apply" not in _src:
            raise ValueError("missing apply")
        compile(_src, _p, "exec")
    except Exception:
        try:
            _raw = open(_p, "r", encoding="utf-8", errors="replace").read()
            _s = "".join(_raw.split())
            _s += "=" * (-len(_s) % 4)
            _dec = base64.b64decode(_s).decode("utf-8")
            if "def apply" not in _dec:
                raise ValueError("decoded file invalid")
            open(_p, "w", encoding="utf-8").write(_dec)
            print("[FIX] repaired corrupted %s" % _name, flush=True)
        except Exception as _e:
            print("[FIX] could not repair %s: %s" % (_name, _e), flush=True)

_real_import = builtins.__import__
_applied = [False]


def _patch(main3):
    try:
        import gen_fix
        data_dir = os.environ.get('DATA_DIR') or ''
        for path in (os.path.join(data_dir, 'proxies.txt') if data_dir else '',
                     '/data/proxies.txt'):
            if path and os.path.exists(path):
                gen_fix.GEN_PROXIES_FILE = path
                break
        gen_fix.apply(main3)
        proxies = gen_fix.set_gen_proxies()
        print('[FIX] fast guest generator ON (%d proxies, %d parallel)'
              % (len(proxies), gen_fix.GEN_WORKERS), flush=True)
        import join_fix
        join_fix.apply(main3)
    except Exception as exc:
        print('[FIX] generator patch failed: %s' % exc, flush=True)


def _hooked_import(name, *args, **kwargs):
    module = _real_import(name, *args, **kwargs)
    if name == 'main3' and not _applied[0]:
        _applied[0] = True
        _patch(module)
    return module


builtins.__import__ = _hooked_import
print('[FIX] startup hook loaded', flush=True)
