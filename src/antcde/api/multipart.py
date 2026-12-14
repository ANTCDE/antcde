"""
A streaming multipart/form-data body for uploads.

requests' own `files=` encoding builds the whole body in memory, and a seed
upload may be 500 MB. MultipartBody is a file-like object of known length:
requests sends it with a Content-Length header and reads it in blocks, so a
file is never held in memory as a whole. seek(0) rewinds it, so the client
can send it again on a retry.

The encoding matches urllib3's encode_multipart_formdata (WHATWG escaping of
names and file names): text fields without a Content-Type, files with one.
"""

import mimetypes
import os
import uuid
from pathlib import Path
from typing import Any, BinaryIO, Dict, Iterator, List, Optional, Sequence, Tuple, Union

from antcde.core.errors import ConfigError, UsageError
from antcde.core.redact import redact

CHUNK = 64 * 1024
CRLF = b"\r\n"


def _param(name: str, value: str) -> str:
    """name="value" with \\n, \\r and " percent-encoded, as browsers and curl do."""
    return f'{name}="' + value.translate({10: "%0A", 13: "%0D", 34: "%22"}) + '"'


def content_type_of(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


class _File:
    """One file part: its path, size at the start and the name and type it is sent with."""

    def __init__(self, field: str, path: Path):
        try:
            stat = path.stat()
        except FileNotFoundError:
            raise ConfigError(f"File not found: {path}", code="file_not_found",
                              hint="paths are relative to the current directory (MCP: cwd)")
        except OSError as e:
            raise ConfigError(f"Cannot read {path}: {e}")
        if not path.is_file():
            raise UsageError(f"Not a file: {path}", hint="--file takes one file per field; repeat it for more")
        self.field = field
        self.path = path
        self.size = stat.st_size
        self.filename = path.name
        self.content_type = content_type_of(path)


class MultipartBody:
    """
    multipart/form-data of text fields and files, read in order on demand.

    Use as a context manager (or call close()) so the open file is closed.
    """

    def __init__(self, fields: Sequence[Tuple[str, str]] = (), files: Sequence[Tuple[str, Union[str, Path]]] = (),
                 boundary: Optional[str] = None):
        self.boundary = boundary or uuid.uuid4().hex
        self.fields = [(name, value) for name, value in fields]
        self.files = [_File(field, Path(path)) for field, path in files]
        # Segments are bytes or a _File; the body is their concatenation.
        self._segments: List[Union[bytes, _File]] = []
        for name, value in self.fields:
            self._segments.append(self._head(f"Content-Disposition: form-data; {_param('name', name)}")
                                  + value.encode("utf-8") + CRLF)
        for part in self.files:
            self._segments.append(self._head(
                f"Content-Disposition: form-data; {_param('name', part.field)}; {_param('filename', part.filename)}",
                f"Content-Type: {part.content_type}"))
            self._segments.append(part)
            self._segments.append(CRLF)
        self._segments.append(f"--{self.boundary}--".encode() + CRLF)
        self._length = sum(s.size if isinstance(s, _File) else len(s) for s in self._segments)
        self._index = 0  # current segment
        self._offset = 0  # bytes read from it
        self._handle: Optional[BinaryIO] = None
        self._position = 0

    def _head(self, *headers: str) -> bytes:
        return (f"--{self.boundary}\r\n" + "".join(h + "\r\n" for h in headers) + "\r\n").encode("utf-8")

    @property
    def content_type(self) -> str:
        return f"multipart/form-data; boundary={self.boundary}"

    def describe(self) -> Dict[str, Any]:
        """What --dry-run shows: names, values of text fields, file names, sizes and types; never file contents."""
        return {
            "contentType": "multipart/form-data",
            "bytes": self._length,
            "fields": [{"name": name, "value": redact(value)} for name, value in self.fields],
            "files": [{"field": f.field, "filename": f.filename, "path": str(f.path), "bytes": f.size,
                       "contentType": f.content_type} for f in self.files],
        }

    # --- the file-like interface requests and urllib3 use ---

    def __len__(self) -> int:
        return self._length

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        if offset != 0 or whence != os.SEEK_SET:
            raise OSError("MultipartBody can only rewind to the start")
        self.close()
        self._index = self._offset = self._position = 0
        return 0

    def read(self, size: int = -1) -> bytes:
        out = bytearray()
        while self._index < len(self._segments) and (size < 0 or len(out) < size):
            want = -1 if size < 0 else size - len(out)
            segment = self._segments[self._index]
            if isinstance(segment, _File):
                chunk = self._read_file(segment, want)
                length = segment.size
            else:
                chunk = segment[self._offset:] if want < 0 else segment[self._offset:self._offset + want]
                length = len(segment)
            out += chunk
            self._offset += len(chunk)
            if self._offset >= length:
                self.close()
                self._index += 1
                self._offset = 0
        self._position += len(out)
        return bytes(out)

    def _read_file(self, part: _File, want: int) -> bytes:
        if self._handle is None:
            try:
                self._handle = open(part.path, "rb")
            except OSError as e:
                raise ConfigError(f"Cannot read {part.path}: {e}")
        left = part.size - self._offset
        chunk = self._handle.read(left if want < 0 else min(want, left))
        if not chunk and left:
            raise ConfigError(f"{part.path} got smaller while it was being uploaded", code="file_changed",
                              hint="upload it again once it is no longer being written")
        return chunk

    def __iter__(self) -> Iterator[bytes]:
        while True:
            chunk = self.read(CHUNK)
            if not chunk:
                return
            yield chunk

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None

    def __enter__(self) -> "MultipartBody":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
