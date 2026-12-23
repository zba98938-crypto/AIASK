# launchd 模板

以下命令从项目根目录运行，只在新目录中生成两份待审查的 plist。运行目录和日志目录不会自动创建。替换示例中的解释器与运行目录。解释器路径保留虚拟环境的符号链接。`--runtime` 和 `--output` 的相对路径按项目根解析，渲染前会检查两个任务的日志路径。

```sh
PY=/opt/miniconda3/envs/aiask/bin/python
mkdir -p "$PWD/.aiask-local/tmp"
REVIEW="$(mktemp -d "$PWD/.aiask-local/tmp/launchd.XXXXXXXX")"
"$PY" deploy/launchd/render.py --project "$PWD" --python "$PY" \
  --runtime "$PWD/.aiask-local/runtime" --output "$REVIEW"
plutil -lint "$REVIEW"/*.plist
```

检查 `ProgramArguments`、工作目录、日志目录、环境文件、启动窗口及已有进程。模板启用 KeepAlive，载入后可能立即启动 supervisor 和 sidecars，写入正式数据库或调用模型。渲染不会安装、载入或启用任务。实际部署须另行获得操作者授权。

经确认部署的实例可以用 `launchctl bootout` 退出。停止后同时核实子进程、心跳和有效状态。
