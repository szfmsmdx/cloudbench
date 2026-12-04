"""Model endpoints, their credentials, and the prices available to benchmark runs."""
import uuid
from aiohttp import web

from pybench.connection import connect
from pybench.telemetry import utc_now
from pybench.secrets import CredentialStore
from .http import ApiError, body_json, http_url, json_response, nullable_price, required_string
from .storage import Store


class Targets:
    def __init__(self, store: Store, keys: CredentialStore):
        self.store = store
        self.keys = keys

    async def create_target(self, request: web.Request) -> web.Response:
        body = await body_json(request)
        url = http_url(body.get("base_url"), "服务地址", base=True)
        model = required_string(body['model'], "模型 ID", 200) if body.get('model') else None
        name = required_string(body['name'], "名称", 100) if body.get('name') else None
        protocol = body.get('protocol') or None
        if protocol not in (None, 'openai', 'anthropic'):
            raise ApiError('接口格式无效')
        key = required_string(body["api_key"], "API Key", 4000) if body.get("api_key") else None
        result = await connect(url, key, model, protocol)
        if result['status'] != 'connected':
            return json_response(result)
        target = {"id": str(uuid.uuid4()), "name": name or result['model'][:100],
                  "base_url": url, "model": result['model'], "created_at": utc_now(),
                  **{k: result[k] for k in ('protocol', 'endpoint_url', 'checked_at')}}
        self.store.insert("targets", target)
        if key:
            self.keys.save(target['id'], key)
        return json_response({**target, "has_key": bool(key), "status": "connected"}, 201)

    async def verify_target(self, target):
        result = await connect(target.get('endpoint_url') or target['base_url'],
                               self.keys.loaded.get(target['id']), target['model'],
                               target.get('protocol') if target.get('endpoint_url') else None)
        if not self.store.one('SELECT id FROM targets WHERE id=?', (target['id'],)):
            raise ApiError('目标不存在', 404)
        self.store.db.execute('UPDATE targets SET protocol=?,endpoint_url=?,checked_at=? WHERE id=?',
                        (result['protocol'], result['endpoint_url'], result['checked_at'], target['id']))
        target.update({k: result[k] for k in ('protocol', 'endpoint_url', 'checked_at')})
        return result

    async def reconnect_target(self, request):
        target = self.store.target(request.match_info['id'])
        if target is None:
            raise ApiError('目标不存在', 404)
        return json_response(await self.verify_target(target))

    async def set_key(self, request: web.Request) -> web.Response:
        target_id = request.match_info["id"]
        if not self.store.one("SELECT id FROM targets WHERE id=?", (target_id,)):
            raise ApiError("目标不存在", 404)
        body = await body_json(request)
        key = required_string(body.get("api_key"), "API Key", 4000)
        self.keys.save(target_id, key)
        return json_response({"ok": True})

    async def clear_key(self, request: web.Request) -> web.Response:
        target_id = request.match_info['id']
        if not self.store.one('SELECT id FROM targets WHERE id=?', (target_id,)):
            raise ApiError('目标不存在', 404)
        self.keys.delete(target_id)
        return json_response({'ok': True})

    async def delete_target(self, request: web.Request) -> web.Response:
        target_id = request.match_info["id"]
        self.store.db.execute("DELETE FROM targets WHERE id=?", (target_id,))
        self.keys.delete(target_id)
        return json_response({"ok": True})

    async def create_price(self, request: web.Request) -> web.Response:
        body = await body_json(request)
        price = {"id": str(uuid.uuid4()), "provider": required_string(body.get("provider"), "供应商", 100),
                 "model": required_string(body.get("model"), "模型 ID", 200),
                 "currency": required_string(body.get("currency") or "USD", "币种", 8).upper(),
                 "input_price": nullable_price(body.get("input_price"), "输入价格"),
                 "cache_read_price": nullable_price(body.get("cache_read_price"), "缓存读取价格"),
                 "cache_write_price": nullable_price(body.get("cache_write_price"), "缓存写入价格"),
                 "output_price": nullable_price(body.get("output_price"), "输出价格"),
                 "source_url": http_url(body["source_url"], "来源链接") if body.get("source_url") else None,
                 "checked_at": required_string(body.get("checked_at") or utc_now()[:10], "核对日期", 40),
                 "created_at": utc_now()}
        if price["input_price"] is None or price["output_price"] is None:
            raise ApiError("输入和输出价格必填")
        self.store.insert("prices", price)
        return json_response(price, 201)
