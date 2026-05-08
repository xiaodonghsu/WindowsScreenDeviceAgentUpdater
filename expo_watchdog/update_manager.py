import ctypes
import os
import shutil
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import requests
from packaging.version import InvalidVersion, Version

from .config import WatchDogConfig


@dataclass
class UpdateResult:
    checked: bool
    updated: bool = False
    local_version: str = "0"
    remote_version: str = ""
    message: str = ""


def normalize_version(value: str) -> Version:
    if not value:
        return Version("0")
    value = value.strip()
    if value.lower().startswith("v"):
        value = value[1:].strip()
    return Version(value)


def get_file_version_windows(exe_path: Path) -> str | None:
    if not exe_path.exists():
        return None
    try:
        GetFileVersionInfoSizeW = ctypes.windll.version.GetFileVersionInfoSizeW
        GetFileVersionInfoW = ctypes.windll.version.GetFileVersionInfoW
        VerQueryValueW = ctypes.windll.version.VerQueryValueW

        size = GetFileVersionInfoSizeW(str(exe_path), None)
        if not size:
            return None

        buf = ctypes.create_string_buffer(size)
        if not GetFileVersionInfoW(str(exe_path), 0, size, buf):
            return None

        lptr = ctypes.c_void_p()
        lsize = ctypes.c_uint()
        if not VerQueryValueW(buf, "\\", ctypes.byref(lptr), ctypes.byref(lsize)) or not lptr.value:
            return None

        class VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", ctypes.c_uint32),
                ("dwStrucVersion", ctypes.c_uint32),
                ("dwFileVersionMS", ctypes.c_uint32),
                ("dwFileVersionLS", ctypes.c_uint32),
                ("dwProductVersionMS", ctypes.c_uint32),
                ("dwProductVersionLS", ctypes.c_uint32),
                ("dwFileFlagsMask", ctypes.c_uint32),
                ("dwFileFlags", ctypes.c_uint32),
                ("dwFileOS", ctypes.c_uint32),
                ("dwFileType", ctypes.c_uint32),
                ("dwFileSubtype", ctypes.c_uint32),
                ("dwFileDateMS", ctypes.c_uint32),
                ("dwFileDateLS", ctypes.c_uint32),
            ]

        ffi = ctypes.cast(lptr, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
        major = (ffi.dwFileVersionMS >> 16) & 0xFFFF
        minor = ffi.dwFileVersionMS & 0xFFFF
        build = (ffi.dwFileVersionLS >> 16) & 0xFFFF
        rev = ffi.dwFileVersionLS & 0xFFFF
        return f"{major}.{minor}.{build}.{rev}"
    except Exception:
        return None


def choose_asset(release: dict, preferred_names: list[str]) -> dict | None:
    assets = release.get("assets") or []
    if not assets:
        return None

    name_map = {a.get("name"): a for a in assets if a.get("name")}
    for preferred_name in preferred_names:
        if preferred_name in name_map:
            return name_map[preferred_name]

    for asset in assets:
        if (asset.get("name") or "").lower().endswith(".exe"):
            return asset
    for asset in assets:
        if (asset.get("name") or "").lower().endswith(".zip"):
            return asset
    return assets[0]


def download_file(url: str, dest: Path, timeout: int = 20) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "ExpoWatchDog/1.0"}
    tmp_path = dest.with_suffix(dest.suffix + ".part")

    with requests.get(url, headers=headers, stream=True, timeout=timeout) as response:
        response.raise_for_status()
        with tmp_path.open("wb") as f:
            for chunk in response.iter_content(chunk_size=1024 * 256):
                if chunk:
                    f.write(chunk)
    tmp_path.replace(dest)


def safe_replace(target: Path, new_file: Path) -> None:
    if not new_file.exists():
        raise FileNotFoundError(f"New file missing: {new_file}")

    target.parent.mkdir(parents=True, exist_ok=True)
    backup = target.with_suffix(target.suffix + ".bak")
    if backup.exists():
        try:
            backup.unlink()
        except Exception:
            pass

    if target.exists():
        os.replace(str(target), str(backup))
    shutil.copy2(str(new_file), str(target))


class UpdateManager:
    def __init__(self, config: WatchDogConfig, logger):
        self.config = config
        self.logger = logger

    def get_local_version(self) -> str:
        return get_file_version_windows(self.config.resolved_agent_path) or "0"

    def check_and_update(self, stop_agent: Callable[[], None] | None = None) -> UpdateResult:
        local_ver_str = self.get_local_version()
        try:
            local_ver = normalize_version(local_ver_str)
        except InvalidVersion:
            self.logger.warning("Invalid local ExpoAgent version: %s", local_ver_str)
            local_ver = Version("0")

        self.logger.info("Current ExpoAgent version: %s", local_ver_str)
        try:
            release = self._fetch_release()
            tag = release.get("tag_name") or release.get("name") or ""
            remote_ver = normalize_version(tag)
            self.logger.info("Remote ExpoAgent version: %s", remote_ver)
        except Exception as exc:
            self.logger.exception("Check update failed: %s", exc)
            return UpdateResult(True, False, local_ver_str, "", f"check failed: {exc}")

        if remote_ver <= local_ver:
            self.logger.info("No update required.")
            return UpdateResult(True, False, local_ver_str, str(remote_ver), "already latest")

        try:
            new_exe = self._download_and_prepare(release, remote_ver)
            if stop_agent:
                self.logger.info("Stopping ExpoAgent before update replacement.")
                stop_agent()
                time.sleep(1)
            safe_replace(self.config.resolved_agent_path, new_exe)
            self.logger.info("ExpoAgent replaced successfully: %s", remote_ver)
            return UpdateResult(True, True, local_ver_str, str(remote_ver), "updated")
        except Exception as exc:
            self.logger.exception("Update failed, keeping current ExpoAgent: %s", exc)
            return UpdateResult(True, False, local_ver_str, str(remote_ver), f"update failed: {exc}")

    def _fetch_release(self) -> dict:
        if self.config.release_url:
            url = self.config.release_url
        else:
            url = f"https://api.github.com/repos/{self.config.github_repo}/releases/latest"
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "ExpoWatchDog/1.0",
        }
        response = requests.get(url, headers=headers, timeout=self.config.timeout_seconds)
        response.raise_for_status()
        return response.json()

    def _download_and_prepare(self, release: dict, remote_ver: Version) -> Path:
        asset = choose_asset(release, self.config.asset_names)
        if not asset:
            raise RuntimeError("No assets found in latest release.")

        asset_name = asset.get("name")
        if not asset_name:
            raise RuntimeError("Release asset has no name.")

        version_dir = self.config.resolved_agent_path.parent / str(remote_ver)
        version_dir.mkdir(parents=True, exist_ok=True)
        downloaded_path = version_dir / asset_name
        staged_exe_path = version_dir / self.config.resolved_agent_path.name

        urls = []
        if self.config.download_backup_base:
            urls.append(f"{self.config.download_backup_base.rstrip('/')}/{remote_ver}/{asset_name}")
        if asset.get("browser_download_url"):
            urls.append(asset["browser_download_url"])
        if not urls:
            raise RuntimeError("Asset has no download URL.")

        if not downloaded_path.exists() or downloaded_path.stat().st_size == 0:
            last_error: Exception | None = None
            for url in urls:
                try:
                    self.logger.info("Downloading new version from: %s", url)
                    download_file(url, downloaded_path, timeout=self.config.download_timeout_seconds)
                    self.logger.info("Download completed: %s", downloaded_path)
                    break
                except Exception as exc:
                    last_error = exc
                    self.logger.warning("Download failed from %s: %s", url, exc)
                    try:
                        downloaded_path.unlink(missing_ok=True)
                    except Exception:
                        pass
            else:
                raise RuntimeError(f"All download sources failed: {last_error}")
        else:
            self.logger.info("Using cached downloaded asset: %s", downloaded_path)

        if downloaded_path.suffix.lower() == ".exe":
            if downloaded_path.name.lower() != staged_exe_path.name.lower():
                shutil.copy2(downloaded_path, staged_exe_path)
                return staged_exe_path
            return downloaded_path

        if downloaded_path.suffix.lower() != ".zip":
            raise RuntimeError(f"Unsupported asset type: {downloaded_path.suffix}")

        agent_name = self.config.resolved_agent_path.name
        with zipfile.ZipFile(downloaded_path, "r") as zf:
            candidate = next((m for m in zf.namelist() if Path(m).name.lower() == agent_name.lower()), None)
            if not candidate:
                raise RuntimeError(f"Zip does not contain {agent_name}")
            with tempfile.TemporaryDirectory() as tmp_dir:
                zf.extract(candidate, path=tmp_dir)
                extracted = Path(tmp_dir) / candidate
                if not extracted.exists():
                    extracted = Path(tmp_dir) / Path(candidate).name
                shutil.copy2(extracted, staged_exe_path)
                return staged_exe_path
