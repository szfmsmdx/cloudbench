"""Download complete original source partitions; adapt selected records when testing.

python -m pybench.prepare all
No dataset-provided code or recorded tool command is executed.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from pybench.sources import download_source, file_hash, local_rows, source_manifest
from pybench.workloads.adapters import agent_item, rag_item
from pybench.workloads.raw import manifest_path as source_path, source_info
from pybench.workloads.specs import AGENTX_FULL, CATALOG
from pybench.workloads.tokenizer import Counter

ROOT = Path(__file__).resolve().parent.parent


def prepare(root: Path, key: str, source: Path | None = None, manifest_path: Path | None = None, endpoint: str | None = None) -> dict[str, Any]:
    """Keep originals and their manifest. Do not tokenize or convert the corpus."""
    if key not in CATALOG:
        raise ValueError("未知公开数据集")
    if source:
        source = source.resolve()
        directory = root / "datasets" / "raw" / key
        directory.mkdir(parents=True, exist_ok=True)
        dest = directory / source.name
        if source != dest.resolve():
            shutil.copyfile(source, dest)
        if dest.suffix == ".parquet":
            import pyarrow.parquet as pq
            total = pq.ParquetFile(dest).metadata.num_rows
            format = "parquet"
        else:
            total = sum(1 for _ in local_rows(dest))
            format = "jsonl.bz2" if dest.suffix == ".bz2" else ("jsonl" if ".jsonl" in dest.name else "json")
        manifest = {"key": key, "scope": source.name, "format": format, "expected_rows": total,
                    "files": [{"filename": dest.name, "size": dest.stat().st_size, "sha256": file_hash(dest)}]}
        source_path(root, key).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        cached = source_path(root, key)
        path = manifest_path or cached
        manifest = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else source_manifest(key)
        if manifest["key"] != key:
            raise ValueError("来源清单与数据集不匹配")
        manifest = download_source(root, key, manifest, endpoint)
        if not manifest.get("expected_rows"):
            # Older manifests for these exact public files predate row counts.
            manifest["expected_rows"] = sum(1 for spec in manifest["files"] for _ in
                                            local_rows(cached.parent / spec["filename"]))
            cached.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    info = source_info(root, key)
    if not info:
        raise ValueError("完整原始文件尚未准备")
    return info


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    downloadable = [key for key in CATALOG if key not in {"agentx", AGENTX_FULL}]
    parser.add_argument("dataset", choices=[*downloadable, "all"])
    parser.add_argument("--input", type=Path, help="导入完整本地原始 JSON/JSONL/JSONL.bz2/Parquet")
    parser.add_argument("--manifest", type=Path, help="官方完整文件清单")
    parser.add_argument("--endpoint", help="HF 文件下载镜像，例如 https://hf-mirror.com")
    args = parser.parse_args()
    if (args.input or args.manifest) and args.dataset == "all":
        parser.error("--input / --manifest 需要指定单个数据集")
    failed = False
    keys = [key for key in downloadable if key != "open-swe"] if args.dataset == "all" else [args.dataset]
    for key in keys:
        try:
            info = prepare(ROOT, key, source=args.input, manifest_path=args.manifest, endpoint=args.endpoint)
            print(f"{key}: {info['source_total']} original records ready; no full token/index build", flush=True)
        except Exception as exc:
            failed = True
            print(f"{key}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
