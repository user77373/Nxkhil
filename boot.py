"""Start file for the panel.

It loads panel.py as a module, applies panel_fix, then starts the server, so
the fixes are active before any route or launch job is registered.
"""

import os
import sys
from pathlib import Path

# Capture panel stdout/stderr to a log file so the admin can view panel logs
# from the dashboard (not just worker logs).
try:
    _data_dir = Path(os.environ.get("DATA_DIR") or os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or str(Path(__file__).resolve().parent))
    _runtime = _data_dir / "runtime"
    _logs = _runtime / "logs"
    _logs.mkdir(parents=True, exist_ok=True)
    _panel_log = open(_logs / "panel.log", "a", encoding="utf-8", buffering=1)

    class _Tee:
        def __init__(self, *streams):
            self.streams = streams
        def write(self, data):
            for s in self.streams:
                try:
                    s.write(data)
                    s.flush()
                except Exception:
                    pass
            return len(data) if data else 0
        def flush(self):
            for s in self.streams:
                try:
                    s.flush()
                except Exception:
                    pass
        def __getattr__(self, name):
            return getattr(self.streams[0], name)

    sys.stdout = _Tee(sys.stdout, _panel_log)
    sys.stderr = _Tee(sys.stderr, _panel_log)
    print("[FIX] panel log capture ON -> %s" % (_logs / "panel.log"), flush=True)
except Exception as _e:
    print("[FIX] panel log capture failed: %s" % _e, flush=True)

import panel
import panel_fix

panel_fix.apply(panel)

if __name__ == "__main__":
    raise SystemExit(panel.main())