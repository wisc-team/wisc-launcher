import asyncio
import contextlib
import ctypes
import hashlib
import heapq
import importlib
import json
import lzma
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path

import requests
import minecraft_launcher_lib
from minecraft_launcher_lib import _helper as _mcl_helper
from wisc.services import auth as ely_auth
from wisc.services import java as java_runtimes
from wisc.services import wisc_auth
from wisc.services.profiles import has_pending_pack
from wisc.core import net as core_net
from wisc.core.storage import (
	load_pending_installations,
	save_pending_installations,
	get_active_account,
	update_account_session,
	get_data_dir,
	load_latest_release_id,
)
from wisc.services.skins import (
	get_account_presence_avatar_bytes,
	prepare_skin_launch,
	render_head_avatar_bytes,
	sync_playerdata_uuids,
)


minecraft_directory = minecraft_launcher_lib.utils.get_minecraft_directory()


class DownloadCancelled(Exception):
	pass


_DOWNLOAD_LOCK = threading.Lock()
_ACTIVE_CANCEL_EVENTS: list[threading.Event] = []
_ACTIVE_RESPONSES: set[requests.Response] = set()
_ORIGINAL_DOWNLOAD_FILE = None
_ORIGINAL_GET_REQUESTS_RESPONSE_CACHE = None
_DOWNLOAD_PATCHED = False
_DOWNLOAD_ATTEMPTS = 3
_DOWNLOAD_BACKOFF = 1.0
_DOWNLOAD_RETRY_AFTER_CAP = 30.0
_DOWNLOAD_TIMEOUT = (10, 30)
_PATCHED_MCL_MODULES = (
	"minecraft_launcher_lib._helper",
	"minecraft_launcher_lib.install",
	"minecraft_launcher_lib.runtime",
	"minecraft_launcher_lib.mrpack",
	"minecraft_launcher_lib.fabric",
	"minecraft_launcher_lib.forge",
	"minecraft_launcher_lib.quilt",
	"minecraft_launcher_lib.mod_loader._fabric",
	"minecraft_launcher_lib.mod_loader._fabric_quilt_base",
	"minecraft_launcher_lib.mod_loader._forge",
	"minecraft_launcher_lib.mod_loader._neoforge",
	"minecraft_launcher_lib.mod_loader._quilt",
)


def _any_download_cancelled() -> bool:
	with _DOWNLOAD_LOCK:
		return any(event.is_set() for event in _ACTIVE_CANCEL_EVENTS)


def _wait_download_retry(attempt: int, retry_after: str | None = None) -> None:
	if attempt >= _DOWNLOAD_ATTEMPTS - 1:
		return
	delay = _DOWNLOAD_BACKOFF * (2 ** attempt)
	if retry_after:
		try:
			delay = max(delay, min(float(retry_after), _DOWNLOAD_RETRY_AFTER_CAP))
		except (TypeError, ValueError):
			pass
	deadline = time.monotonic() + delay
	while time.monotonic() < deadline:
		if _any_download_cancelled():
			raise DownloadCancelled("Download cancelled.")
		time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))


def abort_cancellable_downloads() -> None:
	"""Close active download responses so blocked transfers unwind immediately."""
	with _DOWNLOAD_LOCK:
		responses = tuple(_ACTIVE_RESPONSES)
	for response in responses:
		try:
			response.close()
		except Exception:
			pass


def _resilient_get_requests_response_cache(url: str) -> requests.Response:
	cache = getattr(_mcl_helper, "_requests_response_cache", None)
	if isinstance(cache, dict) and url in cache:
		entry = cache[url]
		cached_at = entry.get("datetime") if isinstance(entry, dict) else None
		if cached_at is not None:
			import datetime

			if (datetime.datetime.now() - cached_at).total_seconds() / 3600.0 < 1.0:
				return entry["response"]

	headers = {"user-agent": _mcl_helper.get_user_agent()}
	last_error: Exception | None = None
	for attempt in range(_DOWNLOAD_ATTEMPTS):
		if _any_download_cancelled():
			raise DownloadCancelled("Download cancelled.")
		try:
			response = requests.get(url, headers=headers, timeout=_DOWNLOAD_TIMEOUT)
		except requests.RequestException as error:
			last_error = error
			_wait_download_retry(attempt)
			continue
		status_code = response.status_code
		if status_code == 200:
			if isinstance(cache, dict):
				import datetime

				cache[url] = {"response": response, "datetime": datetime.datetime.now()}
			return response
		if status_code == 429 or 500 <= status_code < 600:
			retry_after = (getattr(response, "headers", None) or {}).get("Retry-After")
			last_error = requests.HTTPError(f"HTTP {status_code} for {url}", response=response)
			response.close()
			_wait_download_retry(attempt, retry_after)
			continue
		response.raise_for_status()
		return response

	if last_error is not None:
		raise last_error
	raise requests.RequestException(f"Failed to fetch {url}")


def _cancellable_download_file(
	url: str,
	path: str,
	callback=None,
	sha1: str | None = None,
	lzma_compressed: bool | None = False,
	session: requests.sessions.Session | None = None,
	minecraft_directory: str | os.PathLike | None = None,
	overwrite: bool | None = False,
) -> bool:
	if _any_download_cancelled():
		raise DownloadCancelled("Download cancelled.")

	if minecraft_directory is not None:
		_mcl_helper.check_path_inside_minecraft_directory(minecraft_directory, path)

	if os.path.isfile(path) and not overwrite:
		if sha1 is None:
			return False
		if _mcl_helper.get_sha1_hash(path) == sha1:
			return False

	parent_dir = os.path.dirname(path)
	if parent_dir:
		os.makedirs(parent_dir, exist_ok=True)

	if callback:
		callback.get("setStatus", lambda *_: None)("Download " + os.path.basename(path))

	if _any_download_cancelled():
		raise DownloadCancelled("Download cancelled.")

	base_headers = {"user-agent": _mcl_helper.get_user_agent()}
	use_pooled = session is None and requests.get is core_net._ORIGINAL_REQUESTS_GET
	client = core_net.get_session() if use_pooled else (requests if session is None else session)
	part_path = f"{path}.part"
	clean_name = os.path.basename(path)
	last_error: Exception | None = None

	while not core_net.DOWNLOAD_GATE.acquire(timeout=0.1):
		if _any_download_cancelled():
			raise DownloadCancelled("Download cancelled.")
	try:
		return _run_cancellable_download_attempts(
			url, path, part_path, clean_name, base_headers, client,
			sha1=sha1, overwrite=overwrite, lzma_compressed=lzma_compressed,
		)
	finally:
		core_net.DOWNLOAD_GATE.release()


def _run_cancellable_download_attempts(
	url: str,
	path: str,
	part_path: str,
	clean_name: str,
	base_headers: dict[str, str],
	client,
	*,
	sha1: str | None,
	overwrite: bool,
	lzma_compressed: bool,
) -> bool:
	last_error: Exception | None = None

	for attempt in range(_DOWNLOAD_ATTEMPTS):
		if _any_download_cancelled():
			raise DownloadCancelled("Download cancelled.")

		offset = 0
		if not lzma_compressed and not overwrite and os.path.isfile(part_path):
			try:
				offset = os.path.getsize(part_path)
			except OSError:
				offset = 0

		req_headers = dict(base_headers)
		if offset > 0:
			req_headers["Range"] = f"bytes={offset}-"

		try:
			response = client.get(url, stream=True, headers=req_headers, timeout=_DOWNLOAD_TIMEOUT)
		except requests.RequestException as error:
			if _any_download_cancelled():
				raise DownloadCancelled("Download cancelled.") from error
			last_error = error
			_wait_download_retry(attempt)
			continue

		with _DOWNLOAD_LOCK:
			_ACTIVE_RESPONSES.add(response)
		try:
			status_code = response.status_code
			resp_headers = getattr(response, "headers", None) or {}
			if status_code == 429 or 500 <= status_code < 600:
				last_error = requests.HTTPError(
					f"HTTP {status_code} while downloading {clean_name}",
					response=response,
				)
				_wait_download_retry(attempt, resp_headers.get("Retry-After"))
				continue
			if status_code == 416 and offset > 0:
				try:
					if os.path.isfile(part_path):
						os.remove(part_path)
				except OSError:
					pass
				last_error = requests.HTTPError(
					f"HTTP 416 while resuming {clean_name}",
					response=response,
				)
				_wait_download_retry(attempt)
				continue
			if status_code not in (200, 206):
				raise requests.HTTPError(
					f"HTTP {status_code} while downloading {clean_name}",
					response=response,
				)

			if status_code == 206:
				match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+|\*)", resp_headers.get("Content-Range", ""))
				if not match or int(match[1]) != offset:
					try:
						if os.path.isfile(part_path):
							os.remove(part_path)
					except OSError:
						pass
					last_error = ValueError(f"Invalid download range for {clean_name}")
					_wait_download_retry(attempt)
					continue

			decompressor = lzma.LZMADecompressor() if lzma_compressed else None
			mode = "ab" if status_code == 206 else "wb"
			try:
				with open(part_path, mode) as handle:
					response.raw.decode_content = True
					while True:
						if _any_download_cancelled():
							raise DownloadCancelled("Download cancelled.")
						try:
							chunk = response.raw.read(65536)
						except (OSError, ValueError, AttributeError, requests.RequestException) as error:
							if _any_download_cancelled():
								raise DownloadCancelled("Download cancelled.") from error
							raise
						if _any_download_cancelled():
							raise DownloadCancelled("Download cancelled.")
						if not chunk:
							break
						if decompressor is not None:
							data = decompressor.decompress(chunk)
							if data:
								handle.write(data)
						else:
							handle.write(chunk)
				if decompressor is not None and not decompressor.eof:
					raise lzma.LZMAError(f"Truncated LZMA stream while downloading {clean_name}")
			except DownloadCancelled:
				for cleanup in (part_path, path):
					try:
						if os.path.isfile(cleanup):
							os.remove(cleanup)
					except OSError:
						pass
				raise
			except (OSError, ValueError, lzma.LZMAError, requests.RequestException) as error:
				if _any_download_cancelled():
					for cleanup in (part_path, path):
						try:
							if os.path.isfile(cleanup):
								os.remove(cleanup)
						except OSError:
							pass
					raise DownloadCancelled("Download cancelled.") from error
				if lzma_compressed:
					try:
						if os.path.isfile(part_path):
							os.remove(part_path)
					except OSError:
						pass
				last_error = error
				_wait_download_retry(attempt)
				continue
		finally:
			with _DOWNLOAD_LOCK:
				_ACTIVE_RESPONSES.discard(response)
			try:
				response.close()
			except Exception:
				pass

		if sha1 is not None:
			checksum = _mcl_helper.get_sha1_hash(part_path)
			if checksum != sha1:
				try:
					os.remove(part_path)
				except OSError:
					pass
				last_error = _mcl_helper.InvalidChecksum(url, path, sha1, checksum)
				_wait_download_retry(attempt)
				continue

		os.replace(part_path, path)
		return True

	try:
		if os.path.isfile(part_path):
			os.remove(part_path)
	except OSError:
		pass
	if last_error is not None:
		raise last_error
	raise requests.RequestException(f"Failed to download {clean_name}")


def _ensure_cancellable_download_patch() -> None:
	global _ORIGINAL_DOWNLOAD_FILE, _ORIGINAL_GET_REQUESTS_RESPONSE_CACHE, _DOWNLOAD_PATCHED
	with _DOWNLOAD_LOCK:
		if _DOWNLOAD_PATCHED:
			return
		_ORIGINAL_DOWNLOAD_FILE = _mcl_helper.download_file
		_ORIGINAL_GET_REQUESTS_RESPONSE_CACHE = getattr(_mcl_helper, "get_requests_response_cache", None)
		for module_name in _PATCHED_MCL_MODULES:
			try:
				module = importlib.import_module(module_name)
			except ImportError:
				continue
			if hasattr(module, "download_file"):
				setattr(module, "download_file", _cancellable_download_file)
			if hasattr(module, "get_requests_response_cache"):
				setattr(module, "get_requests_response_cache", _resilient_get_requests_response_cache)
		_DOWNLOAD_PATCHED = True


@contextlib.contextmanager
def cancellable_downloads(cancel_event: threading.Event | None):
	"""Track a cancellation event so in-flight minecraft_launcher_lib downloads abort promptly."""
	_ensure_cancellable_download_patch()
	if cancel_event is None:
		yield
		return
	with _DOWNLOAD_LOCK:
		_ACTIVE_CANCEL_EVENTS.append(cancel_event)
	try:
		yield
	finally:
		with _DOWNLOAD_LOCK:
			try:
				_ACTIVE_CANCEL_EVENTS.remove(cancel_event)
			except ValueError:
				pass


def get_system_memory_mb() -> int:
	try:
		if os.name == "nt":
			class MemoryStatus(ctypes.Structure):
				_fields_ = [
					("dwLength", ctypes.c_ulong),
					("dwMemoryLoad", ctypes.c_ulong),
					("ullTotalPhys", ctypes.c_ulonglong),
					("ullAvailPhys", ctypes.c_ulonglong),
					("ullTotalPageFile", ctypes.c_ulonglong),
					("ullAvailPageFile", ctypes.c_ulonglong),
					("ullTotalVirtual", ctypes.c_ulonglong),
					("ullAvailVirtual", ctypes.c_ulonglong),
					("ullAvailExtendedVirtual", ctypes.c_ulonglong),
				]

			status = MemoryStatus()
			status.dwLength = ctypes.sizeof(status)
			if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
				return max(256, status.ullTotalPhys // (1024 * 1024))
		page_size = os.sysconf("SC_PAGE_SIZE")
		page_count = os.sysconf("SC_PHYS_PAGES")
		return max(256, page_size * page_count // (1024 * 1024))
	except (AttributeError, OSError, TypeError, ValueError):
		return 8192


def generate_offline_uuid(player_name: str) -> str:
	digest = bytearray(hashlib.md5(f"OfflinePlayer:{player_name}".encode("utf-8")).digest())
	return str(uuid.UUID(bytes=bytes(digest), version=3))


def get_local_version_catalog() -> tuple[list[dict], str | None]:
	try:
		versions = minecraft_launcher_lib.utils.get_installed_versions(
			minecraft_directory
		)
	except (OSError, ValueError):
		return [], None

	releases = [version for version in versions if version.get("type") == "release"]
	vanilla_releases = [
		version
		for version in releases
		if not any(
			mod in version.get("id", "").lower()
			for mod in ("fabric", "forge", "quilt", "neoforge", "optifine")
		)
	]
	candidate_releases = vanilla_releases if vanilla_releases else releases
	latest = max(
		candidate_releases, key=lambda version: version["releaseTime"], default=None
	)
	return versions, latest["id"] if latest else None


def get_version_catalog() -> tuple[list[dict], str | None, bool]:
	try:
		versions = minecraft_launcher_lib.utils.get_version_list()
		latest_release = minecraft_launcher_lib.utils.get_latest_version()["release"]
		return versions, latest_release, True
	except Exception:
		versions, latest_release = get_local_version_catalog()
		return versions, latest_release, False


def get_latest_release_version() -> tuple[str | None, bool]:
	"""Resolve Mojang's latest release, retaining a usable offline fallback."""
	try:
		with requests.get(
			"https://launchermeta.mojang.com/mc/game/version_manifest_v2.json",
			timeout=5,
		) as response:
			response.raise_for_status()
			latest = response.json()["latest"]["release"]
			if isinstance(latest, str) and latest.strip():
				return latest.strip(), True
	except (requests.RequestException, ValueError, KeyError, TypeError):
		pass

	cached = load_latest_release_id()
	if cached:
		return cached, False

	versions, _ = get_local_version_catalog()
	vanilla_ids = {
		version["version_id"] for version in get_installed_versions()
		if version["loader"] == "Vanilla"
	}
	latest_local = max(
		(version for version in versions
		 if version.get("type") == "release" and version["id"] in vanilla_ids),
		key=lambda version: version["releaseTime"], default=None,
	)
	return (latest_local["id"] if latest_local else None), False


_installed_versions_cache: list[dict[str, str]] | None = None


def invalidate_installed_versions_cache():
	global _installed_versions_cache
	_installed_versions_cache = None


_log_listener = None
_log_listener_lock = threading.Lock()


def set_log_listener(listener) -> None:
	"""Register a callback invoked with each formatted launcher log line."""
	global _log_listener
	with _log_listener_lock:
		_log_listener = listener


def append_launcher_log(message: str, *, minecraft_dir: str | Path | None = None) -> None:
	"""Append a timestamped diagnostic line to logs/wisc.log and notify any live log listener."""
	text = str(message).rstrip("\r\n")
	if not text:
		return
	timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
	formatted_lines = [f"[{timestamp}] [Wisc] {line}" for line in text.splitlines()]
	try:
		root = Path(minecraft_dir or minecraft_directory)
		log_path = root / "logs" / "wisc.log"
		log_path.parent.mkdir(parents=True, exist_ok=True)
		with log_path.open("a", encoding="utf-8", errors="replace") as log_file:
			for formatted in formatted_lines:
				log_file.write(formatted + "\n")
	except OSError:
		pass
	with _log_listener_lock:
		listener = _log_listener
	if listener is not None:
		for formatted in formatted_lines:
			try:
				listener(formatted)
			except Exception:
				pass


def get_installed_versions(force_refresh: bool = False) -> list[dict[str, str]]:
	global _installed_versions_cache
	if not force_refresh and _installed_versions_cache is not None:
		return list(_installed_versions_cache)

	try:
		versions = minecraft_launcher_lib.utils.get_installed_versions(
			minecraft_directory
		)
	except (OSError, ValueError):
		return []

	version_root = Path(minecraft_directory) / "versions"
	pending_versions = load_pending_installations()
	records = []
	for version in versions:
		version_id = version["id"]
		if version_id in pending_versions:
			continue
		metadata_path = version_root / version_id / f"{version_id}.json"
		try:
			metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
		except (OSError, UnicodeError, json.JSONDecodeError):
			metadata = {}

		minecraft_version = metadata.get("inheritsFrom") or metadata.get("_minecraftVersion") or version_id
		main_class = metadata.get("mainClass", "").lower()
		lowered_id = version_id.lower()
		loader = "Vanilla"
		loader_version = ""
		if "fabric" in main_class or lowered_id.startswith("fabric-loader-"):
			loader = "Fabric"
			loader_version = _loader_version_from_id(
				version_id, "fabric-loader-", minecraft_version
			)
		elif "quilt" in main_class or lowered_id.startswith("quilt-loader-"):
			loader = "Quilt"
			loader_version = _loader_version_from_id(
				version_id, "quilt-loader-", minecraft_version
			)
		elif "neoforge" in main_class or lowered_id.startswith("neoforge-"):
			loader = "NeoForge"
			loader_version = _loader_version_from_id(
				version_id, "neoforge-", minecraft_version
			)
		elif "forge" in main_class or "-forge-" in lowered_id:
			loader = "Forge"
			loader_version = version_id.rsplit("-forge-", 1)[-1]
		elif "optifine" in main_class or "optifine" in lowered_id:
			loader = "OptiFine"
			loader_version = version_id.split("-OptiFine_", 1)[-1] if "-OptiFine_" in version_id else (version_id.split("-optifine_", 1)[-1] if "-optifine_" in version_id else "OptiFine")

		records.append(
			{
				"version_id": version_id,
				"minecraft_version": minecraft_version,
				"loader": loader,
				"loader_version": loader_version,
			}
		)
	sorted_records = sorted(records, key=lambda item: item["version_id"].casefold())
	_installed_versions_cache = list(sorted_records)
	return sorted_records


def verify_installed_version(version_id: str) -> bool:
	if not version_id or Path(version_id).name != version_id:
		return False
	version_root = Path(minecraft_directory) / "versions"
	metadata_path = version_root / version_id / f"{version_id}.json"
	jar_path = version_root / version_id / f"{version_id}.jar"
	try:
		metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
		if not isinstance(metadata, dict) or metadata.get("id") != version_id:
			return False
		parent_version = metadata.get("inheritsFrom")
		if parent_version and not verify_installed_version(parent_version):
			return False
		downloads = metadata.get("downloads")
		client_download = downloads.get("client") if isinstance(downloads, dict) else None
		if jar_path.is_file():
			client_sha1 = (
				client_download.get("sha1")
				if isinstance(client_download, dict)
				else None
			)
			if isinstance(client_sha1, str) and client_sha1:
				digest = hashlib.sha1()
				with jar_path.open("rb") as jar_file:
					for chunk in iter(lambda: jar_file.read(1024 * 1024), b""):
						digest.update(chunk)
				return digest.hexdigest() == client_sha1.lower()
			return True
		return bool(parent_version)
	except (OSError, UnicodeError, TypeError, ValueError):
		return False


def _external_client_metadata(version_id: str, minecraft_dir: str | Path) -> dict | None:
	root = Path(minecraft_dir)
	metadata_path = root / "versions" / version_id / f"{version_id}.json"
	try:
		metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
		if not isinstance(metadata, dict):
			return None
		if metadata.get("inheritsFrom"):
			return minecraft_launcher_lib.command.inherit_json(metadata, root)
		return metadata
	except (OSError, UnicodeError, TypeError, ValueError, KeyError):
		return None


def _client_library_records(metadata: dict) -> list[dict]:
	"""Return libraries enabled for this platform in client version metadata."""
	libraries = metadata.get("libraries", [])
	if not isinstance(libraries, list):
		return []
	return [
		library for library in libraries
		if isinstance(library, dict)
		and ("rules" not in library or minecraft_launcher_lib.command.parse_rule_list(library["rules"], {}))
	]


def _missing_external_client_libraries(version_id: str, minecraft_dir: str | Path) -> list[Path]:
	"""Find absent libraries declared by an imported third-party client version."""
	root = Path(minecraft_dir)
	metadata = _external_client_metadata(version_id, root)
	if not metadata or not (metadata.get("inheritsFrom") or metadata.get("_minecraftVersion")):
		return []
	missing = []
	for library in _client_library_records(metadata):
		artifact = library.get("downloads", {}).get("artifact", {})
		artifact_path = artifact.get("path") if isinstance(artifact, dict) else None
		try:
			path = root / "libraries" / artifact_path if artifact_path else Path(
				minecraft_launcher_lib.command.get_library_path(library["name"], root)
			)
		except (KeyError, TypeError, ValueError):
			continue
		if not path.is_file():
			missing.append(path)
	return missing


def _correct_external_client_classpath(command: list[str], version_id: str, minecraft_dir: str | Path) -> None:
	"""Use declared artifact paths when third-party Maven coordinates are nonstandard."""
	metadata = _external_client_metadata(version_id, minecraft_dir)
	if not metadata or not (metadata.get("inheritsFrom") or metadata.get("_minecraftVersion")):
		return
	root = Path(minecraft_dir)
	path_rewrites: dict[str, str] = {}
	for library in _client_library_records(metadata):
		artifact = library.get("downloads", {}).get("artifact", {})
		artifact_path = artifact.get("path") if isinstance(artifact, dict) else None
		if not artifact_path:
			continue
		try:
			derived_path = minecraft_launcher_lib.command.get_library_path(library["name"], root)
		except (KeyError, TypeError, ValueError):
			continue
		declared_path = str(root / "libraries" / artifact_path)
		path_rewrites[os.path.normcase(os.path.normpath(derived_path))] = declared_path
	for index, arg in enumerate(command[:-1]):
		if arg.casefold() not in {"-cp", "-classpath", "--class-path"}:
			continue
		entries = command[index + 1].split(os.pathsep)
		command[index + 1] = os.pathsep.join(
			path_rewrites.get(os.path.normcase(os.path.normpath(entry)), entry)
			for entry in entries
		)
		return


def _loader_version_from_id(
	version_id: str, prefix: str, minecraft_version: str
) -> str:
	remainder = version_id[len(prefix) :]
	suffix = f"-{minecraft_version}"
	return remainder[: -len(suffix)] if remainder.endswith(suffix) else remainder


def save_base64_profile_icon(profile_id: str, base64_str: str) -> str | None:
	"""Decodes a base64 or data:image/... URI icon and saves it as a profile icon file."""
	if not base64_str or not isinstance(base64_str, str):
		return None
	raw_b64 = base64_str.strip()
	ext = "png"
	if raw_b64.startswith("data:image/") and ";base64," in raw_b64:
		header, raw_b64 = raw_b64.split(";base64,", 1)
		sub_ext = header.replace("data:image/", "").split("+")[0].strip().lower()
		if sub_ext in ("png", "jpg", "jpeg", "webp", "ico"):
			ext = sub_ext
	try:
		padded = raw_b64 + "=" * (-len(raw_b64) % 4)
		import base64 as b64_module
		image_bytes = b64_module.b64decode(padded)
		if not image_bytes or len(image_bytes) < 8:
			return None
		safe_id = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(profile_id))
		icons_dir = get_data_dir() / "icons"
		icons_dir.mkdir(parents=True, exist_ok=True)
		target_file = icons_dir / f"icon_{safe_id}.{ext}"
		target_file.write_bytes(image_bytes)
		return str(target_file)
	except Exception:
		return None


def delete_external_profile(external_id: str) -> bool:
	"""Removes a profile from launcher_profiles.json matching external_id."""
	if not external_id:
		return False
	profiles_path = Path(minecraft_directory) / "launcher_profiles.json"
	if not profiles_path.is_file():
		return False
	try:
		document = json.loads(profiles_path.read_text(encoding="utf-8"))
		if not isinstance(document, dict):
			return False
		profiles = document.get("profiles")
		if not isinstance(profiles, dict):
			return False
		matched_key = None
		if external_id in profiles:
			matched_key = external_id
		else:
			for k, p in profiles.items():
				if isinstance(p, dict) and p.get("id") == external_id:
					matched_key = k
					break
		if not matched_key:
			return False
		del profiles[matched_key]
		if document.get("selectedProfile") == matched_key:
			document["selectedProfile"] = next(iter(profiles.keys()), "")
		temp_file = profiles_path.with_suffix(".tmp")
		temp_file.write_text(json.dumps(document, indent=2), encoding="utf-8")
		temp_file.replace(profiles_path)
		return True
	except Exception:
		return False


def get_external_installations() -> list[dict[str, object]]:
	profiles_path = Path(minecraft_directory) / "launcher_profiles.json"
	try:
		document = json.loads(profiles_path.read_text(encoding="utf-8"))
	except (OSError, UnicodeError, json.JSONDecodeError):
		return []

	profiles = document.get("profiles", {}) if isinstance(document, dict) else {}
	if not isinstance(profiles, dict):
		return []

	external = []
	for profile_id, profile in profiles.items():
		if not isinstance(profile, dict):
			continue

		ptype = str(profile.get("type", "")).strip().lower()
		last_ver = str(profile.get("lastVersionId") or "").strip()
		pname = str(profile.get("name") or "").strip()

		if not last_ver:
			continue
		if ptype in ("latest-release", "latest-snapshot") and not pname:
			continue

		game_dir = profile.get("gameDir")
		is_instance = False
		instance_name = ""
		resolved_game_dir = ""
		if isinstance(game_dir, str) and game_dir.strip():
			try:
				p_game_dir = Path(game_dir).resolve()
				p_mc_dir = Path(minecraft_directory).resolve()
				if p_game_dir != p_mc_dir:
					is_instance = True
					resolved_game_dir = str(p_game_dir)
					instance_name = p_game_dir.name
			except Exception:
				pass

		external.append(
			{
				"id": str(profile_id),
				"name": str(
					pname
					or last_ver
					or "External installation"
				),
				"version_id": last_ver,
				"is_instance": is_instance,
				"instance_name": instance_name,
				"game_directory": resolved_game_dir,
				"icon": str(profile.get("icon") or ""),
				"java_args": str(profile.get("javaArgs") or ""),
			}
		)
	return external


def import_external_installations(
	installations: list[dict[str, object]],
	handled_profile_ids: set[str],
	installed_versions: list[dict[str, str]],
	external_profiles: list[dict[str, object]],
	version_catalog: list[dict],
) -> tuple[list[dict[str, object]], set[str], bool]:
	"""Import new profiles without changing settings of existing installations."""
	installed_by_id = {
		version["version_id"]: version for version in installed_versions
	}
	version_types = {version["id"]: version.get("type") for version in version_catalog}
	imported_installations = list(installations)
	handled_ids = set(handled_profile_ids)
	changed = False

	for external_profile in external_profiles:
		external_id = str(external_profile["id"])
		version_id = str(external_profile["version_id"])
		version_info = installed_by_id.get(version_id)
		if version_info is None:
			ver_path = Path(minecraft_directory) / "versions" / version_id / f"{version_id}.json"
			if ver_path.is_file():
				try:
					vmeta = json.loads(ver_path.read_text(encoding="utf-8"))
					mc_ver = vmeta.get("inheritsFrom") or vmeta.get("_minecraftVersion") or version_id
					main_cls = vmeta.get("mainClass", "").lower()
					lowered = version_id.lower()
					ldr = "Vanilla"
					ldr_ver = ""
					if "fabric" in main_cls or lowered.startswith("fabric-loader-"):
						ldr = "Fabric"
						ldr_ver = _loader_version_from_id(version_id, "fabric-loader-", mc_ver)
					elif "quilt" in main_cls or lowered.startswith("quilt-loader-"):
						ldr = "Quilt"
						ldr_ver = _loader_version_from_id(version_id, "quilt-loader-", mc_ver)
					elif "neoforge" in main_cls or lowered.startswith("neoforge-"):
						ldr = "NeoForge"
						ldr_ver = _loader_version_from_id(version_id, "neoforge-", mc_ver)
					elif "forge" in main_cls or "-forge-" in lowered:
						ldr = "Forge"
						ldr_ver = version_id.rsplit("-forge-", 1)[-1]
					elif "optifine" in main_cls or "optifine" in lowered:
						ldr = "OptiFine"
						ldr_ver = version_id.split("-OptiFine_", 1)[-1] if "-OptiFine_" in version_id else (version_id.split("-optifine_", 1)[-1] if "-optifine_" in version_id else "OptiFine")
					version_info = {
						"version_id": version_id,
						"minecraft_version": mc_ver,
						"loader": ldr,
						"loader_version": ldr_ver,
					}
					installed_by_id[version_id] = version_info
				except Exception:
					pass
		if version_info is None:
			continue

		is_inst = bool(external_profile.get("is_instance", False))
		ext_game_dir = str(external_profile.get("game_directory", "") or "")
		ext_name = str(external_profile.get("name") or version_info["minecraft_version"])

		matched_inst = None
		for inst in imported_installations:
			if inst.get("external_profile_id") == external_id or inst.get("id") == f"minecraft-launcher:{external_id}":
				matched_inst = inst
				break
			if is_inst and inst.get("is_instance") and ext_game_dir:
				try:
					if get_profile_game_directory(inst) == Path(ext_game_dir).resolve():
						matched_inst = inst
						break
				except Exception:
					pass
			elif not is_inst and not inst.get("is_instance") and inst.get("version_id") == version_id:
				matched_inst = inst
				break

		# A shared game folder is not permission to replace a locally pinned loader.
		# Imported profiles can also have been customized since their first import.
		if matched_inst is not None:
			if external_id not in handled_ids:
				handled_ids.add(external_id)
				changed = True
			continue

		icon_data = str(external_profile.get("icon") or "").strip()
		custom_icon_path = None
		if icon_data.startswith("data:image/") or len(icon_data) > 100:
			# Decode the imported profile's base64 icon.
			custom_icon_path = save_base64_profile_icon(f"minecraft-launcher:{external_id}", icon_data)
			if not custom_icon_path:
				custom_icon_path = save_base64_profile_icon(external_id, icon_data)

		if external_id not in handled_ids:
			imported_installations.append(
				{
					"id": f"minecraft-launcher:{external_id}",
					"name": ext_name,
					"loader": version_info["loader"],
					"channel": (
						"Snapshot"
						if version_types.get(version_info["minecraft_version"]) == "snapshot"
						else "Release"
					),
					"minecraft_version": version_info["minecraft_version"],
					"loader_version": version_info["loader_version"],
					"version_id": version_id,
					"source": "minecraft_launcher",
					"external_profile_id": external_id,
					"is_instance": is_inst,
					"instance_name": str(external_profile.get("instance_name", "")),
					"game_directory": ext_game_dir,
					"icon": custom_icon_path or "",
				}
			)
			handled_ids.add(external_id)
			changed = True

	if changed:
		invalidate_installed_versions_cache()
		append_launcher_log(f"Finished installing and verifying version {version_id}")
	return imported_installations, handled_ids, changed


def _detect_instance_configuration(
	folder: Path,
	installed_by_id: dict[str, dict[str, str]],
) -> dict[str, str] | None:
	"""Discover only configurations supported by metadata or unambiguous evidence."""
	metadata = {}
	for name in ("instance.json", "profile.json", "minecraft_instance.json"):
		try:
			document = json.loads((folder / name).read_text(encoding="utf-8"))
			if isinstance(document, dict):
				for key in ("version_id", "minecraft_version", "loader", "loader_version"):
					value = document.get(key)
					if isinstance(value, str) and value.strip():
						metadata.setdefault(key, value.strip())
				if isinstance(document.get("mc_version"), str):
					metadata.setdefault("minecraft_version", document["mc_version"])
		except (OSError, UnicodeError, ValueError):
			pass

	if metadata.get("version_id"):
		installed = installed_by_id.get(metadata["version_id"])
		if installed:
			if any(metadata.get(key) and metadata[key].casefold() != str(installed.get(key, "")).casefold()
				   for key in ("minecraft_version", "loader", "loader_version")):
				return None
			return dict(installed)

	configuration = dict(metadata)
	logs_dir = folder / "logs"
	latest_log = logs_dir / "latest.log"
	log_files = [latest_log]
	if logs_dir.is_dir():
		log_files.extend(
			path for path in heapq.nlargest(3, logs_dir.glob("*.log"), key=lambda p: p.stat().st_mtime)
			if path != latest_log
		)
	for log_file in log_files:
		try:
			with log_file.open(encoding="utf-8", errors="replace") as stream:
				for _ in range(80):
					line = stream.readline()
					if not line:
						break
					match = re.search(r"Loading Minecraft\s+(\S+)\s+with\s+(\w+)\s+Loader\s+(\S+)", line, re.IGNORECASE)
					if match:
						evidence = dict(zip(("minecraft_version", "loader", "loader_version"), match.groups()))
						# Logs from another configuration must not supply part of a metadata pin.
						if all(not metadata.get(key) or metadata[key].casefold() == value.casefold()
							   for key, value in evidence.items()):
							for key, value in evidence.items():
								configuration.setdefault(key, value)
						break
		except OSError:
			pass

	if not configuration.get("loader"):
		for indicator, loader_name in ((".fabric", "Fabric"), (".quilt", "Quilt")):
			if (folder / indicator).exists():
				configuration["loader"] = loader_name
				break
		if not configuration.get("loader"):
			match = re.match(r"(fabric|quilt|neoforge|forge|vanilla)(?:[ _.-]|$)", folder.name, re.IGNORECASE)
			if match:
				configuration["loader"] = match.group(1)
			elif (folder / "mods").is_dir():
				return None

	# An exact installed ID in the folder name is useful; partial names are not pins.
	if not configuration.get("minecraft_version"):
		folder_version = folder.name.replace("_", ".")
		folded_folder_version = folder_version.casefold()
		candidates = [info for version_id, info in installed_by_id.items()
					  if version_id.casefold() == folded_folder_version]
		if len(candidates) == 1:
			for key in ("minecraft_version", "loader", "loader_version"):
				configuration.setdefault(key, candidates[0].get(key, ""))
		else:
			match = re.search(r"(?<![0-9.])([0-9]+\.[0-9]+(?:\.[0-9]+)?)(?![0-9.])", folder_version)
			if match:
				configuration["minecraft_version"] = match.group(1)

	mc_version = configuration.get("minecraft_version")
	loader = configuration.get("loader", "Vanilla")
	loader = {"fabric": "Fabric", "quilt": "Quilt", "forge": "Forge", "neoforge": "NeoForge", "vanilla": "Vanilla"}.get(loader.casefold(), loader)
	loader_version = configuration.get("loader_version", "")
	if not mc_version:
		return None
	if loader != "Vanilla" and not loader_version:
		return None
	result = {"minecraft_version": mc_version, "loader": loader, "loader_version": loader_version}
	try:
		version_id = get_profile_version_id(result)
	except (KeyError, ValueError):
		return None
	if not version_id or (metadata.get("version_id") and metadata["version_id"] != version_id):
		return None
	result["version_id"] = version_id
	return result


def discover_local_instances(
	mc_dir: str | Path,
	installations: list[dict[str, object]],
	installed_versions: list[dict[str, str]],
	version_catalog: list[dict],
) -> tuple[list[dict[str, object]], bool]:
	instances_root = Path(mc_dir) / "instances"
	if not instances_root.is_dir():
		return installations, False

	existing_game_dirs = set()
	for item in installations:
		gd = item.get("game_directory")
		if gd:
			try:
				existing_game_dirs.add(str(Path(str(gd)).resolve()))
			except Exception:
				existing_game_dirs.add(str(gd))
		iname = item.get("instance_name")
		if iname:
			try:
				existing_game_dirs.add(str((instances_root / str(iname)).resolve()))
			except Exception:
				pass

	existing_ids = {str(item["id"]) for item in installations}
	installed_by_id = {v["version_id"]: v for v in installed_versions}
	version_types = {v["id"]: v.get("type") for v in version_catalog}

	updated_installations = list(installations)
	changed = False

	for folder in sorted(instances_root.iterdir()):
		if not folder.is_dir():
			continue
		if has_pending_pack(folder):
			continue
		try:
			folder_resolved = str(folder.resolve())
		except Exception:
			folder_resolved = str(folder)

		if folder_resolved in existing_game_dirs:
			continue

		detected = _detect_instance_configuration(
			folder, installed_by_id
		)
		if not detected:
			continue

		profile_id = f"instance:{folder.name}"
		if profile_id in existing_ids:
			profile_id = f"instance:{uuid.uuid4().hex[:8]}"

		new_profile = {
			"id": profile_id,
			"name": folder.name.replace("_", " "),
			"loader": detected["loader"],
			"channel": (
				"Snapshot"
				if version_types.get(detected["minecraft_version"]) == "snapshot"
				else "Release"
			),
			"minecraft_version": detected["minecraft_version"],
			"loader_version": detected["loader_version"],
			"version_id": detected["version_id"],
			"is_instance": True,
			"instance_name": folder.name,
			"game_directory": folder_resolved,
			"source": "discovered_instance",
		}

		updated_installations.append(new_profile)
		existing_game_dirs.add(folder_resolved)
		existing_ids.add(profile_id)
		changed = True

	return updated_installations, changed


class InstallationProgressTracker:
	_VANILLA_RANGES = {
		"setup": (0.0, 0.05),
		"libraries": (0.05, 0.20),
		"assets": (0.20, 0.90),
		"java runtime": (0.90, 0.98),
		"verifying": (0.98, 0.99),
	}
	_MODDED_RANGES = (
		{
			"setup": (0.0, 0.02),
			"libraries": (0.02, 0.12),
			"assets": (0.12, 0.65),
			"java runtime": (0.65, 0.70),
		},
		{
			"mod installer": (0.70, 0.75),
			"libraries": (0.75, 0.82),
			"mod loader": (0.75, 0.82),
			"assets": (0.80, 0.85),
			"java runtime": (0.82, 0.85),
		},
		{
			"libraries": (0.85, 0.95),
			"assets": (0.92, 0.96),
			"mod loader": (0.90, 0.97),
			"verifying": (0.97, 0.99),
		},
	)

	def __init__(self, is_modded: bool = False):
		self._lock = threading.Lock()
		self.is_modded = bool(is_modded)
		self.pass_num = 0
		self.stage_name = "Setup"
		self.highest_ratio = 0.0
		self.current_stage_val = 0
		self.current_stage_max = 0
		self.start_time = None
		self.history = []
		self.ema_speed = None
		self.last_status = "Preparing..."
		self.last_eta = ""
		self.is_finished = False

	def on_status(self, raw_status: str):
		with self._lock:
			self.last_status = str(raw_status)
			lower = self.last_status.lower()
			if "complete" in lower:
				self.pass_num += 1
				return

			if "installer" in lower:
				self.stage_name = "Mod Installer"
			elif "librar" in lower:
				self.stage_name = "Libraries"
			elif "asset" in lower:
				self.stage_name = "Assets"
			elif "runtime" in lower or "java" in lower:
				self.stage_name = "Java Runtime"
			elif any(k in lower for k in ("forge", "fabric", "quilt", "neoforge", "mod")):
				self.stage_name = "Mod Loader"
			elif "verif" in lower:
				self.stage_name = "Verifying"

	def on_max(self, maximum: int):
		with self._lock:
			self.current_stage_max = max(1, int(maximum) + 1)
			self.current_stage_val = 0

	def on_progress(self, current: int):
		now = time.monotonic()
		with self._lock:
			if self.start_time is None:
				self.start_time = now

			self.current_stage_val = max(self.current_stage_val, int(current))
			self.current_stage_max = max(self.current_stage_max, self.current_stage_val)
			self.history.append((now, self.current_stage_val))
			self.history = [h for h in self.history if now - h[0] <= 2.5]

			ranges = self._VANILLA_RANGES
			if self.is_modded:
				pass_index = 0 if self.pass_num == 0 else 1 if self.pass_num == 1 else 2
				ranges = self._MODDED_RANGES[pass_index]

			s_key = self.stage_name.lower()
			r_low, r_high = ranges.get(s_key, (self.highest_ratio, min(0.98, self.highest_ratio + 0.08)))
			stage_pct = self.current_stage_val / max(self.current_stage_max, 1)
			calculated_ratio = r_low + (r_high - r_low) * stage_pct

			# Strictly monotonic: ratio NEVER drops or goes backward
			self.highest_ratio = min(0.99, max(self.highest_ratio, calculated_ratio))

			if len(self.history) >= 2:
				dt = now - self.history[0][0]
				df = self.current_stage_val - self.history[0][1]
				if dt >= 0.4 and df > 0:
					instant_speed = df / dt
					if self.ema_speed is None:
						self.ema_speed = instant_speed
					else:
						self.ema_speed = 0.25 * instant_speed + 0.75 * self.ema_speed

		return self.get_display_state()

	def get_display_state(self) -> tuple[float | None, str, str]:
		with self._lock:
			if self.is_finished:
				return 1.0, "Installation complete • 100%", ""
			download_label = f"Downloading {self.stage_name if self.stage_name != 'Setup' else 'Minecraft'}"
			if self.current_stage_max <= 0:
				status_text = f"{download_label}..." if self.last_status.startswith("Download ") else self.last_status
				return None, status_text, ""

			# Reading progress must not advance it; the client animates the fill.
			render_ratio = min(0.99, max(0.0, self.highest_ratio))

			eta_text = ""
			if self.ema_speed and self.ema_speed > 0.1:
				speed_str = (
					f"{self.ema_speed:.0f}"
					if self.ema_speed >= 10
					else f"{self.ema_speed:.1f}"
				)
				eta_text = f"({speed_str} files/s)"

			pct_text = f"{int(round(render_ratio * 100))}%"
			val_disp = min(self.current_stage_val, self.current_stage_max)
			max_disp = max(self.current_stage_max, val_disp)
			if max_disp > 1:
				status_text = (
					f"Downloading {self.stage_name} ({val_disp:,} / {max_disp:,}) • {pct_text}"
				)
			elif self.last_status.startswith("Download "):
				status_text = f"{download_label} • {pct_text}"
			else:
				status_text = f"{self.last_status} • {pct_text}"

			return render_ratio, status_text, eta_text

	def finish(self):
		with self._lock:
			self.is_finished = True
			self.highest_ratio = 1.0
			self.last_eta = ""


JVM_OPTIMIZATION_PRESETS: dict[str, tuple[str, ...]] = {
	"Auto (Max FPS)": (),
	"Default": (),
	"Aikar's Flags (G1GC)": (
		"-XX:+UseG1GC",
		"-XX:+ParallelRefProcEnabled",
		"-XX:MaxGCPauseMillis=200",
		"-XX:+UnlockExperimentalVMOptions",
		"-XX:+DisableExplicitGC",
		"-XX:+AlwaysPreTouch",
		"-XX:G1NewSizePercent=30",
		"-XX:G1MaxNewSizePercent=40",
		"-XX:G1HeapRegionSize=8M",
		"-XX:G1ReservePercent=20",
		"-XX:G1HeapWastePercent=5",
		"-XX:G1MixedGCCountTarget=4",
		"-XX:InitiatingHeapOccupancyPercent=15",
		"-XX:G1MixedGCLiveThresholdPercent=90",
		"-XX:G1RSetUpdatingPauseTimePercent=5",
		"-XX:SurvivorRatio=32",
		"-XX:+PerfDisableSharedMem",
		"-XX:MaxTenuringThreshold=1",
	),
	"ZGC (Low Latency)": (
		"-XX:+UseZGC",
		"-XX:+ZGenerational",
		"-XX:+AlwaysPreTouch",
	),
	"Shenandoah GC": (
		"-XX:+UseShenandoahGC",
		"-XX:+AlwaysPreTouch",
	),
}


def clamp_ram_mb(requested_mb: int, system_ram_mb: int | None = None) -> int:
	"""Clamp requested heap so Windows/OS keeps enough breathing room to avoid paging."""
	ram = max(256, int(requested_mb or 4096))
	total = int(system_ram_mb if system_ram_mb is not None else get_system_memory_mb())
	if total <= 0:
		return ram
	safe_ceiling = max(1024, total - 2048) if total >= 8192 else max(512, int(total * 0.75))
	return min(ram, safe_ceiling)


_JVM_VALUE_OPTIONS = frozenset({
	"-cp", "-classpath", "--class-path",
	"-p", "--module-path", "--upgrade-module-path",
	"--add-opens", "--add-exports", "--add-reads", "--patch-module",
	"--limit-modules", "--enable-native-access",
	"-javaagent", "-agentlib", "-agentpath",
})


def _split_jvm_args(raw: str) -> list[str]:
	text = str(raw or "").strip()
	if not text:
		return []
	try:
		return shlex.split(text)
	except Exception:
		return text.split()


def _filter_jvm_tokens(tokens: list[str]) -> tuple[list[str], list[str]]:
	"""Return (usable_flags, dropped_tokens) so bare tokens aren't read as the main class."""
	kept: list[str] = []
	dropped: list[str] = []
	expect_value = False
	for token in tokens:
		if expect_value:
			kept.append(token)
			expect_value = False
			continue
		if token.startswith("-") and len(token) >= 2:
			kept.append(token)
			expect_value = token in _JVM_VALUE_OPTIONS
		else:
			dropped.append(token)
	if expect_value and kept:
		dropped.append(kept.pop())
	return kept, dropped


def _is_gc_selector(flag: str) -> bool:
	return flag.startswith("-XX:+Use") and flag.endswith("GC")


def build_optimized_jvm_args(
	preset_name: str,
	ram_mb: int,
	*,
	system_ram_mb: int | None = None,
	java_capabilities: dict[str, object] | None = None,
	user_args: list[str] | None = None,
	cpu_count: int | None = None,
) -> list[str]:
	"""Build compatible, deduplicated JVM memory and GC flags for the target Java runtime."""
	caps = java_capabilities or {}
	major = caps.get("major")
	major_int = int(major) if isinstance(major, int) else None
	cores = int(cpu_count or os.cpu_count() or 4)
	extra = list(user_args or [])

	has_user_xms = any(arg.startswith("-Xms") for arg in extra)
	has_user_xmx = any(arg.startswith("-Xmx") for arg in extra)
	has_user_gc = any(_is_gc_selector(arg) for arg in extra)

	safe_xmx = clamp_ram_mb(ram_mb, system_ram_mb)
	args: list[str] = []

	if not has_user_xms:
		if preset_name == "Default":
			args.append("-Xms256M")
		else:
			args.append(f"-Xms{safe_xmx}M")
	if not has_user_xmx:
		args.append(f"-Xmx{safe_xmx}M")

	if has_user_gc or preset_name == "Default":
		return args

	def _g1_flags(pause_ms: int = 100) -> list[str]:
		region_size = "16M" if safe_xmx >= 8192 else "8M"
		flags = [
			"-XX:+UseG1GC",
			"-XX:+ParallelRefProcEnabled",
			f"-XX:MaxGCPauseMillis={pause_ms}",
			"-XX:+UnlockExperimentalVMOptions",
			"-XX:+DisableExplicitGC",
			"-XX:+AlwaysPreTouch",
			"-XX:+PerfDisableSharedMem",
		]
		if major_int is None or major_int >= 8:
			flags.append("-XX:+UseStringDeduplication")
		if major_int is None or major_int >= 17:
			flags.extend([
				"-XX:G1NewSizePercent=30",
				"-XX:G1MaxNewSizePercent=40",
				f"-XX:G1HeapRegionSize={region_size}",
				"-XX:G1ReservePercent=20",
				"-XX:G1HeapWastePercent=5",
				"-XX:G1MixedGCCountTarget=4",
				"-XX:InitiatingHeapOccupancyPercent=15",
				"-XX:G1MixedGCLiveThresholdPercent=90",
				"-XX:G1RSetUpdatingPauseTimePercent=5",
				"-XX:SurvivorRatio=32",
				"-XX:MaxTenuringThreshold=1",
			])
		return flags

	if preset_name == "Auto (Max FPS)":
		if major_int is not None and major_int >= 21 and caps.get("zgc") and safe_xmx >= 6144 and cores >= 4:
			args.extend(["-XX:+UseZGC"])
			if caps.get("z_generational"):
				args.append("-XX:+ZGenerational")
			args.extend([
				"-XX:+AlwaysPreTouch",
				"-XX:+DisableExplicitGC",
				"-XX:+PerfDisableSharedMem",
				"-XX:+UseStringDeduplication",
			])
			if caps.get("compact_headers"):
				args.extend(["-XX:+UnlockExperimentalVMOptions", "-XX:+UseCompactObjectHeaders"])
		else:
			args.extend(_g1_flags(pause_ms=100))
	elif preset_name == "ZGC (Low Latency)":
		if caps.get("zgc"):
			args.append("-XX:+UseZGC")
			if caps.get("z_generational"):
				args.append("-XX:+ZGenerational")
			args.extend(["-XX:+AlwaysPreTouch", "-XX:+DisableExplicitGC"])
		else:
			args.extend(_g1_flags(pause_ms=100))
	elif preset_name == "Shenandoah GC":
		if caps.get("shenandoah"):
			args.extend(["-XX:+UseShenandoahGC", "-XX:+AlwaysPreTouch", "-XX:+DisableExplicitGC"])
		else:
			args.extend(_g1_flags(pause_ms=100))
	elif preset_name == "Aikar's Flags (G1GC)":
		args.extend(_g1_flags(pause_ms=200))
	else:
		preset_flags = JVM_OPTIMIZATION_PRESETS.get(preset_name, ())
		args.extend(preset_flags)

	return args


def register_windows_gpu_preference(java_executable: str | os.PathLike | None) -> bool:
	"""Register javaw.exe for High Performance GPU in Windows DirectX preferences."""
	if os.name != "nt" or not java_executable:
		return False
	try:
		import winreg

		exe = Path(java_executable)
		if exe.name.lower() == "java.exe":
			javaw = exe.with_name("javaw.exe")
			if javaw.exists():
				exe = javaw
		key_path = r"Software\Microsoft\DirectX\UserGpuPreferences"
		with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
			winreg.SetValueEx(key, str(exe), 0, winreg.REG_SZ, "GpuPreference=2;")
		return True
	except OSError:
		return False


_STRIPPED_GAME_ENV_KEYS = (
	"LIBGL_ALWAYS_SOFTWARE",
	"GALLIUM_DRIVER",
	"LIBGL_DRM_DEVICE",
)


_STRIPPED_MACOS_FROZEN_ENV_KEYS = (
	"DYLD_LIBRARY_PATH",
	"DYLD_FALLBACK_LIBRARY_PATH",
	"DYLD_FRAMEWORK_PATH",
	"QT_PLUGIN_PATH",
)


def clean_game_environment(
	env: dict[str, str] | None = None,
	*,
	frozen: bool | None = None,
	platform: str | None = None,
) -> dict[str, str]:
	"""Isolate the spawned game process from frozen-launcher library paths and software-GL overrides."""
	out = dict(os.environ if env is None else env)
	for key in _STRIPPED_GAME_ENV_KEYS:
		out.pop(key, None)
	is_frozen = getattr(sys, "frozen", False) if frozen is None else frozen
	plat = sys.platform if platform is None else platform
	if is_frozen and plat.startswith("linux"):
		if "LD_LIBRARY_PATH_ORIG" in out:
			out["LD_LIBRARY_PATH"] = out["LD_LIBRARY_PATH_ORIG"]
		else:
			out.pop("LD_LIBRARY_PATH", None)
	elif is_frozen and plat == "darwin":
		for key in _STRIPPED_MACOS_FROZEN_ENV_KEYS:
			orig_key = f"{key}_ORIG"
			if orig_key in out:
				out[key] = out[orig_key]
			else:
				out.pop(key, None)
	return out


def _prune_session_logs(logs_dir: Path, keep: int = 8) -> None:
	try:
		entries = sorted(
			(p for p in logs_dir.glob("game-*.log") if p.is_file()),
			key=lambda p: p.stat().st_mtime,
			reverse=True,
		)
		for stale in entries[keep:]:
			try:
				stale.unlink()
			except OSError:
				pass
	except OSError:
		pass


def _disable_windows_ecoqos(process: subprocess.Popen) -> None:
	"""Opt javaw.exe out of Windows 11 Efficiency Mode / EcoQoS throttling."""
	if os.name != "nt":
		return
	try:
		import ctypes

		class _PowerThrottlingState(ctypes.Structure):
			_fields_ = [
				("Version", ctypes.c_ulong),
				("ControlMask", ctypes.c_ulong),
				("StateMask", ctypes.c_ulong),
			]

		PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1
		PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1
		PROCESS_POWER_THROTTLING_INFORMATION = 4

		state = _PowerThrottlingState(
			Version=PROCESS_POWER_THROTTLING_CURRENT_VERSION,
			ControlMask=PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
			StateMask=0,
		)
		ctypes.windll.kernel32.SetProcessInformation(
			int(process._handle),
			PROCESS_POWER_THROTTLING_INFORMATION,
			ctypes.byref(state),
			ctypes.sizeof(state),
		)
	except Exception:
		pass


def detect_java_installations(minecraft_dir: str | Path | None = None) -> list[str]:
	"""Discover Java executables on the system and in Minecraft's managed runtimes."""
	import shutil

	found: list[str] = []
	seen: set[str] = set()
	exe_names = ("javaw.exe", "java.exe") if os.name == "nt" else ("java",)

	def _add(candidate: Path) -> None:
		try:
			resolved = str(candidate.resolve())
		except OSError:
			resolved = str(candidate)
		key = resolved.casefold() if os.name == "nt" else resolved
		if key not in seen and candidate.is_file():
			seen.add(key)
			found.append(resolved)

	java_home = os.environ.get("JAVA_HOME", "").strip()
	if java_home:
		for name in exe_names:
			_add(Path(java_home) / "bin" / name)

	which_java = shutil.which("javaw" if os.name == "nt" else "java")
	if which_java:
		_add(Path(which_java))

	roots: list[Path] = []
	if os.name == "nt":
		for env_var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
			base = os.environ.get(env_var, "").strip()
			if base:
				for vendor in ("Java", "Eclipse Adoptium", "Microsoft", "Zulu", "BellSoft", "Semeru"):
					roots.append(Path(base) / vendor)
	else:
		roots.extend((Path("/usr/lib/jvm"), Path("/Library/Java/JavaVirtualMachines")))

	mc_root = Path(minecraft_dir) if minecraft_dir else Path(minecraft_directory)
	roots.append(mc_root / "runtime")
	roots.append(java_runtimes.adoptium_runtimes_dir())

	for root in roots:
		if not root.is_dir():
			continue
		for name in exe_names:
			for hit in root.rglob(name):
				if hit.parent.name.lower() == "bin":
					_add(hit)
					if len(found) >= 24:
						return found
	return found


def get_mod_loader(loader_name: str):
	return minecraft_launcher_lib.mod_loader.get_mod_loader(loader_name.casefold())


def get_profile_version_id(profile):
	"""Resolve older profiles that store Minecraft and loader versions separately."""
	version_id = profile.get("version_id")
	if version_id:
		return version_id
	if str(profile.get("loader", "Vanilla")).casefold() == "vanilla":
		return profile.get("minecraft_version", "")
	if not profile.get("loader_version"):
		return ""
	try:
		return get_mod_loader(profile["loader"]).get_installed_version(
			profile["minecraft_version"], profile.get("loader_version", "")
		)
	except (KeyError, ValueError):
		return ""


def get_profile_game_directory(profile, mc_dir=None):
	"""Resolve an instance folder without falling back to a different game folder."""
	root = Path(mc_dir or minecraft_directory).resolve()
	game_dir = str(profile.get("game_directory") or "").strip()
	if not game_dir and profile.get("instance_name"):
		name = str(profile["instance_name"])
		if name in (".", "..") or Path(name).name != name or "/" in name or "\\" in name:
			raise ValueError("Invalid instance folder name.")
		game_dir = str(root / "instances" / name)
	if profile.get("is_instance") and not game_dir:
		raise ValueError("This instance has no game folder. Select its existing folder before launching.")
	resolved = Path(game_dir).resolve() if game_dir else root
	if profile.get("is_instance") and resolved in (root, root / "instances"):
		raise ValueError("This instance must use its own game folder.")
	return resolved


def prepare_launch_profile(profile, installed_versions):
	"""Require consistent, pinned versions before an install can select a loader."""
	target = dict(profile)
	version_id = get_profile_version_id(target)
	if not version_id:
		raise ValueError("Choose a Minecraft version and a specific loader version for this profile.")
	target["version_id"] = version_id
	installed = next((v for v in installed_versions if v["version_id"] == version_id), None)
	if installed:
		for key in ("loader", "minecraft_version", "loader_version"):
			actual = installed.get(key, "")
			configured = target.get(key)
			if configured and str(configured).casefold() != str(actual).casefold():
				metadata = _external_client_metadata(version_id, minecraft_directory) if key == "minecraft_version" else None
				metadata_mc = (metadata or {}).get("inheritsFrom") or (metadata or {}).get("_minecraftVersion")
				stale_external_version = (
					key == "minecraft_version"
					and str(target.get("loader", "Vanilla")).casefold() == "vanilla"
					and str(configured).casefold() == version_id.casefold()
					and str(metadata_mc or "").casefold() == str(actual).casefold()
				)
				if not stale_external_version:
					raise ValueError("This profile's version ID conflicts with its Minecraft or loader version. Correct the profile before launching.")
			target[key] = actual
	elif str(target.get("loader", "Vanilla")).casefold() != "vanilla":
		if not target.get("loader_version"):
			raise ValueError("Select a specific loader version before installing or repairing this profile.")
		expected = get_mod_loader(target["loader"]).get_installed_version(
			target["minecraft_version"], target["loader_version"]
		)
		if version_id != expected:
			raise ValueError("This profile's version ID conflicts with its pinned loader version.")
	elif version_id != target.get("minecraft_version"):
		raise ValueError("This profile's version ID conflicts with its Minecraft version.")
	return target


def resolve_java_executable(
	target,
	minecraft_dir,
	settings,
	callback,
	cancel_event,
	online_available,
) -> str | None:
	"""Pick or install the Java runtime for this profile.

	Always returns a concrete executable path when a compatible runtime is
	available so launch and installer steps never fall back to a bare ``java``
	command that fails with WinError 2 on systems without Java on PATH.
	"""
	manual = str((settings or {}).get("java_path", "")).strip()
	component, major = java_runtimes.runtime_for_version(str(target.get("version_id") or ""), minecraft_dir)
	if not major:
		minecraft_version = str(target.get("minecraft_version") or "")
		if minecraft_version:
			component, major = java_runtimes.runtime_for_version(minecraft_version, minecraft_dir)
	if manual:
		if not Path(manual).is_file():
			raise FileNotFoundError(
				f"The selected Java executable does not exist: {manual}. "
				"Choose Use Automatic in Options > Java, or select a valid Java installation."
			)
		selected_major = java_runtimes.java_major(manual)
		allow_newer = bool((settings or {}).get("allow_newer_java", False))
		if major and selected_major:
			incompatible = selected_major < major if allow_newer else selected_major != major
			if incompatible:
				raise ValueError(
					f"This version needs Java {major}, but the selected Java is version {selected_major}. "
					f"Choose Use Automatic in Options > Java, or select a Java {major} installation."
				)
		return manual
	if not major:
		major = java_runtimes.required_java_major(
			str(target.get("minecraft_version") or target.get("version_id") or "")
		)
	if component:
		existing = java_runtimes.runtime_executable(component, minecraft_dir)
		if existing:
			return existing

	adoptium_existing = java_runtimes.managed_adoptium_executable(major) if major else None
	if adoptium_existing and java_runtimes.java_major(adoptium_existing) == major:
		return adoptium_existing

	status = (callback or {}).get("setStatus", lambda *_: None)
	if online_available:
		if component:
			status(f"Downloading Java {major}...")
			try:
				installed = java_runtimes.ensure_runtime(
					component,
					minecraft_dir,
					callback=callback,
					cancel_event=cancel_event,
				)
				if installed:
					return installed
			except java_runtimes.RuntimeDownloadCancelled as error:
				raise DownloadCancelled(str(error)) from error
			except Exception as error:
				append_launcher_log(
					f"[Java] Managed runtime {component} failed ({error}); falling back to system/Adoptium Java {major}"
				)
		for candidate in detect_java_installations(minecraft_dir):
			if java_runtimes.java_major(candidate) == major:
				return candidate
		try:
			return java_runtimes.ensure_adoptium_runtime(
				major,
				callback=callback,
				cancel_event=cancel_event,
			)
		except java_runtimes.RuntimeDownloadCancelled as error:
			raise DownloadCancelled(str(error)) from error
		except Exception as error:
			raise RuntimeError(
				f"Java {major} could not be installed for this version ({error}). "
				f"Install Java {major} and select it in Options > Java."
			) from error

	for candidate in detect_java_installations(minecraft_dir):
		if java_runtimes.java_major(candidate) == major:
			return candidate
	raise RuntimeError(
		f"Java {major} is required for this version and is not installed. "
		f"Reconnect to download it, or install Java {major} and select it in Options > Java."
	)


async def start_game(
	target,
	username: str,
	online_available: bool,
	callback,
	settings=None,
	cancel_event=None,
):
	from wisc.mods.manager import ModManager

	game_folder = get_profile_game_directory(target)
	if target.get("is_instance") and not game_folder.is_dir():
		raise FileNotFoundError(f"Instance folder is missing: {game_folder}. Restore it or select its existing folder before launching.")
	await asyncio.to_thread(ModManager(game_folder).recover_pending)
	installed_versions = get_installed_versions()
	target = prepare_launch_profile(target, installed_versions)
	version_id = target["version_id"]
	installed_ids = {item["version_id"] for item in installed_versions}

	from wisc.services import doctor as launch_doctor

	doctor_report = await asyncio.to_thread(
		launch_doctor.run_prelaunch_doctor,
		target,
		game_dir=game_folder,
		installed_ids=installed_ids,
		verify_version_fn=verify_installed_version,
	)
	for fix in doctor_report.fixes:
		append_launcher_log(f"[Doctor] Fixed: {fix}")
	for warning in doctor_report.warnings:
		append_launcher_log(f"[Doctor] Warning: {warning}")
	external_client_metadata = (
		str(target.get("loader") or "Vanilla").casefold() == "vanilla"
		and version_id != str(target.get("minecraft_version") or "")
		and (Path(minecraft_directory) / "versions" / version_id / f"{version_id}.json").is_file()
	)
	missing_client_libraries = (
		await asyncio.to_thread(_missing_external_client_libraries, version_id, minecraft_directory)
		if external_client_metadata
		else []
	)
	if doctor_report.needs_version_repair:
		if not online_available:
			raise RuntimeError(
				f"Installed version {version_id} is damaged or incomplete. Reconnect to repair it."
			)
		installed_ids.discard(version_id)
		callback["setStatus"](f"Repairing {version_id}...")
	if version_id not in installed_ids or missing_client_libraries:
		if not online_available:
			raise RuntimeError(
				"This version is missing required files. Reconnect to repair it."
			)
		if missing_client_libraries:
			append_launcher_log(
				f"Repairing {len(missing_client_libraries)} missing library file(s) for {version_id}"
			)
		append_launcher_log(
			f"Installing version {version_id} (loader={target.get('loader')}, "
			f"mc={target.get('minecraft_version')}, loader_version={target.get('loader_version') or ''})"
		)
		last_logged_status = {"text": ""}

		def install_callback_handler(name):
			def handler(*args):
				if cancel_event is not None and cancel_event.is_set():
					raise DownloadCancelled("Version download cancelled.")
				if name == "setStatus" and args:
					status_text = str(args[0]).strip()
					if status_text and status_text != last_logged_status["text"]:
						last_logged_status["text"] = status_text
						append_launcher_log(f"[Install] {status_text}")
				callback.get(name, lambda *_: None)(*args)
				if cancel_event is not None and cancel_event.is_set():
					raise DownloadCancelled("Version download cancelled.")
			return handler

		install_callback = {
			name: install_callback_handler(name)
			for name in ("setStatus", "setProgress", "setMax")
		}
		pending_versions = load_pending_installations()
		pending_versions.add(version_id)
		if not save_pending_installations(pending_versions):
			raise RuntimeError("Could not record the pending version installation.")
		if target["loader"] == "Vanilla":
			def _install_vanilla():
				with cancellable_downloads(cancel_event):
					minecraft_launcher_lib.install.install_minecraft_version(
						version_id if external_client_metadata else target["minecraft_version"],
						minecraft_directory,
						install_callback,
					)

			await asyncio.to_thread(_install_vanilla)
		else:
			with cancellable_downloads(cancel_event):
				installer_java = await asyncio.to_thread(
					resolve_java_executable,
					{
						"version_id": target["minecraft_version"],
						"minecraft_version": target["minecraft_version"],
					},
					minecraft_directory,
					settings,
					install_callback,
					cancel_event,
					online_available,
				)
			if os.name == "nt" and installer_java:
				java_exe = Path(installer_java)
				if java_exe.name.lower() == "javaw.exe":
					console_java = java_exe.with_name("java.exe")
					if console_java.is_file():
						installer_java = str(console_java)

			def _install_modded():
				with cancellable_downloads(cancel_event):
					return get_mod_loader(target["loader"]).install(
						target["minecraft_version"],
						minecraft_directory,
						loader_version=target["loader_version"],
						callback=install_callback,
						java=installer_java,
					)

			installed_version_id = await asyncio.to_thread(_install_modded)
			if installed_version_id != version_id:
				raise RuntimeError("The installer returned a different version than the pinned profile. Launch stopped.")
		pending_versions.add(version_id)
		if not save_pending_installations(pending_versions):
			raise RuntimeError("Could not record the completed version for verification.")
		if cancel_event is not None and cancel_event.is_set():
			raise DownloadCancelled("Version download cancelled.")
		if not verify_installed_version(version_id):
			raise RuntimeError(
				"Minecraft installation did not pass verification; it will be repaired on the next launch."
			)
		pending_versions.discard(version_id)
		pending_versions.discard(target["version_id"])
		if not save_pending_installations(pending_versions):
			raise RuntimeError("Could not save the verified installation state.")
		invalidate_installed_versions_cache()
		append_launcher_log(f"Finished installing and verifying version {version_id}")

	callback["setStatus"]("Building launch command...")
	game_dir = str(game_folder)
	if not target.get("is_instance"):
		game_folder.mkdir(parents=True, exist_ok=True)

	active_account = await asyncio.to_thread(get_active_account, include_credentials=online_available)
	account_type = active_account.get("type", "offline")
	account_username = str(active_account.get("username", username)).strip() or username or "Player"

	offline_uuid = generate_offline_uuid(account_username)
	active_uuid = offline_uuid
	active_token = ""
	sensitive_values = []
	skin_server_instance = None

	if account_type == "ely":
		ely_uuid = str(active_account.get("uuid", "")).replace("-", "").strip()
		access_token = str(active_account.get("access_token", "")).strip()
		client_token = str(active_account.get("client_token", "")).strip()
		sensitive_values.extend((access_token, client_token))

		if ely_uuid:
			active_uuid = ely_uuid

		if online_available and access_token:
			callback["setStatus"]("Verifying Ely.by session...")
			is_valid = await asyncio.to_thread(ely_auth.validate_token, access_token, client_token)
			if not is_valid and client_token:
				callback["setStatus"]("Refreshing Ely.by session...")
				refreshed = await asyncio.to_thread(ely_auth.refresh_token, access_token, client_token)
				if refreshed and refreshed.get("access_token"):
					sensitive_values.extend((refreshed["access_token"], refreshed.get("client_token") or client_token))
					updated = await asyncio.to_thread(
						update_account_session, active_account["id"], access_token, refreshed,
					)
					if not updated:
						# Removal or re-login may have happened during the request.
						# Never restore that account or retain the discarded token.
						await asyncio.to_thread(
							ely_auth.invalidate_token, refreshed["access_token"],
							refreshed.get("client_token") or client_token,
						)
						refreshed = None
					if refreshed and refreshed.get("access_token"):
						active_account["access_token"] = refreshed["access_token"]
						if refreshed.get("uuid"):
							active_account["uuid"] = refreshed["uuid"]
							active_uuid = str(refreshed["uuid"]).replace("-", "")
						if refreshed.get("username"):
							active_account["username"] = refreshed["username"]
							account_username = refreshed["username"]
						access_token = refreshed["access_token"]
						client_token = refreshed.get("client_token") or client_token
					else:
						access_token = ""
				else:
					access_token = ""
			active_token = access_token
		if online_available and not active_token:
			callback["setStatus"]("Ely.by session unavailable; playing offline. Sign in again for multiplayer.")
	elif account_type == "wisc":
		cached_mc_uuid = str(active_account.get("mc_uuid") or "").replace("-", "").strip()
		if cached_mc_uuid:
			active_uuid = cached_mc_uuid
		raw_access = str(active_account.get("access_token") or "").strip()
		raw_refresh = str(active_account.get("refresh_token") or "").strip()
		sensitive_values.extend((raw_access, raw_refresh))
		try:
			if online_available:
				callback["setStatus"]("Syncing Wisc Account...")
			synced = await asyncio.to_thread(
				wisc_auth.ensure_wisc_session_for_launch,
				active_account,
				online_available=online_available,
				sync_textures=bool((settings or {}).get("enable_custom_skins", True)),
			)
			if synced.get("mc_uuid"):
				active_uuid = str(synced["mc_uuid"]).replace("-", "").strip()
			if synced.get("username"):
				account_username = str(synced["username"]).strip() or account_username
			new_access = str(synced.get("access_token") or "").strip()
			new_refresh = str(synced.get("refresh_token") or "").strip()
			sensitive_values.extend((new_access, new_refresh))
			active_account = synced
			# The Wisc API session stays in the launcher. The skin bridge uses the cached textures.
			if synced.get("offline_mode"):
				callback["setStatus"]("Wisc offline mode; using cached profile.")
		except wisc_auth.WiscAccountBannedError as exc:
			raise RuntimeError(exc.message) from exc
		except (wisc_auth.WiscDeviceRevokedError, wisc_auth.WiscSessionExpiredError):
			active_token = ""
			callback["setStatus"]("Wisc session needs sign-in; playing offline with cached profile.")

	launch_options = {
		"username": account_username,
		"uuid": active_uuid,
		"token": active_token,
		"launcherName": "Wisc",
		"launcherVersion": "1.0",
		"gameDirectory": game_dir,
		"customResolution": True,
		"resolutionWidth": str(
			int((settings or {}).get("window_width", 854))
		),
		"resolutionHeight": str(
			int((settings or {}).get("window_height", 480))
		),
		"jvmArguments": [],
	}

	if account_type in {"ely", "offline", "wisc"} and (settings or {}).get("enable_custom_skins", True):
		active_uuid, skin_jvm_args, skin_server_instance = await asyncio.to_thread(
			prepare_skin_launch,
			username=account_username,
			game_dir=game_dir,
			minecraft_dir=minecraft_directory,
			is_online=online_available,
			local_only=account_type in {"offline", "wisc"},
			account_id=str(active_account.get("id", "")),
			player_uuid=active_uuid if account_type == "wisc" else None,
			wisc_account=active_account if account_type == "wisc" else None,
		)
		launch_options["jvmArguments"].extend(skin_jvm_args)
		launch_options["uuid"] = active_uuid

	from wisc.services import client as wisc_client
	from wisc.services import client_bridge as wisc_client_bridge
	from wisc.services import perf_mods as wisc_perf_mods

	client_bridge_instance = None
	target_loader = str(target.get("loader") or "Vanilla")
	target_mc_version = str(target.get("minecraft_version") or "")
	target_loader_version = str(target.get("loader_version") or "")
	client_enabled = wisc_client.is_client_enabled(target)
	fps_boost_enabled = wisc_client.is_fps_boost_enabled(target)
	if client_enabled:
		try:
			transition_result = await asyncio.to_thread(
				wisc_perf_mods.reconcile_auto_perf_mods,
				game_folder,
				fps_boost_enabled,
			)
			if transition_result.disabled:
				append_launcher_log(
					f"[WiscClient] Disabled FPS Boost mods: {', '.join(transition_result.disabled)}"
				)
			if transition_result.enabled:
				append_launcher_log(
					f"[WiscClient] Enabled FPS Boost mods: {', '.join(transition_result.enabled)}"
				)
			for perf_err in transition_result.errors:
				append_launcher_log(f"[WiscClient] FPS mod state unchanged: {perf_err}")
		except Exception as exc:
			append_launcher_log(f"[WiscClient] FPS mod state check skipped: {exc}")

	client_brackets_data = None
	client_jar_dirs = None
	if client_enabled and target_loader.lower() in {"fabric", "quilt"}:
		remote_brackets, remote_cache = await asyncio.to_thread(
			wisc_client.sync_remote_client_assets,
			target_mc_version,
			target_loader,
			minecraft_dir=minecraft_directory,
			online_available=online_available,
		)
		if remote_cache is not None:
			client_jar_dirs = (
				remote_cache,
				wisc_client.BUNDLED_CLIENT_JARS_DIR,
				wisc_client.SIBLING_CLIENT_REPO_DIR / "dist",
			)
		if remote_brackets is not None:
			client_brackets_data = remote_brackets

	staged_client_jar = await asyncio.to_thread(
		wisc_client.stage_client_jar,
		game_folder,
		target_mc_version,
		target_loader,
		enabled=client_enabled,
		brackets_data=client_brackets_data,
		jar_dirs=client_jar_dirs,
	)
	if client_enabled and staged_client_jar is None:
		if skin_server_instance is not None:
			with contextlib.suppress(Exception):
				skin_server_instance.stop()
		if cancel_event is not None and cancel_event.is_set():
			raise DownloadCancelled("Launch cancelled.")
		raise RuntimeError(
			f"Wisc Client is required for this profile but could not be installed for "
			f"Minecraft {target_mc_version} ({target_loader}). Check your connection "
			"and that this Minecraft version is supported, then try again."
		)
	if staged_client_jar is not None:
		append_launcher_log(f"[WiscClient] Staged {staged_client_jar.name}")

	if client_enabled and target_loader.lower() in {"fabric", "quilt"} and online_available:
		try:
			fapi_result = await asyncio.to_thread(
				wisc_perf_mods.ensure_fabric_api,
				game_folder,
				target_mc_version,
				target_loader,
				loader_version=target_loader_version,
				progress=callback.get("setStatus"),
			)
			if fapi_result.installed:
				append_launcher_log("[WiscClient] Installed Fabric API")
			for fapi_err in fapi_result.errors:
				append_launcher_log(f"[WiscClient] Fabric API skipped: {fapi_err}")
		except Exception as exc:
			append_launcher_log(f"[WiscClient] Fabric API check skipped: {exc}")

	if fps_boost_enabled and online_available:
		try:
			perf_result = await asyncio.to_thread(
				wisc_perf_mods.ensure_perf_mods,
				game_folder,
				target_mc_version,
				target_loader,
				loader_version=target_loader_version,
				progress=callback.get("setStatus"),
			)
			if perf_result.installed:
				append_launcher_log(f"[WiscClient] Installed FPS mods: {', '.join(perf_result.installed)}")
			for perf_err in perf_result.errors:
				append_launcher_log(f"[WiscClient] FPS mod skipped: {perf_err}")
		except Exception as exc:
			append_launcher_log(f"[WiscClient] FPS boost check skipped: {exc}")

	if client_enabled and target_loader.lower() in {"fabric", "quilt"}:
		try:
			client_bridge_instance = wisc_client_bridge.ClientBridgeServer(
				game_dir=game_folder,
				session_info={
					"username": account_username,
					"accountType": account_type,
					"uuid": active_uuid,
					"minecraftVersion": target_mc_version,
					"loader": target_loader,
					"profileId": str(target.get("id") or ""),
				},
			)
			bridge_port = await asyncio.to_thread(client_bridge_instance.start)
			await asyncio.to_thread(
				wisc_client.sync_client_config,
				game_folder,
				enabled=True,
				username=account_username,
				account_type=account_type,
				account_uuid=active_uuid,
				settings=settings,
				profile=target,
				bridge_port=bridge_port,
				bridge_token_file=client_bridge_instance.token_file,
			)
		except Exception as exc:
			append_launcher_log(f"[WiscClient] Bridge startup skipped: {exc}")
			if client_bridge_instance is not None:
				client_bridge_instance.stop()
				client_bridge_instance = None
	else:
		await asyncio.to_thread(
			wisc_client.sync_client_config,
			game_folder,
			enabled=False,
			username=account_username,
			account_type=account_type,
			account_uuid=active_uuid,
			settings=settings,
			profile=target,
		)

	if cancel_event is not None and cancel_event.is_set():
		raise DownloadCancelled("Launch cancelled.")

	with cancellable_downloads(cancel_event):
		java_executable = await asyncio.to_thread(
			resolve_java_executable,
			target, minecraft_directory, settings, callback, cancel_event, online_available
		)
	append_launcher_log(f"Resolved Java executable for {version_id}: {java_executable or '<managed/default>'}")
	if java_executable:
		launch_options["executablePath"] = java_executable

	probe_java_path = java_executable
	if not probe_java_path:
		component, _ = java_runtimes.runtime_for_version(
			str(target.get("version_id") or "") or str(target.get("minecraft_version") or ""),
			minecraft_directory,
		)
		probe_java_path = java_runtimes.runtime_executable(component, minecraft_directory)

	global_args, dropped_global = _filter_jvm_tokens(_split_jvm_args(str((settings or {}).get("jvm_arguments") or "")))
	profile_args, dropped_profile = _filter_jvm_tokens(_split_jvm_args(str((target or {}).get("jvm_arguments") or "")))
	if dropped_global or dropped_profile:
		append_launcher_log(
			f"[JVM] Ignored invalid custom JVM tokens: {', '.join([*dropped_global, *dropped_profile])}"
		)
	preset_name = str((settings or {}).get("jvm_preset") or "Auto (Max FPS)").strip()
	java_caps = await asyncio.to_thread(java_runtimes.probe_jvm_capabilities, probe_java_path)
	optimized_args = build_optimized_jvm_args(
		preset_name,
		int((settings or {}).get("ram_mb", 4096)),
		java_capabilities=java_caps,
		user_args=[*global_args, *profile_args],
	)
	launch_options["jvmArguments"].extend(optimized_args)
	launch_options["jvmArguments"].extend(global_args)
	launch_options["jvmArguments"].extend(profile_args)

	command = await asyncio.to_thread(
		minecraft_launcher_lib.command.get_minecraft_command,
		version_id,
		minecraft_directory,
		launch_options,
	)
	if external_client_metadata:
		_correct_external_client_classpath(command, version_id, minecraft_directory)
	if (settings or {}).get("fullscreen", False):
		command.append("--fullscreen")

	if os.name == "nt" and command:
		exe_path = Path(command[0])
		if exe_path.name.lower() == "java.exe":
			javaw_path = exe_path.with_name("javaw.exe")
			if javaw_path.exists():
				command[0] = str(javaw_path)
		if (settings or {}).get("prefer_dedicated_gpu", True):
			register_windows_gpu_preference(command[0])
	elif os.name != "nt" and command:
		try:
			java_bin = Path(command[0])
			if java_bin.exists() and not os.access(java_bin, os.X_OK):
				java_bin.chmod(java_bin.stat().st_mode | 0o755)
		except Exception:
			pass

	if cancel_event is not None and cancel_event.is_set():
		if skin_server_instance is not None:
			try:
				skin_server_instance.stop()
			except Exception:
				pass
		if client_bridge_instance is not None:
			try:
				client_bridge_instance.stop()
			except Exception:
				pass
		raise DownloadCancelled("Launch cancelled.")

	callback["setStatus"]("Starting Minecraft...")
	capture_logs = bool((settings or {}).get("capture_logs", True))
	close_after_launch = str((settings or {}).get("launch_action") or "") == "Close launcher"
	log_file = None
	session_log_path: Path | None = None
	process_options: dict[str, object] = {}
	if os.name == "nt":
		creation_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
		# Only use CREATE_NO_WINDOW if the executable is console java.exe (javaw.exe does not need it)
		# Do NOT use STARTUPINFO with SW_HIDE, because Windows forces SW_HIDE on Minecraft's first game window!
		if command and Path(command[0]).name.lower() == "java.exe":
			creation_flags |= subprocess.CREATE_NO_WINDOW
		priority_choice = str((settings or {}).get("process_priority", "Above Normal"))
		if priority_choice == "Above Normal":
			creation_flags |= getattr(subprocess, "ABOVE_NORMAL_PRIORITY_CLASS", 0x00008000)
		elif priority_choice == "High":
			creation_flags |= getattr(subprocess, "HIGH_PRIORITY_CLASS", 0x00000080)
		if creation_flags:
			process_options["creationflags"] = creation_flags
	else:
		process_options["close_fds"] = True
		if hasattr(os, "setsid"):
			process_options["start_new_session"] = True

	if capture_logs:
		logs_dir = Path(minecraft_directory) / "logs"
		logs_dir.mkdir(parents=True, exist_ok=True)
		_prune_session_logs(logs_dir)
		session_log_path = logs_dir / f"game-{uuid.uuid4().hex[:12]}.log"
		log_file = session_log_path.open("a", encoding="utf-8", errors="replace")
		header = (
			f"[Wisc] Profile: {target.get('id', '')}; version: {version_id}; game directory: {game_dir}\n"
			f"[Wisc] Launch executable: {command[0] if command else '<none>'}\n"
		)
		log_file.write(header)
		log_file.flush()
		append_launcher_log(f"Started {version_id} (session log: {session_log_path.name})")

	use_pipe = capture_logs and not close_after_launch
	popen_kwargs: dict[str, object] = {
		"cwd": game_dir,
		"env": clean_game_environment(),
		"stdin": subprocess.DEVNULL,
		"stdout": subprocess.PIPE if use_pipe else (log_file if log_file is not None else subprocess.DEVNULL),
		"stderr": subprocess.STDOUT if (use_pipe or log_file is not None) else subprocess.DEVNULL,
		**process_options,
	}
	if use_pipe:
		popen_kwargs.update({"text": True, "encoding": "utf-8", "errors": "replace", "bufsize": 1})

	try:
		process = await asyncio.to_thread(
			subprocess.Popen,
			command,
			**popen_kwargs,
		)
		_disable_windows_ecoqos(process)
		process.wisc_sensitive_values = tuple(value for value in sensitive_values if value)
		process.wisc_game_dir = game_dir
		process.wisc_session_log_path = str(session_log_path) if session_log_path is not None else None
		process.wisc_presence_player = {
			"username": account_username,
			"type": account_type if (settings or {}).get("enable_custom_skins", True) else "offline",
		}
		process.wisc_presence_face = None
		if (settings or {}).get("discord_rpc", True) and (settings or {}).get("discord_rpc_show_skin", True):
			cached_skin_bytes = getattr(skin_server_instance, "cached_bytes", None)
			try:
				if account_type != "offline" and cached_skin_bytes:
					process.wisc_presence_face = render_head_avatar_bytes(cached_skin_bytes, scale=1)
				else:
					process.wisc_presence_face = get_account_presence_avatar_bytes(active_account)
			except (OSError, ValueError):
				pass
		mod_count = 0
		try:
			mods_dir = Path(game_dir) / "mods"
			if mods_dir.is_dir():
				with os.scandir(mods_dir) as entries:
					mod_count = sum(1 for entry in entries if entry.is_file() and entry.name.lower().endswith(".jar"))
		except OSError:
			mod_count = 0
		process.wisc_presence_mod_count = mod_count
	except Exception:
		if log_file is not None:
			log_file.close()
		if client_bridge_instance is not None:
			try:
				client_bridge_instance.stop()
			except Exception:
				pass
		raise

	def _sync_on_exit():
		try:
			process.wait()
			if skin_server_instance is not None:
				skin_server_instance.stop()
			if client_bridge_instance is not None:
				client_bridge_instance.stop()
			if active_uuid != offline_uuid:
				sync_playerdata_uuids(game_dir, active_uuid, offline_uuid)
				if game_dir != str(minecraft_directory):
					sync_playerdata_uuids(minecraft_directory, active_uuid, offline_uuid)
		except Exception:
			pass

	threading.Thread(target=_sync_on_exit, daemon=True).start()

	return process, log_file
