# CloudBench

CloudBench 在本机向 OpenAI Chat Completions 或 Anthropic Messages 兼容端点发送真实请求。用性能测试看流式延迟、吞吐和缓存命中，用 GPQA-Diamond 看模型答对了多少题。两者共用端点和价格目录，一次只运行一场。

## 启动

在仓库根目录运行（已用 Python 3.13 验证）：

```sh
python -m pip install -r requirements.txt
python server.py
```

打开 <http://127.0.0.1:3876>。Windows 上如果 `python` 跳转到 Microsoft Store，可将命令中的 `python` 换为 `py -3.13`。网页无需 Node 或前端构建。服务默认只监听本机；端口可用 `CLOUDBENCH_PORT` 修改。

## 跑通第一场性能测试

1. 在「模型端点」粘贴服务地址，例如 `http://127.0.0.1:8000`。服务需要鉴权时再填 API Key，点击「连接并识别」。如有多个模型，选一个；没有模型列表时，填写部署时的模型名。使用自定义协议路径时，可在高级设置中指定协议和完整接口地址。连接验证会发送短请求，可能计费，但不计入测试。
2. 准备一套[工作负载](#数据准备)。例如在仓库根目录运行 `python -m pybench.prepare hotpotqa`，然后刷新页面。
3. 在「创建测试」选端点和 HotpotQA，按模型实际能力填写上下文上限，测试条数先填 **2**，选择「同步串行」，点击「运行测试」。先确认响应成功、端点返回了所需的用量，再扩大规模。单条试发可在当前结果页查看和导出，不列入测试记录。
4. 在「测试记录」点一条运行，会打开这次测试的独立报告；刷新或分享当前链接都能回到同一场。汇总、时间曲线和逐请求明细都可导出 CSV。要估算 token 费用，先在「价格目录」录入每百万 token 的单价，再在创建测试时选取价格版本；自建服务的 GPU 卡时成本可单独填写。

### 发压与停止

| 模式 | 发送规则 |
| --- | --- |
| 同步串行 | 完成当前请求或会话后再开始下一条。 |
| 异步，QPS > 0 | 按固定间隔计划发送。例如 5 QPS 每 200 ms 计划一条；达到并发上限时等待。 |
| 异步，QPS = 0 | 不设到达间隔；有并发上限时，完成一条补一条，留空则不限。 |

普通多轮 Agent 的条数、QPS 和并发按会话计算；吞吐和延迟按实际模型请求计算。网页必须填写条数，同一场不重复抽样，筛选后数量不足会在发压前报错。直接调用 API 时也建议显式填写条数：旧接口省略时会选全量。

「停止新发请求」不再提交新请求，包括会话的后续轮次，已发的继续等待，默认最多 120 秒（`drain_timeout_s`）。设置发压时长（`duration_s`）后，到点也按这个方式收尾；「立即终止」则不等在途请求完成。API 分别为 `POST /api/runs/{id}/stop` 和 `POST /api/runs/{id}/cancel`。

### 怎么读结果

- **延迟**：看用户等待，用客户端首段延迟（TTFT）；看解码，用专用引擎 TPOT（请求均值）。独占 vLLM 或 SGLang 时可勾选「采集引擎 TPOT」，同源 `/metrics` 不可读或用量不匹配时显示未采集。客户端输出间隔只算首段到末段，末段后的协议收尾单列。ITL 统计流式片段间隔，一个片段可含多个 token。
- **吞吐**：成功请求的输出 token 总数除以整场耗时，含收尾。只要有成功请求没上报输出用量，整场输出吞吐就显示未知，不用流式片段数代替。
- **定长输出**：OpenAI 兼容协议可以发送 `ignore_eos=true`，但实际是否跑满要看端点返回的用量。Anthropic 不转发该扩展。
- **缓存**：普通端点按 API 上报统计。专用 vLLM 实例可另接 `/metrics`，按起止计数差看 GPU / host 缓存；不要与其他流量共用实例。接法与各项指标的计算见[测试与指标口径](DESIGN.md)。

## 数据准备

仓库不含原始负载。只准备这次要用的数据集：

| 工作负载 | 准备方法 | 测什么 |
| --- | --- | --- |
| LongBench（4,750 条，不含 LongBench-E）、LongBench v2（503 条） | 按[文件来源和目标路径](datasets/length-distribution.md#离线原始文件)放好原始数据；长度索引已随仓库提供。 | 长上下文生成。v2 默认筛掉超长样本；选「超限截断」才缩短上下文，保留问题与选项。 |
| HotpotQA、CRAG、CRUD-RAG | `python -m pybench.prepare hotpotqa`；另两套分别用 `crag`、`crud-rag`。 | 只测给定材料后的生成，不包含检索或重排，不评答案准确率。 |
| SWE-smith | `python -m pybench.prepare swe-smith` | 按原始消息历史回放多轮会话，不执行工具，也不评任务是否完成。 |
| AgentX | 需要单独准备回放快照，见下节。 | 按会话树回放，包括子 Agent 的分支和等待。 |

`python -m pybench.prepare all` 下载上表中 SWE-smith 和三套 RAG 的完整来源分区，不包含 LongBench、AgentX 或 GPQA。原始文件放在 `datasets/raw/`，选样和长度筛选在测速前完成。首次按需处理原始记录时会下载 Kimi K3 分词文件，无需下载模型权重。要导入已有源文件或指定镜像，见 `python -m pybench.prepare --help` 和[数据说明](datasets/README.md)。

### AgentX 回放

选择 [256K 轨迹](https://huggingface.co/datasets/semianalysisai/cc-traces-weka-062126-256k)（`public:agentx`）或[原长轨迹](https://huggingface.co/datasets/semianalysisai/cc-traces-weka-062126)（`public:agentx-ds1017`）。两者都要求支持 `ignore_eos` 的 OpenAI 兼容端点，上下文上限至少 256K、最短输入为 0。原长版不裁剪，模型还须容纳所选会话。每轮的输出上限取自轨迹。

将已有快照放到 `datasets/prepared/` 下的对应目录。两版都需要 `index.dat`、`counts.json`、`dependencies.json`；`agentx/` 还需 `dataset.dat`，`agentx-ds1017/` 还需 `turns.sqlite` 以及完整导入后生成的 `ready` 标记。

API 提交到 `POST /api/runs`。用 `session_count` 选会话树数，`agentx_qps_scope=session|request` 选 QPS 单位，`max_active_sessions` 与 `max_inflight_requests` 分别限活跃树数和在途模型请求数。旧调用中的 `concurrency` 同时限制两层。旧字段 `request_count` 在提交时是树数，在返回值中是计划请求数；新调用读取 `planned_requests`，不要用它指定树数。

## 正确性跑分：GPQA-Diamond

首次使用先在仓库根目录运行 `python -m pybench.gpqa`，从[官方 GPQA 仓库](https://github.com/idavidrein/gpqa)的固定版本准备 198 道题（CC BY 4.0）。在「正确性跑分」选择端点后启动。每次按 seed 打乱题目和选项，跑全量，不自动重试。网页默认并发 16、每题最多 32,768 个输出 token；直接调用 `POST /api/quality` 省略这两项时分别为 1 和 8,192。

标准答案不随请求发送。新跑分从最后一个非空行提取 `ANSWER: A`（A–D）并在本地判分。请求失败、无有效答案或输出被截断都算错。提前停止时，只按已完成题目算**阶段正确率**。可在本页查看逐题回答并导出 JSON；用量上报不全时，报告区分已上报小计与未知总量。

## 数据与密钥

默认数据库是 `data/cloudbench.sqlite`，可用 `CLOUDBENCH_DATA_DIR` 更换数据目录。端点 API Key 用 AES-256-GCM 加密保存，测速与跑分共用。主密钥默认在数据目录的 `secrets/master.key`；设置 `CLOUDBENCH_MASTER_KEY_FILE` 可放到数据库之外。

备份或迁移时，**安全备份数据库，并单独保存原主密钥**。已有加密凭据时，主密钥丢失或不匹配会阻止启动。Linux 上密钥权限用 `600`，Windows 上只授权服务账号访问；数据库、密钥和题库不要提交到 Git。

### 跨区直连

CloudBench 和模型分处两地时，可用[双向 TLS 转发脚本](tools/tls-link.py)。每个并发连接使用独立 TCP 连接，SSH 只传文件、启动进程。

1. 在 CloudBench 主机运行 `python3 tools/tls-link.py init <证书目录>`（需 OpenSSL），把 `pod/` 和脚本复制到模型节点；`cloud/` 留在原机。
2. 在 Lium 映射 22、8443 端口，模型监听 `127.0.0.1:8000`。在模型节点运行 `python3 tls-link.py pod <pod 证书目录>`。
3. 在 CloudBench 主机运行 `python3 tools/tls-link.py cloud <cloud 证书目录> <Lium IP> <8443 对应的公网端口>`，将模型端点设为 `http://127.0.0.1:28118/v1/chat/completions`。先用少量并发请求验证；测试后停止两端转发，不归档临时密钥。

## AgentX Harness

在侧栏打开「AgentX 测试」，选择已连接的 OpenAI Chat Completions 端点。填模型的 Hugging Face tokenizer、轨迹版本和活跃会话树数。流程试跑最多取 8 条轨迹；正式回放按分钟或小时运行，预热和排空不计入发压时长。旧 AgentX 仍从原来的性能测试入口运行。

部署需要真实回放的实例时，用 Python 3.11–3.13 启动：

```sh
python server.py --with-agentx
```

启动器按 [requirements-agentx.txt](requirements-agentx.txt) 安装到独立的 `.venv-agentx`，并检查 `agentx --version`。版本匹配就直接复用。已有独立环境时，把 `CLOUDBENCH_AGENTX_BIN` 指向它的 `agentx`；带开关启动时只校验版本，不改那个环境。不带开关启动不会安装 Harness。

模型端点需要支持流式输出、最终 usage 和 `ignore_eos`。不加载 tokenizer 仓库的自定义代码。

Harness 默认抓取推理端点同源的 `/metrics`。经路由器发压时，在「回放与指标采集设置」逐行填写 worker 的 HTTP(S) 指标地址；填写后摘要只统计指定地址，避免重复统计路由器的汇总。只用专用测试端点，避免别的请求混入服务端计数。

结果页分开显示预热与正式阶段的缓存摘要，延迟表显示正式阶段的分位数与样本数。可下载 Harness 汇总、逐请求记录、服务端原始采样、按阶段整理的缓存时间序列和日志。[指标口径](DESIGN.md#agentx-harness)。

「停止测试」请求 Harness 中断并导出可用结果；30 秒内仍未退出时清理进程组。停止的结果不作正式成绩。产物保存在 CloudBench 数据目录的 `agentx-harness/`；普通性能查询和导出不混入这类记录。

### 在另一台 CloudBench 查看已完成的回放

1. 在源实例打开已完成的 AgentX 记录，点「下载导入包」。
2. 在目标实例打开「AgentX 测试」，点页首的「导入记录」，选择 ZIP。导入后会打开原结果，保留 Run ID、指标和已附带的产物。同一 Run ID 不覆盖，不连接原模型端点，也不需要安装 Harness。

从已有归档恢复时，把 CloudBench 记录 JSON（`GET /api/agentx/{id}` 的响应，命名 `formal-result.json`）放在 ZIP 根目录。可一并放入 `profile_export_aiperf.json`、`profile_export.jsonl`、`server_metrics_export.jsonl`、`cloudbench_cache_timeline.json`、`harness.log`；不需要附带数据库、权重或其他部署日志。每包最多 1 GiB，解包后最多 4 GiB。使用反向代理时，往 `/api/agentx/import` 上传大文件还需要代理允许相应的请求体大小和超时。

## 验证

```sh
python -m unittest discover -s tests -v
```

网页的交互回归使用本地模拟 API，不需要模型。有 Node 的开发环境可在仓库根目录运行：

```sh
npm install --no-save --package-lock=false playwright
npx playwright install chromium
node tools/check-ui.cjs
node tools/check-agentx-ui.cjs
```

如果已安装 Edge，可跳过浏览器下载，在 PowerShell 设置 `$env:PLAYWRIGHT_CHANNEL = "msedge"` 后运行最后一条命令。代码入口见[模块导览](ARCHITECTURE.md)，改动约定见[维护指南](AGENTS.md)。
