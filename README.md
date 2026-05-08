# ExpoWatchDog

常驻守护 `ExpoAgent.exe`，负责启动、更新、health 检查、异常恢复和日志记录。

## 编译成 Windows console 程序

```bash
uv run pyinstaller --version-file version-info --onefile --icon favicon.ico --name ExpoWatchDog main.py
```

或使用现有 spec：

```bash
uv run pyinstaller ExpoAgentUpdater.spec
```

## 运行

```bash
ExpoWatchDog.exe --config config.yaml
ExpoWatchDog.exe --config config.yaml --debug
```

旧的 updater 参数仍可覆盖配置，例如 `--repo`、`--agent`、`--asset`、`--download-backup-base`。

下载后的版本文件固定保存在 `ExpoAgent.exe` 同级目录下的版本号目录中，例如 `1.0.0.10/ExpoAgent.exe`。

`restart_delay_seconds` 支持固定秒数或随机范围，例如 `5-20`，用于避免多台终端首次启动时同时争抢服务。
