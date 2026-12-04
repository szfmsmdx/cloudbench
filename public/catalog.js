import { $, api, fmt, escapeHtml, toast } from './ui.js';

function priceRow(price) {
  const rate = (label, field) => `<td class="rate" data-label="${label}">${fmt(price[field], 6)}</td>`;
  const source = price.source_url
    ? `<a href="${escapeHtml(price.source_url)}" target="_blank" rel="noopener noreferrer">报价来源 ↗</a>`
    : '';
  return `<tr>
    <th scope="row" class="price-identity"><strong>${escapeHtml(price.provider)}</strong><small>${escapeHtml(price.model)}</small></th>
    <td class="price-currency">${escapeHtml(price.currency)}</td>
    ${rate('输入', 'input_price')}${rate('输出', 'output_price')}
    ${rate('缓存读取', 'cache_read_price')}${rate('缓存写入', 'cache_write_price')}
    <td class="price-date" data-label="核对日期"><time>${escapeHtml(price.checked_at)}</time>${source}</td>
  </tr>`;
}

export function mountCatalog({ refresh, getCatalog, selectTarget, selectPrice }) {
  let expanded = false;
  function render() {
    const state = getCatalog();
    $('#target-count').textContent = state.targets.length;
    $('#price-count').textContent = state.prices.length;
    $('#target-list').innerHTML = state.targets.length
      ? (expanded ? state.targets : state.targets.slice(0, 2))
          .map(
            (t) =>
              `<div class="target-item"><div class="target-item-top"><strong>${escapeHtml(
                t.name
              )}</strong><span class="status ${t.has_key ? '' : 'running'}">${
                t.has_key ? '已设密钥' : '无密钥'
              }</span></div><code>${escapeHtml(t.base_url)}</code><small>${escapeHtml(t.model)} · ${
                t.checked_at ? '已验证连接' : '待验证连接'
              }</small>${
                t.endpoint_url ? `<small>请求地址：${escapeHtml(t.endpoint_url)}</small>` : ''
              }<div class="target-actions"><button type="button" class="mini-button" data-action="connect-target" data-id="${escapeHtml(
                t.id
              )}">重新连接</button><button type="button" class="mini-button" data-action="select-target" data-id="${escapeHtml(
                t.id
              )}">用此端点测试</button><button type="button" class="mini-button" data-action="set-key" data-id="${escapeHtml(
                t.id
              )}">设置密钥</button><button type="button" class="mini-button danger" data-action="delete-target" data-id="${escapeHtml(
                t.id
              )}">删除</button></div></div>`
          )
          .join('')
      : '<div class="empty">还没有端点。填写服务地址后可连接。</div>';
    $('#target-more').hidden = state.targets.length <= 2;
    $('#target-more').textContent = expanded ? '收起' : `更多（${state.targets.length - 2}）`;
    $('#target-more').setAttribute('aria-expanded', String(expanded));
    $('#price-empty').hidden = state.prices.length > 0;
    $('#price-empty').textContent = '还没有价格版本。保存第一份报价后，就可以在测试中选用。';
    $('#price-table').hidden = !state.prices.length;
    $('#price-rows').innerHTML = state.prices.map(priceRow).join('');
  }
  $('#target-more').addEventListener('click', () => {
    expanded = !expanded;
    render();
  });
  $('#target-list').addEventListener('click', async (event) => {
    const action = event.target.closest('[data-action]');
    if (!action) return;
    const id = action.dataset.id;
    if (action.dataset.action === 'select-target') {
      selectTarget(id, true);
      return;
    }
    if (action.dataset.action === 'connect-target') {
      action.disabled = true;
      action.textContent = '连接中…';
      try {
        await api(`/api/targets/${id}/connect`, { method: 'POST', body: '{}' });
        await refresh();
        toast('连接成功');
      } catch (e) {
        toast(e.message, true);
      } finally {
        action.disabled = false;
        action.textContent = '重新连接';
      }
      return;
    }
    if (action.dataset.action === 'set-key') {
      const key = prompt('输入此端点的 API Key（加密保存，测速与跑分共用，重启后自动恢复）');
      if (!key) return;
      try {
        await api(`/api/targets/${id}/key`, { method: 'POST', body: JSON.stringify({ api_key: key }) });
        await refresh();
        toast('API Key 已设置');
      } catch (e) {
        toast(e.message, true);
      }
    }
    if (action.dataset.action === 'delete-target') {
      if (!confirm('删除这个端点？已有测试记录仍会保留。')) return;
      try {
        await api(`/api/targets/${id}`, { method: 'DELETE' });
        await refresh();
        toast('端点已删除');
      } catch (e) {
        toast(e.message, true);
      }
    }
  });
  function resetTargetDiscovery() {
    $('#target-model-fields').hidden = true;
    $('#target-model-select').innerHTML = '<option value="">请选择模型</option>';
    $('#target-form').elements.model.value = '';
    $('#target-connection-status').textContent = '';
  }
  $('#target-form').elements.base_url.addEventListener('input', resetTargetDiscovery);
  $('#target-form').elements.api_key.addEventListener('input', resetTargetDiscovery);
  $('#target-form').elements.protocol.addEventListener('change', resetTargetDiscovery);
  $('#target-model-select').addEventListener('change', (event) => {
    $('#target-form').elements.model.value = event.target.value;
  });
  $('#target-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = Object.fromEntries(new FormData(form));
    const button = form.querySelector('button[type="submit"]');
    const note = $('#target-connection-status');
    const inputs = [...form.querySelectorAll('input, select, button')];
    inputs.forEach((el) => {
      el.disabled = true;
    });
    button.textContent = '正在连接…';
    note.textContent = '正在获取模型并验证连接，请稍候…';
    try {
      const target = await api('/api/targets', { method: 'POST', body: JSON.stringify(data) });
      if (target.status === 'needs_model') {
        $('#target-model-fields').hidden = false;
        $('#target-model-select').innerHTML =
          '<option value="">请选择模型</option>' +
          target.models
            .map((model) => `<option value="${escapeHtml(model)}">${escapeHtml(model)}</option>`)
            .join('');
        $('#target-model-select').parentElement.hidden = !target.models.length;
        note.textContent = target.message;
      } else {
        form.reset();
        resetTargetDiscovery();
        await refresh();
        selectTarget(target.id);
        note.textContent = `已连接 ${target.model}，端点已保存。`;
        toast('连接成功，端点已保存');
      }
    } catch (e) {
      note.textContent = e.message;
      $('#target-model-fields').hidden = false;
      $('#target-advanced').open = true;
      toast(e.message, true);
    } finally {
      inputs.forEach((el) => {
        el.disabled = false;
      });
      button.textContent = '连接并识别 ↗';
    }
  });
  $('#price-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = Object.fromEntries(new FormData(form));
    const button = form.querySelector('button[type="submit"]'),
      label = button.innerHTML;
    button.disabled = true;
    button.textContent = '正在保存…';
    try {
      const price = await api('/api/prices', { method: 'POST', body: JSON.stringify(data) });
      form.reset();
      $('#price-date').value = new Date().toISOString().slice(0, 10);
      await refresh();
      selectPrice(price.id);
      toast('价格版本已保存');
    } catch (e) {
      toast(e.message, true);
    } finally {
      button.disabled = false;
      button.innerHTML = label;
    }
  });
  $('#price-date').value = new Date().toISOString().slice(0, 10);
  return render;
}
