"""Load public skins for the visible Friends rows on the launcher worker."""

import re
from pathlib import Path
from time import monotonic, time

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtGui import QPixmap

from wisc.core import storage
from wisc.services.wisc_skin_profiles import public_player_skin
from wisc.ui.account_widgets import player_head
from wisc.ui.tasks import ServiceRunner

_DISK_TTL_SECONDS = 300.0
_FAIL_TTL_SECONDS = 60.0


class FriendHeads(QObject):
    changed = pyqtSignal(str)

    def __init__(self, runner: ServiceRunner, parent: QObject, *, cache_dir: Path | None = None):
        super().__init__(parent)
        self.runner = runner
        self._cache_dir = cache_dir
        self._cache: dict[tuple[str, str], tuple[float, QPixmap]] = {}
        self._pending: dict[tuple[str, str], int] = {}
        self._visible: list[tuple[str, str]] = []
        self._disk_read = True

    def _disk_path(self, key: tuple[str, str]) -> Path | None:
        uid = re.sub(r"[^A-Za-z0-9_-]", "", key[0])
        name = re.sub(r"[^A-Za-z0-9_-]", "", key[1].lower())
        if not uid or not name:
            return None
        root = self._cache_dir if self._cache_dir is not None else storage.get_wisc_cache_dir("friend_heads")
        return root / f"{uid}_{name}.png"

    def _load_disk(self, key: tuple[str, str]) -> tuple[float, QPixmap] | None:
        path = self._disk_path(key)
        if path is None or not path.is_file():
            return None
        try:
            data = path.read_bytes()
            skin = QPixmap()
            if not data or not skin.loadFromData(data, "PNG"):
                return None
            # Show disk-cached skin immediately; mark stale if older than _DISK_TTL_SECONDS so it refreshes in background.
            age = max(0.0, time() - path.stat().st_mtime)
            return (monotonic() + _DISK_TTL_SECONDS - age if age < _DISK_TTL_SECONDS else 0.0, skin)
        except OSError:
            return None

    def _save_disk(self, key: tuple[str, str], data: bytes | None) -> None:
        path = self._disk_path(key)
        if path is None:
            return
        try:
            if not data:
                path.unlink(missing_ok=True)
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        except OSError:
            pass

    def clear(self, *, reuse_disk: bool = False) -> None:
        for token in self._pending.values():
            self.runner.cancel(token)
        self._pending.clear()
        self._cache.clear()
        self._visible.clear()
        self._disk_read = reuse_disk

    def face(self, person: dict, size: int) -> QPixmap:
        key = (person['id'], person['username'])
        entry = self._cache.get(key)
        if entry is None and self._disk_read:
            entry = self._load_disk(key)
            if entry is not None:
                self._cache[key] = entry
        return player_head(entry[1] if entry else QPixmap(), size)

    def show_people(self, people: list[dict]) -> None:
        self._visible = [(p['id'], p['username']) for p in people]
        self._pump()

    def _pump(self) -> None:
        for key in self._visible:
            if len(self._pending) >= 4:
                break
            if key in self._pending or (key in self._cache and self._cache[key][0] > monotonic()):
                continue
            self._pending[key] = self.runner.submit(
                lambda k=key: public_player_skin(*k),
                lambda data, k=key: self._finish(k, data),
                lambda error, k=key: self._finish(k, None, failed=True),
            )

    def _finish(self, key: tuple[str, str], data: bytes | None, *, failed: bool = False) -> None:
        self._pending.pop(key, None)
        skin = QPixmap()
        if data:
            skin.loadFromData(data, 'PNG')
            self._save_disk(key, data)
        elif failed:
            if key in self._cache:
                skin = self._cache[key][1]
            elif (disk := self._load_disk(key)) is not None:
                skin = disk[1]
        else:
            self._save_disk(key, None)
        self._cache[key] = (monotonic() + (_FAIL_TTL_SECONDS if failed else _DISK_TTL_SECONDS), skin)
        self.changed.emit(key[0])
        self._pump()
