"""Reference token counts for selecting workload inputs, never server usage."""
import ast
import hashlib
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any


def open_url(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "CloudBench/1.0"}), timeout=120)


class Counter:
    def __init__(self, root: Path, tokenizer: str):
        import tiktoken
        if tokenizer == "kimi-k3":
            directory = root / "datasets" / "tokenizers" / "kimi-k3"
            directory.mkdir(parents=True, exist_ok=True)
            for filename in ("tiktoken.model", "tokenization_kimi.py"):
                dest = directory / filename
                if not dest.is_file():
                    with open_url(f"https://huggingface.co/moonshotai/Kimi-K3/resolve/main/{filename}") as response:
                        dest.write_bytes(response.read())
            # Read literal regex fragments; never import/execute downloaded Python.
            tree = ast.parse((directory / "tokenization_kimi.py").read_text(encoding="utf-8"))
            fragments = None
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pat_str" for t in node.targets):
                    if isinstance(node.value, ast.Call) and node.value.args:
                        fragments = ast.literal_eval(node.value.args[0])
                        break
            if not isinstance(fragments, list) or not all(isinstance(x, str) for x in fragments):
                raise ValueError("无法读取 Kimi 分词规则")
            from tiktoken.load import load_tiktoken_bpe
            self.encoding = tiktoken.Encoding(name="cloudbench-kimi-k3", pat_str="|".join(fragments),
                mergeable_ranks=load_tiktoken_bpe(str(directory / "tiktoken.model")), special_tokens={})
            self.label = "Kimi K3 正文/工具定义 token（不含聊天模板）"
            self.fingerprint = hashlib.sha256((directory / "tiktoken.model").read_bytes()).hexdigest()
        else:
            self.encoding = tiktoken.get_encoding(tokenizer)
            self.label = f"{tokenizer} 参考 token（不含聊天模板）"
            self.fingerprint = None
        self.message_pool = ThreadPoolExecutor(max_workers=2)

    def close(self):
        self.message_pool.shutdown()

    def __call__(self, turn: dict[str, Any]) -> int:
        text = json.dumps({k: turn[k] for k in ("messages", "tools") if k in turn}, ensure_ascii=False)
        return len(self.encoding.encode_ordinary(text))

    def count_item(self, item):
        turns = item["turns"]
        # Agent prefixes share history. Tokenize each message once rather than
        # repeatedly encoding every earlier message in a long conversation.
        if len(turns) == 1 and "end" not in turns[0]:
            turns[0]["input_tokens"] = self(turns[0])
            return
        history = item["messages"][:turns[-1]["end"]] if "messages" in item else turns[-1]["messages"]
        prefix = [0]
        def message_size(message):
            return len(self.encoding.encode_ordinary(json.dumps(message, ensure_ascii=False))) + 1
        for size in self.message_pool.map(message_size, history):
            prefix.append(prefix[-1] + size)
        tools = item.get("tools") or turns[0].get("tools")
        frame = self({"messages": [], **({"tools": tools} if tools else {})})
        for turn in turns:
            turn["input_tokens"] = frame + prefix[turn["end"] if "end" in turn else len(turn["messages"])]
