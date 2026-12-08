"""Shared bounded artwork loading, without importing content services at startup."""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
from math import ceil
from pathlib import Path
from threading import local
from time import monotonic
from weakref import WeakSet

from PyQt6.QtCore import QByteArray, QBuffer, QIODevice, QObject, QSize, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QImage, QImageReader, QPixmap

from wisc.core.paths import ASSETS_DIR
from wisc.ui import performance
from wisc.ui.components import asset_icon
from wisc.ui.tasks import ServiceRunner

_image_sessions = local()
_MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024
_MAX_SOURCE_PIXELS = 32_000_000
_MAX_COVER_SIDE = 2560
ImageSize = int | tuple[int, int]


def _is_remote(source: str | bytes) -> bool:
    return isinstance(source, str) and QUrl(source).scheme() in {"http", "https"}


@performance.timed("image.fetch")
def _fetch_image(source: str) -> bytes:
    import requests

    session = getattr(_image_sessions, "session", None)
    if session is None:
        session = _image_sessions.session = requests.Session()
    with session.get(source, stream=True, timeout=(4, 12)) as response:
        response.raise_for_status()
        chunks = BytesIO()
        for chunk in response.iter_content(64 * 1024):
            if chunks.tell() + len(chunk) > _MAX_DOWNLOAD_BYTES:
                raise ValueError("Artwork is too large.")
            chunks.write(chunk)
        return chunks.getvalue()


def _decode_size(width: int, height: int, limit: ImageSize) -> tuple[int, int]:
    if isinstance(limit, int):
        scale = min(1.0, limit / max(width, height))
    else:
        # Keep the original aspect so draw_cover can crop precisely at paint time.
        scale = min(1.0, _MAX_COVER_SIDE / max(width, height), max(limit[0] / width, limit[1] / height))
    return max(1, ceil(width * scale)), max(1, ceil(height * scale))


@performance.timed("image.load")
def _read_image(source: str | bytes, limit: ImageSize) -> QImage:
    """Decode within the requested size, using a format's scaled decode when available."""
    if isinstance(source, str):
        if _is_remote(source):
            return _read_image(_fetch_image(source), limit)
        path = Path(source)
        if path.stat().st_size > _MAX_DOWNLOAD_BYTES:
            raise ValueError("Artwork is too large.")
        return _read_with_qt(QImageReader(str(path)), limit)
    if len(source) > _MAX_DOWNLOAD_BYTES:
        raise ValueError("Artwork is too large.")
    data = QByteArray(source)
    device = QBuffer(data)
    device.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(device)
    if reader.format() in (b"jpeg", b"png", b"webp"):
        return _read_with_qt(reader, limit)

    # Keep the existing Pillow support for other raster formats.
    from PIL import Image
    with Image.open(BytesIO(source)) as image:
        if image.width * image.height > _MAX_SOURCE_PIXELS:
            raise ValueError("Artwork is too large.")
        image.thumbnail(_decode_size(image.width, image.height, limit))
        rgba = image.convert("RGBA")
        return QImage(rgba.tobytes(), rgba.width, rgba.height,
                      QImage.Format.Format_RGBA8888).copy()


def _read_with_qt(reader: QImageReader, limit: ImageSize) -> QImage:
    size = reader.size()
    if size.width() * size.height() > _MAX_SOURCE_PIXELS:
        raise ValueError("Artwork is too large.")
    if size.isValid() and not size.isEmpty():
        target = QSize(*_decode_size(size.width(), size.height(), limit))
        if target != size:
            reader.setScaledSize(target)
    image = reader.read()
    if image.isNull():
        raise ValueError("Artwork could not be decoded.")
    return image


@dataclass
class _ImageRequest:
    source: str | bytes
    limit: ImageSize
    blur: bool | int
    remote: bool
    clients: WeakSet[ContentImages] = field(default_factory=WeakSet)
    payload: bytes | None = None

    @property
    def priority(self) -> int:
        return max((client.priority for client in self.clients), default=-1)

    @property
    def mod_artwork(self) -> bool:
        return all(client._mod_artwork for client in self.clients)


class ImageStore(QObject):
    """Share a cache and independently bound network transfers and image decoding."""

    ready = pyqtSignal(str)
    MAX_BYTES = 24 * 1024 * 1024
    MOD_BYTES = 6 * 1024 * 1024
    HIDDEN_MOD_BYTES = 2 * 1024 * 1024
    MAX_MOD_IMAGES = 256
    MAX_REQUESTS = 256
    FETCH_SLOTS = 2
    DECODE_SLOTS = 2

    def __init__(self, runner: ServiceRunner):
        super().__init__(runner)
        self.runner = runner
        self.cache: OrderedDict[str, QPixmap] = OrderedDict()
        self._backdrop_keys: OrderedDict[str, None] = OrderedDict()
        self._mod_keys: set[str] = set()
        self._visible_mod_clients: WeakSet[ContentImages] = WeakSet()
        self.failed: OrderedDict[str, float] = OrderedDict()
        self.requests: dict[str, _ImageRequest] = {}
        self.queue: deque[str] = deque()
        self.active = 0
        self._mod_decoding = False
        self._fetching = 0
        self._fetch_runner: ServiceRunner | None = None
        self._decode_runner: ServiceRunner | None = None
        self.bytes = 0
        self.mod_bytes = 0
        self.fallback = asset_icon(ASSETS_DIR / 'tab-icons' / 'mods.svg').pixmap(QSize(128, 128))
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._pump)
        runner.closing.connect(self._close)

    def request(self, client: ContentImages, key: str, source: str | bytes, limit: ImageSize, blur: bool | int) -> None:
        if self.runner._closed:
            return
        request = self.requests.get(key)
        if request is None:
            # Reserve space for the sharp and blurred backdrop while lists churn.
            if len(self.requests) >= (self.MAX_REQUESTS if client.priority else self.MAX_REQUESTS - 2):
                return
            request = self.requests[key] = _ImageRequest(source, limit, blur, _is_remote(source))
            self.queue.append(key)
            self._timer.start(0)
        request.clients.add(client)
        client._pending.add(key)

    def set_visible(self, client: ContentImages, visible: bool) -> None:
        if visible:
            if client._mod_artwork:
                self._visible_mod_clients.add(client)
        elif client._mod_artwork:
            self._visible_mod_clients.discard(client)
            self.discard(client, tuple(client._pending))
            self._trim_mod_cache()
        else:
            self.discard(client, tuple(self.queue))

    def discard(self, client: ContentImages, keys: Iterable[str]) -> None:
        freed_buffer = False
        for key in keys:
            client._pending.discard(key)
            request = self.requests.get(key)
            if request is not None:
                request.clients.discard(client)
                if not request.clients and key in self.queue:
                    freed_buffer |= request.payload is not None
                    self.requests.pop(key)
                    self.queue.remove(key)
        if freed_buffer and self.queue:
            self._timer.start(0)

    def _pump(self) -> None:
        if self.runner._closed:
            return
        # Decode jobs also hold their encoded bytes until the result is delivered.
        buffered = self._fetching + sum(request.payload is not None for request in self.requests.values())
        for key in sorted(self.queue, key=lambda value: -self.requests[value].priority):
            request = self.requests[key]
            if not request.clients:
                self.requests.pop(key)
                buffered -= request.payload is not None
            elif request.remote and request.payload is None:
                if buffered >= self.FETCH_SLOTS:
                    continue
                self._start_fetch(key, request.source)
                buffered += 1
            else:
                mod_artwork = request.mod_artwork
                if self.active >= self.DECODE_SLOTS or (mod_artwork and self._mod_decoding):
                    continue
                self._start_decode(key, request, mod_artwork=mod_artwork)
            self.queue.remove(key)

    def _start_fetch(self, key: str, source: str) -> None:
        if self._fetch_runner is None:
            self._fetch_runner = ServiceRunner(self, workers=self.FETCH_SLOTS, name="image transfers")
        self._fetching += 1
        self._fetch_runner.submit(
            lambda: _fetch_image(source),
            lambda payload: self._fetched(key, payload),
            lambda error: self._fetched(key, None),
        )

    def _fetched(self, key: str, payload: bytes | None) -> None:
        self._fetching -= 1
        request = self.requests[key]
        if payload is None:
            self._publish(key, None)
        elif any(client._visible for client in request.clients):
            request.payload = payload
            self.queue.append(key)
        else:
            self.requests.pop(key)
            for client in request.clients:
                client._pending.discard(key)
        self._timer.start(0)

    def _start_decode(self, key: str, request: _ImageRequest, *, mod_artwork: bool) -> None:
        if self._decode_runner is None:
            self._decode_runner = ServiceRunner(self, workers=self.DECODE_SLOTS, name="image decoding")
        self.active += 1
        if mod_artwork:
            # PNG and WebP may need a full-size intermediate even for a tiny thumbnail.
            self._mod_decoding = True
        source = request.payload if request.payload is not None else request.source
        limit, blur = request.limit, request.blur
        self._decode_runner.submit(
            lambda: _read_blurred_image(source, limit, blur) if blur else _read_image(source, limit),
            lambda image: self._finished(key, image, mod_artwork=mod_artwork),
            lambda error: self._finished(key, None, mod_artwork=mod_artwork),
        )

    @performance.timed("image.publish")
    def _finished(self, key: str, image: QImage | None, *, mod_artwork: bool) -> None:
        self.active -= 1
        if mod_artwork:
            self._mod_decoding = False
        self._publish(key, image)
        self._timer.start(0)

    def _publish(self, key: str, image: QImage | None) -> None:
        request = self.requests.pop(key)
        if not request.clients:
            return
        if image is None or image.isNull():
            self.failed[key] = monotonic() + 30
            while len(self.failed) > 128:
                self.failed.popitem(last=False)
        else:
            pixmap = QPixmap.fromImage(image)
            if key in self.cache:
                self._evict(key)
            self.cache[key] = pixmap
            cost = pixmap.width() * pixmap.height() * 4
            self.bytes += cost
            if request.mod_artwork:
                self._mod_keys.add(key)
                self.mod_bytes += cost
                self._trim_mod_cache()
            self._trim_cache()
        self.ready.emit(key)

    def retain_backdrop(self, key: str) -> None:
        self._backdrop_keys[key] = None
        self._backdrop_keys.move_to_end(key)
        if len(self._backdrop_keys) > 2:
            self._backdrop_keys.popitem(last=False)
            self._trim_cache()

    def touch(self, key: str, client: ContentImages) -> None:
        if key in self._mod_keys and not client._mod_artwork:
            self._mod_keys.remove(key)
            pixmap = self.cache[key]
            self.mod_bytes -= pixmap.width() * pixmap.height() * 4
        self.cache.move_to_end(key)

    def _evict(self, key: str) -> None:
        pixmap = self.cache.pop(key)
        cost = pixmap.width() * pixmap.height() * 4
        self.bytes -= cost
        if key in self._mod_keys:
            self._mod_keys.remove(key)
            self.mod_bytes -= cost

    def _trim_mod_cache(self) -> None:
        limit = self.MOD_BYTES if self._visible_mod_clients else self.HIDDEN_MOD_BYTES
        if self.mod_bytes > limit or len(self._mod_keys) > self.MAX_MOD_IMAGES:
            for key in tuple(self.cache):
                if key in self._mod_keys and key not in self._backdrop_keys:
                    self._evict(key)
                    if self.mod_bytes <= limit and len(self._mod_keys) <= self.MAX_MOD_IMAGES:
                        break

    def _trim_cache(self) -> None:
        visible = sum(self.cache[key].width() * self.cache[key].height() * 4
                      for key in self._backdrop_keys if key in self.cache)
        limit = max(self.MAX_BYTES, visible + 4 * 1024 * 1024)
        while self.bytes > limit or len(self.cache) - len(self._mod_keys) > 96:
            oldest = next(
                key for key in self.cache
                if key not in self._backdrop_keys and (self.bytes > limit or key not in self._mod_keys)
            )
            self._evict(oldest)

    def _close(self) -> None:
        self._timer.stop()
        self.queue.clear()
        self.requests.clear()
        self.cache.clear()
        self._backdrop_keys.clear()
        self._mod_keys.clear()
        self._visible_mod_clients.clear()
        self.failed.clear()
        self.bytes = 0
        self.mod_bytes = 0
        for lane in (self._fetch_runner, self._decode_runner):
            if lane is not None:
                lane.close(wait=False)


@performance.timed("image.blur")
def _read_blurred_image(source: str | bytes, limit: ImageSize, blur: bool | int = True) -> QImage:
    from wisc.ui.theme import ARTWORK_BLUR_LIMIT, ARTWORK_BLUR_RADIUS
    image = _read_image(source, min(limit if isinstance(limit, int) else max(limit), ARTWORK_BLUR_LIMIT))
    radius = ARTWORK_BLUR_RADIUS if blur is True else blur
    return blur_image(image, radius)


def blur_image(image: QImage, radius: float) -> QImage:
    from PIL import Image, ImageFilter

    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    if image.isNull():
        return image
    pixels = image.constBits().asstring(image.sizeInBytes())
    rgba = Image.frombytes('RGBA', (image.width(), image.height()), pixels)
    rgba = rgba.filter(ImageFilter.GaussianBlur(radius))
    return QImage(rgba.tobytes(), rgba.width, rgba.height,
                  QImage.Format.Format_RGBA8888).copy()


class ContentImages(QObject):
    """Visibility-scoped access to the application's bounded shared image store."""

    ready = pyqtSignal(str)

    def __init__(self, runner: ServiceRunner, parent: QObject | None = None, *,
                 priority: int = 0, mod_artwork: bool = False):
        super().__init__(parent)
        self.runner = runner
        self.priority = priority
        self._mod_artwork = mod_artwork
        store = getattr(runner, '_image_store', None)
        if store is None:
            store = runner._image_store = ImageStore(runner)
        self._store = store
        self._cache = store.cache
        self._pending: set[str] = set()
        self._deferred: set[str] = set()
        self._visible = False
        store.ready.connect(self._finished)
        self.fallback = store.fallback

    @staticmethod
    def key(source: str | bytes, limit: ImageSize = 128, *, blur: bool | int = False) -> str:
        # Do not retain potentially large byte payloads in a memoized function.
        identity = sha256(source).hexdigest() if isinstance(source, bytes) else source
        suffix = ":blur" if blur is True else f":blur:{blur}" if blur else ""
        size = str(limit) if isinstance(limit, int) else f"{limit[0]}x{limit[1]}"
        return f"{size}:{identity}{suffix}"

    @property
    def _active(self) -> int:
        return self._store.active

    @property
    def _queued(self) -> tuple[str, ...]:
        return tuple(key for key in self._store.queue if key in self._pending)

    def set_visible(self, visible: bool) -> None:
        self._visible = visible
        self._store.set_visible(self, visible)
        if visible:
            deferred, self._deferred = self._deferred, set()
            for key in deferred:
                self.ready.emit(key)

    def discard(self, keys: Iterable[str]) -> None:
        self._store.discard(self, keys)

    def has_failed(self, key: str) -> bool:
        return self._store.failed.get(key, 0) > monotonic()

    def is_pending(self, key: str) -> bool:
        return key in self._pending

    def get(self, source: str | bytes | None, limit: ImageSize = 128, *, blur: bool | int = False) -> QPixmap | None:
        if not source:
            return None
        key = self.key(source, limit, blur=blur)
        cached = self._cache.get(key)
        if cached is None and isinstance(limit, tuple) and not blur:
            _, _, identity = key.partition(":")
            for w, h in ((limit[0] + 256, limit[1]), (limit[0], limit[1] + 256), (limit[0] + 256, limit[1] + 256)):
                larger_key = f"{w}x{h}:{identity}"
                if (cached := self._cache.get(larger_key)) is not None:
                    key = larger_key
                    break
        if self.priority:
            self._store.retain_backdrop(key)
        if cached is not None:
            self._store.touch(key, self)
            return cached
        if self._visible and key not in self._pending and not self.has_failed(key):
            self._store.request(self, key, source, limit, blur)
        return None

    def _finished(self, key: str) -> None:
        if key not in self._pending:
            return
        self._pending.discard(key)
        if self._visible:
            self.ready.emit(key)
        else:
            self._deferred.add(key)
