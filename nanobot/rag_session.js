const el = id => document.getElementById(id);
function add(parent, tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  parent.append(node);
  return node;
}

function notice(text, error=false) {
  el('message').className = error ? 'error' : '';
  el('message').textContent = text;
}

let submitting = false;
async function task(fn) {
  if (submitting) return;
  submitting = true;
  const controls = document.querySelectorAll('input:enabled, textarea:enabled, select:enabled, button:enabled');
  controls.forEach(c => c.disabled = true);
  notice('正在处理…');
  try { notice(await fn() || ''); }
  catch (e) { notice(e.message, true); }
  finally { controls.forEach(c => c.disabled = false); submitting = false; }
}

// A browser shares login cookies across tabs. Discard stale views on account changes.
const accountEvents = new BroadcastChannel('nanobot-account');
accountEvents.onmessage = () => location.reload();
window.addEventListener('pageshow', event => {
  if (event.persisted) location.reload();
});

function localTime(value) {
  return new Date(value.replace(' ', 'T') + 'Z').toLocaleString('zh-CN');
}

async function appFetch(url, options) {
  const response = await fetch(url, options);
  if (response.status === 401) location.replace('/login?next=' + location.pathname);
  return response;
}

async function apiRequest(path, method, body, invalid, timeout) {
  const headers = {};
  if (body instanceof File) headers['Content-Type'] = 'application/octet-stream';
  else if (typeof body === 'string') headers['Content-Type'] = 'text/plain;charset=utf-8';
  else if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(body);
  }
  const response = await appFetch('/v1/'+path, {method, headers, body, redirect:'error',
    signal:timeout ? AbortSignal.timeout(timeout) : undefined
  }).catch(() => {throw Error('无法连接服务，请检查服务状态并刷新列表。')});
  const data = await response.json();
  if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : invalid);
  return data;
}

async function logout() {
  try {
    const response = await fetch('/v1/auth/logout', {method:'POST'});
    if (!response.ok) throw Error();
    accountEvents.postMessage('logout');
    location.replace('/login');
  } catch {
    alert('退出失败，请检查服务连接后重试。');
  }
}
