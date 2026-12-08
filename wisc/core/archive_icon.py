"""Small references to icons embedded in installed mod archives."""

from dataclasses import dataclass
from os import fstat
from pathlib import Path
from zipfile import ZipFile


MAX_ICON_BYTES = 2 * 1024 * 1024
MAX_ICON_PIXELS = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ArchiveIcon:
    path: Path
    member: str
    mtime_ns: int
    size: int

    def read(self) -> bytes:
        with self.path.open("rb") as stream:
            stamp = fstat(stream.fileno())
            if (stamp.st_mtime_ns, stamp.st_size) != (self.mtime_ns, self.size):
                raise ValueError("The mod archive changed.")
            with ZipFile(stream) as jar:
                info = jar.getinfo(self.member)
                if info.is_dir() or info.file_size > MAX_ICON_BYTES:
                    raise ValueError("The mod icon is too large.")
                data = jar.read(info)
        if (data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a"))
                or (data.startswith(b"RIFF") and data[8:12] == b"WEBP")):
            return data
        raise ValueError("The mod icon is not a supported raster image.")
