# -*- coding: utf-8 -*-
# No-login, single-user JXE LEVEL PRO dashboard.
# ✅ UNLIMITED SLOTS VERSION — no account add limit

import os
import json
import time
import asyncio
import contextvars
import sys
from typing import Dict, Any

from aiohttp import web

import dashboard_server as ds
import config
import craftland_tracker as ct

bot_state = ds.bot_state

# ==================== DASHBOARD HTML ====================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Flat deployment layout: all application files live in the project root.
_TEMPLATE_CANDIDATES = (os.path.join(BASE_DIR, "index.html"),)


def _load_index_html():
    for _path in _TEMPLATE_CANDIDATES:
        try:
            if os.path.isfile(_path):
                with open(_path, "r", encoding="utf-8") as _f:
                    return _f.read()
        except (OSError, UnicodeError):
            continue
    return ""


# ==================== GLOBAL USER ====================
GLOBAL_USER = "dashboard"
GLOBAL_SLOTS = 999999          # ✅ effectively unlimited
GLOBAL_EXPIRES = 4102444800    # year 2100 — never expires

DATA_DIR = "data"
USERS_FILE = os.path.join(DATA_DIR, "users.json")
LEVEL_LIMITS_FILE = "level_limits.json"
EXP_LIMITS_FILE = "exp_limits.json"
DEFAULT_DAILY_EXP_LIMIT = 50000
MAX_DAILY_EXP_LIMIT = 1_000_000_000
IDLE_LOGOUT_SECONDS = 60 * 60

LEVEL_EXP_THRESHOLDS = [
    0,48,202,544,1012,1844,2792,3800,4870,6004,7192,8448,9760,11140,12566,14060,15610,17224,18902,20632,22424,24278,26192,28166,30200,32294,34448,37804,41274,44870,48582,53394,58566,64096,69994,76260,83506,91128,99322,108092,120144,133266,147472,162760,179126,196572,215368,235316,257010,279860,304056,348318,394982,444044,495508,549364,633756,721744,813336,908522,1041438,1180352,1325266,1476184,1634300,1840946,2056594,2281242,2514880,2757530,3059506,3372284,3699456,4041030,4397002,4829104,5282204,5756304,6251404,6767502,7381324,8043154,8752982,9510808,10316638,11277190,12291748,13360304,14482858,15659418,17026708,18453990,19941280,21488570,23095858,24763138,26490428,28277708,30124996,32032284
]


USER_WORKERS: Dict[str, Dict[str, asyncio.Task]] = {GLOBAL_USER: {}}
USER_PAUSED: Dict[str, set] = {GLOBAL_USER: set()}
USER_DELETED: Dict[str, set] = {GLOBAL_USER: set()}
USER_EXP_EXPIRED: Dict[str, set] = {GLOBAL_USER: set()}
USER_LEVEL_EXPIRED: Dict[str, set] = {GLOBAL_USER: set()}
USER_IDLE_LOGGED_OUT: Dict[str, set] = {GLOBAL_USER: set()}
_CURRENT_OWNER = contextvars.ContextVar("current_owner", default=GLOBAL_USER)


def is_account_idle_for_logout(runtime_account, session_started_at, now=None):
    """True after an hour without a completed match, unless a match is active."""
    now = time.time() if now is None else float(now)
    if int((runtime_account or {}).get("active_matches", 0) or 0) > 0:
        return False
    last_match = (runtime_account or {}).get("last_match_timestamp") or session_started_at
    try:
        last_match = float(last_match)
    except (TypeError, ValueError):
        last_match = float(session_started_at or now)
    return max(0.0, now - last_match) >= IDLE_LOGOUT_SECONDS


# ==================== FILES ====================
def _ensure():
    os.makedirs(DATA_DIR, exist_ok=True)


def _read(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write(path, data):
    _ensure()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def load_users():
    return _read(USERS_FILE, {})


def save_users(u):
    _write(USERS_FILE, u)


def ensure_global_user():
    users = load_users()
    if GLOBAL_USER not in users:
        users[GLOBAL_USER] = {
            "slots": GLOBAL_SLOTS,
            "created_at": time.time(),
            "expires_at": GLOBAL_EXPIRES,
            "accounts": [],
            "_expired_flag": False,
        }
        save_users(users)
    # ✅ Force unlimited slots even for existing user files
    else:
        if users[GLOBAL_USER].get("slots") != GLOBAL_SLOTS:
            users[GLOBAL_USER]["slots"] = GLOBAL_SLOTS
            save_users(users)
    return users


def load_level_limits():
    if not os.path.exists(LEVEL_LIMITS_FILE):
        return {}
    try:
        with open(LEVEL_LIMITS_FILE, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def save_level_limits(data):
    try:
        tmp = LEVEL_LIMITS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, LEVEL_LIMITS_FILE)
    except Exception:
        pass


def load_exp_limits():
    if not os.path.exists(EXP_LIMITS_FILE):
        return {}
    try:
        with open(EXP_LIMITS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f) or {}
        out = {}
        for k, v in raw.items():
            try:
                n = int(v)
                if 1 <= n <= MAX_DAILY_EXP_LIMIT:
                    out[str(k)] = n
            except (TypeError, ValueError):
                continue
        return out
    except Exception:
        return {}


def save_exp_limits(data):
    try:
        tmp = EXP_LIMITS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, EXP_LIMITS_FILE)
    except Exception:
        pass


def _today_key():
    return time.strftime("%Y-%m-%d")


def _limit_keys(uid, account_id=None, auth_uid=None, token_prefix=None):
    keys = []
    for value in (uid, account_id, auth_uid, token_prefix):
        if value is None:
            continue
        value = str(value).strip()
        if value:
            keys.append(value)
            if len(value) > 20:
                keys.append(value[:20])
    return list(dict.fromkeys(keys))


def _resolve_account_aliases(uid, include_persisted=True):
    target = str(uid or "").strip()
    aliases = {target} if target else set()
    if not target:
        return set()

    for key, cred in list(bot_state.account_credentials.items()):
        if not isinstance(cred, dict):
            continue
        known = {
            str(key).strip(),
            str(cred.get("account_id") or "").strip(),
            str(cred.get("auth_uid") or "").strip(),
            str(cred.get("auth_token") or "")[:20],
        }
        known.discard("")
        if target in known or aliases.intersection(known):
            aliases.update(known)

    for key, acc in list(bot_state.accounts.items()):
        if not isinstance(acc, dict):
            continue
        known = {
            str(key).strip(),
            str(acc.get("uid") or "").strip(),
            str(acc.get("account_id") or "").strip(),
            str(acc.get("auth_uid") or "").strip(),
            str(acc.get("auth_token") or "")[:20],
        }
        known.discard("")
        if target in known or aliases.intersection(known):
            aliases.update(known)

    if include_persisted:
        users = ensure_global_user()
        for saved in users.get(GLOBAL_USER, {}).get("accounts", []):
            if not isinstance(saved, dict):
                continue
            known = set()
            if saved.get("type") == "guest":
                known.add(str(saved.get("uid") or "").strip())
            else:
                token = str(saved.get("token") or "").strip()
                known.add(token[:20])
            known.discard("")
            if target in known or aliases.intersection(known):
                aliases.update(known)

    return {x for x in aliases if x}


async def _cancel_account_workers(username, aliases, timeout=5):
    aliases = {str(x) for x in aliases if str(x)}
    workers = USER_WORKERS.setdefault(username, {})
    tasks = []

    for key in list(aliases):
        task = workers.pop(key, None)
        if task is not None:
            tasks.append(task)

    prefix = username + "::"
    for registry_key, task in list(bot_state.account_workers.items()):
        text = str(registry_key)
        if not text.startswith(prefix):
            continue
        suffix = text.split("::", 1)[1]
        if suffix in aliases:
            bot_state.account_workers.pop(registry_key, None)
            if task is not None:
                tasks.append(task)

    seen = set()
    unique = []
    for task in tasks:
        marker = id(task)
        if marker not in seen:
            seen.add(marker)
            unique.append(task)

    for task in unique:
        if not task.done():
            task.cancel()
    for task in unique:
        if not task.done():
            try:
                await asyncio.wait_for(task, timeout=timeout)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass


def _get_exp_limit(uid, account_id=None, auth_uid=None, token_prefix=None, limits=None):
    limits = limits if limits is not None else load_exp_limits()
    for key in _limit_keys(uid, account_id, auth_uid, token_prefix):
        if key in limits:
            return int(limits[key]), True
        if f"tok_{key}" in limits:
            return int(limits[f"tok_{key}"]), True
    return DEFAULT_DAILY_EXP_LIMIT, False


def _get_level_limit(uid, account_id=None, auth_uid=None, token_prefix=None, limits=None):
    limits = limits if limits is not None else load_level_limits()
    for key in _limit_keys(uid, account_id, auth_uid, token_prefix):
        if key in limits:
            try:
                return int(limits[key])
            except (TypeError, ValueError):
                pass
    return None


def _mark_level_expired(uid, account_id=None, auth_uid=None, token_prefix=None, level=None, limit=None):
    owner = GLOBAL_USER
    USER_LEVEL_EXPIRED.setdefault(owner, set())
    keys = set(_limit_keys(uid, account_id, auth_uid, token_prefix))
    keys.update(_resolve_account_aliases(uid, include_persisted=False))
    for key in keys:
        USER_LEVEL_EXPIRED[owner].add(key)
    for key in keys:
        acc = bot_state.accounts.get(key)
        if acc is not None:
            acc["status"] = "STOPPED"
            acc["level_limit_reached"] = True
            if limit is not None:
                acc["level_limit"] = int(limit)
            if level is not None:
                acc["level_limit_current"] = int(level)
            acc["last_update"] = time.time()
    return keys


def _clear_level_expired(keys):
    expired = USER_LEVEL_EXPIRED.setdefault(GLOBAL_USER, set())
    for key in keys:
        expired.discard(str(key))


def _persist_daily_state(uid, account_id=None, auth_uid=None, token_prefix=None):
    keys = set(_limit_keys(uid, account_id, auth_uid, token_prefix))
    users = ensure_global_user()
    changed = False
    for saved in users.get(GLOBAL_USER, {}).get("accounts", []):
        if not isinstance(saved, dict):
            continue
        saved_key = str(saved.get("uid")) if saved.get("type") == "guest" else str(saved.get("token", ""))[:20]
        if saved_key in keys:
            acc = None
            for runtime_key, runtime in bot_state.accounts.items():
                if str(runtime_key) in keys or str(runtime.get("account_id", "")) in keys or str(runtime.get("auth_uid", "")) in keys:
                    acc = runtime
                    break
            if acc:
                for field in ("exp_day", "daily_initial_exp", "daily_exp_gained", "exp_limit_reached"):
                    saved[field] = acc.get(field, saved.get(field))
                saved["last_exp"] = acc.get("current_exp", saved.get("last_exp", 0))
                saved["last_level"] = acc.get("level", saved.get("last_level", 1))
                changed = True
            break
    if changed:
        save_users(users)


def _mark_exp_expired(uid, account_id=None, auth_uid=None, token_prefix=None, daily_gained=None, limit=None):
    owner = GLOBAL_USER
    USER_EXP_EXPIRED.setdefault(owner, set())
    keys = set(_limit_keys(uid, account_id, auth_uid, token_prefix))
    keys.update(_resolve_account_aliases(uid, include_persisted=False))
    for key in keys:
        USER_EXP_EXPIRED[owner].add(key)
    for key in keys:
        acc = bot_state.accounts.get(key)
        if acc is not None:
            acc["status"] = "EXPIRED"
            acc["exp_limit_reached"] = True
            if limit is not None:
                acc["exp_limit"] = int(limit)
            if daily_gained is not None:
                acc["daily_exp_gained"] = int(daily_gained)
            acc["last_update"] = time.time()
    return keys


def _clear_exp_expired(keys):
    expired = USER_EXP_EXPIRED.setdefault(GLOBAL_USER, set())
    for key in keys:
        expired.discard(str(key))


def _rollover_daily_state():
    owner = GLOBAL_USER
    today = _today_key()
    users = ensure_global_user()
    u = users.get(owner, {})
    changed = False
    expired = USER_EXP_EXPIRED.setdefault(owner, set())

    for saved in u.get("accounts", []):
        if not isinstance(saved, dict):
            continue
        key = str(saved.get("uid")) if saved.get("type") == "guest" else str(saved.get("token", ""))[:20]
        if not key:
            continue
        if saved.get("exp_day") != today:
            baseline = int(saved.get("last_exp", saved.get("initial_exp", 0)) or 0)
            saved["exp_day"] = today
            saved["daily_initial_exp"] = baseline
            saved["daily_exp_gained"] = 0
            saved["exp_limit_reached"] = False
            changed = True
            for alias in _limit_keys(key):
                expired.discard(alias)

    for uid, acc in list(bot_state.accounts.items()):
        if not isinstance(acc, dict):
            continue
        if acc.get("exp_day") != today:
            current = int(acc.get("current_exp", 0) or 0)
            acc["exp_day"] = today
            acc["daily_initial_exp"] = current
            acc["daily_exp_gained"] = 0
            acc["exp_limit_reached"] = False
            acc["last_update"] = time.time()
            cred = ds.bot_state.account_credentials.get(str(uid)) or {}
            _clear_exp_expired(_limit_keys(uid, cred.get("account_id"), cred.get("auth_uid"), str(cred.get("auth_token", ""))[:20]))

    if changed:
        save_users(users)
    return changed


def _prepare_daily_state(uid, current_exp, saved=None, account_id=None, auth_uid=None, token_prefix=None):
    today = _today_key()
    acc = bot_state.accounts.get(str(account_id or uid))
    if acc is None and str(uid) in bot_state.accounts:
        acc = bot_state.accounts[str(uid)]
    saved = saved or {}
    if acc is not None:
        if acc.get("exp_day") != today:
            acc["exp_day"] = today
            acc["daily_initial_exp"] = int(current_exp or 0)
            acc["daily_exp_gained"] = 0
            acc["exp_limit_reached"] = False
        daily_initial = int(acc.get("daily_initial_exp", current_exp) or 0)
        daily_gained = max(0, int(current_exp or 0) - daily_initial)
        acc["daily_exp_gained"] = daily_gained
        return daily_gained
    if saved.get("exp_day") != today:
        saved["exp_day"] = today
        saved["daily_initial_exp"] = int(current_exp or 0)
        saved["daily_exp_gained"] = 0
        saved["exp_limit_reached"] = False
    daily_initial = int(saved.get("daily_initial_exp", current_exp) or 0)
    daily_gained = max(0, int(current_exp or 0) - daily_initial)
    saved["daily_exp_gained"] = daily_gained
    return daily_gained


# ==================== PATCHED REGISTER ====================
_orig_register = ds.BotState.register_account


def _patched_register(self, uid, nickname, region, level, exp, likes=0, **kwargs):
    uid_str = str(uid)
    owner = GLOBAL_USER

    if uid_str in USER_DELETED.get(owner, set()) or uid_str in USER_PAUSED.get(owner, set()):
        return

    users = load_users()
    u = users.get(owner, {})
    cred_match = ds.bot_state.account_credentials.get(uid_str) or {}
    cred_auth_uid = str(cred_match.get("auth_uid") or kwargs.get("auth_uid") or "")
    cred_account_id = str(cred_match.get("account_id") or kwargs.get("account_id") or uid_str)
    cred_token_prefix = str(cred_match.get("auth_token") or "")[:20]

    limits = load_exp_limits()
    exp_limit, _ = _get_exp_limit(uid_str, cred_account_id, cred_auth_uid, cred_token_prefix, limits)
    aliases = _limit_keys(uid_str, cred_account_id, cred_auth_uid, cred_token_prefix)
    existing_expired = any(k in USER_EXP_EXPIRED.get(owner, set()) for k in aliases)
    existing_level_expired = any(k in USER_LEVEL_EXPIRED.get(owner, set()) for k in aliases)
    if existing_expired or existing_level_expired:
        return

    saved_match = None
    saved_initial = None
    saved_matches = 0
    saved_created = None
    for saved in u.get("accounts", []):
        saved_key = str(saved.get("uid")) if saved.get("type") == "guest" else str(saved.get("token", ""))[:20]
        if saved_key == uid_str or (cred_auth_uid and saved_key == cred_auth_uid) or saved_key == cred_account_id:
            saved_match = saved
            saved_initial = saved.get("initial_exp")
            saved_matches = saved.get("matches_played", 0)
            saved_created = saved.get("created_at")
            if cred_account_id:
                saved["account_id"] = cred_account_id
            break

    is_new = uid_str not in self.accounts

    _orig_register(self, uid, nickname, region, level, exp, likes, **kwargs)

    acc = self.accounts.get(uid_str)
    if not acc:
        return

    acc["auth_uid"] = cred_auth_uid
    acc["account_id"] = cred_account_id

    if saved_initial is not None:
        acc["initial_exp"] = saved_initial
        acc["gained_exp"] = max(0, exp - saved_initial)
    if saved_matches > 0:
        acc["matches_played"] = saved_matches
    if saved_created:
        acc["created_at"] = saved_created

    acc["_owner"] = owner
    if is_new and "created_at" not in acc:
        acc["created_at"] = time.time()
    acc["last_update"] = time.time()

    daily_gained = _prepare_daily_state(
        uid_str, int(exp or 0), saved_match or {},
        account_id=cred_account_id, auth_uid=cred_auth_uid, token_prefix=cred_token_prefix
    )
    acc["daily_exp_gained"] = daily_gained
    acc["exp_limit"] = exp_limit
    acc["exp_limit_custom"] = any(
        k in limits for k in _limit_keys(uid_str, cred_account_id, cred_auth_uid, cred_token_prefix)
    )
    acc["exp_limit_reached"] = daily_gained >= exp_limit

    if acc["exp_limit_reached"]:
        _mark_exp_expired(uid_str, cred_account_id, cred_auth_uid, cred_token_prefix, daily_gained, exp_limit)
        acc["status"] = "EXPIRED"

    level_limits = load_level_limits()
    level_limit = _get_level_limit(uid_str, cred_account_id, cred_auth_uid, cred_token_prefix, level_limits)
    acc["level_limit"] = level_limit
    acc["level_limit_reached"] = bool(level_limit and int(level or 0) >= level_limit)
    if acc["level_limit_reached"]:
        _mark_level_expired(uid_str, cred_account_id, cred_auth_uid, cred_token_prefix, int(level or 0), level_limit)
        acc["status"] = "STOPPED"

    try:
        users = load_users()
        u = users.get(owner)
        if u:
            for saved in u.get("accounts", []):
                saved_key = str(saved.get("uid")) if saved.get("type") == "guest" else str(saved.get("token", ""))[:20]
                if saved_key == uid_str or (cred_auth_uid and saved_key == cred_auth_uid) or saved_key == cred_account_id:
                    if saved.get("initial_exp") is None:
                        saved["initial_exp"] = acc["initial_exp"]
                    saved["last_exp"] = acc["current_exp"]
                    saved["last_level"] = acc["level"]
                    saved["last_nickname"] = acc["nickname"]
                    saved["last_region"] = acc["region"]
                    saved["gained_exp"] = acc["gained_exp"]
                    saved["matches_played"] = acc["matches_played"]
                    saved["created_at"] = acc.get("created_at")
                    saved["last_update"] = time.time()
                    saved["exp_day"] = acc.get("exp_day")
                    saved["daily_initial_exp"] = acc.get("daily_initial_exp")
                    saved["daily_exp_gained"] = acc.get("daily_exp_gained", 0)
                    saved["exp_limit_reached"] = acc.get("exp_limit_reached", False)
                    break
            save_users(users)
    except Exception:
        pass


ds.BotState.register_account = _patched_register


# ==================== WORKERS ====================
async def start_user_workers(username=GLOBAL_USER):
    _rollover_daily_state()
    users = ensure_global_user()
    u = users.get(username)
    if not u:
        return

    USER_WORKERS.setdefault(username, {})
    USER_PAUSED.setdefault(username, set())
    USER_DELETED.setdefault(username, set())

    workers = USER_WORKERS[username]
    paused = USER_PAUSED[username]
    deleted = USER_DELETED[username]
    idle_logged_out = USER_IDLE_LOGGED_OUT.setdefault(username, set())
    tracker = ct.CraftlandProgressTracker()
    try:
        tracker.sanitize_false_errors(config.MAP_CODES)
    except Exception:
        pass
    success_keys = set()
    for item in tracker.get_all_success_accounts():
        if isinstance(item, dict):
            for field in ("uid", "account_id"):
                value = str(item.get(field) or "").strip()
                if value:
                    success_keys.add(value)
    main_module = sys.modules.get("main")

    for acc in u.get("accounts", []):
        key = acc.get("uid") if acc.get("type") == "guest" else acc.get("token", "")[:20]
        if not key:
            continue
        if key in paused or key in deleted or key in idle_logged_out:
            continue
        if key in USER_EXP_EXPIRED.get(username, set()) or key in USER_LEVEL_EXPIRED.get(username, set()):
            continue
        if key in workers and not workers[key].done():
            continue
        cache_key = key if acc.get("type") == "guest" else f"tok_{key}"
        cached = main_module.cache_get(cache_key) if main_module and hasattr(main_module, "cache_get") else None
        cached_id = str((cached or {}).get("account_id") or "")
        if key in success_keys or (cached_id and tracker.is_account_completed(cached_id, config.TOTAL_MATCHES)):
            continue
        if acc.get("type") == "guest":
            t = asyncio.create_task(_guest_worker(username, acc["uid"], acc["password"]))
        else:
            t = asyncio.create_task(_token_worker(username, acc["token"]))
        workers[key] = t
        bot_state.account_workers[username + "::" + key] = t
        await asyncio.sleep(0)


def _first_limit_reached(current_exp, previous_exp, daily_gained, previous_daily_gained, exp_limit, level, level_limit):
    current_exp = int(current_exp or 0)
    previous_exp = int(previous_exp if previous_exp is not None else current_exp)
    daily_gained = int(daily_gained or 0)
    previous_daily_gained = int(previous_daily_gained if previous_daily_gained is not None else daily_gained)
    exp_limit = int(exp_limit or 0)
    level = int(level or 0)
    level_limit = int(level_limit or 0)

    exp_hit = exp_limit > 0 and daily_gained >= exp_limit
    level_target = None
    if 1 <= level_limit <= len(LEVEL_EXP_THRESHOLDS):
        level_target = LEVEL_EXP_THRESHOLDS[level_limit - 1]
    level_hit = level_target is not None and current_exp >= level_target

    if not exp_hit and not level_hit:
        return None
    if exp_hit and not level_hit:
        return 'exp'
    if level_hit and not exp_hit:
        return 'level'

    exp_cross = previous_exp + max(0, exp_limit - previous_daily_gained)
    level_cross = int(level_target)
    if previous_exp < level_cross <= current_exp and previous_daily_gained < exp_limit <= daily_gained:
        return 'level' if level_cross <= exp_cross else 'exp'

    exp_distance = max(0, exp_limit - previous_daily_gained)
    level_distance = max(0, level_cross - previous_exp)
    return 'level' if level_distance <= exp_distance else 'exp'


async def _run_account_session_with_limits(username, key, account_data, label):
    import main as m
    session_started_at = time.time()
    session = asyncio.create_task(m.run_account_worker(account_data, label))
    await asyncio.sleep(0)
    stop_for_idle = False
    last_persist_at = 0.0
    last_persist_daily = -1
    previous_exp = None
    previous_daily_gained = None
    try:
        while not session.done():
            if key in USER_DELETED.get(username, set()) or key in USER_PAUSED.get(username, set()):
                session.cancel()
                break

            account_id = str(account_data.get("account_id", key))
            cred = bot_state.account_credentials.get(account_id) or {}
            auth_uid = str(cred.get("auth_uid") or "")
            token_prefix = str(cred.get("auth_token") or "")[:20]
            aliases = _limit_keys(key, account_id, auth_uid, token_prefix)
            runtime_acc = None
            for candidate in aliases:
                if candidate in bot_state.accounts:
                    runtime_acc = bot_state.accounts[candidate]
                    break

            if runtime_acc:
                if is_account_idle_for_logout(runtime_acc, session_started_at):
                    stop_for_idle = True
                    USER_IDLE_LOGGED_OUT.setdefault(username, set()).add(str(key))
                    bot_state.log(
                        f"{runtime_acc.get('nickname') or account_id} signed out after 1 hour without a completed match",
                        "warning",
                        account_id,
                    )
                    bot_state.update_status(account_id, "IDLE_LOGGED_OUT", 0)
                    session.cancel()
                    break

                current_exp = int(runtime_acc.get("current_exp", 0) or 0)
                current_level = int(runtime_acc.get("level", 0) or 0)
                today = _today_key()
                if runtime_acc.get("exp_day") != today:
                    runtime_acc["exp_day"] = today
                    runtime_acc["daily_initial_exp"] = current_exp
                    runtime_acc["daily_exp_gained"] = 0
                    runtime_acc["exp_limit_reached"] = False
                    _clear_exp_expired(aliases)

                daily_initial = int(runtime_acc.get("daily_initial_exp", current_exp) or 0)
                daily_gained = max(0, current_exp - daily_initial)
                runtime_acc["daily_exp_gained"] = daily_gained

                now = time.time()
                if daily_gained != last_persist_daily and (now - last_persist_at >= 10.0):
                    _persist_daily_state(key, account_id, auth_uid, token_prefix)
                    last_persist_at = now
                    last_persist_daily = daily_gained

                exp_limit, _ = _get_exp_limit(key, account_id, auth_uid, token_prefix)
                runtime_acc["exp_limit"] = exp_limit
                level_limit = _get_level_limit(key, account_id, auth_uid, token_prefix)
                runtime_acc["level_limit"] = level_limit
                runtime_acc["level_limit_reached"] = bool(level_limit and current_level >= level_limit)

                previous_exp_for_check = current_exp if previous_exp is None else previous_exp
                previous_daily_for_check = daily_gained if previous_daily_gained is None else previous_daily_gained
                reached = _first_limit_reached(
                    current_exp, previous_exp_for_check, daily_gained,
                    previous_daily_for_check, exp_limit, current_level, level_limit
                )
                if reached == 'level':
                    _mark_level_expired(key, account_id, auth_uid, token_prefix, current_level, level_limit)
                    _persist_daily_state(key, account_id, auth_uid, token_prefix)
                    session.cancel()
                    break
                if reached == 'exp':
                    _mark_exp_expired(key, account_id, auth_uid, token_prefix, daily_gained, exp_limit)
                    _persist_daily_state(key, account_id, auth_uid, token_prefix)
                    session.cancel()
                    break

                previous_exp = current_exp
                previous_daily_gained = daily_gained

            await asyncio.sleep(0.5)
        try:
            await session
        except asyncio.CancelledError:
            pass
    finally:
        _persist_daily_state(
            key,
            str(account_data.get("account_id", key)),
            str((bot_state.account_credentials.get(str(account_data.get("account_id", key))) or {}).get("auth_uid") or ""),
            str((bot_state.account_credentials.get(str(account_data.get("account_id", key))) or {}).get("auth_token") or "")[:20],
        )
        if not session.done():
            session.cancel()
            try:
                await session
            except (asyncio.CancelledError, Exception):
                pass
        if stop_for_idle:
            bot_state.update_status(str(account_data.get("account_id", key)), "IDLE_LOGGED_OUT", 0)
    return stop_for_idle


async def _guest_worker(username, uid, password):
    try:
        import main as m
    except Exception as e:
        print(f"[auth] Cannot import main: {e}", flush=True)
        return
    tracker = ct.CraftlandProgressTracker()
    cached_account = m.cache_get(uid)
    if tracker.is_account_completed(str(uid), config.TOTAL_MATCHES) or (cached_account and tracker.is_account_completed(str(cached_account.get("account_id") or ""), config.TOTAL_MATCHES)):
        return
    fail_streak = 0
    while True:
        try:
            if uid in USER_DELETED.get(username, set()):
                break
            if uid in USER_PAUSED.get(username, set()):
                break
            cv = _CURRENT_OWNER.set(username)
            try:
                ad = await m.process_account_uid_pass(uid, password)
                if not ad:
                    if hasattr(m, "is_account_banned") and m.is_account_banned(uid):
                        bot_state.update_status(str(uid), "BANNED")
                        break
                    fail_streak += 1
                    backoff = min(30, 5 * (2 ** min(fail_streak - 1, 3)))
                    await asyncio.sleep(backoff)
                    continue
                fail_streak = 0

                acc_id = str(ad.get("account_id", ""))
                if uid in USER_DELETED.get(username, set()) or acc_id in USER_DELETED.get(username, set()):
                    break
                if uid in USER_PAUSED.get(username, set()) or acc_id in USER_PAUSED.get(username, set()):
                    break
                if tracker.is_account_completed(acc_id, config.TOTAL_MATCHES) or tracker.is_account_completed(str(uid), config.TOTAL_MATCHES):
                    if hasattr(m, "wait_bg_udp_tasks"):
                        await m.wait_bg_udp_tasks(str(uid))
                        if acc_id and str(acc_id) != str(uid):
                            await m.wait_bg_udp_tasks(acc_id)
                    break

                idle_logged_out = await _run_account_session_with_limits(username, uid, ad, acc_id or uid)
                if idle_logged_out or uid in USER_IDLE_LOGGED_OUT.get(username, set()):
                    break
                if tracker.is_account_completed(acc_id, config.TOTAL_MATCHES) or tracker.is_account_completed(str(uid), config.TOTAL_MATCHES):
                    if hasattr(m, "wait_bg_udp_tasks"):
                        await m.wait_bg_udp_tasks(str(uid))
                        if acc_id and str(acc_id) != str(uid):
                            await m.wait_bg_udp_tasks(acc_id)
                    break
                if uid in USER_EXP_EXPIRED.get(username, set()):
                    break
                await asyncio.sleep(0.1)
            finally:
                _CURRENT_OWNER.reset(cv)
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"[auth] Guest worker error: {type(e).__name__}: {e}", flush=True)
            await asyncio.sleep(10)


async def _token_worker(username, token):
    try:
        import main as m
    except Exception as e:
        print(f"[auth] Cannot import main: {e}", flush=True)
        return
    tracker = ct.CraftlandProgressTracker()
    cached_account = m.cache_get(f"tok_{token[:20]}")
    if cached_account and tracker.is_account_completed(str(cached_account.get("account_id") or ""), config.TOTAL_MATCHES):
        return
    while True:
        try:
            key = token[:20]
            if key in USER_DELETED.get(username, set()):
                break
            if key in USER_PAUSED.get(username, set()):
                break
            cv = _CURRENT_OWNER.set(username)
            try:
                ad = await m.process_account_token(token)
                if not ad:
                    await asyncio.sleep(15)
                    continue

                acc_id = str(ad.get("account_id", ""))
                if key in USER_DELETED.get(username, set()) or acc_id in USER_DELETED.get(username, set()):
                    break
                if key in USER_PAUSED.get(username, set()) or acc_id in USER_PAUSED.get(username, set()):
                    break
                if tracker.is_account_completed(acc_id, config.TOTAL_MATCHES):
                    if hasattr(m, "wait_bg_udp_tasks"):
                        if acc_id:
                            await m.wait_bg_udp_tasks(acc_id)
                    break

                idle_logged_out = await _run_account_session_with_limits(username, key, ad, acc_id)
                if idle_logged_out or key in USER_IDLE_LOGGED_OUT.get(username, set()):
                    break
                if tracker.is_account_completed(acc_id, config.TOTAL_MATCHES):
                    if hasattr(m, "wait_bg_udp_tasks"):
                        if acc_id:
                            await m.wait_bg_udp_tasks(acc_id)
                    break
                if (key in USER_EXP_EXPIRED.get(username, set()) or acc_id in USER_EXP_EXPIRED.get(username, set()) or
                    key in USER_LEVEL_EXPIRED.get(username, set()) or acc_id in USER_LEVEL_EXPIRED.get(username, set())):
                    break
                await asyncio.sleep(0.1)
            finally:
                _CURRENT_OWNER.reset(cv)
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"[auth] Token worker error: {type(e).__name__}: {e}", flush=True)
            await asyncio.sleep(10)


# ==================== ROUTES ====================
async def h_root(req):
    html = _load_index_html()
    if not html:
        return web.Response(
            text=(
                "Dashboard template not found. Expected index.html beside auth_layer.py."
            ),
            status=500,
            content_type="text/plain",
        )
    return web.Response(text=html, content_type="text/html")


async def h_catch_all(req):
    if req.path.startswith("/api/"):
        return web.json_response({"error": "not found"}, status=404)
    raise web.HTTPFound("/")


# ==================== STATS ====================
_STATS_CACHE = None
_STATS_CACHE_TIME = 0.0
_VALID_MAPS_CACHE = None

async def h_stats(req):
    global _STATS_CACHE, _STATS_CACHE_TIME, _VALID_MAPS_CACHE
    now = time.time()
    if _STATS_CACHE is not None and (now - _STATS_CACHE_TIME) < 1.5:
        return web.json_response(_STATS_CACHE)

    un = GLOBAL_USER
    rolled_over = _rollover_daily_state()
    users = ensure_global_user()
    u = users.get(un, {})
    paused = USER_PAUSED.get(un, set())
    deleted = USER_DELETED.get(un, set())

    if un not in USER_WORKERS or rolled_over:
        asyncio.create_task(start_user_workers(un))

    limits = load_level_limits()
    exp_limits = load_exp_limits()
    out = []
    seen_keys = set()
    total_gained = 0
    total_matches = 0

    tracker = ct.CraftlandProgressTracker()
    tracker._refresh()
    if _VALID_MAPS_CACHE is None:
        _VALID_MAPS_CACHE = ct.audit_configured_maps(config.MAP_CODES)
    valid_maps, invalid_maps = _VALID_MAPS_CACHE

    def _calc_rate(gained, started):
        try:
            elapsed_min = max(0.1, (now - float(started or now)) / 60.0)
            return round(gained / elapsed_min, 2) if gained > 0 else 0
        except Exception:
            return 0

    for uid, a in list(ds.bot_state.accounts.items()):
        if uid in deleted:
            continue
        is_paused = uid in paused
        status = "PAUSED" if is_paused else ("STOPPED" if any(k in USER_LEVEL_EXPIRED.get(un, set()) for k in _limit_keys(uid, a.get("account_id"), a.get("auth_uid"))) else ("EXPIRED" if any(k in USER_EXP_EXPIRED.get(un, set()) for k in _limit_keys(uid, a.get("account_id"), a.get("auth_uid"))) else a.get("status", "LIVE")))
        created_at = a.get("created_at") or now
        gained = int(a.get("gained_exp", 0) or 0)
        played = int(a.get("matches_played", 0) or 0)
        total_gained += gained
        total_matches += played

        cred = ds.bot_state.account_credentials.get(str(uid)) or {}
        auth_uid = str(a.get("auth_uid") or cred.get("auth_uid") or "")
        account_id = str(a.get("account_id") or cred.get("account_id") or uid)
        display_uid = account_id or uid
        auth_token_prefix = str(cred.get("auth_token", ""))[:20] if cred.get("auth_token") else ""

        # Craftland Follower campaign progress
        c_prog = tracker.get_account_progress(str(account_id or uid))
        c_comp_distinct = list(dict.fromkeys(ct.normalize_map_code(c).split("#")[0] for c in c_prog.get("completed_maps", []) if c))
        c_err = c_prog.get("errored_maps", [])
        c_done = len(c_comp_distinct) >= config.TOTAL_MATCHES
        c_next = tracker.get_next_unplayed_map(str(account_id or uid), valid_maps, total_required=config.TOTAL_MATCHES)

        craftland_data = {
            "completed_count": min(config.TOTAL_MATCHES, len(c_comp_distinct)),
            "total_required": config.TOTAL_MATCHES,
            "completed_maps": c_comp_distinct,
            "errored_maps": c_err,
            "is_completed": c_done,
            "current_map": (f"Map {c_next['index']:02d}" if c_next else ("COMPLETED (20/20)" if c_done else "ALL_COMPLETED")),
            "current_map_code": c_next["clean_code"] if c_next else "",
            "current_map_index": c_next["index"] if c_next else None,
            "current_cluster": c_next.get("cluster", "-") if c_next else "-",
            "remaining_count": max(0, config.TOTAL_MATCHES - len(c_comp_distinct)),
        }

        out.append({
            "uid": str(display_uid),
            "display_uid": str(display_uid),
            "auth_uid": auth_uid or str(uid),
            "actual_uid": account_id,
            "account_id": account_id,
            "auth_token_prefix": auth_token_prefix,
            "nickname": a.get("nickname", "?"),
            "region": a.get("region", "BD"),
            "level": a.get("level", 1),
            "initial_exp": int(a.get("initial_exp", 0) or 0),
            "current_exp": int(a.get("current_exp", 0) or 0),
            "gained_exp": gained,
            "matches_played": played,
            "status": status,
            "active_matches": int(a.get("active_matches", 0) or 0),
            "created_at": created_at,
            "last_update": a.get("last_update"),
            "craftland": craftland_data,
            "level_limit": _get_level_limit(str(display_uid), str(account_id), auth_uid, auth_token_prefix, limits),
            "level_limit_reached": bool(any(k in USER_LEVEL_EXPIRED.get(un, set()) for k in _limit_keys(str(display_uid), str(account_id), auth_uid, auth_token_prefix))),
            "exp_limit": _get_exp_limit(str(display_uid), str(account_id), auth_uid, auth_token_prefix, exp_limits)[0],
            "exp_limit_custom": _get_exp_limit(str(display_uid), str(account_id), auth_uid, auth_token_prefix, exp_limits)[1],
            "daily_exp_gained": int(a.get("daily_exp_gained", 0) or 0),
            "daily_exp_remaining": max(0, _get_exp_limit(str(display_uid), str(account_id), auth_uid, auth_token_prefix, exp_limits)[0] - int(a.get("daily_exp_gained", 0) or 0)),
            "exp_limit_reached": bool(a.get("exp_limit_reached", False)),
            "exp_rate_per_min": _calc_rate(gained, created_at),
            "task_started_at": created_at,
            "last_match_at": a.get("last_update") or created_at,
        })
        for k in (str(uid), str(display_uid), str(account_id), auth_uid, auth_token_prefix):
            if k:
                seen_keys.add(k)

    for acc in u.get("accounts", []):
        acc_type = acc.get("type")
        key = acc.get("uid") if acc_type == "guest" else acc.get("token", "")[:20]
        if not key:
            continue
        key_str = str(key)
        acc_id_str = str(acc.get("account_id") or "")
        cred_for_key = ds.bot_state.account_credentials.get(key_str) or (ds.bot_state.account_credentials.get(acc_id_str) if acc_id_str else {}) or {}
        linked_acc_id = str(cred_for_key.get("account_id") or acc_id_str)
        linked_auth_uid = str(cred_for_key.get("auth_uid") or (key_str if acc_type == "guest" else ""))
        linked_token = str(cred_for_key.get("auth_token", "") or (key_str if acc_type == "token" else ""))[:20]

        if (key_str in seen_keys or 
            (linked_acc_id and linked_acc_id in seen_keys) or 
            (linked_auth_uid and linked_auth_uid in seen_keys) or 
            (linked_token and linked_token in seen_keys) or 
            key_str in deleted):
            continue

        for k in (key_str, linked_acc_id, linked_auth_uid, linked_token):
            if k:
                seen_keys.add(k)

        is_paused = key_str in paused
        saved_exp = int(acc.get("last_exp", 0) or 0)
        saved_level = int(acc.get("last_level", 1) or 1)
        saved_nickname = acc.get("last_nickname", "Loading...")
        saved_region = acc.get("last_region", "BD")
        saved_initial = int(acc.get("initial_exp", saved_exp) or 0)
        saved_gained = int(acc.get("gained_exp", max(0, saved_exp - saved_initial)) or 0)
        saved_played = int(acc.get("matches_played", 0) or 0)
        saved_created = acc.get("created_at") or now
        saved_updated = acc.get("last_update")

        c_prog = tracker.get_account_progress(key_str)
        c_comp_distinct = list(dict.fromkeys(ct.normalize_map_code(c).split("#")[0] for c in c_prog.get("completed_maps", []) if c))
        c_err = c_prog.get("errored_maps", [])
        c_done = len(c_comp_distinct) >= config.TOTAL_MATCHES
        c_next = tracker.get_next_unplayed_map(key_str, valid_maps, total_required=config.TOTAL_MATCHES)

        craftland_data = {
            "completed_count": min(config.TOTAL_MATCHES, len(c_comp_distinct)),
            "total_required": config.TOTAL_MATCHES,
            "completed_maps": c_comp_distinct,
            "errored_maps": c_err,
            "is_completed": c_done,
            "current_map": (f"Map {c_next['index']:02d}" if c_next else ("COMPLETED (20/20)" if c_done else "ALL_COMPLETED")),
            "current_map_code": c_next["clean_code"] if c_next else "",
            "current_map_index": c_next["index"] if c_next else None,
            "current_cluster": c_next.get("cluster", "-") if c_next else "-",
            "remaining_count": max(0, config.TOTAL_MATCHES - len(c_comp_distinct)),
        }

        out.append({
            "uid": key_str,
            "display_uid": key_str,
            "auth_uid": key_str,
            "actual_uid": key_str,
            "account_id": key_str,
            "auth_token_prefix": key_str if acc_type == "token" else "",
            "nickname": saved_nickname,
            "region": saved_region,
            "level": saved_level,
            "initial_exp": saved_initial,
            "current_exp": saved_exp,
            "gained_exp": saved_gained,
            "matches_played": saved_played,
            "status": "PAUSED" if is_paused else ("IDLE_LOGGED_OUT" if key_str in USER_IDLE_LOGGED_OUT.get(un, set()) else ("STOPPED" if any(k in USER_LEVEL_EXPIRED.get(un, set()) for k in _limit_keys(key_str)) else ("EXPIRED" if any(k in USER_EXP_EXPIRED.get(un, set()) for k in _limit_keys(key_str)) else "CONNECTING"))),
            "active_matches": 0,
            "created_at": saved_created,
            "last_update": saved_updated,
            "craftland": craftland_data,
            "level_limit": _get_level_limit(key_str, key_str, key_str, key_str if acc_type == "token" else "", limits),
            "level_limit_reached": bool(any(k in USER_LEVEL_EXPIRED.get(un, set()) for k in _limit_keys(key_str))),
            "exp_limit": _get_exp_limit(key_str, key_str, key_str, key_str if acc_type == "token" else "", exp_limits)[0],
            "exp_limit_custom": _get_exp_limit(key_str, key_str, key_str, key_str if acc_type == "token" else "", exp_limits)[1],
            "daily_exp_gained": int(acc.get("daily_exp_gained", 0) or 0),
            "daily_exp_remaining": max(0, _get_exp_limit(key_str, key_str, key_str, key_str if acc_type == "token" else "", exp_limits)[0] - int(acc.get("daily_exp_gained", 0) or 0)),
            "exp_limit_reached": bool(acc.get("exp_limit_reached", False)),
            "exp_rate_per_min": _calc_rate(saved_gained, saved_created),
            "task_started_at": saved_created,
            "last_match_at": saved_updated,
        })

    out.sort(key=lambda x: x.get("gained_exp", 0), reverse=True)
    # Only count accounts that have successfully logged in and are actively loaded
    active_logged_in_count = sum(
        1 for item in out
        if item.get("status") in ("ONLINE", "SEARCHING", "QUEUED", "ROOM_PREPARED", "COUNTDOWN", "IN_MATCH")
        and not item.get("craftland", {}).get("is_completed")
        and int(item.get("craftland", {}).get("completed_count", 0) or 0) < config.TOTAL_MATCHES
    )
    resp_data = {
        "username": un,
        "slots": GLOBAL_SLOTS,
        "seconds_left": GLOBAL_EXPIRES - int(now),
        "expired": False,
        "accounts": out,
        "completed_accounts": [
            item for item in out
            if item.get("craftland", {}).get("is_completed")
            or int(item.get("craftland", {}).get("completed_count", 0) or 0) >= config.TOTAL_MATCHES
        ],
        "active_accounts": active_logged_in_count,
        "running_accounts": active_logged_in_count,
        "total_accounts": len(out),
        "total_gained_exp": total_gained,
        "total_matches": total_matches,
        "uptime": int(now - ds.bot_state.start_time),
        "craftland_summary": {
            "total_maps": config.TOTAL_MATCHES,
            "valid_maps_count": len(valid_maps),
            "invalid_maps_count": len(invalid_maps),
            "success_accounts_count": len(tracker.get_all_success_accounts()),
            "active_logged_in_count": active_logged_in_count,
            "processing_accounts_count": active_logged_in_count,
            "total_accounts_count": len(out),
            "total_matches_played": total_matches,
        },
    }
    _STATS_CACHE = resp_data
    _STATS_CACHE_TIME = now
    return web.json_response(resp_data)


# ==================== ACCOUNT: ADD (NO LIMIT) ====================
async def h_acc_add(req):
    un = GLOBAL_USER
    users = ensure_global_user()
    u = users.get(un)
    if not u:
        return web.json_response({"status": "error", "error": "Internal error"})
    try:
        d = await req.json()
    except Exception:
        return web.json_response({"status": "error", "error": "Invalid JSON"})
    accs = u.setdefault("accounts", [])

    # ✅ Slot limit removed — unlimited accounts allowed

    USER_DELETED.setdefault(un, set())
    USER_PAUSED.setdefault(un, set())
    USER_IDLE_LOGGED_OUT.setdefault(un, set())

    def _clear_all_keys_for(uid_or_token):
        keys = {str(uid_or_token)}
        keys.add(str(uid_or_token)[:20])
        try:
            cred = ds.bot_state.account_credentials.get(str(uid_or_token))
            if cred:
                if cred.get("account_id"):
                    keys.add(str(cred.get("account_id")))
                if cred.get("auth_uid"):
                    keys.add(str(cred.get("auth_uid")))
                if cred.get("auth_token"):
                    keys.add(str(cred.get("auth_token"))[:20])
        except Exception:
            pass
        for k in keys:
            USER_DELETED[un].discard(k)
            USER_PAUSED[un].discard(k)
            USER_IDLE_LOGGED_OUT[un].discard(k)
            try:
                ds.cache_invalidate(k)
            except Exception:
                pass
        return keys

    if "uid" in d and "password" in d:
        uid = str(d["uid"]).strip()
        pw = str(d["password"]).strip()
        if not uid or not pw:
            return web.json_response({"status": "error", "error": "UID And Password Required"})
        for a in accs:
            if a.get("type") == "guest" and str(a.get("uid")) == uid:
                if uid in USER_DELETED.get(un, set()):
                    break
                return web.json_response({"status": "ok", "uid": uid, "already_exists": True})
        _clear_all_keys_for(uid)
        accs.append({"type": "guest", "uid": uid, "password": pw, "created_at": time.time()})
        print(f"[api] Account add uid={uid} (guest)", flush=True)
    elif "token" in d:
        tk = str(d["token"]).strip()
        if not tk:
            return web.json_response({"status": "error", "error": "Token Required"})
        prefix = tk[:20]
        for a in accs:
            if a.get("type") == "token" and a.get("token") == tk:
                if prefix in USER_DELETED.get(un, set()):
                    break
                return web.json_response({"status": "ok", "uid": prefix, "already_exists": True})
        _clear_all_keys_for(tk)
        accs.append({"type": "token", "token": tk, "created_at": time.time()})
        print(f"[api] Account add token={prefix}...", flush=True)
    else:
        return web.json_response({"status": "error", "error": "Invalid Payload"})

    u["accounts"] = accs
    users[un] = u
    save_users(users)
    asyncio.create_task(start_user_workers(un))
    return web.json_response({"status": "ok"})


# ==================== ACCOUNT: DELETE ====================
async def h_acc_del(req):
    un = GLOBAL_USER
    users = ensure_global_user()
    u = users.get(un)
    if not u:
        return web.json_response({"status": "error", "error": "Internal error"})

    try:
        d = await req.json()
    except Exception:
        return web.json_response({"status": "error", "error": "Invalid JSON"})

    requested = str(d.get("uid", "")).strip()
    if not requested:
        return web.json_response({"status": "error", "error": "Missing UID"})

    USER_DELETED.setdefault(un, set())
    USER_PAUSED.setdefault(un, set())
    workers = USER_WORKERS.setdefault(un, {})

    keys = {requested, requested[:20]}
    matched_credentials = []

    def _cred_matches(cred):
        if not isinstance(cred, dict):
            return False
        vals = {
            str(cred.get("account_id", "")),
            str(cred.get("auth_uid", "")),
            str(cred.get("auth_token", ""))[:20],
            str(cred.get("token", ""))[:20],
        }
        vals.discard("")
        return requested in vals or requested[:20] in vals

    for alias, cred in list(ds.bot_state.account_credentials.items()):
        if _cred_matches(cred):
            matched_credentials.append(cred)
            keys.add(str(alias))
            if cred.get("account_id"):
                keys.add(str(cred["account_id"]))
            if cred.get("auth_uid"):
                keys.add(str(cred["auth_uid"]))
            if cred.get("auth_token"):
                keys.add(str(cred["auth_token"])[:20])

    for acc in u.get("accounts", []):
        if not isinstance(acc, dict):
            continue
        acc_type = acc.get("type")
        acc_uid = str(acc.get("uid", "")).strip()
        token = str(acc.get("token", "")).strip()
        token_prefix = token[:20]
        if ((acc_type == "guest" and acc_uid in keys) or
                (acc_type == "token" and token_prefix in keys)):
            if acc_uid:
                keys.add(acc_uid)
            if token_prefix:
                keys.add(token_prefix)

    for k in list(keys):
        if k:
            USER_DELETED[un].add(str(k))
            USER_PAUSED[un].discard(str(k))

    tasks = []
    for k in list(keys):
        task = workers.pop(str(k), None)
        if task is not None:
            tasks.append(task)

    for registry_key, task in list(bot_state.account_workers.items()):
        key_text = str(registry_key)
        if not key_text.startswith(un + "::"):
            continue
        suffix = key_text.split("::", 1)[1]
        if suffix in keys:
            bot_state.account_workers.pop(registry_key, None)
            if task is not None:
                tasks.append(task)

    unique_tasks = []
    seen_tasks = set()
    for task in tasks:
        marker = id(task)
        if marker not in seen_tasks:
            seen_tasks.add(marker)
            unique_tasks.append(task)

    for task in unique_tasks:
        if not task.done():
            task.cancel()
    for task in unique_tasks:
        if not task.done():
            try:
                await asyncio.wait_for(task, timeout=5)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass

    for alias, cred in list(ds.bot_state.account_credentials.items()):
        if cred in matched_credentials or _cred_matches(cred):
            ds.bot_state.account_credentials.pop(alias, None)

    for k in list(keys):
        if not k:
            continue
        try:
            ds.cache_invalidate(str(k))
        except Exception:
            pass
        try:
            ds.cache_invalidate("tok_" + str(k)[:20])
        except Exception:
            pass

    removed = False
    removed_data = None
    remaining = []
    for acc in u.get("accounts", []):
        if not isinstance(acc, dict):
            remaining.append(acc)
            continue
        acc_type = acc.get("type")
        acc_uid = str(acc.get("uid", "")).strip()
        token = str(acc.get("token", "")).strip()
        token_prefix = token[:20]
        match = ((acc_type == "guest" and (acc_uid in keys or acc_uid == requested)) or
                 (acc_type == "token" and (token_prefix in keys or token_prefix == requested[:20])))
        if match and not removed:
            removed = True
            removed_data = {
                "type": acc_type,
                "uid": acc_uid if acc_type == "guest" else token_prefix,
                "password": acc.get("password"),
                "token": acc.get("token"),
            }
            continue
        remaining.append(acc)

    u["accounts"] = remaining
    users[un] = u
    save_users(users)

    for account_key, account in list(bot_state.accounts.items()):
        key_text = str(account_key)
        remove = key_text in keys
        if not remove and isinstance(account, dict):
            account_id = str(account.get("account_id", ""))
            auth_uid = str(account.get("auth_uid", ""))
            remove = account_id in keys or auth_uid in keys
        if remove:
            bot_state.accounts.pop(account_key, None)

    limits = load_level_limits()
    changed_limits = False
    for limit_key in list(limits.keys()):
        if str(limit_key) in keys:
            limits.pop(limit_key, None)
            changed_limits = True
    if changed_limits:
        save_level_limits(limits)

    exp_limits = load_exp_limits()
    changed_exp_limits = False
    for limit_key in list(exp_limits.keys()):
        raw = str(limit_key)
        if raw in keys or raw.startswith("tok_") and raw[4:] in keys:
            exp_limits.pop(limit_key, None)
            changed_exp_limits = True
    if changed_exp_limits:
        save_exp_limits(exp_limits)

    _clear_exp_expired(keys)
    _clear_level_expired(keys)

    bot_state.log(f"Account {requested} permanently removed from rotation and runtime state.", "warning", requested)
    return web.json_response({
        "status": "ok",
        "removed": removed,
        "removed_account": removed_data,
        "deleted_keys": len(keys),
    })


# ==================== PAUSE ====================
async def h_acc_pause(req):
    un = GLOBAL_USER
    try:
        d = await req.json()
    except Exception:
        return web.json_response({"status": "error", "error": "Invalid JSON"})
    uid = str(d.get("uid", "")).strip()
    if not uid:
        return web.json_response({"status": "error", "error": "Missing UID"})

    real_uid = None
    real_token_prefix = None
    try:
        cred = ds.bot_state.account_credentials.get(uid)
        if cred:
            if cred.get("auth_uid"):
                real_uid = str(cred.get("auth_uid"))
            if cred.get("auth_token"):
                real_token_prefix = str(cred.get("auth_token"))[:20]
    except Exception:
        pass

    USER_PAUSED.setdefault(un, set())
    USER_PAUSED[un].add(uid)
    if real_uid:
        USER_PAUSED[un].add(real_uid)
    if real_token_prefix:
        USER_PAUSED[un].add(real_token_prefix)

    keys_to_kill = [uid]
    if real_uid:
        keys_to_kill.append(real_uid)
    if real_token_prefix:
        keys_to_kill.append(real_token_prefix)

    workers = USER_WORKERS.get(un, {})
    for k in keys_to_kill:
        t = workers.pop(k, None)
        if t and not t.done():
            t.cancel()
            try:
                await asyncio.wait_for(t, timeout=5)
            except Exception:
                pass

    for key in list(bot_state.account_workers.keys()):
        if str(key).startswith(un + "::"):
            suffix = str(key).split("::", 1)[1]
            if suffix in keys_to_kill:
                t = bot_state.account_workers.pop(key, None)
                if t and not t.done():
                    t.cancel()
                    try:
                        await asyncio.wait_for(t, timeout=3)
                    except Exception:
                        pass

    for k in keys_to_kill:
        if k in bot_state.accounts:
            bot_state.accounts[k]["status"] = "PAUSED"

    return web.json_response({"status": "ok"})


# ==================== RESUME ====================
async def h_acc_resume(req):
    un = GLOBAL_USER
    try:
        d = await req.json()
    except Exception:
        return web.json_response({"status": "error", "error": "Invalid JSON"})
    uid = str(d.get("uid", "")).strip()
    if not uid:
        return web.json_response({"status": "error", "error": "Missing UID"})

    keys = _resolve_account_aliases(uid) or {uid}

    USER_IDLE_LOGGED_OUT.setdefault(un, set())
    if un in USER_PAUSED:
        for k in keys:
            USER_PAUSED[un].discard(k)
            USER_IDLE_LOGGED_OUT[un].discard(k)
    if un in USER_DELETED:
        for k in keys:
            USER_DELETED[un].discard(k)

    _rollover_daily_state()
    exp_limit, _ = _get_exp_limit(uid)
    level_limit = _get_level_limit(uid)
    runtime = next((bot_state.accounts[k] for k in keys if k in bot_state.accounts), None)
    if runtime:
        daily = int(runtime.get("daily_exp_gained", 0) or 0)
        level = int(runtime.get("level", 0) or 0)
        if daily >= exp_limit:
            _mark_exp_expired(uid, daily_gained=daily, limit=exp_limit)
            return web.json_response({"status": "error", "error": "Daily EXP limit reached."}, status=409)
        if level_limit and level >= level_limit:
            _mark_level_expired(uid, level=level, limit=level_limit)
            return web.json_response({"status": "error", "error": "Level limit reached."}, status=409)

    _clear_exp_expired(keys)
    _clear_level_expired(keys)
    asyncio.create_task(start_user_workers(un))
    return web.json_response({"status": "ok"})


# ==================== REFRESH ====================
async def h_acc_refresh(req):
    try:
        d = await req.json()
    except Exception:
        return web.json_response({"status": "error", "error": "Invalid JSON"})
    uid = str(d.get("uid", "")).strip()
    if not uid:
        return web.json_response({"status": "error", "error": "Missing UID"})
    try:
        import main as m
        cred = ds.bot_state.account_credentials.get(uid)
        if not cred:
            for k, v in list(ds.bot_state.account_credentials.items()):
                if str(v.get("account_id", "")) == uid or str(v.get("auth_uid", "")) == uid:
                    cred = v
                    break
        if cred:
            await m.refresh_account_profile(cred)
    except Exception as e:
        print(f"[api] refresh error: {e}", flush=True)
    return web.json_response({"status": "ok"})


# ==================== LIMIT ====================
async def h_acc_limit(req):
    un = GLOBAL_USER
    try:
        d = await req.json()
    except Exception:
        return web.json_response({"status": "error", "error": "Invalid JSON"})
    uid = str(d.get("uid", "")).strip()
    if not uid:
        return web.json_response({"status": "error", "error": "Missing UID"})

    limits = load_level_limits()
    value = d.get("limit")
    aliases = _resolve_account_aliases(uid)
    if not aliases:
        aliases = {uid}

    if value is None or str(value).strip() == "":
        for key in aliases:
            limits.pop(key, None)
    else:
        try:
            lim = int(str(value).strip())
        except (ValueError, TypeError):
            return web.json_response({"status": "error", "error": "Invalid limit"})
        if lim < 1 or lim > 100:
            return web.json_response({"status": "error", "error": "Limit must be 1-100"})
        for key in aliases:
            limits[key] = lim
    save_level_limits(limits)

    _clear_level_expired(aliases)
    level_limit = _get_level_limit(uid, limits=limits)
    current_level = 0
    runtime_key = None
    for key in aliases:
        if key in bot_state.accounts:
            runtime_key = key
            break
    if runtime_key:
        runtime = bot_state.accounts[runtime_key]
        current_level = int(runtime.get("level", 0) or 0)
        runtime["level_limit"] = level_limit
        runtime["level_limit_reached"] = bool(level_limit and current_level >= level_limit)
        if level_limit and current_level >= level_limit:
            _mark_level_expired(uid, account_id=runtime.get("account_id"), auth_uid=runtime.get("auth_uid"), token_prefix=str(runtime.get("auth_token", ""))[:20], level=current_level, limit=level_limit)
            await _cancel_account_workers(un, aliases)
        else:
            asyncio.create_task(start_user_workers(un))
    else:
        asyncio.create_task(start_user_workers(un))

    return web.json_response({"status": "ok", "limit": level_limit})


# ==================== DAILY EXP LIMIT ====================
async def h_acc_exp_limit(req):
    try:
        d = await req.json()
    except Exception:
        return web.json_response({"status": "error", "error": "Invalid JSON"})
    uid = str(d.get("uid", "")).strip()
    if not uid:
        return web.json_response({"status": "error", "error": "Missing UID"})

    limits = load_exp_limits()
    value = d.get("limit")
    aliases = _resolve_account_aliases(uid)
    if not aliases:
        aliases = {uid}

    if value is None or str(value).strip() == "":
        for key in list(aliases):
            limits.pop(str(key), None)
            limits.pop("tok_" + str(key), None)
        custom = False
    else:
        try:
            lim = int(str(value).strip())
        except (TypeError, ValueError):
            return web.json_response({"status": "error", "error": "EXP limit must be a whole number"})
        if lim < 1 or lim > MAX_DAILY_EXP_LIMIT:
            return web.json_response({"status": "error", "error": f"EXP limit must be between 1 and {MAX_DAILY_EXP_LIMIT:,}"})
        for key in aliases:
            limits[str(key)] = lim
        custom = True

    save_exp_limits(limits)
    _rollover_daily_state()

    daily = 0
    runtime = None
    for key in aliases:
        if key in bot_state.accounts:
            runtime = bot_state.accounts[key]
            break
    if runtime is not None:
        daily = int(runtime.get("daily_exp_gained", 0) or 0)
    else:
        users_now = ensure_global_user()
        for saved in users_now.get(GLOBAL_USER, {}).get("accounts", []):
            saved_key = str(saved.get("uid")) if saved.get("type") == "guest" else str(saved.get("token", ""))[:20]
            if saved_key in aliases:
                daily = int(saved.get("daily_exp_gained", 0) or 0)
                break

    new_limit, _ = _get_exp_limit(uid, limits=limits)
    if daily < new_limit:
        _clear_exp_expired(aliases)
        for key in aliases:
            if key in bot_state.accounts:
                bot_state.accounts[key]["exp_limit_reached"] = False
                bot_state.accounts[key]["exp_limit"] = new_limit
        asyncio.create_task(start_user_workers(GLOBAL_USER))
    else:
        _mark_exp_expired(uid, daily_gained=daily, limit=new_limit)
        await _cancel_account_workers(GLOBAL_USER, aliases)

    return web.json_response({"status": "ok", "limit": new_limit, "custom": custom})


# ==================== START ====================
async def h_acc_start(req):
    un = GLOBAL_USER
    try:
        d = await req.json()
    except Exception:
        return web.json_response({"status": "error", "error": "Invalid JSON"})
    uid = str(d.get("uid", "")).strip()
    if not uid:
        return web.json_response({"status": "error", "error": "Missing UID"})

    _rollover_daily_state()
    USER_PAUSED.setdefault(un, set())
    USER_DELETED.setdefault(un, set())
    USER_IDLE_LOGGED_OUT.setdefault(un, set())

    aliases = {uid}
    for key, value in list(bot_state.account_credentials.items()):
        if not isinstance(value, dict):
            continue
        known = {
            str(key).strip(),
            str(value.get("account_id") or "").strip(),
            str(value.get("auth_uid") or "").strip(),
            str(value.get("auth_token") or "")[:20],
        }
        known.discard("")
        if uid in known or aliases.intersection(known):
            aliases.update(known)

    for key in aliases:
        USER_PAUSED[un].discard(key)
        USER_DELETED[un].discard(key)
        USER_IDLE_LOGGED_OUT[un].discard(key)

    cred = bot_state.account_credentials.get(uid) or {}
    account_id = str(cred.get("account_id") or uid)
    auth_uid = str(cred.get("auth_uid") or "")
    token_prefix = str(cred.get("auth_token") or "")[:20]

    for key, value in list(bot_state.account_credentials.items()):
        if not isinstance(value, dict):
            continue
        known = {
            str(key).strip(),
            str(value.get("account_id") or "").strip(),
            str(value.get("auth_uid") or "").strip(),
            str(value.get("auth_token") or "")[:20],
        }
        known.discard("")
        if uid in known or aliases.intersection(known):
            account_id = str(value.get("account_id") or account_id)
            auth_uid = str(value.get("auth_uid") or auth_uid)
            token_prefix = str(value.get("auth_token") or token_prefix)[:20]
            break

    exp_limit, _ = _get_exp_limit(uid, account_id, auth_uid, token_prefix)
    runtime = None
    for key in (account_id, uid, auth_uid, token_prefix):
        if key and key in bot_state.accounts:
            runtime = bot_state.accounts.get(key)
            break
    daily = int((runtime or {}).get("daily_exp_gained", 0) or 0)
    if daily >= exp_limit:
        _mark_exp_expired(uid, account_id, auth_uid, token_prefix, daily, exp_limit)
        return web.json_response({"status": "error", "error": "Daily EXP limit reached. It will reset on the next day or after you increase the EXP limit."}, status=409)

    _clear_exp_expired(_limit_keys(uid, account_id, auth_uid, token_prefix))
    asyncio.create_task(start_user_workers(un))
    return web.json_response({"status": "ok"})


# ==================== RESTORE ====================
async def h_acc_restore(req):
    un = GLOBAL_USER
    users = ensure_global_user()
    u = users.get(un)
    if not u:
        return web.json_response({"status": "error", "error": "Internal error"})
    try:
        d = await req.json()
    except Exception:
        return web.json_response({"status": "error", "error": "Invalid JSON"})

    backup = d.get("account") or {}
    acc_type = str(backup.get("type", "")).strip().lower()
    uid = str(backup.get("uid", "")).strip()
    token = str(backup.get("token", "")).strip()
    password = str(backup.get("password", "")).strip()

    if acc_type not in {"guest", "token"}:
        return web.json_response({"status": "error", "error": "Invalid account backup"})
    if acc_type == "guest" and (not uid or not password):
        return web.json_response({"status": "error", "error": "Incomplete guest account backup"})
    if acc_type == "token" and not token:
        return web.json_response({"status": "error", "error": "Incomplete token account backup"})

    USER_DELETED.setdefault(un, set())
    USER_PAUSED.setdefault(un, set())
    USER_WORKERS.setdefault(un, {})

    key = uid if acc_type == "guest" else token[:20]
    USER_EXP_EXPIRED.setdefault(un, set())
    USER_EXP_EXPIRED[un].discard(key)
    USER_DELETED[un].discard(key)
    USER_PAUSED[un].discard(key)

    accs = u.setdefault("accounts", [])
    duplicate = False
    for acc in accs:
        if acc_type == "guest" and acc.get("type") == "guest" and str(acc.get("uid", "")) == uid:
            duplicate = True
            break
        if acc_type == "token" and acc.get("type") == "token" and str(acc.get("token", "")) == token:
            duplicate = True
            break

    if not duplicate:
        restored = {"type": acc_type, "created_at": time.time()}
        if acc_type == "guest":
            restored.update({"uid": uid, "password": password})
        else:
            restored["token"] = token
        accs.append(restored)
        u["accounts"] = accs
        users[un] = u
        save_users(users)

    try:
        ds.cache_invalidate(key)
        if acc_type == "token":
            ds.cache_invalidate(f"tok_{key}")
    except Exception:
        pass

    asyncio.create_task(start_user_workers(un))
    return web.json_response({"status": "ok", "uid": key, "restored": True})


# ==================== BULK ADD (NO LIMIT) ====================
async def h_acc_bulk_add(req):
    un = GLOBAL_USER
    users = ensure_global_user()
    u = users.get(un)
    if not u:
        return web.json_response({"status": "error", "error": "Internal error"})
    try:
        d = await req.json()
    except Exception:
        return web.json_response({"status": "error", "error": "Invalid JSON"})
    items = d.get("accounts") or []
    if not isinstance(items, list):
        return web.json_response({"status": "error", "error": "accounts must be a list"})

    accs = u.setdefault("accounts", [])
    un_deleted = USER_DELETED.get(un, set())

    # ✅ Slot limit removed — unlimited bulk add allowed

    USER_DELETED.setdefault(un, set())
    USER_PAUSED.setdefault(un, set())

    added = 0
    skipped = 0
    added_uids = []

    for item in items:
        if not isinstance(item, dict):
            skipped += 1
            continue
        if "uid" in item and "password" in item:
            uid = str(item["uid"]).strip()
            pw = str(item["password"]).strip()
            if not uid or not pw:
                skipped += 1
                continue
            dup = False
            for a in accs:
                if a.get("type") == "guest" and str(a.get("uid")) == uid and uid not in un_deleted:
                    dup = True
                    break
            if dup:
                skipped += 1
                continue
            USER_DELETED[un].discard(uid)
            USER_PAUSED[un].discard(uid)
            USER_IDLE_LOGGED_OUT.setdefault(un, set()).discard(uid)
            try:
                ds.cache_invalidate(uid)
            except Exception:
                pass
            accs.append({"type": "guest", "uid": uid, "password": pw, "created_at": time.time()})
            added += 1
            added_uids.append(uid)
        elif "token" in item:
            tk = str(item["token"]).strip()
            if not tk:
                skipped += 1
                continue
            prefix = tk[:20]
            dup = False
            for a in accs:
                if a.get("type") == "token" and a.get("token") == tk and prefix not in un_deleted:
                    dup = True
                    break
            if dup:
                skipped += 1
                continue
            USER_DELETED[un].discard(prefix)
            USER_PAUSED[un].discard(prefix)
            USER_IDLE_LOGGED_OUT.setdefault(un, set()).discard(prefix)
            try:
                ds.cache_invalidate(f"tok_{prefix}")
            except Exception:
                pass
            accs.append({"type": "token", "token": tk, "created_at": time.time()})
            added += 1
            added_uids.append(prefix)
        else:
            skipped += 1

    u["accounts"] = accs
    users[un] = u
    save_users(users)
    global _STATS_CACHE
    _STATS_CACHE = None
    if added > 0:
        asyncio.create_task(start_user_workers(un))
    return web.json_response({"status": "ok", "added": added, "skipped": skipped, "uids": added_uids})




# ==================== SYSTEM-WIDE ACTIONS ====================
async def h_system_start_all(req):
    un = GLOBAL_USER
    USER_PAUSED.setdefault(un, set()).clear()
    USER_IDLE_LOGGED_OUT.setdefault(un, set()).clear()
    USER_DELETED.setdefault(un, set())
    _rollover_daily_state()
    await start_user_workers(un)
    users = ensure_global_user()
    return web.json_response({"status": "ok", "count": len(users.get(un, {}).get("accounts", []))})


async def h_system_pause_all(req):
    un = GLOBAL_USER
    users = ensure_global_user()
    accounts = users.get(un, {}).get("accounts", [])
    keys = set()
    for acc in accounts:
        if not isinstance(acc, dict):
            continue
        key = str(acc.get("uid") or "") if acc.get("type") == "guest" else str(acc.get("token") or "")[:20]
        if key:
            keys.add(key)
    USER_PAUSED.setdefault(un, set()).update(keys)
    await _cancel_account_workers(un, keys, timeout=3)
    for key in keys:
        runtime = bot_state.accounts.get(key)
        if runtime is not None:
            runtime["status"] = "PAUSED"
    return web.json_response({"status": "ok", "count": len(keys)})


async def h_system_delete_all(req):
    try:
        data = await req.json()
    except Exception:
        return web.json_response({"status": "error", "error": "Invalid JSON"}, status=400)
    if str(data.get("confirm", "")).upper() != "DELETE":
        return web.json_response({"status": "error", "error": "Confirmation required"}, status=400)
    un = GLOBAL_USER
    users = ensure_global_user()
    accounts = list(users.get(un, {}).get("accounts", []))
    keys = set()
    for acc in accounts:
        if not isinstance(acc, dict):
            continue
        key = str(acc.get("uid") or "") if acc.get("type") == "guest" else str(acc.get("token") or "")[:20]
        if key:
            keys.add(key)
    await _cancel_account_workers(un, keys, timeout=3)
    USER_DELETED.setdefault(un, set()).update(keys)
    USER_PAUSED.setdefault(un, set()).difference_update(keys)
    users[un]["accounts"] = []
    save_users(users)
    # Remove runtime display state for the deleted accounts and their common aliases.
    for key in list(bot_state.accounts):
        if str(key) in keys:
            bot_state.accounts.pop(key, None)
    for key in list(bot_state.account_credentials):
        cred = bot_state.account_credentials.get(key) or {}
        aliases = {str(key), str(cred.get("account_id") or ""), str(cred.get("auth_uid") or ""), str(cred.get("auth_token") or "")[:20]}
        if aliases.intersection(keys):
            bot_state.account_credentials.pop(key, None)
    return web.json_response({"status": "ok", "count": len(accounts)})


async def h_system_refresh(req):
    un = GLOBAL_USER
    users = ensure_global_user()
    accounts = list(users.get(un, {}).get("accounts", []))
    keys = set()
    for acc in accounts:
        if not isinstance(acc, dict):
            continue
        key = str(acc.get("uid") or "") if acc.get("type") == "guest" else str(acc.get("token") or "")[:20]
        if key:
            keys.add(key)
    await _cancel_account_workers(un, keys, timeout=3)
    # Clear pause/delete markers so saved accounts can reconnect.
    USER_PAUSED.setdefault(un, set()).difference_update(keys)
    USER_DELETED.setdefault(un, set()).difference_update(keys)
    for key in keys:
        runtime = bot_state.accounts.get(key)
        if runtime is not None:
            runtime["status"] = "CONNECTING"
    await start_user_workers(un)
    return web.json_response({"status": "ok", "count": len(accounts)})


# ==================== START SERVER ====================
async def start_web_dashboard(host="0.0.0.0", port=20335):
    app = web.Application()

    app.router.add_get("/", h_root)
    app.router.add_get("/api/stats", h_stats)
    app.router.add_post("/api/account/add", h_acc_add)
    app.router.add_post("/api/account/delete", h_acc_del)
    app.router.add_post("/api/account/pause", h_acc_pause)
    app.router.add_post("/api/account/resume", h_acc_resume)
    app.router.add_post("/api/account/refresh", h_acc_refresh)
    app.router.add_post("/api/account/limit", h_acc_limit)
    app.router.add_post("/api/account/exp-limit", h_acc_exp_limit)
    app.router.add_post("/api/account/start", h_acc_start)
    app.router.add_post("/api/account/restore", h_acc_restore)
    app.router.add_post("/api/accounts/bulk-add", h_acc_bulk_add)
    app.router.add_post("/api/system/start-all", h_system_start_all)
    app.router.add_post("/api/system/pause-all", h_system_pause_all)
    app.router.add_post("/api/system/delete-all", h_system_delete_all)
    app.router.add_post("/api/system/refresh", h_system_refresh)
    app.router.add_get("/{tail:.*}", h_catch_all)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()

    print(f"JXE LEVEL PRO running at http://{host}:{port}", flush=True)

    ensure_global_user()
    try:
        asyncio.create_task(start_user_workers(GLOBAL_USER))
    except Exception:
        pass


__all__ = ["bot_state", "start_web_dashboard"]
