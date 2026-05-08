from .config import load_config, parse_args
from .health_checker import HealthChecker
from .logger import setup_logging
from .process_manager import ProcessManager
from .restart_policy import RestartPolicy
from .update_manager import UpdateManager
from .watchdog import WatchDogService


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    config = load_config(args)
    logger = setup_logging(config.resolved_log_dir, debug=args.debug)

    logger.debug("Loaded config: %s", config)
    update_manager = UpdateManager(config, logger)
    process_manager = ProcessManager(config, logger)
    health_checker = HealthChecker(config, logger)
    restart_policy = RestartPolicy(config, logger)

    service = WatchDogService(
        config,
        logger,
        update_manager,
        process_manager,
        health_checker,
        restart_policy,
    )
    service.run()


if __name__ == "__main__":
    main()
