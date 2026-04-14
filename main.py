import argparse
import ctypes
import time
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import requests
from packaging.version import Version, InvalidVersion

import logging
from datetime import datetime

def setup_logging():
    """
    初始化日志系统：
    logs/updater_YYYYMMDD.log
    """
    log_dir = Path.cwd() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    today_str = datetime.now().strftime("%Y%m%d")
    log_file = log_dir / f"updater_{today_str}.log"

    logger = logging.getLogger("ExpoAgentUpdater")
    logger.setLevel(logging.INFO)
    logger.propagate = False  # 防止重复打印

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        "%Y-%m-%d %H:%M:%S"
    )

    # 文件输出
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    file_handler.setLevel(logging.INFO)

    # 控制台输出
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.setLevel(logging.INFO)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)

    return logger

# --------------------------
# Version helpers
# --------------------------

def normalize_version(s: str) -> Version:
    """
    GitHub tag 常见是 v1.2.3 / 1.2.3 / 1.2.3.4
    packaging.version.Version 能处理大部分；去掉开头 v/V 更稳。
    """
    if not s:
        return Version("0")
    s = s.strip()
    if s.lower().startswith("v"):
        s = s[1:].strip()
    return Version(s)


def get_file_version_windows(exe_path: Path) -> str | None:
    """
    读取 Windows PE 文件的 FileVersion（资源版本信息）
    返回类似 '1.2.3.4' 或 None
    """
    if not exe_path.exists():
        return None

    # Win32 version APIs via ctypes
    GetFileVersionInfoSizeW = ctypes.windll.version.GetFileVersionInfoSizeW
    GetFileVersionInfoW = ctypes.windll.version.GetFileVersionInfoW
    VerQueryValueW = ctypes.windll.version.VerQueryValueW

    size = GetFileVersionInfoSizeW(str(exe_path), None)
    if not size:
        return None

    buf = ctypes.create_string_buffer(size)
    ok = GetFileVersionInfoW(str(exe_path), 0, size, buf)
    if not ok:
        return None

    # VS_FIXEDFILEINFO is at root "\".
    lptr = ctypes.c_void_p()
    lsize = ctypes.c_uint()
    ok = VerQueryValueW(buf, "\\", ctypes.byref(lptr), ctypes.byref(lsize))
    if not ok or not lptr.value:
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
    # HIWORD/LOWORD
    major = (ffi.dwFileVersionMS >> 16) & 0xFFFF
    minor = (ffi.dwFileVersionMS >> 0) & 0xFFFF
    build = (ffi.dwFileVersionLS >> 16) & 0xFFFF
    rev = (ffi.dwFileVersionLS >> 0) & 0xFFFF
    return f"{major}.{minor}.{build}.{rev}"


# --------------------------
# GitHub release helpers
# --------------------------

def fetch_latest_release(repo: str, timeout: int = 8) -> dict:
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ExpoAgentUpdater/1.0",
    }
    r = requests.get(url, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.json()


def choose_asset(release: dict, preferred_names: list[str]) -> dict | None:
    """
    从 release['assets'] 里挑选下载文件。
    - 优先匹配 preferred_names（完全相等）
    - 否则找第一个 .exe
    - 否则找第一个 .zip
    """
    assets = release.get("assets") or []
    if not assets:
        return None

    name_map = {a.get("name"): a for a in assets if a.get("name")}
    for pn in preferred_names:
        if pn in name_map:
            return name_map[pn]

    for a in assets:
        n = (a.get("name") or "").lower()
        if n.endswith(".exe"):
            return a
    for a in assets:
        n = (a.get("name") or "").lower()
        if n.endswith(".zip"):
            return a
    return assets[0]


# def download_file(url: str, dest: Path, timeout: int = 20) -> None:
#     dest.parent.mkdir(parents=True, exist_ok=True)
#     headers = {"User-Agent": "ExpoAgentUpdater/1.0"}
#     with requests.get(url, headers=headers, stream=True, timeout=timeout) as r:
#         r.raise_for_status()
#         with open(dest, "wb") as f:
#             for chunk in r.iter_content(chunk_size=1024 * 256):
#                 if chunk:
#                     f.write(chunk)

def download_file(url: str, dest: Path, timeout: int = 20) -> None:
    """
    下载文件并在控制台显示进度。
    - 若服务器返回 Content-Length：显示百分比/速度/ETA
    - 若没有 Content-Length：显示已下载字节数与速度
    """
    dest.parent.mkdir(parents=True, exist_ok=True)

    headers = {"User-Agent": "ExpoAgentUpdater/1.0"}
    start = time.time()
    last_print = 0.0
    downloaded = 0

    tmp_path = dest.with_suffix(dest.suffix + ".part")
    def fmt_bytes(n: float) -> str:
        units = ["B", "KB", "MB", "GB", "TB"]
        u = 0
        while n >= 1024 and u < len(units) - 1:
            n /= 1024
            u += 1
        return f"{n:.2f}{units[u]}"

    def fmt_time(sec: float) -> str:
        if sec < 0 or sec == float("inf"):
            return "--:--"
        m = int(sec) // 60
        s = int(sec) % 60
        return f"{m:02d}:{s:02d}"

    with requests.get(url, headers=headers, stream=True, timeout=timeout) as r:
        r.raise_for_status()

        total = r.headers.get("Content-Length")
        total_bytes = int(total) if total and total.isdigit() else None

        print(total)

        # 较大块可提升速度；也能减少打印次数
        chunk_size = 1024 * 256

        with open(tmp_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=chunk_size):
                if not chunk:
                    continue
                f.write(chunk)
                downloaded += len(chunk)

                now = time.time()
                # 控制打印频率（例如每 0.2 秒更新一次）
                if now - last_print < 0.2:
                    continue
                last_print = now

                elapsed = now - start
                speed = downloaded / elapsed if elapsed > 0 else 0.0  # B/s

                if total_bytes:
                    pct = downloaded / total_bytes * 100
                    remaining = total_bytes - downloaded
                    eta = remaining / speed if speed > 0 else float("inf")

                    bar_len = 28
                    filled = int(bar_len * downloaded / total_bytes)
                    bar = "█" * filled + "░" * (bar_len - filled)

                    line = (
                        f"\rDownloading {dest.name} "
                        f"[{bar}] {pct:6.2f}% "
                        f"{fmt_bytes(downloaded)}/{fmt_bytes(total_bytes)} "
                        f"{fmt_bytes(speed)}/s "
                        f"ETA {fmt_time(eta)}"
                    )
                else:
                    line = (
                        f"\rDownloading {dest.name} "
                        f"{fmt_bytes(downloaded)} "
                        f"{fmt_bytes(speed)}/s "
                        f"Elapsed {fmt_time(elapsed)}"
                    )

                sys.stdout.write(line)
                sys.stdout.flush()

    # 下载完成，换行并将 .part 原子替换为正式文件
    sys.stdout.write("\n")
    sys.stdout.flush()
    tmp_path.replace(dest)

# --------------------------
# Update workflow
# --------------------------

def start_expo_agent(agent_path: Path, extra_args: list[str] | None = None) -> None:
    if not agent_path.exists():
        raise FileNotFoundError(f"ExpoAgent not found: {agent_path}")
    args = [str(agent_path)]
    if extra_args:
        args += extra_args
    # 不阻塞
    subprocess.Popen(args, cwd=str(agent_path.parent), close_fds=True)

def ensure_process_stopped(exe_name: str, wait_seconds: int = 10) -> None:
    """
    确保名为 exe_name 的进程已退出：
    - 先尝试“温和终止”
    - 等待 wait_seconds
    - 仍存在则强杀
    """
    try:
        import psutil
    except ImportError:
        # 没装 psutil 就退化成 taskkill（见下方方式B）
        subprocess.run(["taskkill", "/IM", exe_name, "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return

    targets = []
    exe_lower = exe_name.lower()

    # 找到所有匹配的进程
    for p in psutil.process_iter(["pid", "name", "exe"]):
        try:
            name = (p.info.get("name") or "").lower()
            exe_path = (p.info.get("exe") or "").lower()
            if name == exe_lower or exe_path.endswith("\\" + exe_lower):
                targets.append(p)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not targets:
        return

    # 先温和终止
    for p in targets:
        try:
            p.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    # 等待退出
    gone, alive = psutil.wait_procs(targets, timeout=wait_seconds)

    # 仍存活则强杀
    for p in alive:
        try:
            p.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    # 再等一小会儿，尽量确保释放文件句柄
    try:
        psutil.wait_procs(alive, timeout=3)
    except Exception:
        pass

def safe_replace(target: Path, new_file: Path) -> None:
    """
    安全替换：先备份旧文件，再覆盖。
    """
    if not new_file.exists():
        raise FileNotFoundError(f"New file missing: {new_file}")

    backup = target.with_suffix(target.suffix + ".bak")
    # 先删旧备份
    if backup.exists():
        try:
            backup.unlink()
        except Exception:
            pass

    if target.exists():
        # 先把旧的挪到 .bak（同目录内 rename 通常原子）
        os.replace(str(target), str(backup))

    # 再把新文件拷贝到目标位置
    shutil.copy2(str(new_file), str(target))

def main():
    parser = argparse.ArgumentParser(description="ExpoAgentUpdater")
    parser.add_argument("--repo", default="xiaodonghsu/WindowsScreenDeviceAgent",
                        help="GitHub repo in form owner/name")
    parser.add_argument("--download-backup-base", default="http://192.168.4.244/download/agent",
                        help="Local backup download base")
    parser.add_argument("--agent", default="ExpoAgent.exe",
                        help="ExpoAgent exe filename in current directory")
    parser.add_argument("--store-dir", default="",
                        help="Where to store downloaded versions (relative to updater cwd)")
    parser.add_argument("--asset", action="append", default=["ExpoAgent.exe", "ExpoAgent.zip"],
                        help="Preferred asset name(s); can be used multiple times")
    parser.add_argument("--timeout", type=int, default=8, help="GitHub API timeout seconds")
    parser.add_argument("--download-timeout", type=int, default=25, help="Download timeout seconds")
    args = parser.parse_args()

    cwd = Path.cwd()
    agent_path = cwd / args.agent
    store_root = cwd / args.store_dir

    # 1) 读取本地版本
    local_ver_str = get_file_version_windows(agent_path) or "0"
    try:
        local_ver = normalize_version(local_ver_str)
    except InvalidVersion:
        local_ver = Version("0")
    logger.info(f"Local ExpoAgent version: {local_ver_str}")
    
    # 2) 拉取远端 latest release
    try:
        release = fetch_latest_release(args.repo, timeout=args.timeout)
        tag = release.get("tag_name") or release.get("name") or ""
        remote_ver = normalize_version(tag)
        logger.info(f"Remote version: {remote_ver}")
    except Exception as e:
        logger.error(f"Failed to fetch latest release: {e}")
        # 网络失败：直接启动 ExpoAgent 并退出
        try:
            start_expo_agent(agent_path)
        finally:
            return


    # 3) 比较版本
    if remote_ver <= local_ver:
        logger.info("No update required. Starting ExpoAgent.")
        try:
            start_expo_agent(agent_path)
        finally:
            return

    # 4) 需要更新：选择 asset
    try:
        asset = choose_asset(release, args.asset)
        if not asset:
            raise RuntimeError("No assets found in latest release.")

        # 4.1) 先尝试从本地连接下载
        # 4.2) 再尝试从网络下载
        dl_url_l = f'{args.download_backup_base}/{str(remote_ver)}/{asset.get("name")}'
        dl_url_r  = asset.get("browser_download_url")
        for dl_url in [dl_url_l, dl_url_r]:
            asset_name = asset.get("name")
            if not dl_url:
                raise RuntimeError("Asset has no browser_download_url.")

            version_dir = store_root / str(remote_ver)
            version_dir.mkdir(parents=True, exist_ok=True)

            # 下载到版本目录
            downloaded_path = version_dir / asset_name

            # 如果已下载过就不重复下载（可按需改成强制重下）
            if not downloaded_path.exists() or downloaded_path.stat().st_size == 0:
                logger.info(f"Downloading new version from: {dl_url}, to {downloaded_path}")
                download_file(dl_url, downloaded_path, timeout=args.download_timeout)
                logger.info("Download completed.")
                break

        # 5) 准备替换文件
        # 只处理两种：直接 exe，或 zip 里包含 ExpoAgent.exe
        new_exe = None

        if downloaded_path.suffix.lower() == ".exe":
            new_exe = downloaded_path

        elif downloaded_path.suffix.lower() == ".zip":
            import zipfile
            with zipfile.ZipFile(downloaded_path, "r") as z:
                # 找 ExpoAgent.exe（不区分大小写）
                members = z.namelist()
                cand = None
                for m in members:
                    if Path(m).name.lower() == args.agent.lower():
                        cand = m
                        break
                if not cand:
                    raise RuntimeError(f"Zip does not contain {args.agent}")
                # 解压到临时文件再替换
                with tempfile.TemporaryDirectory() as td:
                    td_path = Path(td)
                    z.extract(cand, path=td_path)
                    extracted = td_path / cand
                    extracted = extracted if extracted.exists() else (td_path / Path(cand).name)
                    # 放到版本目录一个规范名字
                    staged = version_dir / args.agent
                    shutil.copy2(extracted, staged)
                    new_exe = staged
        else:
            raise RuntimeError(f"Unsupported asset type: {downloaded_path.suffix}")

        # 6) 替换前确保旧 ExpoAgent 进程退出（必要时强杀）
        logger.info("Ensuring old ExpoAgent process is stopped...")
        ensure_process_stopped(args.agent, wait_seconds=10)

        # 7) 替换当前目录 ExpoAgent.exe
        safe_replace(agent_path, new_exe)
        logger.info("ExpoAgent replaced successfully.")

        # 8) 启动新 ExpoAgent 并退出 Updater
        logger.info("Starting ExpoAgent...")
        start_expo_agent(agent_path)

    except Exception as e:
        logger.info(f"Something wrong: {e}")
        # 任意失败：启动旧 ExpoAgent 并退出
        try:
            start_expo_agent(agent_path)
        finally:
            return

if __name__ == "__main__":
    # 防止被当作模块导入时执行
    logger = setup_logging()
    logger.info("========== ExpoAgentUpdater Started ==========")
    try:
        main()
        logger.info("========== ExpoAgentUpdater Finished ==========")
    except Exception as e:
        logger = logging.getLogger("ExpoAgentUpdater")
        logger.exception(f"Fatal error: {e}")