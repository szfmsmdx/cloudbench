# CloudBench

本地运行的 OpenAI / Anthropic 兼容接口压测工具。网页服务、管理 API、数据库、压测和测试全部使用 Python。浏览器页面使用原生 HTML/CSS/JavaScript，无构建步骤。

| 路径 | 用途 |
| --- | --- |
| `server.py` | aiohttp 网页服务、管理 API、SQLite 存储、Python 压测进程管理 |
| `public/` | 网页与实时图表 |
| `pybench/` | 压测、数据读取、每秒采样、整场汇总和 CSV 导出 |
| `tests/` | Python 单元测试、API 和端到端测试 |
| `datasets/` | 数据适配说明、token 索引、长度分布与本机负载快照 |
| `data/cloudbench.sqlite` | 本机测试记录 |

## 启动

```powershell
python -m pip install -r requirements.txt
python server.py
```

打开 <http://127.0.0.1:3876>。服务和压测进程使用同一个 Python 解释器。本机已用 Python 3.13 验证。可通过 `CLOUDBENCH_PORT` 修改端口，或通过 `CLOUDBENCH_DATA_DIR` 指定数据库目录。

端点连接：粘贴服务地址或完整接口 URL，API Key 可留空。点击“连接并识别”后先尝试获取模型列表：只有一个模型时自动选用，多个时提示选择，服务未提供列表时提示填写模型名称。随后发送最多 8 个输出 token 的短请求，验证 OpenAI Chat Completions 或 Anthropic Messages 接口，成功后才保存实际请求地址与协议。验证请求不计入压测记录；可能产生少量 API 费用。完整标准接口路径原样验证，自定义路径先原样尝试，再检查常见子路径；不跟随重定向。无法识别时可在高级设置指定格式，此时 URL 必须是完整接口地址。旧端点可点击“重新连接”；首次压测前也会自动验证尚未确认的端点。密钥加密持久化，重启后自动恢复。Anthropic 的消息、工具调用、流式事件和 usage 独立适配；无法无损转换的 reasoning_content 历史仍明确报错。

## API Key 持久化

测速和正确性跑分共用端点凭据。API Key 使用 AES-256-GCM 加密后保存到 SQLite 的 `endpoint_credentials` 表，每次写入生成随机 12 字节 nonce，并绑定端点 ID 和密文版本以校验完整性。API 不返回完整密钥，页面仅显示是否已配置；更新密钥会替换密文，删除端点会删除对应凭据。可用 `DELETE /api/targets/{id}/key` 单独清除凭据。

主密钥是独立的 32 字节文件，不进入数据库。默认首次启动生成 `data/secrets/master.key`；可通过 `CLOUDBENCH_MASTER_KEY_FILE` 指定外部路径。Linux 文件权限必须为 `600`，新建的密钥目录为 `700`；Windows 应限制目录 ACL 为当前运行账号。腾讯云部署使用代码和数据目录之外的 `/home/ubuntu/.config/cloudbench/master.key`，由 systemd 环境变量指定，服务运行期间只需读取。

数据库、SQLite WAL/SHM 及 `*.key` 已加入 `.gitignore`；不能上传 GitHub。备份数据库时需单独安全备份主密钥，不把两者打包公开。主密钥丢失或密文验证失败会阻止启动，不会生成新密钥覆盖已有凭据。只有控制服务账号的进程才能正常解密，但这不防范该账号或主机已被攻陷。以前仅存在旧进程内存中的 API Key 无法从磁盘恢复，需要首次重新设置一次，此后重启自动恢复。

## 正确性跑分：GPQA-Diamond

侧栏“正确性跑分”独立于性能压测，目前只支持 GPQA-Diamond。首次部署先执行：

```powershell
python -m pybench.gpqa
```

从 GPQA 官方仓库固定 revision 下载密码保护的原始数据，校验 198 道题及字段，保存源文件 SHA-256。题库只保存在本机，不加入 Git。问题集遵循上游 CC-BY-4.0，来源为 https://github.com/idavidrein/gpqa 。

选择已有模型端点，每次固定运行全量 198 题，不提供抽样选项。固定 seed 生成题目顺序与选项顺序，默认 16 并发（可配置 1–64），不自动重试。支持现有 OpenAI / Anthropic 端点；可通过 `chat_template_kwargs` 关闭思考（`enable_thinking=false`）或设置推理强度（`reasoning_effort` 1–100，或 low/medium/high/max）。每题默认输出上限 32768 token，可修改；推理模型可能需要更高预算。标准答案不放进请求，只在本地提取最终 `ANSWER: A/B/C/D` 行（兼容 Markdown 加粗）并比对。请求失败、解析失败和截断分别展示，均计为未答对；停止时未完成题目不进入分母。运行中的分数和部分完成结果不能视为全量成绩。

展示正确率、Wilson 95% 区间、usage token 用量、可选价格快照费用，并保存题目、选项映射、回答、推理和源题号。结果存入同一 SQLite 的 `quality_runs`，支持历史回看、停止和 JSON 导出。重启会标记未完成测试为中断，保留已完成题目。此版本为 CloudBench 自定义生成式评分流程（`cloudbench-gpqa-diamond-v1`），不依赖 lm-eval，也不宣称与其默认任务或官方榜单同口径。

## 发压方式

| 模式 | 请求发送规则 |
| --- | --- |
| 同步 | 前一条请求完成后发送下一条；并发为 1。 |
| 异步，QPS > 0 | 按固定间隔计划发送。QPS=5 时每 200 ms 计划发送一条。 |
| 异步，QPS = 0 | 不设发送间隔，尽快全部发起。填写最大并发数时，完成一条补发一条。 |

异步模式最大并发留空时不施加并发限制，对所有数据集一致；填写数值时按该上限执行。QPS仍独立控制到达速率：QPS=0且并发留空时尽快发起本次全部请求/会话；同步模式始终串行。Agent同一会话内部依次执行。数据库与CSV中的concurrency=0表示不限制，历史运行的有限并发记录保持原值。CSV 保留计划时间、实际发起时间和排队延迟，便于检查发压端是否达到目标速率。

性能压测默认勾选“忽略 EOS”，请求体透传 `ignore_eos=true`，输出不会在 EOS 处提前停止，而是按 `max_tokens` 跑满；这样 TPOT 和 output TPS 才是固定输出长度下的可比值。GPQA 质量跑分不使用该参数，仍按模型自然停止。

网页必须填写本次测试条数；从完整池中抽取指定数量，超过可用量会报错，不循环补足。Agent 按会话填写，一次会话会产生多轮 API 请求。直接调用 HTTP API 时请明确传入 `request_count`；接口为兼容旧调用仍保留留空选全量的行为。

## AgentX 回放

在性能测试页选择 AgentX。256K 版（`public:agentx`）与原长版（`public:agentx-ds1017`）分别读取 [256K 轨迹](https://huggingface.co/datasets/semianalysisai/cc-traces-weka-062126-256k)和[完整轨迹](https://huggingface.co/datasets/semianalysisai/cc-traces-weka-062126)。原长版不裁剪输入；模型端点需支持所选会话的长度。

- **条数**按会话树计；**QPS**可选会话树启动或模型请求，0 表示不限到达速率。
- **并发**同时限制活跃会话树和在途模型请求，包括子 Agent。保留分支依赖和原始历史，按轨迹指定的输出长度回放。
- **准备数据**：256K 入口从 `datasets/prepared/agentx/` 读取 `index.dat`、`dataset.dat`、`counts.json` 和 `dependencies.json`。原长版从 `datasets/prepared/agentx-ds1017/` 读取 `index.dat`、`turns.sqlite`、`counts.json`、`dependencies.json`；完整导入后才写入 `ready` 标记。两套回放快照不随仓库发布，也不由 `pybench.prepare` 下载。

API 使用现有的 `POST /api/runs`，以 `dataset_id` 选版本，`agentx_qps_scope=session|request` 指定 QPS 单位，`agentx_request_limit` 可另设模型请求总数上限。

## 数据集

- **LongBench**：本地官方原始集，4,750 条；不使用 LongBench-E。
- **LongBench v2**：本地官方原始集，503 条；按所填模型上下文上限过滤超长样本。
- **LongBench v2（超限截断）**：同样 503 条；超过上下文上限的样本只截断 `context`，问题与选项保留。按 K3 索引预留约 16% tokenizer 差异余量，避免 DeepSeek 分词后超出 1M；结果会记录独立的 `dataset_id`。

另有四套公开负载，准备后可在网页直接选择：

| 数据集 | 回放方式 | 来源 |
| --- | --- | --- |
| SWE-smith trajectories | SWE-agent 多轮轨迹 | [SWE-bench](https://huggingface.co/datasets/SWE-bench/SWE-smith-trajectories) |
| HotpotQA | 问题＋官方 distractor 段落 | [官方主页](https://hotpotqa.github.io/) |
| CRAG | 问题＋清理后的网页检索材料 | [Meta](https://github.com/facebookresearch/CRAG) |
| CRUD-RAG | 中文任务＋关联材料 | [官方仓库](https://github.com/IAAR-Shanghai/CRUD_RAG) |

Open-SWE 已从网页测试选项和 `prepare all` 中移除；已有原始文件、旧结果和显式命令兼容保留，不删减其他数据集。

### 数据准备

在租 GPU 前下载完整原始文件；不调用模型或执行轨迹中的工具命令，也不全量分词、转换 SQLite：

```powershell
python -m pybench.prepare all
# 只下载一套完整来源
python -m pybench.prepare swe-smith
# Hugging Face 无法连接时，使用镜像下载文件
python -m pybench.prepare swe-smith --endpoint https://hf-mirror.com
# 已下载的原始 JSON、JSONL 或 JSONL.bz2
python -m pybench.prepare crag --input path/to/crag.jsonl.bz2
```

创建测试时，按本次条数从完整来源抽取记录，再用原有 Kimi K3 口径进行长度筛选；不预先计算整个数据集。筛选不合格时继续检查其他记录，不重复补足。必要的分词文件首次使用时下载，不加载模型或运行下载的 Python。长度包含正文、历史和工具定义的JSON表示；多轮历史按消息累加参考长度，未应用目标模型聊天模板。实际用量取接口 usage。

`datasets/raw/` 保留完整来源文件和清单。原始文件齐全即可选用，不等待全量转换；Parquet按所选记录所在行组读取，跳过无需发送的大补丁字段。所有选中记录的读取、消息适配和长度检查均在测速计时前完成，发压时使用固定输入。未适配或长度不符的记录不会发送；可用量不足时在发起请求前报错。已完成的旧索引继续兼容，用于保持已有筛选和抽样结果，不自动重建。原始记录和大文件不上传 GitHub。

完整来源针对下列明确分区，不把其他版本或分区混入同一个池：Open-SWE `v1.2/minisweagent`，SWE-smith `default/tool`，HotpotQA `distractor/validation`，CRAG Task 1/2 dev v4，CRUD 官方 `crud_split/split_merged.json` 六类任务。HF 来源使用完整 Parquet 文件清单，下载时记录文件 SHA-256，并通过 Parquet 元数据校验总行数。各来源数量与上游版本见网页及清单，不固定为100。

若服务器无法访问 HF 元数据接口，可在可访问的机器用 `pybench.sources.source_manifest(key)` 保存官方清单，传到服务器后加 `--manifest manifest.json --endpoint https://hf-mirror.com`。文件下载可断点重试；已完成文件会保留。元数据记录来源和许可链接。

### Agent 与 RAG 的统计范围

- Agent 的条数、QPS和并发按**会话**计算，同会话逐轮等待完成；输出吞吐、延迟和进度按实际逐轮请求计算。可设置轮间等待，CSV保留来源ID、会话ID、轮次和结束原因。
- 固定轨迹回放使用原始历史，模型新输出不替换下一轮的原始消息；不执行工具，不把原轨迹的 `resolved` 当成本次任务成功率。缺失工具返回ID的 Open-SWE 记录按原始调用顺序对应；未发布工具定义的轨迹根据调用名称补通用参数定义。
- CRUD 按官方六类任务转换：摘要、续写、纠错及单/双/三文档问答。续写仅提供原始开头；问答保留关联新闻，排除答案与标注推理。
- RAG 只测“给定材料后的生成”，参考答案单独保存，不发给模型；不包含检索、重排或向量库耗时，也未实现答案准确率评分。
- 最短输入可筛选长度档；Agent按可回放末轮长度筛选，保留较短的前置轮以建立缓存。超长后续轮停止回放，不裁剪历史。
- 单次测试不重复抽样，超出当前长度范围可用量时会报错。多场测试仍可能选中相同前缀；热前缀命中率以服务端数据为准。

本地原始文件保存在 `datasets/raw/`。长度索引用 Kimi K3 分词器预先计算，未包括聊天模板；筛选时为模板预留 512 token，并扣除输出上限。实际 token 用量以模型服务返回的 `usage` 为准。长度分布见 [统计表](datasets/length-distribution.md)。

GitHub 仓库包含代码、token 索引和分布统计；原始数据、分词器和本地测试数据库不上传。首次使用请按[统计表中的来源和路径](datasets/length-distribution.md#离线原始文件)准备原始数据。已有 token 索引，运行 CloudBench 无须下载模型或分词器。

## 结果

统计 TTFT、TPOT、ITL、E2E、输出吞吐、请求吞吐、成功率和缓存命中；可选录入 token 单价与 GPU 小时成本。逐请求结果和汇总均可导出 CSV。API Key 加密持久化；测试记录保存在 `data/cloudbench.sqlite`。

ITL 是客户端相邻有效流式输出事件的间隔，按所有成功请求的间隔合并计算 P50/P95/P99；单个事件可包含多个 token。对同一次网络读取中合并到达的事件使用同一接收时间，网络缓冲与客户端调度可能影响结果。ITL 采集精度为 0.001 ms，展示和导出保留两位小数；无足够输出事件的请求不提供 ITL，旧记录不会补算。TPOT 则按每个请求的 `(E2E - TTFT) / (输出 token 数 - 1)` 计算，二者口径不同。

单请求超时可配置1–7200秒，网页默认900秒，API未填写时保持120秒。数据集用于性能负载，不计算官方任务准确率；输出长度由模型实际生成结果决定。

结果页每秒记录并绘制请求发起/成功/失败速率、usage 上报的输出吞吐、在途请求数和窗口内完成请求的 TTFT p50/p95。末尾不足 1 秒时与前一窗口合并计算速率，实际窗口时长一并保存。曲线保存在 SQLite 中，可在历史记录回看，或导出时间序列 CSV。没有 token usage 时输出吞吐显示未知；流式片段/s 单独统计，不当作 token/s。

### vLLM 分层缓存统计

在 `data/dedicated-vllm-metrics.json` 中为专供 CloudBench 测试的模型端点配置 `/metrics`，键为 CloudBench 端点 ID：`{"<端点 ID>":{"url":"http://127.0.0.1:28119/metrics","ranks":8}}`。计数按模型和 engine 取每轮起止差，不与其他流量共用端点。

- vLLM 同时提供 GPU 和 `source="host"` 计数时，现有「缓存命中」显示两层合计命中率，卡片下方显示各层命中 token 数。分母只用 GPU 查询数，外部查询是本地未命中的子集。
- 汇总 CSV 导出各层计数、查询数和统计来源。缺字段或计数重置时，对应数据留空；实际零命中写 `0`。不提供分层计数的端点继续按原有 usage 口径统计。

## 跨区直连

CloudBench 和推理节点分属两地时，可以用 [TLS 转发脚本](tools/tls-link.py)，让每条并发 HTTP 连接各走一条 TCP。SSH 只用于启动进程和传文件，不转发压测流量。

1. 在 CloudBench 主机运行 `python3 tools/tls-link.py init <证书目录>`（需要 OpenSSL）。只把生成的 `pod/` 目录通过 SSH 传给模型节点；`cloud/` 留在 CloudBench 主机。
2. Lium 租机时映射 `22,8443`。模型监听节点本机 `127.0.0.1:8000`；在节点运行 `python3 tls-link.py pod <pod 证书目录>`。
3. CloudBench 主机运行 `python3 tools/tls-link.py cloud <cloud 证书目录> <Lium IP> <8443 对应的公网端口>`。模型端点填 `http://127.0.0.1:28118/v1/chat/completions`。

正式压测前先发几条并发长请求。结束后停两端进程，不把本轮生成的证书和密钥归档。

## 验证

```powershell
python -m unittest discover -s tests -v
```
