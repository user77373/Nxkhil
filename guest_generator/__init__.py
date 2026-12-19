# -*- coding: utf-8 -*-
"""
OB56 compatibility wrapper for guest_generator.

Loads the original guest_generator.py implementation and upgrades the
MajorLogin / GetLoginData / ChooseRegion / Newbie flow to OB56:
  - new OB56 AES key/iv
  - OB56 MajorLogin field contract (client_version_code 2019121489, etc.)
  - ChooseRegion with OB56 key so the account locks to the right region
"""

import importlib.util
import os
import hashlib
import random
import time
import uuid
from datetime import datetime, timezone

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

_HERE = os.path.dirname(os.path.abspath(__file__))
_BASE_PATH = os.path.join(os.path.dirname(_HERE), "guest_generator.py")

_spec = importlib.util.spec_from_file_location("_guest_generator_base", _BASE_PATH)
_base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_base)

globals().update({k: v for k, v in vars(_base).items() if not k.startswith("__")})

OB56_AES_KEY = b"4>!?DMF*4U+:T$.4"
OB56_AES_IV = b"tru1*eN!tIC.b}j~"
_base.Config.OB56_AES_KEY = OB56_AES_KEY
_base.Config.OB56_AES_IV = OB56_AES_IV

_OB56_LOGIN_PROFILE = {
    8:  "Android OS 10 / API-29 (QQ3A.200805.001/135998ea76)",
    9:  "Handheld",
    12: 1666,
    13: 750,
    14: "400",
    15: "ARM64 FP ASIMD AES | 2304 | 8",
    16: 5602,
    17: "Adreno (TM) 618",
    18: "OpenGL ES 3.2 V@415.0 (GIT@29668c6, I386ada412e, 1599643163) (Date:09/09/20)",
    24: "Handheld",
    25: "Xiaomi POCO X3",
    60: 107339,
    61: 98183,
    62: 2477,
    63: 673,
    64: 98311,
    65: 107339,
    66: 98311,
    67: 107339,
    74: "/data/app/com.dts.freefireth-cXks8_q21Wm61sLpm1Mwkw==/lib/arm64",
    77: "b8e0cd5e295eee42f5860d3c86e483dd|/data/app/com.dts.freefireth-cXks8_q21Wm61sLpm1Mwkw==/base.apk",
    90: "Mymensingh",
    91: "H",
    94: "KqsHTwUcsotzm7T5wpHoa7zprR/0nb96MPMDflVhet3xaqMVtM9nR8cyff0bn0DL/AqN+M57YFwW+60+kUocBgoAwICMqslgRX9NHghmHqoVcF9O",
    96: '{"cur_rate":[50,30,60,90,120],"support_etc2":false}',
    104: 25589,
    105: 1,
    106: "https://dl-bs.ggpolarbear.com/live/ABHotUpdates/|https://core-bs.ggpolarbear.com/live/ABHotUpdates/|a4332cb1c1a84e51dd77441e4856ed5a",
}
_FIELD_102_BYTES = _base.create_proto({8: 3602980918476556118})


def build_login_and_data_payloads(
    access_token,
    open_id,
    platform,
    game_version,
    lang_code="en",
    region="BD",
    client_ip=None,
    device_id=None,
    device_profile=None,
    jwt_token=None,
):
    device_id = device_id or f"Google|{uuid.uuid4()}"
    plat_str = str(platform)
    plat_int = int(platform) if str(platform).isdigit() else 4
    now_str_val = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    reg_upper = (region or "BD").upper()
    if not client_ip or client_ip == "direct":
        if reg_upper == "IND":
            client_ip = random.choice(_base.INDIA_IPS)
        else:
            client_ip = random.choice(_base.REGIONAL_IPS.get(reg_upper, _base.REGIONAL_IPS["BD"]))

    major_login = dict(_OB56_LOGIN_PROFILE)
    major_login.update({
        3:   now_str_val,
        4:   "free fire",
        5:   1 if plat_str in ("1", "4") else plat_int,
        7:   str(game_version or "1.135.4"),
        11:  "WIFI",
        19:  device_id,
        20:  client_ip,
        21:  lang_code or "en",
        22:  str(open_id),
        23:  plat_str,
        26:  reg_upper,
        29:  str(access_token),
        30:  1,
        42:  "WIFI",
        57:  hashlib.md5(str(device_id).encode()).hexdigest(),
        73:  2,
        76:  1,
        78:  3,
        79:  2,
        81:  "64",
        83:  "2019121489",
        85:  3,
        86:  "OpenGLES2",
        87:  4095,
        88:  plat_int,
        92:  random.randint(5000, 9000),
        93:  "android",
        95:  111207,
        97:  1,
        98:  0,
        99:  plat_str,
        100: plat_str,
        102: _FIELD_102_BYTES,
        107: _base._VERCFG_SIGN_CACHE.get(reg_upper) or _base.DEFAULT_VERCFG_SIGN,
    })

    if isinstance(device_profile, dict):
        if device_profile.get("system_software"):
            major_login[8] = str(device_profile["system_software"])
        if device_profile.get("gpu_renderer"):
            major_login[17] = str(device_profile["gpu_renderer"])
        if device_profile.get("gpu_version"):
            major_login[18] = str(device_profile["gpu_version"])
        if device_profile.get("model"):
            major_login[25] = str(device_profile["model"])

    get_login_data = dict(major_login)
    get_login_data[29] = str(jwt_token) if jwt_token else str(access_token)
    get_login_data[99] = "0"
    get_login_data[103] = 1

    enc_ml = AES.new(OB56_AES_KEY, AES.MODE_CBC, OB56_AES_IV).encrypt(
        pad(_base.create_proto(major_login), AES.block_size)
    )
    enc_ld = AES.new(OB56_AES_KEY, AES.MODE_CBC, OB56_AES_IV).encrypt(
        pad(_base.create_proto(get_login_data), AES.block_size)
    )
    return enc_ml, enc_ld


def _send_newbie(self, account_id, choice=3, retries=2):
    plain = _base.create_proto({1: int(account_id), 2: 1, 3: int(choice)})
    encrypted = AES.new(OB56_AES_KEY, AES.MODE_CBC, OB56_AES_IV).encrypt(
        pad(plain, AES.block_size)
    )
    headers = {
        "Host": "loginbp.ppmainecoonghj.com",
        "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip",
        "X-GA-SV": str(int(time.time())),
        "Authorization": "Bearer",
        "X-GA": "v1 1",
        "ReleaseVersion": "OB56",
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1",
        "Content-Length": str(len(encrypted)),
    }
    for _ in range(retries):
        try:
            r = self.session.post(_base.Config.URL_NEWBIE_CHOICE, headers=headers, data=encrypted, timeout=30, verify=False)
            if r.status_code == 200:
                return True
            time.sleep(0.1)
        except Exception:
            time.sleep(0.1)
    return False


def _send_choose_region(self, jwt, region="BD", retries=2):
    region = str(region or "BD").upper()
    host = "loginbp.ppmainecoonghj.com"
    body = AES.new(OB56_AES_KEY, AES.MODE_CBC, OB56_AES_IV).encrypt(
        pad(_base.create_proto({1: region}), AES.block_size)
    )
    headers = {
        "Host": host,
        "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "Accept": "*/*",
        "Accept-Encoding": "gzip",
        "Authorization": f"Bearer {jwt}",
        "X-GA": "v1 1",
        "ReleaseVersion": "OB56",
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1",
        "Content-Length": str(len(body)),
        "Connection": "Keep-Alive",
    }
    for _ in range(retries):
        try:
            r = self.session.post(f"https://{host}/ChooseRegion", headers=headers, data=body, timeout=30, verify=False)
            if r.status_code == 200:
                return True
            time.sleep(0.1)
        except Exception:
            time.sleep(0.1)
    return False


_orig_major_login = _base.GarenaClient.major_login


_orig_get_login_data = _base.GarenaClient.get_login_data


def _major_login(self, payload, login_url, release_version, retries=3):
    res = _orig_major_login(self, payload, login_url, release_version, retries)
    if not res:
        print(f"[GG] major_login failed rel={release_version}", flush=True)
    return res


def _get_login_data(self, payload, jwt_token, server_url, release_version):
    res = _orig_get_login_data(self, payload, jwt_token, server_url, release_version)
    if not res:
        print(f"[GG] get_login_data failed url={server_url} rel={release_version}", flush=True)
    return res


def _register_guest(self, password, retries=3):
    import json as _json
    import hmac as _hmac
    import hashlib as _hashlib
    url = _base.Config.URL_GUEST_REGISTER
    payload = {"app_id": _base.Config.APP_ID, "client_type": 2, "password": password, "source": 2}
    body = _json.dumps(payload, separators=(",", ":"))
    sig = _hmac.new(_base.Config.API_SECRET_KEY.encode(), body.encode(), _hashlib.sha256).hexdigest()
    headers = {
        "User-Agent": "GarenaMSDK/4.0.30",
        "Accept": "application/json",
        "Content-Type": "application/json; charset=utf-8",
        "Connection": "Keep-Alive",
        "Accept-Encoding": "gzip",
        "Authorization": f"Signature {sig}",
    }
    for _ in range(retries):
        try:
            r = self.session.post(url, data=body, headers=headers, timeout=15, verify=False)
            if r.status_code != 200:
                print(f"[GG] register status={r.status_code} body={r.text[:120]}", flush=True)
                time.sleep(0.1)
                continue
            d = r.json()
            if d.get("code") != 0:
                print(f"[GG] register code={d.get('code')} body={r.text[:120]}", flush=True)
                time.sleep(0.1)
                continue
            uid = d.get("data", {}).get("uid")
            if uid:
                return str(uid)
        except Exception as e:
            print(f"[GG] register exc={e!r}", flush=True)
            time.sleep(0.1)
    return None


def _get_token(self, uid, password, retries=3):
    url = _base.Config.URL_TOKEN_GRANT
    payload = {
        "uid": str(uid),
        "password": password,
        "response_type": "token",
        "client_type": "2",
        "client_secret": _base.Config.CLIENT_SECRET,
        "client_id": str(_base.Config.APP_ID),
    }
    headers = {
        "User-Agent": "GarenaMSDK/4.0.30",
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "Connection": "Keep-Alive",
    }
    for _ in range(retries):
        try:
            r = self.session.post(url, data=payload, headers=headers, timeout=30, verify=False)
            if r.status_code != 200:
                print(f"[GG] token status={r.status_code} body={r.text[:120]}", flush=True)
                time.sleep(0.1)
                continue
            d = r.json()
            at = d.get("access_token")
            oi = d.get("open_id")
            if at and oi:
                return {"access_token": at, "open_id": oi, "platform": 4}
            print(f"[GG] token missing body={r.text[:120]}", flush=True)
        except Exception as e:
            print(f"[GG] token exc={e!r}", flush=True)
            time.sleep(0.1)
    return None


def _send_major_register(self, nickname, access_token, open_id, region="BD", retries=2):
    # OB56 MajorRegister: OB56 AES key/IV + ReleaseVersion OB56 + game version 1.135.4.
    reg_upper = str(region or "BD").upper()
    lang = _base.Config.REGION_LANG.get(reg_upper, "en")
    fields = {
        1: nickname,
        2: access_token,
        3: open_id,
        5: 102000007,
        6: 4,
        7: 1,
        13: 1,
        14: _base._xor_open_id(open_id),
        15: lang,
        16: 2,
        20: "1.135.4",
        21: 1,
        22: _base.FIELD_22,
    }
    encrypted = AES.new(OB56_AES_KEY, AES.MODE_CBC, OB56_AES_IV).encrypt(
        pad(_base.create_proto(fields), AES.block_size)
    )
    headers = {
        "Host": "loginbp.ppmainecoonghj.com",
        "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip",
        "X-GA-SV": str(int(time.time())),
        "Authorization": "Bearer",
        "X-GA": "v1 1",
        "ReleaseVersion": "OB56",
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1",
        "Content-Length": str(len(encrypted)),
    }
    for _ in range(retries):
        try:
            r = self.session.post(_base.Config.URL_MAJOR_REGISTER, headers=headers, data=encrypted, timeout=30, verify=False)
            if r.status_code == 200:
                proto = _base.decode_protobuf_dict(r.content)
                aid = proto.get("3") or proto.get(3)
                if isinstance(aid, dict) and aid.get("data"):
                    return int(aid["data"])
                print(f"[GG] MajorRegister no-aid body={r.text[:120]}", flush=True)
            else:
                print(f"[GG] MajorRegister status={r.status_code} body={r.text[:120]}", flush=True)
            time.sleep(0.1)
        except Exception as e:
            print(f"[GG] MajorRegister exc={e!r}", flush=True)
            time.sleep(0.1)
    return None


_base.build_login_and_data_payloads = build_login_and_data_payloads
_base.GarenaClient.send_newbie = _send_newbie
_base.GarenaClient.send_choose_region = _send_choose_region
_base.GarenaClient.register_guest = _register_guest
_base.GarenaClient.get_token = _get_token
_base.GarenaClient.send_major_register = _send_major_register
_base.GarenaClient.major_login = _major_login
_base.GarenaClient.get_login_data = _get_login_data

GarenaClient = _base.GarenaClient
AccountGenerator = _base.AccountGenerator
