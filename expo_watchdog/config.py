import argparse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class WatchDogConfig:
    agent_path: str = "ExpoAgent.exe"
    agent_args: list[str] = field(default_factory=list)
    working_dir: str = ""
    health_url: str = ""
    health_timeout_seconds: int = 5
    check_interval_seconds: int = 10
    max_consecutive_health_failures: int = 3
    restart_delay_seconds: int | str | list[int] = "5-20"
    max_restarts: int = 5
    restart_window_seconds: int = 300
    circuit_break_seconds: int = 300
    update_check_interval_seconds: int = 3600
    update_source: str = "github"
    github_repo: str = "xiaodonghsu/WindowsScreenDeviceAgent"
    release_url: str = ""
    download_backup_base: str = "http://192.168.4.244/download/agent"
    asset_names: list[str] = field(default_factory=lambda: ["ExpoAgent.exe", "ExpoAgent.zip"])
    log_dir: str = "logs"
    timeout_seconds: int = 8
    download_timeout_seconds: int = 25

    @property
    def base_dir(self) -> Path:
        if self.working_dir:
            return Path(self.working_dir).expanduser().resolve()
        return Path.cwd()

    @property
    def resolved_agent_path(self) -> Path:
        path = Path(self.agent_path).expanduser()
        if path.is_absolute():
            return path
        return self.base_dir / path

    @property
    def resolved_log_dir(self) -> Path:
        path = Path(self.log_dir).expanduser()
        if path.is_absolute():
            return path
        return self.base_dir / path

    @property
    def restart_delay_range_seconds(self) -> tuple[int, int]:
        value = self.restart_delay_seconds
        if isinstance(value, list):
            if len(value) != 2:
                raise ValueError("restart_delay_seconds list must contain exactly two numbers")
            low, high = int(value[0]), int(value[1])
        elif isinstance(value, str) and "-" in value:
            low_text, high_text = value.split("-", 1)
            low, high = int(low_text.strip()), int(high_text.strip())
        else:
            low = high = int(value)

        if low < 0 or high < 0:
            raise ValueError("restart_delay_seconds cannot be negative")
        if low > high:
            low, high = high, low
        return low, high


def _parse_scalar(value: str) -> Any:
    value = value.strip()
    if value == "":
        return ""
    if value.lower() in {"true", "false"}:
        return value.lower() == "true"
    if value.startswith("[") and value.endswith("]"):
        body = value[1:-1].strip()
        if not body:
            return []
        return [_parse_scalar(part) for part in body.split(",")]
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    try:
        return int(value)
    except ValueError:
        return value


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        import yaml

        with path.open("r", encoding="utf-8") as f:
            loaded = yaml.safe_load(f) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"Config root must be a mapping: {path}")
        return loaded
    except ImportError:
        data: dict[str, Any] = {}
        current_key: str | None = None
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.split("#", 1)[0].rstrip()
            if not line.strip():
                continue
            if line.startswith("  - ") and current_key:
                data.setdefault(current_key, []).append(_parse_scalar(line[4:]))
                continue
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            key = key.strip()
            value = value.strip()
            current_key = key
            data[key] = [] if value == "" else _parse_scalar(value)
        return data


def _coerce_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return [str(value)]


def _apply_mapping(config: WatchDogConfig, data: dict[str, Any]) -> WatchDogConfig:
    aliases = {
        "repo": "github_repo",
        "agent": "agent_path",
        "asset": "asset_names",
        "assets": "asset_names",
        "download_timeout": "download_timeout_seconds",
        "timeout": "timeout_seconds",
    }
    field_names = set(WatchDogConfig.__dataclass_fields__.keys())
    for raw_key, value in data.items():
        key = aliases.get(raw_key, raw_key)
        if key not in field_names:
            continue
        if key in {"agent_args", "asset_names"}:
            value = _coerce_list(value)
        setattr(config, key, value)
    return config


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ExpoWatchDog")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--debug", action="store_true", help="Enable verbose logs")

    # Backward-compatible ExpoUpdater flags.
    parser.add_argument("--repo", help="GitHub repo in form owner/name")
    parser.add_argument("--download-backup-base", help="Local backup download base")
    parser.add_argument("--agent", help="ExpoAgent exe filename/path")
    parser.add_argument("--asset", action="append", help="Preferred asset name; can be used multiple times")
    parser.add_argument("--timeout", type=int, help="GitHub API timeout seconds")
    parser.add_argument("--download-timeout", type=int, help="Download timeout seconds")
    return parser.parse_args(argv)


def load_config(args: argparse.Namespace) -> WatchDogConfig:
    config_path = Path(args.config).expanduser()
    config = _apply_mapping(WatchDogConfig(), _load_yaml(config_path))

    cli_values: dict[str, Any] = {}
    if args.repo:
        cli_values["github_repo"] = args.repo
    if args.download_backup_base:
        cli_values["download_backup_base"] = args.download_backup_base
    if args.agent:
        cli_values["agent_path"] = args.agent
    if args.asset:
        cli_values["asset_names"] = args.asset
    if args.timeout is not None:
        cli_values["timeout_seconds"] = args.timeout
    if args.download_timeout is not None:
        cli_values["download_timeout_seconds"] = args.download_timeout
    return _apply_mapping(config, cli_values)
