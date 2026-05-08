import subprocess
import sys
from pathlib import Path

from .config import WatchDogConfig


class ProcessManager:
    def __init__(self, config: WatchDogConfig, logger):
        self.config = config
        self.logger = logger
        self.process: subprocess.Popen | None = None

    @property
    def agent_path(self) -> Path:
        return self.config.resolved_agent_path

    def start(self) -> bool:
        if self.is_running():
            self.logger.debug("ExpoAgent already running with pid=%s", self.pid)
            return True
        if not self.agent_path.exists():
            self.logger.error("ExpoAgent not found: %s", self.agent_path)
            return False

        args = [str(self.agent_path), *self.config.agent_args]
        cwd = str(self.config.base_dir)
        try:
            self.process = subprocess.Popen(args, cwd=cwd, close_fds=True)
            self.logger.info("ExpoAgent started: pid=%s path=%s", self.process.pid, self.agent_path)
            return True
        except Exception as exc:
            self.logger.exception("Failed to start ExpoAgent: %s", exc)
            self.process = None
            return False

    def stop(self, timeout: int = 10) -> None:
        pid = self.pid
        if not pid:
            self._kill_by_name()
            return
        self.logger.info("Stopping ExpoAgent process tree: pid=%s", pid)
        try:
            if sys.platform.startswith("win"):
                subprocess.run(
                    ["taskkill", "/F", "/PID", str(pid), "/T"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout,
                    check=False,
                )
            else:
                self.process.terminate()
                self.process.wait(timeout=timeout)
        except Exception as exc:
            self.logger.warning("Failed to stop ExpoAgent by pid=%s: %s", pid, exc)
            try:
                if self.process:
                    self.process.kill()
            except Exception:
                pass
        finally:
            self.process = None

    def is_running(self) -> bool:
        if self.process and self.process.poll() is None:
            return True
        if self.process and self.process.returncode is not None:
            self.logger.warning("ExpoAgent exited: pid=%s exit_code=%s", self.process.pid, self.process.returncode)
            self.process = None
        return False

    @property
    def pid(self) -> int | None:
        if self.process and self.process.poll() is None:
            return self.process.pid
        return None

    def _kill_by_name(self) -> None:
        exe_name = self.agent_path.name
        self.logger.info("Stopping ExpoAgent by image name: %s", exe_name)
        try:
            subprocess.run(
                ["taskkill", "/IM", exe_name, "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        except Exception as exc:
            self.logger.warning("Failed to stop ExpoAgent by name: %s", exc)
