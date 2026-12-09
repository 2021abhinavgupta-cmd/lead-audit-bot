"""Restoring a backup must leave sending paused (final review item 7).

There is no restore function: a restore is copying a snapshot back to
data/database.sqlite. So every snapshot scripts/backup_data.py writes is
itself paused; the live database is never touched."""
import importlib.util
import os
import sqlite3

ROOT = os.path.dirname(os.path.abspath(__file__))


def _backup_module():
    spec = importlib.util.spec_from_file_location("backup_data", os.path.join(ROOT, "scripts", "backup_data.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _live_db(path, paused_value):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT, updated_at DATETIME)")
    if paused_value is not None:
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('sending_paused', ?)", (paused_value,))
    conn.execute("CREATE TABLE email_history (id INTEGER PRIMARY KEY, subject TEXT)")
    conn.execute("INSERT INTO email_history (subject) VALUES ('kept')")
    conn.commit()
    conn.close()


def _setting(path, key="sending_paused"):
    conn = sqlite3.connect(path)
    try:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def test_a_snapshot_of_a_sending_database_restores_paused(tmp_path):
    backup = _backup_module()
    live, snap = tmp_path / "live.sqlite", tmp_path / "snap.sqlite"
    _live_db(live, "0")   # sending is on in the live database
    assert backup.snapshot(str(live), str(snap)) == "ok"
    assert _setting(snap) == "1"
    assert _setting(live) == "0"   # the live database is untouched
    conn = sqlite3.connect(snap)
    assert conn.execute("SELECT subject FROM email_history").fetchone()[0] == "kept"
    conn.close()


def test_a_snapshot_without_the_setting_or_table_is_paused_too(tmp_path):
    backup = _backup_module()
    live, snap = tmp_path / "live.sqlite", tmp_path / "snap.sqlite"
    _live_db(live, None)
    assert backup.snapshot(str(live), str(snap)) == "ok"
    assert _setting(snap) == "1"
    old, old_snap = tmp_path / "old.sqlite", tmp_path / "old-snap.sqlite"
    sqlite3.connect(old).close()   # a database from before app_settings (schema < 18)
    assert backup.snapshot(str(old), str(old_snap)) == "ok"
    assert _setting(old_snap) == "1"


def test_main_uses_snapshot():
    src = open(os.path.join(ROOT, "scripts", "backup_data.py"), encoding="utf-8").read()
    assert "snapshot(DB, dest)" in src
