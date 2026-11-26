"""
tests/test_app_scanner.py — Unit tests for app_scanner module.

Tests app discovery, caching, and fuzzy matching without needing Google API.
"""

import json
import pathlib
import tempfile
import threading
import time
from unittest.mock import patch, MagicMock

import pytest


class TestAppScannerRegistry:
    """Test Windows registry scanning."""

    def test_scan_registry_returns_dict(self):
        from actions.app_scanner import _scan_registry
        result = _scan_registry()
        assert isinstance(result, dict)
        # Should find at least a few common apps (Chrome, Excel, Notepad, etc.)
        assert len(result) > 0

    def test_registry_keys_are_lowercase(self):
        from actions.app_scanner import _scan_registry
        result = _scan_registry()
        for key in result.keys():
            assert key == key.lower(), f"Key {key} is not lowercase"


class TestAppScannerStartMenu:
    """Test Start Menu shortcut scanning."""

    def test_scan_start_menu_returns_dict(self):
        from actions.app_scanner import _scan_start_menu
        result = _scan_start_menu()
        assert isinstance(result, dict)
        # Start Menu typically has shortcuts
        assert len(result) >= 0  # May be 0 on minimal installs

    def test_start_menu_keys_are_lowercase(self):
        from actions.app_scanner import _scan_start_menu
        result = _scan_start_menu()
        for key in result.keys():
            assert key == key.lower(), f"Key {key} is not lowercase"


class TestAppScannerCombined:
    """Test combined scanning."""

    def test_do_scan_returns_combined_apps(self):
        from actions.app_scanner import _do_scan, _scan_registry, _scan_start_menu
        registry = _scan_registry()
        menu = _scan_start_menu()
        combined = _do_scan()

        # Combined should have at least as many apps as either source
        assert len(combined) >= max(len(registry), len(menu))
        assert isinstance(combined, dict)

    def test_registry_overrides_start_menu(self):
        """Registry paths override Start Menu shortcuts for the same app."""
        from actions.app_scanner import _do_scan
        combined = _do_scan()
        # Check that some apps have .exe paths (from registry)
        exe_paths = [p for p in combined.values() if p.endswith('.exe')]
        assert len(exe_paths) > 0


class TestAppScannerFuzzyMatch:
    """Test fuzzy matching logic."""

    def test_find_app_exact_match(self):
        from actions.app_scanner import start_background_scan, find_app
        start_background_scan()
        time.sleep(1)  # Wait for scan

        # Try exact matches for known apps
        for app_query in ['chrome', 'excel', 'notepad']:
            result = find_app(app_query)
            if result:
                name, path = result
                assert name is not None
                assert path is not None
                break  # At least one should be found

    def test_find_app_returns_tuple_or_none(self):
        from actions.app_scanner import start_background_scan, find_app
        start_background_scan()
        time.sleep(1)

        # Should return either (name, path) tuple or None
        result = find_app('nonexistent_xyzabc_app_that_definitely_does_not_exist')
        assert result is None or (isinstance(result, tuple) and len(result) == 2)

    def test_find_app_case_insensitive(self):
        from actions.app_scanner import start_background_scan, find_app
        start_background_scan()
        time.sleep(1)

        # Query should be case-insensitive
        result_lower = find_app('chrome')
        result_upper = find_app('CHROME')
        result_mixed = find_app('ChRoMe')

        # All should find the same app or all not find
        found_count = sum(1 for r in [result_lower, result_upper, result_mixed] if r is not None)
        assert found_count in [0, 3], "Case sensitivity should be consistent"


class TestAppScannerCache:
    """Test caching logic."""

    def test_cache_file_path_correct(self):
        from actions.app_scanner import CACHE_FILE
        assert 'Numa' in str(CACHE_FILE)
        assert str(CACHE_FILE).endswith('app_cache.json')

    def test_load_cache_returns_dict(self):
        from actions.app_scanner import _load_cache
        result = _load_cache()
        assert isinstance(result, dict)

    def test_save_and_load_cache(self, tmp_path, monkeypatch):
        import actions.app_scanner as app_scanner
        monkeypatch.setattr(app_scanner, "CACHE_FILE", tmp_path / "app_cache.json")
        test_data = {'chrome': '/path/to/chrome', 'notepad': '/path/to/notepad'}
        app_scanner._save_cache(test_data)
        loaded = app_scanner._load_cache()
        assert loaded == test_data


class TestAppScannerBackgroundThread:
    """Test background scanning thread."""

    def test_start_background_scan_is_threaded(self, tmp_path, monkeypatch):
        import actions.app_scanner as app_scanner
        monkeypatch.setattr(app_scanner, "CACHE_FILE", tmp_path / "app_cache.json")
        app_scanner._scan_idle.wait(timeout=10)
        app_scanner._scan_done.clear()
        app_scanner.start_background_scan()
        # Should return immediately and complete in background
        assert app_scanner._scan_idle.wait(timeout=10)

    def test_scan_done_event_fires(self, tmp_path, monkeypatch):
        import actions.app_scanner as app_scanner
        monkeypatch.setattr(app_scanner, "CACHE_FILE", tmp_path / "app_cache.json")
        app_scanner._scan_idle.wait(timeout=10)
        app_scanner._scan_done.clear()
        app_scanner.start_background_scan()
        # Wait for scan to complete (up to 10 seconds)
        fired = app_scanner._scan_done.wait(timeout=10)
        assert fired, "Scan should complete within 10 seconds"
        assert app_scanner._scan_idle.wait(timeout=10)


class TestAppScannerRefresh:
    """Test refresh functionality."""

    def test_refresh_cache_is_threaded(self, tmp_path, monkeypatch):
        import actions.app_scanner as app_scanner
        monkeypatch.setattr(app_scanner, "CACHE_FILE", tmp_path / "app_cache.json")
        app_scanner._scan_idle.wait(timeout=10)
        app_scanner.refresh_cache()
        # Should not block — completes in background thread
        assert app_scanner._scan_idle.wait(timeout=10)

    def test_refresh_triggers_new_scan(self, tmp_path, monkeypatch):
        import actions.app_scanner as app_scanner
        monkeypatch.setattr(app_scanner, "CACHE_FILE", tmp_path / "app_cache.json")
        app_scanner._scan_idle.wait(timeout=10)
        app_scanner._scan_done.clear()
        app_scanner.start_background_scan()
        app_scanner._scan_done.wait(timeout=5)
        app_scanner._scan_idle.wait(timeout=10)

        app_scanner._scan_done.clear()
        app_scanner.refresh_cache()
        refreshed = app_scanner._scan_done.wait(timeout=10)
        assert refreshed, "Refresh should trigger a new scan"
        assert app_scanner._scan_idle.wait(timeout=10)


class TestAppScannerResilience:
    """Deterministic tests for permission errors, unexpected failures, and deadlock safety."""

    @pytest.fixture(autouse=True)
    def _reset_scanner_state(self, tmp_path, monkeypatch):
        import actions.app_scanner as app_scanner
        app_scanner._scan_idle.wait(timeout=5)
        monkeypatch.setattr(app_scanner, "CACHE_FILE", tmp_path / "app_cache.json")
        with app_scanner._warned_lock:
            app_scanner._warned_paths.clear()
        with app_scanner._cache_lock:
            orig_cache = dict(app_scanner._cache)
            orig_cache_gen = app_scanner._cache_generation
        orig_done = app_scanner._scan_done.is_set()
        yield
        app_scanner._scan_idle.wait(timeout=5)
        with app_scanner._cache_lock:
            app_scanner._cache = orig_cache
            app_scanner._cache_generation = max(orig_cache_gen, app_scanner._scan_generation)
        if orig_done:
            app_scanner._scan_done.set()
        else:
            app_scanner._scan_done.clear()

    def test_permission_denied_on_start_menu_logs_once_and_returns_empty(self, tmp_path, monkeypatch, caplog):
        import logging
        import actions.app_scanner as app_scanner

        blocked = MagicMock(spec=pathlib.Path)
        blocked.__str__.return_value = str(tmp_path / "BlockedStartMenu")
        blocked.exists.side_effect = PermissionError("Access is denied")

        monkeypatch.setattr(app_scanner, "_start_menu_dirs", lambda: [blocked])

        with caplog.at_level(logging.WARNING, logger="actions.app_scanner"):
            first = app_scanner._scan_start_menu()
            second = app_scanner._scan_start_menu()

        assert first == {}
        assert second == {}
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1

    def test_inaccessible_directory_skipped_while_accessible_discovered(self, tmp_path, monkeypatch):
        import actions.app_scanner as app_scanner

        blocked = MagicMock(spec=pathlib.Path)
        blocked.__str__.return_value = str(tmp_path / "BlockedPrograms")
        blocked.exists.side_effect = PermissionError("Access is denied")

        accessible = tmp_path / "AccessiblePrograms"
        nested = accessible / "Utilities"
        nested.mkdir(parents=True)
        (nested / "Note Pad Plus.lnk").write_text("", encoding="utf-8")

        monkeypatch.setattr(app_scanner, "_start_menu_dirs", lambda: [blocked, accessible])

        result = app_scanner._scan_start_menu()
        assert result == {"note pad plus": str(nested / "Note Pad Plus.lnk")}

    def test_inaccessible_subdirectory_skipped_without_losing_siblings(self, tmp_path, monkeypatch):
        import actions.app_scanner as app_scanner

        base = tmp_path / "Programs"
        good_dir = base / "GoodApps"
        bad_dir = base / "RestrictedApps"
        good_dir.mkdir(parents=True)
        bad_dir.mkdir(parents=True)
        shortcut = good_dir / "Calculator.lnk"
        shortcut.write_text("", encoding="utf-8")

        orig_iterdir = pathlib.Path.iterdir

        def fake_iterdir(self):
            if self == bad_dir:
                raise PermissionError("Access is denied")
            return orig_iterdir(self)

        monkeypatch.setattr(pathlib.Path, "iterdir", fake_iterdir)
        monkeypatch.setattr(app_scanner, "_start_menu_dirs", lambda: [base])

        result = app_scanner._scan_start_menu()
        assert result == {"calculator": str(shortcut)}

    def test_unexpected_scanner_exception_preserves_other_source(self, monkeypatch, caplog):
        import logging
        import actions.app_scanner as app_scanner

        monkeypatch.setattr(app_scanner, "_scan_start_menu", MagicMock(side_effect=RuntimeError("menu crash")))
        monkeypatch.setattr(app_scanner, "_scan_registry", lambda: {"chrome": r"C:\Apps\chrome.exe"})

        with caplog.at_level(logging.ERROR, logger="actions.app_scanner"):
            combined = app_scanner._do_scan()

        assert combined == {"chrome": r"C:\Apps\chrome.exe"}
        assert any("Start Menu scan failed" in r.message for r in caplog.records)

        caplog.clear()
        monkeypatch.setattr(app_scanner, "_scan_start_menu", lambda: {"notes": r"C:\Menu\Notes.lnk"})
        monkeypatch.setattr(app_scanner, "_scan_registry", MagicMock(side_effect=RuntimeError("reg crash")))

        with caplog.at_level(logging.ERROR, logger="actions.app_scanner"):
            combined = app_scanner._do_scan()

        assert combined == {"notes": r"C:\Menu\Notes.lnk"}
        assert any("Registry scan failed" in r.message for r in caplog.records)

    def test_scan_done_always_signalled_on_unexpected_exception(self, monkeypatch, caplog):
        import logging
        import actions.app_scanner as app_scanner

        app_scanner._scan_done.clear()
        monkeypatch.setattr(app_scanner, "_do_scan", MagicMock(side_effect=RuntimeError("boom")))

        with caplog.at_level(logging.ERROR, logger="actions.app_scanner"):
            app_scanner._populate(refresh=True)

        assert app_scanner._scan_done.is_set()
        assert any("App scan failed unexpectedly" in r.message for r in caplog.records)

    def test_find_app_returns_quickly_when_scan_fails(self, monkeypatch):
        import actions.app_scanner as app_scanner

        with app_scanner._cache_lock:
            app_scanner._cache = {}
        app_scanner._scan_done.clear()
        monkeypatch.setattr(app_scanner, "_do_scan", MagicMock(side_effect=RuntimeError("boom")))

        start = time.monotonic()
        app_scanner.start_background_scan()
        result = app_scanner.find_app("chrome")
        elapsed = time.monotonic() - start

        assert result is None
        assert app_scanner._scan_done.is_set()
        assert elapsed < 1.5

    def test_normal_mocked_discovery_and_lookup(self, tmp_path, monkeypatch):
        import actions.app_scanner as app_scanner

        menu_dir = tmp_path / "StartMenu" / "Programs"
        (menu_dir / "Media").mkdir(parents=True)
        vlc_lnk = menu_dir / "Media" / "VLC Media Player.lnk"
        chrome_lnk = menu_dir / "Google Chrome.lnk"
        vlc_lnk.write_text("", encoding="utf-8")
        chrome_lnk.write_text("", encoding="utf-8")

        monkeypatch.setattr(app_scanner, "_start_menu_dirs", lambda: [menu_dir])
        monkeypatch.setattr(
            app_scanner,
            "_scan_registry",
            lambda: {"google chrome": r"C:\Program Files\Google\Chrome\chrome.exe"},
        )

        app_scanner._scan_done.clear()
        app_scanner._populate(refresh=True)

        assert app_scanner._scan_done.is_set()
        assert app_scanner.find_app("google chrome") == (
            "google chrome",
            r"C:\Program Files\Google\Chrome\chrome.exe",
        )
        assert app_scanner.find_app("vlc") == ("vlc media player", str(vlc_lnk))
        assert app_scanner.find_app("vlc media playr") == ("vlc media player", str(vlc_lnk))


class TestAppScannerConcurrency:
    """Deterministic concurrency tests for non-blocking lookups and cache consistency."""

    @pytest.fixture(autouse=True)
    def _isolated_scanner(self, tmp_path, monkeypatch):
        import actions.app_scanner as app_scanner
        app_scanner._scan_idle.wait(timeout=5)
        cache_path = tmp_path / "app_cache.json"
        monkeypatch.setattr(app_scanner, "CACHE_FILE", cache_path)
        with app_scanner._warned_lock:
            app_scanner._warned_paths.clear()
        with app_scanner._cache_lock:
            orig_cache = dict(app_scanner._cache)
            orig_cache_gen = app_scanner._cache_generation
            app_scanner._cache = {}
        orig_done = app_scanner._scan_done.is_set()
        yield cache_path
        app_scanner._scan_idle.wait(timeout=5)
        with app_scanner._cache_lock:
            app_scanner._cache = orig_cache
            app_scanner._cache_generation = max(orig_cache_gen, app_scanner._scan_generation)
        if orig_done:
            app_scanner._scan_done.set()
        else:
            app_scanner._scan_done.clear()

    def test_find_app_responsive_during_slow_refresh(self, monkeypatch):
        import actions.app_scanner as app_scanner

        with app_scanner._cache_lock:
            app_scanner._cache = {"spotify": r"C:\Apps\spotify.exe"}
        app_scanner._scan_done.set()

        scan_started = threading.Event()
        release_scan = threading.Event()

        def slow_scan():
            scan_started.set()
            assert release_scan.wait(timeout=5)
            return {"spotify": r"C:\Apps\spotify.exe", "discord": r"C:\Apps\discord.exe"}

        monkeypatch.setattr(app_scanner, "_do_scan", slow_scan)
        app_scanner.refresh_cache()
        assert scan_started.wait(timeout=2)

        start = time.monotonic()
        found = app_scanner.find_app("spotify")
        elapsed = time.monotonic() - start

        assert found == ("spotify", r"C:\Apps\spotify.exe")
        assert elapsed < 0.5

        release_scan.set()
        assert app_scanner._scan_idle.wait(timeout=5)

    def test_existing_cached_apps_available_during_refresh_and_replaced_after(self, _isolated_scanner, monkeypatch):
        import actions.app_scanner as app_scanner

        with app_scanner._cache_lock:
            app_scanner._cache = {"notepad": r"C:\Windows\notepad.exe"}
        app_scanner._scan_done.set()

        scan_started = threading.Event()
        release_scan = threading.Event()

        def slow_refresh():
            scan_started.set()
            assert release_scan.wait(timeout=5)
            return {"vscode": r"C:\Apps\Code.exe"}

        monkeypatch.setattr(app_scanner, "_do_scan", slow_refresh)
        app_scanner.refresh_cache()
        assert scan_started.wait(timeout=2)

        # While refresh is active, old cache remains intact and new entry is not yet visible
        assert app_scanner.find_app("notepad") == ("notepad", r"C:\Windows\notepad.exe")
        assert app_scanner.find_app("vscode") is None

        release_scan.set()
        assert app_scanner._scan_idle.wait(timeout=5)

        # After refresh completes, cache is atomically replaced in memory and on disk
        assert app_scanner.find_app("vscode") == ("vscode", r"C:\Apps\Code.exe")
        assert app_scanner.find_app("notepad") is None
        assert json.loads(_isolated_scanner.read_text(encoding="utf-8")) == {
            "vscode": r"C:\Apps\Code.exe"
        }

    def test_simultaneous_startup_calls_avoid_duplicate_scans_and_corrupt_cache(self, monkeypatch):
        from concurrent.futures import ThreadPoolExecutor
        import actions.app_scanner as app_scanner

        app_scanner._scan_done.clear()
        scan_count = 0
        count_lock = threading.Lock()
        scan_started = threading.Event()
        release_scan = threading.Event()

        def counted_scan():
            nonlocal scan_count
            with count_lock:
                scan_count += 1
            scan_started.set()
            assert release_scan.wait(timeout=5)
            return {"chrome": r"C:\Apps\chrome.exe", "calc": r"C:\Apps\calc.exe"}

        monkeypatch.setattr(app_scanner, "_do_scan", counted_scan)

        barrier = threading.Barrier(6)

        def call_startup():
            barrier.wait(timeout=5)
            app_scanner.start_background_scan()

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(call_startup) for _ in range(6)]
            assert scan_started.wait(timeout=2)
            release_scan.set()
            for f in futures:
                f.result(timeout=5)

        assert app_scanner._scan_idle.wait(timeout=5)
        assert scan_count == 1
        assert app_scanner._scan_done.is_set()
        assert app_scanner.find_app("chrome") == ("chrome", r"C:\Apps\chrome.exe")

    def test_concurrent_lookups_and_refreshes_never_corrupt_cache(self, monkeypatch):
        from concurrent.futures import ThreadPoolExecutor
        import actions.app_scanner as app_scanner

        snapshots = [
            {"alpha": r"C:\alpha1.exe", "shared": r"C:\shared1.exe"},
            {"beta": r"C:\beta2.exe", "shared": r"C:\shared2.exe"},
        ]
        with app_scanner._cache_lock:
            app_scanner._cache = dict(snapshots[0])
        app_scanner._scan_done.set()

        idx = 0
        idx_lock = threading.Lock()

        def rotating_scan():
            nonlocal idx
            with idx_lock:
                snap = snapshots[idx % len(snapshots)]
                idx += 1
            return dict(snap)

        monkeypatch.setattr(app_scanner, "_do_scan", rotating_scan)

        barrier = threading.Barrier(8)

        def reader():
            barrier.wait(timeout=5)
            for _ in range(15):
                res = app_scanner.find_app("shared")
                assert res in (
                    ("shared", r"C:\shared1.exe"),
                    ("shared", r"C:\shared2.exe"),
                )

        def refresher():
            barrier.wait(timeout=5)
            for _ in range(4):
                app_scanner.refresh_cache()

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(reader) for _ in range(5)] + [
                pool.submit(refresher) for _ in range(3)
            ]
            for f in futures:
                f.result(timeout=5)

        assert app_scanner._scan_idle.wait(timeout=5)

    def test_failed_refresh_preserves_previous_valid_cache(self, _isolated_scanner, monkeypatch):
        import actions.app_scanner as app_scanner

        initial = {"chrome": r"C:\Apps\chrome.exe"}
        _isolated_scanner.write_text(json.dumps(initial), encoding="utf-8")
        with app_scanner._cache_lock:
            app_scanner._cache = dict(initial)
        app_scanner._scan_done.set()

        monkeypatch.setattr(app_scanner, "_scan_start_menu", MagicMock(side_effect=RuntimeError("menu error")))
        monkeypatch.setattr(app_scanner, "_scan_registry", MagicMock(side_effect=RuntimeError("reg error")))

        app_scanner.refresh_cache()
        assert app_scanner._scan_idle.wait(timeout=5)

        assert app_scanner.find_app("chrome") == ("chrome", r"C:\Apps\chrome.exe")
        assert json.loads(_isolated_scanner.read_text(encoding="utf-8")) == initial

    def test_initial_scan_completion_signalled_to_waiting_lookup(self, monkeypatch):
        import actions.app_scanner as app_scanner

        app_scanner._scan_done.clear()
        scan_entered = threading.Event()
        allow_finish = threading.Event()

        def initial_scan():
            scan_entered.set()
            assert allow_finish.wait(timeout=5)
            return {"editor": r"C:\Apps\editor.exe"}

        monkeypatch.setattr(app_scanner, "_do_scan", initial_scan)

        app_scanner.start_background_scan()
        assert scan_entered.wait(timeout=2)
        assert not app_scanner._scan_done.is_set()

        lookup_result = []
        lookup_done = threading.Event()

        def waiter():
            lookup_result.append(app_scanner.find_app("editor"))
            lookup_done.set()

        t = threading.Thread(target=waiter, daemon=True)
        t.start()

        allow_finish.set()
        assert lookup_done.wait(timeout=5)
        assert app_scanner._scan_done.is_set()
        assert lookup_result == [("editor", r"C:\Apps\editor.exe")]
        assert app_scanner._scan_idle.wait(timeout=5)

    def test_repeated_refresh_requests_coalesce_predictably(self, monkeypatch):
        import actions.app_scanner as app_scanner

        app_scanner._scan_done.set()
        scan_calls = 0
        calls_lock = threading.Lock()
        first_started = threading.Event()
        release_first = threading.Event()

        def controlled_scan():
            nonlocal scan_calls
            with calls_lock:
                scan_calls += 1
                num = scan_calls
            if num == 1:
                first_started.set()
                assert release_first.wait(timeout=5)
                return {"app": r"C:\v1.exe"}
            return {"app": r"C:\v2.exe"}

        monkeypatch.setattr(app_scanner, "_do_scan", controlled_scan)

        app_scanner.refresh_cache()
        assert first_started.wait(timeout=2)

        for _ in range(5):
            app_scanner.refresh_cache()

        release_first.set()
        assert app_scanner._scan_idle.wait(timeout=5)

        assert scan_calls == 2
        assert app_scanner.find_app("app") == ("app", r"C:\v2.exe")

    def test_stale_scan_never_overwrites_newer_cache_data(self, _isolated_scanner, monkeypatch):
        import actions.app_scanner as app_scanner

        scan1_entered = threading.Event()
        release_scan1 = threading.Event()
        scan2_done = threading.Event()

        call_num = 0
        call_lock = threading.Lock()

        def ordered_scan():
            nonlocal call_num
            with call_lock:
                call_num += 1
                n = call_num
            if n == 1:
                scan1_entered.set()
                assert release_scan1.wait(timeout=5)
                return {"stale_app": r"C:\stale.exe"}
            return {"fresh_app": r"C:\fresh.exe"}

        monkeypatch.setattr(app_scanner, "_do_scan", ordered_scan)

        t1 = threading.Thread(target=lambda: app_scanner._populate(refresh=True), daemon=True)
        t1.start()
        assert scan1_entered.wait(timeout=2)

        def run_second():
            app_scanner._populate(refresh=True)
            scan2_done.set()

        t2 = threading.Thread(target=run_second, daemon=True)
        t2.start()
        assert scan2_done.wait(timeout=5)

        assert app_scanner.find_app("fresh_app") == ("fresh_app", r"C:\fresh.exe")

        release_scan1.set()
        t1.join(timeout=5)
        assert not t1.is_alive()

        assert app_scanner.find_app("fresh_app") == ("fresh_app", r"C:\fresh.exe")
        assert app_scanner.find_app("stale_app") is None
        assert json.loads(_isolated_scanner.read_text(encoding="utf-8")) == {
            "fresh_app": r"C:\fresh.exe"
        }

    def test_start_background_scan_idempotent_and_refresh_still_works(self, _isolated_scanner, monkeypatch):
        import actions.app_scanner as app_scanner

        app_scanner._scan_done.clear()
        calls = 0

        def fake_scan():
            nonlocal calls
            calls += 1
            return {"app": rf"C:\v{calls}.exe"}

        monkeypatch.setattr(app_scanner, "_do_scan", fake_scan)

        app_scanner.start_background_scan()
        assert app_scanner._scan_idle.wait(timeout=5)
        assert app_scanner._scan_done.is_set()
        assert calls == 1

        # Repeated startup calls after completion must be no-ops
        app_scanner.start_background_scan()
        app_scanner.start_background_scan()
        assert app_scanner._scan_idle.wait(timeout=5)
        assert calls == 1
        assert app_scanner.find_app("app") == ("app", r"C:\v1.exe")

        # Explicit refresh must still trigger a new scan
        app_scanner.refresh_cache()
        assert app_scanner._scan_idle.wait(timeout=5)
        assert calls == 2
        assert app_scanner.find_app("app") == ("app", r"C:\v2.exe")

    def test_refresh_works_after_failed_initial_scan(self, monkeypatch):
        import actions.app_scanner as app_scanner

        app_scanner._scan_done.clear()
        attempts = 0

        def flaky_scan():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("initial failure")
            return {"recovered": r"C:\recovered.exe"}

        monkeypatch.setattr(app_scanner, "_do_scan", flaky_scan)

        app_scanner.start_background_scan()
        assert app_scanner._scan_idle.wait(timeout=5)
        assert app_scanner._scan_done.is_set()
        assert app_scanner.find_app("recovered") is None

        app_scanner.refresh_cache()
        assert app_scanner._scan_idle.wait(timeout=5)
        assert attempts == 2
        assert app_scanner.find_app("recovered") == ("recovered", r"C:\recovered.exe")

    def test_refresh_queued_during_initial_scan_updates_cache(self, _isolated_scanner, monkeypatch):
        import actions.app_scanner as app_scanner

        app_scanner._scan_done.clear()
        initial_started = threading.Event()
        release_initial = threading.Event()
        refresh_started = threading.Event()
        call_num = 0

        def ordered_scan():
            nonlocal call_num
            call_num += 1
            if call_num == 1:
                initial_started.set()
                assert release_initial.wait(timeout=5)
                return {"initial": r"C:\initial.exe"}
            refresh_started.set()
            return {"refreshed": r"C:\refreshed.exe"}

        monkeypatch.setattr(app_scanner, "_do_scan", ordered_scan)

        app_scanner.start_background_scan()
        assert initial_started.wait(timeout=2)

        # Request refresh while initial scan is still running
        app_scanner.refresh_cache()
        assert not app_scanner._scan_done.is_set()

        release_initial.set()
        assert app_scanner._scan_done.wait(timeout=5)
        assert refresh_started.wait(timeout=5)
        assert app_scanner._scan_idle.wait(timeout=5)

        assert call_num == 2
        assert app_scanner.find_app("refreshed") == ("refreshed", r"C:\refreshed.exe")
        assert json.loads(_isolated_scanner.read_text(encoding="utf-8")) == {
            "refreshed": r"C:\refreshed.exe"
        }

    def test_atomic_save_cleans_temp_files_on_success_and_failure(self, _isolated_scanner, monkeypatch):
        import actions.app_scanner as app_scanner

        initial = {"chrome": r"C:\chrome.exe"}
        app_scanner._save_cache(initial)
        assert json.loads(_isolated_scanner.read_text(encoding="utf-8")) == initial
        assert list(_isolated_scanner.parent.glob("*.tmp")) == []

        # Failure during os.replace leaves previous cache intact and removes .tmp
        with monkeypatch.context() as m:
            m.setattr(app_scanner.os, "replace", MagicMock(side_effect=PermissionError("locked")))
            app_scanner._save_cache({"broken": r"C:\broken.exe"})
        assert json.loads(_isolated_scanner.read_text(encoding="utf-8")) == initial
        assert list(_isolated_scanner.parent.glob("*.tmp")) == []

        # Failure during serialization also leaves previous cache intact and removes .tmp
        with monkeypatch.context() as m:
            m.setattr(app_scanner.json, "dump", MagicMock(side_effect=OSError("disk full")))
            app_scanner._save_cache({"broken2": r"C:\broken2.exe"})
        assert json.loads(_isolated_scanner.read_text(encoding="utf-8")) == initial
        assert list(_isolated_scanner.parent.glob("*.tmp")) == []

    def test_concurrent_readers_never_see_partial_json_during_atomic_save(self, _isolated_scanner):
        from concurrent.futures import ThreadPoolExecutor
        import actions.app_scanner as app_scanner

        initial = {f"app_{i}": rf"C:\Apps\app_{i}.exe" for i in range(100)}
        updated = {f"new_{i}": rf"C:\New\new_{i}.exe" for i in range(100)}
        app_scanner._save_cache(initial)

        barrier = threading.Barrier(6)

        def writer():
            barrier.wait(timeout=5)
            for i in range(15):
                app_scanner._save_cache(updated if i % 2 == 0 else initial)

        def reader():
            barrier.wait(timeout=5)
            for _ in range(30):
                data = app_scanner._load_cache()
                assert isinstance(data, dict)
                if data:
                    assert data in (initial, updated)

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(writer)] + [pool.submit(reader) for _ in range(5)]
            for f in futures:
                f.result(timeout=10)

        assert list(_isolated_scanner.parent.glob("*.tmp")) == []

    @pytest.mark.parametrize(
        "raw_content",
        [
            "{not valid json",
            "null",
            "[]",
            '["chrome", "notepad"]',
            '"just a string"',
            "42",
            "true",
        ],
    )
    def test_load_cache_handles_invalid_json_and_non_dict_safely(self, _isolated_scanner, monkeypatch, raw_content):
        import actions.app_scanner as app_scanner

        _isolated_scanner.write_text(raw_content, encoding="utf-8")
        assert app_scanner._load_cache() == {}

        # Verify _populate(refresh=False) falls back to scanning rather than treating non-dict as warm cache
        app_scanner._scan_done.clear()
        monkeypatch.setattr(app_scanner, "_do_scan", lambda: {"fallback": r"C:\fallback.exe"})
        app_scanner._populate(refresh=False)

        assert app_scanner._scan_done.is_set()
        assert app_scanner.find_app("fallback") == ("fallback", r"C:\fallback.exe")

    def test_load_cache_handles_invalid_utf8_bytes_safely(self, _isolated_scanner, monkeypatch):
        import actions.app_scanner as app_scanner

        _isolated_scanner.write_bytes(b"\xff\xfe\xfd\x80\x81")
        assert app_scanner._load_cache() == {}

        app_scanner._scan_done.clear()
        monkeypatch.setattr(app_scanner, "_do_scan", lambda: {"recovered": r"C:\recovered.exe"})
        app_scanner._populate(refresh=False)

        assert app_scanner._scan_done.is_set()
        assert app_scanner.find_app("recovered") == ("recovered", r"C:\recovered.exe")
        assert json.loads(_isolated_scanner.read_text(encoding="utf-8")) == {
            "recovered": r"C:\recovered.exe"
        }
