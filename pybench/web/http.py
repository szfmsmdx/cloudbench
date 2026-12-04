"""Shared HTTP responses, input types, and origin/error handling."""
import json
import logging
import math
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from .storage import RecordNotFound


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def json_response(value: Any, status: int = 200) -> web.Response:
    return web.json_response(value, status=status, dumps=lambda v: json.dumps(v, ensure_ascii=False),
                             headers={"Cache-Control": "no-store"})


@web.middleware
async def errors(request: web.Request, handler: Any) -> web.StreamResponse:
    try:
        if request.path.startswith("/api/") and request.method != "GET":
            origin = request.headers.get("Origin")
            if origin and urlsplit(origin).netloc != request.host:
                raise ApiError("跨站请求已拒绝", 403)
        response = await handler(request)
        if not request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-cache"
        return response
    except RecordNotFound as exc:
        return json_response({"error": str(exc)}, 404)
    except ApiError as exc:
        return json_response({"error": str(exc)}, exc.status)
    except (ValueError, UnicodeError) as exc:
        return json_response({"error": str(exc)}, 400)
    except web.HTTPException as exc:
        if request.path.startswith("/api/"):
            return json_response({"error": exc.reason}, exc.status)
        raise
    except Exception:
        logging.exception("CloudBench API 异常")
        return json_response({"error": "服务器内部错误"}, 500)


async def body_json(request: web.Request) -> dict[str, Any]:
    if request.content_type != "application/json":
        raise ApiError("请求必须是 JSON")
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise ApiError("JSON 格式无效") from None
    if not isinstance(body, dict):
        raise ApiError("请求体必须是 JSON 对象")
    return body


def required_string(value: Any, label: str, maximum: int = 500) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ApiError(f"{label}无效")
    return value.strip()


def number(value: Any, label: str, minimum: float, maximum: float, integer: bool = False) -> float | int:
    try:
        if value is None or value == "" or isinstance(value, bool):
            raise ValueError
        result = float(value)
        if not math.isfinite(result) or result < minimum or result > maximum or (integer and not result.is_integer()):
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        raise ApiError(f"{label}需在 {minimum}–{maximum} 之间") from None
    return int(result) if integer else result


def nullable_price(value: Any, label: str) -> float | None:
    if value is None or value == "":
        return None
    return float(number(value, label, 0, float("inf")))


def http_url(value: Any, label: str, base: bool = False) -> str:
    text = required_string(value, label, 2000)
    parsed = urlsplit(text)
    try:
        valid = parsed.scheme in {"http", "https"} and parsed.hostname and not any(c.isspace() for c in text)
        parsed.port
    except ValueError:
        valid = False
    if not valid or (base and (parsed.username or parsed.password or parsed.query or parsed.fragment)):
        raise ApiError(f"{label}须为有效 HTTP(S) 地址；Base URL 不支持账号、查询参数或片段")
    return text.rstrip("/") if base else text
