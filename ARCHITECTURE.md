# 性能测试是怎么跑的

浏览器提交测试后可以关闭；控制台进程保存记录，独立的 Python worker 向模型发请求。两者的边界是 stdin/stdout，不是数据库。

```text
浏览器 ── POST /api/runs ──▶ web/app → admission：占用运行名额、校验配置、选择负载
                                 │
                             supervisor ── stdin：配置；关闭表示停止新发 ──▶ runner
                                 ▲                                        │
                                 │                             execution → replay
                                 │                                        │
                                 │                                measurement ⇄ 模型
                                 └──── stdout：采样、请求结果、停止与完成事件 ────┘
                                 │
                                 ▼
浏览器 ◀── 进度 / 结果 / CSV ── reports ◀── storage（SQLite）
```

GPQA 和性能测试共用端点凭据和同一个运行名额。GPQA 由控制台中的异步任务执行，不经过性能 worker，逐题结果单独保存。

## 按改动找入口

| 要改什么 | 从哪里看 |
| --- | --- |
| 端点识别、协议或首输出判定 | [connection.py](pybench/connection.py) 探测接口；[protocols.py](pybench/protocols.py) 组装请求；[measurement.py](pybench/measurement.py) 读取响应流。 |
| 数据集和输入 | [workloads/](pybench/workloads/) 管目录、抽样和旧快照；[datasets.py](pybench/datasets.py) 读 LongBench；[agentx_dataset.py](pybench/agentx_dataset.py) 读会话树。 |
| 到达率、并发、停止 | [request_limiter.py](pybench/request_limiter.py) 调度发压；[run_window.py](pybench/run_window.py) 关停新发、等待在途；[replay.py](pybench/replay.py) 串起会话，分支依赖在 [trajectory.py](pybench/trajectory.py)。 |
| 指标和导出 | [telemetry.py](pybench/telemetry.py) 产生时间序列；[progress.py](pybench/progress.py) 汇总计数及吞吐；[results.py](pybench/results.py) 计算整场分位数、生成 CSV。计算口径见 [DESIGN.md](DESIGN.md)。 |
| 正确性跑分 | [quality.py](pybench/quality.py) 调度和保存每题结果；[gpqa.py](pybench/gpqa.py) 准备题目、判分和汇总。 |
| 网页 | [app.js](public/app.js) 装配页面并共享服务端目录；表单、进度轮询、图表和 GPQA 各有自己的模块。[styles.css](public/styles.css) 按基础样式、页面、断点载入样式表。 |
