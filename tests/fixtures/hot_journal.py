"""Leave a real hot journal beside a SQLite file: change it in an open transaction, then be killed.

With a one-page cache the changed pages are written to the file before any commit, so the file alone holds half a
change and the journal beside it holds the pages as they were.  Usage: hot_journal.py DB SQL...
"""
import os
import signal
import sqlite3
import sys


def fill(connection):
    """Pages enough that one update cannot stay in the cache."""
    connection.execute("CREATE TABLE filler(n INTEGER PRIMARY KEY, text TEXT)")
    connection.executemany("INSERT INTO filler(text) VALUES(?)", [("x" * 400,)] * 400)


if __name__ == "__main__":
    db = sqlite3.connect(sys.argv[1], isolation_level=None)
    db.execute("PRAGMA cache_size=1")
    db.execute("BEGIN IMMEDIATE")
    for statement in sys.argv[2:]:
        db.execute(statement)
    db.execute("CREATE TABLE IF NOT EXISTS filler(n INTEGER PRIMARY KEY, text TEXT)")
    db.execute("INSERT INTO filler(text) SELECT hex(randomblob(200)) FROM filler")
    db.execute("UPDATE filler SET text=hex(randomblob(200))")
    db.execute("INSERT INTO filler(text) VALUES(hex(randomblob(4000)))")
    os.kill(os.getpid(), signal.SIGKILL)
