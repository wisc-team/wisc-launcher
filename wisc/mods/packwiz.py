"""Read packwiz manifests into the launcher's reviewed installation plan."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import hashlib
from pathlib import Path, PurePosixPath
import re
from threading import Event
from typing import Callable, ContextManager, Iterator
from urllib.parse import quote, urljoin, urlsplit

import requests

from wisc.mods.manager import tomllib
from wisc.mods.modpacks import (
    MAX_MANIFEST_BYTES, MAX_PACK_FILES, PackFile, PackPlan, _check_cancel, _curseforge_files,
    _hashes, _text, _validate_destinations, _version, safe_pack_path, validate_pack_url,
)
from wisc.mods.platform import ModPlatformClient


def _host(url: str) -> str:
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.port not in (443, None) or parsed.fragment or "\\" in url
            or any(ord(c) < 33 for c in url)):
        raise ValueError("Use an HTTPS packwiz URL without embedded credentials.")
    return parsed.hostname


def _resolve(base: Path | str, path: str) -> Path | str:
    path = safe_pack_path(path, destination=False)
    if isinstance(base, str):
        return urljoin(base, quote(path, safe="/"))
    candidate = base.parent / path
    if candidate.is_symlink() or not candidate.resolve().is_relative_to(base.parent.resolve()):
        raise ValueError("A packwiz file points outside its pack directory.")
    return candidate


@contextmanager
def _open(client: ModPlatformClient, source: str | Path, cancel: Event | None) -> Iterator[Iterator[bytes]]:
    _check_cancel(cancel)
    if isinstance(source, Path):
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"Missing or invalid packwiz file: {source.name}")
        with source.open("rb") as stream:
            yield iter(lambda: stream.read(128 * 1024), b"")
        return
    origin = _host(source)
    try:
        for _ in range(5):
            _check_cancel(cancel)
            with client._session().get(source, stream=True, timeout=(5, 30), allow_redirects=False,
                                       headers={"User-Agent": "Wisc (Minecraft Java content manager)"}) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    source = urljoin(source, response.headers.get("Location", ""))
                    if _host(source) != origin:
                        validate_pack_url(source)
                    continue
                if response.status_code != 200:
                    raise ValueError(f"Packwiz download failed (HTTP {response.status_code}). Check the pack URL.")
                yield response.iter_content(128 * 1024)
                return
        raise ValueError("Too many redirects while reading the packwiz pack.")
    except requests.RequestException:
        raise ConnectionError("Could not download a packwiz file. Check the URL and your connection.") from None


def open_content(client: ModPlatformClient, index: Path | str, file: PackFile,
                 cancel: Event | None) -> ContextManager[Iterator[bytes]]:
    source = _resolve(index, file.packwiz_path) if file.packwiz_path else file.urls[0]
    return _open(client, source, cancel)


def _checksum(entry: dict, fallback: str = "sha256") -> dict[str, str]:
    algorithm = entry.get("hash-format", fallback)
    if not isinstance(algorithm, str):
        raise ValueError("Invalid packwiz checksum format.")
    return _hashes({algorithm: entry.get("hash")}, allow_md5=True)


def _table(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("The packwiz manifest contains a missing or invalid table.")
    return value


def prepare_packwiz(client: ModPlatformClient, source: Path | str, progress: Callable,
                    cancel: Event | None) -> PackPlan:
    remaining = 64 * 1024 * 1024

    def read(location: Path | str, hashes: dict[str, str] | None = None) -> dict:
        nonlocal remaining
        data = bytearray()
        with _open(client, location, cancel) as chunks:
            for chunk in chunks:
                _check_cancel(cancel)
                remaining -= len(chunk)
                if remaining < 0 or len(data) + len(chunk) > MAX_MANIFEST_BYTES:
                    raise ValueError("The packwiz metadata exceeds the size limit.")
                data.extend(chunk)
        if hashes and any(hashlib.new(key, data).hexdigest() != digest for key, digest in hashes.items()):
            raise ValueError("A packwiz metadata file failed checksum verification.")
        try:
            return tomllib.loads(data.decode("utf-8-sig"))
        except (ValueError, RecursionError) as error:
            raise ValueError("Invalid packwiz TOML. Choose the raw pack.toml file.") from error

    progress("Reading packwiz manifest…")
    pack = read(source)
    if not re.fullmatch(r"packwiz:1[.][01][.][0-9]+", str(pack.get("pack-format", ""))):
        raise ValueError("Choose a packwiz 1.0 or 1.1 pack.toml manifest.")
    name = _text(pack.get("name"), "pack name")
    version = _text(pack.get("version") or None, "pack version", default="Imported")
    versions = _table(pack.get("versions"))
    minecraft = _version(versions.get("minecraft"), "Minecraft version")
    loaders = {"fabric": "Fabric", "quilt": "Quilt", "forge": "Forge", "neoforge": "NeoForge"}
    keys = versions.keys() - {"minecraft"}
    if len(keys) > 1 or not keys.issubset(loaders):
        raise ValueError("The pack requires an unsupported loader combination.")
    key = next(iter(keys), "")
    loader = loaders.get(key, "Vanilla")
    loader_version = _version(versions[key], "loader version") if key else ""
    index_info = _table(pack.get("index"))
    index_path = _resolve(source, index_info.get("file", "index.toml"))
    if isinstance(index_path, Path):
        index_path = index_path.resolve()
    index = read(index_path, _checksum(index_info))
    entries = index.get("files", [])
    if not isinstance(entries, list) or len(entries) > MAX_PACK_FILES:
        raise ValueError("Invalid packwiz file list.")

    files: list[PackFile] = []
    defaults: list[str] = []
    pins: list[dict] = []
    pinned_paths: list[tuple[str, dict]] = []
    for number, entry in enumerate(entries, 1):
        _check_cancel(cancel)
        path = safe_pack_path(_table(entry).get("file"))
        hashes = _checksum(entry, index.get("hash-format", "sha256"))
        if not entry.get("metafile", False):
            target = safe_pack_path(entry.get("alias") or path)
            files.append(PackFile(target, None, hashes, (), provider="packwiz", packwiz_path=path))
            continue
        progress(f"Reading packwiz metadata ({number}/{len(entries)})…")
        mod = read(_resolve(index_path, path), hashes)
        if mod.get("side") == "server":
            continue
        if mod.get("side", "both") not in ("client", "both", ""):
            raise ValueError("Unsupported packwiz file side.")
        filename = safe_pack_path(mod.get("filename"))
        if "/" in filename:
            raise ValueError("Packwiz mod filenames must be single filenames.")
        target = safe_pack_path(str(PurePosixPath(path).with_name(filename)))
        option = _table(mod.get("option", {}))
        required = not option.get("optional", False)
        if not required and option.get("default", False):
            defaults.append(target)
        download = _table(mod.get("download"))
        mode = download.get("mode", "url")
        if mode == "metadata:curseforge":
            cf = _table(_table(mod.get("update")).get("curseforge"))
            pins.append({"projectID": cf.get("project-id"), "fileID": cf.get("file-id"), "required": required})
            pinned_paths.append((target, download))
        elif mode in ("url", ""):
            url = download.get("url")
            if not isinstance(url, str) or not isinstance(source, str) or _host(url) != _host(source):
                url = validate_pack_url(url)
            files.append(PackFile(target, None, _checksum(download), (url,), required, "packwiz",
                                  label=_text(mod.get("name"), "mod name", default=filename)))
        else:
            raise ValueError("This packwiz download mode is unsupported.")

    for file, (target, download) in zip(_curseforge_files(pins, client, cancel), pinned_paths):
        hashes = dict(file.hashes)
        fingerprint = None
        if download.get("hash-format") == "murmur2":
            if not re.fullmatch(r"[0-9]{1,10}", str(download.get("hash"))):
                raise ValueError("Invalid packwiz CurseForge fingerprint.")
            fingerprint = int(download["hash"])
        else:
            for algorithm, value in _checksum(download).items():
                if hashes.setdefault(algorithm, value) != value:
                    raise ValueError("CurseForge and packwiz disagree about a file checksum.")
        files.append(replace(file, path=target, hashes=hashes, fingerprint=fingerprint))
    if len({file.path.casefold() for file in files}) != len(files):
        raise ValueError("The packwiz index contains conflicting destination paths.")
    _validate_destinations(tuple(files), ())
    manifest = {"name": name, "version": version, "pack-format": pack["pack-format"],
                "versions": versions, "index": {k: index_info[k] for k in ("file", "hash-format", "hash") if k in index_info}}
    return PackPlan(None, "", "packwiz", name, version, minecraft, loader, loader_version,
                    tuple(files), (), manifest, packwiz_index=index_path, default_paths=tuple(defaults))
