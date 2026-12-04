# 负载来源与抽样

选数据集和准备命令见 [README：数据准备](../README.md#数据准备)。如果要复现实验，应同时记录来源分区和筛选条件；同名数据集的不同分区不能直接比较。

| 数据集 | CloudBench 使用的来源 |
| --- | --- |
| LongBench、LongBench v2 | 基础版（排除 LongBench-E）、v2 官方数据。见[离线路径与长度分布](length-distribution.md)。 |
| SWE-smith | `SWE-bench/SWE-smith-trajectories` 的 `default/tool`。 |
| HotpotQA | `hotpotqa/hotpot_qa` 的 `distractor/validation`。 |
| CRAG | Task 1/2 dev v4，共享一个来源文件。 |
| CRUD-RAG | `crud_split/split_merged.json` 的摘要、续写、纠错及单/双/三文档问答。 |
| AgentX | 256K 和原长版使用不同的[轨迹与快照格式](../README.md#agentx-回放)。 |

Open-SWE 的 `v1.2/minisweagent` 分区仍可用显式命令准备；它不在网页选项和 `prepare all` 的范围内。

## 原始记录数不等于本场可用数

SWE-smith 和三套 RAG 负载的原始文件及 `source-manifest.json` 位于 `datasets/raw/<数据集>/`。目录中的数量是**来源记录数**。创建测试时才按 seed 选取候选，适配消息并用 Kimi K3 参考长度筛选。数量不足时，测试报错，不重复抽样。参考长度只用于筛选，实际 token 用量看端点返回的 usage。

SWE-smith 的一条是一个会话，可以包含多次模型请求。筛选时保留可回放前缀和所需的前置轮次；模型新生成的回答不替换下一轮的原始历史。RAG 的一条是一组问题与材料，参考答案不随请求发送。

已有的完整 `datasets/prepared/<数据集>.sqlite3` 或旧 JSONL 快照及其 `.meta.json` 继续可用，不必重建。旧索引的 `item_count` 是已适配的样本或会话数，`request_total` 是轮次数；不能用后者当会话数。
