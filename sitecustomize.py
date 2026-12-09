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
