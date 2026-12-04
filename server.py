"""Start the CloudBench web console. Import create_app for an embedded aiohttp application."""
import os
from aiohttp import web

from pybench.telemetry import utc_now
from pybench.web import ROOT
from pybench.web.app import CloudBench, create_app

__all__ = ["CloudBench", "create_app", "ROOT", "utc_now"]

if __name__ == "__main__":
    web.run_app(create_app(), host="127.0.0.1", port=int(os.environ.get("CLOUDBENCH_PORT", "3876")),
                print=lambda message: print(message, flush=True), access_log=None)
