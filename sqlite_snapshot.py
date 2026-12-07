"""Prepare a consistent SQLite image, including committed changes in its open journal."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
import tempfile
import time


@contextmanager
def snapshot_database(source):
    source = Path(source).resolve(strict=True)
    if not source.is_file():
        raise ValueError("Choose a regular SQLite database file.")
    # The SQLite backup API writes a database, so it needs a private working file.
    # A unique directory on this volume also avoids sending a user's database to system temp.
    parent = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix=".mesh-snapshot-", dir=parent) as directory:
        image = Path(directory) / source.name
        try:
            uri = source.as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=1)) as reader:
                reader.execute("PRAGMA query_only=ON")
                with closing(sqlite3.connect(image)) as writer:
                    os.chmod(image, 0o600)
                    deadline = time.monotonic() + 120

                    def check_time(status, remaining, total):
                        if time.monotonic() > deadline:
                            raise TimeoutError("Database is too busy to snapshot within two minutes.")

                    reader.backup(writer, pages=256, progress=check_time, sleep=0.05)
                    # The recipient should need precisely one file, even if the source runs in WAL mode.
                    if writer.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() != "delete":
                        raise ValueError("Could not prepare a single-file database.")
        except sqlite3.Error as exc:
            raise ValueError(f"Unable to snapshot the database: {exc}") from exc
        yield image
