# 开发与测试

在仓库根目录运行测试。Python 依赖以 `pyproject.toml` 为准，前端行为测试使用 Node.js 自带测试运行器。

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e . pytest
python -m pytest tests -q
```

## 测试范围

用例在临时数据库和模拟连接上验证事件收敛、恢复证据、检查调度、通知发件箱、
账号组与 SSH 凭据保护、鉴权与消息入口解析，不向生产主机执行命令。

```bash
# 核心回归（示例）
python -m pytest tests/test_monitor.py tests/test_checks.py tests/test_check_recovery.py \
  tests/test_p1_episode_unify.py tests/test_recovery_evidence.py tests/test_notify_channels.py -q
```

前端 DOM 行为测试为 `tests/*.cjs`，用 Node 运行：

```bash
node tests/test_connections_ui.cjs
```

## 约定

- 测试不得依赖开发机上的真实主机、真实密钥或外网服务。
- 临时数据库通过 `ayana.db.Database(":memory:")` 或临时目录创建。
- 涉及时间的用例使用可控时钟或打桩，不依赖真实等待。
