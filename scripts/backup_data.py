"""Daily backup of the leads app's SQLite database.

Uses sqlite3's online backup API, which gives a consistent snapshot even while
the app is writing (a plain file copy of a live SQLite file can be torn).

Keeps the last KEEP daily snapshots in E:/Backups/leads and, if OneDrive exists,
one extra copy of the newest snapshot there so a laptop disk failure cannot take
every copy at once. Screenshots are re-creatable and ~100 MB, so they are only
mirrored weekly (Sundays). Outreach audit screenshots (data/outreach_shots,
evidence for hand made audits, not re-creatable) are copied every day.

Every snapshot is written with sending paused (app_settings sending_paused =
"1"), so restoring one (copying it back to data/database.sqlite) never starts
sending on its own: the owner resumes from the banner after Test connection.
The live database is never changed.

Run:  python scripts/backup_data.py
"""
import os
import shutil
import sqlite3
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "database.sqlite")
SHOTS = os.path.join(ROOT, "data", "screenshots")
OUTREACH_SHOTS = os.path.join(ROOT, "data", "outreach_shots")
LOCAL_DIR = r"E:\Backups\leads"
ONEDRIVE_DIR = os.path.join(os.path.expanduser("~"), "OneDrive", "Backups", "leads-app")
KEEP = 14


def mirror_screenshots(src: str, mirror: str) -> int:
    """Copy new files (not folders) from src into mirror; returns how many."""
    os.makedirs(mirror, exist_ok=True)
    added = 0
    for f in os.listdir(src):
        path = os.path.join(src, f)
        target = os.path.join(mirror, f)
        if os.path.isfile(path) and not os.path.exists(target):
            shutil.copy2(path, target)
            added += 1
    return added


def copy_outreach_shots(src: str, dest: str) -> bool:
    """Copy the outreach audit screenshot tree (lead id folders) into dest."""
    if not os.path.isdir(src):
        return False
    shutil.copytree(src, dest, dirs_exist_ok=True)
    return True


def snapshot(src_path: str, dest_path: str) -> str:
    """Online backup of src_path into dest_path, then pause sending in the
    copy only (a restored snapshot must never send on its own) and return
    the copy's integrity_check result ("ok" when it is sound)."""
    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(dest_path)
    try:
        src.backup(dst)
        dst.execute(
            "CREATE TABLE IF NOT EXISTS app_settings ("
            "key TEXT PRIMARY KEY, value TEXT, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
        )
        dst.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES ('sending_paused', '1', CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value = '1', updated_at = CURRENT_TIMESTAMP"
        )
        dst.commit()
        return dst.execute("pragma integrity_check").fetchone()[0]
    finally:
        dst.close()
        src.close()


def main() -> int:
    if not os.path.exists(DB):
        print(f"[Backup] database not found at {DB}")
        return 1
    os.makedirs(LOCAL_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    dest = os.path.join(LOCAL_DIR, f"database-{stamp}.sqlite")

    ok = snapshot(DB, dest)
    if ok != "ok":
        print(f"[Backup] snapshot failed integrity check: {ok}")
        os.remove(dest)
        return 2
    print(f"[Backup] wrote {dest} ({os.path.getsize(dest) // 1024} KB)")

    snaps = sorted(f for f in os.listdir(LOCAL_DIR) if f.startswith("database-"))
    for old in snaps[:-KEEP]:
        os.remove(os.path.join(LOCAL_DIR, old))

    if os.path.isdir(os.path.expanduser(r"~\OneDrive")):
        try:
            os.makedirs(ONEDRIVE_DIR, exist_ok=True)
            shutil.copy2(dest, os.path.join(ONEDRIVE_DIR, "database-latest.sqlite"))
            print("[Backup] copied newest snapshot to OneDrive")
        except Exception as e:
            print(f"[Backup] OneDrive copy failed (local copy is fine): {e}")

    if datetime.now().weekday() == 6 and os.path.isdir(SHOTS):
        added = mirror_screenshots(SHOTS, os.path.join(LOCAL_DIR, "screenshots"))
        print(f"[Backup] mirrored {added} new screenshots")
    try:
        if copy_outreach_shots(OUTREACH_SHOTS, os.path.join(LOCAL_DIR, "outreach_shots")):
            print("[Backup] copied outreach audit screenshots")
    except Exception as e:
        print(f"[Backup] outreach screenshot copy failed (database copy is fine): {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
