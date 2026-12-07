"""Start the CloudBench web console. Import create_app for an embedded aiohttp application."""
import argparse
import os
import subprocess

from aiohttp import web

from pybench.telemetry import utc_now
from pybench.web import ROOT
from pybench.web.app import CloudBench, create_app

__all__ = ["CloudBench", "create_app", "ROOT", "utc_now"]

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Start the CloudBench web console.")
    parser.add_argument("--with-agentx", action="store_true", help="prepare the optional AgentX Harness before startup")
    if parser.parse_args().with_agentx:
        from pybench.agentx_setup import setup_agentx

        try:
            os.environ["CLOUDBENCH_AGENTX_BIN"] = str(setup_agentx(ROOT, os.environ.get("CLOUDBENCH_AGENTX_BIN")))
        except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
            parser.exit(1, f"AgentX Harness 安装或检查失败：{exc}\n")
    web.run_app(create_app(), host="127.0.0.1", port=int(os.environ.get("CLOUDBENCH_PORT", "3876")),
                print=lambda message: print(message, flush=True), access_log=None)
