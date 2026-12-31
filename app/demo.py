"""Demo data for a host that forgets its files when it restarts.

Save the current database and its uploads into demo_data/:   python -m app.demo
With ZAMPA_LOAD_DEMO=1 the app copies them back in whenever it has no vendors.

demo_data/ may end up in a public repository, so passwords, API keys, private links and
repeated-request records are removed. Only ever save made-up sample data.
"""

import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from app import store

DEFAULT_FOLDER = Path(__file__).resolve().parent.parent / "demo_data"


def folder() -> Path:
    return Path(os.environ.get("ZAMPA_DEMO_DIR") or DEFAULT_FOLDER)


def wanted() -> bool:
    return os.environ.get("ZAMPA_LOAD_DEMO") == "1"


def remove_secrets(db: sqlite3.Connection):
    db.execute("UPDATE organisations SET password_hash = ''")
    db.execute("UPDATE vendors SET token = NULL")
    for table in ["api_keys", "api_requests", "ai_calls", "invites", "vendor_accounts"]:
        db.execute(f"DELETE FROM {table}")  # invite codes and vendors' logins never leave this computer
    db.execute("UPDATE vendors SET account_id = NULL")
    # files that were uploaded but never became part of an application
    db.execute("DELETE FROM documents WHERE vendor_id IS NULL")


def save(target: Path):
    """Writes a cleaned copy of the current database and the files it uses."""
    target.mkdir(parents=True, exist_ok=True)
    copy_path = target / "app.db"
    copy_path.unlink(missing_ok=True)
    with closing(sqlite3.connect(store.db_path())) as source, closing(sqlite3.connect(copy_path)) as copy:
        source.backup(copy)
        with copy:
            remove_secrets(copy)
        copy.execute("PRAGMA journal_mode=DELETE")  # one file, with no side files
        copy.execute("VACUUM")  # or the deleted rows would still be readable inside the file
        names = [row[0] for row in copy.execute("SELECT stored_name FROM documents")]

    shutil.rmtree(target / "uploads", ignore_errors=True)
    (target / "uploads").mkdir()
    for name in names:
        shutil.copy(store.uploads_dir() / name, target / "uploads" / name)


def load_if_empty() -> bool:
    """Copies the demo data in, if asked to and there is no vendor yet. True if it did."""
    snapshot = folder() / "app.db"
    if not wanted() or not snapshot.is_file() or store.fetch_one("SELECT id FROM vendors LIMIT 1"):
        return False
    # today's count of AI calls must survive, or a reset would give a fresh allowance
    counted = store.fetch_all("SELECT day, number FROM ai_calls")
    with closing(sqlite3.connect(snapshot)) as source, closing(sqlite3.connect(store.db_path())) as live:
        source.backup(live)
    store.uploads_dir().mkdir(parents=True, exist_ok=True)
    for file in (folder() / "uploads").glob("*.pdf"):
        shutil.copy(file, store.uploads_dir() / file.name)

    store.init()  # adds anything newer than the snapshot
    with store.connect() as db:
        remove_secrets(db)  # in case the snapshot was made some other way
        for row in counted:
            db.execute("INSERT OR REPLACE INTO ai_calls VALUES (?, ?)", (row["day"], row["number"]))
    for vendor in store.fetch_all("SELECT id FROM vendors"):
        store.vendor_token(vendor["id"])  # fresh private links on this computer
    # one invite to try the vendor side with, listed on the staff "Invite vendor" page
    store.create_invite("hospital", "Demo Vendor Private Limited", "", "dealer",
                        store.get_settings("hospital").categories[0], "demo", days=365)
    return True


def main():
    store.init()
    vendors = store.fetch_all("SELECT sample_id FROM vendors")
    by_hand = sum(1 for vendor in vendors if not vendor["sample_id"])
    save(folder())
    print(f"Saved {len(vendors)} vendors to {folder()}")
    if by_hand:
        print(f"Check: {by_hand} of them were not loaded from a sample. Publish made-up data only.")


if __name__ == "__main__":
    main()
