# -*- coding: utf-8 -*-
"""
OB56 account generator + login payload builder.

Uses the OB56 implementation from gen.py (included in the fixban build) so
MajorLogin / ChooseRegion / GetLoginData carry the current OB56 integrity
fields. The previous OB56 shim in this package used stale constants (old
field 22, old engine hash, old client version code, old extra info) and
Garena flagged every newly created account with "Protection Bypass" within
seconds.

Public API (kept compatible with app.py and br_engine.py):
  - AccountGenerator.create_one(...)
  - AccountGenerator.generate_batch(...)
  - build_login_and_data_payloads(...)
"""

import os
import sys
import json
import time
import uuid
import random
import string
import hashlib
import threading
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Optional, List, Any, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import gen as _gen

CURRENT_DIR = _ROOT
DATA_DIR = (os.environ.get("DATA_DIR") or "").strip() or ("/data" if os.path.isdir("/data") and os.access("/data", os.W_OK) else CURRENT_DIR)
os.makedirs(DATA_DIR, exist_ok=True)
ACCOUNTS_FILE = os.path.join(DATA_DIR, "accounts.json")
DEVICES_FILE = os.path.join(DATA_DIR, "devices.json")
_FILE_LOCK = threading.Lock()

REGION_IPS = {
    "BD": ["103.145.210.140", "103.191.178.178", "103.191.179.228", "103.205.180.12", "103.108.144.50"],
    "IND": ["27.59.76.116", "27.59.76.15", "27.59.76.100", "27.59.76.200"],
    "ME": ["178.130.120.15", "82.167.12.33", "212.100.220.14"],
    "SG": ["103.252.112.5", "118.189.15.22", "165.225.112.44"],
    "ID": ["103.10.66.12", "180.252.88.19", "114.124.200.55"],
    "PK": ["110.37.224.15", "182.185.120.25"],
    "NA": ["104.28.12.55", "172.58.24.101", "73.15.220.40"],
    "US": ["104.28.12.55", "172.58.24.101", "73.15.220.40"],
}

DEVICE_POOL = [
    ("Xiaomi", "Redmi 1912375Y", "Mali-G52", "Android OS 10 / API-29 (QP1A.190711.020/V12.0.26.0.QCDINXM)", 720, 1600, "400", 4422, "ARMv7 VFPv3 NEON | 2179 | 6"),
    ("Xiaomi", "Redmi Note 8", "Adreno (TM) 610", "Android OS 10 / API-29 (QP1A.190711.020/QP1A.190711.020)", 720, 1600, "420", 5479, "ARM64 FP ASIMD AES | 2600 | 8"),
    ("Samsung", "SM-A205F", "Mali-G52 MP2", "Android OS 10 / API-29 (QP1A.190711.020)", 720, 1600, "360", 3900, "ARMv7 VFPv3 NEON | 2179 | 6"),
    ("Vivo", "V2027", "Mali-G57 MC2", "Android OS 11 / API-30 (RP1A.200720.011)", 720, 1600, "440", 4800, "ARM64 FP ASIMD AES | 2600 | 8"),
    ("OPPO", "CPH2145", "Adreno (TM) 610", "Android OS 10 / API-29 (QP1A.190711.020)", 1080, 2400, "480", 6000, "ARM64 FP ASIMD AES | 2800 | 8"),
    ("Realme", "RMX2026", "Mali-G57 MC2", "Android OS 11 / API-30 (RP1A.200720.011)", 720, 1600, "400", 4500, "ARM64 FP ASIMD AES | 2500 | 8"),
    ("Xiaomi", "M2007J17G", "Adreno (TM) 618", "Android OS 10 / API-29 (QKQ1.190828.002)", 720, 1600, "440", 5479, "ARM64 FP ASIMD AES | 2600 | 8"),
]


# Free Fire India (FFI) is a separate app (com.garena.game.ffi). The global
# Free Fire client gets BR_FFI_BLOCKED_IND_REGION_LOGIN for IND accounts.
# These are the FFI OB56 profile values; with them IND logins work again.
FFI_PROFILE = {
    "app_dir": "/data/app/~~OlJmIW-Yzl-44x2WnJP4Nw==/com.garena.game.ffi-_eDk_pQQMiFk1YUeqwJBvQ==",
    "pkg_name": "com.garena.game.ffi",
    "model": "samsung SM-A155F",
    "os_version": "Android OS 14 / API-34 (UP1A.231005.007/E156BXXS6AYD4)",
    "cpu_details": "ARM64 FP ASIMD AES | 2200 | 8",
    "screen_w": 2340,
    "screen_h": 1080,
    "dpi": "295",
    "mem_field_16": 5586,
    "gpu_renderer": "Mali-G57 MC2",
    "gpu_version": "OpenGL ES 3.2 v1.r38p1",
    "carrier": "airtel",
    "net_type": "CarrierDataNetwork",
    "client_version_code": "2019121489",
    "memory_sig_94": "KqsHT54jON6bxITmlrRyOrXWBqKqZ4BoqPzT/mhtriAfRt2dt7gC8pnAJfj11alcEUA5sD8BshSYQhxXT9RFmU6YzcI1FKK4MwxJcF4+kvelPD1H",
    "storage_95": 111207,
    "hotfix_106": "https://dl-tata.freefireind.in/live/ABHotUpdates/|https://core-tata.freefireind.in/live/ABHotUpdates/|dff941d41e6e3a9e76f05ed71fdc8d87",
    "hotfix_hash_107": "1.763c4ba554933976",
    "mem_60": 108009,
    "mem_61": 3859,
    "mem_62": 5023,
    "mem_64": 3987,
    "mem_65": 108009,
    "mem_66": 3987,
    "mem_67": 108009,
    "field_70": 4,
    "field_104": 11921,
    "lib_field_73": 3,
    "lib_field_76": 3,
    "cpu_arch_field_81": "64",
}


def _region_lang(region: str) -> str:
    return _gen.Config.REGION_LANG.get(str(region or "BD").upper(), "en")


def _is_ffi(region: str, dev: dict) -> bool:
    if isinstance(dev, dict) and dev.get("ffi"):
        return True
    return str(region or "").upper() == "IND"


def _default_server_url(region: str) -> str:
    reg = str(region or "BD").upper()
    if reg == "IND":
        return "https://clientbp.freefireind.in"
    if reg in ("BD", "ID", "TH", "VN", "TW", "ME", "SG"):
        return "https://clientbp.ppmainecoonghj.com"
    return "https://clientbp.ggpolarbear.com"


def _load_devices() -> dict:
    try:
        if os.path.exists(DEVICES_FILE):
            with open(DEVICES_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict):
                    return d
    except Exception:
        pass
    return {}


def _save_device_entry(*keys: str, dev: dict) -> None:
    with _FILE_LOCK:
        try:
            devs = _load_devices()
            for k in keys:
                if k:
                    devs[str(k)] = dict(dev)
            tmp = DEVICES_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(devs, f, indent=2)
            os.replace(tmp, DEVICES_FILE)
        except Exception:
            pass


def _lookup_device(*keys: str) -> dict:
    devs = _load_devices()
    for k in keys:
        if k and isinstance(devs.get(str(k)), dict):
            return dict(devs[str(k)])
    return {}


def _new_device(region: str) -> dict:
    reg = str(region or "BD").upper()
    pool = REGION_IPS.get(reg, REGION_IPS["BD"])
    if reg == "IND":
        p = FFI_PROFILE
        return {
            "ffi": True,
            "unique_device_id": f"Google|{uuid.uuid4()}",
            "client_ip": random.choice(pool),
            "brand": "samsung",
            "model": p["model"],
            "system_software": p["os_version"],
            "gpu_renderer": p["gpu_renderer"],
            "gpu_version": p["gpu_version"],
            "screen_width": p["screen_w"],
            "screen_height": p["screen_h"],
            "screen_dpi": p["dpi"],
            "memory": p["mem_field_16"],
            "processor_details": p["cpu_details"],
            "package_dir": p["app_dir"].split("/")[-1],
            "app_dir": p["app_dir"],
            "package_name": p["pkg_name"],
            "library_token": _gen._ff_md5(),
        }
    brand, model, gpu, os_ver, sw, sh, dpi, mem, proc = random.choice(DEVICE_POOL)
    return {
        "unique_device_id": f"Google|{uuid.uuid4()}",
        "client_ip": random.choice(pool),
        "brand": brand,
        "model": model,
        "system_software": os_ver,
        "gpu_renderer": gpu,
        "gpu_version": _gen.Config.FF_GPU_VERSION,
        "screen_width": sw,
        "screen_height": sh,
        "screen_dpi": dpi,
        "memory": mem,
        "processor_details": proc,
        "package_dir": _gen._ff_pkg_dir(),
        "library_token": _gen._ff_md5(),
    }


def _complete_device(dev: dict, region: str, client_ip=None, device_id=None, device_profile=None) -> dict:
    base = _new_device(region)
    out = dict(base)
    for src in (device_profile if isinstance(device_profile, dict) else {}, dev if isinstance(dev, dict) else {}):
        for k, v in src.items():
            if v not in (None, ""):
                out[k] = v
    if client_ip:
        out["client_ip"] = client_ip
    if device_id:
        out["unique_device_id"] = device_id
    if not out.get("package_dir"):
        out["package_dir"] = _gen._ff_pkg_dir()
    if not out.get("library_token"):
        out["library_token"] = _gen._ff_md5()
    if not out.get("gpu_version"):
        out["gpu_version"] = _gen.Config.FF_GPU_VERSION
    return out


def _build_ffi_login_fields(access_token, open_id, platform, region, dev: dict) -> dict:
    p = FFI_PROFILE
    C = _gen.Config
    reg = str(region or "IND").upper()
    lib_token = dev.get("library_token") or _gen._ff_md5()
    app_dir = dev.get("app_dir") or ("/data/app/" + p["app_dir"].split("/data/app/")[-1])
    return {
        3: str(int(time.time())), 4: "free fire", 5: 1, 7: C.FF_CLIENT_VERSION,
        8: dev.get("system_software") or p["os_version"], 9: "Handheld",
        10: p["carrier"], 11: p["net_type"],
        12: int(dev.get("screen_width") or p["screen_w"]),
        13: int(dev.get("screen_height") or p["screen_h"]),
        14: str(dev.get("screen_dpi") or p["dpi"]),
        15: dev.get("processor_details") or p["cpu_details"],
        16: int(dev.get("memory") or p["mem_field_16"]),
        17: dev.get("gpu_renderer") or p["gpu_renderer"],
        18: dev.get("gpu_version") or p["gpu_version"],
        19: dev.get("unique_device_id") or f"Google|{uuid.uuid4()}",
        20: dev.get("client_ip") or "27.59.76.116",
        21: _region_lang("IND"), 22: str(open_id), 23: str(platform),
        24: "Handheld", 25: dev.get("model") or p["model"],
        26: reg, 29: str(access_token), 30: 1, 41: p["carrier"], 42: p["net_type"],
        57: C.FF_ENGINE_HASH, 60: p["mem_60"], 61: p["mem_61"], 62: p["mem_62"],
        63: p["mem_62"], 64: p["mem_64"], 65: p["mem_65"], 66: p["mem_66"], 67: p["mem_67"],
        70: p["field_70"], 73: p["lib_field_73"], 74: app_dir + "/lib/arm64",
        75: lib_token, 76: p["lib_field_76"],
        77: f"{lib_token}|{app_dir}/base.apk", 78: 6, 79: 1, 81: p["cpu_arch_field_81"],
        83: p["client_version_code"], 85: 3, 86: "OpenGLES3", 87: 3071, 88: 4,
        92: 9329, 93: "3rd_party", 94: p["memory_sig_94"], 95: p["storage_95"],
        96: C.FF_EXTRA_JSON, 97: 1, 98: 0, 99: str(platform), 100: str(platform),
        102: C.FF_UNKNOWN_102, 104: p["field_104"], 105: 1,
        106: p["hotfix_106"], 107: p["hotfix_hash_107"],
    }


def _build_login_fields(access_token, open_id, platform, region, dev: dict) -> dict:
    """OB56 MajorLogin fields, same contract as gen.build_ff_login_fields()."""
    C = _gen.Config
    reg = str(region or "BD").upper()
    if _is_ffi(reg, dev):
        return _build_ffi_login_fields(access_token, open_id, platform, reg, dev)
    pkg_dir = dev.get("package_dir") or _gen._ff_pkg_dir()
    lib_token = dev.get("library_token") or _gen._ff_md5()
    return {
        3: str(int(time.time())), 4: "free fire", 5: 1, 7: C.FF_CLIENT_VERSION,
        8: dev.get("system_software", "Android OS 11 / API-30 (RP1A.200720.011)"),
        9: "Handheld", 10: C.FF_CARRIER, 11: "WIFI", 12: 1600, 13: 720,
        14: str(dev.get("screen_dpi", "400")),
        15: dev.get("processor_details", "ARMv7 VFPv3 NEON | 2179 | 6"),
        16: int(dev.get("memory", 4422) or 4422),
        17: dev.get("gpu_renderer", "Mali-G57 MC2"),
        18: dev.get("gpu_version") or C.FF_GPU_VERSION,
        19: dev.get("unique_device_id", "Google|0"),
        20: dev.get("client_ip", "128.166.125.13"),
        21: _region_lang(reg), 22: str(open_id), 23: str(platform),
        24: "Handheld", 25: dev.get("model", "V2027"),
        26: reg, 29: str(access_token), 30: 1, 41: C.FF_CARRIER, 42: "WIFI",
        57: C.FF_ENGINE_HASH, 60: 53041, 61: 7291, 62: 2176, 63: 2176, 64: 7395,
        65: 53041, 66: 7395, 67: 53041, 70: 4, 73: 2,
        74: f"/data/app/{pkg_dir}/lib/arm", 76: 1,
        77: f"{lib_token}|/data/app/{pkg_dir}/base.apk", 78: 6, 79: 1, 81: "32",
        83: C.FF_CLIENT_VERSION_CODE, 85: 3, 86: "OpenGLES2", 87: 3071, 88: 4,
        92: 9329, 93: "3rd_party", 94: C.FF_EXTRA_INFO, 95: 111207,
        96: C.FF_EXTRA_JSON, 97: 1, 98: 0, 99: str(platform), 100: str(platform),
        102: C.FF_UNKNOWN_102, 104: 47591, 105: 1,
        106: C.FF_HOT_UPDATE_URLS, 107: C.FF_HOT_UPDATE_SIGN,
    }


def build_login_and_data_payloads(
    access_token,
    open_id,
    platform,
    game_version=None,
    lang_code="en",
    region="BD",
    client_ip=None,
    device_id=None,
    device_profile=None,
    jwt_token=None,
):
    """Return (major_login_payload, get_login_data_payload).

    OB56 uses the same encrypted payload for both MajorLogin and GetLoginData
    (field 29 carries the Garena access token, not the JWT).
    """
    reg = str(region or "BD").upper()
    stored = _lookup_device(str(open_id or ""), device_id or "")
    dev = _complete_device(stored, reg, client_ip=client_ip, device_id=device_id, device_profile=device_profile)
    _gen._DEVICES_MEM[str(open_id)] = dev
    fields = _build_login_fields(access_token, open_id, platform, reg, dev)
    enc = _gen.aes_encrypt(_gen.ProtoBuilder.build(fields))
    return enc, enc


def _parse_any_proto(raw: bytes) -> dict:
    if not raw:
        return {}
    candidates = []
    if len(raw) > 64:
        candidates.append(raw[64:])
    candidates.append(raw)
    for buf in candidates:
        try:
            p = _gen.parse_proto(buf)
            if p:
                return p
        except Exception:
            continue
    return {}


def _major_login(client, access_token, open_id, platform, region, dev, retries: int = 2) -> Optional[dict]:
    C = _gen.Config
    reg = str(region or "BD").upper()
    enc = _gen.aes_encrypt(_gen.ProtoBuilder.build(_build_login_fields(access_token, open_id, platform, reg, dev)))
    h = {
        "Host": "loginbp.ppmainecoonghj.com",
        "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "Accept": "*/*", "Accept-Encoding": "deflate, gzip",
        "X-GA-SV": str(int(time.time())), "Authorization": "Bearer",
        "X-GA": "v1 1", "ReleaseVersion": "OB56",
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1",
    }
    for _ in range(max(1, retries)):
        try:
            r = client.session.post(C.MAJOR_LOGIN_URL, data=enc, headers=h, timeout=30, verify=False)
            if r.status_code != 200:
                time.sleep(0.1)
                continue
            if b"Protection Bypass" in r.content or b"account banned" in r.content.lower():
                return {"banned": True}
            p = _parse_any_proto(r.content)
            jwt = p.get(8)
            if isinstance(jwt, bytes):
                jwt = jwt.decode("utf-8", "ignore")
            if isinstance(jwt, str) and jwt.startswith("eyJ"):
                return p
        except Exception:
            time.sleep(0.1)
    return None


def _get_login_data(client, access_token, open_id, platform, region, dev, jwt, server_url) -> Optional[dict]:
    reg = str(region or "BD").upper()
    base = (server_url or _default_server_url(reg)).rstrip("/")
    host = base.replace("https://", "").replace("http://", "").split("/")[0]
    enc = _gen.aes_encrypt(_gen.ProtoBuilder.build(_build_login_fields(access_token, open_id, platform, reg, dev)))
    h = {
        "Host": host, "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "Accept": "*/*", "Accept-Encoding": "deflate, gzip",
        "X-GA-SV": str(int(time.time())), "Authorization": f"Bearer {jwt}",
        "X-GA": "v1 1", "ReleaseVersion": "OB56",
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1", "X-EP-Counter": "1",
    }
    try:
        r = client.session.post(f"{base}/GetLoginData", headers=h, data=enc, timeout=30, verify=False)
        if r.status_code != 200:
            return None
        p = _parse_any_proto(r.content)
        if p.get(14) and ":" in str(p.get(14)):
            return p
        # fallback: scan for a valid protobuf start
        raw = r.content
        for off in range(0, min(160, len(raw))):
            try:
                q = _gen.parse_proto(raw[off:])
                if q.get(14) and ":" in str(q.get(14)):
                    return q
            except Exception:
                continue
    except Exception:
        pass
    return None


def _as_int(v, default=0):
    try:
        return int(v)
    except Exception:
        return default


def _save_account_record(data: dict) -> None:
    try:
        with _FILE_LOCK:
            existing = []
            if os.path.exists(ACCOUNTS_FILE):
                try:
                    with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
                        content = json.load(f)
                        if isinstance(content, list):
                            existing = content
                except Exception:
                    existing = []
            for acc in existing:
                if str(acc.get("uid")) == str(data.get("uid")):
                    return
            existing.append(data)
            tmp = ACCOUNTS_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(existing, f, indent=2, ensure_ascii=False)
            os.replace(tmp, ACCOUNTS_FILE)
    except Exception:
        pass


def _password() -> str:
    return hashlib.sha256((str(uuid.uuid4()) + str(time.time())).encode()).hexdigest().upper()


class AccountGenerator:
    @classmethod
    def create_one(
        cls,
        region: str = "BD",
        prefix: str = "NIKHIL",
        session=None,
        custom_password: Optional[str] = None,
        output_filename: Optional[str] = None,
        active_mode: bool = True,
    ) -> Optional[Dict[str, Any]]:
        reg = str(region or "BD").upper()
        for _attempt in range(3):
            try:
                client = _gen.GarenaClient()
                password = custom_password or _password()
                uid = client.register_guest(password)
                if not uid:
                    continue
                uid = str(uid)
                at, oid = client.get_token(uid, password)
                if not at or not oid:
                    continue
                dev = _new_device(reg)
                _save_device_entry(uid, oid, dev=dev)
                _gen._DEVICES_MEM[str(oid)] = dev

                nick = _gen.build_custom_name(prefix)
                account_id = client.send_major_register(nick, at, oid, reg)
                if not account_id:
                    continue
                try:
                    client.send_newbie(int(account_id), 3)
                except Exception:
                    pass

                p = _major_login(client, at, oid, "4", reg, dev)
                if not p:
                    continue
                if p.get("banned"):
                    continue
                jwt = p.get(8)
                if isinstance(jwt, bytes):
                    jwt = jwt.decode("utf-8", "ignore")
                if not p.get(10):
                    try:
                        client.send_choose_region(jwt, reg)
                    except Exception:
                        pass
                    for _ in range(3):
                        time.sleep(0.35)
                        p2 = _major_login(client, at, oid, "4", reg, dev)
                        if p2 and not p2.get("banned") and p2.get(8) and p2.get(10):
                            p = p2
                            break
                        if p2 and p2.get("8"):
                            p = p2
                jwt = p.get(8)
                if isinstance(jwt, bytes):
                    jwt = jwt.decode("utf-8", "ignore")
                if not jwt:
                    continue
                surl = p.get(10)
                if isinstance(surl, bytes):
                    surl = surl.decode("utf-8", "ignore")
                if not surl:
                    surl = _default_server_url(reg)
                if isinstance(surl, str) and not surl.startswith("http"):
                    surl = "https://" + surl
                server_time = _as_int(p.get(21), 0) or int(time.time())
                ak = p.get(22)
                iv = p.get(23)
                if isinstance(ak, (bytes, bytearray)):
                    ak_hex = bytes(ak).hex()
                else:
                    ak_hex = str(ak or "")
                if isinstance(iv, (bytes, bytearray)):
                    iv_hex = bytes(iv).hex()
                else:
                    iv_hex = str(iv or "")
                if len(ak_hex) != 32 or len(iv_hex) != 32:
                    continue

                ld = _get_login_data(client, at, oid, "4", reg, dev, jwt, surl) if active_mode else None
                level = 2
                exp = 48
                func_addrs = ""
                info_addrs = ""
                if ld:
                    level = _as_int(ld.get(6), 2) or 2
                    exp = _as_int(ld.get(7), 48)
                    if ld.get(4):
                        nick = str(ld.get(4))
                    if ld.get(1):
                        account_id = _as_int(ld.get(1), account_id) or account_id
                    if ld.get(14):
                        func_addrs = str(ld.get(14))
                    if ld.get(32):
                        info_addrs = str(ld.get(32))
                if not func_addrs:
                    func_addrs = "" if reg == "IND" else "202.81.106.94:39699"
                if not info_addrs:
                    info_addrs = "" if reg == "IND" else "202.81.106.13:39801"

                record = {
                    "uid": uid,
                    "password": password,
                    "account_id": str(account_id or ""),
                    "name": nick,
                    "region": reg,
                    "date_created": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "jwt_token": jwt,
                    "server_url": surl,
                    "functional_addrs": func_addrs,
                    "informational_addrs": info_addrs,
                    "access_token": at,
                    "server_time": server_time,
                    "aes_ak": ak_hex,
                    "iv_i": iv_hex,
                    "activation": True,
                    "activated": True,
                    "status": "ACTIVE",
                    "password_source": "custom" if custom_password else "generated",
                    "level": level,
                    "exp": exp,
                    "client_version": _gen.Config.FF_CLIENT_VERSION,
                    "client_version_code": _gen.Config.FF_CLIENT_VERSION_CODE,
                }
                _save_account_record(record)
                return record
            except Exception:
                time.sleep(0.1)
        return None

    @classmethod
    def generate_batch(
        cls,
        count: int = 4,
        region: str = "BD",
        prefix: str = "NIKHIL",
        active_mode: bool = True,
        callback=None,
    ) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        cb_lock = threading.Lock()

        def _emit(msg: str):
            if callback:
                with cb_lock:
                    callback(msg)

        mode_label = "Active" if active_mode else "Non-Active"
        _emit(f"Initializing JXE {mode_label} Guest Generation ({count} accounts, Region: {region})...")

        def _worker(idx: int) -> Optional[Dict[str, Any]]:
            _emit(f"[Account {idx}/{count}] Generating guest credentials ({prefix}_)...")
            acc = cls.create_one(region=region, prefix=prefix, active_mode=active_mode)
            if acc:
                _emit(f"[OK] [Account {idx}/{count}] Created: {acc.get('name')} | UID: {acc.get('uid')} | Status: {acc.get('status')}")
                return acc
            _emit(f"[WARN] [Account {idx}/{count}] Generation failed, retrying...")
            retry_acc = cls.create_one(region=region, prefix=prefix, active_mode=active_mode)
            if retry_acc:
                _emit(f"[OK] [Account {idx}/{count}] Created: {retry_acc.get('name')} | UID: {retry_acc.get('uid')}")
                return retry_acc
            return None

        max_workers = min(max(1, count), 8)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [pool.submit(_worker, idx) for idx in range(1, count + 1)]
            for fut in as_completed(futures):
                try:
                    acc = fut.result()
                    if acc:
                        results.append(acc)
                except Exception:
                    pass

        _emit(f"Generated {len(results)}/{count} JXE accounts successfully.")
        return results
