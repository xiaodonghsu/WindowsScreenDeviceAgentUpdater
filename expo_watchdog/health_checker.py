import requests

from .config import WatchDogConfig


class HealthChecker:
    def __init__(self, config: WatchDogConfig, logger):
        self.config = config
        self.logger = logger

    def is_enabled(self) -> bool:
        return bool(self.config.health_url)

    def check(self) -> bool:
        if not self.is_enabled():
            return True
        try:
            response = requests.get(
                self.config.health_url,
                timeout=self.config.health_timeout_seconds,
            )
            if response.status_code < 200 or response.status_code >= 300:
                self.logger.warning("Health check failed: status_code=%s", response.status_code)
                return False
            content_type = response.headers.get("content-type", "")
            if "json" in content_type.lower():
                payload = response.json()
                if isinstance(payload, dict) and payload.get("status") not in {None, "ok"}:
                    self.logger.warning("Health check failed: payload=%s", payload)
                    return False
            return True
        except Exception as exc:
            self.logger.warning("Health check failed: %s", exc)
            return False
