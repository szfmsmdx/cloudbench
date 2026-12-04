"""Convert source rows to fixed replay inputs. Reference answers stay outside messages."""
from html.parser import HTMLParser
import json
from typing import Any

from .specs import CATALOG


def text_content(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        if any(isinstance(x, dict) and x.get("type") not in {"text", "input_text", "output_text"} for x in value):
            raise ValueError("当前仅转换纯文本轨迹")
        return "\n".join(x.get("text", "") for x in value if isinstance(x, dict))
    return "" if value is None else str(value)


def agent_item(row: dict[str, Any], index: int, max_turns: int | None = None, compact: bool = False) -> dict[str, Any]:
    messages = row.get("messages", [])
    if isinstance(messages, str):
        messages = json.loads(messages)
    tools = [json.loads(t) if isinstance(t, str) else t for t in row.get("tools", [])]
    inferred_tools = []
    for original in messages:
        for call in original.get("tool_calls") or []:
            name = call["function"]["name"]
            if not any(t.get("function", {}).get("name") == name for t in tools):
                tools.append({"type": "function", "function": {"name": name,
                    "description": "Recorded trajectory tool", "parameters": {"type": "object", "additionalProperties": True}}})
                inferred_tools.append(name)
    history, turns, pending_calls = [], [], []
    for original in messages:
        role = original.get("role")
        if role not in {"system", "user", "assistant", "tool"}:
            continue
        msg = {"role": role, "content": text_content(original.get("content"))}
        if role == "assistant":
            if pending_calls:
                raise ValueError("原始工具返回不完整")
            if history and history[-1]["role"] in {"user", "tool"}:
                turns.append({"end": len(history)} if compact else {"messages": list(history), **({"tools": tools} if tools else {})})
                if max_turns is not None and len(turns) >= max_turns:
                    break
            calls = []
            for call in original.get("tool_calls") or []:
                fn = dict(call["function"])
                if not isinstance(fn.get("arguments"), str):
                    fn["arguments"] = json.dumps(fn.get("arguments", {}), ensure_ascii=False)
                calls.append({"id": call["id"], "type": "function", "function": fn})
            if calls:
                msg["tool_calls"] = calls
                pending_calls = [call["id"] for call in calls]
            if original.get("reasoning_content"):
                msg["reasoning_content"] = original["reasoning_content"]
        if role == "tool":
            ids = original.get("tool_call_ids") or []
            call_id = original.get("tool_call_id") or (ids[0] if len(ids) == 1 else None)
            if not call_id and pending_calls:
                # Some Open-SWE exports omit IDs on tool messages; observations
                # follow the recorded tool-call order. Preserve this mapping.
                call_id = pending_calls[0]
            if not call_id:
                raise ValueError("工具返回缺少唯一 tool_call_id")
            if call_id not in pending_calls:
                raise ValueError("工具返回与原始调用不匹配")
            pending_calls.remove(call_id)
            msg["tool_call_id"] = call_id
        history.append(msg)
    if not turns:
        raise ValueError("轨迹没有可回放的 assistant 轮次")
    return {"id": str(row.get("trajectory_id") or row.get("traj_id") or row.get("instance_id") or index),
            "turns": turns, **({"messages": history, "tools": tools} if compact else {}),
            "metadata": {"resolved": row.get("resolved"), "replay": "recorded_prefixes", "inferred_tools": inferred_tools}}


class PlainHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain_html(value: str) -> str:
    parser = PlainHTML()
    parser.feed(value)
    return " ".join(" ".join(parser.parts).split())


def rag_item(key: str, row: dict[str, Any], index: int) -> dict[str, Any]:
    if key == "hotpotqa":
        question = row["question"]
        context = row["context"]
        if isinstance(context, dict):
            context = zip(context["title"], context["sentences"])
        docs = [f"[{title}]\n{''.join(sentences)}" for title, sentences in context]
        reference = row.get("answer")
    elif key == "crag":
        question = row["query"]
        docs = [f"[{page.get('page_name', '')}]\n{plain_html(page.get('page_result') or page.get('page_snippet', ''))}"
                for page in row.get("search_results", [])]
        reference = row.get("answer")
    else:
        task = row.get("task", "")
        if task == "event_summary":
            question, content, reference = "请根据材料概括事件。", row.get("text"), row.get("summary")
        elif task == "continuing_writing":
            question, content, reference = "请接着材料中的新闻开头续写。", row.get("beginning"), row.get("continuing")
        elif task == "hallu_modified":
            question = "请根据材料纠正以下续写中的事实错误：\n" + str(row.get("hallucinatedContinuation") or "")
            content = [row.get("newsBeginning", ""), row.get("newsRemainder", "")]
            reference = row.get("realContinuation")
        elif task.startswith("questanswer_"):
            question = row.get("questions")
            content = [row[name] for name in ("news1", "news2", "news3") if row.get(name)]
            reference = row.get("answers")
        else:
            question = row.get("question") or row.get("query") or row.get("instruction")
            content = row.get("documents") or row.get("context") or row.get("news") or row.get("text")
            reference = row.get("answer") or row.get("output")
        if not question or not content:
            raise ValueError("CRUD 样本缺少问题或关联材料")
        if isinstance(content, list):
            docs = [text_content(x) if not isinstance(x, dict) else str(x.get("content") or x.get("text") or x) for x in content]
        else:
            docs = [str(content)]
    if not any(doc.strip() for doc in docs):
        raise ValueError("RAG 样本缺少材料")
    prompt = "请根据以下材料回答问题；材料不足时明确说明，不编造信息。\n\n材料：\n" + "\n\n".join(docs) + "\n\n问题：\n" + str(question)
    identity = str(row.get("_id") or row.get("interaction_id") or row.get("ID") or index)
    if key == "crud-rag":
        identity = f"{row.get('task', 'generic')}:{identity}"
    return {"id": identity,
            "turns": [{"messages": [{"role": "user", "content": prompt}]}],
            "reference_answer": reference, "metadata": {"task": row.get("task"), "document_count": len(docs)}}


def iter_workload_turns(unit):
    for turn in unit["turns"]:
        if "end" in turn:
            yield {"messages": unit["messages"][:turn["end"]], "input_tokens": turn["input_tokens"],
                   **({"tools": unit["tools"]} if unit.get("tools") else {})}
        else:
            yield turn



def adapt_record(key, row, index):
    if CATALOG[key]["category"] == "agent":
        return agent_item(row, index, compact=True)
    return rag_item(key, row, index)


def turn_count(unit):
    if "events" in unit:
        return _request_count(unit["events"])
    if "turn_count" in unit:
        return unit["turn_count"]
    return len(unit["turns"])


def _request_count(events):
    total = 0
    for event in events:
        if event["type"] == "request":
            total += 1
        elif event["type"] == "subagent":
            total += _request_count(event["events"])
        elif event["type"] == "spawn":
            total += sum(_request_count(child) for child in event["children"])
    return total


def eligible_prefix(sizes, minimum, limit):
    """Keep every predecessor up to the first oversized turn, or reject the prefix."""
    count = 0
    longest = -1
    for size in sizes:
        if size > limit:
            break
        count += 1
        longest = max(longest, size)
    return count if longest >= minimum else 0
