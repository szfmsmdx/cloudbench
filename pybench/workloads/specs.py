"""Public workload IDs, source information and legacy snapshot paths."""
import json
from pathlib import Path

CATALOG = {
    "agentx": {"name": "AgentX 062126 / 256K", "category": "agent", "source": "https://huggingface.co/datasets/semianalysisai/cc-traces-weka-062126-256k", "description": "Agent 会话树；按轨迹逐轮输出并保留分支依赖。"},
    "open-swe": {"name": "Open-SWE-Traces", "category": "agent", "source": "https://huggingface.co/datasets/nvidia/Open-SWE-Traces", "description": "编码 Agent 固定轨迹；保留工具定义和逐轮历史，仅测性能。"},
    "swe-smith": {"name": "SWE-smith trajectories", "category": "agent", "source": "https://huggingface.co/datasets/SWE-bench/SWE-smith-trajectories", "description": "SWE-agent 编码轨迹；逐会话顺序回放。"},
    "hotpotqa": {"name": "HotpotQA", "category": "rag", "source": "https://hotpotqa.github.io/", "description": "问题＋官方 distractor 上下文；包含干扰段落。"},
    "crag": {"name": "CRAG", "category": "rag", "source": "https://github.com/facebookresearch/CRAG", "description": "问题＋清理后的网页检索材料；不包含在线检索耗时。"},
    "crud-rag": {"name": "CRUD-RAG", "category": "rag", "source": "https://github.com/IAAR-Shanghai/CRUD_RAG", "description": "中文任务＋原始关联文档；保留任务类型与参考答案。"},
}


AGENTX_FULL = 'agentx-ds1017'
CATALOG[AGENTX_FULL] = dict(CATALOG['agentx'], name='AgentX 062126 / Flash-1017 (full)',
                           source='https://huggingface.co/datasets/semianalysisai/cc-traces-weka-062126')


def snapshot(root: Path, key: str):
    if key not in CATALOG:
        raise ValueError("未知公开数据集")
    base = root / "datasets" / "prepared" / key
    meta = base.with_suffix(".meta.json")
    info = json.loads(meta.read_text(encoding="utf-8")) if meta.is_file() else {}
    compact = info.get("format") == "indexed-raw-v1"
    return base.with_suffix(".sqlite3" if compact else ".jsonl"), meta, info


def paths(root: Path, key: str) -> tuple[Path, Path]:
    data, meta, _ = snapshot(root, key)
    return data, meta
