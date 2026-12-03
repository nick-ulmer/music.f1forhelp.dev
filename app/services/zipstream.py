"""
zipstream.py - build a ZIP file on the fly and stream it to the browser.

A music library can be gigabytes. Building the whole zip in memory (or in a
temporary file) before sending would be slow to start and wasteful, so we
produce the zip in small pieces and hand each piece to the HTTP response as
soon as it exists.

How it works: Python's zipfile can write to an object that only has `write()`
(no seeking). We give it a small in-memory "sink" that collects bytes, and after
every chunk we yield whatever the sink collected, then empty it.

ZIP_STORED (no compression) is used on purpose: MP3/M4A/Opus are already
compressed, so deflating them wastes CPU for ~0% gain.
"""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Iterator


class _Sink:
    """Minimal write-only file object that buffers bytes until drained."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def write(self, data: bytes) -> int:
        self._buffer.extend(data)
        return len(data)

    def flush(self) -> None:  # required by the file protocol; nothing to do
        pass

    def drain(self) -> bytes:
        """Return everything collected so far and reset the buffer."""
        data = bytes(self._buffer)
        self._buffer.clear()
        return data


def stream_zip(files: list[tuple[Path, str]], chunk_size: int = 1024 * 1024) -> Iterator[bytes]:
    """
    Yield the bytes of a ZIP archive containing the given files.

    files: list of (path on disk, name inside the zip). Names should use
           forward slashes, e.g. "Artist/Title.mp3".
    """
    sink = _Sink()

    def pending() -> Iterator[bytes]:
        """Yield whatever the sink holds, but never an empty piece."""
        data = sink.drain()
        if data:
            yield data

    with zipfile.ZipFile(sink, mode="w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
        for path, archive_name in files:
            # force_zip64 lets a single entry exceed 4 GB if it ever has to.
            with path.open("rb") as source, archive.open(archive_name, "w", force_zip64=True) as target:
                while chunk := source.read(chunk_size):
                    target.write(chunk)
                    yield from pending()
            yield from pending()
    # Leaving the `with` block writes the central directory (the zip's index).
    yield from pending()
