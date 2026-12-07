# CloudBench 维护指南

先跑起来看 [README](README.md)。找代码看[模块导览](ARCHITECTURE.md)；改统计或发压行为前，对照[指标与运行口径](DESIGN.md)。

## 部署 AgentX

- 预览页面、跑模拟测试或部署不需要 AgentX 的实例时，按普通方式启动，不安装 Harness。
- 部署需要真实回放的实例时，用 Python 3.11–3.13 执行 `python server.py --with-agentx`。启动器按 [requirements-agentx.txt](requirements-agentx.txt) 在独立环境安装并校验 Harness；不把它加入主依赖。已有独立环境时，按 [README](README.md#agentx-harness) 配置 `CLOUDBENCH_AGENTX_BIN`。

## 改动边界

- HTTP 层负责校验、运行名额和持久化；worker 只发请求、计时、报告事件。不要让 worker 直接写 SQLite，也不要在浏览器重新计算后端指标。
- 保留已有 API、数据集 ID、SQLite 记录和 CSV 列的含义。新增字段时，旧记录没有观测值就留空；实测为零才填 `0`。改计时窗口、分母或汇总字段时，同步更新代码、测试和指标说明。
- 网页沿用原生 ES 模块和共享样式，不需要前端构建。表单和轮询状态放在所属页面；颜色、焦点、分区和窄屏布局复用 [public/styles/](public/styles/)。
- 测试用临时数据目录和本地模拟端点，不使用已保存的 API Key，也不对用户端点发压。不要提交运行数据库、主密钥、原始数据或本地快照。

## 验证

在仓库根目录运行 `python -m unittest discover -s tests -v`。优先用能经过改动边界的用例定位问题：

| 改动 | 对应测试 |
| --- | --- |
| 协议、流式完成条件、用量 | [test_measurement_contract.py](tests/test_measurement_contract.py)、[test_protocols.py](tests/test_protocols.py) |
| 停止、排空、立即终止 | [test_run_control.py](tests/test_run_control.py) |
| 进度游标、导出、旧库升级 | [test_reporting_api.py](tests/test_reporting_api.py)、[test_legacy_store.py](tests/test_legacy_store.py) |
| 数据集抽样、GPQA | [test_dataset_selection.py](tests/test_dataset_selection.py)、[test_quality.py](tests/test_quality.py) |

改网页交互时，按 [README 的验证步骤](README.md#验证)运行浏览器回归；用桌面和窄屏检查所改页面的空状态、有数据状态和键盘操作。
