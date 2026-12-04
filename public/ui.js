export const $ = (selector) => document.querySelector(selector);
export const escapeHtml = (value) =>
  String(value ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]
  );
export const fmt = (value, decimals = 1) =>
  value == null ? '—' : Number(value).toLocaleString('zh-CN', { maximumFractionDigits: decimals });
export const dateTime = (value) =>
  value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—';

export function toast(message, error = false) {
  const el = $('#toast');
  el.textContent = message;
  el.classList.toggle('error', error);
  el.classList.add('show');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.remove('show'), 3500);
}
export async function api(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: { ...(options.body ? { 'Content-Type': 'application/json' } : {}), ...options.headers }
  });
  const text = await response.text();
  let result = null;
  if (text) {
    try {
      result = JSON.parse(text);
    } catch {
      throw new Error(`HTTP ${response.status}：响应不是 JSON`);
    }
  }
  if (!response.ok)
    throw new Error((result && result.error) || `HTTP ${response.status}${text ? '' : '（空响应）'}`);
  if (result === null) throw new Error(`HTTP ${response.status}：空响应`);
  return result;
}
export function statusHtml(status) {
  const label =
    { ok: '成功', running: '运行中', completed: '已完成', cancelled: '已停止', error: '失败' }[
      status
    ] || status;
  return `<span class="status ${escapeHtml(status)}">${escapeHtml(label)}</span>`;
}
export function metric(label, value, unit, foot) {
  return `<div class="metric-card"><span>${escapeHtml(label)}</span><strong>${escapeHtml(
    value
  )}<em>${escapeHtml(unit)}</em></strong><small>${escapeHtml(foot)}</small></div>`;
}
export function setSelectOptions(select, items, placeholder, label) {
  const old = select.value;
  select.innerHTML =
    `<option value="">${escapeHtml(placeholder)}</option>` +
    items
      .map(
        (item) =>
          `<option value="${escapeHtml(item.id)}" ${
            item.ready === false ? 'disabled' : ''
          }>${escapeHtml(label(item))}</option>`
      )
      .join('');
  if (items.some((item) => item.id === old && item.ready !== false)) select.value = old;
}
