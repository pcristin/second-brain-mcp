"""Read source files relative to a checked directory in one vault snapshot."""
import os
from pathlib import Path
import stat


class SourceFileReader:
    def __init__(self, root: Path):
        self.root = root
        self.directory: Path | None = None
        self.fd: int | None = None
        self.prefix: str | None = None

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
            self.directory = None
            self.prefix = None

    def _open_directory(self, directory: Path) -> int:
        if self.directory == directory and self.fd is not None:
            return self.fd
        self.close()
        # Permit directory aliases inside the vault, then pin the resolved
        # path component by component so a symlink cannot redirect the read.
        relative = directory.resolve(strict=True).relative_to(self.root)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(self.root, flags)
        try:
            for part in relative.parts:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
        except BaseException:
            os.close(fd)
            raise
        self.directory, self.fd = directory, fd
        return fd

    def read_with_path(self, path: Path, limit: int) -> tuple[str, bytes | None]:
        raw = self.read(path, limit)
        if self.prefix is None:
            relative = path.parent.relative_to(self.root)
            self.prefix = relative.as_posix() + "/" if relative.parts else ""
        return self.prefix + path.name, raw

    def read(self, path: Path, limit: int) -> bytes | None:
        directory = self._open_directory(path.parent)
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path.name, flags, dir_fd=directory)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("source must be a regular file")
            if info.st_size > limit:
                return None
            raw = handle.read(info.st_size + 1)
            if len(raw) != info.st_size:
                raise ValueError("source changed during inspection")
            return raw
