#!/usr/bin/env python3
"""
Decoded Nikhil BR Rank Web Dashboard
Modern web interface for controlling BR Matchmaking and Account Management.
Compatible with Railway, Docker, VPS, and local execution.
"""
import asyncio
import os
import time
import sys
import json
import hmac
import hashlib
import signal
from pathlib import Path
import aiohttp
import shutil
from aiohttp import web

ROOT = Path(__file__).resolve().parent
ACCS_FILE = ROOT / "accs.txt"
USERS_FILE = ROOT / "panel_users.json"
OWNERS_FILE = ROOT / "account_owners.json"

# State management
current_process = None
log_subscribers = {}  # queue -> username
recent_logs = []  # (owner, line)
current_owner = None
user_processes = {}  # owner key -> running process (one per user)
RUNS_DIR = Path(os.environ.get('PANEL_RUNS_DIR', '/tmp/panel_runs'))
MAX_PARALLEL = int(os.environ.get('MAX_PARALLEL_TASKS', '6') or 6)
MAX_RECENT_LOGS = 200

def railway_log(line: str):
    # Railway shows everything printed to stdout in its Deploy Logs
    try:
        print(f"[PANEL {time.strftime('%Y-%m-%d %H:%M:%S')}] {line}", flush=True)
    except Exception:
        pass

def broadcast_log(line: str, owner=None):
    # Each log line belongs to the user who started the task; only they see it
    owner = owner or current_owner or "system"
    railway_log(f"({owner}) {line}")
    recent_logs.append((owner, line))
    if len(recent_logs) > MAX_RECENT_LOGS:
        recent_logs.pop(0)
    for queue, uname in list(log_subscribers.items()):
        if uname != owner:
            continue
        try:
            queue.put_nowait(line)
        except Exception:
            pass

async def read_stream(stream, prefix="", owner=None):
    while True:
        line = await stream.readline()
        if not line:
            break
        text = line.decode('utf-8', errors='replace').rstrip()
        broadcast_log(f"{prefix}{text}", owner)


def load_panel_users():
    if not USERS_FILE.exists():
        return []
    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return data
            elif isinstance(data, dict):
                return data.get("users", [])
    except Exception:
        pass
    return []

def save_panel_users(users):
    try:
        with open(USERS_FILE, "w", encoding="utf-8") as f:
            json.dump({"users": users}, f, indent=2)
    except Exception as e:
        print(f"Error saving users file: {e}")

def load_saved_accounts():
    if not ACCS_FILE.exists():
        return []
    results = []
    with open(ACCS_FILE, "r", encoding="utf-8", errors="ignore") as f:
        for idx, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("|")
            uid = parts[0].strip() if len(parts) > 0 else ""
            pwd = parts[1].strip() if len(parts) > 1 else ""
            region = parts[3].strip() if len(parts) > 3 and parts[3] else (parts[2].strip() if len(parts) > 2 and parts[2] else "IND")
            is_valid = bool(uid.isdigit() and len(uid) >= 6 and len(pwd) >= 6)
            results.append({
                "index": idx,
                "raw": line,
                "uid": uid,
                "has_pwd": bool(pwd),
                "region": region,
                "valid": is_valid
            })
    return results

def load_owners():
    try:
        with open(OWNERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def save_owners(owners):
    try:
        with open(OWNERS_FILE, "w", encoding="utf-8") as f:
            json.dump(owners, f, indent=2)
    except Exception as e:
        print(f"Error saving owners file: {e}")

def admin_owner_name():
    return ADMIN_USER or "admin"

def owner_of(uid, owners):
    # Accounts without an owner (old ones / generator) belong to the Master Admin
    return owners.get(uid) or admin_owner_name()

def accounts_for_user(user):
    accounts = load_saved_accounts()
    owners = load_owners()
    me = user.get("username") if user else ""
    if user and user.get("is_admin"):
        me = admin_owner_name()
    mine = []
    for a in accounts:
        o = owner_of(a.get("uid", ""), owners)
        if o == me:
            a = dict(a); a["owner"] = o
            mine.append(a)
    return mine

def write_accounts(accounts):
    with open(ACCS_FILE, "w", encoding="utf-8") as f:
        for acc in accounts:
            f.write(acc["raw"] + "\n")

def set_owner(line, user):
    uid = line.split("|")[0].strip()
    if not uid:
        return
    owners = load_owners()
    owners[uid] = admin_owner_name() if user.get("is_admin") else user.get("username")
    save_owners(owners)

# HTML Dashboard Page
HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Decoded Nikhil - BR Rank Web Panel</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <style>
    @import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;600;700&family=Inter:wght@400;600;700&display=swap');
    body { font-family: 'Inter', sans-serif; background-color: #0b0f19; color: #f3f4f6; }
    .mono { font-family: 'JetBrains Mono', monospace; }
    .neon-border { border: 1px solid rgba(59, 130, 246, 0.4); box-shadow: 0 0 15px rgba(59, 130, 246, 0.15); }
    .terminal-scroll::-webkit-scrollbar { width: 6px; }
    .terminal-scroll::-webkit-scrollbar-thumb { background: #374151; border-radius: 4px; }
  </style>
</head>
<body class="min-h-screen p-4 sm:p-6 lg:p-8">
  <div class="max-w-6xl mx-auto space-y-6">
    
    <!-- Top Header -->
    <header class="flex flex-col sm:flex-row justify-between items-start sm:items-center bg-gray-900/90 backdrop-blur p-5 rounded-2xl neon-border">
      <div class="flex items-center space-x-3.5">
        <div class="w-12 h-12 flex-shrink-0 filter drop-shadow-[0_0_12px_rgba(56,189,248,0.5)] transition-transform hover:scale-105">
          <svg viewBox="0 0 120 120" fill="none" xmlns="http://www.w3.org/2000/svg" class="w-full h-full">
  <defs>
    <linearGradient id="shieldGrad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#00f2fe"/>
      <stop offset="50%" stop-color="#4facfe"/>
      <stop offset="100%" stop-color="#7f00ff"/>
    </linearGradient>
    <linearGradient id="coreGrad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#38bdf8"/>
      <stop offset="50%" stop-color="#818cf8"/>
      <stop offset="100%" stop-color="#c084fc"/>
    </linearGradient>
    <linearGradient id="darkBg" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#0f172a"/>
      <stop offset="100%" stop-color="#020617"/>
    </linearGradient>
    <filter id="neonGlow" x="-20%" y="-20%" width="140%" height="140%">
      <feDropShadow dx="0" dy="0" stdDeviation="4" flood-color="#38bdf8" flood-opacity="0.6"/>
    </filter>
  </defs>
  <!-- Outer Cyber Hex Shield -->
  <polygon points="60,6 110,30 110,78 60,114 10,78 10,30" fill="url(#darkBg)" stroke="url(#shieldGrad)" stroke-width="3" filter="url(#neonGlow)"/>
  <!-- Tech Circuit Accent Ring -->
  <polygon points="60,15 101,35 101,73 60,103 19,73 19,35" fill="none" stroke="#38bdf8" stroke-width="1.2" stroke-dasharray="8 4" opacity="0.45"/>
  <!-- Corner Tech Accents -->
  <line x1="60" y1="6" x2="60" y2="15" stroke="#38bdf8" stroke-width="2"/>
  <line x1="10" y1="30" x2="19" y2="35" stroke="#38bdf8" stroke-width="2"/>
  <line x1="110" y1="30" x2="101" y2="35" stroke="#38bdf8" stroke-width="2"/>
  <line x1="110" y1="78" x2="101" y2="73" stroke="#818cf8" stroke-width="2"/>
  <line x1="10" y1="78" x2="19" y2="73" stroke="#818cf8" stroke-width="2"/>
  <line x1="60" y1="114" x2="60" y2="103" stroke="#c084fc" stroke-width="2"/>
  <!-- Cyber Wings / Crossbars -->
  <path d="M28 42 L42 42 L48 50 L34 50 Z" fill="url(#coreGrad)" opacity="0.75"/>
  <path d="M92 42 L78 42 L72 50 L86 50 Z" fill="url(#coreGrad)" opacity="0.75"/>
  <path d="M25 54 L38 54 L44 60 L31 60 Z" fill="url(#coreGrad)" opacity="0.6"/>
  <path d="M95 54 L82 54 L76 60 L89 60 Z" fill="url(#coreGrad)" opacity="0.6"/>
  <path d="M30 64 L40 64 L44 68 L34 68 Z" fill="url(#coreGrad)" opacity="0.45"/>
  <path d="M90 64 L80 64 L76 68 L86 68 Z" fill="url(#coreGrad)" opacity="0.45"/>
  <!-- Center Aggressive Cyber Lightning / Crest -->
  <path d="M64 22 L40 56 L56 56 L50 94 L80 50 L62 50 Z" fill="url(#shieldGrad)" filter="url(#neonGlow)"/>
  <!-- Center Glowing Nodes -->
  <circle cx="60" cy="53" r="2.5" fill="#ffffff"/>
  <circle cx="60" cy="18" r="2" fill="#38bdf8"/>
  <circle cx="60" cy="98" r="2" fill="#c084fc"/>
</svg>
        </div>
        <div>
          <div class="flex items-center gap-2 flex-wrap">
            <h1 class="text-xl sm:text-2xl font-bold bg-gradient-to-r from-cyan-400 via-blue-400 to-indigo-400 bg-clip-text text-transparent">
              Decoded Nikhil
            </h1>
            <a href="https://t.me/Decoxed_nxkhil0" target="_blank" rel="noopener noreferrer" class="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-sky-500/10 hover:bg-sky-500/20 border border-sky-500/30 text-sky-400 text-[11px] font-semibold transition">
              <svg class="w-3.5 h-3.5 fill-current" viewBox="0 0 24 24"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm4.64 6.8c-.15 1.58-.8 5.42-1.13 7.19-.14.75-.42 1-.68 1.03-.58.05-1.02-.38-1.58-.75-.88-.58-1.38-.94-2.23-1.5-.99-.65-.35-1.01.22-1.59.15-.15 2.71-2.48 2.76-2.69a.2.2 0 00-.05-.18c-.06-.05-.14-.03-.21-.02-.09.02-1.49.95-4.22 2.79-.4.27-.76.41-1.08.4-.36-.01-1.04-.2-1.55-.37-.63-.2-1.12-.31-1.08-.66.02-.18.27-.36.75-.55 2.92-1.27 4.86-2.11 5.83-2.51 2.78-1.16 3.35-1.36 3.73-1.36.08 0 .27.02.39.12.1.08.13.19.14.27-.01.06.01.24 0 .38z"/></svg>
              <span>@Decoxed_nxkhil0</span>
            </a>
          </div>
          <p class="text-xs text-gray-400">BR Rank Squad Control Web Dashboard</p>
        </div>
      </div>
      <div class="mt-4 sm:mt-0 flex items-center space-x-2.5 flex-wrap gap-y-2">
        <a href="https://t.me/Decoxed_nxkhil0" target="_blank" rel="noopener noreferrer" class="px-3 py-1.5 rounded-lg bg-sky-500/10 hover:bg-sky-500/20 border border-sky-500/30 text-sky-400 text-xs font-semibold shadow transition flex items-center gap-1.5">
          <svg class="w-3.5 h-3.5 fill-current" viewBox="0 0 24 24"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm4.64 6.8c-.15 1.58-.8 5.42-1.13 7.19-.14.75-.42 1-.68 1.03-.58.05-1.02-.38-1.58-.75-.88-.58-1.38-.94-2.23-1.5-.99-.65-.35-1.01.22-1.59.15-.15 2.71-2.48 2.76-2.69a.2.2 0 00-.05-.18c-.06-.05-.14-.03-.21-.02-.09.02-1.49.95-4.22 2.79-.4.27-.76.41-1.08.4-.36-.01-1.04-.2-1.55-.37-.63-.2-1.12-.31-1.08-.66.02-.18.27-.36.75-.55 2.92-1.27 4.86-2.11 5.83-2.51 2.78-1.16 3.35-1.36 3.73-1.36.08 0 .27.02.39.12.1.08.13.19.14.27-.01.06.01.24 0 .38z"/></svg>
          <span>Telegram</span>
        </a>
        <div id="roleBadgeContainer" class="hidden"></div>
        <button id="navCreateUserBtn" onclick="focusUserManagement()" class="hidden flex items-center gap-1.5 px-3.5 py-1.5 rounded-full bg-gradient-to-r from-amber-500/25 via-orange-500/25 to-amber-600/25 border-2 border-amber-500/60 text-amber-300 text-xs font-bold hover:from-amber-500/40 hover:to-orange-500/40 transition shadow-md shadow-amber-500/20 cursor-pointer animate-pulse">
          <span>👑</span> <span>Create User (यूजर बनाएं)</span>
        </button>
        <div id="statusBadge" class="flex items-center space-x-2 px-3 py-1.5 rounded-full bg-emerald-500/10 border border-emerald-500/30 text-emerald-400 text-xs font-semibold">
          <span class="w-2 h-2 rounded-full bg-emerald-400 animate-pulse"></span>
          <span id="statusText">System Ready</span>
        </div>
        <button onclick="stopProcess()" id="stopBtn" class="hidden px-3 py-1.5 rounded-lg bg-red-600 hover:bg-red-700 text-white text-xs font-semibold shadow transition">
          ⏹ Stop Task
        </button>
        <a href="/logout" class="px-3 py-1.5 rounded-lg bg-gray-800 hover:bg-gray-700 text-gray-300 text-xs font-semibold shadow transition flex items-center gap-1">
          <span>🚪</span> Logout
        </a>
      </div>
    </header>

    <!-- Regular Member Notice Banner (Shown only for non-admin accounts) -->
    <div id="regularUserBanner" class="hidden mb-6 bg-gradient-to-r from-blue-950/70 via-indigo-950/50 to-gray-900 border border-blue-500/30 p-4 rounded-2xl flex items-center justify-between gap-3 shadow-xl">
      <div class="flex items-center gap-3">
        <div class="w-10 h-10 rounded-xl bg-blue-500/15 border border-blue-500/30 flex items-center justify-center text-blue-300 text-lg shrink-0">
          🛡️
        </div>
        <div>
          <div class="text-xs font-bold text-blue-200 flex items-center gap-2">
            <span>Member Access Mode Active</span>
            <span class="text-[10px] bg-blue-500/20 text-blue-300 border border-blue-500/30 px-2 py-0.5 rounded font-mono">VIEWER MODE</span>
          </div>
          <p class="text-[11px] text-blue-300/80 mt-0.5">
            You are logged in with Member permissions. You can view the live console and match squads. Changing accounts, generating guest accounts, and modifying settings are restricted to the <b>Master Admin</b>.
          </p>
        </div>
      </div>
      <div class="shrink-0 text-right hidden sm:block">
        <span class="text-[10px] text-blue-400 font-mono bg-blue-950 border border-blue-800/50 px-2.5 py-1 rounded-lg">Protected by Master Admin</span>
      </div>
    </div>

    <!-- Main Grid -->
    <div class="grid grid-cols-1 lg:grid-cols-3 gap-6">
      
      <!-- Action Controls (Left Column) -->
      <div class="space-y-6 lg:col-span-1">
        
        <!-- Master Admin User Management Card (Only visible to Master Admin) -->
        <div id="adminUserManagementCard" class="bg-gradient-to-b from-gray-900/95 to-gray-900/85 p-5 rounded-2xl border-2 border-amber-500/60 shadow-2xl shadow-amber-950/40 space-y-4 transition-all duration-300 ring-2 ring-amber-500/20">
          <div class="flex items-start justify-between gap-3">
            <div>
              <h2 class="text-md font-bold text-gray-100 flex items-center gap-2">
                <span class="w-8 h-8 rounded-xl bg-gradient-to-br from-amber-500/20 to-orange-500/20 border border-amber-500/30 flex items-center justify-center text-amber-400 text-base shadow-sm">👑</span>
                <span>Admin Special: Create User &amp; Password</span>
              </h2>
              <p class="text-xs text-amber-200/80 mt-1 font-medium">नया यूजर और पासवर्ड बनाएं — jisko bhi panel ka access dena ho uska login yahan banayein.</p>
            </div>
            <span class="shrink-0 text-[10px] bg-gradient-to-r from-amber-500/20 to-orange-500/20 text-amber-300 px-2.5 py-1 rounded-full border border-amber-500/40 font-bold uppercase tracking-wide flex items-center gap-1 shadow-sm">
              <span>⚡</span> MASTER ADMIN
            </span>
          </div>

          <!-- Quick 3-Step Guide Banner -->
          <div class="bg-amber-950/30 border border-amber-500/20 rounded-xl p-3 text-[11px] text-amber-200/90 space-y-1">
            <div class="font-semibold text-amber-300 flex items-center gap-1 text-xs">
              <span>📌</span> Kaise use karein (3 Simple Steps):
            </div>
            <ol class="list-decimal list-inside space-y-0.5 text-gray-300">
              <li>Neeche <b>Username</b> aur <b>Password</b> type karein.</li>
              <li><b>"Create User"</b> button dabayein.</li>
              <li><b>"Copy Login Details"</b> karke apne dost/customer ko Telegram ya WhatsApp pe send karein!</li>
            </ol>
          </div>

          <!-- Create User Form -->
          <div class="bg-gray-950/90 p-4 rounded-xl border border-gray-800 space-y-3 shadow-inner">
            <div class="text-xs font-semibold text-gray-200 flex items-center gap-1.5">
              <span>➕</span> <span>Create New User Login (नया लॉगिन जोड़ें)</span>
            </div>
            <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label class="text-[10px] font-semibold uppercase tracking-wider text-amber-400/90 block mb-1">
                  👤 Username (यूजरनेम)
                </label>
                <input type="text" id="newMemberUser" placeholder="jaise: rahul99" class="w-full bg-gray-900 border border-gray-700 focus:border-amber-500 rounded-lg px-3 py-2 text-xs text-gray-100 focus:outline-none transition font-mono">
              </div>
              <div>
                <label class="text-[10px] font-semibold uppercase tracking-wider text-amber-400/90 block mb-1">
                  🔑 Password (पासवर्ड)
                </label>
                <input type="text" id="newMemberPass" placeholder="jaise: pass123" class="w-full bg-gray-900 border border-gray-700 focus:border-amber-500 rounded-lg px-3 py-2 text-xs text-gray-100 focus:outline-none transition font-mono">
              </div>
            </div>
            <button id="btnCreateUser" onclick="createNewMember()" class="w-full bg-gradient-to-r from-amber-500 via-orange-500 to-amber-600 hover:from-amber-400 hover:to-orange-500 disabled:opacity-50 text-gray-950 font-bold py-2.5 rounded-xl text-xs shadow-lg shadow-amber-500/25 transition transform active:scale-95 flex items-center justify-center gap-2 cursor-pointer">
              <span class="text-sm">➕</span>
              <span>Create User &amp; Password / यूजर बनाएं</span>
            </button>
            <div id="createUserStatus" class="text-xs text-center min-h-[16px]"></div>

            <!-- Dynamic Success Box with Copy Action -->
            <div id="createdUserSuccessBox" class="hidden p-3 bg-emerald-950/40 border border-emerald-500/40 rounded-xl space-y-2">
              <div class="text-xs text-emerald-300 font-semibold flex items-center gap-1.5">
                <span>🎉</span> <span id="successBoxMsg">User Created Successfully!</span>
              </div>
              <button id="copyCreatedUserBtn" class="w-full bg-emerald-600 hover:bg-emerald-500 text-white font-semibold py-2 rounded-lg text-xs transition flex items-center justify-center gap-1.5 shadow-md cursor-pointer">
                <span>📋</span> <span>Copy Login Message (Send to Customer)</span>
              </button>
            </div>
          </div>

          <!-- List of Created Users -->
          <div class="space-y-2 pt-1">
            <div class="flex items-center justify-between text-xs text-gray-300 font-medium">
              <span class="flex items-center gap-1.5">
                <span>👥</span> <span>Active Users List (<span id="userCount" class="font-bold text-amber-400">0</span>)</span>
              </span>
              <button onclick="loadCreatedUsers()" class="text-[11px] text-amber-400 hover:text-amber-300 hover:underline flex items-center gap-1 cursor-pointer">
                <span>🔄</span> Refresh
              </button>
            </div>
            <div id="usersListContainer" class="space-y-2 max-h-60 overflow-y-auto terminal-scroll pr-1">
              <div class="text-xs text-gray-500 text-center py-3">Loading users...</div>
            </div>
          </div>
        </div>

        <!-- Start BR Matches Card -->
        <div class="bg-gray-900/80 p-5 rounded-2xl border border-gray-800 space-y-4">
          <div class="flex items-center justify-between">
            <h2 class="text-md font-bold text-gray-200 flex items-center gap-2">
              <span>🎯</span> Start BR Matches
            </h2>
            <span class="text-xs bg-blue-500/10 text-blue-400 px-2 py-0.5 rounded border border-blue-500/20 font-semibold">BR RANK</span>
          </div>
          <p class="text-xs text-gray-400 leading-relaxed">Runs parallel squad matches using accounts from accs.txt.</p>
          
          <div class="text-xs text-indigo-300 bg-indigo-950/40 border border-indigo-800/40 px-3 py-2 rounded-xl flex items-center justify-between">
            <span>Ready Squads:</span>
            <span id="readySquadsText" class="font-mono font-semibold text-cyan-300">0 Squads (0 bots)</span>
          </div>

          <div class="space-y-1.5">
            <label class="text-xs font-medium text-gray-300">Matches per Squad</label>
            <input type="number" id="matchRounds" value="5" min="1" max="1000" class="w-full bg-gray-950 border border-gray-700 rounded-xl px-3.5 py-2 text-sm text-gray-200 focus:outline-none focus:border-blue-500">
          </div>

          <!-- Auto-Loop / Repeat Setting -->
          <div class="bg-gray-950/80 p-3 rounded-xl border border-gray-800 space-y-2.5">
            <div class="flex items-center justify-between">
              <label class="text-xs font-semibold text-cyan-400 flex items-center gap-2 cursor-pointer select-none">
                <input type="checkbox" id="autoLoopToggle" onchange="toggleAutoLoop()" class="w-4 h-4 rounded bg-gray-900 border-gray-700 text-cyan-500 focus:ring-0">
                <span>🔁 Auto-Loop / Repeat Mode</span>
              </label>
              <span id="loopStatusBadge" class="text-[10px] px-2 py-0.5 rounded bg-gray-800 text-gray-400 font-mono">OFF</span>
            </div>
            <div id="loopDelaySection" class="hidden flex items-center justify-between gap-3 text-xs text-gray-400 pt-1 border-t border-gray-800/60">
              <span>Delay between rounds:</span>
              <div class="flex items-center gap-1.5 w-24">
                <input type="number" id="loopDelaySec" value="30" min="5" max="600" class="w-full bg-gray-900 border border-gray-700 rounded-lg px-2 py-1 text-xs text-center text-cyan-300 focus:outline-none focus:border-cyan-500 font-mono">
                <span class="text-[11px] text-gray-500">s</span>
              </div>
            </div>
            <div id="countdownBanner" class="hidden text-xs text-amber-300 bg-amber-950/40 border border-amber-800/50 p-2 rounded-lg text-center font-mono">
              Next round starting in <span id="countdownSec" class="font-bold text-amber-200">30</span>s...
            </div>
          </div>

          <div class="flex gap-2">
            <button onclick="startMatches()" id="launchBtn" class="flex-1 bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 text-white font-semibold py-2.5 rounded-xl shadow-lg shadow-blue-500/20 text-sm transition">
              🚀 Launch BR Matches
            </button>
            <button onclick="stopAutoLoop()" id="stopLoopBtn" class="hidden px-3 bg-red-900/60 hover:bg-red-800 text-red-300 border border-red-700/50 text-xs font-semibold rounded-xl transition">
              ⏹ Stop Loop
            </button>
          </div>
        </div>

        <!-- Guild Join Card -->
        <div id="guildJoinCard" class="bg-gray-900/80 p-5 rounded-2xl border border-gray-800 space-y-3.5">
          <div class="flex items-center justify-between">
            <h2 class="text-md font-bold text-gray-200 flex items-center gap-2">
              <span>🛡️</span> Guild Join
            </h2>
            <span class="text-xs bg-violet-500/10 text-violet-400 px-2 py-0.5 rounded border border-violet-500/20 font-semibold">CLAN</span>
          </div>
          <p class="text-xs text-gray-400 leading-relaxed">Send manual guild join requests using your saved accounts.</p>

          <div class="space-y-1.5">
            <label class="text-xs font-medium text-gray-300">Guild ID</label>
            <input type="number" id="guildIdInput" min="1" step="1" inputmode="numeric" placeholder="Enter Guild ID e.g. 3055876886" class="w-full bg-gray-950 border border-gray-700 rounded-xl px-3.5 py-2 text-sm text-gray-200 font-mono focus:outline-none focus:border-violet-500">
          </div>

          <button id="btnJoinGuild" onclick="joinGuild()" class="w-full bg-gradient-to-r from-violet-600 to-fuchsia-600 hover:from-violet-500 hover:to-fuchsia-500 disabled:opacity-50 text-white font-semibold py-2.5 rounded-xl shadow-lg shadow-violet-500/20 text-sm transition flex items-center justify-center gap-2 cursor-pointer">
            <span>🛡️</span> <span>Join Guild</span>
          </button>
          <div id="guildJoinStatus" class="text-[11px] text-center min-h-[14px]"></div>
        </div>

        <!-- Account Generator Card -->
        <div id="guestGenCard" class="bg-gray-900/80 p-5 rounded-2xl border border-gray-800 space-y-3.5">
          <div class="flex items-center justify-between">
            <h2 class="text-md font-bold text-gray-200 flex items-center gap-2">
              <span>👤</span> Guest Generator
            </h2>
            <span class="text-xs bg-cyan-500/10 text-cyan-400 px-2 py-0.5 rounded border border-cyan-500/20 font-semibold">Fast Gen</span>
          </div>

          <!-- Ban / Glory Warning Notice -->
          <div class="p-3 rounded-xl bg-amber-500/10 border border-amber-500/30 text-amber-300 space-y-1">
            <div class="flex items-center gap-1.5 font-semibold text-amber-400 text-xs">
              <span>⚠️</span> <span>Guest Account Warning</span>
            </div>
            <p class="text-[11px] text-amber-300/80 leading-relaxed">
              Guest accounts par ban risk rehta hai aur match mein <b>Glory kam milti hai</b>. High glory aur safe rank push ke liye real/bound accounts use karein.
            </p>
          </div>

          <div class="grid grid-cols-3 gap-2 sm:gap-3">
            <div class="space-y-1">
              <label class="text-xs font-medium text-gray-300">Count</label>
              <input type="number" id="genCount" value="4" min="1" max="20" class="w-full bg-gray-950 border border-gray-700 rounded-xl px-2.5 py-2 text-sm text-gray-200 focus:outline-none focus:border-cyan-500 font-mono">
            </div>
            <div class="space-y-1">
              <label class="text-xs font-medium text-gray-300">Region</label>
              <select id="genRegion" class="w-full bg-gray-950 border border-gray-700 rounded-xl px-2 py-2 text-xs text-gray-200 focus:outline-none focus:border-cyan-500 font-semibold">
                <option value="IND" selected>IND</option>
                <option value="BD">BD</option>
                <option value="PK">PK</option>
                <option value="SG">SG</option>
                <option value="ID">ID</option>
                <option value="TH">TH</option>
                <option value="ME">ME</option>
                <option value="BR">BR</option>
                <option value="NA">NA</option>
                <option value="EUROPE">EU</option>
              </select>
            </div>
            <div class="space-y-1">
              <label class="text-xs font-medium text-gray-300">Prefix</label>
              <input type="text" id="genName" value="Guest" class="w-full bg-gray-950 border border-gray-700 rounded-xl px-2.5 py-2 text-sm text-gray-200 focus:outline-none focus:border-cyan-500 font-mono">
            </div>
          </div>
          <button id="btnGenGuest" onclick="generateAccounts()" class="w-full bg-gradient-to-r from-cyan-600 to-teal-600 hover:from-cyan-500 hover:to-teal-500 disabled:opacity-50 text-white font-semibold py-2.5 rounded-xl shadow-lg shadow-cyan-500/20 text-sm transition flex items-center justify-center gap-2 cursor-pointer">
            <span>⚡</span> <span>Generate Guest Accounts</span>
          </button>
        </div>

        <!-- Quick Add Account (Split UID & Password) -->
        <div id="addAccountCard" class="bg-gray-900/80 p-5 rounded-2xl border border-gray-800 space-y-3.5">
          <div class="flex items-center justify-between">
            <h2 class="text-md font-bold text-gray-200 flex items-center gap-2">
              <span>➕</span> Add Account
            </h2>
            <div class="flex space-x-1 text-[11px]">
              <button onclick="switchAddMode('split')" id="tabSplitBtn" class="px-2.5 py-0.5 rounded bg-indigo-600 text-white font-medium">Split</button>
              <button onclick="switchAddMode('raw')" id="tabRawBtn" class="px-2.5 py-0.5 rounded bg-gray-800 text-gray-400 hover:text-gray-200 font-medium">Raw Line</button>
            </div>
          </div>

          <!-- Split Mode: UID & Password inputs separated -->
          <div id="addModeSplit" class="space-y-2.5">
            <div class="space-y-1">
              <label class="text-xs font-medium text-gray-300 flex justify-between">
                <span>Account UID</span>
                <span class="text-[10px] text-gray-500">Game UID / ID</span>
              </label>
              <input type="text" id="newAccUid" placeholder="e.g. 8523618593" class="w-full bg-gray-950 border border-gray-700 rounded-xl px-3 py-2 text-xs font-mono text-gray-200 focus:outline-none focus:border-indigo-500">
            </div>

            <div class="space-y-1">
              <label class="text-xs font-medium text-gray-300 flex justify-between">
                <span>Account Password / Token</span>
                <span class="text-[10px] text-gray-500">Auth Token</span>
              </label>
              <input type="text" id="newAccPwd" placeholder="e.g. EE30498AB07C857F346AE..." class="w-full bg-gray-950 border border-gray-700 rounded-xl px-3 py-2 text-xs font-mono text-gray-200 focus:outline-none focus:border-indigo-500">
            </div>

            <div class="space-y-1">
              <label class="text-xs font-medium text-gray-300">Server Region</label>
              <select id="newAccRegion" class="w-full bg-gray-950 border border-gray-700 rounded-xl px-3 py-2 text-xs text-gray-200 focus:outline-none focus:border-indigo-500">
                <option value="IND" selected>IND (India)</option>
                <option value="BD">BD (Bangladesh)</option>
                <option value="SG">SG (Singapore)</option>
                <option value="PK">PK (Pakistan)</option>
                <option value="NA">NA (North America)</option>
                <option value="BR">BR (Brazil)</option>
              </select>
            </div>

            <button id="btnAddAccSplit" onclick="addAccountSplit()" class="w-full bg-gradient-to-r from-indigo-600 to-purple-600 hover:from-indigo-500 hover:to-purple-500 disabled:opacity-50 text-white font-medium py-2 rounded-xl text-xs transition shadow-md shadow-indigo-600/20 cursor-pointer flex items-center justify-center gap-1.5">
              💾 Save Account to accs.txt
            </button>
          </div>

          <!-- Raw Line Mode -->
          <div id="addModeRaw" class="hidden space-y-2.5">
            <p class="text-[11px] text-gray-400">Paste raw line(s) in format <code>UID|PASSWORD||IND||||||4</code>:</p>
            <textarea id="newAccountLine" rows="3" placeholder="UID|PASSWORD||IND||||||4" class="w-full bg-gray-950 border border-gray-700 rounded-xl p-2.5 text-xs font-mono text-gray-200 focus:outline-none focus:border-indigo-500"></textarea>
            <button onclick="addAccountRaw()" class="w-full bg-gray-800 hover:bg-gray-700 text-gray-200 font-medium py-2 rounded-xl text-xs transition">
              Save Raw Line(s)
            </button>
          </div>

          <div id="addAccStatus" class="text-[11px] text-center min-h-[14px]"></div>
        </div>

        <!-- Telegram Alerts Card (Optional) -->
        <div id="telegramCard" class="bg-gray-900/80 p-5 rounded-2xl border border-gray-800 space-y-3">
          <div class="flex items-center justify-between cursor-pointer select-none" onclick="toggleTelegramCard()">
            <h2 class="text-md font-bold text-gray-200 flex items-center gap-2">
              <span>📢</span> Telegram Alerts
            </h2>
            <span id="tgCardArrow" class="text-xs text-gray-400">▼</span>
          </div>
          <div id="tgCardBody" class="space-y-3 pt-1">
            <p class="text-[11px] text-gray-400 leading-relaxed">
              Match set complete hone par Telegram bot se direct notification payein.
            </p>
            <div class="space-y-1">
              <label class="text-xs font-medium text-gray-300">Bot Token (from @BotFather)</label>
              <input type="password" id="tgBotToken" placeholder="123456:ABC-DEF1234ghIkl..." class="w-full bg-gray-950 border border-gray-700 rounded-xl px-3 py-1.5 text-xs text-gray-200 font-mono focus:outline-none focus:border-sky-500">
            </div>
            <div class="space-y-1">
              <label class="text-xs font-medium text-gray-300">Chat ID</label>
              <input type="text" id="tgChatId" placeholder="e.g. 512345678" class="w-full bg-gray-950 border border-gray-700 rounded-xl px-3 py-1.5 text-xs text-gray-200 font-mono focus:outline-none focus:border-sky-500">
            </div>
            <div class="flex items-center justify-between text-xs text-gray-300">
              <label class="flex items-center gap-1.5 cursor-pointer">
                <input type="checkbox" id="tgAlertsEnabled" class="w-3.5 h-3.5 rounded bg-gray-950 border-gray-700 text-sky-500 focus:ring-0">
                <span>Alert on match finish</span>
              </label>
              <button onclick="testTelegramAlert()" class="text-sky-400 hover:underline text-[11px]">Test Alert</button>
            </div>
            <button onclick="saveTelegramSettings()" class="w-full bg-gray-800 hover:bg-gray-700 text-gray-200 font-medium py-1.5 rounded-xl text-xs transition">
              💾 Save Alert Config
            </button>
            <div id="tgStatus" class="text-[11px] text-center min-h-[14px]"></div>
          </div>
        </div>

      </div>

      <!-- Right Column: Live Terminal & Accounts -->
      <div class="space-y-6 lg:col-span-2">
        
        <!-- Live Terminal Window -->
        <div class="bg-gray-950 rounded-2xl border border-gray-800 shadow-2xl overflow-hidden flex flex-col h-[460px]">
          <div class="bg-gray-900 px-4 py-2.5 border-b border-gray-800 flex items-center justify-between">
            <div class="flex items-center space-x-2">
              <span class="w-3 h-3 rounded-full bg-red-500/80"></span>
              <span class="w-3 h-3 rounded-full bg-yellow-500/80"></span>
              <span class="w-3 h-3 rounded-full bg-emerald-500/80"></span>
              <span class="text-xs text-gray-400 font-mono ml-2">live-console.log</span>
            </div>
            <button onclick="clearConsole()" class="text-xs text-gray-400 hover:text-gray-200 transition">
              Clear Logs
            </button>
          </div>
          <div id="consoleOutput" class="flex-1 p-4 overflow-y-auto terminal-scroll mono text-xs leading-relaxed space-y-1 text-emerald-400 bg-gray-950 select-text">
            <div class="text-gray-500">--- Live Terminal Output Ready ---</div>
          </div>
          <form onsubmit="event.preventDefault(); addConsoleNote();" class="border-t border-gray-800 bg-gray-900 p-2 flex gap-2">
            <input type="text" id="consoleNoteInput" autocomplete="off" placeholder="Logs mein kuch likho..." class="flex-1 min-w-0 bg-gray-950 border border-gray-700 rounded-lg px-3 py-2 text-xs text-gray-100 placeholder:text-gray-600 mono focus:outline-none focus:border-emerald-500">
            <button type="submit" class="shrink-0 bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold px-3 py-2 rounded-lg transition">Send</button>
          </form>
        </div>

                <!-- Saved Accounts List -->
        <div class="bg-gray-900/80 p-5 rounded-2xl border border-gray-800 space-y-3.5">
          <div class="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-2">
            <div>
              <h2 class="text-md font-bold text-gray-200 flex items-center gap-2">
                <span>📋</span> Saved Accounts (<span id="accCount">0</span>)
                <span id="squadBadge" class="text-xs bg-indigo-500/20 text-indigo-300 border border-indigo-500/30 px-2 py-0.5 rounded-full font-normal">0 Squads</span>
              </h2>
            </div>
            <div class="flex items-center gap-1.5 flex-wrap text-xs">
              <button onclick="validateAccounts()" class="px-2.5 py-1 rounded-lg bg-emerald-950/60 hover:bg-emerald-900 text-emerald-300 border border-emerald-800/40 font-medium transition flex items-center gap-1">
                <span>🔍</span> Check
              </button>
              <button id="cleanAccountsBtn" onclick="cleanInvalidAccounts()" class="px-2.5 py-1 rounded-lg bg-red-950/60 hover:bg-red-900 text-red-300 border border-red-800/40 font-medium transition flex items-center gap-1">
                <span>🧹</span> Clean
              </button>
              <button id="deleteAllAccountsBtn" onclick="deleteAllAccounts()" class="hidden px-2.5 py-1 rounded-lg bg-red-950/60 hover:bg-red-700 text-red-300 border border-red-800/40 font-medium transition flex items-center gap-1">
                <span>🗑️</span> Delete All
              </button>
              <button onclick="copyAllAccounts()" class="px-2.5 py-1 rounded-lg bg-gray-800 hover:bg-gray-700 text-gray-300 font-medium transition flex items-center gap-1">
                <span>📋</span> Copy All
              </button>
              <button onclick="fetchAccounts()" class="px-2.5 py-1 rounded-lg bg-gray-800 hover:bg-gray-700 text-cyan-400 font-medium transition flex items-center gap-1">
                <span>🔄</span>
              </button>
            </div>
          </div>

          <div id="validationSummary" class="hidden text-xs p-2.5 rounded-xl border"></div>

          <div id="accountsTable" class="max-h-60 overflow-y-auto terminal-scroll divide-y divide-gray-800 text-xs">
            <p class="text-gray-500 py-3 text-center">Loading accounts...</p>
          </div>
        </div>

</div>
  </div>

  <script>
    const consoleBox = document.getElementById('consoleOutput');
    const statusText = document.getElementById('statusText');
    const statusBadge = document.getElementById('statusBadge');
    const stopBtn = document.getElementById('stopBtn');

    let currentUserRole = 'user';
    let currentUsername = '';
    let isMasterAdmin = false;

    function escapeHtml(str) {
      if (!str) return '';
      return String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }

    async function checkCurrentUser() {
      try {
        const res = await fetch('/api/me');
        if (!res.ok) {
          window.location.href = '/login';
          return;
        }
        const data = await res.json();
        currentUserRole = data.role || 'user';
        currentUsername = data.username || 'User';
        isMasterAdmin = Boolean(data.is_admin);

        const badgeContainer = document.getElementById('roleBadgeContainer');
        if (badgeContainer) {
          badgeContainer.classList.remove('hidden');
          if (isMasterAdmin) {
            badgeContainer.innerHTML = `
              <div class="flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-amber-500/10 border border-amber-500/30 text-amber-300 text-xs font-semibold shadow-sm">
                <span>👑</span> <span>Master Admin: <b>${escapeHtml(currentUsername)}</b></span>
              </div>`;
          } else {
            badgeContainer.innerHTML = `
              <div class="flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-blue-500/10 border border-blue-500/30 text-blue-300 text-xs font-semibold shadow-sm">
                <span>👤</span> <span>Member: <b>${escapeHtml(currentUsername)}</b></span>
              </div>`;
          }
        }

        if (isMasterAdmin) {
          // Show admin card & load users
          const uCard = document.getElementById('adminUserManagementCard');
          if (uCard) uCard.classList.remove('hidden');
          const navBtn = document.getElementById('navCreateUserBtn');
          if (navBtn) navBtn.classList.remove('hidden');
          loadCreatedUsers();
          const delAll = document.getElementById('deleteAllAccountsBtn');
          if (delAll) delAll.classList.remove('hidden');
          if (currentAccountList && currentAccountList.length) renderAccountsTable(currentAccountList);
        } else {
          // Member Mode: Show banner and hide admin-only modification cards
          const banner = document.getElementById('regularUserBanner');
          if (banner) banner.classList.remove('hidden');

          const guestCard = document.getElementById('guestGenCard');
          if (guestCard) guestCard.classList.add('hidden');

          const delAllM = document.getElementById('deleteAllAccountsBtn');
          if (delAllM) delAllM.classList.remove('hidden');

          const tgCard = document.getElementById('telegramCard');
          if (tgCard) tgCard.classList.add('hidden');

          const autoLoop = document.getElementById('autoLoopCard');
          if (autoLoop) autoLoop.classList.add('hidden');

        }
      } catch (err) {
        console.error('Failed to check user role:', err);
      }
    }

    function focusUserManagement() {
      const card = document.getElementById('adminUserManagementCard');
      if (card) {
        card.classList.remove('hidden');
        card.scrollIntoView({ behavior: 'smooth', block: 'center' });
        card.classList.add('ring-4', 'ring-amber-400/80', 'ring-offset-2', 'ring-offset-gray-900');
        setTimeout(() => {
          card.classList.remove('ring-4', 'ring-amber-400/80', 'ring-offset-2', 'ring-offset-gray-900');
        }, 2500);
        const uInput = document.getElementById('newMemberUser');
        if (uInput) uInput.focus();
      }
    }

    async function loadCreatedUsers() {
      const listContainer = document.getElementById('usersListContainer');
      const countEl = document.getElementById('userCount');
      if (!listContainer) return;

      listContainer.innerHTML = '<p class="text-amber-400/80 text-xs py-2 text-center flex items-center justify-center gap-2 font-mono"><span>⏳</span> <span>Loading users...</span></p>';

      try {
        const res = await fetch('/api/admin/users');
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          listContainer.innerHTML = `<p class="text-red-400 text-xs py-2 text-center font-medium">❌ ${escapeHtml(errData.error || 'Failed to load users (Status ' + res.status + ')')}</p>`;
          return;
        }
        const data = await res.json();
        const users = data.users || [];
        if (countEl) countEl.textContent = users.length;

        if (users.length === 0) {
          listContainer.innerHTML = '<div class="p-4 bg-gray-950/60 rounded-xl border border-gray-800 text-gray-400 text-xs text-center space-y-1"><div>Abhi tak koi user nahi banaya gaya hai.</div><div class="text-[11px] text-amber-400/80">Upar form me Username aur Password daal kar "Create User" dabayein.</div></div>';
          return;
        }

        listContainer.innerHTML = users.map(u => `
          <div class="p-3 bg-gray-950/90 rounded-xl border border-gray-800/90 hover:border-amber-500/30 transition flex items-center justify-between gap-2 text-xs">
            <div class="space-y-1">
              <div class="flex items-center gap-2">
                <span class="font-bold text-gray-100 font-mono text-sm">${escapeHtml(u.username)}</span>
                <span class="text-[10px] bg-blue-500/15 text-blue-300 border border-blue-500/30 px-2 py-0.5 rounded font-mono font-semibold">MEMBER</span>
              </div>
              <div class="text-[11px] text-gray-400 font-mono flex items-center gap-2">
                <span class="text-gray-300">Pass: <code class="bg-gray-900 px-1.5 py-0.5 rounded text-amber-300 border border-gray-700">${escapeHtml(u.password)}</code></span>
                <span class="text-gray-600">•</span>
                <span class="text-[10px] text-gray-500">${escapeHtml(u.created_at || '')}</span>
              </div>
            </div>
            <div class="flex items-center gap-1.5">
              <button onclick="copyCredentials('${escapeHtml(u.username)}', '${escapeHtml(u.password)}')" class="px-2.5 py-1.5 bg-amber-500/10 hover:bg-amber-500/20 text-amber-300 border border-amber-500/30 rounded-lg text-xs font-semibold transition flex items-center gap-1 cursor-pointer" title="Copy Login Details">
                <span>📋</span> Copy
              </button>
              <button onclick="deleteCreatedUser('${escapeHtml(u.username)}')" class="px-2.5 py-1.5 bg-red-950/60 hover:bg-red-900 text-red-300 border border-red-800/40 rounded-lg text-xs font-semibold transition cursor-pointer" title="Delete User">
                🗑️
              </button>
            </div>
          </div>
        `).join('');
      } catch (err) {
        listContainer.innerHTML = '<p class="text-red-400 text-xs py-2 text-center font-medium">❌ Error connecting to server.</p>';
      }
    }

    async function createNewMember() {
      const uInput = document.getElementById('newMemberUser');
      const pInput = document.getElementById('newMemberPass');
      const statusEl = document.getElementById('createUserStatus');
      const successBox = document.getElementById('createdUserSuccessBox');
      const copyBtn = document.getElementById('copyCreatedUserBtn');
      const successMsg = document.getElementById('successBoxMsg');
      const btn = document.getElementById('btnCreateUser');

      const u = uInput.value.trim();
      const p = pInput.value.trim();

      if (successBox) successBox.classList.add('hidden');

      if (!u || !p) {
        statusEl.textContent = '❌ Username aur password dono likhna zaroori hai!';
        statusEl.className = 'text-xs text-red-400 text-center font-medium py-1';
        return;
      }

      statusEl.textContent = '⏳ Creating user... kripya wait karein...';
      statusEl.className = 'text-xs text-amber-300 text-center font-medium py-1';
      if (btn) btn.disabled = true;

      try {
        const res = await fetch('/api/admin/users', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ username: u, password: p })
        });
        const data = await res.json();
        if (res.ok && data.success) {
          statusEl.textContent = `✅ User '${u}' successfully ban gaya!`;
          statusEl.className = 'text-xs text-emerald-400 text-center font-bold py-1';
          
          if (successBox && copyBtn && successMsg) {
            successMsg.textContent = `🎉 User '${u}' ban gaya! Login details copy karke share karein.`;
            copyBtn.onclick = () => copyCredentials(u, p);
            successBox.classList.remove('hidden');
          }

          uInput.value = '';
          pInput.value = '';
          await loadCreatedUsers();
        } else {
          statusEl.textContent = '❌ ' + (data.error || 'User create nahi ho saka');
          statusEl.className = 'text-xs text-red-400 text-center font-medium py-1';
        }
      } catch (err) {
        statusEl.textContent = '❌ Network error: server se connect nahi ho paya.';
        statusEl.className = 'text-xs text-red-400 text-center font-medium py-1';
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    function copyCredentials(u, p) {
      const loginUrl = window.location.origin + '/login';
      const text = `🔥 DECODED NIKHIL WEB PANEL ACCESS\n\n🌐 Website Login: ${loginUrl}\n👤 Username: ${u}\n🔑 Password: ${p}\n\n⚠️ Note: Login karke aap panel ke bots aur matches run kar sakte hain.`;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(() => {
          alert(`✅ '${u}' ke login details copy ho gaye!\n\nAb aap direct Telegram ya WhatsApp pe send kar sakte hain.`);
        }).catch(() => {
          prompt('Copy login details:', text);
        });
      } else {
        prompt('Copy login details:', text);
      }
    }

    let wasRunning = false;
    let autoLoopActive = false;
    let loopCountdownTimer = null;
    let currentAccountList = [];

    function appendLog(line) {
      const el = document.createElement('div');
      el.textContent = line;
      consoleBox.appendChild(el);
      consoleBox.scrollTop = consoleBox.scrollHeight;
    }

    function addConsoleNote() {
      const inp = document.getElementById('consoleNoteInput');
      if (!inp) return;
      const text = inp.value.trim();
      if (!text) return;
      const t = new Date().toLocaleTimeString();
      const el = document.createElement('div');
      el.className = 'text-sky-300';
      el.textContent = `[${t}] ${currentUsername || 'You'}: ${text}`;
      consoleBox.appendChild(el);
      consoleBox.scrollTop = consoleBox.scrollHeight;
      inp.value = '';
      inp.focus();
      fetch('/api/console/note', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text: text})}).catch(() => {});
    }

    function clearConsole() {
      consoleBox.innerHTML = '<div class="text-gray-500">--- Console cleared ---</div>';
    }

    let sseSource = null;
    let sseRetryTimer = null;

    function connectSSE() {
      if (sseSource) {
        try { sseSource.close(); } catch (e) {}
        sseSource = null;
      }
      if (sseRetryTimer) {
        clearTimeout(sseRetryTimer);
        sseRetryTimer = null;
      }
      try {
        sseSource = new EventSource('/api/logs/stream');
        sseSource.onmessage = (e) => {
          if (e.data) appendLog(e.data);
        };
        sseSource.onerror = () => {
          try { sseSource.close(); } catch (e) {}
          sseSource = null;
          if (!sseRetryTimer) {
            sseRetryTimer = setTimeout(() => {
              sseRetryTimer = null;
              connectSSE();
            }, 5000);
          }
        };
      } catch (err) {
        console.error('SSE connect error:', err);
      }
    }

    async function checkStatus() {
      try {
        const res = await fetch('/api/status');
        const data = await res.json();
        
        if (data.running) {
          statusText.textContent = 'Process Running: ' + data.task;
          statusBadge.className = 'flex items-center space-x-2 px-3 py-1.5 rounded-full bg-amber-500/10 border border-amber-500/30 text-amber-400 text-xs font-semibold';
          stopBtn.classList.remove('hidden');
          wasRunning = true;
        } else {
          statusText.textContent = 'System Ready (Idle)';
          statusBadge.className = 'flex items-center space-x-2 px-3 py-1.5 rounded-full bg-emerald-500/10 border border-emerald-500/30 text-emerald-400 text-xs font-semibold';
          stopBtn.classList.add('hidden');

          if (wasRunning) {
            wasRunning = false;
            onTaskCompleted(data.task || 'BR Task');
          }
        }
      } catch (err) {}
    }

    function onTaskCompleted(taskName) {
      appendLog(`[PANEL] ${taskName} finished.`);
      
      if (document.getElementById('tgAlertsEnabled') && document.getElementById('tgAlertsEnabled').checked) {
        sendTelegramNotification(`🎯 <b>Decoded Nikhil Panel Alert</b>\n${taskName} completed at ${new Date().toLocaleTimeString()}!`);
      }

      if (autoLoopActive) {
        startLoopCountdown();
      }
    }

    function toggleAutoLoop() {
      const cb = document.getElementById('autoLoopToggle');
      const badge = document.getElementById('loopStatusBadge');
      const delaySec = document.getElementById('loopDelaySection');
      const stopLoopBtn = document.getElementById('stopLoopBtn');
      
      if (cb.checked) {
        autoLoopActive = true;
        badge.textContent = 'ACTIVE';
        badge.className = 'text-[10px] px-2 py-0.5 rounded bg-cyan-500/20 text-cyan-300 font-mono font-bold';
        delaySec.classList.remove('hidden');
        stopLoopBtn.classList.remove('hidden');
        appendLog('[LOOP] Auto-Loop Mode ENABLED.');
      } else {
        stopAutoLoop();
      }
    }

    function stopAutoLoop() {
      autoLoopActive = false;
      if (loopCountdownTimer) {
        clearInterval(loopCountdownTimer);
        loopCountdownTimer = null;
      }
      document.getElementById('autoLoopToggle').checked = false;
      const badge = document.getElementById('loopStatusBadge');
      badge.textContent = 'OFF';
      badge.className = 'text-[10px] px-2 py-0.5 rounded bg-gray-800 text-gray-400 font-mono';
      document.getElementById('loopDelaySection').classList.add('hidden');
      document.getElementById('countdownBanner').classList.add('hidden');
      document.getElementById('stopLoopBtn').classList.add('hidden');
      appendLog('[LOOP] Auto-Loop Mode STOPPED.');
    }

    function startLoopCountdown() {
      if (!autoLoopActive) return;
      const banner = document.getElementById('countdownBanner');
      const secEl = document.getElementById('countdownSec');
      let remain = parseInt(document.getElementById('loopDelaySec').value || '30', 10);
      if (remain < 5) remain = 5;

      banner.classList.remove('hidden');
      secEl.textContent = remain;
      appendLog(`[LOOP] Auto-Loop: Next match round in ${remain} seconds...`);

      if (loopCountdownTimer) clearInterval(loopCountdownTimer);
      loopCountdownTimer = setInterval(() => {
        remain--;
        secEl.textContent = remain;
        if (remain <= 0) {
          clearInterval(loopCountdownTimer);
          loopCountdownTimer = null;
          banner.classList.add('hidden');
          if (autoLoopActive) {
            appendLog('[LOOP] Timer expired. Launching next BR round...');
            startMatches();
          }
        }
      }, 1000);
    }

    async function fetchAccounts() {
      try {
        const res = await fetch('/api/accounts');
        const list = await res.json();
        currentAccountList = list;
        document.getElementById('accCount').textContent = list.length;
        
        const squads = Math.floor(list.length / 4);
        const remainder = list.length % 4;
        let badgeText = squads + (squads !== 1 ? ' Squads' : ' Squad');
        if (remainder > 0) {
          badgeText += ' (+' + remainder + ' waiting)';
        }
        const badgeEl = document.getElementById('squadBadge');
        if (badgeEl) badgeEl.textContent = badgeText;
        
        const readyEl = document.getElementById('readySquadsText');
        if (readyEl) readyEl.textContent = squads + (squads !== 1 ? ' Squads (' : ' Squad (') + (squads * 4) + ' bots)';
        
        renderAccountsTable(list);
      } catch (e) {}
    }

    function renderAccountsTable(list) {
      const container = document.getElementById('accountsTable');
      if (!list || list.length === 0) {
        container.innerHTML = '<p class="text-gray-500 py-4 text-center">No accounts added by you yet.</p>';
        return;
      }
      container.innerHTML = list.map(acc => `
        <div class="py-2.5 flex items-center justify-between hover:bg-gray-800/40 px-2 rounded-lg transition">
          <div class="flex items-center space-x-2.5 flex-wrap">
            <span class="text-gray-500 font-mono text-[11px]">#${acc.index}</span>
            <span class="text-gray-200 font-mono font-medium">${acc.uid}</span>
            <span class="px-1.5 py-0.5 rounded bg-gray-800 text-gray-400 text-[10px] font-mono">${acc.region || 'IND'}</span>
            ${acc.valid !== false ? 
              '<span class="text-[10px] text-emerald-400 bg-emerald-950/60 border border-emerald-800/40 px-1.5 py-0.5 rounded font-mono">✅ Ready</span>' : 
              '<span class="text-[10px] text-red-400 bg-red-950/60 border border-red-800/40 px-1.5 py-0.5 rounded font-mono">⚠️ Incomplete</span>'}
          </div>
          ${true ? `<button onclick="deleteAccount('${acc.uid}', ${acc.index})" class="shrink-0 flex items-center gap-1 text-red-300 hover:text-white text-[11px] font-semibold px-2.5 py-1.5 rounded-lg bg-red-950/50 hover:bg-red-600 border border-red-800/50 transition" title="Delete this account">🗑️ Delete</button>` : ''}
        </div>
      `).join('');
    }

    function switchAddMode(mode) {
      const splitDiv = document.getElementById('addModeSplit');
      const rawDiv = document.getElementById('addModeRaw');
      const splitBtn = document.getElementById('tabSplitBtn');
      const rawBtn = document.getElementById('tabRawBtn');
      
      if (mode === 'split') {
        splitDiv.classList.remove('hidden');
        rawDiv.classList.add('hidden');
        splitBtn.className = 'px-2.5 py-0.5 rounded bg-indigo-600 text-white font-medium';
        rawBtn.className = 'px-2.5 py-0.5 rounded bg-gray-800 text-gray-400 hover:text-gray-200 font-medium';
      } else {
        splitDiv.classList.add('hidden');
        rawDiv.classList.remove('hidden');
        rawBtn.className = 'px-2.5 py-0.5 rounded bg-indigo-600 text-white font-medium';
        splitBtn.className = 'px-2.5 py-0.5 rounded bg-gray-800 text-gray-400 hover:text-gray-200 font-medium';
      }
    }

    async function addAccountSplit() {
      const uidInput = document.getElementById('newAccUid');
      const pwdInput = document.getElementById('newAccPwd');
      const regionInput = document.getElementById('newAccRegion');
      const statusEl = document.getElementById('addAccStatus');
      const btn = document.getElementById('btnAddAccSplit');

      const uid = uidInput.value.trim();
      const pwd = pwdInput.value.trim();
      const region = regionInput ? regionInput.value : 'IND';

      if (!uid || !pwd) {
        statusEl.textContent = '❌ Please enter both UID and Password/Token!';
        statusEl.className = 'text-xs text-red-400 text-center font-medium py-1';
        return;
      }

      statusEl.textContent = '⏳ Saving account to accs.txt...';
      statusEl.className = 'text-xs text-amber-300 text-center font-medium py-1';
      if (btn) btn.disabled = true;

      try {
        const res = await fetch('/api/accounts', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ uid: uid, password: pwd, region: region })
        });
        const data = await res.json();
        if (res.ok && data.success) {
          statusEl.textContent = `✅ Account UID ${uid} (${region}) saved successfully!`;
          statusEl.className = 'text-xs text-emerald-400 text-center font-bold py-1';
          uidInput.value = '';
          pwdInput.value = '';
          await fetchAccounts();
          setTimeout(() => { if (statusEl) statusEl.textContent = ''; }, 5000);
        } else {
          statusEl.textContent = '❌ ' + (data.error || 'Failed to save account');
          statusEl.className = 'text-xs text-red-400 text-center font-medium py-1';
        }
      } catch (err) {
        statusEl.textContent = '❌ Network error while saving account.';
        statusEl.className = 'text-xs text-red-400 text-center font-medium py-1';
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function addAccountRaw() {
      const rawInput = document.getElementById('newAccountLine');
      const statusEl = document.getElementById('addAccStatus');
      const text = rawInput.value.trim();
      if (!text) return;

      try {
        const res = await fetch('/api/accounts', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ bulk: text })
        });
        if (res.ok) {
          statusEl.textContent = '✅ Raw accounts saved!';
          statusEl.className = 'text-[11px] text-emerald-400 text-center';
          rawInput.value = '';
          fetchAccounts();
          setTimeout(() => { statusEl.textContent = ''; }, 3000);
        }
      } catch (e) {}
    }

    async function deleteAccount(uid, idx) {
      if (!confirm('Account UID ' + uid + ' delete karna hai?')) return;
      const summary = document.getElementById('validationSummary');
      try {
        const res = await fetch('/api/accounts?uid=' + encodeURIComponent(uid) + '&index=' + idx, {method: 'DELETE'});
        const data = await res.json().catch(() => ({}));
        if (summary) {
          summary.classList.remove('hidden');
          if (res.ok && data.success && data.removed) {
            summary.className = 'text-xs p-2.5 rounded-xl border border-emerald-800/50 bg-emerald-950/40 text-emerald-300';
            summary.textContent = '✅ Account UID ' + uid + ' delete ho gaya.';
          } else {
            summary.className = 'text-xs p-2.5 rounded-xl border border-red-800/50 bg-red-950/40 text-red-300';
            summary.textContent = '❌ ' + (data.error || 'Account delete nahi hua.');
          }
          setTimeout(() => summary.classList.add('hidden'), 4000);
        }
      } catch (e) {
        if (summary) { summary.classList.remove('hidden'); summary.textContent = '❌ Network error while deleting.'; }
      }
      fetchAccounts();
    }

    async function deleteAllAccounts() {
      if (!currentAccountList.length) { alert('Koi account saved nahi hai.'); return; }
      if (!confirm('Saare ' + currentAccountList.length + ' accounts delete karne hain? Ye wapas nahi aayenge.')) return;
      const res = await fetch('/api/accounts?all=1', {method: 'DELETE'});
      const data = await res.json().catch(() => ({}));
      alert(res.ok && data.success ? '✅ Saare accounts delete ho gaye.' : '❌ ' + (data.error || 'Delete failed'));
      fetchAccounts();
    }

    async function validateAccounts() {
      await fetchAccounts();
      const valid = currentAccountList.filter(a => a.valid !== false).length;
      const invalid = currentAccountList.length - valid;
      const box = document.getElementById('validationSummary');
      box.classList.remove('hidden');
      if (invalid === 0) {
        box.className = 'text-xs p-2.5 rounded-xl border bg-emerald-950/40 border-emerald-800/50 text-emerald-300';
        box.innerHTML = `✅ All <b>${valid}</b> accounts have valid UID and password format!`;
      } else {
        box.className = 'text-xs p-2.5 rounded-xl border bg-amber-950/40 border-amber-800/50 text-amber-300 flex items-center justify-between';
        box.innerHTML = `<span>⚠️ <b>${valid}</b> valid, <b>${invalid}</b> incomplete/invalid accounts found.</span>`;
      }
      setTimeout(() => { box.classList.add('hidden'); }, 6000);
    }

    async function cleanInvalidAccounts() {
      if (!confirm('Remove all incomplete or invalid account lines from accs.txt?')) return;
      try {
        const res = await fetch('/api/accounts/clean', {method: 'POST'});
        const data = await res.json();
        alert(`Cleaned: ${data.removed} invalid account(s) removed.`);
        fetchAccounts();
      } catch (e) {
        alert('Failed to clean accounts.');
      }
    }

    function copyAllAccounts() {
      if (!currentAccountList || currentAccountList.length === 0) {
        alert('No accounts to copy.');
        return;
      }
      const rawText = currentAccountList.map(a => a.raw).join(String.fromCharCode(10));
      navigator.clipboard.writeText(rawText).then(() => {
        alert(`Copied ${currentAccountList.length} accounts to clipboard!`);
      }).catch(() => {
        alert('Failed to copy.');
      });
    }

    async function joinGuild() {
      const input = document.getElementById('guildIdInput');
      const statusEl = document.getElementById('guildJoinStatus');
      const btn = document.getElementById('btnJoinGuild');
      const guildId = input ? input.value.trim() : '';

      const setJoinStatus = (message, isError = false) => {
        if (!statusEl) return;
        statusEl.textContent = message;
        statusEl.className = `text-[11px] text-center min-h-[14px] ${isError ? 'text-rose-400' : 'text-emerald-400'}`;
      };

      if (!guildId || !/^[0-9]+$/.test(guildId)) {
        setJoinStatus('Enter a valid numeric Guild ID first.', true);
        if (input) input.focus();
        return;
      }

      setJoinStatus('Starting guild join...');
      appendLog(`[PANEL] Requesting Guild Join for Guild ID ${guildId}...`);
      if (btn) btn.disabled = true;

      try {
        const res = await fetch('/api/run/guild', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({guild_id: guildId})
        });
        const data = await res.json();
        if (!res.ok) {
          setJoinStatus(data.error || 'Failed to start guild join.', true);
          appendLog('[PANEL] Guild Join Error: ' + (data.error || 'Failed to start guild join.'));
        } else {
          setJoinStatus(`Guild join started for ${guildId}. Watch the live console.`);
          appendLog(`[PANEL] Guild Join running for ${guildId}. Live output below...`);
        }
        checkStatus();
      } catch (err) {
        setJoinStatus('Network error starting guild join.', true);
        appendLog('[PANEL] Network error starting guild join.');
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function startMatches() {
      const rounds = document.getElementById('matchRounds').value || 5;
      appendLog(`[PANEL] Requesting to launch ${rounds} match(es)...`);
      try {
        const res = await fetch('/api/run/matches', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({rounds: parseInt(rounds)})
        });
        const data = await res.json();
        if (!res.ok) {
          appendLog('[PANEL] Error: ' + (data.error || 'Failed to start matches'));
          alert(data.error || 'Failed to start matches');
        }
        checkStatus();
      } catch (err) {
        appendLog('[PANEL] Network error starting matches.');
      }
    }

    async function generateAccounts() {
      const count = document.getElementById('genCount') ? document.getElementById('genCount').value || 4 : 4;
      const name = document.getElementById('genName') ? document.getElementById('genName').value || 'Guest' : 'Guest';
      const regionEl = document.getElementById('genRegion');
      const region = regionEl ? regionEl.value : 'IND';
      const btn = document.getElementById('btnGenGuest');

      appendLog(`[PANEL] Starting generation of ${count} guest accounts (${region}) with prefix '${name}'...`);
      if (btn) btn.disabled = true;

      try {
        const res = await fetch('/api/run/generate', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({count: parseInt(count), name: name, region: region})
        });
        const data = await res.json();
        if (!res.ok) {
          alert('❌ ' + (data.error || 'Failed to generate accounts'));
        } else {
          appendLog(`[PANEL] Generator running. Auto-saving newly created accounts to accs.txt...`);
        }
        checkStatus();
      } catch (err) {
        alert('❌ Network error starting guest generator.');
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function stopProcess() {
      await fetch('/api/run/stop', {method: 'POST'});
      appendLog('[PANEL] Stop signal sent.');
      setTimeout(checkStatus, 1000);
    }

    function toggleTelegramCard() {
      const body = document.getElementById('tgCardBody');
      const arrow = document.getElementById('tgCardArrow');
      body.classList.toggle('hidden');
      arrow.textContent = body.classList.contains('hidden') ? '▼' : '▲';
    }

    function saveTelegramSettings() {
      const token = document.getElementById('tgBotToken').value.trim();
      const chatId = document.getElementById('tgChatId').value.trim();
      const enabled = document.getElementById('tgAlertsEnabled').checked;
      const statusEl = document.getElementById('tgStatus');

      localStorage.setItem('tg_bot_token', token);
      localStorage.setItem('tg_chat_id', chatId);
      localStorage.setItem('tg_alerts_enabled', enabled ? '1' : '0');

      statusEl.textContent = '✅ Telegram settings saved!';
      statusEl.className = 'text-[11px] text-emerald-400 text-center';
      setTimeout(() => { statusEl.textContent = ''; }, 3000);
    }

    async function testTelegramAlert() {
      const token = document.getElementById('tgBotToken').value.trim();
      const chatId = document.getElementById('tgChatId').value.trim();
      const statusEl = document.getElementById('tgStatus');

      if (!token || !chatId) {
        statusEl.textContent = '❌ Enter Bot Token & Chat ID first!';
        statusEl.className = 'text-[11px] text-red-400 text-center';
        return;
      }

      statusEl.textContent = 'Sending test alert...';
      statusEl.className = 'text-[11px] text-gray-400 text-center';

      try {
        const res = await fetch('/api/telegram/notify', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            token: token,
            chat_id: chatId,
            message: '🚀 <b>Decoded Nikhil Panel Alert Test</b> - Telegram connection is working perfectly!'
          })
        });
        const data = await res.json();
        if (res.ok) {
          statusEl.textContent = '✅ Test alert delivered to your Telegram!';
          statusEl.className = 'text-[11px] text-emerald-400 text-center';
        } else {
          statusEl.textContent = '❌ ' + (data.error || 'Failed to send alert');
          statusEl.className = 'text-[11px] text-red-400 text-center';
        }
      } catch (e) {
        statusEl.textContent = '❌ Error sending test alert.';
        statusEl.className = 'text-[11px] text-red-400 text-center';
      }
    }

    async function sendTelegramNotification(msg) {
      const token = localStorage.getItem('tg_bot_token');
      const chatId = localStorage.getItem('tg_chat_id');
      if (!token || !chatId) return;

      try {
        await fetch('/api/telegram/notify', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ token: token, chat_id: chatId, message: msg })
        });
      } catch (e) {}
    }

    function setGuildStatus(message, isError = false) {
      const status = document.getElementById('guildStatus');
      status.textContent = message;
      status.className = `text-[11px] text-center min-h-[14px] ${isError ? 'text-rose-400' : 'text-emerald-400'}`;
    }

    function updateGuildUidCount() {
      const input = document.getElementById('guildUidInput');
      const count = document.getElementById('guildUidCount');
      if (input && count) count.textContent = `${input.value.trim().length} chars`;
    }

    async function copyGuildUid() {
      const input = document.getElementById('guildUidInput');
      const val = input.value.trim();
      if (!val) {
        setGuildStatus('Enter a Guild UID first.', true);
        input.focus();
        return;
      }
      try {
        await navigator.clipboard.writeText(val);
      } catch (e) {
        input.focus();
        input.select();
        const copied = document.execCommand('copy');
        input.setSelectionRange(val.length, val.length);
        if (!copied) {
          setGuildStatus('Copy failed. Select and copy the UID manually.', true);
          return;
        }
      }
      setGuildStatus('Guild UID copied.');
    }

    function saveGuildUid() {
      const input = document.getElementById('guildUidInput');
      const val = input.value.trim();
      if (!val) {
        setGuildStatus('Enter a Guild UID before saving.', true);
        input.focus();
        return;
      }
      try {
        localStorage.setItem('saved_guild_uid', val);
        input.value = val;
        updateGuildUidCount();
        setGuildStatus('Saved in this browser on this device.');
      } catch (e) {
        setGuildStatus('Could not save in this browser. Check storage settings.', true);
      }
    }

    function clearGuildUid() {
      const input = document.getElementById('guildUidInput');
      input.value = '';
      try { localStorage.removeItem('saved_guild_uid'); } catch (e) {}
      updateGuildUidCount();
      setGuildStatus('Guild UID cleared.');
      input.focus();
    }

    window.addEventListener('DOMContentLoaded', async () => {
      await checkCurrentUser();
      await loadCreatedUsers();
      if (window.location.hash === '#adminUserManagementCard') {
        setTimeout(focusUserManagement, 300);
      }
      connectSSE();
      fetchAccounts();
      setInterval(checkStatus, 3000);
      checkStatus();
      if (typeof loadAutoLoopSettings === 'function') loadAutoLoopSettings();

      const tgToken = localStorage.getItem('tg_bot_token');
      const tgChat = localStorage.getItem('tg_chat_id');
      const tgEnabled = localStorage.getItem('tg_alerts_enabled');

      if (tgToken && document.getElementById('tgBotToken')) document.getElementById('tgBotToken').value = tgToken;
      if (tgChat && document.getElementById('tgChatId')) document.getElementById('tgChatId').value = tgChat;
      if (tgEnabled === '1' && document.getElementById('tgAlertsEnabled')) document.getElementById('tgAlertsEnabled').checked = true;
    });
</script>
</body>
</html>
"""

async def index_handler(request):
    user = get_current_user(request)
    page = HTML_PAGE
    # For regular restricted members, hide admin management on the server side
    if user and user.get("role") == "user" and not user.get("is_admin"):
        page = page.replace('id="adminUserManagementCard" class="', 'id="adminUserManagementCard" class="hidden ')
        page = page.replace('id="navCreateUserBtn" class="', 'id="navCreateUserBtn" class="hidden ')
    
    resp = web.Response(text=page, content_type="text/html")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp

async def status_handler(request):
    me = log_owner_name(request)
    proc = user_processes.get(me)
    running = proc is not None and proc.returncode is None
    task_name = getattr(proc, "_task_name", "Running") if running else "Idle"
    return web.json_response({"running": running, "task": task_name})

async def accounts_get_handler(request):
    user = get_current_user(request)
    return web.json_response(accounts_for_user(user))

async def accounts_post_handler(request):
    user = get_current_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid request"}, status=400)
    uid = str(data.get("uid", "")).strip()
    pwd = str(data.get("password", "")).strip()
    region = str(data.get("region", "IND")).strip() or "IND"
    raw_line = str(data.get("line", "")).strip()
    bulk = str(data.get("bulk", "")).strip()
    owners = load_owners()
    me = admin_owner_name() if user.get("is_admin") else user.get("username")

    def taken_by_other(line):
        u = line.split("|")[0].strip()
        return u in owners and owners[u] != me

    if bulk:
        lines_added = 0
        skipped = 0
        with open(ACCS_FILE, "a", encoding="utf-8") as f:
            for l in bulk.splitlines():
                l = l.strip()
                if l and not l.startswith("#"):
                    if taken_by_other(l):
                        skipped += 1; continue
                    f.write(l + "\n")
                    set_owner(l, user)
                    lines_added += 1
        return web.json_response({"success": True, "count": lines_added, "skipped": skipped})

    line_to_write = ""
    if uid and pwd:
        line_to_write = f"{uid}|{pwd}||{region}||||||4"
    elif raw_line:
        line_to_write = raw_line

    if line_to_write:
        if taken_by_other(line_to_write):
            return web.json_response({"error": "This UID is already added by another user"}, status=409)
        with open(ACCS_FILE, "a", encoding="utf-8") as f:
            f.write(line_to_write + "\n")
        set_owner(line_to_write, user)
        return web.json_response({"success": True, "added": line_to_write.split("|")[0]})
    return web.json_response({"error": "UID and password required"}, status=400)

async def accounts_delete_handler(request):
    user = get_current_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    accounts = load_saved_accounts()
    owners = load_owners()
    me = admin_owner_name() if user.get("is_admin") else user.get("username")
    is_mine = lambda a: owner_of(a.get("uid", ""), owners) == me

    if request.query.get("all") == "1":
        keep = [a for a in accounts if not is_mine(a)]
        removed = len(accounts) - len(keep)
        write_accounts(keep)
        for a in accounts:
            if is_mine(a):
                owners.pop(a.get("uid", ""), None)
        save_owners(owners)
        return web.json_response({"success": True, "removed": removed})

    uid = str(request.query.get("uid", "")).strip()
    try:
        idx = int(request.query.get("index", -1))
    except ValueError:
        idx = -1
    target = None
    for i, acc in enumerate(accounts):
        if not is_mine(acc):
            continue
        if uid and acc.get("uid") == uid and (idx < 0 or acc.get("index") == idx):
            target = i; break
    if target is None and uid:
        target = next((i for i, a in enumerate(accounts) if a.get("uid") == uid and is_mine(a)), None)
    if target is None:
        return web.json_response({"success": False, "removed": False, "error": "Account not found in your list"}, status=404)
    removed = accounts.pop(target)
    write_accounts(accounts)
    if not any(a.get("uid") == removed.get("uid") for a in accounts):
        owners.pop(removed.get("uid", ""), None)
        save_owners(owners)
    return web.json_response({"success": True, "removed": True, "uid": removed.get("uid")})

async def accounts_clean_handler(request):
    user = get_current_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    accounts = load_saved_accounts()
    owners = load_owners()
    me = admin_owner_name() if user.get("is_admin") else user.get("username")
    keep = [a for a in accounts if a.get("valid") or owner_of(a.get("uid", ""), owners) != me]
    removed = len(accounts) - len(keep)
    write_accounts(keep)
    return web.json_response({"success": True, "removed": removed, "remaining": len([a for a in keep if owner_of(a.get("uid",""), owners) == me])})

async def console_note_handler(request):
    user = get_current_user(request) or {}
    try:
        data = await request.json()
    except Exception:
        data = {}
    text = str(data.get("text", "")).strip()[:500]
    if not text:
        return web.json_response({"error": "Empty note"}, status=400)
    railway_log(f"NOTE by {user.get('username', 'unknown')}: {text}")
    return web.json_response({"success": True})

async def telegram_notify_handler(request):
    if not is_admin_request(request):
        return web.json_response({"error": "Forbidden: Only Master Admin can send Telegram alerts"}, status=403)
    data = await request.json()
    token = str(data.get("token", "")).strip()
    chat_id = str(data.get("chat_id", "")).strip()
    message = str(data.get("message", "Decoded Nikhil Alert")).strip()

    if not token or not chat_id:
        return web.json_response({"error": "Missing token or chat_id"}, status=400)

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json={"chat_id": chat_id, "text": message, "parse_mode": "HTML"}, timeout=10) as resp:
                res = await resp.json()
                if resp.status == 200 and res.get("ok"):
                    return web.json_response({"success": True})
                return web.json_response({"error": res.get("description", "Telegram error")}, status=400)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

def log_owner_name(request):
    # Role-prefixed so a member can never share a log/process slot with the Master Admin
    u = get_current_user(request) or {}
    if u.get("is_admin"):
        return "admin:" + (u.get("username") or "admin")
    return "user:" + (u.get("username") or "unknown")

def running_count():
    return sum(1 for p in user_processes.values() if p is not None and p.returncode is None)

def busy_error(owner):
    proc = user_processes.get(owner)
    if proc is not None and proc.returncode is None:
        return web.json_response({"error": "Aapka ek task pehle se chal raha hai. Pehle Stop Task dabao."}, status=400)
    if running_count() >= MAX_PARALLEL:
        return web.json_response({"error": f"Server pe abhi {MAX_PARALLEL} tasks chal rahe hain, thodi der baad try karo."}, status=429)
    return None

def prepare_user_run_dir(owner, account_lines):
    # Private working folder per user: own accs.txt, everything else linked from the repo
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in owner)
    d = RUNS_DIR / safe
    d.mkdir(parents=True, exist_ok=True)
    for item in ROOT.iterdir():
        if item.name in ("accs.txt", "app.py", "panel_users.json", "account_owners.json", ".git", "__pycache__"):
            continue
        target = d / item.name
        if target.is_symlink() or target.exists():
            continue
        try:
            target.symlink_to(item)
        except Exception:
            pass
    shutil.copy2(ROOT / "app.py", d / "app.py")
    with open(d / "accs.txt", "w", encoding="utf-8") as f:
        for line in account_lines:
            f.write(line + "\n")
    return d

def merge_back_accounts(run_dir, uids):
    # Bring back any refreshed tokens the tool wrote for this user's accounts
    try:
        updated = {}
        with open(run_dir / "accs.txt", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                uid = line.split("|")[0].strip() if line else ""
                if uid in uids:
                    updated[uid] = line
        if not updated or not ACCS_FILE.exists():
            return
        with open(ACCS_FILE, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.read().splitlines()
        out = []
        for line in lines:
            uid = line.split("|")[0].strip() if line.strip() else ""
            out.append(updated.get(uid, line))
        with open(ACCS_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
    except Exception as e:
        print(f"merge_back_accounts error: {e}", flush=True)

async def launch_user_process(owner, task_name, cmd, input_data, cwd, finish_label, env=None, on_done=None):
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(cwd),
        env=env,
    )
    proc._task_name = task_name
    proc._owner = owner
    user_processes[owner] = proc
    if proc.stdin:
        proc.stdin.write(input_data)
        await proc.stdin.drain()
    asyncio.create_task(read_stream(proc.stdout, "", owner))
    asyncio.create_task(read_stream(proc.stderr, "[ERR] ", owner))

    async def wait_done():
        await proc.wait()
        broadcast_log(f"--- {finish_label} (Exit code {proc.returncode}) ---", owner)
        if on_done:
            try:
                on_done()
            except Exception as e:
                print(f"on_done error: {e}", flush=True)
        if user_processes.get(owner) is proc:
            user_processes.pop(owner, None)

    asyncio.create_task(wait_done())
    return proc

async def run_matches_handler(request):
    user = get_current_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    owner = log_owner_name(request)
    err = busy_error(owner)
    if err:
        return err
    try:
        data = await request.json()
    except Exception:
        data = {}
    try:
        rounds = max(1, int(data.get("rounds", 5)))
    except Exception:
        rounds = 5

    mine = [a for a in accounts_for_user(user) if a.get("valid")]
    if not mine:
        return web.json_response({"error": "Aapke paas koi saved account nahi hai. Pehle apne accounts add karo."}, status=400)

    lines = [a["raw"] for a in mine]
    uids = {a.get("uid", "") for a in mine}
    run_dir = prepare_user_run_dir(owner, lines)
    broadcast_log(f"--- Starting BR Matches ({rounds} rounds, {len(mine)} accounts) ---", owner)
    await launch_user_process(
        owner, f"BR Matches ({rounds})",
        [sys.executable, "-u", str(run_dir / "app.py")],
        f"3\n{rounds}\n0\n".encode(), run_dir,
        "Match Process Finished",
        on_done=lambda: merge_back_accounts(run_dir, uids),
    )
    return web.json_response({"started": True, "rounds": rounds, "accounts": len(mine)})

async def run_guild_handler(request):
    global current_process, current_owner
    if current_process is not None and current_process.returncode is None:
        return web.json_response({"error": "Another task is already running"}, status=400)

    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid request"}, status=400)
    guild_id = str(data.get("guild_id", "")).strip()
    if not guild_id.isdigit():
        return web.json_response({"error": "Guild ID must be numeric"}, status=400)

    owner = log_owner_name(request)
    current_owner = owner
    broadcast_log(f"--- Starting Guild Join for Guild ID {guild_id} ---", owner)

    # Command: run app.py with option '2' (Join guild manually), select all
    # saved accounts, enter the Guild ID, then '0' to exit.
    cmd = [sys.executable, "-u", str(ROOT / "app.py")]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(ROOT)
    )
    proc._task_name = f"Guild Join ({guild_id})"
    current_process = proc

    input_data = f"2\nall\n{guild_id}\n0\n".encode()
    if proc.stdin:
        proc.stdin.write(input_data)
        await proc.stdin.drain()

    asyncio.create_task(read_stream(proc.stdout, "", owner))
    asyncio.create_task(read_stream(proc.stderr, "[ERR] ", owner))

    async def wait_done():
        global current_process
        await proc.wait()
        broadcast_log(f"--- Guild Join Finished (Exit code {proc.returncode}) ---", owner)
        if current_process == proc:
            current_process = None

    asyncio.create_task(wait_done())
    return web.json_response({"started": True, "guild_id": guild_id})

async def run_generate_handler(request):
    if not is_admin_request(request):
        return web.json_response({"error": "Forbidden: Only Master Admin can generate accounts"}, status=403)
    owner = log_owner_name(request)
    err = busy_error(owner)
    if err:
        return err
    data = await request.json()
    count = int(data.get("count", 4))
    name = str(data.get("name", "Guest")).strip() or "Guest"
    region = str(data.get("region", "IND")).strip().upper() or "IND"

    broadcast_log(f"--- Generating {count} Guest Account(s) ({region}) ---", owner)
    gen_env = os.environ.copy()
    gen_env["PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION"] = "python"
    await launch_user_process(
        owner, f"Gen Accounts ({count}x {region})",
        [sys.executable, "-u", str(ROOT / "generate_accounts.py")],
        f"{count}\n{name}\n{region}\n".encode(), ROOT,
        "Account Generation Finished", env=gen_env,
    )
    return web.json_response({"started": True, "count": count})

async def run_stop_handler(request):
    me = log_owner_name(request)
    proc = user_processes.get(me)
    if proc is None or proc.returncode is not None:
        return web.json_response({"success": True, "message": "Aapka koi task nahi chal raha"})
    try:
        proc.terminate()
        broadcast_log("--- Sent SIGTERM to running process ---", me)
    except Exception as e:
        broadcast_log(f"[ERR] Failed to terminate: {e}", me)
    return web.json_response({"success": True})

async def sse_logs_handler(request):
    response = web.StreamResponse(
        status=200,
        reason='OK',
        headers={
            'Content-Type': 'text/event-stream',
            'Cache-Control': 'no-cache',
            'Connection': 'keep-alive',
            'Access-Control-Allow-Origin': '*'
        }
    )
    await response.prepare(request)

    queue = asyncio.Queue()
    me = log_owner_name(request)
    log_subscribers[queue] = me

    try:
        # Send recent logs (only this user's own)
        for o, l in list(recent_logs):
            if o != me:
                continue
            await response.write(f"data: {l}\n\n".encode('utf-8'))

        while True:
            try:
                line = await asyncio.wait_for(queue.get(), timeout=15.0)
                await response.write(f"data: {line}\n\n".encode('utf-8'))
            except asyncio.TimeoutError:
                await response.write(b": ping\n\n")
    except (asyncio.CancelledError, ConnectionResetError):
        pass
    finally:
        log_subscribers.pop(queue, None)

    return response


# --- Authentication & RBAC Configuration ---
ADMIN_USER = os.environ.get("ADMIN_USER", "")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
AUTH_SECRET = os.environ.get("AUTH_SECRET", "decoded-nikhil-panel-secret-2026")

def compute_auth_token():
    raw = f"{ADMIN_USER}:{ADMIN_PASSWORD}:{AUTH_SECRET}"
    return hashlib.sha256(raw.encode()).hexdigest()

def create_session_token(username: str, role: str) -> str:
    ts = str(int(time.time()))
    payload = f"{username}:{role}:{ts}"
    sig = hmac.new(AUTH_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"

def verify_session_token(token: str):
    if not token or ":" not in token:
        return None
    parts = token.split(":")
    if len(parts) != 4:
        return None
    u, r, ts, sig = parts
    payload = f"{u}:{r}:{ts}"
    expected_sig = hmac.new(AUTH_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        t = int(ts)
        # 30 days validity
        if time.time() - t > 86400 * 30:
            return None
    except ValueError:
        return None
    return {"username": u, "role": r}

def is_auth_enabled():
    return bool(ADMIN_USER or ADMIN_PASSWORD)

def get_current_user(request):
    if not is_auth_enabled():
        return {"username": "admin", "role": "admin", "is_admin": True}

    # 1. Cookie check
    token = request.cookies.get("panel_auth", "")
    if token:
        info = verify_session_token(token)
        if info:
            role = info.get("role", "user")
            username = info.get("username", "")
            if role == "admin":
                return {"username": username, "role": "admin", "is_admin": True}
            elif role == "user":
                users = load_panel_users()
                if any(u.get("username") == username for u in users):
                    return {"username": username, "role": "user", "is_admin": False}
        elif hmac.compare_digest(token, compute_auth_token()):
            return {"username": ADMIN_USER or "admin", "role": "admin", "is_admin": True}
        else:
            legacy_token = hashlib.sha256(f"{ADMIN_USER}:{ADMIN_PASSWORD}".encode()).hexdigest()
            if (ADMIN_USER or ADMIN_PASSWORD) and legacy_token and hmac.compare_digest(token, legacy_token):
                return {"username": ADMIN_USER or "admin", "role": "admin", "is_admin": True}

    # 2. HTTP Basic Auth fallback
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Basic "):
        import base64
        try:
            decoded = base64.b64decode(auth_header[6:]).decode("utf-8")
            u, p = decoded.split(":", 1)
            if ADMIN_USER and ADMIN_PASSWORD and hmac.compare_digest(u, ADMIN_USER) and hmac.compare_digest(p, ADMIN_PASSWORD):
                return {"username": u, "role": "admin", "is_admin": True}
            for usr in load_panel_users():
                if hmac.compare_digest(usr.get("username", ""), u) and hmac.compare_digest(usr.get("password", ""), p):
                    return {"username": u, "role": "user", "is_admin": False}
        except Exception:
            pass

    return None

def is_request_authenticated(request):
    return get_current_user(request) is not None

def is_admin_request(request):
    usr = get_current_user(request)
    return bool(usr and usr.get("is_admin"))

@web.middleware
async def auth_middleware(request, handler):
    # Public endpoints
    if request.path in ("/login", "/api/login"):
        return await handler(request)
        
    if not is_request_authenticated(request):
        if request.path.startswith("/api/"):
            return web.json_response({"error": "Unauthorized. Please login."}, status=401)
        raise web.HTTPFound("/login")
        
    return await handler(request)

LOGIN_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Login - Decoded Nikhil Panel</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <style>
    @import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;600;700&family=Inter:wght@400;600;700&display=swap');
    body { font-family: 'Inter', sans-serif; }
    .mono { font-family: 'JetBrains Mono', monospace; }
  </style>
</head>
<body class="bg-gray-950 text-gray-100 min-h-screen flex items-center justify-center p-4">
  <div class="w-full max-w-md bg-gray-900/90 border border-gray-800 rounded-3xl p-6 sm:p-8 shadow-2xl backdrop-blur space-y-6">
    <div class="text-center space-y-3">
      <div class="w-20 h-20 mx-auto filter drop-shadow-[0_0_20px_rgba(56,189,248,0.45)] transition-transform duration-300 hover:scale-105">
        <svg viewBox="0 0 120 120" fill="none" xmlns="http://www.w3.org/2000/svg" class="w-full h-full">
  <defs>
    <linearGradient id="shieldGrad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#00f2fe"/>
      <stop offset="50%" stop-color="#4facfe"/>
      <stop offset="100%" stop-color="#7f00ff"/>
    </linearGradient>
    <linearGradient id="coreGrad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#38bdf8"/>
      <stop offset="50%" stop-color="#818cf8"/>
      <stop offset="100%" stop-color="#c084fc"/>
    </linearGradient>
    <linearGradient id="darkBg" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#0f172a"/>
      <stop offset="100%" stop-color="#020617"/>
    </linearGradient>
    <filter id="neonGlow" x="-20%" y="-20%" width="140%" height="140%">
      <feDropShadow dx="0" dy="0" stdDeviation="4" flood-color="#38bdf8" flood-opacity="0.6"/>
    </filter>
  </defs>
  <!-- Outer Cyber Hex Shield -->
  <polygon points="60,6 110,30 110,78 60,114 10,78 10,30" fill="url(#darkBg)" stroke="url(#shieldGrad)" stroke-width="3" filter="url(#neonGlow)"/>
  <!-- Tech Circuit Accent Ring -->
  <polygon points="60,15 101,35 101,73 60,103 19,73 19,35" fill="none" stroke="#38bdf8" stroke-width="1.2" stroke-dasharray="8 4" opacity="0.45"/>
  <!-- Corner Tech Accents -->
  <line x1="60" y1="6" x2="60" y2="15" stroke="#38bdf8" stroke-width="2"/>
  <line x1="10" y1="30" x2="19" y2="35" stroke="#38bdf8" stroke-width="2"/>
  <line x1="110" y1="30" x2="101" y2="35" stroke="#38bdf8" stroke-width="2"/>
  <line x1="110" y1="78" x2="101" y2="73" stroke="#818cf8" stroke-width="2"/>
  <line x1="10" y1="78" x2="19" y2="73" stroke="#818cf8" stroke-width="2"/>
  <line x1="60" y1="114" x2="60" y2="103" stroke="#c084fc" stroke-width="2"/>
  <!-- Cyber Wings / Crossbars -->
  <path d="M28 42 L42 42 L48 50 L34 50 Z" fill="url(#coreGrad)" opacity="0.75"/>
  <path d="M92 42 L78 42 L72 50 L86 50 Z" fill="url(#coreGrad)" opacity="0.75"/>
  <path d="M25 54 L38 54 L44 60 L31 60 Z" fill="url(#coreGrad)" opacity="0.6"/>
  <path d="M95 54 L82 54 L76 60 L89 60 Z" fill="url(#coreGrad)" opacity="0.6"/>
  <path d="M30 64 L40 64 L44 68 L34 68 Z" fill="url(#coreGrad)" opacity="0.45"/>
  <path d="M90 64 L80 64 L76 68 L86 68 Z" fill="url(#coreGrad)" opacity="0.45"/>
  <!-- Center Aggressive Cyber Lightning / Crest -->
  <path d="M64 22 L40 56 L56 56 L50 94 L80 50 L62 50 Z" fill="url(#shieldGrad)" filter="url(#neonGlow)"/>
  <!-- Center Glowing Nodes -->
  <circle cx="60" cy="53" r="2.5" fill="#ffffff"/>
  <circle cx="60" cy="18" r="2" fill="#38bdf8"/>
  <circle cx="60" cy="98" r="2" fill="#c084fc"/>
</svg>
      </div>
      <div>
        <h1 class="text-2xl sm:text-3xl font-extrabold bg-gradient-to-r from-cyan-400 via-blue-400 to-indigo-400 bg-clip-text text-transparent tracking-wide">
          Decoded Nikhil
        </h1>
        <p class="text-xs text-gray-400 mt-1">BR Rank Squad Control - Secure Admin Login</p>
      </div>
      <div>
        <a href="https://t.me/Decoxed_nxkhil0" target="_blank" rel="noopener noreferrer" class="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-full bg-sky-500/10 hover:bg-sky-500/20 border border-sky-500/30 hover:border-sky-400/50 text-sky-400 text-xs font-semibold shadow transition transform hover:scale-105">
          <svg class="w-3.5 h-3.5 fill-current" viewBox="0 0 24 24"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm4.64 6.8c-.15 1.58-.8 5.42-1.13 7.19-.14.75-.42 1-.68 1.03-.58.05-1.02-.38-1.58-.75-.88-.58-1.38-.94-2.23-1.5-.99-.65-.35-1.01.22-1.59.15-.15 2.71-2.48 2.76-2.69a.2.2 0 00-.05-.18c-.06-.05-.14-.03-.21-.02-.09.02-1.49.95-4.22 2.79-.4.27-.76.41-1.08.4-.36-.01-1.04-.2-1.55-.37-.63-.2-1.12-.31-1.08-.66.02-.18.27-.36.75-.55 2.92-1.27 4.86-2.11 5.83-2.51 2.78-1.16 3.35-1.36 3.73-1.36.08 0 .27.02.39.12.1.08.13.19.14.27-.01.06.01.24 0 .38z"/></svg>
          <span>Telegram @Decoxed_nxkhil0</span>
        </a>
      </div>
    </div>

    <form id="loginForm" onsubmit="handleLogin(event)" class="space-y-4">
      <div class="space-y-1.5">
        <label class="text-xs font-medium text-gray-300">Username</label>
        <input type="text" id="username" required placeholder="Admin or Member username" class="w-full bg-gray-950 border border-gray-700 rounded-xl px-4 py-2.5 text-sm text-gray-200 focus:outline-none focus:border-cyan-500 transition">
      </div>

      <div class="space-y-1.5">
        <label class="text-xs font-medium text-gray-300">Password</label>
        <input type="password" id="password" required placeholder="Enter password" class="w-full bg-gray-950 border border-gray-700 rounded-xl px-4 py-2.5 text-sm text-gray-200 focus:outline-none focus:border-cyan-500 transition">
      </div>

      <div id="loginError" class="hidden text-xs text-red-400 bg-red-950/40 border border-red-800/50 p-2.5 rounded-xl text-center"></div>

      <button type="submit" id="submitBtn" class="w-full bg-gradient-to-r from-cyan-500 via-blue-600 to-indigo-600 hover:from-cyan-400 hover:to-indigo-500 text-white font-semibold py-2.5 rounded-xl shadow-lg shadow-blue-500/25 text-sm transition">
        🔒 Login to Dashboard
      </button>
    </form>

    <div class="bg-gray-950/80 border border-gray-800 rounded-2xl p-3.5 text-xs text-gray-400 space-y-1.5">
      <div class="text-amber-400 font-semibold flex items-center gap-1.5 text-xs">
        <span>👑</span> <span>Admin &amp; User Login Info:</span>
      </div>
      <p class="text-[11px] leading-relaxed text-gray-300">
        • <b>Master Admin:</b> Railway ke <code class="text-amber-300">ADMIN_USER</code> &amp; <code class="text-amber-300">ADMIN_PASSWORD</code> se login karein.<br>
        • <b>Users / Members:</b> Admin dwara banaye gaye username aur password se login karein.
      </p>
    </div>

    <div class="pt-3 border-t border-gray-800/80 text-center">
      <a href="https://t.me/Decoxed_nxkhil0" target="_blank" rel="noopener noreferrer" class="text-xs text-gray-400 hover:text-sky-300 transition inline-flex items-center gap-1.5">
        <svg class="w-3.5 h-3.5 fill-current" viewBox="0 0 24 24"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm4.64 6.8c-.15 1.58-.8 5.42-1.13 7.19-.14.75-.42 1-.68 1.03-.58.05-1.02-.38-1.58-.75-.88-.58-1.38-.94-2.23-1.5-.99-.65-.35-1.01.22-1.59.15-.15 2.71-2.48 2.76-2.69a.2.2 0 00-.05-.18c-.06-.05-.14-.03-.21-.02-.09.02-1.49.95-4.22 2.79-.4.27-.76.41-1.08.4-.36-.01-1.04-.2-1.55-.37-.63-.2-1.12-.31-1.08-.66.02-.18.27-.36.75-.55 2.92-1.27 4.86-2.11 5.83-2.51 2.78-1.16 3.35-1.36 3.73-1.36.08 0 .27.02.39.12.1.08.13.19.14.27-.01.06.01.24 0 .38z"/></svg>
        <span>Join Telegram: <span class="text-sky-400 underline">t.me/Decoxed_nxkhil0</span></span>
      </a>
    </div>
  </div>

  <script>
    async function handleLogin(e) {
      e.preventDefault();
      const u = document.getElementById('username').value.trim();
      const p = document.getElementById('password').value;
      const errBox = document.getElementById('loginError');
      const btn = document.getElementById('submitBtn');
      
      errBox.classList.add('hidden');
      btn.disabled = true;
      btn.textContent = 'Verifying...';
      
      try {
        const res = await fetch('/api/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ username: u, password: p })
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          window.location.href = '/';
        } else {
          errBox.textContent = data.error || 'Invalid username or password';
          errBox.classList.remove('hidden');
        }
      } catch (err) {
        errBox.textContent = 'Network or server error';
        errBox.classList.remove('hidden');
      } finally {
        btn.disabled = false;
        btn.textContent = '🔒 Login to Dashboard';
      }
    }
  </script>
</body>
</html>
"""

async def login_page_handler(request):
    if is_request_authenticated(request):
        raise web.HTTPFound("/")
    return web.Response(text=LOGIN_HTML, content_type="text/html")

async def login_api_handler(request):
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid request format"}, status=400)
    
    u = str(data.get("username", "")).strip()
    p = str(data.get("password", "")).strip()
    
    if not is_auth_enabled():
        return web.json_response({"ok": True, "role": "admin", "username": "admin"})
        
    admin_u = os.environ.get("ADMIN_USER", "")
    admin_p = os.environ.get("ADMIN_PASSWORD", "")
    
    # 1. Master Admin Authentication (Railway Environment Variables)
    if admin_u and admin_p and hmac.compare_digest(u, admin_u) and hmac.compare_digest(p, admin_p):
        resp = web.json_response({"ok": True, "role": "admin", "username": u})
        token = create_session_token(u, "admin")
        resp.set_cookie("panel_auth", token, max_age=86400*30, httponly=True, samesite="Lax")
        return resp

    # 2. Created Panel Member Authentication
    users = load_panel_users()
    for user in users:
        if hmac.compare_digest(user.get("username", ""), u) and hmac.compare_digest(user.get("password", ""), p):
            resp = web.json_response({"ok": True, "role": "user", "username": u})
            token = create_session_token(u, "user")
            resp.set_cookie("panel_auth", token, max_age=86400*30, httponly=True, samesite="Lax")
            return resp

    return web.json_response({"error": "Invalid username or password"}, status=401)

async def logout_handler(request):
    resp = web.HTTPFound("/login")
    resp.del_cookie("panel_auth")
    return resp



async def me_handler(request):
    user = get_current_user(request)
    if not user:
        return web.json_response({"authenticated": False}, status=401)
    return web.json_response({
        "authenticated": True,
        "username": user.get("username"),
        "role": user.get("role"),
        "is_admin": user.get("is_admin", False)
    })

async def admin_users_get_handler(request):
    if not is_admin_request(request):
        return web.json_response({"error": "Forbidden: Master Admin privileges required"}, status=403)
    users = load_panel_users()
    return web.json_response({
        "admin_user": ADMIN_USER or "admin",
        "users": users
    })

async def admin_users_post_handler(request):
    if not is_admin_request(request):
        return web.json_response({"error": "Forbidden: Master Admin privileges required"}, status=403)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON format"}, status=400)
    
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", "")).strip()
    
    if not username or not password:
        return web.json_response({"error": "Both username and password are required"}, status=400)
    if len(username) < 3:
        return web.json_response({"error": "Username must be at least 3 characters"}, status=400)
    if len(password) < 4:
        return web.json_response({"error": "Password must be at least 4 characters"}, status=400)
    if ADMIN_USER and username.lower() == ADMIN_USER.lower():
        return web.json_response({"error": "Cannot use master admin username"}, status=400)

    users = load_panel_users()
    for u in users:
        if u.get("username", "").lower() == username.lower():
            return web.json_response({"error": f"Username '{username}' already exists"}, status=400)

    new_user = {
        "username": username,
        "password": password,
        "role": "user",
        "created_at": time.strftime("%Y-%m-%d %H:%M")
    }
    users.append(new_user)
    save_panel_users(users)
    return web.json_response({"success": True, "user": new_user})

async def admin_users_delete_handler(request):
    if not is_admin_request(request):
        return web.json_response({"error": "Forbidden: Master Admin privileges required"}, status=403)
    username = str(request.query.get("username", "")).strip()
    if not username:
        return web.json_response({"error": "Username is required"}, status=400)

    users = load_panel_users()
    init_len = len(users)
    users = [u for u in users if u.get("username") != username]
    if len(users) == init_len:
        return web.json_response({"error": "User not found"}, status=404)
        
    save_panel_users(users)
    return web.json_response({"success": True, "message": f"User '{username}' deleted successfully"})

def create_app():
    app = web.Application(middlewares=[auth_middleware])
    app.router.add_get("/", index_handler)
    app.router.add_get("/admin", lambda r: web.HTTPFound("/#adminUserManagementCard"))
    app.router.add_get("/users", lambda r: web.HTTPFound("/#adminUserManagementCard"))
    app.router.add_get("/login", login_page_handler)
    app.router.add_post("/api/login", login_api_handler)
    app.router.add_get("/logout", logout_handler)

    app.router.add_get("/api/me", me_handler)
    app.router.add_get("/api/admin/users", admin_users_get_handler)
    app.router.add_post("/api/admin/users", admin_users_post_handler)
    app.router.add_delete("/api/admin/users", admin_users_delete_handler)

    app.router.add_get("/api/status", status_handler)
    app.router.add_get("/api/accounts", accounts_get_handler)
    app.router.add_post("/api/accounts", accounts_post_handler)
    app.router.add_delete("/api/accounts", accounts_delete_handler)
    app.router.add_post("/api/accounts/clean", accounts_clean_handler)
    app.router.add_post("/api/telegram/notify", telegram_notify_handler)
    app.router.add_post("/api/console/note", console_note_handler)
    app.router.add_post("/api/run/matches", run_matches_handler)
    app.router.add_post("/api/run/guild", run_guild_handler)
    app.router.add_post("/api/run/generate", run_generate_handler)
    app.router.add_post("/api/run/stop", run_stop_handler)
    app.router.add_get("/api/logs/stream", sse_logs_handler)
    return app

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    print(f"Starting Decoded Nikhil Web Panel on port {port}...")
    app = create_app()
    web.run_app(app, host="0.0.0.0", port=port)
