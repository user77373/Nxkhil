"""Panel improvements loaded by boot.py.

1. Worker output (login, clan join, errors) is printed to the panel log, so the
   Railway logs show why a guild join failed.
2. A failed guild join now gives a clear message in the dashboard.
3. The dashboard gets a big "processing" view while a launch runs.
"""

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
    <div class="proc-note">Pehle accounts banenge, phir guild join hoga. 3-5 minute lag sakte hain. Yeh page khula rakhein.</div>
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

JOIN_OK = ("join request sent", "already in a clan", "already in clan (saved)")


def _join_message(detail, region):
    low = str(detail or "").lower()
    if not low:
        return ""
    if "clan_not_found" in low or "clan not found" in low:
        return ("Guild UID is region me nahi mila. Accounts %s region ke hain, "
                "isliye is Guild UID se join nahi hua. Sahi Guild UID (usi region "
                "ka) dalein ya us region ke proxy add karein." % (str(region or "US").upper()))
    if "signature is invalid" in low or " 401 " in low:
        return ("Guild server ne join request reject ki (region mismatch). "
                "Isi region ka Guild UID dalein.")
    if "join status:" in low:
        return "Guild join nahi hua: %s" % detail.strip()[-150:]
    return ""


def _make_wait_for_join(panel):
    import asyncio
    import time

    async def _wait_for_join(self, obj, timeout: int = 180) -> bool:
        deadline = time.time() + timeout
        seen = 0
        last_join = ""
        while time.time() < deadline:
            lines = list(obj.lines)
            for line in lines[seen:]:
                print("[WORKER %s] %s" % (obj.name, line), flush=True)
                low = line.lower()
                if "[clan]" in low:
                    last_join = line
                if any(m in low for m in JOIN_OK):
                    self._join_detail = ""
                    return True
                if "[banned]" in low or "login failed" in low:
                    self._join_detail = line
                    return False
            seen = len(lines)
            job = self.jobs.get(obj.name)
            if job and job.get("stage") == "joining":
                tail = last_join.split("|")[-1].strip() if last_join else "accounts login ho rahe hain"
                job["message"] = "Guild %s me join chal raha hai... %s" % (
                    obj.guild_id, tail[:110])
            if obj.proc is None or obj.proc.returncode is not None:
                break
            await asyncio.sleep(2)
        self._join_detail = last_join
        return False

    return _wait_for_join


def _make_launch_flow(panel):
    orig = panel.PanelState._launch_flow

    async def _launch_flow(self, user_id, name, guild_id, region, job):
        self._join_detail = ""
        await orig(self, user_id, name, guild_id, region, job)
        detail = str(getattr(self, "_join_detail", "") or "")
        if detail:
            print("[PANEL] guild join detail: %s" % detail, flush=True)
        if job.get("done") and not job.get("ok"):
            msg = _join_message(detail, region)
            if msg:
                job["error"] = msg
                job["message"] = msg

    return _launch_flow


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


def apply(panel):
    """Patch the panel module in place. Safe to call more than once."""
    if getattr(panel, "_panel_fix_on", False):
        return panel
    panel._panel_fix_on = True
    panel.PanelState._wait_for_join = _make_wait_for_join(panel)
    panel.PanelState._launch_flow = _make_launch_flow(panel)
    panel.handle_index = _make_index(panel)
    print("[FIX] panel patch ON (live worker logs, join errors, launch view)", flush=True)
    return panel
