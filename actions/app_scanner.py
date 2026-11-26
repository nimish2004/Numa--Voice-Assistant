"""
actions/app_scanner.py — Dynamic Windows app discovery and fuzzy lookup.

Scans Start Menu shortcuts and Windows registry App Paths on first use,
caches to disk, and exposes find_app() for fuzzy name matching.
"""

import difflib
import json
import logging
import os
import pathlib
import tempfile
import threading
import winreg
from typing import Optional

logger = logging.getLogger(__name__)

CACHE_FILE = pathlib.Path(os.environ.get("APPDATA", "")) / "Numa" / "app_cache.json"

_cache: dict[str, str] = {}  # lowercase_name -> launch_path
_cache_lock = threading.Lock()  # protects _cache and _cache_generation ONLY
_cache_generation = 0
_scan_generation = 0
_scan_done = threading.Event()
_scan_idle = threading.Event()
_scan_idle.set()
_scan_coord_lock = threading.Lock()
_scan_active = False
_pending_refresh = False
_disk_cache_lock = threading.Lock()
_warned_paths: set[str] = set()
_warned_lock = threading.Lock()


def _log_path_warning_once(path: pathlib.Path, action: str, exc: Exception):
    """Log an inaccessible-path warning once per path to avoid log flooding."""
    key = f"{action}:{path}"
    with _warned_lock:
        first_time = key not in _warned_paths
        if first_time:
            _warned_paths.add(key)

    if first_time:
        logger.warning(f"Cannot {action} '{path}': {exc}")
    else:
        logger.debug(f"Cannot {action} '{path}': {exc}")


def _scan_registry() -> dict[str, str]:
    apps = {}
    reg_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = winreg.OpenKey(hive, reg_path)
            count = winreg.QueryInfoKey(key)[0]
            for i in range(count):
                try:
                    sub_name = winreg.EnumKey(key, i)          # e.g. "Chrome.exe"
                    sub = winreg.OpenKey(key, sub_name)
                    exe_path, _ = winreg.QueryValueEx(sub, "")  # default value
                    winreg.CloseKey(sub)
                    canonical = sub_name.lower().replace(".exe", "").strip()
                    if exe_path and pathlib.Path(exe_path).exists():
                        apps[canonical] = exe_path
                except OSError:
                    pass
            winreg.CloseKey(key)
        except OSError:
            pass
    return apps


def _start_menu_dirs() -> list[pathlib.Path]:
    """Return configured Windows Start Menu program directories."""
    dirs = []
    for env_var in ("APPDATA", "PROGRAMDATA"):
        base_env = os.environ.get(env_var, "").strip()
        if base_env:
            dirs.append(
                pathlib.Path(base_env) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            )
    return dirs


def _walk_lnk_files(directory: pathlib.Path, apps: dict[str, str]):
    """Recursively collect .lnk shortcuts, skipping inaccessible directories."""
    try:
        entries = list(directory.iterdir())
    except (PermissionError, OSError) as e:
        _log_path_warning_once(directory, "access Start Menu directory", e)
        return

    for entry in entries:
        try:
            if entry.is_dir():
                _walk_lnk_files(entry, apps)
            elif entry.is_file() and entry.suffix.lower() == ".lnk":
                name = entry.stem.lower().strip()
                if name:
                    apps[name] = str(entry)
        except (PermissionError, OSError) as e:
            _log_path_warning_once(entry, "inspect Start Menu entry", e)


def _scan_start_menu() -> dict[str, str]:
    apps: dict[str, str] = {}
    for base in _start_menu_dirs():
        try:
            if not base.exists():
                continue
        except (PermissionError, OSError) as e:
            _log_path_warning_once(base, "access Start Menu directory", e)
            continue
        _walk_lnk_files(base, apps)
    return apps


def _do_scan() -> dict[str, str]:
    apps: dict[str, str] = {}
    start_menu_ok = False
    registry_ok = False

    try:
        apps.update(_scan_start_menu())
        start_menu_ok = True
    except Exception as e:
        logger.error(f"Start Menu scan failed unexpectedly: {e}", exc_info=True)

    try:
        apps.update(_scan_registry())  # registry exe paths override shortcut paths
        registry_ok = True
    except Exception as e:
        logger.error(f"Registry scan failed unexpectedly: {e}", exc_info=True)

    if not start_menu_ok and not registry_ok:
        raise RuntimeError("All application scan sources failed.")

    return apps


def _load_cache() -> dict[str, str]:
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    except (PermissionError, OSError) as e:
        _log_path_warning_once(CACHE_FILE, "read app cache", e)
        return {}


def _save_cache(apps: dict[str, str]):
    tmp_path: Optional[str] = None
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=CACHE_FILE.parent,
            prefix=f"{CACHE_FILE.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = tmp_file.name
            json.dump(apps, tmp_file, indent=2, ensure_ascii=False)
            tmp_file.flush()
        os.replace(tmp_path, CACHE_FILE)
        tmp_path = None
    except (PermissionError, OSError) as e:
        _log_path_warning_once(CACHE_FILE, "write app cache", e)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _populate(refresh: bool = False):
    global _cache, _cache_generation, _scan_generation
    with _scan_coord_lock:
        _scan_generation += 1
        my_gen = _scan_generation

    try:
        if not refresh:
            on_disk = _load_cache()
            if on_disk:
                with _cache_lock:
                    if my_gen > _cache_generation:
                        _cache = on_disk
                        _cache_generation = my_gen
                return

        apps = _do_scan()
        updated = False
        with _cache_lock:
            if my_gen > _cache_generation:
                _cache = apps
                _cache_generation = my_gen
                updated = True

        if updated:
            with _disk_cache_lock:
                with _cache_lock:
                    is_latest = (_cache_generation == my_gen)
                if is_latest:
                    _save_cache(apps)
            logger.info(f"App scan complete: {len(apps)} apps discovered.")
        else:
            logger.debug(f"Discarding stale scan result (gen {my_gen} <= {_cache_generation}).")
    except Exception as e:
        logger.error(f"App scan failed unexpectedly: {e}", exc_info=True)
    finally:
        _scan_done.set()


def _run_scan_worker(initial_refresh: bool):
    """Run scans sequentially and coalesce overlapping refresh requests."""
    global _scan_active, _pending_refresh
    refresh = initial_refresh
    try:
        while True:
            _populate(refresh=refresh)
            with _scan_coord_lock:
                if _pending_refresh:
                    _pending_refresh = False
                    refresh = True
                    continue
                _scan_active = False
                _scan_idle.set()
                break
    except Exception:
        with _scan_coord_lock:
            _pending_refresh = False
            _scan_active = False
            _scan_idle.set()
        raise


def start_background_scan():
    """Kick off the initial background scan once so the cache is warm when needed."""
    global _scan_active
    with _scan_coord_lock:
        if _scan_active or _scan_done.is_set():
            return
        _scan_active = True
        _scan_idle.clear()
    threading.Thread(target=_run_scan_worker, args=(False,), daemon=True).start()


def refresh_cache():
    """Force a fresh scan, overwriting any cached data."""
    global _scan_active, _pending_refresh
    with _scan_coord_lock:
        if _scan_active:
            _pending_refresh = True
            return
        _scan_active = True
        _scan_idle.clear()
    threading.Thread(target=_run_scan_worker, args=(True,), daemon=True).start()


def find_app(query: str) -> Optional[tuple[str, str]]:
    """
    Find an installed app by name. Returns (matched_name, launch_path) or None.
    Waits up to 5 s for the background scan to finish on first call.
    """
    _scan_done.wait(timeout=5.0)
    with _cache_lock:
        apps = dict(_cache)

    q = query.lower().strip()

    # 1. Exact match
    if q in apps:
        return q, apps[q]

    # 2. Query is a substring of an app name (e.g. "chrome" in "google chrome")
    for name, path in apps.items():
        if q in name:
            return name, path

    # 3. App name is a substring of query (e.g. "discord" in "open discord now")
    for name, path in apps.items():
        if name in q:
            return name, path

    # 4. Fuzzy match
    matches = difflib.get_close_matches(q, apps.keys(), n=1, cutoff=0.6)
    if matches:
        return matches[0], apps[matches[0]]

    return None
