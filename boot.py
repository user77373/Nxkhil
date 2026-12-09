"""Start file for the panel.

It loads panel.py as a module, applies panel_fix, then starts the server, so
the fixes are active before any route or launch job is registered.
"""

import panel
import panel_fix

panel_fix.apply(panel)

if __name__ == "__main__":
    raise SystemExit(panel.main())
