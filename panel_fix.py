"""Panel improvements loaded by boot.py.

1. Worker output (login, clan join, errors) is printed to the panel log, so the
   Railway logs show why a guild join failed.
2. A failed guild join now gives a clear message in the dashboard.
3. The dashboard gets a big "processing" view while a launch runs.
4. The Stop button works: launches carry their name, a stop also cancels a
   launch that is still making accounts, and old rows never stay "running".
"""

import time

OVERLAY = """
<style>
.proc-overlay{position:fixed;inset:0;background:rgba(8,12,24,.84);display:flex;align-items:center;justify-content:center;z-index:9999;padding:16px}
.proc-overlay.hidden{display:none}
.proc-box{width:min(94vw,520px);background:#151a30;border:1px solid rgba(120,140,255,.3);border-radius:18px;padding:28px 22px;text-align:center;box-shadow:0 24px 60px rgba(0,0,0,.6);color:#eef2ff}
.proc-spin{width:62px;height:62px;margin:0 auto 18px;border:6px solid rgba(120,140,255,.22);border-top-color:#5b8cff;border-radius:50%;animation:procspin .9s linear infinite}
@keyframes procspin{to{transform:rotate(360deg)}}
.proc-box.done .proc-spin{display:none}
.proc-title{font-size:20px;font-weight:700;margin-bottom:10px}
.proc-msg{font-size:14px;color:#a7b0c8;min-height:42px;line-height:1.55}
.proc-time{font-size:32px;font-weight:700;margin:14px 0 8px}
.proc-note{font-size:12px;color:#8892aa;line-height:1.5;margin-bottom:16px}
.proc-bar{height:6px;border-radius:99px;background:rgba(255,255,255,.08);overflow:hidden;margin:12px 0 14px}
.proc-bar i{display:block;height:100%;width:35%;background:linear-gradient(90deg,#5b8cff,#8f6bff);animation:procbar 1.6s ease-in-out infinite}
@keyframes procbar{0%{margin-left:-35%}100%{margin-left:100%}}
</style>
<div id="procOverlay" class="proc-overlay hidden">
  <div class="proc-box" id="procBox">
    <div class="proc-spin"></div>
    <div class="proc-title" id="procTitle">Bot launch ho raha hai...</div>
    <div class="proc-msg" id="procMsg">Shuru ho raha hai...</div>
    <div class="proc-bar"><i></i></div>
    <div class="proc-time" id="procTime">0:00</div>
    <div class="proc-note">Pehle accounts banenge, phir guild join hoga. 1-3 minute lag sakte hain. Yeh page khula rakhein.</div>
    <button class="btn secondary" id="procClose" onclick="procHide()" disabled>Band karein</button>
  </div>
</div>
<script>
(function(){
  if(window.__procFix) return; window.__procFix=true;
  var timer=null,poll=null,t0=0;
  function el(id){return document.getElementById(id);}
  function ov(){return el('procOverlay');}
  window.procHide=function(){ if(!el('procClose').disabled){ ov().classList.add('hidden'); } };
  function tick(){ var s=Math.floor((Date.now()-t0)/1000); el('procTime').textContent=Math.floor(s/60)+':'+String(s%60).padStart(2,'0'); }
  function show(){
    t0=Date.now();
    el('procBox').classList.remove('done');
    el('procClose').disabled=true;
    el('procTitle').textContent='Bot launch ho raha hai...';
    el('procMsg').textContent='Shuru ho raha hai...';
    ov().classList.remove('hidden');
    if(timer) clearInterval(timer);
    timer=setInterval(tick,1000); tick(); watch();
  }
  function watch(){
    if(poll) clearInterval(poll);
    poll=setInterval(function(){
      var m=el('launchMsg');
      if(m && m.textContent) el('procMsg').textContent=m.textContent;
      var b=el('launchBtn');
      if(b && !b.disabled){
        clearInterval(poll); poll=null;
        if(timer){clearInterval(timer); timer=null;}
        el('procBox').classList.add('done');
        el('procClose').disabled=false;
        setTimeout(function(){ if(!el('procClose').disabled) ov().classList.add('hidden'); },5000);
      }
    },600);
  }
  window.addEventListener('load',function(){
    var orig=window.launchBot;
    if(typeof orig!=='function') return;
    window.launchBot=function(){
      var i=el('guildUid');
      if(!i || !String(i.value||'').trim()) return orig.apply(this,arguments);
      show();
      var r=orig.apply(this,arguments);
      if(r && r.catch) r.catch(function(){ el('procClose').disabled=false; });
      return r;
    };
  });
})();
</script>
"""

JOIN_OK = ("join request sent", "already in a clan", "already in clan")

REGION_ALIASES = {"US": "US", "NA": "US", "IND": "IND", "IN": "IND", "ID": "IND",
                  "BD": "BD", "BGD": "BD"}
REGION_NAMES = {"BD": "Bangladesh (BD)", "IND": "India (IND)", "US": "US"}


def _clean_region(value):
    """Only US, IND or BD are accepted. Anything else falls back to BD."""
    raw = str(value or "").strip().upper()
    return REGION_ALIASES.get(raw, "BD")


def _join_message(detail, region):
    low = str(detail or "").lower()
    if not low:
        return ""
    name = REGION_NAMES.get(_clean_region(region), "BD")
    if "clan_not_found" in low or "clan not found" in low:
        return ("Guild UID %s server par nahi mila. Guild UID check karein aur "
                "usi server ka Guild UID dalein." % name)
    if "signature is invalid" in low or " 401 " in low:
        return ("%s server ne join reject kiya (galat server). "
                "Us server ka Guild UID dalein jahan guild bana hai." % name)
    if "join status:" in low:
        return "Guild join nahi hua: %s" % detail.strip()[-150:]
    return ""


def _make_wait_for_join(panel):
    import asyncio
    import time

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
                if "[clan]" in low or "[join]" in low:
                    last_join = clean
                # Terminal success: one marker per account that actually joined.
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

    return _wait_for_join


def _make_launch_flow(panel):
    orig = panel.PanelState._launch_flow

    async def _launch_flow(self, user_id, name, guild_id, region, job):
        self._join_detail = ""
        await orig(self, user_id, name, guild_id, region, job)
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

    return _launch_flow


def _make_list_launches(panel):
    def list_launches(self, user_id):
        conn = panel.db_conn()
        rows = conn.execute(
            "SELECT id, name, guild_id, status, start_time, end_time, duration_s, accounts "
            "FROM launches WHERE user_id=? ORDER BY id DESC LIMIT 50",
            (user_id,)).fetchall()
        out = []
        for r in rows:
            name = r["name"] or ""
            obj = self.processes.get(name) if name else None
            if obj is not None:
                if obj.status == "running" and obj.proc and obj.proc.returncode is None:
                    st = "running"
                    dur = int(time.time() - obj.started_at) if obj.started_at else 0
                else:
                    st = obj.status
                    dur = r["duration_s"] or 0
            else:
                st = r["status"]
                dur = r["duration_s"] or 0
                if st == "running":
                    # No live process (server restarted or worker gone).
                    st = "stopped"
            if st != "running" and r["status"] == "running":
                conn.execute("UPDATE launches SET status=?, end_time=?, duration_s=? WHERE id=?",
                             (st, r["end_time"] or panel.now_str(), dur, r["id"]))
            out.append({
                "id": r["id"],
                "name": name,
                "guild_id": r["guild_id"],
                "status": st,
                "start_time": r["start_time"],
                "end_time": r["end_time"] or "-",
                "duration_s": dur,
                "accounts": r["accounts"],
            })
        conn.commit()
        conn.close()
        return out

    return list_launches


def _make_stop_process(panel):
    orig = panel.PanelState.stop_process

    async def stop_process(self, name: str) -> dict:
        obj = self.processes.get(name)
        if obj is not None:
            res = await orig(self, name)
        else:
            res = {"ok": True, "name": name}
        # Also stop the launch job while accounts are still being made.
        task = self.job_tasks.get(name)
        if task is not None:
            task.cancel()
        job = self.jobs.get(name)
        if job is not None and not job.get("done"):
            job.update(stage="stopped", done=True, ok=False,
                       message="Aap ne stop kiya", error="Launch stop ho gaya.")
        conn = panel.db_conn()
        conn.execute("UPDATE launches SET status='stopped', end_time=?, duration_s=? "
                     "WHERE name=? AND status='running'",
                     (panel.now_str(), 0, name))
        conn.commit()
        conn.close()
        print("[FIX] stop request done for %s" % name, flush=True)
        return res

    return stop_process


def _make_bot_launch(panel):
    from aiohttp import web

    async def handle_bot_launch(request):
        u = panel.require_auth(request)
        if not u:
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        body = await panel.json_body(request)
        guild_id = str(body.get("guild_id") or "").strip()
        region = _clean_region(body.get("region"))
        price = float(panel.get_setting("launch_price", "10") or 10)
        bal = panel.get_wallet(u["id"])
        if bal < price:
            return web.json_response(
                {"ok": False, "error": f"Insufficient balance. Need {price}, have {bal}. Please add funds first.",
                 "insufficient_balance": True, "launch_price": price, "balance": bal}, status=400)
        if panel.STATE.is_running(u["id"], guild_id):
            return web.json_response({"ok": False, "error": "Already running for this guild"}, status=400)
        print("[FIX] launch guild=%s region=%s" % (guild_id, region), flush=True)
        res = await panel.STATE.start_process(u["id"], guild_id, region)
        return web.json_response(res)

    return handle_bot_launch


def _make_bot_stop(panel):
    from aiohttp import web

    async def handle_bot_stop(request):
        u = panel.require_auth(request)
        if not u:
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        body = await panel.json_body(request)
        name = str(body.get("name") or "").strip()
        if not name:
            return web.json_response({"ok": False, "error": "Launch name missing"}, status=400)
        conn = panel.db_conn()
        row = conn.execute("SELECT user_id FROM launches WHERE name=? ORDER BY id DESC LIMIT 1",
                           (name,)).fetchone()
        conn.close()
        owned = name.startswith("u%s_g" % u["id"])
        if row is not None:
            owned = owned or row["user_id"] == u["id"]
        if not owned:
            return web.json_response({"ok": False, "error": "Not allowed"}, status=403)
        res = await panel.STATE.stop_process(name)
        return web.json_response(res)

    return handle_bot_stop


def _make_load_bot_accounts(panel):
    orig = panel.load_bot_accounts

    def load_bot_accounts():
        accounts = orig()
        try:
            import join_fix
            bad = join_fix.banned_uids()
        except Exception:
            try:
                import sys as _s
                _s.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import join_fix as _jf
                bad = _jf.banned_uids()
            except Exception:
                bad = set()
        if not bad:
            return accounts
        keep = [a for a in accounts if str(a.get("uid")) not in bad]
        if len(keep) != len(accounts):
            print("[FIX] skipped %d banned account(s), new ones will be made"
                  % (len(accounts) - len(keep)), flush=True)
        return keep

    return load_bot_accounts


def _make_index(panel):
    from aiohttp import web

    async def handle_index(request):
        try:
            html = panel.INDEX_FILE.read_text(encoding="utf-8")
        except Exception:
            return web.Response(text="index.html not found", status=500)
        if 'id="procOverlay"' not in html and "</body>" in html:
            html = html.replace("</body>", OVERLAY + "</body>", 1)
        return web.Response(text=html, content_type="text/html",
                            headers={"Cache-Control": "no-store, max-age=0"})

    return handle_index


def _make_admin_reset(panel):
    from aiohttp import web

    async def handle_admin_reset_all(request):
        u = panel.require_auth(request)
        if not u or not u["is_admin"]:
            return web.json_response({"ok": False, "error": "forbidden"}, status=403)
        body = await panel.json_body(request)
        if str(body.get("confirm") or "").strip() != "RESET ALL DATA":
            return panel.fail("Confirmation phrase galat hai. 'RESET ALL DATA' type karein.")
        conn = panel.db_conn()
        try:
            conn.execute("DELETE FROM launches")
            conn.execute("DELETE FROM orders")
            conn.execute("DELETE FROM sessions")
            conn.execute("DELETE FROM wallets")
            conn.execute("DELETE FROM users WHERE is_admin=0")
            conn.commit()
        finally:
            conn.close()
        return panel.ok(message="All user data reset ho gaya.")

    return handle_admin_reset_all


def _make_admin_logs(panel):
    from aiohttp import web

    async def handle_admin_logs(request):
        u = panel.require_auth(request)
        if not u or not u["is_admin"]:
            return web.json_response({"ok": False, "error": "forbidden"}, status=403)
        name = str(request.query.get("name") or "").strip()
        try:
            tail = int(request.query.get("tail") or 500)
        except Exception:
            tail = 500
        if tail < 10:
            tail = 10
        if tail > 10000:
            tail = 10000
        download = str(request.query.get("download") or "").strip() in ("1", "true", "yes")

        # List available log files (from disk + live processes)
        files = []
        try:
            for f in sorted(panel.LOG_DIR.iterdir()):
                if f.is_file():
                    files.append(f.name)
        except Exception:
            pass
        for pname in panel.STATE.processes:
            fname = pname + ".log"
            if fname not in files:
                files.append(fname)
        # Combined option so admin can see ALL logs at once.
        if files:
            files = ["__ALL__"] + files

        if not name:
            return web.json_response({"ok": True, "files": files, "content": "", "name": ""})

        # Read requested log
        content = ""
        if name == "__ALL__":
            chunks = []
            for fname in files[1:]:
                clean = fname
                proc_name = clean[:-4] if clean.endswith(".log") else clean
                obj = panel.STATE.processes.get(proc_name)
                part = ""
                if obj is not None and hasattr(obj, "lines"):
                    lines = list(obj.lines)
                    part = "\n".join(lines[-tail:])
                else:
                    log_path = panel.LOG_DIR / clean
                    try:
                        if log_path.exists():
                            with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
                                all_lines = fh.readlines()
                            part = "".join(all_lines[-tail:])
                        else:
                            part = "(log file not found)"
                    except Exception as exc:
                        part = "Error reading log: %s" % exc
                chunks.append("===== %s =====\n%s" % (fname, part))
            content = "\n\n".join(chunks)
        else:
            clean = name.replace(" (live)", "")
            proc_name = clean[:-4] if clean.endswith(".log") else clean
            obj = panel.STATE.processes.get(proc_name)
            if obj is not None and hasattr(obj, "lines"):
                lines = list(obj.lines)
                content = "\n".join(lines[-tail:])
            else:
                log_path = panel.LOG_DIR / clean
                try:
                    if log_path.exists():
                        with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
                            all_lines = fh.readlines()
                        content = "".join(all_lines[-tail:])
                    else:
                        content = "(log file not found)"
                except Exception as exc:
                    content = "Error reading log: %s" % exc

        if download:
            import io
            resp = web.Response(text=content, content_type="text/plain",
                                headers={"Content-Disposition": "attachment; filename=\"%s\"" % (name if name != "__ALL__" else "all_logs.txt")})
            return resp

        return web.json_response({"ok": True, "files": files, "content": content,
                                 "name": name})

    return handle_admin_logs


def apply(panel):
    """Patch the panel module in place. Safe to call more than once."""
    if getattr(panel, "_panel_fix_on", False):
        return panel
    panel._panel_fix_on = True
    panel.PanelState._wait_for_join = _make_wait_for_join(panel)
    panel.PanelState._launch_flow = _make_launch_flow(panel)
    panel.handle_index = _make_index(panel)
    panel.PanelState.list_launches = _make_list_launches(panel)
    panel.PanelState.stop_process = _make_stop_process(panel)
    panel.handle_bot_launch = _make_bot_launch(panel)
    panel.handle_bot_stop = _make_bot_stop(panel)
    panel.load_bot_accounts = _make_load_bot_accounts(panel)
    panel.handle_admin_reset_all = _make_admin_reset(panel)
    panel.handle_admin_logs = _make_admin_logs(panel)
    # Disable stale clan_state cache: accounts must always attempt join.
    _orig_prepare_main3 = panel.prepare_main3
    def _prepare_main3():
        m = _orig_prepare_main3()
        try:
            m.CLAN_STATE_FILE = "/tmp"
        except Exception:
            pass
        # Filter banned accounts out of load_accounts so the worker never
        # tries to log in dead accounts (already in another clan).
        try:
            import join_fix as _jf
            bad = _jf.banned_uids()
        except Exception:
            try:
                import sys as _s
                _s.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import join_fix as _jf
                bad = _jf.banned_uids()
            except Exception:
                bad = set()
        if bad:
            _orig_load = getattr(m, "load_accounts", None)
            if callable(_orig_load):
                def _filtered_load():
                    try:
                        accs = _orig_load() or []
                    except Exception:
                        return []
                    keep = [a for a in accs if str(a.get("uid") or a.get("account_id") or "") not in bad]
                    if len(keep) != len(accs):
                        print("[FIX] run_worker: skipped %d banned account(s), need fresh ones"
                              % (len(accs) - len(keep)), flush=True)
                    return keep
                m.load_accounts = _filtered_load
        return m
    panel.prepare_main3 = _prepare_main3
    # Register the admin reset route even though panel.build_app is the original.
    _orig_build_app = panel.build_app
    def _build_app():
        app = _orig_build_app()
        try:
            app.router.add_post("/api/admin/reset-all", panel.handle_admin_reset_all)
        except Exception as exc:
            print("[FIX] admin reset route register failed: %s" % exc, flush=True)
        try:
            app.router.add_get("/api/admin/logs", panel.handle_admin_logs)
        except Exception as exc:
            print("[FIX] admin logs route register failed: %s" % exc, flush=True)
        return app
    panel.build_app = _build_app
    print("[FIX] panel patch ON (live worker logs, join errors, launch view, stop button, "
          "skip banned accounts, server picker US/IND/BD, admin reset-all, admin logs viewer)", flush=True)
    return panel
