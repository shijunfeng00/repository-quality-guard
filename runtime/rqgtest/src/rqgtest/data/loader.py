"""File-based test record loaders with optional, explicit cache preprocessing.

A loader yields complete serialized records, never automatically expands an
iterable stored *inside* a record. Only trusted pickle inputs are permitted.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any
import csv
import json
import os
import pickle
import tempfile


class DataLoader(ABC, Iterable):
    """Iterable records with an optional one-time, file-to-file preprocessing hook.

    Override ``_iter`` to consume a resolved filename. Override
    ``preprocessing(source, output)`` only for source formats that require
    conversion. The base implementation is intentionally unsupported.
    """

    _suffix = ""

    def __init__(self, path: str | Path):
        """Bind this loader to one serialized data file.
        Args:
            path: Existing file to read or preprocess when iteration begins.

        Returns:
            None. The instance stores the supplied constructor arguments.
        """
        self.source = Path(path)

    def preprocessing(self, source: Path, output: Path) -> None:
        """Convert a source file into the loader's serialized format.
        Args:
            source: Original fixture file.
            output: Temporary destination that must contain the complete result.

        Returns:
            None after writing the converted file.

        Raises:
            NotImplementedError: The concrete loader does not support conversion.
        """
        raise NotImplementedError("This loader does not require preprocessing")

    def filename(self) -> Path:
        """Resolve the file consumed by the loader.
        Returns:
            The source path directly, or a preprocessed cache path beside it.

        Raises:
            FileNotFoundError: The source is missing or conversion made no file.
            ValueError: A conversion loader has no declared cache suffix.
        """
        source = self.source
        if not source.is_file():
            raise FileNotFoundError(f"Expected one data source file: {source}")
        if type(self).preprocessing is DataLoader.preprocessing:
            return source
        if not self._suffix:
            raise ValueError("A preprocessing DataLoader must declare _suffix")
        # Class identity differentiates distinct transformations of one source.
        target = (
            source.parent
            / ".cache"
            / f"{source.name}.{type(self).__module__.replace('.', '_')}."
            f"{type(self).__qualname__}{self._suffix}"
        )
        if target.is_file():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        # Atomic replacement prevents a reader from opening a partial cache.
        fd, name = tempfile.mkstemp(
            prefix=".building-", suffix=self._suffix, dir=target.parent
        )
        os.close(fd)
        temporary = Path(name)
        try:
            self.preprocessing(source, temporary)
            if not temporary.is_file():
                raise FileNotFoundError(f"Preprocessing did not write {temporary}")
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        return target

    def __iter__(self) -> Iterator[Any]:
        """Iterate over records deserialized from the resolved source.
        Yields:
            Each record returned by the concrete loader.
        """
        return self._iter(self.filename())

    @abstractmethod
    def _iter(self, path: Path) -> Iterator[Any]:
        """Deserialize complete records from one prepared file.
        Args:
            path: Source or preprocessed file selected by ``filename``.

        Yields:
            One serialized record at a time.
        """


class JSONDataLoader(DataLoader):
    """Read one JSON document as a single record, including list values.
    The document's decoded value is yielded intact rather than expanding its
    contained list into multiple test records.
    """

    _suffix = ".json"

    def _iter(self, path: Path) -> Iterator[Any]:
        """Load the complete JSON document as one record.
        Args:
            path: JSON file to read as UTF-8.

        Yields:
            The value decoded from the document.
        """
        with path.open("r", encoding="utf-8") as stream:
            yield json.load(stream)


class JSONLDataLoader(DataLoader):
    """Read one JSON value per nonempty line, preserving nested containers.
    Blank lines are skipped and each nonempty line is decoded independently.
    """

    _suffix = ".jsonl"

    def _iter(self, path: Path) -> Iterator[Any]:
        """Decode each nonblank line independently.
        Args:
            path: UTF-8 JSON Lines file to read.

        Yields:
            The decoded value from each nonempty line.

        Raises:
            ValueError: A nonempty line is not valid JSON.
        """
        with path.open("r", encoding="utf-8") as stream:
            for line_no, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"Invalid JSONL: {path}:{line_no}: {exc}") from exc


class CSVDataLoader(DataLoader):
    """Read CSV rows as mappings without automatic type coercion.
    Cell values remain strings so test expectations can state conversions
    explicitly.
    """

    _suffix = ".csv"

    def _iter(self, path: Path) -> Iterator[Any]:
        """Validate the header and yield each row as a mapping.
        Args:
            path: CSV file encoded as UTF-8, optionally with a BOM.

        Yields:
            A dictionary mapping each header to its cell text.

        Raises:
            ValueError: The header is absent or repeated, or a row has extra cells.
        """
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if not reader.fieldnames or len(reader.fieldnames) != len(
                set(reader.fieldnames)
            ):
                raise ValueError(f"Missing or repeated CSV header: {path}")
            for row in reader:
                if None in row:
                    raise ValueError(f"CSV contains extra columns: {path}")
                yield dict(row)


class PickleDataLoader(DataLoader):
    """Read consecutive trusted pickle records from exactly one file.

    Every pickle.load result is one record; containers inside it stay intact.
    A non-EOF pickle error is propagated instead of being treated as completion.
    """

    _suffix = ".pkl"

    def _iter(self, path: Path) -> Iterator[Any]:
        """Read consecutive trusted pickle objects until clean end-of-file.
        Args:
            path: Trusted binary file containing one or more pickle objects.

        Yields:
            Each object decoded from the file.

        Raises:
            pickle.UnpicklingError: A serialized object is malformed.
        """
        with path.open("rb") as stream:
            while True:
                # EOF must be distinguished from a truncated/incomplete record.
                if not stream.read(1):
                    break
                stream.seek(-1, os.SEEK_CUR)
                yield pickle.load(stream)
