import random
import time

from .config import WatchDogConfig
from .health_checker import HealthChecker
from .process_manager import ProcessManager
from .restart_policy import RestartPolicy
from .update_manager import UpdateManager


class WatchDogService:
    def __init__(
        self,
        config: WatchDogConfig,
        logger,
        update_manager: UpdateManager,
        process_manager: ProcessManager,
        health_checker: HealthChecker,
        restart_policy: RestartPolicy,
    ):
        self.config = config
        self.logger = logger
        self.update_manager = update_manager
        self.process_manager = process_manager
        self.health_checker = health_checker
        self.restart_policy = restart_policy
        self._next_update_check_at = time.monotonic() + self.config.update_check_interval_seconds
        self._last_circuit_log_at = 0.0

    def run(self) -> None:
        self.logger.info("========== ExpoWatchDog Started ==========")
        try:
            self._initial_update_and_start()
            self._loop()
        except KeyboardInterrupt:
            self.logger.info("ExpoWatchDog interrupted by user.")
        except Exception as exc:
            self.logger.exception("Fatal WatchDog error: %s", exc)
        finally:
            self.logger.info("========== ExpoWatchDog Exiting ==========")

    def _initial_update_and_start(self) -> None:
        self.logger.info("Running initial update check.")
        self.update_manager.check_and_update()
        self._restart_agent("initial startup", count_restart=False)

    def _loop(self) -> None:
        while True:
            try:
                now = time.monotonic()
                if now >= self._next_update_check_at:
                    self._handle_update_check()
                    self._next_update_check_at = time.monotonic() + self.config.update_check_interval_seconds

                if not self.process_manager.is_running():
                    self.logger.warning("ExpoAgent process is not running.")
                    self._restart_agent("process exited")
                elif self.health_checker.is_enabled():
                    if self.health_checker.check():
                        self.restart_policy.record_health_success()
                    elif self.restart_policy.record_health_failure():
                        self.logger.error("Health failure threshold reached. Restarting ExpoAgent.")
                        self.process_manager.stop()
                        self._restart_agent("health check failed")

                time.sleep(self.config.check_interval_seconds)
            except Exception as exc:
                self.logger.exception("WatchDog loop error, continuing: %s", exc)
                time.sleep(self.config.check_interval_seconds)

    def _handle_update_check(self) -> None:
        self.logger.info("Running scheduled update check.")
        result = self.update_manager.check_and_update(stop_agent=self.process_manager.stop)
        self.logger.info("Update check result: %s", result.message)
        if result.updated:
            self._restart_agent("updated to new version")
        elif not self.process_manager.is_running():
            self._restart_agent("agent missing after update check")

    def _restart_agent(self, reason: str, count_restart: bool = True) -> None:
        if not self.restart_policy.can_restart():
            self._wait_for_circuit()

        delay = self._pick_restart_delay_seconds()
        self.logger.info(
            "Restarting ExpoAgent after %ss: reason=%s",
            delay,
            reason,
        )
        time.sleep(delay)
        started = self.process_manager.start()
        self.restart_policy.reset_health_failures()
        if started and count_restart:
            self.restart_policy.record_restart()

    def _pick_restart_delay_seconds(self) -> int:
        low, high = self.config.restart_delay_range_seconds
        if low == high:
            return low
        return random.randint(low, high)

    def _wait_for_circuit(self) -> None:
        remaining = self.restart_policy.seconds_until_retry()
        if remaining <= 0:
            return
        self.logger.error("Circuit breaker pause, sleeping %ss before restart.", remaining)
        time.sleep(remaining)
