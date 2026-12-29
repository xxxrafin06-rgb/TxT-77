# -*- coding: utf-8 -*-
"""Craftland Map & Mission Progress Tracker.

Handles:
1. Upfront Craftland map code verification & format auditing.
2. Per-account persistence (tracking which of the 20 distinct maps each account has completed).
3. Auto-skipping previously played maps upon restart or next match.
4. Auto-detecting invalid/deleted server maps and skipping them cleanly.
5. Exporting completed accounts to a structured success.json file.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

CRAFTLAND_MAP_REGEX = re.compile(r"^([0-9A-Fa-f]{32})(K\d{3,})$")


def normalize_map_code(raw_code: str) -> str:
    """Strip #, FREEFIRE prefixes, whitespace and URL query parameters."""
    c = str(raw_code or "").strip()
    c = re.sub(r"^(?:#?FREEFIRE)?", "", c, flags=re.IGNORECASE)
    c = re.sub(r"/.*$", "", c)
    return c.strip().lstrip("#")


def validate_map_code(raw_code: str) -> Dict[str, Any]:
    """Validate a Craftland share code and extract metadata."""
    clean = normalize_map_code(raw_code)
    if not clean:
        return {
            "valid": False,
            "raw_code": raw_code,
            "clean_code": "",
            "share_tag": "",
            "cluster": "",
            "hex_id": "",
            "reason": "Empty or missing map code",
        }

    match = CRAFTLAND_MAP_REGEX.match(clean)
    if not match:
        return {
            "valid": False,
            "raw_code": raw_code,
            "clean_code": clean,
            "share_tag": f"#FREEFIRE{clean}/1",
            "cluster": "",
            "hex_id": "",
            "reason": f"Invalid format (expected 32-hex chars followed by K and cluster digits, got len={len(clean)})",
        }

    hex_id, cluster = match.groups()
    return {
        "valid": True,
        "raw_code": raw_code,
        "clean_code": clean,
        "share_tag": f"#FREEFIRE{clean}/1",
        "cluster": cluster,
        "hex_id": hex_id.upper(),
        "reason": "OK",
    }


def audit_configured_maps(map_codes: Sequence[str]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Audit all configured map codes upfront.
    Returns (valid_maps, invalid_maps) with 1-based index numbers.
    """
    valid_list: List[Dict[str, Any]] = []
    invalid_list: List[Dict[str, Any]] = []

    seen_clean = set()
    for idx, raw in enumerate(map_codes, start=1):
        info = validate_map_code(raw)
        info["index"] = idx
        if not info["valid"]:
            invalid_list.append(info)
            continue
        clean = info["clean_code"]
        if clean in seen_clean:
            info["valid"] = False
            info["reason"] = "Duplicate map code in configuration list"
            invalid_list.append(info)
            continue
        seen_clean.add(clean)
        valid_list.append(info)

    return valid_list, invalid_list


class CraftlandProgressTracker:
    """Manages persistent mission tracking for Craftland 20-map runs."""

    def __init__(self, data_dir: Optional[Path] = None):
        self.data_dir = data_dir or (Path(__file__).resolve().parent / "data")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.progress_file = self.data_dir / "craftland_progress.json"
        self.success_json = self.data_dir / "success.json"
        self.success_txt = self.data_dir / "success.txt"
        self._loaded_mtime_ns = -1
        self._cache: Dict[str, Any] = self._load()
        self._dirty_keys: set[str] = set()
        self._sync_success_txt()

    def _load(self) -> Dict[str, Any]:
        try:
            mtime_ns = self.progress_file.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        if self.progress_file.exists():
            try:
                loaded = json.loads(self.progress_file.read_text(encoding="utf-8"))
                self._loaded_mtime_ns = mtime_ns
                return loaded if isinstance(loaded, dict) else {}
            except Exception:
                pass
        self._loaded_mtime_ns = mtime_ns
        return {}

    def _mtime_ns(self) -> int:
        try:
            return self.progress_file.stat().st_mtime_ns
        except OSError:
            return 0

    def _save(self) -> None:
        latest = self._load()
        for key in self._dirty_keys:
            if key in self._cache:
                latest[key] = self._cache[key]
        self._cache = latest
        self._dirty_keys.clear()
        content = json.dumps(self._cache, indent=2)
        for attempt in range(6):
            try:
                tmp = self.progress_file.with_name(
                    f"{self.progress_file.stem}.{os.getpid()}.{id(self)}.{attempt}.tmp"
                )
                tmp.write_text(content, encoding="utf-8")
                tmp.replace(self.progress_file)
                self._loaded_mtime_ns = self._mtime_ns()
                return
            except PermissionError:
                time.sleep(0.04 * (attempt + 1))
            except Exception:
                pass

    def _refresh(self) -> None:
        """Merge on-disk updates from other live account workers."""
        if not self._dirty_keys and self._mtime_ns() == self._loaded_mtime_ns:
            return
        latest = self._load()
        for key in self._dirty_keys:
            if key in self._cache:
                latest[key] = self._cache[key]
        self._cache = latest

    def get_account_progress(self, uid: str) -> Dict[str, Any]:
        self._refresh()
        uid_str = str(uid)
        if uid_str in self._cache:
            return self._cache[uid_str]
        # Check by linked alias
        for p in self._cache.values():
            if str(p.get("auth_uid") or "") == uid_str or str(p.get("account_id") or "") == uid_str:
                return p
        self._cache[uid_str] = {
            "uid": uid_str,
            "completed_maps": [],
            "errored_maps": [],
            "completed_all": False,
            "created_at": time.time(),
            "last_updated": time.time(),
        }
        self._dirty_keys.add(uid_str)
        self._save()
        return self._cache[uid_str]

    def is_account_completed(self, uid: str, total_required: int = 20) -> bool:
        # A read-only completion check must not create an empty progress record.
        self._refresh()
        uid_str = str(uid)
        prog = self._cache.get(uid_str)
        if not prog:
            for p in self._cache.values():
                if str(p.get("auth_uid") or "") == uid_str or str(p.get("account_id") or "") == uid_str:
                    prog = p
                    break
        if prog:
            distinct_completed = {normalize_map_code(c).split("#")[0] for c in prog.get("completed_maps", []) if c}
            if len(distinct_completed) >= total_required:
                return True
        # Check canonical success file by uid or account_id strictly if records have distinct maps >= total_required
        if self.success_json.exists():
            for item in self.get_all_success_accounts():
                if str(item.get("uid") or "") == uid_str or str(item.get("account_id") or "") == uid_str:
                    comp_maps = item.get("completed_maps")
                    if isinstance(comp_maps, list):
                        distinct_success = {normalize_map_code(c).split("#")[0] for c in comp_maps if c}
                        if len(distinct_success) >= total_required:
                            return True
                    elif isinstance(comp_maps, (int, float)) and comp_maps >= total_required:
                        if prog:
                            distinct_completed = {normalize_map_code(c).split("#")[0] for c in prog.get("completed_maps", []) if c}
                            if len(distinct_completed) >= total_required:
                                return True
                        else:
                            return True
        return False

    def get_next_unplayed_map(
        self,
        uid: str,
        valid_maps: List[Dict[str, Any]],
        total_required: int = 20,
        exclude_maps: Optional[Sequence[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Return the next configured valid distinct map that this UID has not yet completed.
        Free Fire follower system strictly requires 20 distinct maps. Never replay finished or in-flight maps."""
        prog = self.get_account_progress(uid)
        completed = prog.get("completed_maps", [])
        completed_distinct = {normalize_map_code(c).split("#")[0] for c in completed if c}
        if len(completed_distinct) >= total_required:
            return None

        excluded_clean = set()
        if exclude_maps:
            excluded_clean = {normalize_map_code(x).split("#")[0] for x in exclude_maps if x}

        errored_clean = {normalize_map_code(e).split("#")[0] for e in prog.get("errored_maps", [])}

        # 1. First priority: try unplayed distinct valid maps not in-flight
        for map_info in valid_maps:
            clean = map_info["clean_code"]
            if clean not in completed_distinct and clean not in errored_clean and clean not in excluded_clean:
                return map_info

        # 2. Priority 2: retry any unplayed maps that had temporary server rejections (e.g. status 47) and not excluded
        unplayed_maps = [
            m for m in valid_maps
            if m["clean_code"] not in completed_distinct and m["clean_code"] not in excluded_clean
        ]
        if unplayed_maps:
            # Clear errored status for unplayed maps so they are retried immediately
            prog["errored_maps"] = []
            self._dirty_keys.add(str(uid))
            self._save()
            return unplayed_maps[0]

        return None

    def record_map_completed(
        self,
        uid: str,
        map_code: str,
        map_name: str = "",
        account_creds: Optional[Dict[str, Any]] = None,
        total_required: int = 20,
    ) -> bool:
        """
        Record a successfully completed distinct map for this UID.
        If all 20 distinct maps are completed, marks completed_all and appends to success files.
        Returns True if the 20 distinct map run is now fully completed.
        """
        uid_str = str(uid)
        clean = normalize_map_code(map_code).split("#")[0]
        prog = self.get_account_progress(uid_str)
        completed = prog.setdefault("completed_maps", [])

        # Maintain strict distinct maps list without #replay tags
        distinct_list = []
        for c in completed:
            c_clean = normalize_map_code(c).split("#")[0]
            if c_clean and c_clean not in distinct_list:
                distinct_list.append(c_clean)

        if clean and clean not in distinct_list:
            distinct_list.append(clean)

        prog["completed_maps"] = distinct_list
        self._dirty_keys.add(uid_str)

        # Store identity aliases inside the progress record
        if account_creds:
            if account_creds.get("auth_uid"):
                prog["auth_uid"] = str(account_creds["auth_uid"]).strip()
            if account_creds.get("account_id"):
                prog["account_id"] = str(account_creds["account_id"]).strip()

        prog["last_updated"] = time.time()
        is_done = len(distinct_list) >= total_required
        newly_completed = is_done and not prog.get("completed_all")
        if newly_completed:
            prog["completed_all"] = True
            prog["completed_at"] = time.time()
            self.save_success_account(uid_str, account_creds, total_required=total_required)
        elif not is_done and prog.get("completed_all"):
            # Correct any false completion flag
            prog["completed_all"] = False

        self._save()
        return newly_completed

    def record_map_error(self, uid: str, map_code: str, reason: str = "") -> None:
        """Record an unplayable/deleted/rejected map to skip it for this UID."""
        uid_str = str(uid)
        clean = normalize_map_code(map_code).split("#")[0]
        prog = self.get_account_progress(uid_str)
        errored = prog.setdefault("errored_maps", [])
        if clean and clean not in errored:
            errored.append(clean)
        self._dirty_keys.add(uid_str)
        prog["last_updated"] = time.time()
        self._save()

    def sanitize_false_errors(self, valid_clean_codes: Optional[Any] = None) -> int:
        """Clear false errored maps and strip fake replay tags so 20 distinct maps are played."""
        self._refresh()
        cleaned_count = 0
        valid_set = {normalize_map_code(c) for c in valid_clean_codes} if valid_clean_codes else None
        for uid_key, prog in list(self._cache.items()):
            if not isinstance(prog, dict):
                continue
            completed = prog.get("completed_maps", [])
            distinct_comp = []
            for c in completed:
                cc = normalize_map_code(c).split("#")[0]
                if cc and cc not in distinct_comp:
                    distinct_comp.append(cc)
            if len(distinct_comp) != len(completed):
                prog["completed_maps"] = distinct_comp
                self._dirty_keys.add(uid_key)
                cleaned_count += 1

            if len(distinct_comp) < 20:
                if prog.get("completed_all"):
                    prog["completed_all"] = False
                    self._dirty_keys.add(uid_key)
                    cleaned_count += 1
                errored = prog.get("errored_maps", [])
                if errored:
                    prog["errored_maps"] = []
                    self._dirty_keys.add(uid_key)
                    cleaned_count += 1
        if cleaned_count > 0:
            self._save()
        return cleaned_count

    def _lookup_password(self, uid_or_account_id: str) -> str:
        """Look up password from users.json or accounts.json if missing."""
        target = str(uid_or_account_id).strip()
        if not target:
            return ""
        # 1. Check users.json in data_dir
        users_file = self.data_dir / "users.json"
        if users_file.exists():
            try:
                users_data = json.loads(users_file.read_text(encoding="utf-8"))
                for uobj in users_data.values():
                    if isinstance(uobj, dict):
                        for acc in uobj.get("accounts", []):
                            if not isinstance(acc, dict):
                                continue
                            if str(acc.get("uid", "")).strip() == target or str(acc.get("account_id", "")).strip() == target:
                                pw = str(acc.get("password") or "").strip()
                                if pw:
                                    return pw
            except Exception:
                pass

        # 2. Check accounts.json in parent directory
        acc_file = self.data_dir.parent / "accounts.json"
        if acc_file.exists():
            try:
                acc_data = json.loads(acc_file.read_text(encoding="utf-8"))
                if isinstance(acc_data, list):
                    for acc in acc_data:
                        if not isinstance(acc, dict):
                            continue
                        if str(acc.get("uid", "")).strip() == target or str(acc.get("account_id", "")).strip() == target:
                            pw = str(acc.get("password") or "").strip()
                            if pw:
                                return pw
            except Exception:
                pass
        return ""

    def save_success_account(self, uid: str, creds: Optional[Dict[str, Any]] = None, total_required: int = 20) -> None:
        """Store one structured completed-account record in success.json."""
        uid_str = str(uid)
        prog = self.get_account_progress(uid_str)
        distinct_completed = {normalize_map_code(c).split("#")[0] for c in prog.get("completed_maps", []) if c}
        # Strict requirement: Must have at least total_required distinct maps completed for follower qualification
        if len(distinct_completed) < total_required:
            return

        creds = creds or {}
        uid_val = str(creds.get("auth_uid") or creds.get("uid") or uid_str).strip()
        pwd_val = str(creds.get("auth_password") or creds.get("password") or "").strip()
        acc_id_val = str(creds.get("account_id") or uid_str).strip()

        if not pwd_val:
            pwd_val = self._lookup_password(uid_val) or self._lookup_password(acc_id_val)

        entry = {
            "uid": uid_val,
            "password": pwd_val,
            "account_id": acc_id_val,
            "name": str(creds.get("nickname") or creds.get("name") or ""),
            "team": str(creds.get("team_name") or creds.get("team") or ""),
            "region": str(creds.get("region") or ""),
            "type": str(creds.get("auth_type") or creds.get("type") or "guest"),
            "completed_maps": len(distinct_completed),
            "completed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "timestamp": time.time(),
        }

        # Keep the JSON output canonical and update records idempotently.
        success_list = []
        if self.success_json.exists():
            try:
                success_list = json.loads(self.success_json.read_text(encoding="utf-8"))
                if not isinstance(success_list, list):
                    success_list = []
            except Exception:
                success_list = []

        success_key = entry["account_id"] or entry["uid"]
        for index, item in enumerate(success_list):
            if str(item.get("account_id") or item.get("uid") or "") == success_key:
                success_list[index] = {**item, **entry}
                break
        else:
            success_list.append(entry)
        success_content = json.dumps(success_list, indent=2, ensure_ascii=False)
        for attempt in range(6):
            try:
                tmp = self.success_json.with_name(
                    f"{self.success_json.stem}.{os.getpid()}.{id(self)}.{attempt}.tmp"
                )
                tmp.write_text(success_content, encoding="utf-8")
                tmp.replace(self.success_json)
                self._write_success_txt(success_list)
                break
            except PermissionError:
                time.sleep(0.04 * (attempt + 1))
            except Exception:
                pass

    def _write_success_txt(self, success_list: List[Dict[str, Any]]) -> None:
        """Write completed guest credentials as stable UID:PASS lines."""
        lines = []
        seen = set()
        for item in success_list:
            if not isinstance(item, dict):
                continue
            uid = str(item.get("uid") or "").strip()
            password = str(item.get("password") or "").strip()
            if not uid or not password or uid in seen:
                continue
            seen.add(uid)
            lines.append(f"{uid}:{password}")
        txt_content = "\n".join(lines) + ("\n" if lines else "")
        for attempt in range(6):
            try:
                tmp = self.success_txt.with_name(
                    f"{self.success_txt.stem}.{os.getpid()}.{id(self)}.{attempt}.tmp"
                )
                tmp.write_text(txt_content, encoding="utf-8")
                tmp.replace(self.success_txt)
                break
            except PermissionError:
                time.sleep(0.04 * (attempt + 1))
            except Exception:
                pass

    def _sync_success_txt(self) -> None:
        """Rebuild the text export from the canonical success JSON on startup."""
        if not self.success_json.exists():
            return
        try:
            success_list = json.loads(self.success_json.read_text(encoding="utf-8"))
            if isinstance(success_list, list):
                self._write_success_txt(success_list)
        except Exception:
            pass

    def get_all_success_accounts(self) -> List[Dict[str, Any]]:
        if self.success_json.exists():
            try:
                data = json.loads(self.success_json.read_text(encoding="utf-8"))
                return data if isinstance(data, list) else []
            except Exception:
                pass
        return []
