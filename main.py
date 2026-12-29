# =========JXE====================
# BD (Bangladesh) Server Edition
# MajorLogin / GetLoginData : dynamic from version.ggwhitehawk.com
import sys
import asyncio
import httpx
import aiohttp
import ssl
import random
import json
import socket
import struct
import time
import os
import uuid
import itertools
import secrets
import traceback
import base64
import re
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple, Any

if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, 'reconfigure'):
            sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        if hasattr(sys.stderr, 'reconfigure'):
            sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

# ==================== ORIGINAL IMPORTS ====================
from google_play_scraper import app as play_scraper
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from protobuf_decoder.protobuf_decoder import Parser
from message_ids import MESSAGE_ID_TO_NAME
import JXETeam_pb2
import JXEFF_pb2
import matchmaking_protocol as mp
import config
import craftland_tracker as ct

# ==================== WEB DASHBOARD ====================
from dashboard_server import bot_state
from auth_layer import start_web_dashboard

# ==================== CONFIGURATION ====================
WEB_HOST = "0.0.0.0"
WEB_PORT = int(os.environ.get("PORT", "3334"))
ACCOUNTS_FILE = "accounts.json"
TOKEN_CACHE_FILE = "token_cache.json"
DEVICES_FILE = "devices.json"
TOKEN_CACHE_TTL = 7200

# Match control (Aligned with live OB56 BD client capture — sequential/parallel safe execution)
START_MATCH_INTERVAL_MIN = 0.5
START_MATCH_INTERVAL_MAX = 1.2
START_MATCH_INTERVAL = 0.5
ACK_TIMEOUT = 10.0
SEARCH_TIMEOUT = 25.0         # 25s Free Fire match dispatch timeout
KEEPALIVE_INTERVAL = 3.0      # ~3s TCP keepalive ping (aligned with JXE_GLORY_V5 & live BD OB56)
NEW_MATCH_DELAY = float(os.environ.get("NEW_MATCH_DELAY", "6.0"))  # Aligned with JXE_GLORY_V5 cooldown & live BD OB56
MAX_MATCH_DURATION = 90       # 90s safety timeout
MATCH_IDLE_TIMEOUT = 15.0     # 15s idle tolerance (matches have 3-5s normal quiet gaps)
FAST_IDLE_TIMEOUT = 1.5       # 1.5s post round-end settle
FAST_MATCH_EXIT = os.environ.get("FAST_MATCH_EXIT", "1").lower() in ("1", "true", "yes")
FAST_EXIT_HOLD_SEC = float(os.environ.get("FAST_EXIT_HOLD_SEC", "5.0"))
EXIT_CONFIRM_TIMEOUT = float(os.environ.get("EXIT_CONFIRM_TIMEOUT", "3.5"))
CRAFTLAND_LIKE_ENABLED = os.environ.get("CRAFTLAND_LIKE_ENABLED", "1").lower() in ("1", "true", "yes")
CRAFTLAND_LIKE_ENDPOINT = os.environ.get("CRAFTLAND_LIKE_ENDPOINT", "SendWorkshopLike").strip()
# 1 = Persistent single TCP connection sequential mode (matches real OB56 client & avoids 0x8D reconnect bans);
# set MAX_CONCURRENT_MATCHES=0 via env for legacy parallel mode
MAX_CONCURRENT_MATCHES = int(os.environ.get("MAX_CONCURRENT_MATCHES", "1"))
HUMAN_MODE = False
SHOW_EXP_LOGS = False         # Suppress EXP refresh clutter
DEBUG_LOGS = False            # Clean logging (set DEBUG=1 for verbose diagnostics)

# Concurrency Semaphore for active matchmaking search/queue phase (allows 150+ parallel matches)
_MATCHMAKING_SEMAPHORE = asyncio.Semaphore(150)

# Active UDP background tasks per account
_account_bg_tasks: Dict[str, List[asyncio.Task]] = {}

async def wait_bg_udp_tasks(account_id: str, timeout: Optional[float] = None):
    """Wait for all active background UDP match tasks for an account to finish, with clean registry pruning."""
    acc_key = str(account_id)
    tasks = _account_bg_tasks.get(acc_key, [])
    active = [t for t in tasks if not t.done()]
    if active:
        effective_timeout = timeout if timeout is not None else float(MAX_MATCH_DURATION)
        try:
            await asyncio.wait_for(asyncio.gather(*active, return_exceptions=True), timeout=effective_timeout)
        except (asyncio.TimeoutError, Exception):
            pass
    rem = [t for t in _account_bg_tasks.get(acc_key, []) if not t.done()]
    if rem:
        _account_bg_tasks[acc_key] = rem
    else:
        _account_bg_tasks.pop(acc_key, None)

# ==================== 🎯 BD REGION ====================
FORCE_REGION   = "BD"

# Static BD URLs kept for reference (server_url now comes from ver.php)
BD_LOGIN_URL   = "https://loginbp.ppmainecoonghj.com"
BD_CLIENT_URL  = "https://clientbp.ppmainecoonghj.com"

# Cache invalidation thresholds
MAX_CONSECUTIVE_PARSE_FAILURES = 5.0
NON_MATCH_RECONNECT_DELAY = 1.0

FALLBACK_UID = ""
FALLBACK_PASSWORD = ""

# ==================== LOGIN CONSTANTS ====================
HEX_KEY = "2ee44819e9b4598845141067b281621874d0d5d7af9d8f7e00c1e54715b7d1e3"
API_KEY = HEX_KEY.encode()
REGION_LANG = {
    "ME": "ar", "IND": "hi", "ID": "id", "VN": "vi", "TH": "th", "BD": "bn",
    "PK": "ur", "TW": "zh", "RU": "ru", "SAC": "es", "BR": "pt", "NA": "pt",
    "SG": "pt", "US": "pt"
}

# ==================== HUMAN-LIKE HELPERS ====================
async def human_delay(base=1.0, variance=0.5):
    delay = base + random.uniform(-variance, variance)
    return max(0.1, delay)


async def human_jitter():
    return random.uniform(0.05, 0.35)


# ==================== ULTRA SAFE PERSISTENT DEVICE RANDOMIZER ====================
_devices_cache: Dict[str, dict] = {}
_devices_loaded: bool = False
_BANNED_UIDS: set = set()
_OAUTH_GRANT_CACHE: Dict[str, Tuple[tuple, float]] = {}


def is_account_banned(uid: str) -> bool:
    return str(uid) in _BANNED_UIDS


_VERIFIED_DEVICE_PROFILES = [
    ("Samsung", "SM-E135F", "Mali-G52", "Android OS 14 / API-34 (UP1A.231005.007/E135FXXSEEZE2)", 1672, 750, "338", 3702, "ARMv7 VFPv3 NEON | 2002 | 8"),
]


def _save_devices_cache():
    content = json.dumps(_devices_cache, indent=4)
    for attempt in range(5):
        try:
            tmp = f"{DEVICES_FILE}.{os.getpid()}.{attempt}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(content)
            os.replace(tmp, DEVICES_FILE)
            break
        except PermissionError:
            time.sleep(0.04 * (attempt + 1))
        except Exception:
            break


def _needs_device_repair(dev: dict) -> bool:
    if not isinstance(dev, dict):
        return True
    try:
        sw = int(dev.get("screen_width", 0) or 0)
        sh = int(dev.get("screen_height", 0) or 0)
    except Exception:
        return True
    if sw != 1672 or sh != 750:
        return True
    if str(dev.get("model", "")).strip() != "SM-E135F":
        return True
    os_ver = str(dev.get("system_software", ""))
    cpu = str(dev.get("processor_details", ""))
    if "(" not in os_ver or "VMH" in cpu:
        return True
    return False


def get_device_for_account(account_identifier: str) -> dict:
    global _devices_cache, _devices_loaded
    acc_key = str(account_identifier)

    if not _devices_loaded:
        if os.path.exists(DEVICES_FILE):
            try:
                with open(DEVICES_FILE, "r", encoding="utf-8") as f:
                    _devices_cache = json.load(f) or {}
                _devices_loaded = True
            except Exception:
                _devices_cache = {}
        else:
            _devices_loaded = True

    if acc_key in _devices_cache:
        existing = _devices_cache[acc_key]
        if not _needs_device_repair(existing):
            return existing
        # Repair portrait/incomplete legacy device entries in place while preserving UID & IP
        brand, model, gpu, os_ver, sw, sh, dpi, mem, cpu = random.choice(_VERIFIED_DEVICE_PROFILES)
        existing["brand"] = brand
        existing["model"] = model
        existing["gpu_renderer"] = gpu
        existing["system_software"] = os_ver
        existing["screen_width"] = sw
        existing["screen_height"] = sh
        existing["screen_dpi"] = dpi
        existing["memory"] = mem
        existing["processor_details"] = cpu
        _devices_cache[acc_key] = existing
        _save_devices_cache()
        return existing

    brand, model, gpu, os_ver, sw, sh, dpi, mem, cpu = random.choice(_VERIFIED_DEVICE_PROFILES)

    _bd_ips = [
        "103.145.210.140",
        "103.191.178.178",
        "103.191.179.228",
        "103.205.180.12",
        "103.108.144.50",
    ]
    client_ip = random.choice(_bd_ips)

    new_device = {
        "unique_device_id": f"Google|{str(uuid.uuid4())}",
        "brand": brand,
        "model": model,
        "gpu_renderer": gpu,
        "system_software": os_ver,
        "screen_width": sw,
        "screen_height": sh,
        "screen_dpi": dpi,
        "memory": mem,
        "processor_details": cpu,
        "client_ip": client_ip,
        "android_id": secrets.token_hex(8),
        "gsf_id": secrets.token_hex(8),
        "build_fingerprint": f"{brand.lower()}/{model.lower()}/{model.lower()}:{os_ver.split(' / ')[0].replace(' ', '_')}/user/release-keys",
        "serial_number": secrets.token_hex(8),
        "hardware_id": secrets.token_hex(8),
    }

    _devices_cache[acc_key] = new_device
    _save_devices_cache()
    return new_device


# ==================== CLOUDFLARE DNS RESOLVER ====================
CLOUDFLARE_PRIMARY_DNS = "1.1.1.1"
CLOUDFLARE_SECONDARY_DNS = "1.0.0.1"
_DNS_CACHE: Dict[str, Tuple[str, float]] = {}
_DNS_CACHE_TTL = 300.0


async def resolve_host_cloudflare(hostname: str) -> str:
    if not hostname:
        return hostname

    parts = hostname.split('.')
    if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        return hostname

    now = time.time()
    if hostname in _DNS_CACHE:
        ip, exp = _DNS_CACHE[hostname]
        if now < exp:
            return ip

    def _query_cloudflare(server_ip: str) -> Optional[str]:
        s = None
        try:
            tx_id = random.randint(1000, 65535)
            header = struct.pack(">HHHHHH", tx_id, 0x0100, 1, 0, 0, 0)
            qname = b"".join(bytes([len(part)]) + part.encode('ascii') for part in hostname.split('.')) + b"\x00"
            query_pkt = header + qname + struct.pack(">HH", 1, 1)

            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(1.2)
            s.sendto(query_pkt, (server_ip, 53))
            resp, _ = s.recvfrom(1024)

            if len(resp) >= 12:
                ancount = struct.unpack(">H", resp[6:8])[0]
                if ancount > 0:
                    offset = 12 + len(qname) + 4
                    for _ in range(ancount):
                        if offset >= len(resp):
                            break
                        if (resp[offset] & 0xC0) == 0xC0:
                            offset += 2
                        else:
                            while offset < len(resp) and resp[offset] != 0:
                                offset += 1 + resp[offset]
                            offset += 1
                        if offset + 10 > len(resp):
                            break
                        rtype, rclass, ttl, rdlen = struct.unpack(">HHIH", resp[offset:offset+10])
                        offset += 10
                        if rtype == 1 and rdlen == 4 and offset + 4 <= len(resp):
                            return socket.inet_ntoa(resp[offset:offset+4])
                        offset += rdlen
        except Exception:
            pass
        finally:
            if s:
                try:
                    s.close()
                except Exception:
                    pass
        return None

    loop = asyncio.get_running_loop()
    ip = await loop.run_in_executor(None, _query_cloudflare, CLOUDFLARE_PRIMARY_DNS)
    if not ip:
        ip = await loop.run_in_executor(None, _query_cloudflare, CLOUDFLARE_SECONDARY_DNS)
    if not ip:
        try:
            ip_info = await loop.getaddrinfo(hostname, None, family=socket.AF_INET)
            if ip_info:
                ip = ip_info[0][4][0]
        except Exception:
            ip = hostname

    if ip:
        _DNS_CACHE[hostname] = (ip, now + _DNS_CACHE_TTL)
    return ip or hostname


def optimize_tcp_socket(sock: socket.socket):
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
    except Exception:
        pass


def optimize_udp_socket(sock: socket.socket):
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 131072)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 131072)
        if hasattr(socket, 'SIO_UDP_CONNRESET') and os.name == 'nt':
            try:
                sock.ioctl(socket.SIO_UDP_CONNRESET, False)
            except Exception:
                pass
    except Exception:
        pass


# ==================== NETWORK & CRYPTO ====================
client = httpx.AsyncClient(
    verify=False,
    timeout=15.0,
    limits=httpx.Limits(max_connections=500, max_keepalive_connections=200)
)

_LOGIN_SEMAPHORE = asyncio.Semaphore(150)

headers = {
    'User-Agent': 'UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)',
    'Connection': 'Keep-Alive',
    'Accept-Encoding': 'gzip',
    'Content-Type': 'application/x-www-form-urlencoded',
    'Expect': '100-continue',
    'X-Unity-Version': '2018.4.12f1',
    'X-GA-SV': '1789535859',
    'X-GA': 'v1 1',
    'ReleaseVersion': 'OB56'
}

AES_KEY = b"4>!?DMF*4U+:T$.4"
AES_IV = b"tru1*eN!tIC.b}j~"

OB_VERSION = "OB56"
OB56_CLIENT_VERSION = "1.135.3"
OB56_CLIENT_VERSION_CODE = "2019121489"
DEFAULT_LOGIN_URL = "https://loginbp.ppmainecoonghj.com/"
DEFAULT_CDN_URL = "https://dl-bs.ggpolarbear.com/live/ABHotUpdates/"
DEFAULT_AB_CDN_URL = "https://core-bs.ggpolarbear.com/live/ABHotUpdates/"
DEFAULT_VERCFG_SIGN = "1.d730388340c30660"
ENABLE_HTTP_PING = True
PING_INTERVAL = 20.0
PING_TIMEOUT = 8.0
PING_URL = "https://loginbp.ppmainecoonghj.com/Ping"

CRC7_TABLE = bytes([
    0, 9, 18, 27, 36, 45, 54, 63, 72, 65, 90, 83, 108, 101, 126, 119,
    25, 16, 11, 2, 61, 52, 47, 38, 81, 88, 67, 74, 117, 124, 103, 110,
    50, 59, 32, 41, 22, 31, 4, 13, 122, 115, 104, 97, 94, 87, 76, 69,
    43, 34, 57, 48, 15, 6, 29, 20, 99, 106, 113, 120, 71, 78, 85, 92,
    100, 109, 118, 127, 64, 73, 82, 91, 44, 37, 62, 55, 8, 1, 26, 19,
    125, 116, 111, 102, 89, 80, 75, 66, 53, 60, 39, 46, 17, 24, 3, 10,
    86, 95, 68, 77, 114, 123, 96, 105, 30, 23, 12, 5, 58, 51, 40, 33,
    79, 70, 93, 84, 107, 98, 121, 112, 7, 14, 21, 28, 35, 42, 49, 56,
    65, 72, 83, 90, 101, 108, 119, 126, 9, 0, 27, 18, 45, 36, 63, 54,
    88, 81, 74, 67, 124, 117, 110, 103, 16, 25, 2, 11, 52, 61, 38, 47,
    115, 122, 97, 104, 87, 94, 69, 76, 59, 50, 41, 32, 31, 22, 13, 4,
    106, 99, 120, 113, 78, 71, 92, 85, 34, 43, 48, 57, 6, 15, 20, 29,
    37, 44, 55, 62, 1, 8, 19, 26, 109, 100, 127, 118, 73, 64, 91, 82,
    60, 53, 46, 39, 24, 17, 10, 3, 116, 125, 102, 111, 80, 89, 66, 75,
    23, 30, 5, 12, 51, 58, 33, 40, 95, 86, 77, 68, 123, 114, 105, 96,
    14, 7, 28, 21, 42, 35, 56, 49, 70, 79, 84, 93, 98, 107, 112, 121,
])

_DELTA = 0x9E3779B9
_ROUNDS = 16
_FIELD_SIZES = {0: 1, 1: 2, 2: 2, 3: 1, 4: 2}
_FIELD_NAMES = {0: "sendOption", 1: "cmd", 2: "orderId", 3: "flags", 4: "length"}


# ==================== 🎨 CLEAN LOG SYSTEM ====================
class Colors:
    GREEN = '\033[92m'
    FAIL = '\033[91m'
    WARNING = '\033[93m'
    CYAN = '\033[96m'
    MAGENTA = '\033[95m'
    WHITE = '\033[97m'
    BOLD = '\033[1m'
    DIM = '\033[2m'
    BLUE = '\033[94m'
    YELLOW = '\033[93m'
    ENDC = '\033[0m'


def cprint(text, color=Colors.WHITE):
    try:
        print(f"{color}{text}{Colors.ENDC}")
    except Exception:
        try:
            safe = text.encode('ascii', errors='replace').decode('ascii')
            print(f"{color}{safe}{Colors.ENDC}")
        except Exception:
            print(text)


def log_info(text):
    ts = datetime.now().strftime("%H:%M:%S")
    msg = f"{Colors.DIM}[{ts}]{Colors.ENDC} {Colors.CYAN}[ INFO  ]{Colors.ENDC} {text}"
    print(msg)
    try:
        bot_state.log(text, "info")
    except Exception:
        pass


def log_ok(text):
    ts = datetime.now().strftime("%H:%M:%S")
    msg = f"{Colors.DIM}[{ts}]{Colors.ENDC} {Colors.GREEN}[   OK  ]{Colors.ENDC} {text}"
    print(msg)
    try:
        bot_state.log(text, "success")
    except Exception:
        pass


def log_warn(text):
    ts = datetime.now().strftime("%H:%M:%S")
    msg = f"{Colors.DIM}[{ts}]{Colors.ENDC} {Colors.WARNING}[  WARN ]{Colors.ENDC} {text}"
    print(msg)
    try:
        bot_state.log(text, "warning")
    except Exception:
        pass


def log_err(text):
    ts = datetime.now().strftime("%H:%M:%S")
    msg = f"{Colors.DIM}[{ts}]{Colors.ENDC} {Colors.FAIL}[  FAIL ]{Colors.ENDC} {text}"
    print(msg)
    try:
        bot_state.log(text, "error")
    except Exception:
        pass


def log_login(text):
    ts = datetime.now().strftime("%H:%M:%S")
    msg = f"{Colors.DIM}[{ts}]{Colors.ENDC} {Colors.MAGENTA}[ LOGIN ]{Colors.ENDC} {text}"
    print(msg)
    try:
        bot_state.log(text, "info")
    except Exception:
        pass


def log_match(text):
    ts = datetime.now().strftime("%H:%M:%S")
    msg = f"{Colors.DIM}[{ts}]{Colors.ENDC} {Colors.GREEN}[ MATCH ]{Colors.ENDC} {text}"
    print(msg)
    try:
        bot_state.log(text, "success")
    except Exception:
        pass


def log_exp(text):
    # Suppress EXP logs completely when SHOW_EXP_LOGS is False
    if not SHOW_EXP_LOGS:
        return
    msg = f"{Colors.GREEN}[  EXP  ]{Colors.ENDC} {text}"
    print(msg)
    try:
        bot_state.log(text, "success")
    except Exception:
        pass


def log_craftland_banner(valid_maps: list, invalid_maps: list):
    v_cnt = len(valid_maps)
    i_cnt = len(invalid_maps)
    log_ok(f"Maps Ready: {v_cnt} valid Craftland maps ({i_cnt} invalid skipped) | Turnaround {NEW_MATCH_DELAY}s")
    for m in invalid_maps:
        idx = m.get('index', 0)
        raw = m.get('raw_code', '')
        reason = m.get('reason', 'Bad format')
        log_warn(f"Dropped Map #{idx:02d}: {raw[:24]} -> {reason}")


def log_net(text):
    msg = f"{Colors.BLUE}[  NET  ]{Colors.ENDC} {text}"
    print(msg)
    try:
        bot_state.log(text, "info")
    except Exception:
        pass


def log_search(text):
    if DEBUG_LOGS or os.environ.get("DEBUG") == "1":
        msg = f"{Colors.CYAN}[SEARCH ]{Colors.ENDC} {text}"
        print(msg)
    try:
        bot_state.log(text, "info")
    except Exception:
        pass


def log_afk(text):
    msg = f"{Colors.CYAN}[  AFK  ]{Colors.ENDC} {text}"
    print(msg)
    try:
        bot_state.log(text, "info")
    except Exception:
        pass


def log_cache(text):
    if DEBUG_LOGS or os.environ.get("DEBUG") == "1":
        ts = datetime.now().strftime("%H:%M:%S")
        msg = f"{Colors.DIM}[{ts}]{Colors.ENDC} {Colors.MAGENTA}[ CACHE ]{Colors.ENDC} {text}"
        print(msg)
    try:
        bot_state.log(text, "info")
    except Exception:
        pass


def log_separator(title=""):
    if title:
        print(f"\n{Colors.CYAN}── {Colors.BOLD}{title}{Colors.ENDC}{Colors.CYAN} ──{Colors.ENDC}")


def log_banner():
    print("")
    print(f"{Colors.CYAN}+{'=' * 54}+{Colors.ENDC}")
    print(f"{Colors.CYAN}|{Colors.ENDC}{Colors.BOLD}{Colors.MAGENTA}{'JXE CRAFTLAND BOT (OB56 BD)'.center(54)}{Colors.ENDC}{Colors.CYAN}|{Colors.ENDC}")
    print(f"{Colors.CYAN}|{Colors.ENDC}{Colors.WHITE}{f'Mode {mp.CRAFTLAND_MODE_ID}/{mp.CRAFTLAND_QUEUE_ID} · Dashboard http://localhost:{WEB_PORT}'.center(54)}{Colors.ENDC}{Colors.CYAN}|{Colors.ENDC}")
    print(f"{Colors.CYAN}+{'=' * 54}+{Colors.ENDC}")


def log_match_banner(match_idx, uid, server):
    log_match(f"UID {uid} | Match #{match_idx} -> {server}")


print_colored = cprint
print_success = log_ok
print_error = log_err
print_warning = log_warn
print_info = log_info


def get_proto_field(d, key, default=None):
    if not d or not isinstance(d, dict):
        return default
    if key in d:
        val = d[key].get('data')
        return val if val is not None else default
    if str(key) in d:
        val = d[str(key)].get('data')
        return val if val is not None else default
    return default


# ==================== PER-ACCOUNT MATCH COUNTER & WORKER GUARD ====================
_match_counters: Dict[str, int] = {}
_match_counter_lock = asyncio.Lock()
_active_account_workers: Dict[str, str] = {}


def log_diag(tag: str, text: str):
    verbose_mode = DEBUG_LOGS or os.environ.get("DEBUG") == "1"
    if tag != "ERROR" and not verbose_mode:
        return
    ts_str = datetime.now().strftime("%H:%M:%S")
    msg = f"[{ts_str}] [{tag}] {text}"
    print(msg, flush=True)
    try:
        bot_state.log(f"[{tag}] {text}", "error" if tag == "ERROR" else "info")
    except Exception:
        pass


async def _inc_match(uid: str) -> int:
    async with _match_counter_lock:
        _match_counters[uid] = _match_counters.get(uid, 0) + 1
        return _match_counters[uid]


async def _dec_match(uid: str) -> int:
    async with _match_counter_lock:
        if uid in _match_counters and _match_counters[uid] > 0:
            _match_counters[uid] -= 1
        return _match_counters.get(uid, 0)


async def _get_match_count(uid: str) -> int:
    async with _match_counter_lock:
        return _match_counters.get(uid, 0)


async def _get_total_match_count() -> int:
    async with _match_counter_lock:
        return sum(_match_counters.values())


# ==================== TOKEN CACHE ====================
_token_cache_memo: Dict[str, Any] = {}
_token_cache_memo_time: float = 0.0
_TOKEN_CACHE_MEMO_TTL = 5.0


def _json_serializer(obj):
    if isinstance(obj, (bytes, bytearray)):
        return {"__bytes_hex__": bytes(obj).hex()}
    raise TypeError(f"Type {type(obj)} not serializable")


def _json_deserializer(obj):
    if isinstance(obj, dict):
        if "__bytes_hex__" in obj and len(obj) == 1:
            try:
                return bytes.fromhex(obj["__bytes_hex__"])
            except Exception:
                return b""
        return {k: _json_deserializer(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_deserializer(x) for x in obj]
    return obj


def _load_token_cache() -> Dict[str, Any]:
    global _token_cache_memo, _token_cache_memo_time
    now = time.time()
    if _token_cache_memo and (now - _token_cache_memo_time) < _TOKEN_CACHE_MEMO_TTL:
        return _token_cache_memo

    if not os.path.exists(TOKEN_CACHE_FILE):
        return {}
    try:
        with open(TOKEN_CACHE_FILE, "r", encoding="utf-8") as f:
            content = f.read().strip()
        if not content:
            return {}
        data = json.loads(content)
        if not isinstance(data, dict):
            raise ValueError("Cache root must be dict")
        parsed = _json_deserializer(data)
        _token_cache_memo = parsed
        _token_cache_memo_time = now
        return parsed
    except Exception as e:
        log_err(f"Token cache corrupt - deleting: {e}")
        try:
            os.remove(TOKEN_CACHE_FILE)
        except Exception:
            pass
        return {}


def _save_token_cache(cache: Dict[str, Any]):
    global _token_cache_memo, _token_cache_memo_time
    content = json.dumps(cache, indent=2, default=_json_serializer)
    for attempt in range(6):
        try:
            tmp_file = f"{TOKEN_CACHE_FILE}.{os.getpid()}.{attempt}.tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                f.write(content)
            os.replace(tmp_file, TOKEN_CACHE_FILE)
            _token_cache_memo = cache
            _token_cache_memo_time = time.time()
            return
        except PermissionError:
            time.sleep(0.04 * (attempt + 1))
        except Exception as e:
            if attempt == 5:
                log_err(f"Token cache save error: {e}")


def cache_get(uid: str) -> Optional[Dict]:
    cache = _load_token_cache()
    entry = cache.get(str(uid))
    if not entry:
        return None
    if time.time() - entry.get("cached_at", 0) > TOKEN_CACHE_TTL:
        log_cache(f"UID {uid} expired - re-login needed")
        cache_invalidate(uid)
        return None
    if str(entry.get("account_id", "")).isdigit():
        entry["account_id"] = int(entry["account_id"])
    if not isinstance(entry.get("login_payload_data"), (bytes, bytearray)):
        log_warn(f"UID {uid} missing payload - invalidating")
        cache_invalidate(uid)
        return None
    return entry


def cache_set(uid: str, account_data: Dict):
    cache = _load_token_cache()
    entry = dict(account_data)
    entry["cached_at"] = time.time()
    cache[str(uid)] = entry
    _save_token_cache(cache)
    log_cache(f"Saved credentials for UID {uid}")


def cache_invalidate(uid: str):
    cache = _load_token_cache()
    if str(uid) in cache:
        del cache[str(uid)]
        _save_token_cache(cache)
        log_warn(f"Invalidated: {uid}")


# ==================== ENCRYPTION & PROTOBUF HELPERS ====================
async def aes_encrypt(payload, key, iv):
    cipher = AES.new(key, AES.MODE_CBC, iv)
    return cipher.encrypt(pad(payload, AES.block_size))


# ─────────── Version / language helpers ───────────
_APP_VERSION_CACHE: Dict[str, Tuple[str, float]] = {}

def get_app_version() -> str:
    now = time.time()
    cached = _APP_VERSION_CACHE.get("app_version")
    if cached and (now - cached[1]) < 3600:
        return cached[0]
    try:
        ver = play_scraper('com.dts.freefireth').get('version') or mp.DEFAULT_CLIENT_VERSION
    except Exception:
        ver = mp.DEFAULT_CLIENT_VERSION
    _APP_VERSION_CACHE["app_version"] = (ver, now)
    return ver


# ─────────── Raw protobuf decoder (std) ───────────
def decode_varint(data, offset):
    result = 0
    shift = 0
    while offset < len(data):
        byte = data[offset]
        result |= (byte & 0x7F) << shift
        offset += 1
        if not (byte & 0x80):
            return result, offset
        shift += 7
    return None, offset


def decode_protobuf_2(data):
    result = {}
    offset = 0
    data_len = len(data)
    while offset < data_len:
        header, offset = decode_varint(data, offset)
        if header is None:
            break
        fn = header >> 3
        wt = header & 0x7
        if wt == 0:
            v, offset = decode_varint(data, offset)
            if v is not None:
                result[fn] = v
        elif wt == 2:
            length, offset = decode_varint(data, offset)
            if length is None:
                break
            value = data[offset:offset + length]
            offset += length
            try:
                s = value.decode('utf-8')
                result[fn] = s if s else value.hex()
            except UnicodeDecodeError:
                nested = decode_protobuf_2(value)
                result[fn] = nested if nested else value.hex()
        elif wt == 1:
            offset += 8
        elif wt == 5:
            offset += 4
        else:
            break
    return result


def extract_raw_fields(data):
    result = {}
    offset = 0
    data_len = len(data)
    while offset < data_len:
        header, offset = decode_varint(data, offset)
        if header is None:
            break
        fn = header >> 3
        wt = header & 0x7
        if wt == 0:
            v, offset = decode_varint(data, offset)
            if v is not None:
                result[fn] = v
        elif wt == 2:
            length, offset = decode_varint(data, offset)
            if length is None:
                break
            if offset + length > data_len:
                break
            result[fn] = bytes(data[offset:offset + length])
            offset += length
        elif wt == 1:
            offset += 8
        elif wt == 5:
            offset += 4
        else:
            break
    return result


def _parse_results_sync(results):
    out = {}
    for r in results:
        fd = {"wire_type": r.wire_type}
        if r.wire_type == "varint":
            fd["data"] = r.data
        elif r.wire_type in ("string", "bytes"):
            fd["data"] = r.data
        elif r.wire_type == "length_delimited":
            if hasattr(r.data, "results"):
                fd["data"] = _parse_results_sync(r.data.results)
            elif isinstance(r.data, list):
                fd["data"] = _parse_results_sync(r.data)
            else:
                fd["data"] = str(r.data)
        out[str(r.field)] = fd
    return out


def decode_protobuf_dict(data):
    try:
        return _parse_results_sync(Parser().parse(data))
    except Exception:
        return {}


# ============================================================
# ✅ FIXED: async protobuf decoder for match packets
# IMPORTANT: Parser().parse() expects a HEX STRING, not bytes!
# ============================================================
async def parse_results(parsed_results):
    """Recursively convert protobuf_decoder results into JSON-friendly dict."""
    result_dict = {}
    for result in parsed_results:
        field_data = {"wire_type": result.wire_type}
        if result.wire_type == "varint":
            field_data["data"] = result.data
        elif result.wire_type == "string":
            field_data["data"] = result.data
        elif result.wire_type == "bytes":
            field_data["data"] = result.data
        elif result.wire_type == "length_delimited":
            try:
                field_data["data"] = await parse_results(result.data.results)
            except AttributeError:
                field_data["data"] = (
                    result.data if isinstance(result.data, (str, bytes))
                    else str(result.data)
                )
        result_dict[result.field] = field_data
    return result_dict


async def decode_protobuf(data):
    """
    Parse a hex-string protobuf payload into a JSON string.
    `data` MUST be a hex string (e.g. from `hex_data[10:]`),
    NOT bytes — Parser().parse() expects hex input.
    """
    try:
        if isinstance(data, (bytes, bytearray)):
            data = bytes(data).hex()
        parsed_results = Parser().parse(data)
        parsed_results_dict = await parse_results(parsed_results)
        return json.dumps(parsed_results_dict, default=str)
    except Exception as e:
        log_err(f"decode_protobuf error: {e}")
        return "{}"


async def decode_protobuf_async(data):
    try:
        return json.dumps(_parse_results_sync(Parser().parse(data)))
    except Exception:
        return "{}"


# ─────────── Standard protobuf encoder (dict → bytes) ───────────
def _pb_varint(fn, val):
    return encode_varint((fn << 3) | 0) + encode_varint(val)


def _pb_length(fn, val):
    enc = val.encode('utf-8') if isinstance(val, str) else val
    return encode_varint((fn << 3) | 2) + encode_varint(len(enc)) + enc


def create_proto(fields):
    packet = bytearray()
    for raw_k in sorted(fields.keys(), key=lambda x: int(x)):
        value = fields[raw_k]
        field = int(raw_k)
        if isinstance(value, dict):
            packet.extend(_pb_length(field, bytes(create_proto(value))))
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    packet.extend(_pb_length(field, bytes(create_proto(item))))
                elif isinstance(item, str):
                    packet.extend(_pb_length(field, item))
                elif isinstance(item, (bytes, bytearray)):
                    packet.extend(_pb_length(field, bytes(item)))
                elif isinstance(item, bool):
                    packet.extend(_pb_varint(field, 1 if item else 0))
                elif isinstance(item, int):
                    packet.extend(_pb_varint(field, item))
        elif isinstance(value, bool):
            packet.extend(_pb_varint(field, 1 if value else 0))
        elif isinstance(value, int):
            packet.extend(_pb_varint(field, value))
        elif isinstance(value, str):
            packet.extend(_pb_length(field, value))
        elif isinstance(value, (bytes, bytearray)):
            packet.extend(_pb_length(field, bytes(value)))
    return bytes(packet)


def encrypt_aes(hex_data):
    return AES.new(AES_KEY, AES.MODE_CBC, AES_IV).encrypt(
        pad(bytes.fromhex(hex_data), AES.block_size)
    ).hex()


def clean_proto_str(v: Any) -> str:
    """Clean stringified bytes (b'...'), raw bytes, dict data wrappers, or strings."""
    if v is None:
        return ""
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "ignore")
    if isinstance(v, dict):
        if "data" in v:
            return clean_proto_str(v["data"])
        return ""
    s = str(v).strip()
    m = re.match(r"^b['\"](.*)['\"]$", s, flags=re.DOTALL)
    if m:
        try:
            b = m.group(1).encode("latin1").decode("unicode-escape").encode("latin1")
            return b.decode("utf-8", "ignore")
        except Exception:
            return m.group(1)
    return s


def _extract_key_iv(res_json):
    if not isinstance(res_json, dict):
        return None, None
    raw_hex = res_json.get("__RAW_HEX__") or res_json.get("enc_hex")
    if raw_hex:
        try:
            raw = bytes.fromhex(raw_hex)
            off = int(res_json.get("__OFFSET__", 13))
            if off < len(raw):
                rf = extract_raw_fields(raw[off:])
                for kf, vf in [(22, 23), (24, 25), (6, 7)]:
                    k = rf.get(kf)
                    v = rf.get(vf)
                    if isinstance(k, (bytes, bytearray)) and len(k) == 16 and \
                       isinstance(v, (bytes, bytearray)) and len(v) == 16:
                        return bytes(k), bytes(v)
        except Exception:
            pass

    proto = res_json.get("proto", res_json)
    if not isinstance(proto, dict):
        proto = res_json

    def _to_bytes16(data):
        if data is None:
            return None
        if isinstance(data, (bytes, bytearray)) and len(data) == 16:
            return bytes(data)
        if isinstance(data, str):
            if len(data) == 32:
                try:
                    c = bytes.fromhex(data)
                    if len(c) == 16:
                        return c
                except Exception:
                    pass
            m = re.match(r"^b['\"](.*)['\"]$", data, flags=re.DOTALL)
            if m:
                try:
                    c = m.group(1).encode("latin1").decode("unicode-escape").encode("latin1")
                    if len(c) == 16:
                        return c
                except Exception:
                    pass
        return None

    found = {}
    for k, v in proto.items():
        if str(k).startswith("__"):
            continue
        data = v
        if isinstance(v, dict) and "data" in v:
            data = v.get("data")
        raw = _to_bytes16(data)
        if raw:
            try:
                found[int(k)] = raw
            except Exception:
                pass

    for kf, vf in [(22, 23), (24, 25), (6, 7)]:
        if kf in found and vf in found:
            return found[kf], found[vf]
    if len(found) >= 2:
        sk = sorted(found.keys())
        return found[sk[0]], found[sk[1]]

    return None, None


def parse_login_result_data(res_json: Dict, getlogin_json: Dict, fallback_region: str = "BD", fallback_client_ver: str = mp.DEFAULT_CLIENT_VERSION) -> Dict:
    """Parse MajorLogin + GetLoginData responses supporting both legacy format and OB56 / OB55 format."""
    proto_res = res_json.get("proto", res_json) if isinstance(res_json, dict) else {}

    def _gd(k, src=proto_res):
        if not isinstance(src, dict):
            return None
        v = src.get(str(k))
        if v is None:
            try:
                v = src.get(int(k))
            except (ValueError, TypeError):
                pass
        if isinstance(v, dict) and "data" in v:
            return v["data"]
        return v

    jwt_token = clean_proto_str(_gd(8)) or ""
    server_url_raw = clean_proto_str(_gd(10)) or ""
    server_time = _gd(21)
    if server_time is not None:
        try:
            server_time = int(server_time)
        except Exception:
            server_time = int(time.time())
    else:
        server_time = int(time.time())

    jwt_payload = {}
    if jwt_token and "." in jwt_token:
        try:
            parts = jwt_token.split(".")
            if len(parts) >= 2:
                pad = parts[1] + "=" * (-len(parts[1]) % 4)
                jwt_payload = json.loads(base64.urlsafe_b64decode(pad).decode("utf-8", "ignore"))
        except Exception:
            jwt_payload = {}

    acc_id_raw = _gd(1)
    if acc_id_raw is None:
        acc_id_raw = jwt_payload.get("account_id")

    region_raw = clean_proto_str(_gd(2))
    if not region_raw:
        f25 = _gd(25)
        if isinstance(f25, dict):
            region_raw = clean_proto_str(f25.get("1") or f25.get(1))
    if not region_raw:
        region_raw = jwt_payload.get("lock_region") or jwt_payload.get("noti_region") or jwt_payload.get("country_code")
    if not region_raw:
        region_raw = fallback_region

    aes_ak, iv_i = _extract_key_iv(res_json)

    proto_gl = getlogin_json.get("proto", getlogin_json) if isinstance(getlogin_json, dict) else {}
    def _gf(k, default=None):
        v = _gd(k, src=proto_gl)
        return v if v is not None else default

    gl_acc_id = _gf(1)
    if acc_id_raw is None and gl_acc_id is not None:
        try:
            acc_id_raw = int(gl_acc_id)
        except Exception:
            acc_id_raw = gl_acc_id

    gl_region = clean_proto_str(_gf(3))
    if gl_region:
        region_raw = gl_region

    nickname = clean_proto_str(_gf(4))
    if not nickname or nickname == "None":
        nickname = jwt_payload.get("nickname") or f"Player_{acc_id_raw}"

    level = int(_gf(6, 1) or 1)
    exp = int(_gf(7, 0) or 0)
    likes = int(_gf(8, 0) or 0)

    func_addr = clean_proto_str(_gf(14)) or ""
    info_addr = clean_proto_str(_gf(32)) or ""

    cli_ver = jwt_payload.get("client_version") or fallback_client_ver or mp.DEFAULT_CLIENT_VERSION
    cli_code = jwt_payload.get("client_version_code") or mp.DEFAULT_CLIENT_VERSION_CODE

    return {
        "account_id": acc_id_raw,
        "region": region_raw,
        "nickname": nickname,
        "level": level,
        "exp": exp,
        "likes": likes,
        "server_url": server_url_raw,
        "server_time": server_time,
        "token": jwt_token,
        "aes_ak": aes_ak,
        "iv_i": iv_i,
        "functional_addrs": func_addr,
        "informational_addrs": info_addr,
        "client_version": cli_ver,
        "client_version_code": cli_code,
        "jwt_payload": jwt_payload,
    }


def _gf_field(ld, key, default=None):
    if not ld:
        return default
    proto = ld.get("proto", ld) if isinstance(ld, dict) else {}
    v = proto.get(str(key))
    if v is None:
        try:
            v = proto.get(int(key))
        except (ValueError, TypeError):
            pass
    if isinstance(v, dict):
        v = v.get("data", default)
    if v is None:
        return default
    return clean_proto_str(v) or default


# ==================== VERSION CONFIG (DYNAMIC) ====================
_VERCONFIG_CACHE: Dict[str, Tuple[Tuple, float]] = {}
_VERCONFIG_META: Dict[str, Dict[str, str]] = {}
_VERCONFIG_LOCK = asyncio.Lock()

async def version_config(region="BD"):
    reg = str(region or FORCE_REGION).strip().upper() or "BD"
    now = time.time()
    cached = _VERCONFIG_CACHE.get(reg)
    if cached and (now - cached[1]) < 600:
        return cached[0]

    async with _VERCONFIG_LOCK:
        cached = _VERCONFIG_CACHE.get(reg)
        if cached and (now - cached[1]) < 600:
            return cached[0]

        lang = REGION_LANG.get(reg, "en")
        url = (
            f"https://version.ggwhitehawk.com/live/ver.php?version={OB56_CLIENT_VERSION}"
            f"&lang={lang}&device=android&channel=android&appstore=googleplay"
            f"&region={reg}&whitelist_version=1.3.0&whitelist_sp_version=1.0.0"
        )
        for attempt in range(3):
            try:
                r = await client.get(url, timeout=12.0)
                if r.status_code == 200:
                    j = r.json()
                    server_url = j.get("server_url")
                    latest_release_version = j.get("latest_release_version") or OB_VERSION
                    remote_ver = OB56_CLIENT_VERSION
                    gops = [u.strip() for u in j.get("gop_url", "").split(";") if u.strip()]
                    gop_1 = gops[0] if gops else "https://ffmconnect.ppmainecoonghj.com"
                    if server_url:
                        _VERCONFIG_META[reg] = {
                            "cdn_url": DEFAULT_CDN_URL,
                            "ab_cdn_url": DEFAULT_AB_CDN_URL,
                            "vercfg_sign": DEFAULT_VERCFG_SIGN,
                            "client_ip": str(j.get("client_ip") or "").strip(),
                        }
                        res = (latest_release_version, remote_ver, server_url, gop_1, remote_ver)
                        _VERCONFIG_CACHE[reg] = (res, time.time())
                        return res
            except Exception as e:
                log_diag("ERROR", f"version_config attempt {attempt+1} failed: {e}")
                await asyncio.sleep(0.3 * (attempt + 1))

        if cached:
            return cached[0]
        _VERCONFIG_META.setdefault(reg, {
            "cdn_url": DEFAULT_CDN_URL,
            "ab_cdn_url": DEFAULT_AB_CDN_URL,
            "vercfg_sign": DEFAULT_VERCFG_SIGN,
        })
        static_fallback = (
            OB_VERSION,
            OB56_CLIENT_VERSION,
            DEFAULT_LOGIN_URL,
            "https://ffmconnect.ppmainecoonghj.com",
            OB56_CLIENT_VERSION,
        )
        _VERCONFIG_CACHE[reg] = (static_fallback, time.time())
        log_info(f"[VERCONFIG] Using verified static OB56 config for region {reg}")
        return static_fallback


# ==================== ACCESS TOKEN (guest grant) ====================
_BAN_OAUTH_CODES = {1013, 1014, 1015, 10013, 10014, 10015, 4026531857}
_BAN_WORDS = ("ban", "suspend", "frozen", "freeze", "terminated", "blocked", "disabled", "restricted")
_BD_AREAS = [("Dhaka", "A"), ("Chittagong", "B"), ("Rajshahi", "C"), ("Sylhet", "E"), ("Khulna", "D")]
_OB56_102 = bytes.fromhex(
    "4a521717585a5f0848530e170e58110d173a5d0508545c730914076a1507525b436b5a0162"
)
_OB56_108 = bytes.fromhex(
    "474752450101010074020000a1c032da9739fca9d42675b36ae2d8bb1eb62363db9e9aacf5e31b69bba429f196af2a8d"
    "07fc613241718f7b614109fa3ad737f74ed07d8102719606abe4a08b9535b4edebc820f32a71b5ec6c13691b95ff26dc"
    "3fc04c7b56961743ba398580cc82fe653005f417a05814f4d9a724a4b0c88954c141c765de7ee4833cf72db56cb65b04"
    "1440fbc85cb901eb6a8c391989645e18233d40eb488411d71cda9af027b9746d05a8d4eafa737db9dd4a876eee8ccb5a"
    "7d76ae9ac3c786a2e601bc0ebd50696a34b3b0e0e6ba74b4608cd73b3a513acda9eddc05d23dad74b4840d99e1c7abb7"
    "d880c1519806124ba63aeda42a5658e45b7311d5a7d0e1d1e17c95bb83c9f23c6d5ffa32ef2aa1314084727fff95704f"
    "5194e2f79cd02c5dd5407a31fade65f53246d7f1f2672ebad8ecbd5cef2f55358f20307b80642f2b694bb34bb51a3eeb"
    "f615f9e0dc8157f15adea4fb1187daeaf11141c5f4299bdfebf5da802ffcaa2d2c1dcda0ecba2af2fb95a03a93a60189"
    "508f1d55a3e8759fc12f1589a40be776f941250127a3a4c50cfb3c5272201181c615a479ff73b269f4d0ad427ec9579fe"
    "c714ce46821db1285f3aa6c4ac08c18d209dd1db665c497f24926fb63ffc299236bc12b8b0a8eec7b02fa1bd2a0d163b"
    "52520706a96aeda5b715144ad6f43760ac1b8e64d5513c4eb0a7beb8f1fc45acc92a8f7cee77fee3e3411a94fb81921a"
    "b347a61284d2031899677a0efe11a4fa40a46e53ff3d9e1e333de215eeaab16d8f16885c45f1a11cf28d4fe3d08f58d3"
    "4a0a326bb9bc4374fc5ebf3f8df781630b04d106791397c26a37f891aeb1722b72c3c21789f0753d63d508b2705d62a4b"
    "5671aefae8e902c041dea04bdbf71523a85bbbb3798e162133017d4751665cd1f6f3959dd5d48d7873541b8c0ade5731"
    "e94b8177f6b089"
)
_OAUTH_GRANT_URLS = (
    "https://100067.connect.garena.com/oauth/guest/token/grant",
    "https://auth.garena.com/oauth/guest/token/grant",
)


async def get_access_token(uid, password):
    uid_key = str(uid)
    now = time.time()
    cached = _OAUTH_GRANT_CACHE.get(uid_key)
    if cached and now < cached[1]:
        return cached[0]

    data = {
        "uid": uid_key,
        "password": password,
        "response_type": "token",
        "client_type": "2",
        "client_secret": HEX_KEY,
        "client_id": "100067"
    }
    for attempt in range(5):
        url = _OAUTH_GRANT_URLS[attempt % len(_OAUTH_GRANT_URLS)]
        host = url.split("//", 1)[1].split("/", 1)[0]
        hdrs = {
            "Host": host,
            "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 14; SM-E135F Build/UP1A.231005.007)",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "close"
        }
        try:
            r = await client.post(url, headers=hdrs, data=data)
            if r.status_code == 200:
                j = r.json()
                oid = j.get("open_id")
                at = j.get("access_token")
                pf = j.get("platform", 4)
                exp = j.get("expiry_time", 0)
                if oid and at:
                    res = (oid, at, pf, exp)
                    ttl = 600
                    if isinstance(exp, (int, float)) and exp > now + 120:
                        ttl = min(600, int(exp - now - 60))
                    _OAUTH_GRANT_CACHE[uid_key] = (res, time.time() + ttl)
                    return res
                err_code = j.get("error_code") or j.get("code") or j.get("errno")
                err_msg = str(j.get("error_message") or j.get("error") or j.get("msg") or "").lower()
                if (err_code in _BAN_OAUTH_CODES) or any(w in err_msg for w in _BAN_WORDS):
                    _BANNED_UIDS.add(uid_key)
                    log_err(f"[BANNED] UID {uid_key} blocked at token grant (code={err_code})")
                    return "BANNED"
            elif r.status_code == 403:
                _BANNED_UIDS.add(uid_key)
                log_err(f"[BANNED] UID {uid_key} HTTP 403 at token grant")
                return "BANNED"
            elif r.status_code == 429:
                wait = 2.5 * (attempt + 1) + random.uniform(0.5, 1.5)
                log_warn(f"Token grant rate-limited (429) for UID {uid_key} — waiting {wait:.1f}s")
                await asyncio.sleep(wait)
                continue
        except Exception:
            pass
        await asyncio.sleep(0.8 + random.uniform(0.2, 0.7))
    return None


def _check_majorlogin_ban(cand: dict) -> bool:
    if not isinstance(cand, dict):
        return False
    _ban_status = {2, 3, 8, 9, 10, 14, 15}
    for k in ("status", "error_code", "2", "14"):
        v = cand.get(k)
        if isinstance(v, dict):
            v = v.get("data")
        if v in _ban_status:
            return True
    for k in ("error_msg", "msg", "5", "6", "8"):
        v = cand.get(k)
        if isinstance(v, dict):
            v = v.get("data")
        if v and any(w in str(v).lower() for w in _BAN_WORDS):
            return True
    return False


# ==================== MAJOR LOGIN PAYLOAD BUILDER ====================
async def get_payload(access_token, open_id, platform, version, lang_code="en", account_identifier=None):
    dev = get_device_for_account(str(account_identifier or open_id))
    device_id = dev.get("unique_device_id") or f"Google|{uuid.uuid4()}"
    vmeta = _VERCONFIG_META.get(FORCE_REGION, {})
    client_ip = dev.get("client_ip") or vmeta.get("client_ip") or "103.145.210.140"
    city_name, state_code = _BD_AREAS[abs(hash(device_id)) % len(_BD_AREAS)]
    plat_str = str(platform or "4")
    plat_int = int(plat_str) if plat_str.isdigit() else 4
    ver_str = OB56_CLIENT_VERSION
    field_106 = "https://dl-bs.ggpolarbear.com/live/ABHotUpdates/|https://core-bs.ggpolarbear.com/live/ABHotUpdates/|6a424c8e961f5b2ca2bb70259b5a2685"
    vercfg_sign = DEFAULT_VERCFG_SIGN
    ts_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    major_login_data = {
        3: ts_str,
        4: "free fire",
        5: 1 if plat_str in ("1", "4") else plat_int,
        7: ver_str,
        8: "Android OS 14 / API-34 (UP1A.231005.007/E135FXXSEEZE2)",
        9: "Handheld",
        10: "airtel",
        11: "CarrierDataNetwork",
        12: 1672,
        13: 750,
        14: "338",
        15: "ARMv7 VFPv3 NEON | 2002 | 8",
        16: 3702,
        17: "Mali-G52",
        18: "OpenGL ES 3.2 v1.r38p1-01bet0-mbs2v41_0.6d20ec041e51b2f2d25dfc265586ebe8",
        19: device_id,
        20: client_ip,
        21: lang_code,
        22: f"{open_id}",
        23: plat_str,
        24: "Handheld",
        25: "samsung SM-E135F",
        26: FORCE_REGION,
        29: f"{access_token}",
        30: 1,
        41: "airtel",
        42: "Cellular",
        57: "7428b253defc164018c604a1ebbfebdf",
        60: 52037,
        61: 5355,
        62: 3723,
        63: 3,
        64: 5483,
        65: 52037,
        66: 5483,
        67: 52037,
        73: 1,
        74: "/data/app/com.dts.freefireth-luEmAzOfnaLrcevaINXDzw==/lib/arm64",
        76: 1,
        77: "2005116b63d621a3d42d55a46afff998|/data/app/com.dts.freefireth-luEmAzOfnaLrcevaINXDzw==/base.apk",
        78: 3,
        79: 2,
        81: "64",
        83: OB56_CLIENT_VERSION_CODE,
        85: 3,
        86: "OpenGLES2",
        87: 8191,
        88: plat_int,
        90: city_name,
        91: state_code,
        92: random.randint(8000, 18000),
        93: "android",
        94: "KqsHT3Yeqo3RLRl8efNiL3aL/1SHwlSrtK0DwNAqdkNBQz70TeVy+icaIwuR3UK4b65Uf3IG5xBFEv0uu+jQZI+rOYCmNCsXjJT4QcZaYgoaaUGG",
        95: 111107,
        96: "{\"cur_rate\":null,\"support_etc2\":false}",
        97: 1,
        98: 1,
        99: plat_str,
        100: plat_str,
        102: _OB56_102,
        103: 1,
        104: 53792,
        105: 1,
        106: field_106,
        107: vercfg_sign,
        108: _OB56_108,
    }
    get_login_data_dict = dict(major_login_data)
    get_login_data_dict[3] = ts_str
    get_login_data_dict[99] = "0"
    get_login_data_dict[103] = 1
    return (
        bytes.fromhex(encrypt_aes(create_proto(major_login_data).hex())),
        bytes.fromhex(encrypt_aes(create_proto(get_login_data_dict).hex()))
    )


# ==================== MAJOR LOGIN ====================
def _format_login_error_body(raw: bytes) -> str:
    if not raw:
        return "empty body"
    try:
        dec = AES.new(AES_KEY, AES.MODE_CBC, AES_IV).decrypt(raw) if len(raw) % 16 == 0 else raw
    except Exception:
        dec = raw
    for buf in (dec, raw):
        txt = buf.decode("utf-8", errors="ignore")
        clean = "".join(ch for ch in txt if 32 <= ord(ch) < 127).strip()
        if len(clean) >= 6 and sum(ch.isalnum() for ch in clean) >= len(clean) * 0.6:
            return clean[:120]
    return f"binary ({len(raw)}B, hex={raw[:24].hex()})"


async def major_login(payload, login_url, release_version):
    base_url = (login_url or BD_LOGIN_URL).rstrip("/")
    url = f"{base_url}/MajorLogin"
    host = base_url.replace("https://", "").replace("http://", "").split("/")[0] or "loginbp.ppmainecoonghj.com"
    req_headers = {
        "Host": host,
        "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip",
        "Content-Type": "application/x-www-form-urlencoded",
        "ReleaseVersion": f"{release_version}",
        "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "X-GA": "v1 1",
        "X-GA-SV": str(int(time.time())),
        "X-Unity-Version": "2018.4.12f1"
    }
    try:
        ssl_context = ssl.create_default_context()
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.post(url, headers=req_headers, data=payload, ssl=ssl_context) as response:
                response_content = await response.read()
                log_diag("AUTH", f"[MAJOR-LOGIN] status={response.status} len={len(response_content)}")
                low_raw = response_content.decode("latin1", errors="ignore").lower()
                for bw in ("protection bypass", "account banned", "suspended", "frozen", "modifiers", "abnormal data", "abnormal_game_client"):
                    if bw in low_raw:
                        log_warn(f"[MAJOR-LOGIN] Account flagged/banned ({bw}) HTTP {response.status}")
                        return "BANNED"
                if response.status != 200:
                    err_txt = _format_login_error_body(response_content)
                    log_warn(f"[MAJOR-LOGIN] HTTP {response.status}: {err_txt}")
                    if any(w in err_txt.lower() for w in _BAN_WORDS):
                        return "BANNED"
                    return None
                if len(response_content) < 40:
                    log_warn(f"[MAJOR-LOGIN] Short response ({len(response_content)}B)")
                    return None
                best = None
                best_score = -1
                best_off = 0
                offset_candidates = [13, 0, 64, 48, 32, 80, 16, 128, 8, 96, 60, 56, 40, 24, 20, 12, 14, 15, 4] + list(range(1, 30))
                for offset in offset_candidates:
                    if offset >= len(response_content):
                        continue
                    cb = response_content[offset:]
                    cand = None
                    try:
                        c2 = decode_protobuf_2(cb)
                        if c2:
                            cand = {str(k): {"data": v} for k, v in c2.items()}
                    except Exception:
                        cand = None
                    if not cand:
                        try:
                            cand = decode_protobuf_dict(cb)
                        except Exception:
                            cand = None
                    if not cand:
                        continue
                    keys = set(cand.keys())
                    has_jwt = "8" in keys
                    has_url = "10" in keys
                    if _check_majorlogin_ban(cand) and not has_jwt:
                        return "BANNED"
                    score = len(cand) + (100 if has_jwt else 0) + (50 if has_url else 0)
                    if score > best_score:
                        best = cand
                        best_score = score
                        best_off = offset
                    if has_jwt and has_url:
                        break
                if not best or "8" not in best:
                    return None
                best["__RAW_HEX__"] = response_content.hex()
                best["__OFFSET__"] = best_off
                return best
    except Exception as e:
        log_err(f"[MAJOR-LOGIN] {e}")
        return None


# ==================== GET LOGIN DATA ====================
async def get_login_data(payload, jwt_token, server_url, release_version):
    base_url = (server_url or BD_CLIENT_URL).rstrip("/")
    url = f"{base_url}/GetLoginData"
    host = base_url.replace("https://", "").replace("http://", "").split("/")[0] or "clientbp.ppmainecoonghj.com"
    hdrs = {
        "Host": host,
        "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip",
        "Authorization": f"Bearer {jwt_token}",
        "Content-Type": "application/x-www-form-urlencoded",
        "ReleaseVersion": f"{release_version}",
        "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "X-GA": "v1 1",
        "X-GA-SV": str(int(time.time())),
        "X-Unity-Version": "2018.4.12f1"
    }
    try:
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as s:
            for attempt in range(2):
                async with s.post(url, headers=hdrs, data=payload, ssl=ssl_ctx) as r:
                    if r.status != 200:
                        log_warn(f"[GET-LOGIN-DATA] HTTP {r.status} (attempt {attempt + 1}/2)")
                        if attempt == 0:
                            await asyncio.sleep(0.5)
                            continue
                        return None
                    content = await r.read()
                    offset_candidates = [0, 13, 64, 48, 32, 80, 16, 128, 8, 96] + list(range(1, 30))
                    for off in offset_candidates:
                        if off >= len(content):
                            continue
                        c = decode_protobuf_2(content[off:])
                        if c and len(c) >= 3:
                            return {str(k): {"data": v} for k, v in c.items()}
                    for off in offset_candidates:
                        if off >= len(content):
                            continue
                        try:
                            c = decode_protobuf_dict(content[off:])
                            if c and len(c) >= 3:
                                return c
                        except Exception:
                            pass
                    return None
        return None
    except Exception:
        return None


# ==================== NEWBIE ROLES + LOADOUT ====================
async def give_account_newbie_roles(jwt_token, server_url, release_version):
    url = f"{server_url.rstrip('/')}/GiveAccountNewbieRoles"
    payload = bytes.fromhex("ec91183def30aa26faef2bbbeb313789")
    host = server_url.replace("https://", "").replace("http://", "").split("/")[0]
    hdrs = {
        "User-Agent": "UnityPlayer/2018.4.12f1", "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip", "Authorization": f"Bearer {jwt_token}",
        "X-GA": "v1 1", "X-GA-SV": str(int(time.time())),
        "ReleaseVersion": f"{release_version}",
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1", "Host": host
    }
    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode = ssl.CERT_NONE
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
            async with s.post(url, headers=hdrs, data=payload, ssl=ssl_ctx) as r:
                await r.read()
                if r.status in (200, 400):
                    return True
                return False
    except Exception:
        return False


async def select_preset_loadout(jwt_token, server_url, release_version,
                                 character_id=102000007, preset_id=50):
    url = f"{server_url.rstrip('/')}/SelectPresetLoadout"
    payload = bytes.fromhex(
        "935bf348676442cd0e82cefe977ad13584bbe03f6cdad541d050a039fe5b5684f"
        "daf7284990b2d2f18bdf7e77f1afe5da8ddbd16df15bb65d213b6d709e5c16648"
        "a95d9fdda4674827e9938dc0fe75b9")
    host = server_url.replace("https://", "").replace("http://", "").split("/")[0]
    hdrs = {
        "User-Agent": "UnityPlayer/2018.4.12f1", "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip", "Authorization": f"Bearer {jwt_token}",
        "X-GA": "v1 1", "X-GA-SV": str(int(time.time())),
        "ReleaseVersion": f"{release_version}",
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": "2018.4.12f1", "Host": host
    }
    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode = ssl.CERT_NONE
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
            async with s.post(url, headers=hdrs, data=payload, ssl=ssl_ctx) as r:
                body = await r.read()
                if body.hex().endswith("3a00"):
                    return True
                return False
    except Exception:
        return False


async def send_http_ping(account_id, token, release_version, ping_url=None) -> bool:
    """Periodic /Ping heartbeat matching live BD OB56 client (JXE_GLORY_V5)."""
    try:
        acc = int(account_id) if str(account_id).isdigit() else 0
        now_ms = int(time.time() * 1000)
        payload = struct.pack("<QQ", acc & 0xFFFFFFFFFFFFFFFF, now_ms & 0xFFFFFFFFFFFFFFFF)
        url = str(ping_url or PING_URL)
        host = url.replace("https://", "").replace("http://", "").split("/")[0] or "loginbp.ppmainecoonghj.com"
        hdrs = {
            "Host": host,
            "Accept": "*/*",
            "Accept-Encoding": "deflate, gzip",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/x-www-form-urlencoded",
            "ReleaseVersion": str(release_version or OB_VERSION),
            "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
            "X-GA": "v1 1",
            "X-Unity-Version": "2018.4.12f1",
        }
        r = await client.post(url, headers=hdrs, content=payload, timeout=PING_TIMEOUT)
        return r.status_code == 200
    except Exception:
        return False


async def http_ping_worker(account_id, token, release_version, ping_url=None):
    """Background HTTP /Ping loop while account TCP session is alive."""
    if not ENABLE_HTTP_PING:
        return
    uid_str = str(account_id)
    try:
        await asyncio.sleep(5.0 + random.uniform(0.0, 2.0))
        while True:
            fresh = bot_state.account_credentials.get(uid_str) or {}
            tok = fresh.get("token") or token
            rel = fresh.get("release_version") or release_version
            await send_http_ping(uid_str, tok, rel, ping_url=ping_url)
            await asyncio.sleep(max(5.0, PING_INTERVAL + random.uniform(-3.0, 3.0)))
    except asyncio.CancelledError:
        pass


# ==================== PLAYER PERSONAL SHOW ====================
async def get_player_personal_show(target_uid, jwt_token, server_url, release_version):
    url = f"{server_url.rstrip('/')}/GetPlayerPersonalShow"
    payload = bytes.fromhex(encrypt_aes(create_proto({"1": int(target_uid)}).hex()))
    host = server_url.replace("https://", "").replace("http://", "").split("/")[0]
    hdrs = {
        "authorization": f"Bearer {jwt_token}",
        "host": host,
        "x-ga": "v1 1",
        "content-type": "application/x-www-form-urlencoded",
        "ReleaseVersion": f"{release_version}",
        "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "Accept": "*/*",
        "X-Unity-Version": "2018.4.12f1",
    }
    try:
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
            async with s.post(url, headers=hdrs, data=payload, ssl=ssl_ctx) as r:
                if r.status != 200:
                    return None
                return decode_protobuf_2(await r.read())
    except Exception:
        return None


# ==================== MANUAL PROTOBUF WIRE FORMAT (UDP) ====================
def encode_varint(n):
    if n < 0:
        return b''
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            b |= 0x80
        out.append(b)
        if not n:
            break
    return bytes(out)


def build_proto(fields):
    parts = []
    for k, v in fields.items():
        if isinstance(v, dict):
            nested = build_proto(v)
            parts.append(encode_varint((k << 3) | 2) + encode_varint(len(nested)) + nested)
        elif isinstance(v, int):
            parts.append(encode_varint((k << 3) | 0) + encode_varint(v))
        elif isinstance(v, (str, bytes)):
            ev = v.encode() if isinstance(v, str) else v
            parts.append(encode_varint((k << 3) | 2) + encode_varint(len(ev)) + ev)
    return b''.join(parts)


def encrypt_api(plain_hex):
    return AES.new(AES_KEY, AES.MODE_CBC, AES_IV).encrypt(
        pad(bytes.fromhex(plain_hex), AES.block_size)
    ).hex()


def encrypt_api_bytes(plain_bytes):
    return AES.new(AES_KEY, AES.MODE_CBC, AES_IV).encrypt(
        pad(plain_bytes, AES.block_size)
    )


_LIKE_ENDPOINT_WARNED = False


def build_workshop_like_payload(
    map_code: str,
    match_id: int = 0,
    sub_mode: int = 12,
    queue_id: int = mp.CRAFTLAND_QUEUE_ID,
    duration_val: int = 30,
) -> bytes:
    """Build AES-CBC encrypted SendWorkshopLike protobuf payload verified against live OB56 capture."""
    clean_code = ct.normalize_map_code(map_code) or str(map_code or "").strip().upper()
    fields: Dict[int, Any] = {
        1: clean_code,
    }
    if int(match_id or 0) > 0:
        fields[2] = int(match_id)
    fields[4] = int(sub_mode)
    fields[5] = int(queue_id)
    fields[6] = int(duration_val)
    return bytes.fromhex(encrypt_aes(create_proto(fields).hex()))


async def send_craftland_map_like(
    map_code: str,
    account_data: Optional[Dict[str, Any]] = None,
    endpoint_path: Optional[str] = None,
    match_id: int = 0,
    queue_id: int = mp.CRAFTLAND_QUEUE_ID,
    sub_mode: int = 12,
    duration_val: int = 30,
) -> bool:
    """Send post-match Craftland /SendWorkshopLike request matching captured OB56 clientbp schema."""
    global _LIKE_ENDPOINT_WARNED
    if not CRAFTLAND_LIKE_ENABLED or not map_code:
        return False

    ep = (endpoint_path or CRAFTLAND_LIKE_ENDPOINT or "SendWorkshopLike").strip().lstrip("/")
    if not ep:
        return False

    acct = account_data or {}
    jwt_token = acct.get("token")
    server_url = acct.get("server_url") or BD_CLIENT_URL
    release_version = acct.get("release_version") or "OB56"
    if not jwt_token:
        return False

    url = f"{server_url.rstrip('/')}/{ep}"
    host = server_url.replace("https://", "").replace("http://", "").split("/")[0] or "clientbp.ppmainecoonghj.com"
    clean_code = ct.normalize_map_code(map_code) or str(map_code or "").strip().upper()
    payload = build_workshop_like_payload(
        clean_code,
        match_id=match_id,
        sub_mode=sub_mode,
        queue_id=queue_id,
        duration_val=duration_val,
    )
    hdrs = {
        "Host": host,
        "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip",
        "Authorization": f"Bearer {jwt_token}",
        "Content-Type": "application/x-www-form-urlencoded",
        "ReleaseVersion": str(release_version),
        "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
        "X-GA": "v1 1",
        "X-GA-SV": str(int(time.time())),
        "X-Unity-Version": "2018.4.12f1",
    }
    try:
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
            async with s.post(url, headers=hdrs, data=payload, ssl=ssl_ctx) as r:
                raw_resp = await r.read()
                if r.status == 200:
                    log_ok(f"[MAP-LIKE] Liked map {clean_code[:12]}... via /{ep}")
                    return True
                err_txt = _format_login_error_body(raw_resp)
                log_warn(f"[MAP-LIKE] /{ep} returned HTTP {r.status} for map {clean_code[:12]}...: {err_txt}")
                return False
    except Exception as e:
        log_warn(f"[MAP-LIKE] /{ep} failed for map {clean_code[:12]}...: {e}")
        return False


# ==================== TCP / UDP STARTUP HELPERS (CRAFTLAND / OB56) ====================
async def build_tcp_startup_packet(account_id, token, server_time, key, iv, region="BD", typ='OnLine',
                                   cmd_override=None):
    return mp.build_tcp_auth_packet(
        account_id=int(account_id),
        token=token,
        server_time=int(server_time),
        key=key,
        iv=iv,
        region=region,
        conn_type=typ,
        cmd_override=cmd_override,
    )


async def send_keep_alive(region="BD"):
    try:
        return mp.build_tcp_keepalive(region)
    except Exception:
        return bytes([mp.CMD_KEEPALIVE, mp.DEFAULT_TCP_FLAG])


async def send_profile_sync(region, account_id, writer, key, iv):
    """Send 0x03 profile & playable modes schedule sync request: {1: 7}."""
    payload = mp.build_profile_sync_request(account_id)
    frame = mp.build_c2s_frame(mp.CMD_PLAYER_PROFILE, payload, key, iv, region=region)
    if writer is not None and not writer.is_closing():
        writer.write(frame)
        await writer.drain()
    return frame.hex()


async def send_catalog_sync(region, account_id, writer, key, iv):
    """Send 0x0e room modes & rules catalog sync frame: {1: 32} (verified in CMF.pcapng)."""
    payload = mp.build_catalog_sync_request(account_id)
    frame = mp.build_c2s_frame(mp.CMD_MATCHMAKING, payload, key, iv, region=region)
    if writer is not None and not writer.is_closing():
        writer.write(frame)
        await writer.drain()
    return frame.hex()


async def send_cancel_queue(region, writer, key, iv):
    """Send 0x0f queue exit/cancel request: {1: 1}."""
    payload = mp.build_cancel_queue_request()
    frame = mp.build_c2s_frame(mp.CMD_MATCHMAKING_CANCEL, payload, key, iv, region=region)
    if writer is not None and not writer.is_closing():
        writer.write(frame)
        await writer.drain()
    return frame.hex()


async def start_craftland_matchmaking(region, client_version, writer, key, iv,
                                      account_id=None,
                                      mode_id=mp.CRAFTLAND_MODE_ID,
                                      queue_id=mp.CRAFTLAND_QUEUE_ID,
                                      map_code="", map_name="",
                                      use_workshop=None):
    """Send Craftland / Free Fire StartMatch matchmaking request under cmd=0x0e."""
    reg = str(region).upper() if region else FORCE_REGION
    ver = client_version or mp.DEFAULT_CLIENT_VERSION
    is_workshop = (
        int(mode_id) == mp.CRAFTLAND_MODE_ID and int(queue_id) == mp.CRAFTLAND_QUEUE_ID
        if use_workshop is None
        else bool(use_workshop)
    )
    eff_map_code = ""
    if is_workshop:
        eff_map_code = str(
            map_code or os.environ.get("CRAFTLAND_MAP_CODE") or mp.DEFAULT_CRAFTLAND_MAP_CODE
        ).strip()
        payload = mp.build_workshop_matchmaking_request(
            map_code=eff_map_code,
            client_version=ver,
            include_security_telemetry=True,
        )
    else:
        payload = mp.build_craftland_matchmaking_request(
            account_id=account_id,
            region=reg,
            client_version=ver,
            mode_id=mode_id,
            queue_id=queue_id,
            map_code=map_code,
            map_name=map_name,
            include_security_telemetry=True,
        )
    frame = mp.build_c2s_frame(mp.CMD_MATCHMAKING, payload, key, iv, region=reg)
    acct_mask = mp.redact_account_id(account_id)
    log_diag(
        "SEARCH",
        f"Request constructed | acct={acct_mask} region={reg} mode={mode_id} queue={queue_id} "
        f"workshop={is_workshop} map={eff_map_code or '-'} cmd=0x{mp.CMD_MATCHMAKING:02x} "
        f"pt_len={len(payload)}B enc_len={len(frame) - 6}B",
    )
    if writer is not None:
        writer.write(frame)
        await writer.drain()
        log_diag(
            "SEARCH",
            f"Request transmitted | acct={acct_mask} cmd=0x{mp.CMD_MATCHMAKING:02x} "
            f"wire_len={len(frame)}B",
        )
        map_suffix = f" | Map: {eff_map_code}" if eff_map_code else ""
        log_search(
            f"Matchmaking Request Sent (cmd=0x0e, {len(frame) - 6}B enc) | "
            f"Mode: {mode_id} | Queue: {queue_id} | Region: {reg}{map_suffix}"
        )
    return frame.hex()


async def start_game_lone_wolf(region, client_version, writer, key, iv,
                               account_id=None, mode_id=mp.CRAFTLAND_MODE_ID,
                               queue_id=mp.CRAFTLAND_QUEUE_ID, map_code="", map_name="",
                               use_workshop=False):
    """Backward-compatible entry point delegating to verified 0x0e matchmaking builder."""
    return await start_craftland_matchmaking(
        region=region,
        client_version=client_version,
        writer=writer,
        key=key,
        iv=iv,
        account_id=account_id,
        mode_id=mode_id,
        queue_id=queue_id,
        map_code=map_code,
        map_name=map_name,
        use_workshop=use_workshop,
    )


async def has_ssan_zig(n):
    z = (n << 1) & 0xFFFFFFFFFFFFFFFF
    out = bytearray()
    while z >= 0x80:
        out.append((z & 0x7F) | 0x80)
        z >>= 7
    out.append(z)
    return bytes(out)


async def uleb_encode(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            b |= 0x80
        out.append(b)
        if not n:
            break
    return bytes(out)


async def tea_enc(v0, v1, k0, k1, k2, k3):
    s = 0
    for _ in range(_ROUNDS):
        s = (s + _DELTA) & 0xFFFFFFFF
        v0 = (v0 + (((((v1 << 4) & 0xFFFFFFFF) + k0) & 0xFFFFFFFF ^
                      ((v1 + s) & 0xFFFFFFFF) ^
                      (((v1 >> 5) + k1) & 0xFFFFFFFF)))) & 0xFFFFFFFF
        v1 = (v1 + (((((v0 << 4) & 0xFFFFFFFF) + k2) & 0xFFFFFFFF ^
                      ((v0 + s) & 0xFFFFFFFF) ^
                      (((v0 >> 5) + k3) & 0xFFFFFFFF)))) & 0xFFFFFFFF
    return v0, v1


async def tea_dec(v0, v1, k0, k1, k2, k3):
    s = (_DELTA * _ROUNDS) & 0xFFFFFFFF
    for _ in range(_ROUNDS):
        v1 = (v1 - (((((v0 << 4) & 0xFFFFFFFF) + k2) & 0xFFFFFFFF ^
                      ((v0 + s) & 0xFFFFFFFF) ^
                      (((v0 >> 5) + k3) & 0xFFFFFFFF)))) & 0xFFFFFFFF
        v0 = (v0 - (((((v1 << 4) & 0xFFFFFFFF) + k0) & 0xFFFFFFFF ^
                      ((v1 + s) & 0xFFFFFFFF) ^
                      (((v1 >> 5) + k1) & 0xFFFFFFFF)))) & 0xFFFFFFFF
        s = (s - _DELTA) & 0xFFFFFFFF
    return v0, v1


async def tea_cbc_encrypt(padded, key_bytes):
    k0, k1, k2, k3 = (struct.unpack_from("<I", key_bytes, o)[0] for o in (0, 4, 8, 12))
    out = bytearray(len(padded))
    prev_cipher = bytearray(8)
    prev_intermediate = bytearray(8)
    for i in range(0, len(padded), 8):
        xored = bytearray(8)
        for j in range(8):
            xored[j] = padded[i + j] ^ prev_cipher[j]
        e0, e1 = await tea_enc(
            struct.unpack_from("<I", xored, 0)[0],
            struct.unpack_from("<I", xored, 4)[0],
            k0, k1, k2, k3,
        )
        enc = bytearray(8)
        struct.pack_into("<I", enc, 0, e0)
        struct.pack_into("<I", enc, 4, e1)
        for j in range(8):
            out[i + j] = enc[j] ^ prev_intermediate[j]
        prev_cipher[:] = out[i:i + 8]
        prev_intermediate[:] = xored
    return bytes(out)


async def build_padded(content):
    pad_len = (8 - (len(content) + 10) % 8) % 8
    return bytes([pad_len, 0, 0]) + b"\x00" * pad_len + content + b"\x00" * 7


async def encode_header(layout, send_option, cmd, order_id, flags, length, k, v80):
    out = bytearray()
    for code in layout:
        value = {0: send_option, 1: cmd, 2: order_id, 3: flags, 4: length}[code]
        if _FIELD_SIZES[code] == 1:
            out.append((value & 0xFF) ^ k)
        else:
            v = ((value & 0xFFFF) ^ v80) & 0xFFFF
            out.append(v & 0xFF)
            out.append((v >> 8) & 0xFF)
    return bytes(out)


async def crc7_buff(crc, buf):
    c = crc & 0x7F
    for b in buf:
        c = CRC7_TABLE[((2 * (c & 0xFF)) ^ (b & 0xFF)) & 0xFF] & 0x7F
    return c & 0x7F


async def sv_frame(msg_key, layout, send_option, cmd, order_id, flags, content, key, encrypted=True):
    k = key[0]
    v80 = ((k << 8) | k) & 0xFFFF
    body = await tea_cbc_encrypt(await build_padded(content), key) if encrypted else content
    hdr = bytearray([msg_key, 0]) + await encode_header(layout, send_option, cmd, order_id, flags, len(body), k, v80)
    packet = bytearray(hdr + body)
    packet[1] = await crc7_buff(0, bytes(packet[2:])) & 0x7F
    return bytes(packet)


async def build_ugc_sync_packets(udp_key, match_code, account_id, match_id):
    """Build stage 1 & 2 RUDP_SYNC_UGC_RES_DOWNLOAD_CLIENT_STATE_REQ (cmd=3043) packets."""
    udp_key_bytes = bytes.fromhex(udp_key)
    layout = [int(ch) for ch in str(match_code).strip()]
    s1_body = mp.build_rudp_ugc_res_sync(1, int(account_id), int(match_id))
    s2_body = mp.build_rudp_ugc_res_sync(2, int(account_id), int(match_id))
    p1 = mp.build_rudp_packet_sync(0x60, layout, 2, 3043, 0, 1, s1_body, udp_key_bytes)
    p2 = mp.build_rudp_packet_sync(0x5F, layout, 2, 3043, 1, 1, s2_body, udp_key_bytes)
    return p1.hex(), p2.hex()


_OB56_JOIN_PREPARE_EXT_HEX = (
    "00800161313166373466306437643664333662336337306532333632346165663439323538333832346133333430353566666139613638393061353263303637313461f005"
    "21deff2ef63d2f50cee5572bedf6bee09ab931086cfa78683cc9f1846c5fca65e80f42688484edf8e38eb4f66a1867c2cff711cb67dddf83305e1d9e30c41bee6bd4a651"
    "a82261e54c182a456c88e4feffeb2d262310b654b1a952fb91310d81eac5d8f1dda266806c06d090f9e0a00223356666da52cbf74bb5931f3b4397da632155108224764468"
    "ff8976337ac498588aa3f3a0eb39b5709ab985b9fb0254894ea898d24cc3f387edccbe2b6c5a3493b6727aa8fca8d4b629c0f9893a68ecf26a9dc259c11fa66c54db7a5c74"
    "491845452adac03bdf50f7543b1df60a6258e65e975f195c0a71a5a4946f3d678a443df88069774e006328ffd132bc5c1a0ab1cfe7ca5f75d0081bd1222949117dd6cda0fd23"
    "f6bb2b5e93c8a63e9a74e4d78f1b1c70fd079f682331e064332b05bebe14723045c7101941b6c963e96f16348ae1f7a947d567c0bf2ce952fd8ad9f2d431e8e02c68edec5ac3"
    "914c29d6f570d2bc85f8c8f2be12b905b9e7c7f44b2bfc6a7f54748cbe69"
)


async def build_match_startup_packets(token, udp_key, match_code, account_id, block_val,
                                      server_ip="", region="BD", client_version=mp.DEFAULT_CLIENT_VERSION,
                                      client_version_code=mp.DEFAULT_CLIENT_VERSION_CODE, access_token="",
                                      mode_id=mp.CRAFTLAND_MODE_ID, queue_id=mp.CRAFTLAND_QUEUE_ID,
                                      map_code="", map_name="", nickname=""):
    token = (token or "").strip()
    udp_key_bytes = bytes.fromhex(udp_key)
    layout = [int(ch) for ch in str(match_code).strip()]
    is_ob56 = str(client_version or "").startswith("1.135") or str(client_version_code or "") == "2019121489" or len(token) > 1060
    split_at = 1060 if is_ob56 else 660
    ext_bytes = bytes.fromhex(_OB56_JOIN_PREPARE_EXT_HEX)

    process_hex = ""
    sharma_jwt = ""
    if token:
        thunder_jwt = token[:split_at] if len(token) > split_at else token
        sharma_jwt = token[split_at:] if len(token) > split_at else ""
        encoded_thunder = thunder_jwt.encode("utf-8") if isinstance(thunder_jwt, str) else thunder_jwt
        garena420 = mp.encode_zigzag_length(len(encoded_thunder)) + encoded_thunder + (b"\x00\x00" if is_ob56 else b"")
        oid_base = 2 if (int(mode_id) == mp.CRAFTLAND_MODE_ID and int(block_val) > 0) else 0
        process = mp.build_rudp_packet_sync(0x5E, layout, 2, 447, oid_base, 1, garena420, udp_key_bytes)
        if is_ob56:
            process_ext = mp.build_rudp_packet_sync(0x5F, layout, 2, 447, oid_base + 1, 1, ext_bytes, udp_key_bytes)
            process_hex = f"{process.hex()}|{process_ext.hex()}"
            order_id = oid_base + 2
        else:
            process_hex = process.hex()
            order_id = oid_base + 1
    elif is_ob56:
        # OB56 Craftland 0x0e omits legacy_token: still transmit cmd=447 prepare ext blob
        # at oid_base (2 for UGC, 0 otherwise) before cmd=448 (oid_base+1), matching live OB56 captures.
        oid_base = 2 if (int(mode_id) == mp.CRAFTLAND_MODE_ID and int(block_val) > 0) else 0
        process_ext = mp.build_rudp_packet_sync(0x5F, layout, 2, 447, oid_base, 1, ext_bytes, udp_key_bytes)
        process_hex = process_ext.hex()
        order_id = oid_base + 1
    else:
        process_hex = ""
        order_id = 2

    reg = str(region).upper() if region else "BD"
    eff_tail_tok = sharma_jwt if is_ob56 else (sharma_jwt or (access_token or "").strip())
    join_post_body = mp.build_rudp_join_match_post(
        account_id=int(account_id),
        match_id=int(block_val),
        mode_id=int(mode_id),
        queue_id=int(queue_id),
        region=reg,
        client_version=client_version or mp.DEFAULT_CLIENT_VERSION,
        client_version_code=client_version_code or mp.DEFAULT_CLIENT_VERSION_CODE,
        map_code=map_code,
        map_name=map_name,
        server_ip=server_ip,
        access_token=eff_tail_tok,
        legacy_token=sharma_jwt,
        nickname=nickname,
    )
    loading = mp.build_rudp_packet_sync(0x5D, layout, 2, 448, order_id, 1, join_post_body, udp_key_bytes)
    return process_hex, loading.hex()


async def produce_xor_key(secret_key):
    k = secret_key[0] if secret_key and len(secret_key) > 0 else 10
    return k, ((k << 8) | k) & 0xFFFF


async def parse_layout(layout):
    if isinstance(layout, str):
        return [int(ch) for ch in layout.strip()]
    return list(layout)


async def tea_cbc_decrypt(body, key_bytes):
    k0, k1, k2, k3 = (struct.unpack_from("<I", key_bytes, o)[0] for o in (0, 4, 8, 12))
    out = bytearray(len(body))
    prev_intermediate = bytearray(8)
    prev_cipher = bytearray(8)
    xored = bytearray(8)
    dec = bytearray(8)
    for i in range(0, len(body), 8):
        for j in range(8):
            xored[j] = body[i + j] ^ prev_intermediate[j]
        d0, d1 = await tea_dec(
            struct.unpack_from("<I", xored, 0)[0],
            struct.unpack_from("<I", xored, 4)[0],
            k0, k1, k2, k3
        )
        struct.pack_into("<I", dec, 0, d0)
        struct.pack_into("<I", dec, 4, d1)
        for j in range(8):
            out[i + j] = dec[j] ^ prev_cipher[j]
        prev_cipher[:] = body[i:i + 8]
        prev_intermediate[:] = dec
    return bytes(out)


async def build_hello_packet(text, key, layout):
    data = text.encode("utf-8")
    if len(data) > 25:
        raise ValueError(f"Text is too long ({len(data)} bytes)")
    content = b"\x10\x00\x00\x00" + data + b"\x00" * (29 - 4 - len(data))
    k, v80 = await produce_xor_key(key)
    layout = await parse_layout(layout)
    padded = await build_padded(content)
    enc_body = await tea_cbc_encrypt(padded, key)
    header_bytes = await encode_header(layout, 1, 1, 0, 1, len(enc_body), k, v80)
    packet = bytearray([0x63, 0x00]) + header_bytes + enc_body
    packet[1] = await crc7_buff(0, packet[2:]) & 0x7F
    return bytes(packet).hex()


async def classify(frame):
    cmd = frame["cmd"]
    msg_name = MESSAGE_ID_TO_NAME.get(cmd, f"UNKNOWN_{cmd}")
    if msg_name == "UDP_HELLO":
        return "HELLO"
    if msg_name == "UDP_ACK":
        return "ACK"
    if msg_name == "UDP_PING":
        return "PING"
    if msg_name == "RUDP_JOIN_MATCH":
        return "JOIN_MATCH"
    if msg_name.startswith("RUDP_"):
        return msg_name
    if msg_name.startswith("UDP_"):
        return msg_name
    return "DATA"


async def build_packet(msg_key, layout, send_option, cmd, order_id, flags, content, key, encrypted=True):
    k = key[0]
    v80 = ((k << 8) | k) & 0xFFFF
    body = await tea_cbc_encrypt(await build_padded(content), key) if encrypted else content
    hdr = bytearray([msg_key, 0])
    for code in layout:
        value = {0: send_option, 1: cmd, 2: order_id, 3: flags, 4: len(body)}[code]
        if _FIELD_SIZES[code] == 1:
            hdr.append((value & 0xFF) ^ k)
        else:
            v = ((value & 0xFFFF) ^ v80) & 0xFFFF
            hdr.append(v & 0xFF)
            hdr.append((v >> 8) & 0xFF)
    packet = bytearray(hdr + body)
    packet[1] = await crc7_buff(0, bytes(packet[2:])) & 0x7F
    return bytes(packet)


async def layouts_from_mask(mask):
    ru = [int(c) for c in str(mask).strip()]
    nr = [c for c in ru if c != 2]
    return ru, nr


async def reply_for(frame, key, mask, ack_key=0x68, ping_key=0x6D, hello_key=0x5B, ack_style="short"):
    ru, nr = await layouts_from_mask(mask)
    typ = await classify(frame)
    if typ == "HELLO":
        if ack_style == "echo":
            content = frame["content"] if frame["content"] else b"\x10\x00\x00\x00"
            return typ, await build_packet(hello_key, nr, 1, 1, None, 1, content, key)
        return typ, await build_packet(ack_key, nr, 0, 2, None, 1, b"\x01\x00", key)
    if typ == "ACK":
        content = frame["content"] if frame["content"] else b"\x01\x00"
        return typ, await build_packet(ack_key, nr, 0, 2, None, 1, content, key)
    if typ == "PING":
        c = frame["content"]
        ping_body = c[:6] if len(c) >= 6 else (c + b"\x00" * (6 - len(c)))
        return typ, await build_packet(ping_key, nr, 0, 3, None, 0, ping_body, key, encrypted=False)
    if typ == "JOIN_MATCH":
        return typ, await build_packet(ack_key, nr, 0, 2, None, 1, b"\x02\x00", key)
    return typ, None


_PROC_T0 = time.monotonic()


async def keepalive_ping(sock, ip, port, key_bytes, mask, stop_event):
    nr = (await layouts_from_mask(mask))[1]
    ping_keys = [0x66, 0x6D, 0x69, 0x6C, 0x6B, 0x6E, 0x6F, 0x70]
    loop = asyncio.get_running_loop()
    i = 0
    while not stop_event.is_set():
        pk = ping_keys[i % len(ping_keys)]
        counter = (int((time.monotonic() - _PROC_T0) * 1000) + 120000) & 0xFFFFFFFF
        pkt = await build_packet(pk, nr, 0, 3, None, 0, struct.pack("<I", counter) + b"\x00\x00", key_bytes, encrypted=False)
        try:
            await loop.sock_sendto(sock, pkt, (ip, port))
        except Exception:
            pass
        i += 1
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=random.uniform(0.9, 1.3))
        except asyncio.TimeoutError:
            pass


async def try_header(buf, layout, k, v80):
    off = 2
    out = {}
    for code in layout:
        size = _FIELD_SIZES[code]
        if off + size > len(buf):
            return None
        out[_FIELD_NAMES[code]] = (buf[off] ^ k) if size == 1 else ((buf[off] | (buf[off + 1] << 8)) ^ v80) & 0xFFFF
        off += size
    out["headerLen"] = off
    return out


async def oicq_unpad(padded):
    if not padded or len(padded) < 8:
        return None
    if not all(padded[-1 - i] == 0 for i in range(7)):
        return None
    pad_len = padded[0] & 0x07
    s = 3 + pad_len
    e = len(padded) - 7
    return padded[s:e] if s < e else b""


async def decode_packet(packet, key, mask=None):
    return mp.decode_rudp_packet_sync(packet, key, mask)


# ============================================================
# play_game — UDP MATCH  (OB56 67-field join + immediate clean exit)
# ============================================================
async def play_game(server_ip_port, thunder, sharma, udp_key, match_code,
                    account_id, player_region, client_version, key, iv,
                    match_index: int,
                    match_id: int = 0,
                    mode_id: int = mp.CRAFTLAND_MODE_ID,
                    queue_id: int = mp.CRAFTLAND_QUEUE_ID,
                    map_code: str = "",
                    map_name: str = "",
                    client_version_code: str = mp.DEFAULT_CLIENT_VERSION_CODE,
                    use_ugc_sync: bool = True,
                    hello_suffix: Optional[str] = None,
                    account_data: Optional[Dict[str, Any]] = None):
    match_start_time = time.time()
    ping_task = None
    sock = None
    ping_stop = asyncio.Event()
    uid_str = str(account_id)
    completed_cleanly = False
    eff_hello_suffix = str(hello_suffix or random.randint(1000, 9999))

    try:
        ip, port = server_ip_port.split(":")
        port = int(port)
        resolved_ip = await resolve_host_cloudflare(ip)

        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        optimize_udp_socket(sock)
        sock.setblocking(False)

        udp_key_bytes = bytes.fromhex(udp_key)
        ru_layout, nr_layout = mp.layouts_from_mask_sync(match_code)
        hello_packet = await build_hello_packet(f"{account_id}_{eff_hello_suffix}", udp_key_bytes, match_code)
        await loop.sock_sendto(sock, bytes.fromhex(hello_packet), (resolved_ip, port))

        client_hello_acked = False
        server_hello_seen = False
        ugc_stage = 0
        ugc_stage_sent_at = 0.0
        join_sent = False
        join_confirmed = False
        join_match_received = False
        player_round_ended = False
        local_closed = False
        send_lock = asyncio.Lock()

        thunder_pkts = [bytes.fromhex(hp) for hp in (thunder or "").split("|") if hp.strip()]
        c2s_order_id = (len(thunder_pkts) + 3) if (use_ugc_sync and match_id) else max(3, len(thunder_pkts) + 1)
        exit_resent = False
        max_rx_order_id = -1
        last_acked_order_id = -1
        last_ack_sent_at = time.time()

        ping_task = asyncio.create_task(
            keepalive_ping(sock, resolved_ip, port, udp_key_bytes, match_code, ping_stop)
        )
        last_activity = time.time()
        MAX_IDLE_BEFORE_HELLO_RESEND = 7.0

        log_diag("NET", f"UID {uid_str} | Match #{match_index} UDP -> {server_ip_port}")

        async def send_cumulative_ack(force: bool = False):
            nonlocal last_acked_order_id, last_ack_sent_at
            if max_rx_order_id < 0 or max_rx_order_id <= last_acked_order_id:
                return
            now_t = time.time()
            if not force and (now_t - last_ack_sent_at) < 0.35:
                return
            try:
                ack_pkt = mp.build_rudp_ack_packet(max_rx_order_id + 1, nr_layout, udp_key_bytes)
                await loop.sock_sendto(sock, ack_pkt, (resolved_ip, port))
                last_acked_order_id = max_rx_order_id
                last_ack_sent_at = now_t
            except Exception:
                pass

        async def send_ugc_stage(stage: int):
            nonlocal ugc_stage, ugc_stage_sent_at
            body = mp.build_rudp_ugc_res_sync(stage, int(account_id), int(match_id))
            flags = 1 if stage == 1 else 5
            order_id = 0 if stage == 1 else 1
            extra = b"\x02\x00\x00" if flags == 5 else b""
            pkt = mp.build_rudp_packet_sync(
                0x60 if stage == 1 else 0x5F,
                ru_layout,
                2,
                3043,
                order_id,
                flags,
                body,
                udp_key_bytes,
                encrypted=True,
                extra_hdr=extra,
            )
            await loop.sock_sendto(sock, pkt, (resolved_ip, port))
            ugc_stage = stage
            ugc_stage_sent_at = time.time()

        async def send_join_match_post():
            nonlocal join_sent, ugc_stage
            if join_sent:
                return
            async with send_lock:
                if join_sent:
                    return
                try:
                    if use_ugc_sync and match_id:
                        if ugc_stage == 0:
                            await send_ugc_stage(1)
                            return
                        if ugc_stage == 1:
                            if (time.time() - ugc_stage_sent_at) < 0.08:
                                return
                            await send_ugc_stage(2)
                            return
                        if ugc_stage == 2 and (time.time() - ugc_stage_sent_at) < 0.08:
                            return
                        ack4 = mp.build_rudp_packet_sync(0x67, nr_layout, 0, 2, None, 1, b"\x04\x00", udp_key_bytes)
                        await loop.sock_sendto(sock, ack4, (resolved_ip, port))
                        ugc_stage = 3

                    if HUMAN_MODE:
                        await human_delay(base=0.05, variance=0.02)
                    if thunder_pkts:
                        for tpkt in thunder_pkts:
                            await loop.sock_sendto(sock, tpkt, (resolved_ip, port))
                            await asyncio.sleep(0.02)
                        await send_cumulative_ack(force=True)
                        await asyncio.sleep(0.02)
                    if sharma:
                        await loop.sock_sendto(sock, bytes.fromhex(sharma), (resolved_ip, port))
                    join_sent = True
                    log_match(f"UID {uid_str} | Match #{match_index} In-Game ({server_ip_port})")
                except Exception as e:
                    log_err(f"[MATCH #{match_index}] send error: {e}")

        last_game_activity = time.time()
        round_end_armed_at = None
        join_confirmed_at: Optional[float] = None
        exit_requested_at: Optional[float] = None
        exit_confirmed = False
        captured_empty_cipher: Optional[bytes] = None
        eff_hold_sec = (
            FAST_EXIT_HOLD_SEC + random.uniform(0.2, 0.8)
            if FAST_EXIT_HOLD_SEC >= 0.5
            else FAST_EXIT_HOLD_SEC
        )

        def _build_quit_191_packet(oid: int) -> bytes:
            """Use captured session-keyed empty ciphertext when available so server confirms cmd=192 immediately."""
            if captured_empty_cipher is not None:
                return mp.build_rudp_raw_body_packet(
                    oid, ru_layout, mp.CMD_RUDP_PLAYER_QUIT_REQ, captured_empty_cipher, udp_key_bytes, msg_key=0x5E
                )
            return mp.build_rudp_player_quit_req_packet(oid, ru_layout, udp_key_bytes, reason=1)

        async def _send_fast_exit():
            nonlocal c2s_order_id, exit_requested_at
            if exit_requested_at is not None:
                return
            await send_cumulative_ack(force=True)
            if captured_empty_cipher is not None:
                try:
                    qpkt = _build_quit_191_packet(c2s_order_id)
                    c2s_order_id += 1
                    await loop.sock_sendto(sock, qpkt, (resolved_ip, port))
                except Exception:
                    pass
                exit_requested_at = time.time()
                log_diag("MATCH", f"UID {uid_str} | Match #{match_index} real quit request (cmd=191) sent")
            else:
                for pkt_builder in (
                    lambda oid: mp.build_rudp_quit_feedback_packet(oid, ru_layout, udp_key_bytes, feedback_id=1),
                    _build_quit_191_packet,
                ):
                    try:
                        qpkt = pkt_builder(c2s_order_id)
                        c2s_order_id += 1
                        await loop.sock_sendto(sock, qpkt, (resolved_ip, port))
                    except Exception:
                        pass
                exit_requested_at = time.time()
                log_diag("MATCH", f"UID {uid_str} | Match #{match_index} quit sequence (771 + 191) sent")

        async def _finish_exit(reason_tag: str):
            nonlocal c2s_order_id, completed_cleanly, local_closed, exit_confirmed
            if reason_tag == "timeout_fallback":
                try:
                    fallback_pkt = mp.build_rudp_packet_sync(
                        0x5E, ru_layout, 2, mp.CMD_RUDP_PLAYER_QUIT, c2s_order_id, 1,
                        mp.encode_protobuf_fields({1: int(account_id)}), udp_key_bytes
                    )
                    c2s_order_id += 1
                    await loop.sock_sendto(sock, fallback_pkt, (resolved_ip, port))
                except Exception:
                    pass
            await send_cumulative_ack(force=True)
            exit_confirmed = True
            completed_cleanly = True
            local_closed = True
            log_match(f"UID {uid_str} | Match #{match_index} exited cleanly ({reason_tag})")

        async def _maybe_resend_quit(now_ts: float):
            nonlocal c2s_order_id, exit_resent
            if exit_requested_at is not None and not exit_resent and (now_ts - exit_requested_at) >= 1.2:
                exit_resent = True
                try:
                    await send_cumulative_ack(force=True)
                    rq_pkt = _build_quit_191_packet(c2s_order_id)
                    c2s_order_id += 1
                    await loop.sock_sendto(sock, rq_pkt, (resolved_ip, port))
                except Exception:
                    pass

        while not local_closed:
            now = time.time()
            if now - match_start_time > MAX_MATCH_DURATION:
                log_warn(f"UID {uid_str} | Match #{match_index} max duration ({MAX_MATCH_DURATION}s)")
                completed_cleanly = True
                break

            if (
                FAST_MATCH_EXIT
                and join_confirmed_at is not None
                and exit_requested_at is None
                and (now - join_confirmed_at) >= eff_hold_sec
            ):
                await _send_fast_exit()
                continue

            await _maybe_resend_quit(now)

            if exit_requested_at is not None and (now - exit_requested_at) >= EXIT_CONFIRM_TIMEOUT:
                await _finish_exit("timeout_fallback")
                break

            if round_end_armed_at is not None and (now - round_end_armed_at) >= FAST_IDLE_TIMEOUT:
                await send_cumulative_ack(force=True)
                completed_cleanly = True
                local_closed = True
                break

            try:
                response, server_addr = await asyncio.wait_for(
                    loop.sock_recvfrom(sock, 65535), timeout=0.5
                )
                if response:
                    last_activity = time.time()
                    frame = await decode_packet(response, udp_key_bytes, match_code)
                    if frame:
                        cmd = frame["cmd"]
                        if cmd in (753, 816, 1700) and captured_empty_cipher is None:
                            rb = frame.get("rawBody")
                            if isinstance(rb, (bytes, bytearray)) and len(rb) == 16:
                                captured_empty_cipher = bytes(rb)
                        ptype = await classify(frame)
                        rx_ord = frame.get("orderId")
                        if rx_ord is not None and int(rx_ord) > max_rx_order_id:
                            max_rx_order_id = int(rx_ord)

                        if cmd not in (0, 1, 2) and ptype not in ("PING", "ACK"):
                            last_game_activity = time.time()

                        if cmd in (
                            mp.CMD_RUDP_PLAYER_QUIT_RES,
                            mp.CMD_UDP_BYEBYE,
                            mp.CMD_RUDP_MATCH_END,
                            407, 464, 861, 1259,
                        ):
                            await _finish_exit(f"cmd={cmd}")
                            continue

                        if cmd == mp.CMD_RUDP_UGC_SYNC_SCORE:
                            await send_cumulative_ack(force=True)
                            continue

                        if cmd == 107:
                            player_round_ended = True
                            await send_cumulative_ack()
                            if round_end_armed_at is None:
                                round_end_armed_at = time.time()
                            continue

                        if cmd in (415, 718):
                            await send_cumulative_ack()
                            if round_end_armed_at is None:
                                round_end_armed_at = time.time()
                            continue

                        if cmd in (144, 145):
                            # Only cumulative RUDP ACK here; CF OB56 does not send C2S 146 on initial 144,
                            # and injecting a udp_key-encrypted 146 stalls the C2S RUDP orderId before cmd=191.
                            await send_cumulative_ack(force=True)
                            continue

                        if cmd == 101:
                            join_confirmed = True
                            try:
                                ack101 = mp.build_rudp_packet_sync(
                                    0x68, nr_layout, 0, 2, None, 1, b"\x01\x00", udp_key_bytes
                                )
                                await loop.sock_sendto(sock, ack101, server_addr)
                            except Exception:
                                pass
                            await send_cumulative_ack(force=True)
                            continue

                        if cmd in (130, 110):
                            join_confirmed = True
                            if join_confirmed_at is None:
                                join_confirmed_at = time.time()
                            await send_cumulative_ack(force=True)
                            continue

                        if cmd in (3044, 3045) and ugc_stage in (1, 2):
                            if ugc_stage == 1:
                                await send_ugc_stage(2)
                            elif ugc_stage == 2:
                                ugc_stage = 3
                                await send_join_match_post()
                            continue

                        if ptype == "HELLO":
                            server_hello_seen = True
                            typ, reply = await reply_for(
                                frame, udp_key_bytes, match_code, ack_style="short"
                            )
                            if reply:
                                await loop.sock_sendto(sock, reply, server_addr)
                            if client_hello_acked and not join_sent:
                                await send_join_match_post()
                        elif ptype == "ACK":
                            if not client_hello_acked:
                                client_hello_acked = True
                                if server_hello_seen and not join_sent:
                                    await send_join_match_post()
                        elif ptype == "PING":
                            typ, reply = await reply_for(frame, udp_key_bytes, match_code)
                            if reply:
                                await loop.sock_sendto(sock, reply, server_addr)
                        elif ptype == "JOIN_MATCH" and not join_match_received:
                            join_confirmed = True
                            if join_confirmed_at is None:
                                join_confirmed_at = time.time()
                            typ, reply = await reply_for(frame, udp_key_bytes, match_code)
                            if reply:
                                await loop.sock_sendto(sock, reply, server_addr)
                                join_match_received = True
                        else:
                            await send_cumulative_ack()
            except asyncio.TimeoutError:
                now = time.time()
                await send_cumulative_ack()
                if (
                    FAST_MATCH_EXIT
                    and join_confirmed_at is not None
                    and exit_requested_at is None
                    and (now - join_confirmed_at) >= eff_hold_sec
                ):
                    await _send_fast_exit()
                    continue

                await _maybe_resend_quit(now)

                if exit_requested_at is not None and (now - exit_requested_at) >= EXIT_CONFIRM_TIMEOUT:
                    await _finish_exit("timeout_fallback")
                    break

                if round_end_armed_at is not None and (now - round_end_armed_at) >= FAST_IDLE_TIMEOUT:
                    completed_cleanly = True
                    break

                if (client_hello_acked or server_hello_seen) and not join_sent:
                    if server_hello_seen or (now - match_start_time) > 0.3:
                        await send_join_match_post()
                elif not client_hello_acked and not server_hello_seen:
                    if (now - last_activity) > MAX_IDLE_BEFORE_HELLO_RESEND:
                        try:
                            pkt = await build_hello_packet(
                                f"{account_id}_{eff_hello_suffix}", udp_key_bytes, match_code
                            )
                            await loop.sock_sendto(sock, bytes.fromhex(pkt), (resolved_ip, port))
                        except Exception:
                            pass
                        last_activity = now
                    if (now - match_start_time) > 20.0:
                        log_warn(f"UID {uid_str} | Handshake timeout on match #{match_index}")
                        break
                elif join_sent:
                    idle_cutoff = FAST_IDLE_TIMEOUT if player_round_ended else MATCH_IDLE_TIMEOUT
                    if (now - last_game_activity) > idle_cutoff:
                        if join_confirmed:
                            completed_cleanly = True
                        break
                continue
            except BlockingIOError:
                await asyncio.sleep(0.02)
            except OSError:
                await asyncio.sleep(0.2)
                continue
            except Exception:
                await asyncio.sleep(0.2)
                continue

            if (client_hello_acked and server_hello_seen) and not join_sent:
                await send_join_match_post()

        if completed_cleanly and map_code and account_data:
            try:
                await asyncio.sleep(random.uniform(0.6, 1.2))
                await send_craftland_map_like(
                    map_code,
                    account_data=account_data,
                    match_id=match_id,
                    queue_id=queue_id,
                )
            except Exception:
                pass

        match_dur = max(0.1, time.time() - match_start_time)
        return f"match #{match_index} {'finished' if completed_cleanly else 'ended'} map={map_code} duration={match_dur:.1f}s"
    except Exception as e:
        log_err(f"[MATCH #{match_index}] error: {e}")
        return f"match #{match_index} error map={map_code}"
    finally:
        if completed_cleanly:
            try:
                bot_state.increment_match(uid_str)
            except Exception:
                pass
        ping_stop.set()
        if ping_task:
            ping_task.cancel()
            try:
                await ping_task
            except asyncio.CancelledError:
                pass
        if sock:
            try:
                sock.close()
            except Exception:
                pass
        remaining = await _dec_match(uid_str)
        try:
            bot_state.update_status(uid_str, "IN_MATCH" if remaining > 0 else "ONLINE", remaining)
        except Exception:
            pass


# ============================================================
# functional_lone_wolf / Craftland Matchmaking — TCP + Match handler
# ============================================================
async def functional_lone_wolf(addrs, starter_packet, account_region, client_version,
                                key, iv, account_id="", account_data=None,
                                max_reconnects=10):
    reconnects = 0
    ip, port = addrs.split(":")
    play_matches: List[asyncio.Task] = []
    task_map_codes: Dict[asyncio.Task, str] = {}
    searching_map_code: Optional[str] = None
    uid_str = str(account_id)
    consecutive_parse_failures = 0

    def _active_in_flight() -> set:
        maps = {code for code in task_map_codes.values() if code}
        if searching_map_code:
            maps.add(searching_map_code)
        return maps

    tracker = ct.CraftlandProgressTracker()
    valid_maps, invalid_maps = ct.audit_configured_maps(config.MAP_CODES)

    # Pre-check: if account already finished all 20 unique maps, exit immediately!
    if tracker.is_account_completed(uid_str, total_required=config.TOTAL_MATCHES):
        prog = tracker.get_account_progress(uid_str)
        done_cnt = len(prog.get("completed_maps", []))
        log_ok(f"[CRAFTLAND 20-MAPS] UID {uid_str} already completed {done_cnt}/{config.TOTAL_MATCHES} maps! Cleanly exiting.")
        try:
            bot_state.update_status(uid_str, "COMPLETED (20/20)")
        except Exception:
            pass
        return

    def _process_finished_matches() -> None:
        finished_tasks = [m for m in play_matches if m.done()]
        for finished_task in finished_tasks:
            done_code = task_map_codes.pop(finished_task, "")
            try:
                result = finished_task.result()
                if not done_code and isinstance(result, str):
                    m_code = re.search(r"map=([^\s]+)", result)
                    if m_code:
                        done_code = m_code.group(1).strip()
                if not done_code:
                    done_code = map_code
                if isinstance(result, str) and "finished" in result and done_code:
                    dur_str = ""
                    m_dur = re.search(r"duration=([^\s]+)", result)
                    if m_dur:
                        dur_str = f" in {m_dur.group(1)}"
                    is_all_done = tracker.record_map_completed(
                        uid=uid_str,
                        map_code=done_code,
                        map_name=map_name,
                        account_creds=current_account_data,
                        total_required=config.TOTAL_MATCHES,
                    )
                    prog = tracker.get_account_progress(uid_str)
                    done_cnt = len({ct.normalize_map_code(c).split("#")[0] for c in prog.get("completed_maps", []) if c})
                    pct = (done_cnt / config.TOTAL_MATCHES) * 100.0
                    bar_w = 16
                    filled = int(bar_w * done_cnt // config.TOTAL_MATCHES)
                    bar = "█" * filled + "░" * (bar_w - filled)
                    log_ok(f"UID: {uid_str} | Match #{done_cnt}/{config.TOTAL_MATCHES} Done{dur_str} [{bar}] {pct:.0f}%")
                    if is_all_done:
                        log_ok(f"★ COMPLETED 20/20 ★ UID: {uid_str} finished all {config.TOTAL_MATCHES} distinct maps! -> Saved to success.json")
                        try:
                            bot_state.update_status(uid_str, "COMPLETED (20/20)")
                        except Exception:
                            pass
            except Exception as e:
                log_err(f"Finished match processing error: {e}")
        play_matches[:] = [m for m in play_matches if not m.done()]
        if uid_str in _account_bg_tasks:
            rem_bg = [t for t in _account_bg_tasks[uid_str] if not t.done()]
            if rem_bg:
                _account_bg_tasks[uid_str] = rem_bg
            else:
                _account_bg_tasks.pop(uid_str, None)

    current_token = starter_packet
    current_key = key
    current_iv = iv
    current_account_data = account_data

    forced_region = str(account_region or FORCE_REGION).strip().upper() or FORCE_REGION
    mode_id = int(
        (account_data or {}).get("mode_id")
        or os.environ.get("CRAFTLAND_MODE_ID")
        or mp.CRAFTLAND_MODE_ID
    )
    queue_id = int(
        (account_data or {}).get("queue_id")
        or os.environ.get("CRAFTLAND_QUEUE_ID")
        or mp.CRAFTLAND_QUEUE_ID
    )
    map_code = str(
        (account_data or {}).get("map_code")
        or os.environ.get("CRAFTLAND_MAP_CODE")
        or ""
    )
    map_name = str(
        (account_data or {}).get("map_name")
        or os.environ.get("CRAFTLAND_MAP_NAME")
        or ""
    )
    client_version_code = str(
        (account_data or {}).get("client_version_code") or mp.DEFAULT_CLIENT_VERSION_CODE
    )
    acct_mask = mp.redact_account_id(uid_str)

    consecutive_tcp_closed = 0
    try:
        while True:
            _process_finished_matches()

            if tracker.is_account_completed(uid_str, total_required=config.TOTAL_MATCHES):
                if play_matches:
                    log_info(f"UID {uid_str}: Finalizing {len(play_matches)} in-flight matches before completion...")
                    await asyncio.gather(*play_matches, return_exceptions=True)
                    _process_finished_matches()
                try:
                    bot_state.update_status(uid_str, "COMPLETED (20/20)")
                except Exception:
                    pass
                break

            # Parallel match control: if limit > 0 and reached, await first completed before next search
            if MAX_CONCURRENT_MATCHES > 0 and len(play_matches) >= MAX_CONCURRENT_MATCHES:
                done, _ = await asyncio.wait(play_matches, return_when=asyncio.FIRST_COMPLETED)
                _process_finished_matches()
                continue

            writer = None
            try:
                if current_account_data and current_account_data.get('auth_type') in ('guest', 'token'):
                    fresh = None
                    if current_account_data.get('auth_type') == 'guest' and current_account_data.get('auth_uid'):
                        fresh = cache_get(str(current_account_data['auth_uid']))
                    elif current_account_data.get('auth_type') == 'token' and current_account_data.get('auth_token'):
                        fresh = cache_get(f"tok_{current_account_data['auth_token'][:20]}")

                    if fresh:
                        current_account_data = fresh
                        current_key = fresh['aes_ak']
                        current_iv = fresh['iv_i']
                        current_token = await build_tcp_startup_packet(
                            fresh['account_id'],
                            fresh['token'],
                            fresh['server_time'],
                            current_key,
                            current_iv,
                            region=forced_region,
                            typ='OnLine'
                        )
                    else:
                        log_warn(f"Cache miss for {uid_str} - re-login needed")
                        try:
                            if current_account_data.get('auth_uid'):
                                cache_invalidate(str(current_account_data['auth_uid']))
                            if current_account_data.get('auth_token'):
                                cache_invalidate(f"tok_{current_account_data['auth_token'][:20]}")
                        except Exception:
                            pass
                        raise ConnectionError("Cache expired, triggering fresh login")

                resolved_ip = await resolve_host_cloudflare(ip)
                reader, writer = await asyncio.open_connection(resolved_ip, int(port))

                raw_sock = writer.get_extra_info('socket')
                if raw_sock:
                    optimize_tcp_socket(raw_sock)

                log_diag("TCP", f"Connection established | acct={acct_mask} region={forced_region}")
                writer.write(bytes.fromhex(current_token))
                await writer.drain()
                log_diag("AUTH", f"Gateway 0x8D authentication transmitted | acct={acct_mask}")

                try:
                    init_ka = await send_keep_alive(forced_region)
                    if init_ka and writer and not writer.is_closing():
                        writer.write(init_ka)
                        await asyncio.wait_for(writer.drain(), timeout=3)
                except Exception:
                    pass

                log_net(f"TCP connected | UID: {uid_str} | Region: {forced_region}")
                reconnects = 0
                frame_buf = mp.LobbyFrameBuffer()
                sm = mp.MatchmakingStateMachine(
                    account_id=int(account_id) if str(account_id).isdigit() else None,
                    expected_map_code=map_code,
                    expected_map_name=map_name,
                )
                sm.mark_connected()
                log_diag("STATE", f"Current matchmaking state={sm.state} | acct={acct_mask}")

                try:
                    await send_profile_sync(forced_region, account_id, writer, current_key, current_iv)
                    await send_catalog_sync(forced_region, account_id, writer, current_key, current_iv)
                    log_diag("LOBBY", f"Profile (0x03) & Catalog (0x0e) sync requests transmitted | acct={acct_mask}")
                except Exception as e:
                    log_diag("ERROR", f"Exact failure stage=INIT_SYNC error={e}")

                log_diag("TCP", f"Receive loop active | acct={acct_mask} mode={mode_id} queue={queue_id}")
                last_keepalive = asyncio.get_running_loop().time()
                last_activity_time = asyncio.get_running_loop().time()
                no_response_count = 0
                pong_seen_since_search = False
                search_in_flight = False
                search_slot_acquired = False
                next_search_allowed_at = asyncio.get_running_loop().time() + 0.5
                consecutive_64_rejects = 0
                consecutive_47_rejects = 0
                map_search_timeouts: Dict[str, int] = {}
                map_ack_timeouts: Dict[str, int] = {}

                async def acquire_search_slot():
                    nonlocal search_slot_acquired
                    if not search_slot_acquired:
                        await _MATCHMAKING_SEMAPHORE.acquire()
                        search_slot_acquired = True

                def release_search_slot():
                    nonlocal search_slot_acquired
                    if search_slot_acquired:
                        search_slot_acquired = False
                        try:
                            _MATCHMAKING_SEMAPHORE.release()
                        except ValueError:
                            pass

                awaiting_inflight = False

                async def send_start_match():
                    nonlocal pong_seen_since_search, search_in_flight, map_code, searching_map_code, awaiting_inflight
                    if search_in_flight or not sm.can_send_search(asyncio.get_running_loop().time()):
                        return
                    search_in_flight = True
                    try:
                        next_map_info = tracker.get_next_unplayed_map(
                            uid_str, valid_maps, total_required=config.TOTAL_MATCHES, exclude_maps=_active_in_flight()
                        )
                        if not next_map_info:
                            prog = tracker.get_account_progress(uid_str)
                            done_cnt = len({ct.normalize_map_code(c).split("#")[0] for c in prog.get("completed_maps", []) if c})
                            if done_cnt >= config.TOTAL_MATCHES:
                                log_ok(f"★ COMPLETED 20/20 ★ UID: {uid_str} finished all {config.TOTAL_MATCHES} distinct maps! -> Saved to success.json")
                                tracker.save_success_account(uid_str, current_account_data, total_required=config.TOTAL_MATCHES)
                                try:
                                    bot_state.update_status(uid_str, "COMPLETED (20/20)")
                                except Exception:
                                    pass
                            elif play_matches:
                                awaiting_inflight = True
                            else:
                                log_ok(f"[CRAFTLAND 20-MAPS] UID {uid_str}: Distinct maps completed: {done_cnt}/{config.TOTAL_MATCHES}")
                            sm.mark_match_finished()
                            release_search_slot()
                            return

                        # Acquire matchmaking slot so active searches rotate fairly across 100-1000 accounts
                        await acquire_search_slot()

                        map_code = next_map_info["clean_code"]
                        searching_map_code = map_code
                        map_cluster = next_map_info.get("cluster", "")
                        map_idx = next_map_info.get("index", 1)
                        sm.expected_map_code = map_code
                        pong_seen_since_search = False
                        prev_state = sm.state

                        prog = tracker.get_account_progress(uid_str)
                        curr_done = len({ct.normalize_map_code(c).split("#")[0] for c in prog.get("completed_maps", []) if c})
                        log_match(
                            f"UID: {uid_str} | Match #{curr_done + 1}/{config.TOTAL_MATCHES} -> "
                            f"Searching Map #{map_idx}: {map_code[:12]}... ({map_cluster})"
                        )

                        await start_craftland_matchmaking(
                            forced_region,
                            client_version,
                            writer,
                            current_key,
                            current_iv,
                            account_id=int(account_id) if str(account_id).isdigit() else None,
                            mode_id=mode_id,
                            queue_id=queue_id,
                            map_code=map_code,
                            map_name=map_name,
                        )
                        sm.mark_searching(asyncio.get_running_loop().time())
                        log_diag("STATE", f"Transition {prev_state} -> {sm.state} | acct={acct_mask}")
                        active = await _get_match_count(uid_str)
                        try:
                            bot_state.update_status(uid_str, "SEARCHING", active)
                        except Exception:
                            pass
                    except Exception as e:
                        release_search_slot()
                        searching_map_code = None
                        log_diag("ERROR", f"Exact failure stage=SEND_SEARCH error={e}")
                        log_err(f"StartMatch error: {e}")
                    finally:
                        search_in_flight = False

                dispatched_for_parallel = False

                while True:
                    prev_active = len(play_matches)
                    _process_finished_matches()
                    active_count = await _get_match_count(uid_str)

                    match_just_finished = (prev_active > 0 and len(play_matches) == 0)
                    if match_just_finished or (len(play_matches) == 0 and active_count == 0 and sm.state in (mp.STATE_IN_MATCH, mp.STATE_MATCH_DISPATCHED, mp.STATE_COUNTDOWN, mp.STATE_ROOM_PREPARED)):
                        sm.mark_match_finished()
                        next_search_allowed_at = asyncio.get_running_loop().time() + NEW_MATCH_DELAY
                        if tracker.is_account_completed(uid_str, total_required=config.TOTAL_MATCHES):
                            break

                    if active_count > 0:
                        status_lbl = "IN_MATCH"
                    elif sm.state in (mp.STATE_SEARCHING, mp.STATE_QUEUED, mp.STATE_ROOM_PREPARED, mp.STATE_COUNTDOWN):
                        status_lbl = sm.state
                    else:
                        status_lbl = "ONLINE"
                    try:
                        bot_state.update_status(uid_str, status_lbl, active_count)
                    except Exception:
                        pass

                    now = asyncio.get_running_loop().time()
                    ka_step = max(1.5, KEEPALIVE_INTERVAL + random.uniform(-0.3, 0.3))
                    if now - last_keepalive >= ka_step:
                        try:
                            ka = await send_keep_alive(forced_region)
                            if ka and writer and not writer.is_closing():
                                writer.write(ka)
                                await writer.drain()
                            last_keepalive = now
                        except Exception:
                            log_diag("ERROR", f"Exact failure stage=KEEPALIVE_SEND reason=TCP_WRITE_FAILED | acct={acct_mask}")
                            raise ConnectionError("Keepalive send failed")

                    search_interval = (
                        random.uniform(START_MATCH_INTERVAL_MIN, START_MATCH_INTERVAL_MAX)
                        if HUMAN_MODE else START_MATCH_INTERVAL
                    )
                    if sm.is_ack_timed_out(now, ACK_TIMEOUT):
                        release_search_slot()
                        curr_map = sm.expected_map_code or map_code
                        searching_map_code = None
                        map_ack_timeouts[curr_map] = map_ack_timeouts.get(curr_map, 0) + 1
                        reason = "KEEPALIVE_PONG_ONLY" if pong_seen_since_search else "NO_BYTES_RECEIVED"
                        log_diag(
                            "ERROR",
                            f"Exact failure stage=MATCHMAKING_ACK | reason={reason} "
                            f"(no 0x0e response within {ACK_TIMEOUT}s) | pending_buf={frame_buf.pending_bytes()}B | acct={acct_mask}",
                        )
                        prev = sm.state
                        log_warn(f"UID: {uid_str} | Map '{curr_map[:12]}...' ACK timed out -> retrying map")
                        map_ack_timeouts[curr_map] = 0
                        sm.mark_connected()
                        next_search_allowed_at = now + NEW_MATCH_DELAY
                        log_diag("STATE", f"Transition {prev} -> {sm.state} (retry after {NEW_MATCH_DELAY}s) | acct={acct_mask}")
                    elif sm.is_search_timed_out(now, SEARCH_TIMEOUT):
                        release_search_slot()
                        curr_map = sm.expected_map_code or map_code
                        searching_map_code = None
                        map_search_timeouts[curr_map] = map_search_timeouts.get(curr_map, 0) + 1
                        log_diag(
                            "STATE",
                            f"Search timeout in {sm.state} ({SEARCH_TIMEOUT}s) | cancelling queue (0x0f) | acct={acct_mask}",
                        )
                        try:
                            await send_cancel_queue(forced_region, writer, current_key, current_iv)
                        except Exception:
                            pass
                        log_warn(f"UID: {uid_str} | Map '{curr_map[:12]}...' search timed out ({SEARCH_TIMEOUT:.0f}s) -> rotating to next map")
                        map_search_timeouts[curr_map] = 0
                        sm.mark_connected()
                        next_search_allowed_at = now + NEW_MATCH_DELAY

                    # Inactivity & queue watchdog (prevents accounts getting stuck indefinitely)
                    if sm.state in (mp.STATE_SEARCHING, mp.STATE_QUEUED):
                        ref_t = sm.last_queue_ack_at or sm.last_search_sent_at
                        if ref_t > 0 and (now - ref_t) >= SEARCH_TIMEOUT:
                            release_search_slot()
                            searching_map_code = None
                            try:
                                await send_cancel_queue(forced_region, writer, current_key, current_iv)
                            except Exception:
                                pass
                            log_warn(f"UID: {uid_str} | Queue wait ({SEARCH_TIMEOUT:.0f}s) -> rotating to next map")
                            sm.mark_connected()
                            next_search_allowed_at = now + NEW_MATCH_DELAY

                    if (now - last_activity_time) >= 90.0 and active_count == 0:
                        release_search_slot()
                        log_warn(f"UID: {uid_str} | Gateway idle watchdog (90s) -> reconnecting session")
                        raise ConnectionError("Gateway idle watchdog timeout")

                    if ((MAX_CONCURRENT_MATCHES <= 0 or active_count < MAX_CONCURRENT_MATCHES)
                            and now >= next_search_allowed_at
                            and sm.can_send_search(now, search_interval)):
                        await send_start_match()
                        if awaiting_inflight and play_matches:
                            if writer and not writer.is_closing():
                                try:
                                    writer.close()
                                    await writer.wait_closed()
                                except Exception:
                                    pass
                            writer = None
                            log_info(f"UID: {uid_str} | Final {len(play_matches)} map(s) running in parallel — awaiting completion...")
                            await asyncio.wait(play_matches, return_when=asyncio.FIRST_COMPLETED)
                            _process_finished_matches()
                            break

                    try:
                        data = await asyncio.wait_for(reader.read(8192), timeout=0.5)
                    except asyncio.TimeoutError:
                        no_response_count += 1
                        if no_response_count > 120:
                            log_diag("ERROR", f"Exact failure stage=TCP_READ reason=NO_BYTES_RECEIVED_60S | acct={acct_mask}")
                            log_warn(f"Gateway silent ({uid_str}). Reconnecting...")
                            raise ConnectionError("Gateway idle timeout")
                        continue

                    if not data:
                        log_diag("ERROR", f"Exact failure stage=TCP_READ reason=TCP_CLOSED | acct={acct_mask}")
                        raise ConnectionError("Connection closed by server")

                    consecutive_tcp_closed = 0
                    no_response_count = 0
                    last_activity_time = now
                    frames = frame_buf.feed(data)
                    if not frames and frame_buf.pending_bytes() > 0:
                        log_diag("TCP", f"Incoming partial TCP segment len={len(data)}B (buffered={frame_buf.pending_bytes()}B)")
                    for frame in frames:
                        pb = frame.get("pb")
                        sub4 = mp.pb_get(pb, 4) if isinstance(pb, dict) else None
                        f3 = mp.pb_get(pb, 3) if isinstance(pb, dict) else None
                        prev_state = sm.state
                        res = sm.on_frame(frame)
                        if not res:
                            continue

                        if res.event == "PONG":
                            pong_seen_since_search = True
                            continue

                        log_diag(
                            "TCP",
                            f"Incoming frame received | cmd=0x{int(frame.get('cmd', 0)):02x} "
                            f"len={frame.get('length', 0)}B sub4={sub4} status_f3={f3}",
                        )
                        if res.event == "DECODE_FAILED":
                            log_diag("ERROR", f"Exact failure stage=FRAME_DECODE reason=DECODE_FAILED | {res.message}")
                            continue
                        if res.event == "UNSUPPORTED_RESPONSE":
                            log_diag("SERVER", f"Response classification=UNSUPPORTED_RESPONSE | {res.message}")
                            continue

                        log_diag(
                            "DECODE",
                            f"Frame parsed | cmd=0x{int(frame.get('cmd', 0)):02x} event={res.event} status={res.status_code}",
                        )
                        if sm.state != prev_state:
                            log_diag("STATE", f"Transition {prev_state} -> {sm.state} | acct={acct_mask}")

                        if res.event == "ROOM_CATALOG_SYNC":
                            log_diag("LOBBY", f"Catalog synchronization received | len={frame.get('length', 0)}B")
                        elif res.event == "MODES_SCHEDULE_SYNC":
                            log_diag("LOBBY", f"Profile & modes schedule sync received | len={frame.get('length', 0)}B")
                        elif res.event == "LOBBY_RPC_SYNC" or res.event == "TELEMETRY_ACK":
                            pass
                        elif res.event == "SECURITY_CHALLENGE":
                            # Do NOT transmit stale foreign OB55 _ANTICHEAT_0X28_PAYLOAD blobs (causes instant replay ban)
                            log_diag("SERVER", f"Security challenge observed (skipping stale 0x28 blob) | {res.message}")
                        elif res.event == "SESSION_KICKED":
                            release_search_slot()
                            searching_map_code = None
                            log_err(f"UID: {uid_str} | {res.message} -> refreshing login/checking ban status")
                            try:
                                if current_account_data:
                                    if current_account_data.get('auth_uid'):
                                        cache_invalidate(str(current_account_data['auth_uid']))
                                    if current_account_data.get('auth_token'):
                                        cache_invalidate(f"tok_{current_account_data['auth_token'][:20]}")
                                cache_invalidate(uid_str)
                            except Exception:
                                pass
                            raise ConnectionError("Cache expired: gateway session kicked (0x0b sub=11)")
                        elif res.event == "QUEUE_JOINED":
                            consecutive_47_rejects = 0
                            consecutive_64_rejects = 0
                            sm.mark_queued(asyncio.get_running_loop().time())
                            log_diag("SERVER", f"Response classification=QUEUE_JOINED | {res.message}")
                        elif res.event in ("QUEUE_REJECTED", "PROFILE_REJECTED", "QUEUE_CANCEL_REJECTED"):
                            release_search_slot()
                            searching_map_code = None
                            log_diag("SERVER", f"Server rejected queue status_code={res.status_code} | {res.message}")
                            sm.mark_connected()
                            if res.status_code == 47:
                                consecutive_64_rejects = 0
                                consecutive_47_rejects += 1
                                if play_matches:
                                    log_warn(f"UID: {uid_str} | Code 47 (active match on server) — waiting for match completion")
                                    if writer and not writer.is_closing():
                                        try:
                                            writer.close()
                                            await writer.wait_closed()
                                        except Exception:
                                            pass
                                    writer = None
                                    await asyncio.wait(play_matches, return_when=asyncio.FIRST_COMPLETED)
                                    _process_finished_matches()
                                    dispatched_for_parallel = True
                                    break
                                backoff_47 = min(15.0, 3.0 + consecutive_47_rejects * 2.0)
                            elif res.status_code == 64:
                                consecutive_47_rejects = 0
                                consecutive_64_rejects += 1
                                backoff_47 = min(15.0, max(5.0, NEW_MATCH_DELAY) + consecutive_64_rejects * 2.0)
                            else:
                                consecutive_47_rejects = 0
                                consecutive_64_rejects = 0
                                backoff_47 = NEW_MATCH_DELAY
                            log_warn(f"UID: {uid_str} | Server rejected queue (code {res.status_code}) — retry in {backoff_47:.0f}s")
                            next_search_allowed_at = asyncio.get_running_loop().time() + backoff_47
                        elif res.event == "QUEUE_CANCELLED":
                            release_search_slot()
                            log_diag("SERVER", f"Response classification=QUEUE_CANCELLED | {res.message}")
                            cur_time = asyncio.get_running_loop().time()
                            if next_search_allowed_at <= cur_time:
                                next_search_allowed_at = cur_time + NEW_MATCH_DELAY
                            sm.mark_connected()
                        elif res.event == "ROOM_PREPARED":
                            log_diag("SERVER", f"Response classification=ROOM_PREPARED | {res.message}")
                        elif res.event == "COUNTDOWN":
                            log_diag("SERVER", f"Response classification=COUNTDOWN | t={res.countdown}")
                        elif res.event == "INVALID_DISPATCH":
                            log_diag("ERROR", f"Exact failure stage=DISPATCH_VALIDATION | {res.message}")
                            consecutive_parse_failures += 1
                            log_warn(
                                f"UID: {uid_str} | {res.message} "
                                f"(#{consecutive_parse_failures}/{int(MAX_CONSECUTIVE_PARSE_FAILURES)})"
                            )
                            if consecutive_parse_failures >= MAX_CONSECUTIVE_PARSE_FAILURES:
                                log_err(
                                    f"UID: {uid_str} | {int(MAX_CONSECUTIVE_PARSE_FAILURES)}x invalid dispatches -> invalidating cache"
                                )
                                try:
                                    invalidated_any = False
                                    if current_account_data:
                                        if current_account_data.get('auth_uid'):
                                            cache_invalidate(str(current_account_data['auth_uid']))
                                            invalidated_any = True
                                        if current_account_data.get('auth_token'):
                                            cache_invalidate(f"tok_{current_account_data['auth_token'][:20]}")
                                            invalidated_any = True
                                    if not invalidated_any and uid_str:
                                        cache_invalidate(uid_str)
                                except Exception:
                                    pass
                                consecutive_parse_failures = 0
                                raise ConnectionError("Too many invalid match dispatches")
                        elif res.event == "EXP_SYNC" or res.event == "POST_MATCH_RESULT":
                            log_diag("SERVER", f"{res.event} | {res.message}")
                            if res.exp is not None:
                                try:
                                    bot_state.update_exp(uid_str, res.exp, res.level)
                                except Exception:
                                    pass
                        elif res.event == "MATCH_DISPATCHED" and res.dispatch_valid:
                            consecutive_parse_failures = 0
                            consecutive_47_rejects = 0
                            consecutive_64_rejects = 0

                            acc_tok = (current_account_data or {}).get("access_token", "") or ""
                            eff_nick = (current_account_data or {}).get("nickname", "") or ""
                            eff_uid = int(account_id) if str(account_id).isdigit() else 0
                            eff_mode = res.mode_id if res.mode_id is not None else mode_id
                            eff_queue = res.queue_id if res.queue_id is not None else queue_id
                            eff_map_code = res.map_code or map_code
                            eff_map_name = res.map_name or map_name

                            thunder, sharma = await build_match_startup_packets(
                                res.legacy_token,
                                res.udp_key,
                                res.match_code,
                                eff_uid,
                                res.match_id or 0,
                                server_ip=res.server_ip_port,
                                region=forced_region,
                                client_version=client_version,
                                client_version_code=client_version_code,
                                access_token=acc_tok,
                                mode_id=eff_mode,
                                queue_id=eff_queue,
                                map_code=eff_map_code,
                                map_name=eff_map_name,
                                nickname=eff_nick,
                            )

                            match_index = await _inc_match(uid_str)
                            sm.mark_in_match()
                            release_search_slot()
                            last_activity_time = asyncio.get_running_loop().time()

                            new_match = asyncio.create_task(
                                play_game(
                                    res.server_ip_port,
                                    thunder,
                                    sharma,
                                    res.udp_key,
                                    res.match_code,
                                    eff_uid,
                                    forced_region,
                                    client_version,
                                    current_key,
                                    current_iv,
                                    match_index=match_index,
                                    match_id=res.match_id or 0,
                                    mode_id=eff_mode,
                                    queue_id=eff_queue,
                                    map_code=eff_map_code,
                                    map_name=eff_map_name,
                                    client_version_code=client_version_code,
                                    use_ugc_sync=(eff_mode == mp.CRAFTLAND_MODE_ID),
                                    account_data=current_account_data,
                                )
                            )
                            play_matches.append(new_match)
                            task_map_codes[new_match] = eff_map_code
                            searching_map_code = None
                            _account_bg_tasks.setdefault(uid_str, []).append(new_match)

                            # LW FLOW parallel mode (unlimited when MAX_CONCURRENT_MATCHES <= 0):
                            # close TCP, sleep NEW_MATCH_DELAY, reload token & start next map!
                            if MAX_CONCURRENT_MATCHES != 1:
                                try:
                                    if writer and not writer.is_closing():
                                        writer.close()
                                        await writer.wait_closed()
                                except Exception:
                                    pass
                                writer = None
                                log_info(f"UID: {uid_str} | Match #{match_index} UDP active -> Offline {NEW_MATCH_DELAY}s -> reload token")
                                await asyncio.sleep(NEW_MATCH_DELAY)
                                reconnects = 0
                                dispatched_for_parallel = True
                                break

                    if dispatched_for_parallel:
                        break

                if tracker.is_account_completed(uid_str, total_required=config.TOTAL_MATCHES):
                    if writer and not writer.is_closing():
                        writer.close()
                        await writer.wait_closed()
                    break

            except asyncio.CancelledError:
                log_warn(f"Cancelled - stopping {len(play_matches)} UDP matches")
                release_search_slot()
                searching_map_code = None
                for m in play_matches:
                    if not m.done():
                        m.cancel()
                if play_matches:
                    await asyncio.gather(*play_matches, return_exceptions=True)
                play_matches.clear()
                task_map_codes.clear()
                if uid_str in _account_bg_tasks:
                    _account_bg_tasks.pop(uid_str, None)
                if writer:
                    try:
                        writer.close()
                        await writer.wait_closed()
                    except Exception:
                        pass
                raise
            except Exception as e:
                release_search_slot()
                searching_map_code = None
                log_err(f"TCP state ({uid_str}): {e}")

                _process_finished_matches()

                if writer:
                    try:
                        writer.close()
                        await writer.wait_closed()
                    except Exception:
                        pass

                err_s = str(e)
                if "Cache expired" in err_s:
                    log_warn(f"Triggering re-login for {uid_str}")
                    break

                is_tcp_drop = isinstance(e, (ConnectionResetError, BrokenPipeError, EOFError)) or any(
                    tok in err_s for tok in ("Connection closed", "WinError 10054", "WinError 64")
                )
                if is_tcp_drop:
                    consecutive_tcp_closed += 1
                    if consecutive_tcp_closed >= 3:
                        log_warn(f"UID: {uid_str} | Repeated immediate TCP drop ({consecutive_tcp_closed}x) -> refreshing login/checking account status")
                        try:
                            if current_account_data:
                                if current_account_data.get('auth_uid'):
                                    cache_invalidate(str(current_account_data['auth_uid']))
                                if current_account_data.get('auth_token'):
                                    cache_invalidate(f"tok_{current_account_data['auth_token'][:20]}")
                            cache_invalidate(uid_str)
                        except Exception:
                            pass
                        break
                else:
                    consecutive_tcp_closed = 0

                reconnects += 1
                if reconnects > max_reconnects:
                    log_err("Max reconnects reached, retrying...")
                    reconnects = 0
                    await asyncio.sleep(3)
                    continue

                await asyncio.sleep(min(reconnects, 2))

    except asyncio.CancelledError:
        log_warn(f"Outer cancelled. {len(play_matches)} UDP matches still running.")
        for m in play_matches:
            if not m.done():
                m.cancel()
        if play_matches:
            await asyncio.gather(*play_matches, return_exceptions=True)
        play_matches.clear()
        task_map_codes.clear()
        raise
    finally:
        release_search_slot()


functional_craftland_matchmaking = functional_lone_wolf


async def informational(addrs, starter_packet, key, iv, region="BD", max_reconnects=3):
    reconnects = 0
    ip, port = addrs.split(":")
    while True:
        writer = None
        ping_task = None
        try:
            resolved_ip = await resolve_host_cloudflare(ip)
            reader, writer = await asyncio.open_connection(resolved_ip, int(port))

            raw_sock = writer.get_extra_info('socket')
            if raw_sock:
                optimize_tcp_socket(raw_sock)

            writer.write(bytes.fromhex(starter_packet))
            await writer.drain()
            reconnects = 0

            try:
                init_ka = await send_keep_alive(region)
                if init_ka and writer and not writer.is_closing():
                    writer.write(init_ka)
                    await asyncio.wait_for(writer.drain(), timeout=3)
            except Exception:
                pass

            async def info_keepalive():
                ka_bytes = await send_keep_alive(region)
                while True:
                    await asyncio.sleep(5)
                    try:
                        if writer and not writer.is_closing():
                            writer.write(ka_bytes)
                            await writer.drain()
                    except Exception:
                        break

            ping_task = asyncio.create_task(info_keepalive())

            while True:
                data = await reader.read(8192)
                if not data:
                    raise ConnectionError("Connection closed")
        except asyncio.CancelledError:
            if ping_task:
                ping_task.cancel()
            if writer:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass
            raise
        except Exception:
            if ping_task:
                ping_task.cancel()
            if writer:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass
            reconnects += 1
            if reconnects > max_reconnects:
                await asyncio.sleep(3)
                reconnects = 0
            else:
                await asyncio.sleep(1)


# ==================== ACCOUNT PROCESSORS ====================
def _register_credentials(account_data: Dict):
    try:
        acc_id = str(account_data['account_id'])
        bot_state.account_credentials[acc_id] = account_data
        if account_data.get('auth_uid'):
            bot_state.account_credentials[str(account_data['auth_uid'])] = account_data
        if account_data.get('auth_token'):
            bot_state.account_credentials[f"tok_{account_data['auth_token'][:20]}"] = account_data
    except Exception:
        pass


# ==================== ✅ FIXED: refresh_account_profile with diagnostics ====================
async def refresh_account_profile(account_data_or_uid: Any):
    try:
        if isinstance(account_data_or_uid, str):
            uid = str(account_data_or_uid)
            account_data = bot_state.account_credentials.get(uid)
        else:
            account_data = account_data_or_uid
            uid = str(account_data.get('account_id'))

        def _log_exp_info(msg):
            if SHOW_EXP_LOGS:
                log_info(msg)

        def _log_exp_warn(msg):
            if SHOW_EXP_LOGS:
                log_warn(msg)

        if not account_data:
            _log_exp_warn(f"[EXP-REFRESH] {uid}: no credentials in bot_state")
            return

        token = account_data.get('token')
        acc_id = account_data.get('account_id')
        server_url = account_data.get('server_url')
        release_version = account_data.get('release_version')

        if not (token and acc_id and server_url and release_version):
            _log_exp_warn(f"[EXP-REFRESH] {uid}: missing credentials "
                         f"(token={bool(token)}, acc_id={bool(acc_id)}, "
                         f"url={bool(server_url)}, rel={bool(release_version)})")
            return

        data = await get_player_personal_show(int(acc_id), token, server_url, release_version)
        if not data:
            _log_exp_warn(f"[EXP-REFRESH] {uid}: get_player_personal_show returned None (HTTP/parse fail)")
            return

        # ── Extract AccountInfo (field 1) from response ──
        pd = data.get(1) if isinstance(data, dict) else None
        if not isinstance(pd, dict):
            # Fallback: maybe the response was double-wrapped
            for k, v in (data.items() if isinstance(data, dict) else []):
                if isinstance(v, dict) and (3 in v or 6 in v or 7 in v):
                    pd = v
                    break
        if not isinstance(pd, dict):
            _log_exp_warn(f"[EXP-REFRESH] {uid}: cannot find AccountInfo | "
                         f"data_keys={list(data.keys())[:6] if isinstance(data, dict) else '?'}")
            return

        nickname = pd.get(3)
        lvl = pd.get(6)
        exp = pd.get(7)

        if exp is None:
            _log_exp_warn(f"[EXP-REFRESH] {uid}: exp is None | "
                         f"pd_keys={list(pd.keys())[:8]}")
            return

        try:
            exp = int(exp)
            lvl = int(lvl) if lvl else 1
        except (ValueError, TypeError):
            _log_exp_warn(f"[EXP-REFRESH] {uid}: exp not int (exp={exp!r}, lvl={lvl!r})")
            return

        acc_id_str = str(acc_id)
        if acc_id_str not in bot_state.accounts:
            bot_state.register_account(
                acc_id_str, nickname or f"Player_{acc_id_str}",
                region=account_data.get('region', 'BD'),
                level=lvl, exp=exp,
                auth_uid=account_data.get('auth_uid'))
            _log_exp_info(f"[EXP-REFRESH] {acc_id_str}: initial register | Lvl {lvl} | EXP {exp:,}")
            return

        old_exp = bot_state.accounts[acc_id_str].get("current_exp", 0)
        bot_state.update_exp(acc_id_str, exp, lvl)
        if nickname:
            bot_state.accounts[acc_id_str]["nickname"] = nickname
        if exp > old_exp:
            diff = exp - old_exp
            acc_state = bot_state.accounts.get(acc_id_str, {})
            log_exp(f"+{diff:,} EXP | UID: {acc_id_str} | Lvl {acc_state.get('level', lvl)}")
        else:
            _log_exp_info(f"[EXP-REFRESH] {acc_id_str}: no change "
                         f"(exp={exp:,}, old={old_exp:,})")
    except Exception as e:
        if SHOW_EXP_LOGS:
            log_err(f"refresh_account_profile: {e}")
            traceback.print_exc()


# ==================== PROCESS GUEST LOGIN (UID + PASSWORD) ====================
async def process_account_uid_pass(uid: str, password: str) -> Optional[Dict]:
    cached = cache_get(uid)
    if cached:
        acc_id = str(cached['account_id'])
        nick = cached.get('nickname', f"Player_{acc_id}")
        lvl = cached.get('level', 1)
        exp_val = cached.get('exp', 0)
        log_cache(f"Loaded UID {acc_id} | {nick} | Lvl {lvl} | EXP: {exp_val:,}")
        _register_credentials(cached)
        bot_state.register_account(
            uid=acc_id,
            nickname=nick,
            region=cached.get('region', 'BD'),
            level=lvl,
            exp=exp_val,
            likes=cached.get('likes', 0),
            auth_uid=uid,
            account_id=acc_id
        )
        return cached

    log_login(f"Authenticating UID {uid} (dynamic server)...")
    try:
        async with _LOGIN_SEMAPHORE:
            verconfig_res = await version_config(FORCE_REGION)
            if verconfig_res is None:
                log_err(f"version_config failed for UID {uid}")
                return None
            release_version, client_version, server_url, gop_1, app_version = verconfig_res

            tg = await get_access_token(uid, password)
            if tg == "BANNED":
                _BANNED_UIDS.add(str(uid))
                log_err(f"UID {uid} banned/suspended at OAuth grant")
                return None
            if tg is None:
                log_err(f"get_access_token failed for UID {uid}")
                return None
            open_id, access_token, platform, acc_expiry = tg

            major_payload, login_payload = await get_payload(
                access_token, open_id, platform, client_version, account_identifier=uid
            )
            if not major_payload:
                log_err(f"get_payload failed for UID {uid}")
                return None

            res_json = await major_login(major_payload, server_url, release_version)
            if res_json == "BANNED":
                _BANNED_UIDS.add(str(uid))
                _OAUTH_GRANT_CACHE.pop(str(uid), None)
                log_err(f"UID {uid} banned/suspended at MajorLogin")
                return None
            if not res_json:
                log_err(f"MajorLogin rejected for UID {uid}")
                return None

            jwt_token_early = clean_proto_str((res_json.get("proto") or res_json).get("8"))
            if isinstance((res_json.get("proto") or res_json).get("8"), dict):
                jwt_token_early = clean_proto_str((res_json.get("proto") or res_json).get("8", {}).get("data"))
            server_url_early = clean_proto_str((res_json.get("proto") or res_json).get("10"))
            if isinstance((res_json.get("proto") or res_json).get("10"), dict):
                server_url_early = clean_proto_str((res_json.get("proto") or res_json).get("10", {}).get("data"))
            if not server_url_early:
                server_url_early = server_url

            if not jwt_token_early:
                log_err(f"MajorLogin missing JWT for UID {uid}")
                return None

            getlogin_json = await get_login_data(
                login_payload, jwt_token_early, server_url_early, release_version
            )
            if not getlogin_json:
                log_err(f"GetLoginData failed for UID {uid}")
                return None

        parsed_login = parse_login_result_data(
            res_json, getlogin_json, fallback_region=FORCE_REGION, fallback_client_ver=client_version
        )
        acc_id_raw = parsed_login.get("account_id")
        nickname = parsed_login.get("nickname") or f"Player_{acc_id_raw}"
        region = parsed_login.get("region") or FORCE_REGION
        level = parsed_login.get("level", 1)
        exp = parsed_login.get("exp", 0)
        likes = parsed_login.get("likes", 0)
        jwt_token = parsed_login.get("token") or jwt_token_early
        aes_ak = parsed_login.get("aes_ak")
        iv_i = parsed_login.get("iv_i")
        server_url_raw = parsed_login.get("server_url") or server_url_early
        server_time = parsed_login.get("server_time")
        functional_addrs = parsed_login.get("functional_addrs")
        informational_addrs = parsed_login.get("informational_addrs")
        client_ver = OB56_CLIENT_VERSION
        client_ver_code = parsed_login.get("client_version_code") or mp.DEFAULT_CLIENT_VERSION_CODE

        if not (jwt_token and server_url_raw and aes_ak and iv_i and acc_id_raw):
            log_err(f"Missing required credentials for UID {uid}")
            return None

        acc_id = str(acc_id_raw)
        account_data = {
            'account_id': acc_id_raw,
            'nickname': nickname,
            'region': region,
            'level': level,
            'exp': exp,
            'likes': likes,
            'open_id': open_id,
            'access_token': access_token,
            'access_token_expiry': acc_expiry,
            'platform': str(platform),
            'token': jwt_token,
            'server_time': server_time,
            'aes_ak': aes_ak,
            'iv_i': iv_i,
            'functional_addrs': functional_addrs,
            'informational_addrs': informational_addrs,
            'release_version': release_version,
            'client_version': client_ver,
            'client_version_code': client_ver_code,
            'server_url': server_url_raw,
            'login_host': str(server_url),
            'login_payload_data': login_payload,
            'auth_type': 'guest',
            'auth_uid': uid,
            'auth_password': password
        }
        _register_credentials(account_data)
        bot_state.register_account(acc_id, nickname, region, level, exp, likes, auth_uid=uid, account_id=acc_id)
        log_ok(f"Login success | UID: {acc_id} | {nickname} | Lvl {level} | EXP: {exp:,} | Region: {region}")
        log_diag("AUTH", f"Authentication completed | acct={mp.redact_account_id(acc_id)} region={region} lvl={level}")

        cache_set(uid, account_data)
        return account_data
    except Exception as e:
        log_err(f"process_account_uid_pass: {e}")
        traceback.print_exc()
        return None


# ==================== PROCESS TOKEN LOGIN ====================
async def process_account_token(access_token: str) -> Optional[Dict]:
    cache_key = f"tok_{access_token[:20]}"
    cached = cache_get(cache_key)
    if cached:
        acc_id = str(cached['account_id'])
        nick = cached.get('nickname', f"Player_{acc_id}")
        lvl = cached.get('level', 1)
        exp_val = cached.get('exp', 0)
        log_cache(f"Loaded token | UID {acc_id} | {nick} | Lvl {lvl} | EXP: {exp_val:,}")
        _register_credentials(cached)
        bot_state.register_account(
            uid=acc_id,
            nickname=nick,
            region=cached.get('region', 'BD'),
            level=lvl,
            exp=exp_val,
            likes=cached.get('likes', 0),
            auth_uid=cached.get('auth_uid', ''),
            account_id=acc_id
        )
        return cached

    log_login("Authenticating with Access Token (dynamic server)...")
    try:
        async with _LOGIN_SEMAPHORE:
            verconfig_res = await version_config(FORCE_REGION)
            if verconfig_res is None:
                log_err("version_config failed (token)")
                return None
            release_version, client_version, server_url, gop_1, app_version = verconfig_res

            # inspect token
            url = f"https://100067.connect.garena.com/oauth/token/inspect?token={access_token}"
            hdrs = {
                "Accept-Encoding": "gzip, deflate, br",
                "Connection": "close",
                "Content-Type": "application/x-www-form-urlencoded",
                "Host": "100067.connect.garena.com",
                "User-Agent": "GarenaMSDK/4.0.19P4(G011A ;Android 9;en;US;)"
            }
            try:
                r = await client.get(url, headers=hdrs)
                if r.status_code != 200:
                    log_err(f"Token inspect HTTP {r.status_code}")
                    return None
                data = r.json()
                if 'error' in data:
                    log_err(f"Token inspect error: {data.get('error')}")
                    return None
            except Exception as e:
                log_err(f"Token inspect failed: {e}")
                return None

            open_id = data.get('open_id')
            platform = data.get('platform', 4)
            if not open_id:
                log_err("No open_id in token inspect response")
                return None

            major_payload, login_payload = await get_payload(
                access_token, open_id, str(platform), client_version, account_identifier=open_id
            )
            if not major_payload:
                log_err("get_payload failed (token)")
                return None

            res_json = await major_login(major_payload, server_url, release_version)
            if res_json == "BANNED" or not res_json:
                log_err("MajorLogin rejected (token)")
                return None

            jwt_token_early = clean_proto_str((res_json.get("proto") or res_json).get("8"))
            if isinstance((res_json.get("proto") or res_json).get("8"), dict):
                jwt_token_early = clean_proto_str((res_json.get("proto") or res_json).get("8", {}).get("data"))
            server_url_early = clean_proto_str((res_json.get("proto") or res_json).get("10"))
            if isinstance((res_json.get("proto") or res_json).get("10"), dict):
                server_url_early = clean_proto_str((res_json.get("proto") or res_json).get("10", {}).get("data"))
            if not server_url_early:
                server_url_early = server_url

            if not jwt_token_early:
                log_err("MajorLogin missing JWT (token)")
                return None

            getlogin_json = await get_login_data(
                login_payload, jwt_token_early, server_url_early, release_version
            )
            if not getlogin_json:
                log_err("GetLoginData failed (token)")
                return None

        parsed_login = parse_login_result_data(
            res_json, getlogin_json, fallback_region=FORCE_REGION, fallback_client_ver=client_version
        )
        acc_id_raw = parsed_login.get("account_id")
        nickname = parsed_login.get("nickname") or f"Player_{acc_id_raw}"
        region = parsed_login.get("region") or FORCE_REGION
        level = parsed_login.get("level", 1)
        exp = parsed_login.get("exp", 0)
        likes = parsed_login.get("likes", 0)
        jwt_token = parsed_login.get("token") or jwt_token_early
        aes_ak = parsed_login.get("aes_ak")
        iv_i = parsed_login.get("iv_i")
        server_url_raw = parsed_login.get("server_url") or server_url_early
        server_time = parsed_login.get("server_time")
        functional_addrs = parsed_login.get("functional_addrs")
        informational_addrs = parsed_login.get("informational_addrs")
        client_ver = OB56_CLIENT_VERSION
        client_ver_code = parsed_login.get("client_version_code") or mp.DEFAULT_CLIENT_VERSION_CODE

        if not (jwt_token and server_url_raw and aes_ak and iv_i and acc_id_raw):
            log_err("Missing required credentials for Token")
            return None

        acc_id = str(acc_id_raw)
        bot_state.register_account(acc_id, nickname, region, level, exp, likes, account_id=acc_id)
        log_ok(f"Token login OK | UID: {acc_id} | {nickname} | Lvl {level} | EXP: {exp:,} | Region: {region}")
        log_diag("AUTH", f"Authentication completed | acct={mp.redact_account_id(acc_id)} region={region} lvl={level}")

        account_data = {
            'account_id': acc_id_raw,
            'nickname': nickname,
            'region': region,
            'level': level,
            'exp': exp,
            'likes': likes,
            'open_id': open_id,
            'access_token': access_token,
            'platform': str(platform),
            'token': jwt_token,
            'server_time': server_time,
            'aes_ak': aes_ak,
            'iv_i': iv_i,
            'functional_addrs': functional_addrs,
            'informational_addrs': informational_addrs,
            'release_version': release_version,
            'client_version': client_ver,
            'client_version_code': client_ver_code,
            'server_url': server_url_raw,
            'login_payload_data': login_payload,
            'auth_type': 'token',
            'auth_token': access_token
        }
        _register_credentials(account_data)
        cache_set(cache_key, account_data)
        return account_data
    except Exception as e:
        log_err(f"process_account_token: {e}")
        traceback.print_exc()
        return None


async def run_account_worker(account_data: Dict, label: str):
    acc_id = str(account_data['account_id'])
    if acc_id in _active_account_workers:
        log_warn(f"Duplicate worker prevented for account {mp.redact_account_id(acc_id)}")
        return
    _active_account_workers[acc_id] = label
    informational_task = None
    exp_task = None
    ping_task = None
    try:
        reg = str(account_data.get('region') or FORCE_REGION).strip().upper() or FORCE_REGION

        tcp_packet_online = await build_tcp_startup_packet(
            account_data['account_id'],
            account_data['token'],
            account_data['server_time'],
            account_data['aes_ak'],
            account_data['iv_i'],
            region=reg,
            typ='OnLine'
        )

        tcp_packet_chat = await build_tcp_startup_packet(
            account_data['account_id'],
            account_data['token'],
            account_data['server_time'],
            account_data['aes_ak'],
            account_data['iv_i'],
            region=reg,
            typ='ChaT'
        )

        if account_data.get('informational_addrs') and account_data['informational_addrs'] != account_data.get('functional_addrs'):
            informational_task = asyncio.create_task(
                informational(
                    account_data['informational_addrs'],
                    tcp_packet_chat,
                    account_data['aes_ak'],
                    account_data['iv_i'],
                    region=reg
                )
            )

        async def exp_refresher():
            while True:
                await asyncio.sleep(90)
                fresh = bot_state.account_credentials.get(acc_id)
                if fresh:
                    await refresh_account_profile(fresh)

        exp_task = asyncio.create_task(exp_refresher())

        login_host = str(account_data.get('login_host') or DEFAULT_LOGIN_URL).rstrip('/')
        ping_task = asyncio.create_task(
            http_ping_worker(
                acc_id,
                account_data['token'],
                account_data.get('release_version', OB_VERSION),
                ping_url=f"{login_host}/Ping",
            )
        )

        functional_task = asyncio.create_task(
            functional_lone_wolf(
                account_data['functional_addrs'],
                tcp_packet_online,
                reg,
                account_data['client_version'],
                account_data['aes_ak'],
                account_data['iv_i'],
                account_id=acc_id,
                account_data=account_data
            )
        )

        await functional_task

    except asyncio.CancelledError:
        raise
    except Exception as e:
        log_err(f"run_account_worker [{label}]: {e}")
    finally:
        _active_account_workers.pop(acc_id, None)
        for t in (functional_task, informational_task, exp_task, ping_task):
            if t and not t.done():
                t.cancel()
        for t in (functional_task, informational_task, exp_task, ping_task):
            if t:
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass


async def account_loop_guest(uid: str, password: str):
    tracker = ct.CraftlandProgressTracker()
    uid_str = str(uid)
    cached = cache_get(uid)
    acc_id = str((cached or {}).get("account_id") or "")
    if tracker.is_account_completed(uid_str, total_required=config.TOTAL_MATCHES) or (acc_id and tracker.is_account_completed(acc_id, total_required=config.TOTAL_MATCHES)):
        await wait_bg_udp_tasks(acc_id or uid_str)
        log_ok(f"[CRAFTLAND 20-MAPS] UID {uid_str} has already completed all {config.TOTAL_MATCHES} maps! Worker exiting.")
        try:
            bot_state.update_status(uid_str, "COMPLETED (20/20)")
            if acc_id:
                bot_state.update_status(acc_id, "COMPLETED (20/20)")
        except Exception:
            pass
        return

    fail_streak = 0
    while True:
        try:
            if tracker.is_account_completed(uid_str, total_required=config.TOTAL_MATCHES) or (acc_id and tracker.is_account_completed(acc_id, total_required=config.TOTAL_MATCHES)):
                await wait_bg_udp_tasks(acc_id or uid_str)
                log_ok(f"[CRAFTLAND 20-MAPS] UID {uid_str} finished all {config.TOTAL_MATCHES} maps! Exiting permanently.")
                try:
                    bot_state.update_status(uid_str, "COMPLETED (20/20)")
                    if acc_id:
                        bot_state.update_status(acc_id, "COMPLETED (20/20)")
                except Exception:
                    pass
                break

            log_login(f"Starting login for Guest UID: {uid}")
            try:
                bot_state.update_status(str(uid), "CONNECTING")
            except Exception:
                pass
            account_data = await process_account_uid_pass(uid, password)
            if not account_data:
                if is_account_banned(uid_str):
                    log_err(f"UID {uid} permanently banned — stopping worker.")
                    try:
                        bot_state.update_status(str(uid), "BANNED")
                    except Exception:
                        pass
                    break
                fail_streak += 1
                backoff = min(30, 5 * (2 ** min(fail_streak - 1, 3)))
                log_err(f"Login failed for UID: {uid}. Retry in {backoff}s...")
                try:
                    bot_state.update_status(str(uid), "ERROR")
                except Exception:
                    pass
                await asyncio.sleep(backoff)
                continue
            fail_streak = 0

            acc_id = str(account_data.get("account_id") or acc_id)
            await run_account_worker(account_data, uid)

            if tracker.is_account_completed(uid_str, total_required=config.TOTAL_MATCHES) or (acc_id and tracker.is_account_completed(acc_id, total_required=config.TOTAL_MATCHES)):
                await wait_bg_udp_tasks(acc_id or uid_str)
                log_ok(f"[CRAFTLAND 20-MAPS] UID {uid_str} finished all {config.TOTAL_MATCHES} maps! Exiting permanently.")
                try:
                    bot_state.update_status(uid_str, "COMPLETED (20/20)")
                    if acc_id:
                        bot_state.update_status(acc_id, "COMPLETED (20/20)")
                except Exception:
                    pass
                break

            log_warn(f"Session finished for {uid}. Reconnect in 1s...")
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            log_warn(f"Worker for {uid} stopped.")
            try:
                bot_state.update_status(str(uid), "OFFLINE")
            except Exception:
                pass
            break
        except Exception as e:
            log_err(f"Error for UID {uid}: {e}. Retry in 10s...")
            await asyncio.sleep(10)


async def account_loop_token(token: str):
    tracker = ct.CraftlandProgressTracker()
    token_label = token[:10]
    while True:
        try:
            log_login("Starting login with Access Token...")
            account_data = await process_account_token(token)
            if not account_data:
                log_err("Login failed for Token. Retry in 15s...")
                await asyncio.sleep(15)
                continue

            acc_id = str(account_data['account_id'])
            if tracker.is_account_completed(acc_id, total_required=config.TOTAL_MATCHES):
                await wait_bg_udp_tasks(acc_id)
                log_ok(f"[CRAFTLAND 20-MAPS] Account {acc_id} has completed all {config.TOTAL_MATCHES} maps! Exiting.")
                try:
                    bot_state.update_status(acc_id, "COMPLETED (20/20)")
                except Exception:
                    pass
                break

            await run_account_worker(account_data, acc_id)

            if tracker.is_account_completed(acc_id, total_required=config.TOTAL_MATCHES):
                await wait_bg_udp_tasks(acc_id)
                log_ok(f"[CRAFTLAND 20-MAPS] Account {acc_id} finished all {config.TOTAL_MATCHES} maps! Exiting.")
                try:
                    bot_state.update_status(acc_id, "COMPLETED (20/20)")
                except Exception:
                    pass
                break

            log_warn("Token session finished. Reconnect in 3s...")
            await asyncio.sleep(3)
        except asyncio.CancelledError:
            log_warn(f"Worker for token {token_label} stopped.")
            break
        except Exception as e:
            log_err(f"Token error: {e}. Retry in 10s...")
            await asyncio.sleep(10)


# ==================== ACCOUNTS LOADER ====================
def load_accounts():
    accounts = []
    if os.path.exists(ACCOUNTS_FILE):
        try:
            with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    accounts = data
        except Exception as e:
            log_err(f"Could not load {ACCOUNTS_FILE}: {e}")

    if not accounts and FALLBACK_UID and FALLBACK_PASSWORD:
        accounts.append({"uid": FALLBACK_UID, "password": FALLBACK_PASSWORD})

    return accounts


# ==================== MAIN ====================
async def main():
    log_banner()
    par_lbl = "UNLIMITED" if MAX_CONCURRENT_MATCHES <= 0 else str(MAX_CONCURRENT_MATCHES)
    log_info(
        f"Region: {FORCE_REGION} | Mode: Craftland ({mp.CRAFTLAND_MODE_ID}/{mp.CRAFTLAND_QUEUE_ID}) | "
        f"Parallel: {par_lbl} | Turnaround: {NEW_MATCH_DELAY}s"
    )

    try:
        await start_web_dashboard(host=WEB_HOST, port=WEB_PORT)
        log_ok(f"Web Dashboard live -> http://localhost:{WEB_PORT}")
    except Exception as e:
        log_err(f"Could not start web dashboard: {e}")

    async def on_account_added_handler(data):
        if "token" in data and data["token"]:
            t = str(data["token"]).strip()
            task = asyncio.create_task(account_loop_token(t))
            bot_state.account_workers[t[:10]] = task
        elif "uid" in data and "password" in data:
            u = str(data["uid"]).strip()
            p = str(data["password"]).strip()
            task = asyncio.create_task(account_loop_guest(u, p))
            bot_state.account_workers[u] = task

    async def on_refresh_account_handler(uid):
        await refresh_account_profile(uid)

    bot_state.refresh_callbacks["on_account_added"] = on_account_added_handler
    bot_state.refresh_callbacks["on_refresh_account"] = on_refresh_account_handler

    accounts = load_accounts()

    # Upfront Craftland Map Auditing & Premium Box Banner
    valid_maps, invalid_maps = ct.audit_configured_maps(config.MAP_CODES)
    log_craftland_banner(valid_maps, invalid_maps)

    # Sanitize false map errors for all accounts so valid maps are playable immediately
    startup_tracker = ct.CraftlandProgressTracker()
    cleaned_cnt = startup_tracker.sanitize_false_errors({m["clean_code"] for m in valid_maps})
    if cleaned_cnt > 0:
        log_ok(f"Cleaned {cleaned_cnt} account records with false map errors -> Resumed smoothly")

    if not accounts:
        log_warn(f"No accounts found in {ACCOUNTS_FILE}!")
        log_warn(f"Add accounts via Dashboard: http://localhost:{WEB_PORT}")
    else:
        log_separator(f"LOADING {len(accounts)} ACCOUNTS")

        for acc in accounts:
            if "token" in acc and acc["token"]:
                t = asyncio.create_task(account_loop_token(acc["token"]))
                bot_state.account_workers[acc["token"][:10]] = t
            elif "uid" in acc and "password" in acc and acc["uid"]:
                u = str(acc["uid"])
                t = asyncio.create_task(account_loop_guest(u, acc["password"]))
                bot_state.account_workers[u] = t
            await asyncio.sleep(0.02)

        log_ok(f"All {len(accounts)} accounts launched successfully (Fast Concurrency Active)")

    async def fleet_status_monitor():
        while True:
            await asyncio.sleep(15)
            try:
                accs = bot_state.accounts
                if not accs:
                    continue
                total = len(accs)
                in_match = sum(1 for a in accs.values() if a.get("status") in ("IN_MATCH", "SEARCHING", "QUEUED"))
                completed_20 = sum(1 for a in accs.values() if "COMPLETED" in str(a.get("status", "")))
                tot_matches = bot_state.total_matches
                ts = datetime.now().strftime("%H:%M:%S")
                print(
                    f"{Colors.DIM}[{ts}]{Colors.ENDC} {Colors.BOLD}{Colors.CYAN}[FLEET]{Colors.ENDC} "
                    f"Active: {total} accounts | In Match/Queue: {in_match} | Completed 20/20: {completed_20} | Total Matches: {tot_matches}"
                )
            except Exception:
                pass

    fleet_task = asyncio.create_task(fleet_status_monitor())

    consecutive_tcp_closed = 0
    try:
        while True:
            await asyncio.sleep(1)
    except (KeyboardInterrupt, asyncio.CancelledError):
        fleet_task.cancel()
        log_warn("Shutting down all accounts...")
        for t in list(bot_state.account_workers.values()):
            t.cancel()
        await asyncio.gather(*bot_state.account_workers.values(), return_exceptions=True)
        log_ok("All sessions cleanly closed.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log_warn("Program stopped by user.")
