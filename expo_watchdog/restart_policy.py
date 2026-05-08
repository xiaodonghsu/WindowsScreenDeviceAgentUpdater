import time
from collections import deque

from .config import WatchDogConfig


class RestartPolicy:
    def __init__(self, config: WatchDogConfig, logger):
        self.config = config
        self.logger = logger
        self.consecutive_health_failures = 0
        self.restart_times: deque[float] = deque()
        self.circuit_until = 0.0

    def record_health_success(self) -> None:
        if self.consecutive_health_failures:
            self.logger.info("Health check recovered.")
        self.consecutive_health_failures = 0

    def record_health_failure(self) -> bool:
        self.consecutive_health_failures += 1
        self.logger.warning(
            "Health check failure count: %s/%s",
            self.consecutive_health_failures,
            self.config.max_consecutive_health_failures,
        )
        return self.consecutive_health_failures >= self.config.max_consecutive_health_failures

    def reset_health_failures(self) -> None:
        self.consecutive_health_failures = 0

    def can_restart(self) -> bool:
        now = time.time()
        if now < self.circuit_until:
            remaining = int(self.circuit_until - now)
            self.logger.error("Restart circuit breaker active, pause remaining=%ss", remaining)
            return False
        self._prune(now)
        return True

    def record_restart(self) -> None:
        now = time.time()
        self._prune(now)
        self.restart_times.append(now)
        if len(self.restart_times) > self.config.max_restarts:
            self.circuit_until = now + self.config.circuit_break_seconds
            self.restart_times.clear()
            self.logger.error(
                "Restart frequency exceeded: max_restarts=%s window=%ss. Circuit breaker for %ss.",
                self.config.max_restarts,
                self.config.restart_window_seconds,
                self.config.circuit_break_seconds,
            )

    def seconds_until_retry(self) -> int:
        now = time.time()
        if now >= self.circuit_until:
            return 0
        return max(1, int(self.circuit_until - now))

    def _prune(self, now: float) -> None:
        cutoff = now - self.config.restart_window_seconds
        while self.restart_times and self.restart_times[0] < cutoff:
            self.restart_times.popleft()
