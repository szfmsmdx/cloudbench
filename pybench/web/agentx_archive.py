"""Exchange completed AgentX records and their native artifacts as a ZIP."""
from datetime import datetime
import io
import json
from pathlib import Path
import shutil
import stat
from uuid import UUID
import zlib
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

from .http import ApiError, required_string


ARTIFACTS = {
    "summary": "profile_export_aiperf.json",
    "requests": "profile_export.jsonl",
    "server_metrics": "server_metrics_export.jsonl",
    "cache_timeline": "cloudbench_cache_timeline.json",
    "log": "harness.log",
}
RECORD = "formal-result.json"
CHUNK = 1 << 20
MAX_UPLOAD = 1 << 30
MAX_EXPANDED = 4 << 30
MAX_RECORD = 256 << 10

RECORD_FIELDS = {
    "id", "status", "target_id", "target_name", "model", "started_at", "finished_at", "error",
    "profile", "dataset", "tokenizer", "concurrency", "duration_s", "seed", "max_context_length",
    "server_metrics_urls", "exit_code", "metrics", "latency", "interactivity_p90", "harness_version",
    "submission_valid", "invalid_reasons", "cache_phases", "cache_warning",
}


def completed_record(value):
    if not isinstance(value, dict) or value.get("status") != "completed":
        raise ApiError("只能导入已完成的 CloudBench AgentX 记录")
    run = {key: item for key, item in value.items() if key in RECORD_FIELDS}
    ident = required_string(run.get("id"), "Run ID", 36)
    try:
        if run["id"] != str(UUID(ident)):
            raise ValueError
    except ValueError:
        raise ApiError("Run ID 必须是标准 UUID") from None
    for key, label in (("target_name", "端点名称"), ("model", "模型")):
        required_string(run.get(key), label)
    if (run.get("profile") not in ("standard", "smoke") or run.get("dataset") not in ("full", "256k")
            or any(type(run.get(key)) is not int or run[key] <= 0 for key in ("concurrency", "duration_s"))):
        raise ApiError("AgentX 回放配置无效")
    try:
        started, finished = (datetime.fromisoformat(run[key].replace("Z", "+00:00"))
                             for key in ("started_at", "finished_at"))
        if started.tzinfo is None or finished.tzinfo is None or finished < started:
            raise ValueError
    except (AttributeError, KeyError, ValueError):
        raise ApiError("AgentX 记录的开始或结束时间无效") from None
    for key in ("metrics", "latency", "cache_phases"):
        if key in run and not isinstance(run[key], dict):
            raise ApiError("AgentX 指标格式无效")
    reasons = run.get("invalid_reasons", [])
    if not isinstance(reasons, list) or not all(isinstance(reason, str) for reason in reasons):
        raise ApiError("AgentX 校验结果格式无效")
    # Reject non-JSON numbers and invalid Unicode before writing history.
    json.dumps(run, allow_nan=False, ensure_ascii=False).encode("utf-8")
    return run


class ZipInput(io.BufferedReader):
    """Bound individual metadata reads, including the ZIP central directory."""

    def read(self, size=-1):
        if size < 0:
            position = self.tell()
            size = self.seek(0, 2) - position
            self.seek(position)
        if size > CHUNK:
            raise ApiError("AgentX 导入包的 ZIP 目录过大", 413)
        return super().read(size)


def unpack_archive(source: Path, artifacts: Path):
    artifacts.mkdir()
    try:
        with ZipInput(io.FileIO(source, "r")) as stream, ZipFile(stream) as archive:
            files = archive.infolist()
            names = {member.filename for member in files}
            if (RECORD not in names or names - {RECORD, *ARTIFACTS.values()}
                    or len(names) != len(files)
                    or any(stat.S_ISLNK(member.external_attr >> 16) or member.flag_bits & 1
                           or member.compress_type not in (ZIP_STORED, ZIP_DEFLATED) for member in files)):
                raise ApiError("ZIP 只能包含一份 formal-result.json 和 AgentX 原始产物")
            expanded = sum(member.file_size for member in files)
            if archive.getinfo(RECORD).file_size > MAX_RECORD or expanded > MAX_EXPANDED:
                raise ApiError("AgentX 导入包解压后超出大小上限", 413)
            run = completed_record(json.loads(archive.read(RECORD).decode("utf-8")))
            if shutil.disk_usage(artifacts).free < expanded:
                raise ApiError("AgentX 存储空间不足，无法导入", 507)
            for member in files:
                if member.filename != RECORD:
                    with archive.open(member) as src, (artifacts / member.filename).open("xb") as dst:
                        shutil.copyfileobj(src, dst, CHUNK)
            return run
    except (BadZipFile, EOFError, RuntimeError, zlib.error, ValueError, RecursionError):
        raise ApiError("AgentX 导入包损坏或记录 JSON 无效") from None


def pack_archive(destination: Path, folder: Path, run: dict):
    record = json.dumps(completed_record(run), ensure_ascii=False, allow_nan=False).encode("utf-8")
    files = [path for name in ARTIFACTS.values() if (path := folder / name).is_file()]
    if len(record) > MAX_RECORD or len(record) + sum(path.stat().st_size for path in files) > MAX_EXPANDED:
        raise ApiError("AgentX 产物超出导入包大小上限，可单独下载各项产物", 413)
    with ZipFile(destination, "x", ZIP_DEFLATED, compresslevel=1) as archive:
        archive.writestr(RECORD, record)
        for path in files:
            archive.write(path, path.name)
    if destination.stat().st_size > MAX_UPLOAD:
        raise ApiError("AgentX 导入包超过 1 GiB，可单独下载各项产物", 413)
