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
import re
import signal
from pathlib import Path
import aiohttp
import shutil
import traceback
from aiohttp import web

ROOT = Path(__file__).resolve().parent
ACCS_FILE = ROOT / "accs.txt"
USERS_FILE = ROOT / "panel_users.json"
OWNERS_FILE = ROOT / "account_owners.json"
PAYMENT_FILE = ROOT / "payment_config.json"
WALLET_FILE = ROOT / "panel_wallets.json"

# State management
current_process = None
current_owner = None
user_processes = {}  # owner key -> running process (one per user)
RUNS_DIR = Path(os.environ.get('PANEL_RUNS_DIR', '/tmp/panel_runs'))
MAX_PARALLEL = int(os.environ.get('MAX_PARALLEL_TASKS', '6') or 6)
BOT_DEFAULT_ROUNDS = int(os.environ.get('BOT_ROUNDS', '5') or 5)

def railway_log(line: str):
    # Railway shows everything printed to stdout in its Deploy Logs
    try:
        print(f"[PANEL {time.strftime('%Y-%m-%d %H:%M:%S')}] {line}", flush=True)
    except Exception:
        pass

def panel_log(line: str, owner=None):
    # Server-side log only (visible in Railway Deploy Logs); the dashboard no longer streams logs
    if owner:
        railway_log(f"({owner}) {line}")
    else:
        railway_log(line)

async def read_stream(stream, prefix="", owner=None):
    while True:
        line = await stream.readline()
        if not line:
            break
        text = line.decode('utf-8', errors='replace').rstrip()
        panel_log(f"{prefix}{text}", owner)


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

def admin_owner_key():
    return "admin:" + admin_owner_name()

def identity_key(user):
    # Strict identity key: "admin:<name>" for the Master Admin, "user:<name>" for members
    if not user:
        return ""
    name = str(user.get("username") or "").strip() or "unknown"
    return ("admin:" if user.get("is_admin") else "user:") + name

def normalize_owner_key(value):
    v = str(value or "").strip()
    if not v:
        return ""
    if v.startswith("admin:") or v.startswith("user:"):
        return v
    # Legacy entries stored only a bare username; map them safely by role
    if v == admin_owner_name():
        return "admin:" + v
    return "user:" + v

def owner_of(uid, owners):
    # Accounts without an owner (old/imported lines) belong to the Master Admin only
    return normalize_owner_key(owners.get(uid)) or admin_owner_key()

def accounts_for_user(user):
    accounts = load_saved_accounts()
    owners = load_owners()
    me = identity_key(user)
    if not me:
        return []
    mine = []
    for a in accounts:
        o = owner_of(a.get("uid", ""), owners)
        if o == me:
            a = dict(a)
            a["owner"] = o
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
    owners[uid] = identity_key(user) or admin_owner_key()
    save_owners(owners)

# HTML Dashboard Page
HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Decoded Nikhil - BR Rank Web Panel</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/qrcode-generator@1.4.4/qrcode.js"></script>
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
            You are logged in with Member permissions. You can add your own accounts, add funds to your own wallet and launch the bot. FamPay UPI, API keys, pricing, user management and server settings are restricted to the <b>Master Admin</b>.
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

        <!-- Payment & FamPay API Config (Master Admin only) -->
        <div id="paymentConfigCard" class="hidden bg-gray-900/90 p-5 rounded-2xl border-2 border-emerald-500/40 shadow-xl space-y-3.5">
          <div class="flex items-start justify-between gap-3">
            <div>
              <h2 class="text-md font-bold text-gray-100 flex items-center gap-2">
                <span>💳</span> <span>Payment &amp; FamPay Settings</span>
              </h2>
              <p class="text-xs text-gray-400 mt-1">Buyers ko dikhne wali payment details aur price yahan se set karein.</p>
            </div>
            <span class="shrink-0 text-[10px] bg-emerald-500/15 text-emerald-300 px-2.5 py-1 rounded-full border border-emerald-500/40 font-bold uppercase tracking-wide">ADMIN</span>
          </div>

          <div class="bg-gray-950/90 p-4 rounded-xl border border-gray-800 space-y-3">
            <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label class="text-[10px] font-semibold uppercase tracking-wider text-emerald-400/90 block mb-1">Method Name</label>
                <input id="payMethodName" type="text" placeholder="FamPay / UPI" class="w-full bg-gray-900 border border-gray-700 focus:border-emerald-500 rounded-lg px-3 py-2 text-xs text-gray-100 focus:outline-none transition font-mono">
              </div>
              <div>
                <label class="text-[10px] font-semibold uppercase tracking-wider text-emerald-400/90 block mb-1">FamPay / UPI ID</label>
                <input id="payUpiId" type="text" placeholder="yourname@fampay" class="w-full bg-gray-900 border border-gray-700 focus:border-emerald-500 rounded-lg px-3 py-2 text-xs text-gray-100 focus:outline-none transition font-mono">
              </div>
              <div>
                <label class="text-[10px] font-semibold uppercase tracking-wider text-emerald-400/90 block mb-1">Payee Name (QR par dikhega)</label>
                <input id="payPayeeName" type="text" placeholder="jaise: Nikhil Store" class="w-full bg-gray-900 border border-gray-700 focus:border-emerald-500 rounded-lg px-3 py-2 text-xs text-gray-100 focus:outline-none transition font-mono">
              </div>
              <div>
                <label class="text-[10px] font-semibold uppercase tracking-wider text-emerald-400/90 block mb-1">API Base URL</label>
                <input id="payApiBaseUrl" type="text" placeholder="https://api.fampay.co/v1" class="w-full bg-gray-900 border border-gray-700 focus:border-emerald-500 rounded-lg px-3 py-2 text-xs text-gray-100 focus:outline-none transition font-mono">
              </div>
              <div>
                <label class="text-[10px] font-semibold uppercase tracking-wider text-emerald-400/90 block mb-1">API Key</label>
                <input id="payApiKey" type="password" autocomplete="new-password" placeholder="Naya key likhein (purani safe rehti hai)" class="w-full bg-gray-900 border border-gray-700 focus:border-emerald-500 rounded-lg px-3 py-2 text-xs text-gray-100 focus:outline-none transition font-mono">
                <div id="payKeyStatus" class="text-[10px] text-gray-500 mt-1 font-mono">API Key: not set</div>
              </div>
              <div>
                <label class="text-[10px] font-semibold uppercase tracking-wider text-emerald-400/90 block mb-1">Merchant ID</label>
                <input id="payMerchantId" type="text" placeholder="merchant id" class="w-full bg-gray-900 border border-gray-700 focus:border-emerald-500 rounded-lg px-3 py-2 text-xs text-gray-100 focus:outline-none transition font-mono">
              </div>
              <div>
                <label class="text-[10px] font-semibold uppercase tracking-wider text-emerald-400/90 block mb-1">Price per Launch / Plan (₹)</label>
                <input id="payPricePerLaunch" type="number" min="0" step="1" placeholder="50" class="w-full bg-gray-900 border border-gray-700 focus:border-emerald-500 rounded-lg px-3 py-2 text-xs text-gray-100 focus:outline-none transition font-mono">
              </div>
            </div>
            <div>
              <label class="text-[10px] font-semibold uppercase tracking-wider text-emerald-400/90 block mb-1">Payment Instructions</label>
              <textarea id="payInstructions" rows="3" placeholder="Jaise: Payment ke baad UTR number yahan submit karein, 10 min mein activate ho jayega." class="w-full bg-gray-900 border border-gray-700 focus:border-emerald-500 rounded-lg px-3 py-2 text-xs text-gray-100 focus:outline-none transition"></textarea>
            </div>
            <button onclick="savePaymentConfig()" class="w-full bg-gradient-to-r from-emerald-500 via-teal-500 to-emerald-600 hover:from-emerald-400 hover:to-teal-500 text-gray-950 font-bold py-2.5 rounded-xl text-xs shadow-lg shadow-emerald-500/20 transition flex items-center justify-center gap-1.5">
              <span>💾</span> <span>Save Payment Config</span>
            </button>
            <div id="payConfigStatus" class="text-xs text-center min-h-[16px]"></div>
          </div>

          <div class="space-y-2">
            <div class="flex items-center justify-between text-xs text-gray-300 font-medium">
              <span class="flex items-center gap-1.5">
                <span>🧾</span> <span>User Wallet Top-ups (<span id="adminWalletCount" class="font-bold text-emerald-400">0</span>)</span>
              </span>
              <button onclick="loadWalletTopups()" class="text-[11px] text-emerald-400 hover:text-emerald-300 hover:underline">🔄 Refresh</button>
            </div>
            <div class="text-[11px] text-gray-500">Ye sirf Master Admin ko dikhta hai — har user ka apna alag wallet hai.</div>
            <div id="adminWalletList" class="space-y-2 max-h-56 overflow-y-auto terminal-scroll pr-1">
              <div class="text-xs text-gray-500 text-center py-3">Loading top-ups...</div>
            </div>
          </div>
        </div>
        <!-- END ADMIN CONFIG -->

      </div>

      <!-- Right Column: Bot Launch, Payment & Accounts -->
      <div class="space-y-6 lg:col-span-2">
        
        <!-- Bot Launch -->
        <div id="botLaunchCard" class="bg-gray-900/80 p-5 rounded-2xl border border-gray-800 space-y-3.5">
          <div class="flex items-start justify-between gap-3">
            <div>
              <h2 class="text-md font-bold text-gray-200 flex items-center gap-2">
                <span>🚀</span> Bot Launch
              </h2>
              <p class="text-xs text-gray-400 mt-1">Ek click mein bot start karein. Kaam poora hone par bot khud ruk jayega aur panel wapas IDLE ho jayega.</p>
            </div>
            <span id="botStateBadge" class="shrink-0 text-[10px] px-2.5 py-1 rounded-full bg-emerald-500/10 text-emerald-300 border border-emerald-500/30 font-mono font-bold">IDLE</span>
          </div>

          <div>
            <label class="text-[10px] font-semibold uppercase tracking-wider text-cyan-400/90 block mb-1">
              🏰 Guild UID
            </label>
            <input type="text" id="guildUidInput" inputmode="numeric" autocomplete="off" placeholder="Enter Guild UID" class="w-full bg-gray-900 border border-gray-700 focus:border-cyan-500 rounded-lg px-3 py-2 text-xs text-gray-100 focus:outline-none transition font-mono">
            <div class="text-[10px] text-gray-500 mt-1">Apna Guild UID daalein — bot isi guild ke saath launch hoga.</div>
          </div>

          <div class="flex gap-2">
            <button id="btnStartBot" onclick="startMatches()" class="flex-1 bg-gradient-to-r from-cyan-500 via-blue-600 to-indigo-600 hover:from-cyan-400 hover:to-indigo-500 disabled:opacity-50 text-white font-semibold py-2.5 rounded-xl text-xs shadow-lg shadow-blue-500/20 transition flex items-center justify-center gap-1.5">
              <span>▶</span> <span>Bot Launch</span>
            </button>
            <button id="btnStopBot" onclick="stopProcess()" disabled class="flex-1 bg-red-600 hover:bg-red-700 disabled:opacity-40 text-white font-semibold py-2.5 rounded-xl text-xs shadow transition flex items-center justify-center gap-1.5">
              <span>⏹</span> <span>Stop</span>
            </button>
          </div>
          <div id="botLaunchStatus" class="text-[11px] text-center min-h-[14px]"></div>
        </div>

        <!-- Wallet & Add Fund (strictly per-user balance) -->
        <div id="walletCard" class="bg-gray-900/80 p-5 rounded-2xl border border-gray-800 space-y-3.5">
          <div class="flex items-start justify-between gap-3">
            <div>
              <h2 class="text-md font-bold text-gray-200 flex items-center gap-2">
                <span>💰</span> My Wallet
              </h2>
              <p class="text-xs text-gray-400 mt-1">Apna balance dekhein aur FamPay UPI QR se fund add karein.</p>
            </div>
            <span class="shrink-0 text-[10px] px-2.5 py-1 rounded-full bg-emerald-500/10 text-emerald-300 border border-emerald-500/30 font-mono font-bold">MY OWN WALLET</span>
          </div>

          <div class="bg-gradient-to-r from-emerald-950/70 via-teal-950/50 to-gray-950 border border-emerald-500/30 rounded-2xl p-4 flex items-center justify-between gap-3">
            <div>
              <div class="text-[10px] uppercase tracking-wider text-emerald-300/80">Wallet Balance</div>
              <div class="text-2xl font-bold text-emerald-300 font-mono">₹<span id="walletBalance">0</span></div>
              <div class="text-[10px] text-gray-500 font-mono mt-0.5">Account: <span id="walletOwner">—</span></div>
            </div>
            <button onclick="loadWallet()" class="text-[11px] text-emerald-300 hover:text-emerald-200 hover:underline shrink-0">🔄 Refresh</button>
          </div>

          <div class="bg-gray-950/90 p-4 rounded-xl border border-gray-800 space-y-3">
            <div class="text-xs font-semibold text-gray-200 flex items-center gap-1.5">
              <span>➕</span> <span>Add Fund (FamPay UPI QR)</span>
            </div>
            <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label class="text-[10px] font-semibold uppercase tracking-wider text-emerald-400/90 block mb-1">Amount (₹)</label>
                <input id="fundAmount" type="number" min="1" step="1" placeholder="jaise: 100" class="w-full bg-gray-900 border border-gray-700 focus:border-emerald-500 rounded-lg px-3 py-2 text-xs text-gray-100 focus:outline-none transition font-mono">
              </div>
              <div class="flex items-end">
                <button onclick="generateFundQr()" class="w-full bg-gradient-to-r from-emerald-500 via-teal-500 to-emerald-600 hover:from-emerald-400 hover:to-teal-500 text-gray-950 font-bold py-2 rounded-lg text-xs shadow-lg shadow-emerald-500/20 transition flex items-center justify-center gap-1.5">
                  <span>🔳</span> <span>Generate QR</span>
                </button>
              </div>
            </div>

            <div id="fundQrBox" class="hidden bg-white rounded-xl p-3 space-y-2 text-center">
              <div class="text-[10px] font-bold uppercase tracking-wider text-gray-700">FamPay · Scan &amp; Pay</div>
              <div id="fundQrImage" class="flex items-center justify-center min-h-[10rem]"></div>
              <div class="text-[11px] font-mono text-gray-800 break-all">UPI: <b id="fundQrUpi">—</b></div>
              <div class="text-xl font-bold text-gray-900 font-mono">₹<span id="fundQrAmount">0</span></div>
              <div class="text-[10px] text-gray-500 font-mono">Ref: <span id="fundQrRef">—</span></div>
            </div>

            <div id="fundPayLinkBox" class="hidden text-[11px] text-gray-300 bg-gray-900 border border-gray-700 rounded-lg p-2 break-all"></div>

            <div>
              <label class="text-[10px] font-semibold uppercase tracking-wider text-emerald-400/90 block mb-1">Payment UTR / Reference No.</label>
              <input id="fundUtr" type="text" placeholder="Payment ke baad UTR / 12-digit reference" class="w-full bg-gray-900 border border-gray-700 focus:border-emerald-500 rounded-lg px-3 py-2 text-xs text-gray-100 focus:outline-none transition font-mono">
            </div>
            <button onclick="verifyFundPayment()" class="w-full bg-gradient-to-r from-cyan-500 via-blue-600 to-indigo-600 hover:from-cyan-400 hover:to-indigo-500 text-white font-bold py-2.5 rounded-xl text-xs shadow-lg shadow-blue-500/20 transition flex items-center justify-center gap-1.5">
              <span>✅</span> <span>Verify &amp; Add Money</span>
            </button>
            <div id="fundStatus" class="text-xs text-center min-h-[16px]"></div>
          </div>

          <div class="space-y-2">
            <div class="flex items-center justify-between text-xs text-gray-300 font-medium">
              <span class="flex items-center gap-1.5">
                <span>🧾</span> <span>My Transactions (<span id="walletTxCount" class="font-bold text-emerald-400">0</span>)</span>
              </span>
              <button onclick="loadWallet()" class="text-[11px] text-emerald-400 hover:text-emerald-300 hover:underline">🔄 Refresh</button>
            </div>
            <div id="walletTxList" class="space-y-2 max-h-56 overflow-y-auto terminal-scroll pr-1">
              <div class="text-xs text-gray-500 text-center py-3">Loading...</div>
            </div>
          </div>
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
    const statusText = document.getElementById('statusText');
    const statusBadge = document.getElementById('statusBadge');
    const stopBtn = document.getElementById('stopBtn');
    const botStateBadge = document.getElementById('botStateBadge');
    const btnStartBot = document.getElementById('btnStartBot');
    const btnStopBot = document.getElementById('btnStopBot');
    const botLaunchStatus = document.getElementById('botLaunchStatus');

    let currentUserRole = 'user';
    let currentUsername = '';
    let isMasterAdmin = false;
    let currentAccountList = [];
    let wasRunning = false;
    let paymentConfig = {};

    function escapeHtml(str) {
      if (!str) return '';
      return String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }

    // Safe JSON reader: any empty / HTML / invalid response becomes {}
    // so the UI always gets a clear error state instead of hanging.
    async function readJson(res) {
      try {
        const text = await res.text();
        if (!text) return {};
        const parsed = JSON.parse(text);
        return (parsed && typeof parsed === 'object') ? parsed : {};
      } catch (e) {
        return {};
      }
    }

    function elVal(id) {
      const el = document.getElementById(id);
      return el ? String(el.value).trim() : '';
    }

    function setText(id, text) {
      const el = document.getElementById(id);
      if (el) el.textContent = text;
    }

    async function checkCurrentUser() {
      try {
        const res = await fetch('/api/me');
        if (!res.ok) {
          window.location.href = '/login';
          return;
        }
        const data = await readJson(res);
        currentUserRole = data.role || 'user';
        currentUsername = data.username || 'User';
        isMasterAdmin = Boolean(data.is_admin);

        const badgeContainer = document.getElementById('roleBadgeContainer');
        if (badgeContainer) {
          badgeContainer.classList.remove('hidden');
          if (isMasterAdmin) {
            badgeContainer.innerHTML = '<div class="flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-amber-500/10 border border-amber-500/30 text-amber-300 text-xs font-semibold shadow-sm"><span>👑</span> <span>Master Admin: <b>' + escapeHtml(currentUsername) + '</b></span></div>';
          } else {
            badgeContainer.innerHTML = '<div class="flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-blue-500/10 border border-blue-500/30 text-blue-300 text-xs font-semibold shadow-sm"><span>👤</span> <span>Member: <b>' + escapeHtml(currentUsername) + '</b></span></div>';
          }
        }

        if (isMasterAdmin) {
          const uCard = document.getElementById('adminUserManagementCard');
          if (uCard) uCard.classList.remove('hidden');
          const navBtn = document.getElementById('navCreateUserBtn');
          if (navBtn) navBtn.classList.remove('hidden');
          const payCard = document.getElementById('paymentConfigCard');
          if (payCard) payCard.classList.remove('hidden');
          loadCreatedUsers();
          loadWalletTopups();
          const delAll = document.getElementById('deleteAllAccountsBtn');
          if (delAll) delAll.classList.remove('hidden');
        } else {
          const banner = document.getElementById('regularUserBanner');
          if (banner) banner.classList.remove('hidden');
          const delAllM = document.getElementById('deleteAllAccountsBtn');
          if (delAllM) delAllM.classList.remove('hidden');
          // Members never get the admin config card
          const payCardM = document.getElementById('paymentConfigCard');
          if (payCardM) payCardM.classList.add('hidden');
        }
        loadWallet();
      } catch (err) {
        console.error('Failed to check user role:', err);
      }
    }

    function focusUserManagement() {
      const card = document.getElementById('adminUserManagementCard');
      if (!card) return;
      card.classList.remove('hidden');
      card.scrollIntoView({ behavior: 'smooth', block: 'center' });
      card.classList.add('ring-4', 'ring-amber-400/80', 'ring-offset-2', 'ring-offset-gray-900');
      setTimeout(() => {
        card.classList.remove('ring-4', 'ring-amber-400/80', 'ring-offset-2', 'ring-offset-gray-900');
      }, 2500);
      const uInput = document.getElementById('newMemberUser');
      if (uInput) uInput.focus();
    }

    async function loadCreatedUsers() {
      const listContainer = document.getElementById('usersListContainer');
      const countEl = document.getElementById('userCount');
      if (!listContainer) return;

      listContainer.innerHTML = '<p class="text-amber-400/80 text-xs py-2 text-center flex items-center justify-center gap-2 font-mono"><span>⏳</span> <span>Loading users...</span></p>';

      // Safety: the list must never stay stuck on the loading placeholder
      setTimeout(() => {
        if (listContainer.innerHTML.indexOf('Loading users...') !== -1) {
          listContainer.innerHTML = '<p class="text-gray-500 text-xs py-2 text-center">Users load nahi ho paye. Refresh dabakar dobara try karein.</p>';
        }
      }, 12000);

      try {
        const res = await fetch('/api/admin/users');
        if (!res.ok) {
          const errData = await readJson(res).catch(() => ({}));
          listContainer.innerHTML = '<p class="text-red-400 text-xs py-2 text-center font-medium">❌ ' + escapeHtml(errData.error || ('Failed to load users (Status ' + res.status + ')')) + '</p>';
          return;
        }
        const data = await readJson(res);
        const users = data.users || [];
        if (countEl) countEl.textContent = users.length;

        if (users.length === 0) {
          listContainer.innerHTML = '<div class="p-4 bg-gray-950/60 rounded-xl border border-gray-800 text-gray-400 text-xs text-center space-y-1"><div>Abhi tak koi user nahi banaya gaya hai.</div><div class="text-[11px] text-amber-400/80">Upar form me Username aur Password daal kar "Create User" dabayein.</div></div>';
          return;
        }

        listContainer.innerHTML = users.map(u => {
          const src = u.source === 'self-register' ? 'SELF REGISTER' : 'MEMBER';
          return '<div class="p-3 bg-gray-950/90 rounded-xl border border-gray-800/90 hover:border-amber-500/30 transition flex items-center justify-between gap-2 text-xs">'
            + '<div class="space-y-1">'
            + '<div class="flex items-center gap-2">'
            + '<span class="font-bold text-gray-100 font-mono text-sm">' + escapeHtml(u.username) + '</span>'
            + '<span class="text-[10px] bg-blue-500/15 text-blue-300 border border-blue-500/30 px-2 py-0.5 rounded font-mono font-semibold">' + src + '</span>'
            + '</div>'
            + '<div class="text-[11px] text-gray-400 font-mono flex items-center gap-2">'
            + '<span class="text-gray-300">Pass: <code class="bg-gray-900 px-1.5 py-0.5 rounded text-amber-300 border border-gray-700">' + escapeHtml(u.password) + '</code></span>'
            + '<span class="text-gray-600">•</span>'
            + '<span class="text-[10px] text-gray-500">' + escapeHtml(u.created_at || '') + '</span>'
            + '</div>'
            + '</div>'
            + '<div class="flex items-center gap-1.5">'
            + '<button onclick="copyCredentials(\'' + escapeHtml(u.username) + '\', \'' + escapeHtml(u.password) + '\')" class="px-2.5 py-1.5 bg-amber-500/10 hover:bg-amber-500/20 text-amber-300 border border-amber-500/30 rounded-lg text-xs font-semibold transition" title="Copy Login Details">📋</button>'
            + '<button onclick="deleteCreatedUser(\'' + escapeHtml(u.username) + '\')" class="px-2.5 py-1.5 bg-red-950/60 hover:bg-red-900 text-red-300 border border-red-800/40 rounded-lg text-xs font-semibold transition" title="Delete User">🗑️</button>'
            + '</div>'
            + '</div>';
        }).join('');
      } catch (err) {
        listContainer.innerHTML = '<p class="text-red-400 text-xs py-2 text-center font-medium">❌ Error connecting to server.</p>';
      } finally {
        if (listContainer.innerHTML.indexOf('Loading users...') !== -1) {
          listContainer.innerHTML = '<p class="text-gray-500 text-xs py-2 text-center">Users load nahi ho paye. Refresh dabakar dobara try karein.</p>';
        }
      }
    }

    async function deleteCreatedUser(username) {
      if (!confirm('User ' + username + ' delete karna hai?')) return;
      try {
        const res = await fetch('/api/admin/users?username=' + encodeURIComponent(username), {method: 'DELETE'});
        const data = await readJson(res).catch(() => ({}));
        if (!res.ok) alert('❌ ' + (data.error || 'Delete failed'));
        loadCreatedUsers();
      } catch (e) {
        alert('❌ Network error while deleting user.');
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
        const data = await readJson(res);
        if (res.ok && data.success) {
          statusEl.textContent = '✅ User \'' + u + '\' successfully ban gaya!';
          statusEl.className = 'text-xs text-emerald-400 text-center font-bold py-1';

          if (successBox && copyBtn && successMsg) {
            successMsg.textContent = '🎉 User \'' + u + '\' ban gaya! Login details copy karke share karein.';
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
      const nl = String.fromCharCode(10);
      const loginUrl = window.location.origin + '/login';
      const text = ['🔥 DECODED NIKHIL WEB PANEL ACCESS', '', '🌐 Website Login: ' + loginUrl, '👤 Username: ' + u, '🔑 Password: ' + p, '', '⚠️ Note: Login karke aap panel ke bots aur matches run kar sakte hain.'].join(nl);
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(() => {
          alert('✅ \'' + u + '\' ke login details copy ho gaye!');
        }).catch(() => {
          prompt('Copy login details:', text);
        });
      } else {
        prompt('Copy login details:', text);
      }
    }

    async function fetchAccounts() {
      try {
        const res = await fetch('/api/accounts');
        const list = await readJson(res);
        currentAccountList = Array.isArray(list) ? list : [];
        document.getElementById('accCount').textContent = currentAccountList.length;

        const squads = Math.floor(currentAccountList.length / 4);
        const remainder = currentAccountList.length % 4;
        let badgeText = squads + (squads !== 1 ? ' Squads' : ' Squad');
        if (remainder > 0) badgeText += ' (+' + remainder + ' waiting)';
        const badgeEl = document.getElementById('squadBadge');
        if (badgeEl) badgeEl.textContent = badgeText;

        renderAccountsTable(currentAccountList);
      } catch (e) {}
    }

    function renderAccountsTable(list) {
      const container = document.getElementById('accountsTable');
      if (!container) return;
      if (!list || list.length === 0) {
        container.innerHTML = '<p class="text-gray-500 py-4 text-center">No accounts added by you yet.</p>';
        return;
      }
      container.innerHTML = list.map(acc => {
        const status = acc.valid !== false
          ? '<span class="text-[10px] text-emerald-400 bg-emerald-950/60 border border-emerald-800/40 px-1.5 py-0.5 rounded font-mono">✅ Ready</span>'
          : '<span class="text-[10px] text-red-400 bg-red-950/60 border border-red-800/40 px-1.5 py-0.5 rounded font-mono">⚠️ Incomplete</span>';
        return '<div class="py-2.5 flex items-center justify-between hover:bg-gray-800/40 px-2 rounded-lg transition">'
          + '<div class="flex items-center space-x-2.5 flex-wrap">'
          + '<span class="text-gray-500 font-mono text-[11px]">#' + acc.index + '</span>'
          + '<span class="text-gray-200 font-mono font-medium">' + escapeHtml(acc.uid) + '</span>'
          + '<span class="px-1.5 py-0.5 rounded bg-gray-800 text-gray-400 text-[10px] font-mono">' + escapeHtml(acc.region || 'IND') + '</span>'
          + status
          + '</div>'
          + '<button onclick="deleteAccount(\'' + escapeHtml(acc.uid) + '\', ' + acc.index + ')" class="shrink-0 flex items-center gap-1 text-red-300 hover:text-white text-[11px] font-semibold px-2.5 py-1.5 rounded-lg bg-red-950/50 hover:bg-red-600 border border-red-800/50 transition">🗑️ Delete</button>'
          + '</div>';
      }).join('');
    }

    function switchAddMode(mode) {
      const splitDiv = document.getElementById('addModeSplit');
      const rawDiv = document.getElementById('addModeRaw');
      const splitBtn = document.getElementById('tabSplitBtn');
      const rawBtn = document.getElementById('tabRawBtn');
      if (!splitDiv || !rawDiv) return;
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
        const data = await readJson(res);
        if (res.ok && data.success) {
          statusEl.textContent = '✅ Account UID ' + uid + ' (' + region + ') saved successfully!';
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
        const data = await readJson(res).catch(() => ({}));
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
      const data = await readJson(res).catch(() => ({}));
      alert(res.ok && data.success ? '✅ Saare accounts delete ho gaye.' : '❌ ' + (data.error || 'Delete failed'));
      fetchAccounts();
    }

    async function validateAccounts() {
      await fetchAccounts();
      const valid = currentAccountList.filter(a => a.valid !== false).length;
      const invalid = currentAccountList.length - valid;
      const box = document.getElementById('validationSummary');
      if (!box) return;
      box.classList.remove('hidden');
      if (invalid === 0) {
        box.className = 'text-xs p-2.5 rounded-xl border bg-emerald-950/40 border-emerald-800/50 text-emerald-300';
        box.innerHTML = '✅ All <b>' + valid + '</b> accounts have valid UID and password format!';
      } else {
        box.className = 'text-xs p-2.5 rounded-xl border bg-amber-950/40 border-amber-800/50 text-amber-300';
        box.innerHTML = '⚠️ <b>' + valid + '</b> valid, <b>' + invalid + '</b> incomplete/invalid accounts found.';
      }
      setTimeout(() => { box.classList.add('hidden'); }, 6000);
    }

    async function cleanInvalidAccounts() {
      if (!confirm('Remove all incomplete or invalid account lines from accs.txt?')) return;
      try {
        const res = await fetch('/api/accounts/clean', {method: 'POST'});
        const data = await readJson(res);
        alert('Cleaned: ' + data.removed + ' invalid account(s) removed.');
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
        alert('Copied ' + currentAccountList.length + ' accounts to clipboard!');
      }).catch(() => {
        alert('Failed to copy.');
      });
    }

    function setBotStatus(message, isError) {
      if (!botLaunchStatus) return;
      botLaunchStatus.textContent = message;
      if (isError === true) {
        botLaunchStatus.className = 'text-[11px] text-center min-h-[14px] text-red-400';
      } else if (isError === false) {
        botLaunchStatus.className = 'text-[11px] text-center min-h-[14px] text-emerald-400';
      } else {
        botLaunchStatus.className = 'text-[11px] text-center min-h-[14px] text-amber-300';
      }
    }

    async function startMatches() {
      const guildEl = document.getElementById('guildUidInput');
      const guildUid = guildEl ? String(guildEl.value).trim() : '';
      if (!guildUid) {
        setBotStatus('❌ Pehle Guild UID daalein (Enter Guild UID).', true);
        if (guildEl) guildEl.focus();
        return;
      }
      setBotStatus('⏳ Bot launch request bheji ja rahi hai...', null);
      try {
        const res = await fetch('/api/run/matches', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({guild_uid: guildUid})
        });
        const data = await readJson(res);
        if (!res.ok) {
          setBotStatus('❌ ' + (data.error || ('Bot start nahi hua (Status ' + res.status + ')')), true);
        } else if (!data.started) {
          setBotStatus('❌ Bot start nahi hua — server ne koi task shuru nahi kiya.', true);
        } else {
          setBotStatus('✅ Bot start ho gaya — Guild ' + escapeHtml(data.guild_uid || guildUid) + ', ' + data.accounts + ' accounts. Kaam poora hone par khud ruk jayega.', false);
        }
      } catch (err) {
        setBotStatus('❌ Network error: server se connect nahi ho paya.', true);
      }
      checkStatus();
    }

    async function stopProcess() {
      setBotStatus('⏹ Stop signal bheja gaya...', null);
      try {
        await fetch('/api/run/stop', {method: 'POST'});
      } catch (err) {
        setBotStatus('❌ Stop nahi ho paya (network error).', true);
        return;
      }
      setTimeout(checkStatus, 1000);
    }

    async function checkStatus() {
      try {
        const res = await fetch('/api/status');
        if (!res.ok) return;
        const data = await readJson(res);

        if (data.running) {
          statusText.textContent = 'Process Running: ' + data.task;
          statusBadge.className = 'flex items-center space-x-2 px-3 py-1.5 rounded-full bg-amber-500/10 border border-amber-500/30 text-amber-400 text-xs font-semibold';
          stopBtn.classList.remove('hidden');
          if (botStateBadge) {
            botStateBadge.textContent = 'RUNNING';
            botStateBadge.className = 'shrink-0 text-[10px] px-2.5 py-1 rounded-full bg-amber-500/10 text-amber-300 border border-amber-500/30 font-mono font-bold';
          }
          if (btnStartBot) btnStartBot.disabled = true;
          if (btnStopBot) btnStopBot.disabled = false;
          wasRunning = true;
        } else {
          statusText.textContent = 'System Ready (Idle)';
          statusBadge.className = 'flex items-center space-x-2 px-3 py-1.5 rounded-full bg-emerald-500/10 border border-emerald-500/30 text-emerald-400 text-xs font-semibold';
          stopBtn.classList.add('hidden');
          if (botStateBadge) {
            botStateBadge.textContent = 'IDLE';
            botStateBadge.className = 'shrink-0 text-[10px] px-2.5 py-1 rounded-full bg-emerald-500/10 text-emerald-300 border border-emerald-500/30 font-mono font-bold';
          }
          if (btnStartBot) btnStartBot.disabled = false;
          if (btnStopBot) btnStopBot.disabled = true;

          if (wasRunning) {
            wasRunning = false;
            setBotStatus('✅ Bot task complete ho gaya — panel wapas IDLE hai.', false);
          }
        }
      } catch (err) {}
    }

    function money(value) {
      const n = Number(value);
      if (!isFinite(n)) return '0';
      return n % 1 === 0 ? String(n) : n.toFixed(2);
    }

    function fillPaymentForm() {
      // Master Admin only — this form is never rendered for regular members
      if (!isMasterAdmin) return;
      const set = (id, value) => { const el = document.getElementById(id); if (el) el.value = value; };
      set('payMethodName', paymentConfig.method_name || '');
      set('payUpiId', paymentConfig.upi_id || '');
      set('payPayeeName', paymentConfig.payee_name || '');
      set('payApiBaseUrl', paymentConfig.api_base_url || '');
      set('payMerchantId', paymentConfig.merchant_id || '');
      set('payPricePerLaunch', paymentConfig.price_per_launch || '');
      set('payInstructions', paymentConfig.instructions || '');
      setText('payKeyStatus', paymentConfig.has_api_key ? 'API Key: saved (badalne ke liye naya key likhein)' : 'API Key: not set');
    }

    async function loadPaymentConfig() {
      if (!isMasterAdmin) return;
      try {
        const res = await fetch('/api/payment/config');
        if (!res.ok) return;
        const data = await readJson(res);
        paymentConfig = data.config || {};
        fillPaymentForm();
      } catch (e) {}
    }

    async function savePaymentConfig() {
      const statusEl = document.getElementById('payConfigStatus');
      const payload = {
        method_name: elVal('payMethodName'),
        upi_id: elVal('payUpiId'),
        payee_name: elVal('payPayeeName'),
        api_base_url: elVal('payApiBaseUrl'),
        merchant_id: elVal('payMerchantId'),
        price_per_launch: elVal('payPricePerLaunch'),
        instructions: elVal('payInstructions')
      };
      const newKey = elVal('payApiKey');
      if (newKey) payload.api_key = newKey;

      statusEl.textContent = '⏳ Saving...';
      statusEl.className = 'text-xs text-amber-300 text-center';
      try {
        const res = await fetch('/api/payment/config', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(payload)
        });
        const data = await readJson(res).catch(() => ({}));
        if (!res.ok) {
          statusEl.textContent = '❌ ' + (data.error || 'Config save nahi hui');
          statusEl.className = 'text-xs text-red-400 text-center';
          return;
        }
        paymentConfig = data.config || {};
        fillPaymentForm();
        const keyEl = document.getElementById('payApiKey');
        if (keyEl) keyEl.value = '';
        statusEl.textContent = '✅ Payment config save ho gayi!';
        statusEl.className = 'text-xs text-emerald-400 text-center font-semibold';
      } catch (e) {
        statusEl.textContent = '❌ Network error while saving.';
        statusEl.className = 'text-xs text-red-400 text-center';
      }
    }

    let fundQrRef = '';

    function setFundStatus(msg, tone) {
      const el = document.getElementById('fundStatus');
      if (!el) return;
      el.textContent = msg;
      el.className = 'text-xs text-center min-h-[16px] ' + (tone === 'error' ? 'text-red-400 font-medium' : tone === 'ok' ? 'text-emerald-400 font-semibold' : 'text-amber-300');
    }

    function renderQrInto(container, text) {
      if (!container) return false;
      container.innerHTML = '';
      if (window.qrcode) {
        try {
          const qr = qrcode(0, 'M');
          qr.addData(text);
          qr.make();
          container.innerHTML = qr.createSvgTag({cellSize: 5, margin: 0, scalable: true});
          const svg = container.querySelector('svg');
          if (svg) {
            svg.style.width = '100%';
            svg.style.maxWidth = '220px';
            svg.style.height = 'auto';
          }
          return true;
        } catch (e) {}
      }
      return false;
    }

    async function loadWallet() {
      try {
        const res = await fetch('/api/wallet');
        if (!res.ok) return;
        const data = await readJson(res);
        setText('walletBalance', money(data.balance || 0));
        setText('walletOwner', data.username || currentUsername || '—');
        const txs = data.transactions || [];
        const countEl = document.getElementById('walletTxCount');
        if (countEl) countEl.textContent = txs.length;
        const listEl = document.getElementById('walletTxList');
        if (!listEl) return;
        if (txs.length === 0) {
          listEl.innerHTML = '<div class="text-xs text-gray-500 text-center py-3">Abhi koi transaction nahi hai.</div>';
          return;
        }
        listEl.innerHTML = txs.map(t => {
          const st = String(t.status || 'credited').toLowerCase();
          const tone = st === 'credited'
            ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
            : 'bg-amber-500/15 text-amber-300 border-amber-500/30';
          return '<div class="p-2.5 bg-gray-950/90 rounded-xl border border-gray-800 text-[11px] flex items-center justify-between gap-2">'
            + '<div class="space-y-0.5">'
            + '<div class="font-mono text-emerald-300 font-bold">+₹' + money(t.amount) + '</div>'
            + '<div class="text-gray-400 font-mono">UTR ' + escapeHtml(t.utr || '—') + (t.ref ? ' · ' + escapeHtml(t.ref) : '') + '</div>'
            + '<div class="text-gray-500">' + escapeHtml(t.created_at || '') + '</div>'
            + '</div>'
            + '<span class="shrink-0 px-2 py-0.5 rounded border font-mono uppercase ' + tone + '">' + escapeHtml(t.status || 'credited') + '</span>'
            + '</div>';
        }).join('');
      } catch (e) {}
    }

    async function generateFundQr() {
      const amount = parseInt(elVal('fundAmount') || '0', 10);
      const qrBox = document.getElementById('fundQrBox');
      const imgBox = document.getElementById('fundQrImage');
      const linkBox = document.getElementById('fundPayLinkBox');

      if (!amount || amount < 1) {
        setFundStatus('❌ Amount ₹1 ya usse zyada likhein.', 'error');
        return;
      }
      setFundStatus('⏳ FamPay QR generate ho raha hai...', null);

      try {
        const res = await fetch('/api/wallet/qr', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({amount: amount})
        });
        const data = await readJson(res).catch(() => ({}));
        if (!res.ok) {
          setFundStatus('❌ ' + (data.error || 'QR generate nahi hua'), 'error');
          return;
        }

        fundQrRef = data.ref || '';
        setText('fundQrUpi', data.upi_id || '—');
        setText('fundQrAmount', money(data.amount || amount));
        setText('fundQrRef', fundQrRef || '—');
        if (qrBox) qrBox.classList.remove('hidden');

        let drawn = false;
        if (data.qr_svg && imgBox) {
          imgBox.innerHTML = data.qr_svg;
          const svg = imgBox.querySelector('svg');
          if (svg) {
            svg.setAttribute('width', '200');
            svg.setAttribute('height', '200');
          }
          drawn = true;
        } else if (imgBox) {
          drawn = renderQrInto(imgBox, data.qr_data || '');
        }
        if (!drawn && imgBox) {
          imgBox.innerHTML = '<div class="text-[11px] text-gray-700 font-mono break-all">QR draw nahi ho paya. Neeche wale UPI pay link se payment karein.</div>';
        }
        if (data.qr_data && linkBox) {
          linkBox.classList.remove('hidden');
          linkBox.innerHTML = 'UPI pay link: <span class="font-mono text-emerald-300">' + escapeHtml(data.qr_data) + '</span>';
        }
        setFundStatus('✅ QR ready — ₹' + money(data.amount || amount) + ' pay karke UTR neeche daalein.', 'ok');
      } catch (e) {
        setFundStatus('❌ Network error while generating QR.', 'error');
      }
    }

    async function verifyFundPayment() {
      const utr = elVal('fundUtr');
      if (!fundQrRef) {
        setFundStatus('❌ Pehle amount daal kar QR generate karein.', 'error');
        return;
      }
      if (utr.length < 6) {
        setFundStatus('❌ Payment UTR / reference number sahi likhein.', 'error');
        return;
      }
      setFundStatus('⏳ Payment verify ho rahi hai...', null);

      try {
        const res = await fetch('/api/wallet/verify', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ref: fundQrRef, utr: utr})
        });
        const data = await readJson(res).catch(() => ({}));
        if (!res.ok) {
          setFundStatus('❌ ' + (data.error || 'Payment verify nahi hui'), 'error');
          return;
        }
        setFundStatus('✅ ₹' + money(data.credited || 0) + ' wallet mein add ho gaye. New balance: ₹' + money(data.balance || 0), 'ok');
        const utrEl = document.getElementById('fundUtr');
        if (utrEl) utrEl.value = '';
        const amtEl = document.getElementById('fundAmount');
        if (amtEl) amtEl.value = '';
        const qrBox = document.getElementById('fundQrBox');
        fundQrRef = '';
        if (qrBox) qrBox.classList.add('hidden');
        loadWallet();
        if (isMasterAdmin) loadWalletTopups();
      } catch (e) {
        setFundStatus('❌ Network error while verifying.', 'error');
      }
    }

    async function loadWalletTopups() {
      const listEl = document.getElementById('adminWalletList');
      const countEl = document.getElementById('adminWalletCount');
      if (!listEl || !isMasterAdmin) return;
      try {
        const res = await fetch('/api/wallet/all');
        if (!res.ok) return;
        const data = await readJson(res);
        const txs = data.transactions || [];
        if (countEl) countEl.textContent = txs.length;
        if (txs.length === 0) {
          listEl.innerHTML = '<div class="text-xs text-gray-500 text-center py-3">Abhi koi top-up nahi hui.</div>';
          return;
        }
        listEl.innerHTML = txs.map(t => {
          return '<div class="p-2.5 bg-gray-950/90 rounded-xl border border-gray-800 text-[11px] flex items-center justify-between gap-2">'
            + '<div class="space-y-0.5">'
            + '<div class="font-mono text-gray-200"><b>' + escapeHtml(t.username || t.owner || '—') + '</b></div>'
            + '<div class="text-emerald-300 font-mono">₹' + money(t.amount) + ' · UTR ' + escapeHtml(t.utr || '—') + '</div>'
            + '<div class="text-gray-500">' + escapeHtml(t.created_at || '') + '</div>'
            + '</div>'
            + '<span class="shrink-0 px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 font-mono uppercase">' + escapeHtml(t.status || 'credited') + '</span>'
            + '</div>';
        }).join('');
      } catch (e) {}
    }

    window.addEventListener('DOMContentLoaded', async () => {
      await checkCurrentUser();
      if (isMasterAdmin) {
        await loadCreatedUsers();
        await loadPaymentConfig();
        await loadWalletTopups();
      }
      await loadWallet();
      if (window.location.hash === '#adminUserManagementCard') {
        setTimeout(focusUserManagement, 300);
      }
      fetchAccounts();
      setInterval(checkStatus, 3000);
      checkStatus();
    });
</script>
</body>
</html>
"""

async def index_handler(request):
    user = get_current_user(request)
    page = HTML_PAGE
    # For regular members, strip the Master Admin only panels on the server side so
    # FamPay UPI / API / pricing markup never even reaches their browser.
    if user and user.get("role") == "user" and not user.get("is_admin"):
        page = page.replace('id="adminUserManagementCard" class="', 'id="adminUserManagementCard" class="hidden ')
        page = page.replace('id="navCreateUserBtn" class="', 'id="navCreateUserBtn" class="hidden ')
        start = page.find('<!-- Payment & FamPay API Config (Master Admin only) -->')
        end = page.find('<!-- END ADMIN CONFIG -->')
        if start != -1 and end > start:
            page = page[:start] + page[end + len('<!-- END ADMIN CONFIG -->'):]
    
    resp = web.Response(text=page, content_type="text/html")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp

async def status_handler(request):
    user = get_current_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    me = log_owner_name(request)
    proc = user_processes.get(me)
    running = proc is not None and proc.returncode is None
    if proc is not None and not running:
        # Finished on its own: reset only this user's running state
        if user_processes.get(me) is proc:
            user_processes.pop(me, None)
    task_name = getattr(proc, "_task_name", "Running") if running else "Idle"
    return web.json_response({"running": running, "task": task_name, "owner": me})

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
    accounts = load_saved_accounts()
    owners = load_owners()
    me = identity_key(user)

    # Every UID in the panel has exactly one owner. An existing UID (even an old
    # unowned line) can never be re-added, so one user can never duplicate or
    # hijack another user's account through accs.txt.
    existing_uids = {a.get("uid", "") for a in accounts if a.get("uid")}

    def claim_error(line):
        parts = line.split("|")
        if len(parts) < 2 or not parts[0].strip() or not parts[1].strip():
            return "Line galat hai - format UID|PASSWORD|... hona chahiye"
        u = parts[0].strip()
        if len(u) < 4:
            return "UID bahut chhota hai"
        if u in existing_uids:
            if owner_of(u, owners) == me:
                return "UID " + u + " aapke accounts mein pehle se hai"
            return "UID " + u + " kisi aur user ke paas already hai"
        return ""

    if bulk:
        lines_added = 0
        skipped = 0
        errors = []
        with open(ACCS_FILE, "a", encoding="utf-8") as f:
            for l in bulk.splitlines():
                l = l.strip()
                if not l or l.startswith("#"):
                    continue
                err = claim_error(l)
                if err:
                    skipped += 1
                    if len(errors) < 5:
                        errors.append(err)
                    continue
                u = l.split("|")[0].strip()
                f.write(l + "\n")
                owners[u] = me
                existing_uids.add(u)
                lines_added += 1
        save_owners(owners)
        return web.json_response({"success": True, "count": lines_added, "skipped": skipped, "errors": errors})

    line_to_write = ""
    if uid and pwd:
        line_to_write = f"{uid}|{pwd}||{region}||||||4"
    elif raw_line:
        line_to_write = raw_line

    if not line_to_write:
        return web.json_response({"error": "UID and password required"}, status=400)
    err = claim_error(line_to_write)
    if err:
        return web.json_response({"error": err}, status=409)
    u = line_to_write.split("|")[0].strip()
    with open(ACCS_FILE, "a", encoding="utf-8") as f:
        f.write(line_to_write + "\n")
    owners[u] = me
    save_owners(owners)
    return web.json_response({"success": True, "added": u})

async def accounts_delete_handler(request):
    user = get_current_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    accounts = load_saved_accounts()
    owners = load_owners()
    me = identity_key(user)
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
    me = identity_key(user)
    keep = [a for a in accounts if a.get("valid") or owner_of(a.get("uid", ""), owners) != me]
    removed = len(accounts) - len(keep)
    write_accounts(keep)
    return web.json_response({"success": True, "removed": removed, "remaining": len([a for a in keep if owner_of(a.get("uid",""), owners) == me])})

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

def run_safe_name(owner):
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in owner)
    return safe or "user"

def prepare_user_run_dir(owner, account_lines):
    # Strictly isolated working folder for this user: a fresh copy of the bot code
    # and ONLY this user's accs.txt. Nothing is symlinked to shared files, so one
    # user's run can never read or modify another user's accounts.
    d = RUNS_DIR / run_safe_name(owner)
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True, exist_ok=True)
    for item in ROOT.iterdir():
        if not item.is_file() or item.suffix != ".py" or item.name == "web_app.py":
            continue
        try:
            shutil.copy2(item, d / item.name)
        except Exception:
            pass
    accs_path = d / "accs.txt"
    with open(accs_path, "w", encoding="utf-8") as f:
        for line in account_lines:
            f.write(line + "\n")
    try:
        os.chmod(accs_path, 0o600)
    except Exception:
        pass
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
        panel_log(f"--- {finish_label} (Exit code {proc.returncode}) ---", owner)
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
    # Direct launch: no rounds selector, the bot decides its own match plan
    rounds = max(1, BOT_DEFAULT_ROUNDS)

    # Guild UID comes straight from the Bot Launch card and is used for THIS process only
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    guild_uid = str(body.get("guild_uid", "")).strip()
    if not guild_uid:
        return web.json_response({"error": "Guild UID zaroori hai. Bot Launch card mein Guild UID daalein."}, status=400)
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", guild_uid):
        return web.json_response({"error": "Guild UID sahi nahi hai (sirf letters/numbers, 1-32 characters)."}, status=400)

    if not (ROOT / "app.py").exists():
        return web.json_response({"error": "BR Matches ke liye app.py repo mein nahi hai. Pehle app.py upload karo."}, status=400)
    mine = [a for a in accounts_for_user(user) if a.get("valid")]
    if not mine:
        return web.json_response({"error": "Aapke paas koi saved account nahi hai. Pehle apne accounts add karo."}, status=400)

    lines = [a["raw"] for a in mine]
    uids = {a.get("uid", "") for a in mine}
    run_dir = prepare_user_run_dir(owner, lines)
    panel_log(f"--- Starting BR Matches ({rounds} rounds, {len(mine)} accounts, Guild {guild_uid}) ---", owner)

    run_env = os.environ.copy()
    run_env["GUILD_UID"] = guild_uid
    run_env["PANEL_GUILD_UID"] = guild_uid

    def finish_run():
        # Only this user's refreshed tokens are merged back, then the private
        # folder is wiped so no credentials stay behind on disk.
        merge_back_accounts(run_dir, uids)
        shutil.rmtree(run_dir, ignore_errors=True)

    await launch_user_process(
        owner, f"BR Matches (Guild {guild_uid})",
        [sys.executable, "-u", str(run_dir / "app.py")],
        f"3\n{rounds}\n0\n".encode(), run_dir,
        "Match Process Finished",
        env=run_env,
        on_done=finish_run,
    )
    return web.json_response({"started": True, "rounds": rounds, "accounts": len(mine), "guild_uid": guild_uid})

async def run_stop_handler(request):
    user = get_current_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    me = log_owner_name(request)
    proc = user_processes.get(me)
    if proc is None or proc.returncode is not None:
        if user_processes.get(me) is proc:
            user_processes.pop(me, None)
        return web.json_response({"success": True, "message": "Aapka koi task nahi chal raha"})
    # Stop only this user's own process
    try:
        proc.terminate()
        panel_log("--- Sent SIGTERM to running process ---", me)
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            panel_log("--- Force killed unresponsive process ---", me)
    except ProcessLookupError:
        pass
    except Exception as e:
        panel_log(f"[ERR] Failed to terminate: {e}", me)
    if user_processes.get(me) is proc:
        user_processes.pop(me, None)
    return web.json_response({"success": True})

# --- Payment / FamPay configuration ---

DEFAULT_PAYMENT_CONFIG = {
    "method_name": "FamPay / UPI",
    "upi_id": "",
    "payee_name": "",
    "api_base_url": "",
    "api_key": "",
    "merchant_id": "",
    "price_per_launch": 0,
    "instructions": "",
}


def load_payment_config():
    cfg = dict(DEFAULT_PAYMENT_CONFIG)
    try:
        with open(PAYMENT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for key in DEFAULT_PAYMENT_CONFIG:
                if key in data and data[key] is not None:
                    cfg[key] = data[key]
            # Older configs used a per-round price
            if "price_per_launch" not in data and data.get("price_per_round") is not None:
                cfg["price_per_launch"] = data.get("price_per_round")
    except Exception:
        pass
    return cfg


def save_payment_config(cfg):
    with open(PAYMENT_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def public_payment_config(cfg):
    # Only ever returned to the Master Admin. The API key itself is never sent anywhere.
    return {
        "method_name": cfg.get("method_name", ""),
        "upi_id": cfg.get("upi_id", ""),
        "payee_name": cfg.get("payee_name", ""),
        "merchant_id": cfg.get("merchant_id", ""),
        "price_per_launch": cfg.get("price_per_launch", 0),
        "instructions": cfg.get("instructions", ""),
        "api_base_url": cfg.get("api_base_url", ""),
        "has_api_key": bool(cfg.get("api_key")),
        "api_configured": bool(cfg.get("api_base_url")),
    }


def _as_price(value):
    try:
        price = float(value)
    except (TypeError, ValueError):
        return 0
    if price < 0:
        return 0
    return round(price, 2)


async def payment_config_handler(request):
    user = get_current_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    is_admin = bool(user.get("is_admin"))

    # FamPay UPI ID, API keys, gateway settings and pricing are Master Admin only
    if not is_admin:
        return web.json_response({"error": "Forbidden: Only Master Admin can view or change payment settings"}, status=403)

    if request.method == "GET":
        return web.json_response({"config": public_payment_config(load_payment_config())})
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid request format"}, status=400)

    cfg = load_payment_config()
    cfg["method_name"] = str(data.get("method_name", cfg["method_name"])).strip()[:80] or cfg["method_name"]
    cfg["upi_id"] = str(data.get("upi_id", cfg["upi_id"])).strip()[:120]
    cfg["payee_name"] = str(data.get("payee_name", cfg["payee_name"])).strip()[:80]
    cfg["api_base_url"] = str(data.get("api_base_url", cfg["api_base_url"])).strip()[:300]
    cfg["merchant_id"] = str(data.get("merchant_id", cfg["merchant_id"])).strip()[:120]
    cfg["price_per_launch"] = _as_price(data.get("price_per_launch", cfg["price_per_launch"]))
    cfg["price_per_round"] = cfg["price_per_launch"]
    cfg["instructions"] = str(data.get("instructions", cfg["instructions"])).strip()[:1500]
    new_key = str(data.get("api_key", "")).strip()
    if new_key:
        cfg["api_key"] = new_key[:300]
    if data.get("clear_api_key"):
        cfg["api_key"] = ""
    save_payment_config(cfg)
    return web.json_response({"success": True, "config": public_payment_config(cfg)})


# --- Per-user wallet (Add Fund via FamPay UPI QR) ---

def load_wallet_data():
    blank = {"wallets": {}, "transactions": [], "pending": {}}
    try:
        with open(WALLET_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            wallets = data.get("wallets")
            txs = data.get("transactions")
            pending = data.get("pending")
            if isinstance(wallets, dict):
                blank["wallets"] = wallets
            if isinstance(txs, list):
                blank["transactions"] = txs
            if isinstance(pending, dict):
                blank["pending"] = pending
    except Exception:
        pass
    return blank


def save_wallet_data(data):
    with open(WALLET_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def wallet_balance(data, owner):
    try:
        return round(float(data["wallets"].get(owner, 0) or 0), 2)
    except Exception:
        return 0.0


async def wallet_handler(request):
    user = get_current_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    me = identity_key(user)
    data = load_wallet_data()
    mine = [t for t in data["transactions"] if t.get("owner") == me]
    return web.json_response({
        "balance": wallet_balance(data, me),
        "username": user.get("username") or "",
        "transactions": mine[:100],
    })


async def wallet_all_handler(request):
    if not is_admin_request(request):
        return web.json_response({"error": "Forbidden: Only Master Admin can see all wallets"}, status=403)
    data = load_wallet_data()
    total = 0.0
    for key in data["wallets"]:
        total += wallet_balance(data, key)
    return web.json_response({
        "transactions": data["transactions"][:200],
        "wallets": len(data["wallets"]),
        "total_balance": round(total, 2),
    })


async def attempt_api_verify(cfg, utr, amount):
    """Optional FamPay API check. Returns ('paid'|'failed'|'unavailable', message)."""
    base = str(cfg.get("api_base_url") or "").strip().rstrip("/")
    key = str(cfg.get("api_key") or "").strip()
    if not base or not key:
        return "unavailable", "API configured nahi hai"
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    payload = {"utr": utr, "amount": amount, "upi_id": str(cfg.get("upi_id") or "")}
    try:
        timeout = aiohttp.ClientTimeout(total=12)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(base + "/payments/verify", json=payload, headers=headers) as resp:
                raw = await resp.text()
                try:
                    res = json.loads(raw)
                except Exception:
                    res = {}
                if resp.status >= 400:
                    return "failed", str(res.get("message") or res.get("error") or f"API error {resp.status}")
                ok = bool(res.get("verified", res.get("success", res.get("paid", False))))
                state = str(res.get("status", "")).lower()
                if ok or state in ("success", "paid", "completed", "verified", "credited"):
                    return "paid", "API verified"
                return "failed", str(res.get("message") or "API ne payment verify nahi ki")
    except Exception as e:
        return "unavailable", f"API se connect nahi hua: {e}"


async def wallet_qr_handler(request):
    user = get_current_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid request format"}, status=400)
    try:
        amount = round(float(data.get("amount", 0)), 2)
    except (TypeError, ValueError):
        amount = 0
    if amount < 1:
        return web.json_response({"error": "Amount kam se kam ₹1 hona chahiye"}, status=400)
    if amount > 100000:
        return web.json_response({"error": "Ek baar mein ₹100000 se zyada add nahi kar sakte"}, status=400)

    # UPI ID comes from the Master Admin config only
    cfg = load_payment_config()
    upi = str(cfg.get("upi_id") or "").strip()
    if not upi:
        return web.json_response({"error": "Master Admin ne abhi FamPay UPI ID set nahi ki hai. Thodi der baad try karein."}, status=400)
    payee = str(cfg.get("payee_name") or cfg.get("method_name") or "FamPay").strip() or "FamPay"

    from urllib.parse import quote
    ref = "FUND-" + time.strftime("%y%m%d") + "-" + os.urandom(3).hex().upper()
    note = "Wallet topup " + str(user.get("username") or "")
    qr_data = "upi://pay?pa=%s&pn=%s&am=%.2f&cu=INR&tn=%s" % (
        quote(upi, safe=""), quote(payee, safe=""), amount, quote(note, safe="")
    )

    qr_svg = ""
    try:
        import io
        import qrcode
        import qrcode.image.svg
        img = qrcode.make(qr_data, image_factory=qrcode.image.svg.SvgPathImage)
        buf = io.BytesIO()
        img.save(buf)
        qr_svg = buf.getvalue().decode("utf-8")
    except Exception:
        qr_svg = ""

    me = identity_key(user)
    wdata = load_wallet_data()
    pending = wdata["pending"]
    cutoff = time.time() - 6 * 3600
    for key in [k for k, v in pending.items() if float(v.get("ts", 0) or 0) < cutoff]:
        pending.pop(key, None)
    if len(pending) > 500:
        for key in list(pending)[:len(pending) - 500]:
            pending.pop(key, None)
    pending[ref] = {
        "owner": me,
        "amount": amount,
        "upi_id": upi,
        "ts": time.time(),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    save_wallet_data(wdata)

    return web.json_response({
        "success": True,
        "amount": amount,
        "upi_id": upi,
        "payee_name": payee,
        "ref": ref,
        "qr_data": qr_data,
        "qr_svg": qr_svg,
    })


async def wallet_verify_handler(request):
    user = get_current_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid request format"}, status=400)

    ref = str(data.get("ref", "")).strip()
    utr = re.sub(r"\s+", "", str(data.get("utr", "")).strip())[:40]
    if not ref:
        return web.json_response({"error": "Pehle amount daal kar QR generate karein"}, status=400)
    if len(utr) < 6:
        return web.json_response({"error": "Payment UTR / reference number sahi likhein"}, status=400)

    me = identity_key(user)
    wdata = load_wallet_data()
    pending = wdata["pending"].get(ref)
    if not pending:
        return web.json_response({"error": "Ye payment reference expire ho gaya. Naya QR generate karein."}, status=400)
    if pending.get("owner") != me:
        return web.json_response({"error": "Ye payment reference aapka nahi hai"}, status=403)
    for tx in wdata["transactions"]:
        if str(tx.get("utr", "")).strip().lower() == utr.lower():
            return web.json_response({"error": "Ye UTR pehle use ho chuka hai"}, status=409)

    amount = round(float(pending.get("amount", 0) or 0), 2)
    if amount < 1:
        return web.json_response({"error": "Payment amount invalid hai"}, status=400)

    # Verify through the admin's FamPay API when configured, else fall back to a
    # one-time UTR check so the wallet can still be topped up.
    cfg = load_payment_config()
    state, message = await attempt_api_verify(cfg, utr, amount)
    if state == "failed":
        return web.json_response({"error": message or "Payment verify nahi hui"}, status=400)
    verified_by = "api" if state == "paid" else "utr"

    tx = {
        "id": "TX-" + ref.replace("FUND-", "")[-8:] + "-" + utr[-4:],
        "ref": ref,
        "utr": utr,
        "amount": amount,
        "owner": me,
        "username": user.get("username") or "unknown",
        "status": "credited",
        "verified_by": verified_by,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    balance = round(wallet_balance(wdata, me) + amount, 2)
    wdata["wallets"][me] = balance
    wdata["transactions"].insert(0, tx)
    wdata["transactions"] = wdata["transactions"][:1000]
    wdata["pending"].pop(ref, None)
    save_wallet_data(wdata)

    return web.json_response({
        "success": True,
        "credited": amount,
        "balance": balance,
        "order": tx,
        "verified_by": verified_by,
    })


# --- Authentication & RBAC Configuration ---

def _clean_env(name):
    v = os.environ.get(name, "") or ""
    v = v.strip().replace("\r", "").replace("\n", "")
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        v = v[1:-1].strip()
    return v

def _safe_eq(a, b):
    return hmac.compare_digest(str(a).encode("utf-8"), str(b).encode("utf-8"))

ADMIN_USER = _clean_env("ADMIN_USER")
ADMIN_PASSWORD = _clean_env("ADMIN_PASSWORD")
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
            if ADMIN_USER and ADMIN_PASSWORD and _safe_eq(u, ADMIN_USER) and _safe_eq(p, ADMIN_PASSWORD):
                return {"username": u, "role": "admin", "is_admin": True}
            for usr in load_panel_users():
                if _safe_eq(usr.get("username", ""), u) and _safe_eq(usr.get("password", ""), p):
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
async def json_guard_middleware(request, handler):
    """Guarantee every /api/ call answers with JSON + a real HTTP status.

    No API route may hang, return an empty body, or leak an HTML error page,
    which is what leaves frontend lists stuck on "Loading...".
    """
    is_api = request.path.startswith("/api/")
    if not is_api:
        return await handler(request)
    try:
        response = await handler(request)
    except web.HTTPException as ex:
        if ex.status >= 400:
            # Copy only safe headers: aiohttp sets Content-Type/Length itself, and
            # copying them would raise and turn a clean 4xx into a broken 500.
            skip = {"content-type", "content-length", "connection", "transfer-encoding", "keep-alive"}
            headers = {k: v for k, v in ex.headers.items() if k.lower() not in skip}
            return web.json_response({"error": ex.reason or "Request failed"}, status=ex.status, headers=headers)
        raise
    except Exception as ex:
        print(f"[ERR] {request.method} {request.path}: {ex}", flush=True)
        traceback.print_exc()
        return web.json_response({"error": "Internal server error", "detail": str(ex)[:200]}, status=500)
    if response is None:
        return web.json_response({"error": "Server returned an empty response"}, status=500)
    return response


@web.middleware
async def auth_middleware(request, handler):
    # Public endpoints
    if request.path in ("/login", "/api/login", "/register", "/api/register"):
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
        • <b>Users / Buyers:</b> Apna account <a href="/register" class="text-cyan-300 underline">yahan register</a> karein, ya admin dwara banaye gaye username aur password se login karein.
      </p>
    </div>

    <div class="text-center text-xs text-gray-400">
      Naya account chahiye?
      <a href="/register" class="text-cyan-400 hover:text-cyan-300 font-semibold underline">Register here</a>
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

REGISTER_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Register - Decoded Nikhil Panel</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&display=swap');
    body { font-family: 'Inter', sans-serif; }
  </style>
</head>
<body class="bg-gray-950 text-gray-100 min-h-screen flex items-center justify-center p-4">
  <div class="w-full max-w-md bg-gray-900/90 border border-gray-800 rounded-3xl p-6 sm:p-8 shadow-2xl backdrop-blur space-y-6">
    <div class="text-center space-y-1.5">
      <h1 class="text-2xl sm:text-3xl font-extrabold bg-gradient-to-r from-cyan-400 via-blue-400 to-indigo-400 bg-clip-text text-transparent tracking-wide">
        Decoded Nikhil
      </h1>
      <p class="text-xs text-gray-400">Naya account banayein — register hote hi auto-login ho jayega.</p>
    </div>

    <form id="registerForm" onsubmit="handleRegister(event)" class="space-y-4">
      <div class="space-y-1.5">
        <label class="text-xs font-medium text-gray-300">Username</label>
        <input type="text" id="regUsername" required minlength="3" maxlength="20" placeholder="jaise: rahul99" class="w-full bg-gray-950 border border-gray-700 rounded-xl px-4 py-2.5 text-sm text-gray-200 focus:outline-none focus:border-cyan-500 transition">
      </div>

      <div class="space-y-1.5">
        <label class="text-xs font-medium text-gray-300">Password</label>
        <input type="password" id="regPassword" required minlength="6" placeholder="Kam se kam 6 characters" class="w-full bg-gray-950 border border-gray-700 rounded-xl px-4 py-2.5 text-sm text-gray-200 focus:outline-none focus:border-cyan-500 transition">
      </div>

      <div class="space-y-1.5">
        <label class="text-xs font-medium text-gray-300">Confirm Password</label>
        <input type="password" id="regConfirm" required minlength="6" placeholder="Password dobara likhein" class="w-full bg-gray-950 border border-gray-700 rounded-xl px-4 py-2.5 text-sm text-gray-200 focus:outline-none focus:border-cyan-500 transition">
      </div>

      <div id="registerError" class="hidden text-xs text-red-400 bg-red-950/40 border border-red-800/50 p-2.5 rounded-xl text-center"></div>

      <button type="submit" id="registerBtn" class="w-full bg-gradient-to-r from-cyan-500 via-blue-600 to-indigo-600 hover:from-cyan-400 hover:to-indigo-500 text-white font-semibold py-2.5 rounded-xl shadow-lg shadow-blue-500/25 text-sm transition">
        🆕 Register &amp; Login
      </button>
    </form>

    <div class="pt-3 border-t border-gray-800/80 text-center text-xs text-gray-400">
      Pehle se account hai?
      <a href="/login" class="text-cyan-400 hover:text-cyan-300 font-semibold">Login here</a>
    </div>
  </div>

  <script>
    async function handleRegister(e) {
      e.preventDefault();
      const u = document.getElementById('regUsername').value.trim();
      const p = document.getElementById('regPassword').value;
      const c = document.getElementById('regConfirm').value;
      const errBox = document.getElementById('registerError');
      const btn = document.getElementById('registerBtn');

      errBox.classList.add('hidden');

      if (p !== c) {
        errBox.textContent = 'Password aur confirm password match nahi kar rahe.';
        errBox.classList.remove('hidden');
        return;
      }

      btn.disabled = true;
      btn.textContent = 'Creating account...';

      try {
        const res = await fetch('/api/register', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ username: u, password: p })
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          window.location.href = '/';
        } else {
          errBox.textContent = data.error || 'Registration failed';
          errBox.classList.remove('hidden');
        }
      } catch (err) {
        errBox.textContent = 'Network or server error';
        errBox.classList.remove('hidden');
      } finally {
        btn.disabled = false;
        btn.textContent = '🆕 Register & Login';
      }
    }
  </script>
</body>
</html>
"""

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,20}$")


async def register_page_handler(request):
    if is_request_authenticated(request):
        raise web.HTTPFound("/")
    return web.Response(text=REGISTER_HTML, content_type="text/html")


async def register_api_handler(request):
    if not is_auth_enabled():
        return web.json_response({"error": "Registration is disabled: admin login is not configured."}, status=400)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid request format"}, status=400)

    username = str(data.get("username", "")).strip()
    password = str(data.get("password", "")).strip()

    if not USERNAME_RE.match(username):
        return web.json_response({"error": "Username 3-20 characters: letters, numbers, _ . -"}, status=400)
    if len(password) < 6:
        return web.json_response({"error": "Password kam se kam 6 characters ka hona chahiye"}, status=400)
    if ADMIN_USER and username.lower() == ADMIN_USER.lower():
        return web.json_response({"error": "Ye username reserved hai, dusra chunein"}, status=400)

    users = load_panel_users()
    for u in users:
        if str(u.get("username", "")).lower() == username.lower():
            return web.json_response({"error": "Username '" + username + "' already registered hai"}, status=400)

    new_user = {
        "username": username,
        "password": password,
        "role": "user",
        "created_at": time.strftime("%Y-%m-%d %H:%M"),
        "source": "self-register",
    }
    users.append(new_user)
    save_panel_users(users)

    resp = web.json_response({"ok": True, "username": username, "role": "user"})
    token = create_session_token(username, "user")
    resp.set_cookie("panel_auth", token, max_age=86400 * 30, httponly=True, samesite="Lax")
    return resp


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
        
    admin_u = _clean_env("ADMIN_USER")
    admin_p = _clean_env("ADMIN_PASSWORD")
    
    # 1. Master Admin Authentication (Railway Environment Variables)
    # Username is case-insensitive (mobile keyboards auto-capitalize); password is exact.
    if admin_u and admin_p and _safe_eq(u.lower(), admin_u.lower()) and _safe_eq(p, admin_p):
        u = admin_u
        resp = web.json_response({"ok": True, "role": "admin", "username": u})
        token = create_session_token(u, "admin")
        resp.set_cookie("panel_auth", token, max_age=86400*30, httponly=True, samesite="Lax")
        return resp

    # 2. Created Panel Member Authentication
    users = load_panel_users()
    for user in users:
        if _safe_eq(str(user.get("username", "")).lower(), u.lower()) and _safe_eq(user.get("password", ""), p):
            u = user.get("username", u)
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
    app = web.Application(middlewares=[json_guard_middleware, auth_middleware])
    app.router.add_get("/", index_handler)
    app.router.add_get("/admin", lambda r: web.HTTPFound("/#adminUserManagementCard"))
    app.router.add_get("/users", lambda r: web.HTTPFound("/#adminUserManagementCard"))
    app.router.add_get("/login", login_page_handler)
    app.router.add_post("/api/login", login_api_handler)
    app.router.add_get("/register", register_page_handler)
    app.router.add_post("/api/register", register_api_handler)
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
    app.router.add_post("/api/run/matches", run_matches_handler)
    app.router.add_post("/api/run/stop", run_stop_handler)
    app.router.add_get("/api/payment/config", payment_config_handler)
    app.router.add_post("/api/payment/config", payment_config_handler)
    app.router.add_get("/api/wallet", wallet_handler)
    app.router.add_get("/api/wallet/all", wallet_all_handler)
    app.router.add_post("/api/wallet/qr", wallet_qr_handler)
    app.router.add_post("/api/wallet/verify", wallet_verify_handler)
    return app

if __name__ == "__main__":
    print(f"[AUTH] ADMIN_USER set: {bool(ADMIN_USER)} (len {len(ADMIN_USER)}), ADMIN_PASSWORD set: {bool(ADMIN_PASSWORD)} (len {len(ADMIN_PASSWORD)})", flush=True)
    port = int(os.environ.get("PORT", 8080))
    print(f"Starting Decoded Nikhil Web Panel on port {port}...")
    app = create_app()
    web.run_app(app, host="0.0.0.0", port=port)
