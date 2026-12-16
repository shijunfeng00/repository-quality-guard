"""Private, replaceable BM25 data. A reader owns one consistent SQLite snapshot."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

from .config import private_cache_directory


def index_path(root: Path, output: Path) -> Path:
    """Scope a database to one checkout and catalog location."""
    key = json.dumps([str(root.resolve()), str(output.resolve())]).encode()
    return private_cache_directory("api-bm25") / (
        hashlib.sha256(key).hexdigest() + ".sqlite"
    )


def catalog_stamp(output):
    """An exported catalog replaced or removed by the user needs revalidation."""
    stat = (output / "catalog.json").stat()
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def publish(path, index, metadata):
    """Publish postings and their exact declaration rows in a single replacement."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        target = Path(temp.name)
    try:
        with closing(sqlite3.connect(target)) as db:
            db.executescript("""
                CREATE TABLE meta(body TEXT);
                CREATE TABLE records(id INTEGER PRIMARY KEY, body TEXT);
                CREATE TABLE terms(field TEXT, token TEXT, body TEXT, PRIMARY KEY(field,token)) WITHOUT ROWID;
            """)
            db.execute("INSERT INTO meta VALUES(?)", (json.dumps(metadata),))
            db.executemany(
                "INSERT INTO records VALUES(?,?)",
                (
                    (
                        i,
                        json.dumps(
                            asdict(r), ensure_ascii=False, separators=(",", ":")
                        ),
                    )
                    for i, r in index.records.items()
                ),
            )
            db.executemany(
                "INSERT INTO terms VALUES(?,?,?)",
                (
                    (
                        field,
                        token,
                        json.dumps(
                            [(i, n, index.lengths[field][i]) for i, n in ids.items()],
                            separators=(",", ":"),
                        ),
                    )
                    for field, terms in index.postings.items()
                    for token, ids in terms.items()
                ),
            )
            db.commit()
        os.replace(target, path)
    finally:
        target.unlink(missing_ok=True)


def open_index(path):
    """Read a single committed view without creating files on misses."""
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.execute("BEGIN")
    return db


def prior_index(path, fields, record_type):
    """Rehydrate all posting lists only for updates, preserving document IDs."""
    postings = {k: {} for k in fields}
    lengths = {k: {} for k in fields}
    documents = {}
    with closing(open_index(path)) as db:
        for i, body in db.execute("SELECT id,body FROM records"):
            record = record_type(**json.loads(body))
            documents[i] = tuple(getattr(record, f) for f in fields)
            for field in fields:
                lengths[field][i] = 0
        for field, token, body in db.execute("SELECT field,token,body FROM terms"):
            hits = {}
            for i, count, length in json.loads(body):
                hits[i] = count
                lengths[field][i] = length
            postings[field][token] = hits
    return dict(documents=documents, lengths=lengths, postings=postings)


class SnapshotRecords:
    """Read just the declaration rows participating in the requested ranking."""

    def __init__(self, db, size, record_type):
        self.db = db
        self.size = size
        self.record_type = record_type
        self.rows = {}

    def __len__(self):
        return self.size

    def __getitem__(self, i):
        if i not in self.rows:
            (body,) = self.db.execute(
                "SELECT body FROM records WHERE id=?", (i,)
            ).fetchone()
            self.rows[i] = self.record_type(**json.loads(body))
        return self.rows[i]


class SnapshotTerms:
    """Resolve one field/token pair and the corresponding normalization lengths."""

    def __init__(self, db, field, lengths):
        self.db = db
        self.field = field
        self.lengths = lengths
        self.cache = {}

    def get(self, token, default=None):
        if token not in self.cache:
            row = self.db.execute(
                "SELECT body FROM terms WHERE field=? AND token=?", (self.field, token)
            ).fetchone()
            hits = {}
            if row:
                for i, count, length in json.loads(row[0]):
                    hits[i] = count
                    self.lengths[i] = length
            self.cache[token] = hits
        return self.cache[token] or default
