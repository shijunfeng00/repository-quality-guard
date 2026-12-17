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


def index_path(root: Path, output: Path, tokenizer: str) -> Path:
    """Locate private postings for one checkout and catalog export.

    Args:
        root: Repository supplying declarations.
        output: Directory containing the exported catalog.
        tokenizer: Token pattern shared by document indexing and query lookup.

    Returns:
        Database path keyed by both canonical locations.
    """
    key = json.dumps([str(root.resolve()), str(output.resolve()), tokenizer]).encode()
    return private_cache_directory("api-bm25") / (
        hashlib.sha256(key).hexdigest() + ".sqlite"
    )


def catalog_stamp(output):
    """Capture the identity of a published catalog.

    Args:
        output: Directory containing catalog.json.

    Returns:
        Device, inode, size and nanosecond timestamps for invalidation.
    """
    stat = (output / "catalog.json").stat()
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def publish(path, index, metadata):
    """Publish the rows and posting lists as one replaceable file.

    Args:
        path: Private SQLite destination.
        index: Updated document IDs, lengths and posting lists.
        metadata: Input identity, coverage and ranking statistics.

    Returns:
        None after the transaction commits and the new file replaces the old one.
    """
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
    """Pin one committed view during a search or incremental rebuild.

    Args:
        path: Existing database to open in read-only mode.

    Returns:
        Connection owned and closed by the caller.
    """
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.execute("BEGIN")
    return db


def prior_index(path, fields, record_type):
    """Restore the previous document mapping for an incremental refresh.

    Args:
        path: Private database of the previous publication.
        fields: Ordered field names shared with the tokenizer.
        record_type: Constructor for stored declaration rows.

    Returns:
        Documents, lengths including zeros, and postings indexed by document ID.
    """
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
    """Read declaration rows lazily within a single query.

    The collection size includes every indexed document for BM25 normalization.
    Repeated hits reuse decoded rows for the lifetime of the connection.
    """

    def __init__(self, db, size, record_type):
        """Bind a row reader to one consistent database view.

        Args:
            db: Read transaction shared with the posting readers.
            size: Total count in this snapshot.
            record_type: Constructor for the stored record fields.

        Returns:
            None. Rows are decoded on demand.
        """
        self.db = db
        self.size = size
        self.record_type = record_type
        self.rows = {}

    def __len__(self):
        """Count all indexed records, including unseen rows.

        Returns:
            The corpus size for inverse document frequency.
        """
        return self.size

    def __getitem__(self, i):
        """Resolve an ID emitted by a posting list in this snapshot.

        Args:
            i: Stable document ID from the same database transaction.

        Returns:
            Declaration row with source provenance and signature.
        """
        if i not in self.rows:
            (body,) = self.db.execute(
                "SELECT body FROM records WHERE id=?", (i,)
            ).fetchone()
            self.rows[i] = self.record_type(**json.loads(body))
        return self.rows[i]


class SnapshotTerms:
    """Load a field-specific posting list and normalization lengths together.

    The cache lives for one query and includes empty lookups.
    The scorer shares the lengths mapping with this reader.
    """

    def __init__(self, db, field, lengths):
        """Prepare an empty per-field lookup cache.

        Args:
            db: Read transaction shared with the document reader.
            field: Indexed field to query.
            lengths: Caller-owned mapping updated alongside posting retrieval.

        Returns:
            None. No posting data is loaded during setup.
        """
        self.db = db
        self.field = field
        self.lengths = lengths
        self.cache = {}

    def get(self, token, default=None):
        """Read term frequencies and fill lengths for the corresponding documents.

        Args:
            token: Normalized lookup term.
            default: Result for an absent term.

        Returns:
            Document frequencies for the term, or the supplied default.
        """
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
