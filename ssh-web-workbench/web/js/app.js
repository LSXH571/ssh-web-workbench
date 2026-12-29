import RFB from '/vendor/novnc/lib/rfb.js';

/* ============================================================
 * 全局状态
 * ============================================================ */
const state = {
  sid: null,
  host: '',
  port: 22,
  user: '',
  term: null,
  fitAddon: null,
  termWs: null,
  eventsWs: null,
  rfb: null,
  currentPath: '',
  parentPath: '',
  logs: [],
  logFilter: '',
  logSearch: '',
  systemInfo: null,
  vncPort: null,
  desktopAutoTried: false,
  provisioning: false,
  deskMode: 'files',
  userChoseDesk: false,
  fsHome: '/',
  fsPath: '',
  fsParent: '',
  fsEntries: [],
  fsPlaces: [],
  accounts: [],
  selectedAccountId: null,
};

const $ = (id) => document.getElementById(id);
const enc = encodeURIComponent;

/* ============================================================
 * 通用工具
 * ============================================================ */
function toast(msg, type = '') {
  const wrap = $('toastWrap');
  while (wrap.children.length >= 4) wrap.removeChild(wrap.firstChild);
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transition = 'opacity .3s'; }, 2600);
  setTimeout(() => el.remove(), 3000);
}

async function api(url, options = {}) {
  // 默认 60 秒超时，防止后端或网络卡死时 fetch 无限挂起并越堆越多；传 timeoutMs: 0 可关闭
  const { timeoutMs = 60000, signal: outerSignal, ...fetchOpts } = options || {};
  const ctrl = new AbortController();
  let timedOut = false;
  const timer = timeoutMs > 0 ? setTimeout(() => { timedOut = true; ctrl.abort(); }, timeoutMs) : null;
  let onOuterAbort = null;
  if (outerSignal) {
    onOuterAbort = () => ctrl.abort();
    if (outerSignal.aborted) ctrl.abort();
    else outerSignal.addEventListener('abort', onOuterAbort, { once: true });
  }
  try {
    const resp = await fetch(url, { ...fetchOpts, signal: ctrl.signal });
    let data = null;
    try { data = await resp.json(); } catch (_) { /* ignore */ }
    if (!resp.ok) {
      const msg = (data && (data.detail || data.message)) || `请求失败 (${resp.status})`;
      throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
    }
    return data;
  } catch (err) {
    if (ctrl.signal.aborted && timedOut) throw new Error('请求超时，远端响应较慢，请稍后重试');
    throw err;
  } finally {
    if (timer) clearTimeout(timer);
    if (outerSignal && onOuterAbort) outerSignal.removeEventListener('abort', onOuterAbort);
  }
}

// 同名并发任务合并：上一次还没返回时直接复用同一个 Promise，绝不叠加请求
const _inflightMap = new Map();
function withInflight(key, taskFn) {
  if (_inflightMap.has(key)) return _inflightMap.get(key);
  const p = Promise.resolve().then(taskFn).finally(() => {
    if (_inflightMap.get(key) === p) _inflightMap.delete(key);
  });
  _inflightMap.set(key, p);
  return p;
}

function fmtBytes(n) {
  if (n === null || n === undefined) return '-';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0; let v = Number(n);
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return i === 0 ? `${v} B` : `${v.toFixed(1)} ${units[i]}`;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

const ICON_SVGS = {
  flame: '<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/>',
  play: '<polygon points="6 3 20 12 6 21 6 3"/>',
  upload: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" x2="12" y1="3" y2="15"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" x2="12" y1="15" y2="3"/>',
  fileText: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" x2="8" y1="13" y2="13"/><line x1="16" x2="8" y1="17" y2="17"/><line x1="10" x2="8" y1="9" y2="9"/>',
  file: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/>',
  layers: '<polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/>',
  folder: '<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>',
  tag: '<path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.83z"/><circle cx="7" cy="7" r="1.2"/>',
  terminal: '<polyline points="4 17 10 11 4 5"/><line x1="12" x2="20" y1="19" y2="19"/>',
  sliders: '<line x1="4" x2="4" y1="21" y2="14"/><line x1="4" x2="4" y1="10" y2="3"/><line x1="12" x2="12" y1="21" y2="12"/><line x1="12" x2="12" y1="8" y2="3"/><line x1="20" x2="20" y1="21" y2="16"/><line x1="20" x2="20" y1="12" y2="3"/><line x1="1" x2="7" y1="14" y2="14"/><line x1="9" x2="15" y1="8" y2="8"/><line x1="17" x2="23" y1="16" y2="16"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"/>',
  search: '<circle cx="11" cy="11" r="7"/><line x1="21" x2="16.65" y1="21" y2="16.65"/>',
  monitor: '<rect x="2" y="3" width="20" height="14" rx="2" ry="2"/><line x1="8" x2="16" y1="21" y2="21"/><line x1="12" x2="12" y1="17" y2="21"/>',
  trash: '<polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><line x1="10" y1="11" x2="10" y2="17"/><line x1="14" y1="11" x2="14" y2="17"/>',
  plus: '<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>',
  moon: '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>',
  info: '<circle cx="12" cy="12" r="10"/><line x1="12" x2="12" y1="16" y2="12"/><line x1="12" x2="12.01" y1="8" y2="8"/>',
  refresh: '<polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/>',
  home: '<path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><polyline points="9 22 9 12 15 12 15 22"/>',
  disk: '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M21 5c0 2.5-4.03 4.5-9 4.5S3 7.5 3 5"/><path d="M3 5v14c0 2.5 4.03 4.5 9 4.5s9-2 9-4.5V5"/><path d="M3 12c0 2.5 4.03 4.5 9 4.5s9-2 9-4.5"/>',
  link: '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
  edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/>',
  grid: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/>',
  image: '<rect x="3" y="3" width="18" height="18" rx="2" ry="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/>',
  box: '<path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.27 6.96 12 12.01 20.73 6.96"/><line x1="12" y1="22.08" x2="12" y2="12"/>',
  globe: '<circle cx="12" cy="12" r="10"/><line x1="2" x2="22" y1="12" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>',
  activity: '<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/>',
  music: '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
  flask: '<path d="M9 3h6M10 3v6.34L4.62 18.1A2 2 0 0 0 6.38 21h11.24a2 2 0 0 0 1.76-2.9L14 9.34V3"/><path d="M7 15h10"/>',
  sparkles: '<path d="M12 3l1.9 5.8a2 2 0 0 0 1.3 1.3L21 12l-5.8 1.9a2 2 0 0 0-1.3 1.3L12 21l-1.9-5.8a2 2 0 0 0-1.3-1.3L3 12l5.8-1.9a2 2 0 0 0 1.3-1.3L12 3z"/>',
  wrench: '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
  list: '<line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/>',
  arrowUp: '<line x1="12" x2="12" y1="19" y2="5"/><polyline points="5 12 12 5 19 12"/>',
  chevronDown: '<polyline points="6 9 12 15 18 9"/>',
  alertCircle: '<circle cx="12" cy="12" r="10"/><line x1="12" x2="12" y1="8" y2="12"/><line x1="12" x2="12.01" y1="16" y2="16"/>',
  checkCircle: '<path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/>'
};
function svgIcon(name, cls) {
  return `<svg class="svg-ic ${cls || ''}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON_SVGS[name] || ICON_SVGS.grid}</svg>`;
}


/* ============================================================
 * 主题（黑夜 / 白天模式）
 * ============================================================ */
const THEME_KEY = 'ssh_workbench_theme';
const XTERM_THEMES = {
  dark: { background: '#0b0f14', foreground: '#dbe6f3', cursor: '#60a5fa', selectionBackground: '#264f78' },
  light: { background: '#ffffff', foreground: '#1e293b', cursor: '#2563eb', selectionBackground: '#bfdbfe' },
};

function currentTheme() {
  return document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
}

function applyTheme(theme, persist = true) {
  const t = theme === 'light' ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', t);
  if (persist) {
    try { localStorage.setItem(THEME_KEY, t); } catch (_) { /* ignore */ }
  }
  document.querySelectorAll('.js-theme-toggle').forEach((btn) => {
    const short = btn.id === 'btnThemeTop';
    if (t === 'light') {
      btn.innerHTML = svgIcon('sun') + ' ' + (short ? '白天' : '白天模式');
    } else {
      btn.innerHTML = svgIcon('moon') + ' ' + (short ? '夜间' : '夜间模式');
    }
    btn.title = t === 'light' ? '当前为白天模式，点击切换到黑夜模式' : '当前为黑夜模式，点击切换到白天模式';
  });
  if (state.term) {
    try { state.term.options.theme = XTERM_THEMES[t]; } catch (_) { /* ignore */ }
  }
}

document.querySelectorAll('.js-theme-toggle').forEach((btn) => {
  btn.addEventListener('click', () => {
    applyTheme(currentTheme() === 'dark' ? 'light' : 'dark');
  });
});

/* ============================================================
 * 连接页 - 已保存账户（密码加密保存在本机 data/accounts.json）
 * ============================================================ */
async function loadAccounts() {
  try {
    const res = await api('/api/accounts');
    state.accounts = res.items || [];
  } catch (_) {
    state.accounts = [];
  }
  if (state.selectedAccountId && !state.accounts.some((a) => a.id === state.selectedAccountId)) {
    state.selectedAccountId = null;
  }
  renderAccounts();
}

function accountBadge(acc) {
  if (acc.remember_password && (acc.has_password || acc.has_key)) {
    return `<span class="account-badge saved">${acc.has_key ? '已存私钥' : '已存密码'}</span>`;
  }
  return '<span class="account-badge">仅账号</span>';
}

function renderAccounts() {
  const wrap = $('accountList');
  if (!wrap) return;
  wrap.innerHTML = '';
  if (!state.accounts.length) {
    const empty = document.createElement('div');
    empty.className = 'account-empty';
    empty.textContent = '暂无已保存的账户，连接成功一次后会自动记住。';
    wrap.appendChild(empty);
    return;
  }
  state.accounts.forEach((acc) => {
    const item = document.createElement('div');
    item.className = 'account-item' + (state.selectedAccountId === acc.id ? ' active' : '');
    item.dataset.id = acc.id;

    const avatar = document.createElement('div');
    avatar.className = 'account-avatar';
    avatar.textContent = (acc.username || '?').slice(0, 1).toUpperCase();

    const info = document.createElement('div');
    info.className = 'account-info';
    const nameEl = document.createElement('div');
    nameEl.className = 'account-name';
    nameEl.innerHTML = `${escapeHtml(acc.name || acc.username)}${accountBadge(acc)}`;
    const metaEl = document.createElement('div');
    metaEl.className = 'account-meta';
    const when = acc.last_used ? `最近使用 ${acc.last_used}` : (acc.updated_at ? `保存于 ${acc.updated_at}` : '');
    metaEl.textContent = `${acc.username}@${acc.host}:${acc.port}${when ? ' · ' + when : ''}`;
    info.append(nameEl, metaEl);

    const ops = document.createElement('div');
    ops.className = 'account-ops';
    const btnConnect = document.createElement('button');
    btnConnect.type = 'button';
    btnConnect.className = 'mini-btn primary';
    btnConnect.textContent = '连接';
    btnConnect.onclick = async (e) => {
      e.stopPropagation();
      await fillAccount(acc, true);
      $('connectForm').requestSubmit();
    };
    const btnRename = document.createElement('button');
    btnRename.type = 'button';
    btnRename.className = 'mini-btn';
    btnRename.textContent = '改名';
    btnRename.onclick = async (e) => {
      e.stopPropagation();
      const newName = prompt('账户备注名称：', acc.name || `${acc.username}@${acc.host}`);
      if (!newName || !newName.trim()) return;
      try {
        await api('/api/accounts', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            id: acc.id, name: newName.trim(), host: acc.host, port: acc.port,
            username: acc.username, remember_password: acc.remember_password,
          }),
        });
        await loadAccounts();
      } catch (err) { toast(err.message, 'err'); }
    };
    const btnDelete = document.createElement('button');
    btnDelete.type = 'button';
    btnDelete.className = 'mini-btn red';
    btnDelete.textContent = '删除';
    btnDelete.onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`删除已保存的账户「${acc.name || acc.username}」？`)) return;
      try {
        await api(`/api/accounts/${acc.id}`, { method: 'DELETE' });
        if (state.selectedAccountId === acc.id) state.selectedAccountId = null;
        await loadAccounts();
        toast('已删除账户', 'ok');
      } catch (err) { toast(err.message, 'err'); }
    };
    ops.append(btnConnect, btnRename, btnDelete);

    item.append(avatar, info, ops);
    item.onclick = () => fillAccount(acc, false);
    wrap.appendChild(item);
  });
}

async function fillAccount(acc, forConnect) {
  state.selectedAccountId = acc.id;
  $('fHost').value = acc.host;
  $('fPort').value = acc.port;
  $('fUser').value = acc.username;
  $('fRemember').checked = !!acc.remember_password;
  $('fPass').value = '';
  $('fKey').value = '';
  $('connectError').textContent = '';
  if (acc.has_password || acc.has_key) {
    try {
      const sec = await api(`/api/accounts/${acc.id}/secret`);
      $('fPass').value = sec.password || '';
      $('fKey').value = sec.key || '';
      const details = $('fKey').closest('details');
      if (details && sec.key) details.open = true;
    } catch (err) {
      toast('读取已保存凭据失败：' + err.message, 'err');
    }
  }
  renderAccounts();
  if (!forConnect && !$('fPass').value && !$('fKey').value) $('fPass').focus();
}

// 手动修改主机/端口/用户名时取消选中，避免覆盖到旧账户
['fHost', 'fPort', 'fUser'].forEach((id) => {
  $(id).addEventListener('input', () => {
    if (!state.selectedAccountId) return;
    const acc = state.accounts.find((a) => a.id === state.selectedAccountId);
    if (!acc) return;
    const port = parseInt($('fPort').value || '22', 10);
    if ($('fHost').value.trim() !== acc.host || port !== acc.port || $('fUser').value.trim() !== acc.username) {
      state.selectedAccountId = null;
      renderAccounts();
    }
  });
});

async function saveAccountAfterConnect({ host, port, username, password, key, remember, accountId }) {
  try {
    const payload = { host, port, username, remember_password: !!remember };
    if (accountId) payload.id = accountId;
    if (remember) {
      payload.password = password || '';
      payload.key = key || '';
    }
    await api('/api/accounts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    await loadAccounts();
  } catch (err) {
    toast('保存账户失败：' + err.message, 'err');
  }
}

$('togglePw').onclick = () => {
  const inp = $('fPass');
  const show = inp.type === 'password';
  inp.type = show ? 'text' : 'password';
  $('togglePw').textContent = show ? '隐藏' : '显示';
};

$('connectForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const host = $('fHost').value.trim();
  const port = parseInt($('fPort').value || '22', 10);
  const username = $('fUser').value.trim();
  const password = $('fPass').value;
  const key = $('fKey').value.trim();
  const remember = $('fRemember').checked;
  const accountId = state.selectedAccountId;

  $('connectError').textContent = '';
  if (!host || !username) {
    $('connectError').textContent = '请填写主机地址和用户名';
    return;
  }
  if (!password && !key) {
    $('connectError').textContent = '请填写 SSH 密码，或展开填写私钥';
    return;
  }
  const btn = $('btnConnect');
  btn.disabled = true;
  btn.textContent = '正在连接…';
  try {
    const res = await api('/api/connect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        host, port, username,
        password: password || null,
        key: key || null,
        account_id: accountId || null,
      }),
    });
    state.sid = res.sid;
    state.host = res.host;
    state.port = res.port;
    state.user = res.username;
    await saveAccountAfterConnect({ host: res.host, port: res.port, username: res.username, password, key, remember, accountId });
    enterWorkspace();
  } catch (err) {
    $('connectError').textContent = err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = '连接远程机器';
  }
});

/* ============================================================
 * 进入工作台
 * ============================================================ */
function enterWorkspace() {
  $('connectView').classList.add('hidden');
  $('workspace').classList.remove('hidden');
  $('connText').textContent = `${state.user}@${state.host}:${state.port}`;
  $('connPill').classList.add('ok');
  state.logs = [];
  state.desktopAutoTried = false;
  state.provisioning = false;
  state.userChoseDesk = false;
  state.fsHome = '/'; state.fsPath = ''; state.fsParent = ''; state.fsEntries = []; state.fsPlaces = [];
  state.sessionStart = Date.now();
  renderLogs();
  connectEvents();
  initTerminal();
  switchView('desktop');
  // 默认进入「文件桌面」（磁盘与文件图标映射，立即可用），同时在后台自动检测远程图形桌面
  switchDeskMode('files', { user: false });
  setVncStatus('正在后台检测远程图形桌面…');
  resetVncOverlay();
  renderFsPathBar();
  renderFsEntries();
  loadFsPlaces({ autoOpen: true, log: true });
  // 预取配置详情(不写日志)
  loadSystemInfo(false);
  setTimeout(() => autoStartDesktop(), 150);
}

function leaveWorkspace() {
  closeTerminalWs();
  if (state.eventsWs) { try { state.eventsWs.close(); } catch (_) {} state.eventsWs = null; }
  closeVnc();
  // 停止所有训练页轮询，释放内嵌 WebUI iframe，避免断开后后台继续空转
  try { trStopTimers(); } catch (_) {}
  try { if (tr._batchAbort) tr._batchAbort.abort(); } catch (_) {}
  ['installPoll', 'taskTimer', 'mpTimer'].forEach((k) => {
    if (tr[k]) { clearInterval(tr[k]); tr[k] = null; }
  });
  try {
    const f = $('trWebuiFrame');
    if (f) { f.dataset.currentSrc = ''; f.src = 'about:blank'; f.classList.add('hidden'); }
    $('trIframeEmpty').classList.remove('hidden');
    tr.webuiDanlu = null;
    tr.initialized = false;
    tr._cardsSig = ''; tr._iconSig = ''; tr._outSig = ''; tr._jobsSig = '';
    tr.outItems = []; tr.outSelected = new Set();
    tr.downloadDirHandle = null; tr.downloadDirName = '';
    tr.webuiPausedUrl = ''; tr._compRunning = false;
    tr._healthFails = 0;
    tr.jobs = []; tr.danlus = []; tr.overview = null;
  } catch (_) {}
  state.desktopAutoTried = false;
  state.provisioning = false;
  state.userChoseDesk = false;
  state.fsPath = ''; state.fsParent = ''; state.fsEntries = []; state.fsPlaces = [];
  hideFsMenu();
  $('previewModal').classList.add('hidden');
  $('workspace').classList.add('hidden');
  $('connectView').classList.remove('hidden');
  $('connPill').classList.remove('ok');
  $('fPass').value = '';
  $('connectError').textContent = '';
  state.sid = null;
  state.currentPath = '';
  state.parentPath = '';
  state.logs = [];
  $('sysDrawer').classList.remove('open');
  $('sysDrawerMask').classList.add('hidden');
  resetVncOverlay();
  loadAccounts();
}

$('btnDisconnect').onclick = async () => {
  if (!state.sid) return;
  try { await api(`/api/disconnect/${state.sid}`, { method: 'POST' }); } catch (_) {}
  leaveWorkspace();
  toast('已断开 SSH 连接');
};

/* ============================================================
 * 视图切换
 * ============================================================ */
function switchView(name) {
  document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.dataset.view === name));
  document.querySelectorAll('.view').forEach((v) => v.classList.toggle('active', v.id === `view-${name}`));
  if (typeof trOnViewSwitch === 'function') trOnViewSwitch(name);
  if (name === 'terminal') {
    setTimeout(() => { if (state.fitAddon) { try { state.fitAddon.fit(); } catch (_) {} } state.term && state.term.focus(); }, 30);
  } else if (state.term) {
    try { state.term.blur(); } catch (_) { /* ignore */ }
  }
  if (name === 'files' && !state.currentPath) {
    loadFiles('.');
  }
}
$('tabs').addEventListener('click', (e) => {
  const btn = e.target.closest('.tab');
  if (btn) switchView(btn.dataset.view);
});

/* ============================================================
 * 终端
 * ============================================================ */
function initTerminal() {
  if (state.term) {
    try { state.term.dispose(); } catch (_) {}
    state.term = null;
  }
  const term = new Terminal({
    cursorBlink: true,
    fontSize: 14,
    fontFamily: '"JetBrains Mono", "Cascadia Code", Consolas, monospace',
    theme: XTERM_THEMES[currentTheme()],
    scrollback: 5000,
    allowProposedApi: true,
  });
  const fitAddon = new FitAddon.FitAddon();
  term.loadAddon(fitAddon);
  term.open($('terminal'));
  state.term = term;
  state.fitAddon = fitAddon;

  term.onResize(({ cols, rows }) => {
    if (state.termWs && state.termWs.readyState === WebSocket.OPEN) {
      state.termWs.send(JSON.stringify({ type: 'resize', cols, rows }));
    }
  });

  setTimeout(() => {
    try { fitAddon.fit(); } catch (_) {}
    connectTerminalWs();
  }, 60);

  term.onData((data) => {
    if (state.termWs && state.termWs.readyState === WebSocket.OPEN) {
      state.termWs.send(JSON.stringify({ type: 'input', data }));
    }
  });

  if (!window.__termResizeBound) {
    window.__termResizeBound = true;
    window.addEventListener('resize', () => {
      if ($('view-terminal').classList.contains('active') && state.fitAddon) {
        try { state.fitAddon.fit(); } catch (_) {}
      }
    });
  }
}

function connectTerminalWs() {
  closeTerminalWs();
  if (!state.sid) return;
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const cols = state.term ? state.term.cols : 100;
  const rows = state.term ? state.term.rows : 30;
  const ws = new WebSocket(`${proto}://${location.host}/ws/term/${state.sid}?cols=${cols}&rows=${rows}`);
  ws.binaryType = 'arraybuffer';
  state.termWs = ws;

  ws.onopen = () => {
    if (state.term) {
      state.term.focus();
      try {
        ws.send(JSON.stringify({ type: 'resize', cols: state.term.cols, rows: state.term.rows }));
      } catch (_) { /* ignore */ }
    }
  };
  ws.onmessage = (ev) => {
    if (typeof ev.data === 'string') {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === 'error') toast(msg.message, 'err');
      } catch (_) {}
      return;
    }
    if (state.term) state.term.write(new Uint8Array(ev.data));
  };
  ws.onclose = () => {
    if (state.termWs === ws && state.sid && state.term) {
      state.term.writeln('\r\n\x1b[33m[连接已关闭]\x1b[0m');
    }
  };
}

function closeTerminalWs() {
  if (state.termWs) {
    try { state.termWs.onclose = null; state.termWs.close(); } catch (_) {}
    state.termWs = null;
  }
}

/* ============================================================
 * 文件管理
 * ============================================================ */
async function loadFiles(path) {
  if (!state.sid) return;
  try {
    const res = await api(`/api/files/${state.sid}/list?path=${enc(path || '.')}`);
    state.currentPath = res.path;
    state.parentPath = res.parent;
    $('pathInput').value = res.path;
    renderFiles(res.entries);
  } catch (err) {
    toast(err.message, 'err');
  }
}

function renderFiles(entries) {
  const tbody = $('fileList');
  tbody.innerHTML = '';
  $('fileEmpty').classList.toggle('hidden', entries.length > 0);
  entries.forEach((item) => {
    const tr = document.createElement('tr');

    // 名称
    const tdName = document.createElement('td');
    const nameEl = document.createElement('span');
    nameEl.className = 'fname' + (item.is_dir ? ' dir' : '');
    const icon = document.createElement('span');
    icon.className = 'icon';
    icon.innerHTML = item.is_dir ? svgIcon('folder') : fileIcon(item.name);
    const text = document.createElement('span');
    text.textContent = item.name;
    nameEl.append(icon, text);
    if (item.is_dir) {
      nameEl.onclick = () => loadFiles(item.path);
    } else {
      nameEl.title = item.path;
    }
    tdName.appendChild(nameEl);

    const tdSize = document.createElement('td');
    tdSize.className = 'fsize';
    tdSize.textContent = item.is_dir ? '-' : fmtBytes(item.size);

    const tdTime = document.createElement('td');
    tdTime.className = 'ftime';
    tdTime.textContent = item.mtime || '-';

    const tdOps = document.createElement('td');
    const ops = document.createElement('div');
    ops.className = 'fops';

    if (!item.is_dir) {
      ops.appendChild(miniBtn('下载', () => downloadFile(item.path), false));
      ops.appendChild(miniBtn('编辑', () => openEditor(item.path), false));
    }
    ops.appendChild(miniBtn('重命名', () => renameFile(item.path), false));
    ops.appendChild(miniBtn('删除', () => deleteFile(item.path), true));
    tdOps.appendChild(ops);

    tr.append(tdName, tdSize, tdTime, tdOps);
    tbody.appendChild(tr);
  });
}

function fileIcon(name) {
  const ext = (name.split('.').pop() || '').toLowerCase();
  if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg'].includes(ext)) return svgIcon('image');
  if (['zip', 'rar', '7z', 'tar', 'gz', 'bz2', 'xz'].includes(ext)) return svgIcon('box');
  if (['mp4', 'mkv', 'avi', 'mov'].includes(ext)) return svgIcon('play');
  return svgIcon('file');
}

function miniBtn(label, handler, red) {
  const b = document.createElement('button');
  b.className = 'mini-btn' + (red ? ' red' : '');
  b.textContent = label;
  b.onclick = handler;
  return b;
}

function downloadFile(path) {
  const a = document.createElement('a');
  a.href = `/api/files/${state.sid}/download?path=${enc(path)}`;
  a.download = '';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

async function renameFile(path) {
  const oldName = path.split('/').pop();
  const newName = prompt('新名称：', oldName);
  if (!newName || newName === oldName) return;
  const dir = path.slice(0, path.length - oldName.length);
  try {
    await api(`/api/files/${state.sid}/rename`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ old: path, new: dir + newName }),
    });
    toast('已重命名', 'ok');
    loadFiles(state.currentPath);
  } catch (err) { toast(err.message, 'err'); }
}

async function deleteFile(path) {
  const name = path.split('/').pop();
  if (!confirm(`确定删除「${name}」吗？文件夹会连同里面所有内容一起删除。`)) return;
  try {
    await api(`/api/files/${state.sid}/delete`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paths: [path] }),
    });
    toast('已删除', 'ok');
    loadFiles(state.currentPath);
  } catch (err) { toast(err.message, 'err'); }
}

$('btnUp').onclick = () => { if (state.parentPath) loadFiles(state.parentPath); };
$('btnGo').onclick = () => loadFiles($('pathInput').value.trim() || '.');
$('pathInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') loadFiles($('pathInput').value.trim() || '.'); });
$('btnRefresh').onclick = () => loadFiles(state.currentPath || '.');
$('btnMkdir').onclick = async () => {
  const name = prompt('新文件夹名称：');
  if (!name) return;
  try {
    await api(`/api/files/${state.sid}/mkdir`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: `${state.currentPath}/${name}` }),
    });
    toast('已创建文件夹', 'ok');
    loadFiles(state.currentPath);
  } catch (err) { toast(err.message, 'err'); }
};

/* -------- 上传 -------- */
$('btnUpload').onclick = () => $('fileInput').click();
$('fileInput').addEventListener('change', (e) => {
  if (e.target.files.length) uploadFiles(e.target.files);
  e.target.value = '';
});

function uploadFiles(fileList) {
  if (!state.sid) return;
  const files = Array.from(fileList);
  const fd = new FormData();
  fd.append('path', state.currentPath || '.');
  files.forEach((f) => fd.append('files', f, f.name));

  const box = $('uploadProgress');
  const bar = $('uploadBar');
  const txt = $('uploadText');
  box.classList.remove('hidden');
  bar.style.width = '0%';
  txt.textContent = `正在上传 ${files.length} 个文件…`;

  const xhr = new XMLHttpRequest();
  xhr.open('POST', `/api/files/${state.sid}/upload`);
  xhr.upload.onprogress = (ev) => {
    if (ev.lengthComputable) {
      const pct = Math.round((ev.loaded / ev.total) * 100);
      bar.style.width = pct + '%';
      txt.textContent = `正在上传 ${files.length} 个文件… ${pct}% (${fmtBytes(ev.loaded)} / ${fmtBytes(ev.total)})`;
    }
  };
  xhr.onload = () => {
    box.classList.add('hidden');
    if (xhr.status >= 200 && xhr.status < 300) {
      toast(`已上传 ${files.length} 个文件`, 'ok');
      loadFiles(state.currentPath);
    } else {
      let msg = `上传失败 (${xhr.status})`;
      try { msg = JSON.parse(xhr.responseText).detail || msg; } catch (_) {}
      toast(msg, 'err');
    }
  };
  xhr.onerror = () => {
    box.classList.add('hidden');
    toast('上传失败：网络错误', 'err');
  };
  xhr.send(fd);
}

/* -------- 拖拽上传 -------- */
(function initDragDrop() {
  const panel = $('dropZone');
  let depth = 0;
  panel.addEventListener('dragenter', (e) => {
    if (!e.dataTransfer || !Array.from(e.dataTransfer.types).includes('Files')) return;
    e.preventDefault();
    depth++;
    panel.classList.add('dragging');
  });
  panel.addEventListener('dragover', (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types).includes('Files')) e.preventDefault();
  });
  panel.addEventListener('dragleave', () => {
    depth = Math.max(0, depth - 1);
    if (depth === 0) panel.classList.remove('dragging');
  });
  panel.addEventListener('drop', (e) => {
    e.preventDefault();
    depth = 0;
    panel.classList.remove('dragging');
    if (e.dataTransfer && e.dataTransfer.files.length) uploadFiles(e.dataTransfer.files);
  });
})();

/* -------- 在线编辑 -------- */
async function openEditor(path) {
  try {
    const res = await api(`/api/files/${state.sid}/read?path=${enc(path)}&log=1`);
    $('editorPath').textContent = res.path;
    $('editorContent').value = res.content;
    $('editorModal').classList.remove('hidden');
    $('editorContent').focus();
    return true;
  } catch (err) { toast(err.message, 'err'); return false; }
}
$('btnEditorClose').onclick = () => $('editorModal').classList.add('hidden');
$('btnEditorSave').onclick = async () => {
  const path = $('editorPath').textContent;
  try {
    await api(`/api/files/${state.sid}/write`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path, content: $('editorContent').value }),
    });
    toast('已保存', 'ok');
    $('editorModal').classList.add('hidden');
  } catch (err) { toast(err.message, 'err'); }
};

/* ============================================================
 * 配置详情（右上角）
 * ============================================================ */
async function loadSystemInfo(writeLog) {
  if (!state.sid) return;
  const body = $('sysBody');
  body.innerHTML = '<div class="sys-loading">正在读取远程机器硬件信息…</div>';
  try {
    const info = await api(`/api/system/${state.sid}?log=${writeLog ? 1 : 0}`);
    state.systemInfo = info;
    $('sysHostLabel').textContent = `${info.login_user}@${info.hostname || state.host} · ${info.host}`;
    renderSystemInfo(info);
  } catch (err) {
    body.innerHTML = `<div class="sys-loading">读取失败：${escapeHtml(err.message)}</div>`;
  }
}

function renderSystemInfo(info) {
  const mem = info.memory;
  const cards = [];

  cards.push(`
    <div class="sys-hero">
      <div class="sys-os-icon">${svgIcon('monitor')}</div>
      <div>
        <h3>${escapeHtml(info.hostname || info.host)}</h3>
        <p>${escapeHtml(info.os || '')}</p>
        <p>${escapeHtml(info.kernel || '')} · ${escapeHtml(info.arch || '')}</p>
      </div>
    </div>`);

  cards.push(`
    <div class="sys-card">
      <h4>系统</h4>
      <div class="kv"><span class="k">登录用户</span><span class="v">${escapeHtml(info.login_user || '-')}</span></div>
      <div class="kv"><span class="k">IP 地址</span><span class="v">${escapeHtml((info.ips || []).join(', ') || '-')}</span></div>
      <div class="kv"><span class="k">运行时间</span><span class="v">${escapeHtml(info.uptime || '-')}</span></div>
      <div class="kv"><span class="k">采集时间</span><span class="v">${escapeHtml(info.collected_at || '-')}</span></div>
    </div>`);

  cards.push(`
    <div class="sys-card">
      <h4>CPU</h4>
      <div class="kv"><span class="k">型号</span><span class="v">${escapeHtml(info.cpu_model || '-')}</span></div>
      <div class="kv"><span class="k">核心数</span><span class="v">${info.cpu_cores || '-'} 核</span></div>
      <div class="kv"><span class="k">负载 (1/5/15 分钟)</span><span class="v">${(info.load || []).join(' / ') || '-'}</span></div>
    </div>`);

  if (mem) {
    cards.push(`
      <div class="sys-card">
        <h4>内存</h4>
        <div class="meter"><i style="width:${Math.min(100, mem.percent)}%"></i></div>
        <div class="meter-label"><span>已用 ${escapeHtml(mem.used_h)} / ${escapeHtml(mem.total_h)}</span><span>${mem.percent}%</span></div>
        <div class="kv"><span class="k">可用</span><span class="v">${escapeHtml(mem.available_h)}</span></div>
      </div>`);
  }

  const disks = info.disks || [];
  cards.push(`
    <div class="sys-card">
      <h4>磁盘 (${disks.length})</h4>
      ${disks.length ? disks.map((d) => `
        <div class="disk-item">
          <div class="disk-top"><span>${escapeHtml(d.mount)}</span><span>${escapeHtml(d.used_h)} / ${escapeHtml(d.total_h)} (${d.percent}%)</span></div>
          <div class="meter"><i style="width:${Math.min(100, d.percent)}%"></i></div>
          <div class="disk-mount">${escapeHtml(d.filesystem)}</div>
        </div>`).join('') : '<div class="kv"><span class="k">无数据</span><span class="v">-</span></div>'}
    </div>`);

  const gpus = info.gpus || [];
  cards.push(`
    <div class="sys-card">
      <h4>显卡 (${gpus.length})</h4>
      ${gpus.length ? gpus.map((g) => `
        <div class="gpu-item">
          <div>${escapeHtml(g.name)}</div>
          <div class="gpu-stats">显存 ${escapeHtml(g.mem_used)} / ${escapeHtml(g.mem_total)} · 占用 ${escapeHtml(g.util)} · 温度 ${escapeHtml(g.temp)}</div>
        </div>`).join('') : '<div class="kv"><span class="k">未检测到 GPU</span><span class="v">-</span></div>'}
    </div>`);

  $('sysBody').innerHTML = cards.join('');
}

function openSysDrawer() {
  $('sysDrawer').classList.add('open');
  $('sysDrawerMask').classList.remove('hidden');
  loadSystemInfo(true);
}
function closeSysDrawer() {
  $('sysDrawer').classList.remove('open');
  $('sysDrawerMask').classList.add('hidden');
}
$('btnSysInfo').onclick = openSysDrawer;
$('btnSysClose').onclick = closeSysDrawer;
$('sysDrawerMask').onclick = closeSysDrawer;
$('btnSysRefresh').onclick = () => loadSystemInfo(true);

/* ============================================================
 * 文件桌面：把对面机器的磁盘与文件以图标映射到前端
 * ============================================================ */
const IMG_EXTS = ['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg', 'ico', 'avif'];
const TEXT_EXTS = ['txt', 'md', 'markdown', 'py', 'js', 'mjs', 'ts', 'tsx', 'jsx', 'json', 'jsonl', 'sh', 'bash', 'zsh',
  'css', 'scss', 'html', 'htm', 'xml', 'yml', 'yaml', 'toml', 'ini', 'conf', 'cfg', 'env', 'csv', 'tsv', 'log',
  'c', 'cc', 'cpp', 'h', 'hpp', 'go', 'rs', 'java', 'kt', 'lua', 'php', 'rb', 'sql', 'dockerfile', 'makefile', 'gitignore'];

function extOf(name) {
  const idx = (name || '').lastIndexOf('.');
  return idx > 0 ? name.slice(idx + 1).toLowerCase() : '';
}

function fileGlyph(name, isDir) {
  if (isDir) return svgIcon('folder');
  const ext = extOf(name);
  if (IMG_EXTS.includes(ext)) return svgIcon('image');
  if (['zip', 'rar', '7z', 'tar', 'gz', 'bz2', 'xz'].includes(ext)) return svgIcon('box');
  if (['mp4', 'mkv', 'avi', 'mov', 'webm'].includes(ext)) return svgIcon('play');
  if (['mp3', 'wav', 'flac', 'ogg', 'm4a'].includes(ext)) return svgIcon('music');
  if (['pt', 'pth', 'ckpt', 'safetensors', 'bin', 'onnx', 'h5', 'pb', 'gguf'].includes(ext)) return svgIcon('layers');
  if (['exe', 'msi', 'deb', 'rpm', 'appimage'].includes(ext)) return svgIcon('settings');
  return svgIcon('fileText');
}

function placeGlyph(kind) {
  if (kind === 'home') return svgIcon('home');
  if (kind === 'dir') return svgIcon('folder');
  return svgIcon('disk');
}

function joinRemotePath(base, name) {
  return `${(base || '/').replace(/\/+$/, '')}/${name}`;
}

function selectFsIcon(el) {
  document.querySelectorAll('#fsDesktop .fs-icon.selected').forEach((n) => n.classList.remove('selected'));
  if (el) el.classList.add('selected');
}

function renderFsPlaces() {
  const grid = $('fsPlacesGrid');
  grid.innerHTML = '';
  state.fsPlaces.forEach((p) => {
    const el = document.createElement('div');
    el.className = `fs-icon fs-place kind-${p.kind}`;
    el.dataset.path = p.path;
    const sub = p.total
      ? `${p.percent}% · 剩 ${fmtBytes(p.avail)}`
      : (p.kind === 'dir' ? '文件夹' : p.path);
    el.innerHTML = `<div class="fs-glyph">${placeGlyph(p.kind)}</div>
      <div class="fs-name">${escapeHtml(p.name)}</div>
      <div class="fs-sub">${escapeHtml(sub)}</div>
      ${p.total ? `<div class="fs-meter"><i style="width:${Math.min(100, p.percent || 0)}%"></i></div>` : ''}`;
    el.title = `${p.name}\n${p.path}${p.filesystem ? `\n文件系统：${p.filesystem}` : ''}${p.total ? `\n已用 ${fmtBytes(p.used)} / 共 ${fmtBytes(p.total)}（${p.percent}%）` : ''}\n双击打开 · 右键更多操作`;
    el.addEventListener('click', (e) => { e.stopPropagation(); selectFsIcon(el); });
    el.addEventListener('dblclick', () => openFsPath(p.path));
    el.addEventListener('contextmenu', (e) => {
      e.preventDefault(); e.stopPropagation();
      selectFsIcon(el);
      showFsMenu(e, { type: 'place', place: p });
    });
    grid.appendChild(el);
  });
}

function renderFsEntries() {
  const grid = $('fsGrid');
  grid.innerHTML = '';
  const entries = state.fsEntries || [];
  $('fsEmpty').classList.toggle('hidden', entries.length > 0 || !state.fsPath);
  $('fsDirTitle').innerHTML = svgIcon('folder') + ' ' + escapeHtml(state.fsPath || '当前文件夹');
  $('fsDirMeta').textContent = state.fsPath ? `${entries.length} 项` : '';
  entries.forEach((item) => {
    const el = document.createElement('div');
    el.className = 'fs-icon' + (item.is_dir ? ' is-dir' : '');
    el.dataset.path = item.path;
    const glyph = item.is_link && !item.is_dir ? svgIcon('link') : fileGlyph(item.name, item.is_dir);
    const sub = item.is_dir ? (item.is_link ? '快捷链接' : '文件夹') : item.size_h;
    el.innerHTML = `<div class="fs-glyph">${glyph}</div>
      <div class="fs-name">${escapeHtml(item.name)}</div>
      <div class="fs-sub">${escapeHtml(sub)}</div>`;
    el.title = `${item.name}\n${item.path}\n${item.is_dir ? '文件夹' : '文件 ' + item.size_h}${item.mtime ? ' · ' + item.mtime : ''}\n双击打开 · 右键更多操作`;
    el.addEventListener('click', (e) => { e.stopPropagation(); selectFsIcon(el); });
    el.addEventListener('dblclick', () => { if (item.is_dir) openFsPath(item.path); else openFsFile(item); });
    el.addEventListener('contextmenu', (e) => {
      e.preventDefault(); e.stopPropagation();
      selectFsIcon(el);
      showFsMenu(e, { type: 'entry', entry: item });
    });
    grid.appendChild(el);
  });
}

function renderFsPathBar() {
  const bar = $('fsPathBar');
  bar.innerHTML = '';
  const path = state.fsPath || '';
  if (!path) {
    bar.innerHTML = '<span class="fs-crumb current">加载中…</span>';
    $('fsBtnUp').disabled = true;
    return;
  }
  const rootBtn = document.createElement('button');
  rootBtn.type = 'button'; rootBtn.className = 'fs-crumb' + (path === '/' ? ' current' : ''); rootBtn.textContent = '根目录 /';
  rootBtn.onclick = () => openFsPath('/');
  bar.appendChild(rootBtn);
  let acc = '';
  path.split('/').filter(Boolean).forEach((seg, idx, arr) => {
    acc += '/' + seg;
    const sep = document.createElement('span'); sep.className = 'fs-crumb-sep'; sep.textContent = '/';
    bar.appendChild(sep);
    const target = acc;
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'fs-crumb' + (idx === arr.length - 1 ? ' current' : '');
    b.textContent = seg;
    b.onclick = () => openFsPath(target);
    bar.appendChild(b);
  });
  $('fsBtnUp').disabled = !state.fsParent || state.fsPath === '/';
}

async function openFsPath(path, { log = true } = {}) {
  if (!state.sid) return;
  const target = path || state.fsHome || '/';
  try {
    const res = await api(`/api/files/${state.sid}/list?path=${enc(target)}${log ? '&log=1' : ''}`);
    state.fsPath = res.path;
    state.fsParent = res.parent;
    state.fsEntries = res.entries || [];
    renderFsPathBar();
    renderFsEntries();
    const sc = $('fsScroll');
    if (sc) sc.scrollTop = 0;
  } catch (err) {
    toast(`打开 ${target} 失败：${err.message}`, 'err');
  }
}

async function loadFsPlaces({ autoOpen = false, log = false } = {}) {
  if (!state.sid) return;
  try {
    const res = await api(`/api/desktop/${state.sid}/places?log=${log ? 1 : 0}`);
    state.fsPlaces = res.places || [];
    state.fsHome = res.home || '/';
    $('fsPlacesMeta').textContent = `${state.fsPlaces.length} 个位置 · 用户 ${res.user || '-'}`;
    renderFsPlaces();
    if (autoOpen) await openFsPath(state.fsHome, { log: false });
  } catch (err) {
    toast('读取磁盘位置失败：' + err.message, 'err');
  }
}

function refreshFsDesktop() {
  loadFsPlaces({ log: false });
  if (state.fsPath) openFsPath(state.fsPath, { log: false });
}

/* -------- 打开文件：图片预览 / 文本编辑 / 其它下载 -------- */
function openPreview(item) {
  $('previewPath').textContent = item.path;
  const img = $('previewImg');
  img.onerror = () => {
    $('previewModal').classList.add('hidden');
    toast('该图片无法预览，已改为下载', 'err');
    downloadFile(item.path);
  };
  img.src = `/api/files/${state.sid}/download?path=${enc(item.path)}&preview=1&_=${Date.now()}`;
  $('previewModal').classList.remove('hidden');
}
$('btnPreviewClose').onclick = () => $('previewModal').classList.add('hidden');
$('btnPreviewDownload').onclick = () => {
  const p = $('previewPath').textContent;
  if (p && p !== '—') downloadFile(p);
};

async function openFsFile(item) {
  const ext = extOf(item.name);
  if (IMG_EXTS.includes(ext)) { openPreview(item); return; }
  const size = item.size || 0;
  const isText = TEXT_EXTS.includes(ext) || ext === '' || size <= 128 * 1024;
  if (isText && size <= 2 * 1024 * 1024) {
    const ok = await openEditor(item.path);
    if (ok) return;
  }
  // 大文件 / 二进制文件：直接下载到本地
  downloadFile(item.path);
  if (!isText || size > 2 * 1024 * 1024) toast('文件较大或非文本，已开始下载', '');
}

/* -------- 右键菜单 -------- */
function hideFsMenu() {
  const m = $('fsMenu');
  if (m) m.classList.add('hidden');
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast('已复制路径：' + text, 'ok');
  } catch (_) {
    const ta = document.createElement('textarea');
    ta.value = text; document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); toast('已复制路径', 'ok'); } catch (e) { toast('复制失败', 'err'); }
    ta.remove();
  }
}

function fsRename(item) {
  const oldName = item.name;
  const newName = prompt('重命名为：', oldName);
  if (!newName || !newName.trim() || newName.trim() === oldName) return;
  const dir = item.path.slice(0, item.path.length - oldName.length);
  api(`/api/files/${state.sid}/rename`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ old: item.path, new: dir + newName.trim() }),
  }).then(() => { toast('已重命名', 'ok'); refreshFsDesktop(); }).catch((err) => toast(err.message, 'err'));
}

function fsDelete(item) {
  const tip = item.is_dir ? '文件夹会连同里面所有内容一起删除。' : '';
  if (!confirm(`确定删除「${item.name}」吗？${tip}`)) return;
  api(`/api/files/${state.sid}/delete`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ paths: [item.path] }),
  }).then(() => { toast('已删除', 'ok'); refreshFsDesktop(); }).catch((err) => toast(err.message, 'err'));
}

async function fsMkdir(targetPath) {
  if (!state.sid) return;
  const base = targetPath || state.fsPath;
  const name = prompt(`在 ${base} 下新建文件夹，名称：`);
  if (!name || !name.trim()) return;
  if (name.includes('/')) { toast('文件夹名不能包含 /', 'err'); return; }
  try {
    await api(`/api/files/${state.sid}/mkdir`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: joinRemotePath(base, name.trim()) }),
    });
    toast('已新建文件夹', 'ok');
    refreshFsDesktop();
  } catch (err) { toast(err.message, 'err'); }
}

async function fsNewFile() {
  if (!state.sid) return;
  const name = prompt(`在 ${state.fsPath} 下新建文本文件，名称：`, '新建文本.txt');
  if (!name || !name.trim()) return;
  if (name.includes('/')) { toast('文件名不能包含 /', 'err'); return; }
  try {
    await api(`/api/files/${state.sid}/write`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: joinRemotePath(state.fsPath, name.trim()), content: '' }),
    });
    toast('已新建文件', 'ok');
    refreshFsDesktop();
  } catch (err) { toast(err.message, 'err'); }
}

function showFsMenu(evt, target) {
  const menu = $('fsMenu');
  menu.innerHTML = '';
  const items = [];
  if (target.type === 'entry') {
    const item = target.entry;
    if (item.is_dir) {
      items.push({ ic: 'folder', label: '打开文件夹', fn: () => openFsPath(item.path) });
      items.push({ ic: 'upload', label: '上传文件到此文件夹', fn: () => pickFsUpload(item.path) });
      items.push({ ic: 'folder', label: '在此新建文件夹', fn: () => fsMkdir(item.path) });
    } else {
      const img = IMG_EXTS.includes(extOf(item.name));
      items.push({ label: img ? '预览图片' : '打开 / 编辑', ic: img ? 'image' : 'edit', fn: () => openFsFile(item) });
      items.push({ label: '下载到本地', ic: 'download', fn: () => downloadFile(item.path) });
    }
    items.push({ sep: true });
    items.push({ label: '重命名', ic: 'edit', fn: () => fsRename(item) });
    items.push({ label: '删除', ic: 'trash', danger: true, fn: () => fsDelete(item) });
    items.push({ label: '复制路径', ic: 'file', fn: () => copyText(item.path) });
  } else if (target.type === 'place') {
    const place = target.place;
    items.push({ label: '打开此位置', ic: 'folder', fn: () => openFsPath(place.path) });
    items.push({ label: '上传文件到此位置', ic: 'upload', fn: () => pickFsUpload(place.path) });
    items.push({ sep: true });
    items.push({ label: '复制路径', ic: 'file', fn: () => copyText(place.path) });
    items.push({ ic: 'refresh', label: '刷新磁盘信息', fn: () => loadFsPlaces({ log: false }) });
  } else {
    items.push({ ic: 'refresh', label: '刷新', fn: refreshFsDesktop });
    items.push({ ic: 'folder', label: '新建文件夹', fn: () => fsMkdir(state.fsPath) });
    items.push({ ic: 'file', label: '新建文本文件', fn: fsNewFile });
    items.push({ ic: 'upload', label: '上传文件到当前文件夹', fn: () => pickFsUpload(state.fsPath) });
    items.push({ sep: true });
    items.push({ ic: 'home', label: '回到主目录', fn: () => openFsPath(state.fsHome) });
    items.push({ label: '复制当前路径', ic: 'file', fn: () => copyText(state.fsPath) });
  }
  items.forEach((it) => {
    if (it.sep) {
      const d = document.createElement('div'); d.className = 'fs-menu-sep'; menu.appendChild(d);
      return;
    }
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'fs-menu-item' + (it.danger ? ' danger' : '');
    b.innerHTML = (it.ic ? svgIcon(it.ic, 15) : '') + '<span>' + escapeHtml(it.label) + '</span>';
    b.onclick = (e) => { e.stopPropagation(); hideFsMenu(); it.fn(); };
    menu.appendChild(b);
  });
  menu.classList.remove('hidden');
  menu.style.left = '0px'; menu.style.top = '0px';
  const rect = menu.getBoundingClientRect();
  const x = Math.max(4, Math.min(evt.clientX, window.innerWidth - rect.width - 8));
  const y = Math.max(4, Math.min(evt.clientY, window.innerHeight - rect.height - 8));
  menu.style.left = `${x}px`;
  menu.style.top = `${y}px`;
}

/* -------- 文件桌面上传（按钮 / 右键 / 拖拽） -------- */
function pickFsUpload(targetPath) {
  state.fsUploadTarget = targetPath || state.fsPath || '/';
  $('fsFileInput').value = '';
  $('fsFileInput').click();
}

$('fsFileInput').addEventListener('change', (e) => {
  if (e.target.files.length) fsUploadFiles(e.target.files, state.fsUploadTarget || state.fsPath);
  e.target.value = '';
});

function fsUploadFiles(fileList, targetPath) {
  if (!state.sid) return;
  const files = Array.from(fileList);
  if (!files.length) return;
  const target = targetPath || state.fsPath || '/';
  const fd = new FormData();
  fd.append('path', target);
  files.forEach((f) => fd.append('files', f, f.name));
  const box = $('fsProgress'), bar = $('fsUploadBar'), txt = $('fsUploadText');
  box.classList.remove('hidden');
  bar.style.width = '0%';
  txt.textContent = `正在上传 ${files.length} 个文件到 ${target}…`;
  const xhr = new XMLHttpRequest();
  xhr.open('POST', `/api/files/${state.sid}/upload`);
  xhr.upload.onprogress = (ev) => {
    if (ev.lengthComputable) {
      const pct = Math.round((ev.loaded / ev.total) * 100);
      bar.style.width = pct + '%';
      txt.textContent = `正在上传 ${files.length} 个文件到 ${target}… ${pct}% (${fmtBytes(ev.loaded)} / ${fmtBytes(ev.total)})`;
    }
  };
  xhr.onload = () => {
    box.classList.add('hidden');
    if (xhr.status >= 200 && xhr.status < 300) {
      toast(`已上传 ${files.length} 个文件到 ${target}`, 'ok');
      refreshFsDesktop();
    } else {
      let msg = `上传失败 (${xhr.status})`;
      try { msg = JSON.parse(xhr.responseText).detail || msg; } catch (_) {}
      toast(msg, 'err');
    }
  };
  xhr.onerror = () => { box.classList.add('hidden'); toast('上传失败：网络错误', 'err'); };
  xhr.send(fd);
}

(function initFsDesktopEvents() {
  const panel = $('fsDesktop');
  // 空白处单击取消选中；空白处右键弹出桌面菜单
  panel.addEventListener('click', (e) => { if (!e.target.closest('.fs-icon')) selectFsIcon(null); });
  panel.addEventListener('contextmenu', (e) => {
    if (e.target.closest('.fs-icon')) return;
    e.preventDefault();
    hideFsMenu();
    showFsMenu(e, { type: 'bg' });
  });
  document.addEventListener('click', hideFsMenu);
  window.addEventListener('resize', hideFsMenu);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { hideFsMenu(); return; }
    if (state.deskMode !== 'files' || !state.sid) return;
    const active = document.activeElement;
    if (active && ['INPUT', 'TEXTAREA', 'SELECT'].includes(active.tagName)) return;
    const sel = document.querySelector('#fsDesktop .fs-icon.selected');
    if (!sel) return;
    const entry = state.fsEntries.find((x) => x.path === sel.dataset.path);
    const place = state.fsPlaces.find((x) => x.path === sel.dataset.path);
    if (e.key === 'Enter') {
      if (entry) { if (entry.is_dir) openFsPath(entry.path); else openFsFile(entry); }
      else if (place) openFsPath(place.path);
    } else if (e.key === 'Delete' && entry) {
      fsDelete(entry);
    }
  });
  let depth = 0;
  panel.addEventListener('dragenter', (e) => {
    if (!e.dataTransfer || !Array.from(e.dataTransfer.types).includes('Files')) return;
    e.preventDefault(); depth++; panel.classList.add('dragging');
  });
  panel.addEventListener('dragover', (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types).includes('Files')) { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; }
  });
  panel.addEventListener('dragleave', () => { depth = Math.max(0, depth - 1); if (depth === 0) panel.classList.remove('dragging'); });
  panel.addEventListener('drop', (e) => {
    e.preventDefault(); depth = 0; panel.classList.remove('dragging');
    if (e.dataTransfer && e.dataTransfer.files.length) fsUploadFiles(e.dataTransfer.files, state.fsPath);
  });
})();

$('fsBtnUp').onclick = () => { if (state.fsParent && state.fsPath !== '/') openFsPath(state.fsParent); };
$('fsBtnNewFolder').onclick = () => fsMkdir(state.fsPath);
$('fsBtnNewFile').onclick = fsNewFile;
$('fsBtnRefresh').onclick = refreshFsDesktop;
$('fsBtnUpload').onclick = () => pickFsUpload(state.fsPath);

/* -------- 桌面模式切换：文件桌面 / 远程图形桌面 -------- */
function switchDeskMode(mode, { user = true } = {}) {
  const m = mode === 'vnc' ? 'vnc' : 'files';
  state.deskMode = m;
  if (user) state.userChoseDesk = true;
  $('btnDeskFiles').classList.toggle('active', m === 'files');
  $('btnDeskVnc').classList.toggle('active', m === 'vnc');
  $('fsDesktop').classList.toggle('hidden', m !== 'files');
  $('vncContainer').classList.toggle('hidden', m !== 'vnc');
  $('fsActions').classList.toggle('hidden', m !== 'files');
  $('vncActions').classList.toggle('hidden', m !== 'vnc');
  hideFsMenu();
  if (m === 'vnc' && user && !state.rfb && !state.provisioning) {
    provisionDesktop({ manual: true });
  }
}

$('btnDeskFiles').onclick = () => switchDeskMode('files', { user: true });
$('btnDeskVnc').onclick = () => switchDeskMode('vnc', { user: true });

/* ============================================================
 * 远程桌面 (noVNC + SSH 隧道)
 * ============================================================ */
function setVncStatus(text, ok = false) {
  $('vncStatus').textContent = text;
  $('vncStatus').classList.toggle('ok', ok);
}

function showVncOverlay(show) {
  $('vncOverlay').classList.toggle('hidden', !show);
}

function setVncOverlay({ title, text, showRetry = true, showInstall = false, busy = false }) {
  $('vncOverlayTitle').textContent = title;
  $('vncOverlayText').textContent = text;
  $('btnVncRetry').hidden = !showRetry;
  $('btnVncRetry').disabled = !!busy;
  $('btnVncRetry').textContent = busy ? '正在处理，请稍候…' : '重试检测 / 启动远程桌面';
  $('btnVncInstall2').hidden = !showInstall;
  showVncOverlay(true);
}

function resetVncOverlay() {
  setVncOverlay({
    title: '正在接入远程桌面…',
    text: '连接成功后会自动检测并启动对面机器的图形桌面，画面直接在本页展开，操作方式和本地桌面一样。',
  });
}

function closeVnc() {
  if (state.rfb) {
    try { state.rfb.disconnect(); } catch (_) {}
    state.rfb = null;
  }
  $('vncContainer').querySelectorAll('canvas').forEach((c) => c.remove());
  state.vncPort = null;
}

function connectVnc(port) {
  closeVnc();
  state.vncPort = port;
  showVncOverlay(false);
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const url = `${proto}://${location.host}/ws/vnc/${state.sid}?port=${port}`;
  setVncStatus(`正在连接 VNC (端口 ${port})…`);
  try {
    const rfb = new RFB($('vncContainer'), url, { credentials: { password: '' } });
    rfb.scaleViewport = true;
    rfb.resizeSession = false;
    rfb.showDotCursor = true;
    state.rfb = rfb;
    rfb.addEventListener('connect', () => {
      setVncStatus(`远程桌面已连接 · 端口 ${port}`, true);
      showVncOverlay(false);
      if (!state.userChoseDesk && state.deskMode !== 'vnc') {
        switchDeskMode('vnc', { user: false });
        toast('远程图形桌面已连接，已自动展开桌面画面', 'ok');
      } else {
        toast('远程桌面已连接，可直接在画面中操作', 'ok');
      }
    });
    rfb.addEventListener('disconnect', (ev) => {
      if (state.rfb === rfb) {
        const clean = !!(ev.detail && ev.detail.clean);
        state.rfb = null;
        setVncStatus(clean ? '远程桌面已断开' : '远程桌面连接中断');
        setVncOverlay({
          title: clean ? '远程桌面已断开' : '远程桌面连接中断',
          text: '可以点击下方按钮重新接入远程桌面；远端桌面服务仍在运行。',
        });
        $('btnVncRetry').textContent = '重新连接远程桌面';
      }
    });
    rfb.addEventListener('securityfailure', (ev) => {
      const reason = (ev.detail && ev.detail.reason) || '认证失败';
      setVncStatus(`VNC 连接失败：${reason}`);
      setVncOverlay({
        title: 'VNC 连接认证失败',
        text: `远端 VNC 服务拒绝了连接（${reason}）。可点击「重试检测 / 启动远程桌面」重新启动一个无需密码、仅监听 127.0.0.1 的桌面。`,
      });
      toast(`VNC 连接失败：${reason}`, 'err');
    });
    rfb.addEventListener('clipboard', (ev) => {
      if (ev.detail && ev.detail.text) {
        navigator.clipboard && navigator.clipboard.writeText(ev.detail.text).catch(() => {});
        toast('已同步远程剪贴板内容');
      }
    });
  } catch (err) {
    setVncStatus(`连接失败：${err.message}`);
    setVncOverlay({ title: '远程桌面连接失败', text: err.message || '未知错误' });
  }
}

async function provisionDesktop({ manual = false } = {}) {
  if (!state.sid || state.provisioning) return;
  state.provisioning = true;
  const btn = $('btnVncStart');
  btn.disabled = true;
  $('btnVncInstall').disabled = true;
  $('btnVncInstall2').hidden = true;
  setVncStatus('正在检测远端 VNC 服务…');
  if (!state.rfb) {
    setVncOverlay({
      title: '正在接入远程桌面…',
      text: '正在检查对面机器是否已有 VNC 服务；没有的话会尝试自动启动 x11vnc / vncserver 虚拟桌面。',
      showRetry: false,
      busy: true,
    });
  }
  try {
    const res = await api(`/api/desktop/${state.sid}/provision`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    if (res.ok) {
      setVncStatus(res.message || `VNC 已就绪，端口 ${res.port}`);
      connectVnc(res.port);
    } else {
      const needsInstall = !!res.needs_install;
      setVncStatus(`远程图形桌面不可用：${res.message || '未检测到 VNC 服务'}`);
      setVncOverlay({
        title: needsInstall ? '对面机器还没有可用的图形桌面' : '远程桌面启动失败',
        text: needsInstall
          ? `${res.message || ''} 可以点击下方「一键安装桌面环境」，自动安装轻量桌面 Xfce + TigerVNC（需要该 SSH 账户有 sudo 权限，耗时约几分钟）；也可以切换到「终端」「文件」标签继续操作。`
          : `${res.message || '未知原因'} 可以点击下方按钮重试，或切换到「终端」排查。`,
        showRetry: true,
        showInstall: needsInstall,
      });
      if (manual) toast(res.message || '远端没有可用的 VNC 服务', 'err');
    }
  } catch (err) {
    setVncStatus(`远程图形桌面检测失败：${err.message}`);
    setVncOverlay({ title: '检测远程桌面失败', text: err.message || '未知错误' });
    if (manual) toast(err.message, 'err');
  } finally {
    state.provisioning = false;
    btn.disabled = false;
    $('btnVncInstall').disabled = false;
  }
}

function autoStartDesktop() {
  if (!state.sid || state.rfb || state.desktopAutoTried) return;
  state.desktopAutoTried = true;
  provisionDesktop({ manual: false });
}

async function installDesktop() {
  if (!state.sid) return;
  if (!confirm('将在远端执行包管理器安装 Xfce 桌面 + TigerVNC（可能需要几分钟，需要 sudo 权限），是否继续？')) return;
  const btn = $('btnVncStart');
  const btn2 = $('btnVncInstall');
  btn.disabled = true;
  btn2.disabled = true;
  $('btnVncInstall2').hidden = true;
  setVncStatus('正在安装桌面环境 (Xfce + TigerVNC)，请耐心等待…');
  setVncOverlay({
    title: '正在安装远程桌面环境…',
    text: '正在对面机器上安装 Xfce + TigerVNC（需要几分钟），请保持页面打开。安装完成后会自动启动桌面并展开画面。',
    showRetry: false,
    busy: true,
  });
  try {
    const res = await api(`/api/desktop/${state.sid}/install`, { method: 'POST' });
    const prov = res.provision || {};
    if (prov.ok) {
      setVncStatus(prov.message || '桌面环境已安装');
      switchDeskMode('vnc', { user: false });
      connectVnc(prov.port);
    } else {
      setVncStatus(`安装完成，但启动桌面失败：${prov.message || '未知原因'}`);
      setVncOverlay({
        title: '安装完成，但启动桌面失败',
        text: prov.message || '未知原因',
        showRetry: true,
      });
      toast(`启动桌面失败：${prov.message || ''}`, 'err');
    }
  } catch (err) {
    setVncStatus(`安装失败：${err.message}`);
    setVncOverlay({
      title: '安装桌面环境失败',
      text: err.message || '未知错误',
      showRetry: true,
      showInstall: true,
    });
    toast(err.message, 'err');
  } finally {
    btn.disabled = false;
    btn2.disabled = false;
  }
}

$('btnVncStart').onclick = () => switchDeskMode('vnc', { user: true });
$('btnVncRetry').onclick = () => switchDeskMode('vnc', { user: true });
$('btnVncInstall').onclick = installDesktop;
$('btnVncInstall2').onclick = installDesktop;

$('btnVncStop').onclick = async () => {
  if (!state.sid) return;
  closeVnc();
  try {
    await api(`/api/desktop/${state.sid}/stop`, { method: 'POST' });
    setVncStatus('已停止远端的 VNC 桌面');
    state.desktopAutoTried = true;
    setVncOverlay({
      title: '远程桌面已停止',
      text: '远端的 VNC 桌面服务已停止，需要时点击下方按钮重新启动。',
    });
    $('btnVncRetry').textContent = '重新启动远程桌面';
  } catch (err) { toast(err.message, 'err'); }
};

$('btnVncClose').onclick = () => {
  closeVnc();
  state.desktopAutoTried = true;
  setVncStatus('已断开画面');
  setVncOverlay({
    title: '已断开桌面画面',
    text: '远端桌面服务仍在运行，点击下方按钮可重新接入。',
  });
  $('btnVncRetry').textContent = '重新连接远程桌面';
};

$('btnVncFull').onclick = () => {
  const el = $('vncContainer');
  if (document.fullscreenElement) document.exitFullscreen();
  else if (el.requestFullscreen) el.requestFullscreen();
};

/* ============================================================
 * 操作日志
 * ============================================================ */
let _eventsRetryTimer = null;
function connectEvents() {
  if (_eventsRetryTimer) { clearTimeout(_eventsRetryTimer); _eventsRetryTimer = null; }
  if (state.eventsWs) {
    try { state.eventsWs.onclose = null; state.eventsWs.close(); } catch (_) {}
  }
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws/events`);
  state.eventsWs = ws;
  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === 'init') {
        const since = (state.sessionStart || 0) - 20000;
        state.logs = (msg.logs || []).filter((l) => (l.sid && l.sid === state.sid)
          || (!l.sid && (!state.sessionStart || (l.ts_ms || 0) >= since))).slice(-2000);
        renderLogs();
      } else if (msg.type === 'log') {
        if (msg.log && msg.log.action === undefined) return;
        state.logs.push(msg.log);
        if (state.logs.length > 2000) state.logs.splice(0, state.logs.length - 2000);
        queueLogRow(msg.log);
      }
    } catch (_) {}
  };
  ws.onclose = () => {
    if (state.eventsWs === ws) {
      state.eventsWs = null;
      // 断开后延迟重连（若用户还在工作台），防止事件推送静默失联
      if (_eventsRetryTimer) clearTimeout(_eventsRetryTimer);
      _eventsRetryTimer = setTimeout(() => {
        _eventsRetryTimer = null;
        if (state.sid && !document.hidden) connectEvents();
      }, 5000);
    }
  };
}

function logMatches(entry) {
  if (state.logFilter && entry.category !== state.logFilter) return false;
  if (state.logSearch) {
    const q = state.logSearch.toLowerCase();
    const text = `${entry.action} ${entry.detail} ${entry.host} ${entry.category}`.toLowerCase();
    if (!text.includes(q)) return false;
  }
  return true;
}

function buildLogRow(entry) {
  const row = document.createElement('div');
  row.className = 'log-row' + (entry.ok ? '' : ' fail');
  row.dataset.id = entry.id;

  const time = document.createElement('span');
  time.className = 'log-time';
  time.textContent = (entry.ts || '').slice(11);

  const cat = document.createElement('span');
  cat.className = `log-cat cat-${entry.category}`;
  cat.textContent = entry.category;

  const host = document.createElement('span');
  host.className = 'log-host';
  host.textContent = entry.host || '-';

  const action = document.createElement('span');
  action.className = 'log-action';
  action.textContent = entry.action;
  const detail = document.createElement('span');
  detail.className = 'log-detail';
  detail.textContent = entry.detail || '';
  action.appendChild(detail);

  row.append(time, cat, host, action);
  return row;
}

const LOG_DOM_MAX = 400;
let _pendingLogRows = [];
let _logFlushRaf = 0;

function renderLogs() {
  _pendingLogRows = [];
  const body = $('logBody');
  body.innerHTML = '';
  const frag = document.createDocumentFragment();
  const matched = state.logs.filter(logMatches);
  matched.slice(-LOG_DOM_MAX).forEach((e) => frag.appendChild(buildLogRow(e)));
  body.appendChild(frag);
  body.scrollTop = body.scrollHeight;
  updateLogCount();
}

function flushLogRows() {
  _logFlushRaf = 0;
  const batch = _pendingLogRows;
  _pendingLogRows = [];
  if (!batch.length) return;
  if ($('logPanel').classList.contains('collapsed')) { updateLogCount(); return; }
  const rows = [];
  batch.forEach((e) => { if (logMatches(e)) rows.push(buildLogRow(e)); });
  if (!rows.length) { updateLogCount(); return; }
  const body = $('logBody');
  const nearBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 60;
  const frag = document.createDocumentFragment();
  rows.forEach((r) => frag.appendChild(r));
  body.appendChild(frag);
  // 批量裁剪旧节点，每帧最多做一次布局读取与滚动写入
  while (body.children.length > LOG_DOM_MAX) body.removeChild(body.firstChild);
  if (nearBottom) body.scrollTop = body.scrollHeight;
  updateLogCount();
}

function queueLogRow(entry) {
  _pendingLogRows.push(entry);
  if (_pendingLogRows.length > 600) _pendingLogRows.splice(0, _pendingLogRows.length - 600);
  if (!_logFlushRaf) _logFlushRaf = requestAnimationFrame(flushLogRows);
}

function updateLogCount() {
  const shown = $('logBody').children.length;
  $('logCount').textContent = `${shown} / ${state.logs.length}`;
}

$('logFilter').onchange = () => { state.logFilter = $('logFilter').value; renderLogs(); };
$('logSearch').oninput = () => {
  state.logSearch = $('logSearch').value.trim();
  if (_logSearchTimer) clearTimeout(_logSearchTimer);
  _logSearchTimer = setTimeout(() => { _logSearchTimer = null; renderLogs(); }, 200);
};
let _logSearchTimer = null;
$('btnLogCollapse').onclick = () => {
  const panel = $('logPanel');
  panel.classList.toggle('collapsed');
  $('btnLogCollapse').textContent = panel.classList.contains('collapsed') ? '▸' : '▾';
  if (!panel.classList.contains('collapsed')) renderLogs();
  if (!panel.classList.contains('collapsed') && state.fitAddon) {
    setTimeout(() => { try { state.fitAddon.fit(); } catch (_) {} }, 220);
  }
};

function exportLogs(fmt) {
  const url = `/api/logs/export?fmt=${fmt}${state.sid ? `&sid=${state.sid}` : ''}`;
  const a = document.createElement('a');
  a.href = url;
  a.download = '';
  document.body.appendChild(a);
  a.click();
  a.remove();
  toast(`日志已导出 (${fmt.toUpperCase()})`, 'ok');
}
$('btnExportTxt').onclick = () => exportLogs('txt');
$('btnExportJson').onclick = () => exportLogs('json');
$('btnExportCsv').onclick = () => exportLogs('csv');

/* ============================================================
 * 本地运行环境自检 / 退出本地服务
 * ============================================================ */
async function runSelfCheck() {
  const body = $('selfcheckBody');
  body.innerHTML = '<div class="sys-loading">正在检查本地运行环境…</div>';
  const modal = $('selfcheckModal');
  modal.classList.remove('hidden');
  try {
    const res = await api('/api/selfcheck?log=1');
    const passed = res.checks.filter((c) => c.ok).length;
    body.innerHTML = `
      <div class="selfcheck-summary ${res.ok ? 'ok' : 'fail'}">
        ${res.ok ? '全部通过，运行环境正常' : '存在未通过项，请按提示处理'}
        <span class="selfcheck-meta">${passed} / ${res.checks.length} 项通过 · v${escapeHtml(res.version)} · ${res.frozen ? 'exe 独立运行' : 'Python 源码运行'}</span>
      </div>
      <div class="selfcheck-list">
        ${res.checks.map((c) => `
          <div class="selfcheck-item ${c.ok ? 'ok' : 'fail'}">
            <span class="selfcheck-mark">${c.ok ? '✓' : '✕'}</span>
            <span class="selfcheck-name">${escapeHtml(c.name)}</span>
            <span class="selfcheck-detail">${escapeHtml(c.detail || '')}</span>
          </div>`).join('')}
      </div>
      <div class="selfcheck-paths">
        <div><span>资源目录</span><code>${escapeHtml(res.web_dir || '')}</code></div>
        <div><span>数据目录</span><code>${escapeHtml(res.data_dir || '')}</code></div>
        <div><span>日志目录</span><code>${escapeHtml(res.log_dir || '')}</code></div>
        <div><span>检查时间</span><code>${escapeHtml(res.checked_at || '')}</code></div>
      </div>`;
  } catch (err) {
    body.innerHTML = `<div class="sys-loading">自检失败：${escapeHtml(err.message)}</div>`;
  }
}
$('btnSelfCheck').onclick = runSelfCheck;
$('btnSelfCheckAgain').onclick = runSelfCheck;
$('btnSelfCheckClose').onclick = () => $('selfcheckModal').classList.add('hidden');

async function shutdownLocal() {
  const where = state.sid ? '当前 SSH 连接会被断开，' : '';
  if (!confirm(`退出本地服务？${where}启动器后端将停止运行，之后需要重新运行启动器（exe 或 start.bat）才能再次使用。`)) return;
  try {
    const res = await api('/api/shutdown', { method: 'POST' });
    if (!res.ok) {
      toast(res.message || '当前后端不支持从页面退出', 'err');
      return;
    }
    document.body.innerHTML = `
      <div class="shutdown-screen">
        <div class="shutdown-card">
          <div class="brand-logo">⌘</div>
          <h2>本地服务已退出</h2>
          <p>启动器后端已停止运行，可以关闭此页面。<br>需要再次使用时，请重新双击 <b>SSH工作台启动器.exe</b>（或 start.bat）。</p>
        </div>
      </div>`;
  } catch (err) {
    toast('退出失败：' + err.message, 'err');
  }
}
$('btnShutdownTop').onclick = shutdownLocal;
$('btnShutdownConnect').onclick = shutdownLocal;

async function loadBackendInfo() {
  try {
    const info = await api('/api/health');
    $('backendVer').textContent = `本地服务 v${info.version} · ${info.frozen ? 'exe' : 'python'} 模式 · PID ${info.pid || '-'}`;
  } catch (_) {
    $('backendVer').textContent = '本地服务未响应';
  }
}

/* 页面卸载时清理会话 */
window.addEventListener('beforeunload', () => {
  if (state.sid) {
    try { navigator.sendBeacon(`/api/disconnect/${state.sid}`); } catch (_) {}
  }
});

/* 初始化 */
applyTheme(currentTheme(), false);
loadAccounts();
loadBackendInfo();
$('fHost').focus();

/* ============================================================
 * 训练器分页：图标桌面 + 丹炉管理 / 训练集 / 训练任务 / 结果 / 日志 / 底模 / WebUI
 * ============================================================ */
const TR_EXTRA_ICONS = [
  { key: '_global_add_dl', name: '添加训练器', sub: 'Git拉取/上传/登记', icon_id: 'plus', act: 'addDanlu' },
  { key: '_global_pull_mp', name: '底模在线拉取', sub: '自动切换国内外源', icon_id: 'download', act: 'pullModel' },
  { key: '_global_preset_anima', name: 'Anima 开炉', sub: '秋叶 · LoRA 参数', icon_id: 'flame', act: 'presetTrain', preset: 'anima' },
  { key: '_global_preset_moss', name: 'MOSS 开炉', sub: 'AI Toolkit · LoRA', icon_id: 'flame', act: 'presetTrain', preset: 'moss' },
  { key: '_global_preset_k2', name: 'Krea2 开炉', sub: 'AI Toolkit · LoRA', icon_id: 'flame', act: 'presetTrain', preset: 'krea2' },
  { key: '_global_import', name: '导入设置', sub: '本地配置文件', icon_id: 'box', action: 'importConfig', panel: 'train' },
];

const tr = {
  initialized: false,
  overview: null,
  presets: {},
  presetKind: 'anima',
  panel: 'train',
  datasets: [],
  jobs: [],
  models: null,
  logPath: '',
  installLogPath: '',
  installPoll: null,
  pollTimer: null,
  logTimer: null,
  dsFiles: [],
  selectedDs: '',
  dsPendingFiles: [],
  webuiDanlu: null,
  danlus: [],
  profile: {},
  iconScope: '',
  outDanlu: '',
  outItems: [],
  outSelected: new Set(),
  _outSig: '',
  _jobsSig: '',
  autoRefreshComp: true,
  _compNextAt: 0,
  _compRunning: false,
  _compRunningSince: 0,
  _kaTimer: null,
  _lastHealthCheck: 0,
  _healthFails: 0,
  downloadDirHandle: null,
  downloadDirName: '',
  webuiPausedUrl: '',
  _batchRunning: false,
  _batchAbort: null,
  hubTasks: [],
  mpCatalog: [],
  mpSelectedCat: 'krea2',
  mpTaskId: null,
  mpTimer: null,
  taskTimer: null,
  dlTab: 'git',
};

function trUrl(path) { return `/api/trainer/${state.sid}${path}`; }
async function trApi(path, opts = {}) {
  if (!state.sid) throw new Error('尚未连接 SSH');
  return api(trUrl(path), opts);
}
function trPost(path, body) {
  return trApi(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
}

function hubUrl(path) { return `/api/hub/${state.sid}${path}`; }
async function hubApi(path, opts = {}) {
  if (!state.sid) throw new Error('尚未连接 SSH');
  return api(hubUrl(path), opts);
}
function hubPost(path, body) {
  return hubApi(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
}

function allTrIcons() {
  const list = [];
  const seen = new Set();
  const dans = tr.danlus || [];
  dans.forEach((d) => {
    if (tr.iconScope && d.id !== tr.iconScope) return;
    (d.shortcuts || []).forEach((sc) => {
      if (seen.has(sc.key)) return;
      seen.add(sc.key);
      list.push(sc);
    });
  });
  // 全局工具图标（去重）
  const baseKeys = new Set(list.map((x) => x.name + x.act));
  TR_EXTRA_ICONS.forEach((ic) => {
    const k = ic.name + ic.act;
    if (baseKeys.has(k) && ic.act !== 'addDanlu' && ic.act !== 'pullModel') return;
    list.push(ic);
  });
  return list;
}

function renderTrIconScope() {
  const box = $('trIconScope');
  if (!box) return;
  box.innerHTML = '';
  const mk = (id, label) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = label;
    b.className = tr.iconScope === id ? 'active' : '';
    b.onclick = (e) => { e.stopPropagation(); tr.iconScope = id; tr._iconSig = ''; tr._cardsSig = ''; renderTrIconScope(); renderTrIcons(); };
    box.appendChild(b);
  };
  mk('', '全部');
  (tr.danlus || []).forEach((d) => mk(d.id, d.name || d.id));
  if (tr.iconScope) {
    const cur = (tr.danlus || []).find((d) => d.id === tr.iconScope);
    $('trIdHead').innerHTML = `<div class="tr-id-title">${svgIcon('monitor')}<span>${escapeHtml(cur ? cur.name : tr.iconScope)} 图标</span></div><span class="muted">${(cur && cur.shortcuts ? cur.shortcuts.length : 0)} 个</span>`;
  } else {
    $('trIdHead').innerHTML = `<div class="tr-id-title">${svgIcon('grid')}<span>丹炉桌面图标</span></div><span class="muted">${(tr.danlus || []).length} 个训练器 · 自动解析</span>`;
  }
}

function renderTrIcons() {
  const grid = $('trIconGrid');
  if (!grid) return;
  grid.innerHTML = '';
  allTrIcons().forEach((ic) => {
    const panelName = ic.act === 'webui' ? 'webui' : (ic.panel || (ic.act && ['train', 'dataset', 'outputs', 'logs', 'models', 'paths'].includes(ic.act) ? ic.act : null));
    const el = document.createElement('div');
    el.className = 'tr-id-icon' + (panelName && tr.panel === panelName && !ic.action ? ' active' : '');
    const sub = ic.sub || ic.path || '';
    el.innerHTML = `<div class="tr-id-glyph">${svgIcon(ic.icon_id || 'grid')}</div>
      <div class="tr-id-name">${escapeHtml(ic.name || '')}</div>
      <div class="tr-id-sub">${escapeHtml(sub)}</div>`;
    el.title = `${ic.name || ''} · ${sub}`;
    el.onclick = () => trIconClick(ic);
    grid.appendChild(el);
  });
}

async function trIconClick(ic) {
  if (ic.action === 'terminal' || ic.act === 'terminal') { switchView('terminal'); return; }
  if (ic.action === 'desktopIcons' || ic.act === 'desktopIcons') { trCreateDesktopIcons(); return; }
  if (ic.action === 'importConfig') {
    switchTrPanel('train');
    $('trImportFileInput').click();
    return;
  }
  const act = ic.act || '';
  if (act === 'addDanlu') { openDanluModal('git'); return; }
  if (act === 'pullModel') { openModelPullModal(ic.danlu || ''); return; }
  if (act === 'webui') { switchTrPanel('webui'); trStartAndOpenUi(ic.danlu, true); return; }
  if (act === 'presetTrain' || act === 'train') {
    const pk = ic.preset || (ic.danlu === 'akiba' ? 'anima' : (ic.danlu === 'aitoolkit' ? 'moss' : ''));
    if (pk && tr.presets[pk]) trApplyPreset(pk);
    switchTrPanel('train');
    return;
  }
  if (act === 'outputs') {
    tr.outDanlu = ic.danlu || '';
    const wasInOutputs = tr.panel === 'outputs';
    switchTrPanel('outputs');
    if (wasInOutputs) trLoadOutputs(true, tr.outDanlu, { fresh: true });
    return;
  }
  if (['dataset', 'models', 'paths', 'logs'].includes(act)) {
    switchTrPanel(act);
    return;
  }
  if (act === 'folder') {
    switchView('files');
    loadFiles(ic.path || '.');
    return;
  }
  if (act === 'danluInfo') { openDanluInfoModal(ic.danlu); return; }
  if (act === 'configs') { openConfigsModal(ic.danlu); return; }
  if (act === 'trainCmd') { openRunCmdModal(ic.danlu, 'train'); return; }
  if (act === 'tool') { openRunCmdModal(ic.danlu, 'tool', ic); return; }
  if (ic.panel) switchTrPanel(ic.panel);
}

function switchTrPanel(name) {
  const prev = tr.panel;
  tr.panel = name;
  document.querySelectorAll('.tr-panel').forEach((p) => p.classList.toggle('hidden', p.dataset.trPanel !== name));
  const panelsWrap = document.querySelector('.tr-panels');
  if (panelsWrap) panelsWrap.classList.toggle('webui-mode', name === 'webui');
  renderTrIcons();
  // 切离内嵌界面时暂停 iframe 后台轮询与隧道连接（远端训练不受影响），切回时原地恢复
  if (name !== 'webui') trPauseIframe();
  else trResumeIframe();
  if (name === 'dataset') trLoadDatasets(true);
  if (name === 'outputs' && prev !== 'outputs') trLoadOutputs(true, tr.outDanlu, { fresh: true });
  if (name === 'models') trLoadModels(true);
  if (name === 'paths') trLoadPaths();
  if (name === 'logs') { trRefreshHubTasks().then(() => { trRenderLogFiles(); trPollLog(); }); }
  if (name === 'train') { trLoadJobs(true); }
  tr._compNextAt = Date.now() + 10000;
}

/* ---------------- 训练器界面上下 / 左右宽距拖拽调节（默认为原来样式） ---------------- */
const TR_LAYOUT_KEY = 'ssh_wb_tr_layout_v1';
const trLayout = { sideW: null, topH: null, sideCollapsed: false, topCollapsed: false };

function trLoadLayout() {
  try {
    const raw = localStorage.getItem(TR_LAYOUT_KEY);
    if (!raw) return;
    const d = JSON.parse(raw);
    if (d && typeof d === 'object') {
      if (typeof d.sideW === 'number' && isFinite(d.sideW) && d.sideW >= 100) trLayout.sideW = Math.round(d.sideW);
      if (typeof d.topH === 'number' && isFinite(d.topH) && d.topH >= 0) trLayout.topH = Math.round(d.topH);
      trLayout.sideCollapsed = !!d.sideCollapsed;
      trLayout.topCollapsed = !!d.topCollapsed;
    }
  } catch (_) { /* localStorage 不可用时仅本次会话生效 */ }
}

function trSaveLayout() {
  try { localStorage.setItem(TR_LAYOUT_KEY, JSON.stringify(trLayout)); } catch (_) {}
}

function trClampNums() {
  const rootEl = document.querySelector('.tr-root');
  const bodyEl = $('trBody');
  if (rootEl && typeof trLayout.topH === 'number' && !trLayout.topCollapsed) {
    const maxTop = Math.max(80, Math.round(rootEl.getBoundingClientRect().height * 0.75));
    if (trLayout.topH > maxTop) trLayout.topH = maxTop;
  }
  if (bodyEl && typeof trLayout.sideW === 'number' && !trLayout.sideCollapsed) {
    const maxSide = Math.max(200, Math.min(720, Math.round(bodyEl.getBoundingClientRect().width * 0.6)));
    if (trLayout.sideW > maxSide) trLayout.sideW = maxSide;
  }
}

function trApplyLayout(save = true) {
  trClampNums();
  const zone = $('trTopZone');
  const desk = $('trIconDesk');
  const bodyEl = $('trBody');
  if (zone) {
    const fixedTop = trLayout.topCollapsed || typeof trLayout.topH === 'number';
    zone.classList.toggle('tr-top-fixed', fixedTop);
    zone.classList.toggle('tr-top-collapsed', !!trLayout.topCollapsed || trLayout.topH === 0);
    if (trLayout.topCollapsed) zone.style.height = '0px';
    else if (typeof trLayout.topH === 'number') zone.style.height = trLayout.topH + 'px';
    else zone.style.height = '';
  }
  if (desk && bodyEl) {
    bodyEl.classList.toggle('tr-side-collapsed', !!trLayout.sideCollapsed);
    if (trLayout.sideCollapsed) desk.style.width = '0px';
    else if (typeof trLayout.sideW === 'number') desk.style.width = trLayout.sideW + 'px';
    else desk.style.width = '';
  }
  const topColBtn = $('trTopCollapseBtn');
  if (topColBtn) {
    const collapsed = trLayout.topCollapsed || trLayout.topH === 0;
    topColBtn.textContent = collapsed ? '展开上方' : '收起上方';
  }
  const sideBtn = $('trSideToggleBtn');
  if (sideBtn) {
    sideBtn.textContent = trLayout.sideCollapsed ? '›' : '‹';
    sideBtn.title = trLayout.sideCollapsed ? '展开左侧图标栏' : '收起左侧图标栏';
  }
  if (save) trSaveLayout();
}

function trResetLayout() {
  trLayout.sideW = null;
  trLayout.topH = null;
  trLayout.sideCollapsed = false;
  trLayout.topCollapsed = false;
  trApplyLayout(true);
}

function trInitLayoutSplitters() {
  const topSplit = $('trTopSplit');
  const sideSplit = $('trSideSplit');
  const zone = $('trTopZone');
  const desk = $('trIconDesk');
  const bodyEl = $('trBody');
  const rootEl = document.querySelector('.tr-root');
  if (!topSplit || !sideSplit || !zone || !desk || !bodyEl || !rootEl) return;

  trLoadLayout();
  trApplyLayout(false);

  // 通用 Pointer 拖拽封装（setPointerCapture + 禁用 iframe 指针事件，避免经过内嵌 WebUI 时丢鼠标事件）
  function bindDrag(el, modeClass, onStart, onMove) {
    let active = false;
    el.addEventListener('pointerdown', (e) => {
      if (e.button !== 0 || e.target.closest('button')) return;
      e.preventDefault();
      active = true;
      const st = onStart(e);
      document.body.classList.add('tr-resizing-' + modeClass);
      try { el.setPointerCapture(e.pointerId); } catch (_) {}
      const move = (ev) => { if (active) onMove(ev, st); };
      const up = (ev) => {
        if (!active) return;
        active = false;
        document.body.classList.remove('tr-resizing-' + modeClass);
        try { el.releasePointerCapture(e.pointerId); } catch (_) {}
        el.removeEventListener('pointermove', move);
        el.removeEventListener('pointerup', up);
        el.removeEventListener('pointercancel', up);
        trSaveLayout();
      };
      el.addEventListener('pointermove', move);
      el.addEventListener('pointerup', up);
      el.addEventListener('pointercancel', up);
    });
  }

  bindDrag(topSplit, 'h',
    (e) => ({ startY: e.clientY, startH: zone.getBoundingClientRect().height }),
    (ev, st) => {
      const maxTop = Math.max(80, Math.round(rootEl.getBoundingClientRect().height * 0.75));
      const raw = st.startH + (ev.clientY - st.startY);
      if (raw < 32) { trLayout.topCollapsed = true; trLayout.topH = 0; }
      else { trLayout.topCollapsed = false; trLayout.topH = Math.round(Math.max(44, Math.min(maxTop, raw))); }
      trApplyLayout(false);
    });

  let lastExpandedSideW = null;

  bindDrag(sideSplit, 'v',
    (e) => ({ startX: e.clientX, startW: trLayout.sideCollapsed ? 0 : desk.getBoundingClientRect().width }),
    (ev, st) => {
      const maxSide = Math.max(200, Math.min(720, Math.round(bodyEl.getBoundingClientRect().width * 0.6)));
      const raw = st.startW + (ev.clientX - st.startX);
      if (raw < 64) {
        if (!trLayout.sideCollapsed) lastExpandedSideW = Math.round(st.startW || desk.getBoundingClientRect().width) || null;
        trLayout.sideCollapsed = true;
      } else {
        trLayout.sideCollapsed = false;
        trLayout.sideW = Math.round(Math.max(120, Math.min(maxSide, raw)));
      }
      trApplyLayout(false);
    });

  topSplit.addEventListener('dblclick', (e) => {
    if (e.target.closest('button')) return;
    trLayout.topH = null; trLayout.topCollapsed = false;
    trApplyLayout(true);
  });
  sideSplit.addEventListener('dblclick', (e) => {
    if (e.target.closest('button')) return;
    trLayout.sideW = null; trLayout.sideCollapsed = false;
    trApplyLayout(true);
  });

  // 键盘方向键微调（可访问性）
  topSplit.addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
    e.preventDefault();
    const cur = trLayout.topCollapsed ? 0 : zone.getBoundingClientRect().height;
    const next = cur + (e.key === 'ArrowDown' ? 20 : -20);
    if (next < 32) { trLayout.topCollapsed = true; trLayout.topH = 0; }
    else { trLayout.topCollapsed = false; trLayout.topH = Math.round(next); }
    trApplyLayout(true);
  });
  sideSplit.addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    e.preventDefault();
    const cur = trLayout.sideCollapsed ? 0 : desk.getBoundingClientRect().width;
    const next = cur + (e.key === 'ArrowRight' ? 20 : -20);
    if (next < 64) trLayout.sideCollapsed = true;
    else { trLayout.sideCollapsed = false; trLayout.sideW = Math.round(Math.max(120, next)); }
    trApplyLayout(true);
  });

  const sideToggle = $('trSideToggleBtn');
  if (sideToggle) sideToggle.addEventListener('click', (e) => {
    e.stopPropagation();
    const wasCollapsed = trLayout.sideCollapsed;
    trLayout.sideCollapsed = !trLayout.sideCollapsed;
    if (wasCollapsed) {
      trLayout.sideW = (typeof lastExpandedSideW === 'number' && lastExpandedSideW >= 120) ? lastExpandedSideW : null;
    } else {
      lastExpandedSideW = Math.round(desk.getBoundingClientRect().width) || trLayout.sideW;
    }
    trApplyLayout(true);
  });

  const topToggle = $('trTopCollapseBtn');
  if (topToggle) topToggle.addEventListener('click', (e) => {
    e.stopPropagation();
    const nowCollapsed = trLayout.topCollapsed || trLayout.topH === 0;
    if (nowCollapsed) { trLayout.topCollapsed = false; trLayout.topH = null; }
    else { trLayout.topCollapsed = true; trLayout.topH = 0; }
    trApplyLayout(true);
  });

  const resetBtn = $('trLayoutResetBtn');
  if (resetBtn) resetBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    trResetLayout();
  });

  let rsTimer = null;
  window.addEventListener('resize', () => {
    clearTimeout(rsTimer);
    rsTimer = setTimeout(() => trApplyLayout(true), 120);
  });
}

trInitLayoutSplitters();

function trPauseIframe() {
  try {
    const f = $('trWebuiFrame');
    if (!f) return;
    const cur = (tr.webuiDanlu && tr.webuiDanlu.url) || f.dataset.currentSrc || '';
    if (cur && cur !== 'about:blank') {
      tr.webuiPausedUrl = cur;
      f.dataset.currentSrc = '';
      f.src = 'about:blank';
      f.classList.add('hidden');
      $('trIframeEmpty').classList.remove('hidden');
      const p = $('trIframeEmpty').querySelector('p');
      if (p) p.textContent = '已暂停内嵌界面在后台的网络轮询（远端训练任务不受影响），切回本面板自动恢复';
      const hint = $('trWebuiHint');
      if (hint) hint.textContent = '内嵌界面已挂起省电/省隧道模式 · 切回「丹炉 WebUI 启动器」自动恢复';
    }
  } catch (_) {}
}

function trResumeIframe() {
  try {
    if (!tr.webuiPausedUrl || !state.sid) return;
    const url = tr.webuiPausedUrl;
    tr.webuiPausedUrl = '';
    const danlu = (tr.webuiDanlu && tr.webuiDanlu.danlu) || '';
    trShowIframe(danlu, url);
  } catch (_) {}
}

function trOnViewSwitch(name) {
  if (name === 'trainer') {
    if (!state.sid) return;
    if (!tr.initialized) initTrainer();
    if (tr.panel === 'webui') trResumeIframe();
    trRefreshOverview(true);
    trLoadJobs(true);
    trStartTimers();
  } else {
    trPauseIframe();
    trStopTimers();
  }
}

/* 10 秒原地自动刷新当前组件（不退出、不跳页、不重登 SSH） + 防卡死守护 */
async function refreshCurrentComponent(isAuto = false) {
  if (!state.sid) return;
  if (tr._compRunning) return;
  tr._compRunning = true;
  tr._compRunningSince = Date.now();
  tr._compNextAt = Date.now() + 10000;
  const hint = $('trCompRefreshHint');
  try {
    const tasks = [
      trRefreshOverview(true).catch(() => {}),
      trLoadJobs(true).catch(() => {}),
      trRefreshHubTasks().catch(() => {}),
    ];
    if (!isAuto || tr.autoRefreshComp) {
      if (tr.panel === 'outputs') {
        tasks.push(trLoadOutputs(false, tr.outDanlu, { auto: isAuto, fresh: !isAuto }).catch(() => {}));
      } else if (tr.panel === 'dataset') {
        const panelEl = document.querySelector('[data-tr-panel="dataset"]');
        const ae = document.activeElement;
        const editing = panelEl && ae && panelEl.contains(ae) && /^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName);
        if (!editing) tasks.push(trLoadDatasets(false, false).catch(() => {}));
      } else if (tr.panel === 'models') {
        tasks.push(trLoadModels(false).catch(() => {}));
      } else if (tr.panel === 'logs') {
        if (!($('trLogAuto') && $('trLogAuto').checked)) tasks.push(trPollLog().catch(() => {}));
      }
      // webui：只刷新状态卡片与任务列表，绝不每 10 秒重载 iframe（否则表单参数会被清空）
      // paths：不重载输入框，避免打断用户编辑
    }
    await Promise.allSettled(tasks);
    tr._compFails = 0;
    if (hint) {
      hint.className = 'tr-ka-status ok';
      hint.textContent = `已原地刷新 ${new Date().toLocaleTimeString()} · 连接保持正常`;
    }
  } catch (_) {
    tr._compFails = (tr._compFails || 0) + 1;
  } finally {
    tr._compRunning = false;
    tr._compRunningSince = 0;
  }
}

function selfHealCurrentComponent(manual = true) {
  // 只清理纯查询类请求的 in-flight 缓存；绝不清理 POST 安装/训练任务，避免重复提交
  ['tr-overview', 'tr-jobs', 'hub-tasks', 'local-health'].forEach((k) => _inflightMap.delete(k));
  for (const k of Array.from(_inflightMap.keys())) {
    if (k.startsWith('tr-outputs')) _inflightMap.delete(k);
  }
  tr._compRunning = false;
  tr._outSig = '';
  try {
    if (state.eventsWs && state.eventsWs.readyState !== WebSocket.OPEN) {
      connectEvents();
    } else if (!state.eventsWs && state.sid) {
      connectEvents();
    }
    if (tr.panel === 'train') { tr._jobsSig = ''; renderTrJobs(); }
  } catch (_) {}
  const hint = $('trCompRefreshHint');
  if (hint) { hint.className = 'tr-ka-status warn'; hint.textContent = '已原地重置组件，正在拉取最新状态…'; }
  refreshCurrentComponent(false);
  if (manual) toast('已原地重置当前组件（未退出页面，SSH 连接保持不变）', 'ok');
}

function trStartTimers() {
  trStopTimers();
  tr._stopped = false;
  tr._compNextAt = Date.now() + 8000;
  // 主刷新循环：严格串行（上一轮完成才排下一轮），10 秒一刷新
  const schedulePoll = (delay) => {
    if (tr._stopped) return;
    tr.pollTimer = setTimeout(async () => {
      tr.pollTimer = null;
      if (!state.sid || tr._stopped) return;
      await refreshCurrentComponent(true);
      schedulePoll(Math.max(1000, (tr._compNextAt || (Date.now() + 10000)) - Date.now()));
    }, delay);
  };
  schedulePoll(8000);
  // 1 秒轻量心跳：倒计时显示 + 防卡死看门狗（纯本地 /api/health 探测，不占 SSH 通道）
  tr._kaTimer = setInterval(() => {
    if (!state.sid || tr._stopped) return;
    if (tr._compRunning && tr._compRunningSince && Date.now() - tr._compRunningSince > 40000) {
      selfHealCurrentComponent(false);
    }
    const hint = $('trCompRefreshHint');
    if (hint && !tr._compRunning && (tr._healthFails || 0) < 2) {
      const sec = Math.max(0, Math.ceil((tr._compNextAt - Date.now()) / 1000));
      hint.className = 'tr-ka-status';
      hint.textContent = tr.autoRefreshComp ? `${sec}s 后原地刷新当前组件` : `组件自动刷新已关（总览仍每 10s 更新）`;
    }
    if (Date.now() - (tr._lastHealthCheck || 0) > 15000) {
      tr._lastHealthCheck = Date.now();
      withInflight('local-health', () => api('/api/health', { timeoutMs: 4500, cache: 'no-store' }))
        .then(() => { tr._healthFails = 0; })
        .catch(() => {
          tr._healthFails = (tr._healthFails || 0) + 1;
          if (tr._healthFails >= 2) {
            if (hint) { hint.className = 'tr-ka-status warn'; hint.textContent = '检测到本地服务响应缓慢，正在原地自愈…'; }
            selfHealCurrentComponent(false);
          }
        });
    }
  }, 1000);
  const scheduleLog = () => {
    if (tr._stopped) return;
    tr.logTimer = setTimeout(() => {
      tr.logTimer = null;
      if (!state.sid || tr._stopped) return;
      if (!document.hidden && tr.panel === 'logs' && $('trLogAuto').checked && tr.logPath) trPollLog();
      scheduleLog();
    }, document.hidden ? 12000 : 3000);
  };
  scheduleLog();
}

function trStopTimers() {
  tr._stopped = true;
  if (tr.pollTimer) { clearTimeout(tr.pollTimer); tr.pollTimer = null; }
  if (tr.logTimer) { clearTimeout(tr.logTimer); tr.logTimer = null; }
  if (tr._kaTimer) { clearInterval(tr._kaTimer); tr._kaTimer = null; }
}
if (!window.__trVisBound) {
  window.__trVisBound = true;
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && state.sid && $('view-trainer').classList.contains('active')) {
      refreshCurrentComponent(true);
    }
  });
}

async function initTrainer() {
  tr.initialized = true;
  renderTrIcons();
  try {
    const res = await trApi('/presets');
    tr.presets = res.presets || {};
    if (tr.presets.anima) trApplyPreset('anima', false);
    else if (tr.presets.moss) trApplyPreset('moss', false);
  } catch (e) {
    toast('读取训练预设失败：' + e.message, 'err');
  }
  bindTrainerEvents();
  trLoadDatasets(false);
}

function trSetBadge(el, text, cls) {
  el.textContent = text;
  el.className = 'tr-badge' + (cls ? ' ' + cls : '');
}

function trRefreshOverview(silent = false) {
  return withInflight('tr-overview', () => trRefreshOverviewInner(silent));
}

async function trRefreshOverviewInner(silent = false) {
  if (!state.sid) return;
  try {
    const d = await trApi('/overview?log=0' + (silent ? '' : '&fresh=1'), { timeoutMs: 25000 });
    tr.overview = d;
    if (Array.isArray(d.danlus)) tr.danlus = d.danlus.filter((x) => x && x.id !== 't8anima');

    // 仅在数据发生变化时重建卡片 DOM，避免每 8 秒销毁重建导致用户点击丢失或按钮抖动
    const cardsSig = JSON.stringify((tr.danlus || []).map((x) => [
      x.id, x.name, x.installed, x.running, x.engine_ready, x.port, x.model_files, x.dir, tr.iconScope,
    ]));
    const box = $('trDanluCards');
    if (tr._cardsSig !== cardsSig) {
      tr._cardsSig = cardsSig;
      box.innerHTML = '';
    (tr.danlus || []).forEach((item) => {
      const card = document.createElement('div');
      card.className = 'tr-danlu-card' + (tr.iconScope === item.id ? ' selected' : '');
      const stText = !item.installed ? '未安装' : (item.running ? (item.engine_ready || item.kind !== 'akiba' ? '运行中' : 'UI运行中') : '已安装 · 未运行');
      const stCls = !item.installed ? 'warn' : (item.running ? 'ok' : '');
      const subText = item.kind === 'akiba' ? `Anima · 端口 ${item.port}` : (item.kind === 'aitoolkit' ? `MOSS / Krea2 · 端口 ${item.port}` : `${item.ui_type || 'Web'} · 端口 ${item.port}`);
      card.innerHTML = `<div class="tr-dc-head"><span class="tr-dc-logo">${svgIcon(item.kind === 'akiba' ? 'sparkles' : (item.kind === 'aitoolkit' ? 'flask' : 'monitor'))}</span><b>${escapeHtml(item.name)}</b><span class="tr-badge ${stCls}">${stText}</span></div>
        <div class="tr-dc-sub">${escapeHtml(subText)} · 底模权重 ${item.model_files || 0}</div>
        <div class="tr-dc-dir" title="${escapeHtml(item.dir)}">${escapeHtml(item.dir)}</div>
        <div class="tr-dc-btns">
          <button class="tool-btn small primary" data-b="open">${item.running ? '打开 UI' : '启动 UI'}</button>
          <button class="tool-btn small" data-b="embed">内嵌界面</button>
          <button class="tool-btn small" data-b="ext">新窗口</button>
          <button class="tool-btn small" data-b="stop">停止</button>
          <button class="tool-btn small pull-btn" data-b="pull">拉取</button>
        </div>`;
      card.onclick = (e) => {
        if (e.target.closest('button')) return;
        tr.iconScope = (tr.iconScope === item.id ? '' : item.id);
        renderTrIconScope(); renderTrIcons(); tr._cardsSig = ''; trRefreshOverview(true);
      };
      card.querySelector('[data-b="open"]').onclick = (e) => { e.stopPropagation(); trStartAndOpenUi(item.id, true); };
      card.querySelector('[data-b="embed"]').onclick = (e) => { e.stopPropagation(); trStartAndOpenUi(item.id, true); };
      card.querySelector('[data-b="ext"]').onclick = (e) => {
        e.stopPropagation();
        if (item.running && item.local_url) window.open(item.local_url, '_blank', 'noopener');
        else trStartAndOpenUi(item.id, false);
      };
      card.querySelector('[data-b="stop"]').onclick = async (e) => {
        e.stopPropagation();
        try { const r = await trPost('/ui/stop', { danlu: item.id }); toast(r.message || '已停止 ' + item.name); trRefreshOverview(true); }
        catch (err) { toast(err.message, 'err'); }
      };
      card.querySelector('[data-b="pull"]').onclick = (e) => { e.stopPropagation(); pullDanluByCard(item); };
      box.appendChild(card);
    });
    }

    // 下拉列表仅在选项变化且用户未点开下拉时更新，避免鼠标正要选就被重绘打断
    const ws = $('trWebuiSelect');
    if (ws) {
      const curWs = ws.value;
      const html = (tr.danlus || []).map((x) => `<option value="${escapeHtml(x.id)}">${escapeHtml(x.name)}（端口 ${x.port}）</option>`).join('');
      if (ws.dataset.optsSig !== html && document.activeElement !== ws) {
        ws.dataset.optsSig = html;
        ws.innerHTML = html;
        if ((tr.danlus || []).some((x) => x.id === curWs)) ws.value = curWs;
      }
    }
    const mu = $('trModelUploadDanlu');
    if (mu) {
      const curMu = mu.value;
      const html = (tr.danlus || []).map((x) => `<option value="${escapeHtml(x.id)}">${escapeHtml(x.name)}</option>`).join('');
      if (mu.dataset.optsSig !== html && document.activeElement !== mu) {
        mu.dataset.optsSig = html;
        mu.innerHTML = html;
        if ((tr.danlus || []).some((x) => x.id === curMu)) mu.value = curMu;
      }
    }

    const iconSig = JSON.stringify([(tr.danlus || []).map((d) => [d.id, d.name, (d.shortcuts || []).length]), tr.iconScope, tr.panel]);
    if (tr._iconSig !== iconSig) {
      tr._iconSig = iconSig;
      renderTrIconScope();
      renderTrIcons();
    }

    // GPU & 磁盘 & 机器信息
    const gpus = d.gpus || [];
    if (gpus.length) {
      $('trGpuText').textContent = 'GPU: ' + gpus.map((g) => `${g.name.replace('NVIDIA ', '')} #${g.index} ${g.mem_used}/${g.mem_total}MiB (${g.util}%)`).join(' · ');
    } else {
      $('trGpuText').textContent = '未检测到 NVIDIA GPU';
    }
    const dk = (d.disk || [])[0];
    const m = d.machine || {};
    if (dk) $('trDiskText').textContent = `${m.os_name || ''} · ${m.user || ''} · 剩余 ${fmtBytes(dk.avail)}（${dk.mount}）`;
    const tip = $('trIconTip');
    if (tip && m.home) {
      tip.textContent = m.has_desktop
        ? `已识别 ${m.os_name || '远端系统'}（${m.desktop_env || '桌面'}），桌面图标目录：${m.desktop_dir || (m.home + '/Desktop')}，网页图标点击即用。`
        : `已识别 ${m.os_name || '远端系统'}（纯终端服务器，未检测到图形桌面），家目录 ${m.home}；网页图标照常使用。`;
    }
  } catch (err) {
    if (!silent) toast('刷新训练器状态失败：' + err.message, 'err');
  }
}

async function pullDanluByCard(item) {
  try {
    let r;
    if (item.source === 'builtin' || item.id === 'aitoolkit' || item.id === 'akiba') {
      r = await hubPost('/danlus/pull-builtin', { target: item.id, install_deps: true, start_ui: true });
    } else if (item.repo_url || item.clone_url) {
      r = await hubPost('/danlus/custom-git', {
        name: item.name, repo_url: item.repo_url || item.clone_url, branch: item.branch || '',
        dir: item.dir, port: item.port || 0, install_cmd: item.install_cmd || '', start_cmd: item.start_cmd || '',
        auto_venv: false, start_after: true,
      });
    } else {
      // 已上传/登记的本地目录：重新解析并刷新图标
      const an = await hubPost('/danlus/analyze', { danlu: item.id });
      toast(an.message || '已重新解析', 'ok');
      await trRefreshOverview(true);
      openDanluInfoModal(item.id);
      return;
    }
    toast(r.message || '拉取任务已启动', 'ok');
    if (r.task_id) openTaskModal(r.task_id);
  } catch (e) { toast('拉取失败：' + e.message, 'err'); }
}

async function trStartAndOpenUi(danlu, embed) {
  const winRef = embed ? null : window.open('about:blank', '_blank');
  if (embed) switchTrPanel('webui');
  else toast('正在检查并启动丹炉 UI，新窗口稍候将自动打开…');
  try {
    if (embed) toast('正在检查并启动丹炉 UI，请稍候…');
    const res = await trPost('/ui/start', { danlu });
    if (res.local_url) {
      if (embed) trShowIframe(danlu, res.local_url);
      else if (winRef) winRef.location.href = res.local_url;
      else window.open(res.local_url, '_blank', 'noopener');
      toast(res.message || '丹炉 UI 已启动', 'ok');
      trRefreshOverview(true);
    } else {
      toast(res.message || 'UI 还在启动中，请稍后刷新查看', 'warn');
      if (res.log_path) tr.logPath = res.log_path;
    }
  } catch (err) {
    if (winRef) { try { winRef.close(); } catch (_) {} }
    toast('启动丹炉 UI 失败：' + err.message, 'err');
  }
}

function trShowIframe(danlu, url) {
  tr.webuiDanlu = { danlu, url };
  tr.webuiPausedUrl = '';
  const emptyP = $('trIframeEmpty') && $('trIframeEmpty').querySelector('p');
  if (emptyP) emptyP.textContent = '请选择上方要显示的丹炉界面（如果 UI 尚未启动，点击后会自动启动并打开）';
  $('trIframeEmpty').classList.add('hidden');
  const f = $('trWebuiFrame');
  f.classList.remove('hidden');
  if (f.dataset.currentSrc !== url) {
    f.src = url;
    f.dataset.currentSrc = url;
  }
  const ent = (tr.danlus || []).find((x) => x.id === danlu);
  const name = ent ? ent.name : danlu;
  $('trWebuiHint').textContent = `${name} WebUI · 本地安全映射地址 ${url}（通过 SSH 隧道加密转发）`;
  if ($('trWebuiSelect')) $('trWebuiSelect').value = danlu;
}

$('trWbEmptyAdd').onclick = () => openDanluModal('git');
$('trWbOpenExt').onclick = () => {
  if (tr.webuiDanlu) window.open(tr.webuiDanlu.url, '_blank', 'noopener');
  else if ($('trWebuiSelect').value) trStartAndOpenUi($('trWebuiSelect').value, false);
  else toast('请先选择并启动一个丹炉界面', 'err');
};
$('trWebuiOpenSel').onclick = () => {
  const id = $('trWebuiSelect').value || 'aitoolkit';
  trStartAndOpenUi(id, true);
};

$('trBtnMakeDesktop').onclick = () => trCreateDesktopIcons();
async function trCreateDesktopIcons() {
  try {
    const r = await hubPost('/desktop-icons', {});
    toast(r.message || (r.no_desktop ? '当前机器无图形桌面，网页图标已生成' : '桌面图标已生成'), r.no_desktop ? 'warn' : 'ok');
    trRefreshOverview(true);
  } catch (e) { toast(e.message, 'err'); }
}

/* ---------------- 训练预设与表单 ---------------- */
function trApplyPreset(kind, clearMsg = true) {
  const p = tr.presets[kind];
  if (!p) return;
  tr.presetKind = kind;
  document.querySelectorAll('.tr-preset-btn').forEach((b) => b.classList.toggle('active', b.dataset.preset === kind));
  $('trBaseModel').value = p.base_model || '';
  $('trVaePath').value = p.vae_path || '';
  $('trTePath').value = p.te_path || '';
  $('trDatasetDir').value = p.dataset_dir || '';
  $('trOutputDir').value = p.output_dir || '';
  $('trOutputName').value = p.output_name || '';
  $('trSteps').value = p.steps;
  $('trSaveEvery').value = p.save_every;
  $('trLr').value = p.lr;
  $('trBatchSize').value = p.batch_size;
  $('trResolution').value = p.resolution;
  $('trDim').value = p.network_dim;
  $('trAlpha').value = p.network_alpha;
  $('trTrigger').value = p.trigger_word || '';
  $('trRepeats').value = p.num_repeats || 1;
  $('trExtra').value = '';
  $('trModelHint').textContent = kind === 'anima' ? '秋叶 Anima 目录' : 'AI Toolkit 目录';
  const bannerMap = {
    aninma: '', anima: `<b>秋叶训练器（lora-scripts-next）· Anima LoRA</b><br>底模：<code>${escapeHtml(p.base_model)}</code><br>VAE：<code>${escapeHtml(p.vae_path)}</code> · Qwen3：<code>${escapeHtml(p.te_path)}</code><br>训练环境：Kohya 独立 venv（已就绪），推荐分辨率 1024、AdamW8bit、bf16`,
    moss: `<b>AI Toolkit 丹炉 · MOSS-Image LoRA</b><br>底模目录：<code>${escapeHtml(p.base_model)}</code><br>文本编码器：<code>${escapeHtml(p.te_path)}</code><br>特性：开启缓存文本特征并卸载文本编码器（unload_text_encoder），32GB 显存轻松训练`,
    krea2: `<b>AI Toolkit 丹炉 · Krea2 LoRA</b><br>底模：<code>${escapeHtml(p.base_model)}</code><br>文本编码器：<code>${escapeHtml(p.te_path)}</code> · VAE：<code>${escapeHtml(p.vae_path)}</code><br>若在内嵌 AI Toolkit 里遇到 <code>403 Cannot access gated repo ... krea/Krea-2-Raw</code>，点下方按钮开启「本地优先 + 自动换源」：先查本地权重直接读，本地没有自动从 ModelScope 下载。<div class="tr-inline" style="margin-top:8px"><button type="button" class="tool-btn small primary" id="krea2FixInlineBtn">修复 Krea2 403（绑定本地底模）</button></div>`,
  };
  $('trPresetBanner').innerHTML = bannerMap[kind] || '';
  const kfb = $('krea2FixInlineBtn');
  if (kfb) kfb.onclick = () => trFixKrea2();
  if (clearMsg) $('trFormMsg').textContent = `已载入「${p.label}」默认参数，可直接点开始训练`;
}

document.querySelectorAll('.tr-preset-btn').forEach((b) => {
  b.onclick = () => {
    trApplyPreset(b.dataset.preset);
    // 若训练集输入框在预设文件夹，尝试匹配已有数据集
    if (tr.datasets.length) {
      const match = tr.datasets.find((d) => d.path === $('trDatasetDir').value);
      $('trDatasetSelect').value = match ? match.path : '';
    }
  };
});

$('trDatasetSelect').onchange = () => {
  if ($('trDatasetSelect').value) $('trDatasetDir').value = $('trDatasetSelect').value;
};

$('trPickModel').onclick = () => {
  trLoadModels(false);
  // 弹出简单模型选择
  const models = (tr.models && tr.models.models) || [];
  const others = (tr.models && tr.models.others) || [];
  const all = [...models.filter((m) => m.exists).map((m) => ({ label: `${m.name}（${m.danlu === 'akiba' ? '秋叶' : 'AI Toolkit'}）`, path: m.path })),
               ...others.map((m) => ({ label: `其它: ${m.name}`, path: m.path }))];
  if (!all.length) { toast('模型列表尚未加载，请先点左侧「底模上传」刷新', 'err'); return; }
  const menu = prompt('输入要使用的底模编号：\n' + all.map((m, i) => `${i + 1}. ${m.label}\n   ${m.path}`).join('\n'), '1');
  const idx = parseInt(menu, 10) - 1;
  if (idx >= 0 && idx < all.length) {
    $('trBaseModel').value = all[idx].path;
    toast('已选择底模：' + all[idx].label, 'ok');
  }
};

$('trGoUpload').onclick = () => switchTrPanel('dataset');

function bindTrainerEvents() {
  $('trBtnRefresh').onclick = () => { trRefreshOverview(); trLoadJobs(); toast('已刷新训练器状态', 'ok'); };
  $('trBtnStartTrain').onclick = trStartTraining;
  $('trBtnRefreshJobs').onclick = () => trLoadJobs();
  $('trBtnSaveConfig').onclick = trSaveConfigRemote;
  $('trBtnExportConfig').onclick = trExportConfigLocal;
  $('trBtnImportConfig').onclick = () => $('trImportFileInput').click();
  $('trImportFileInput').onchange = trImportConfigLocal;

  $('trDsPickFiles').onclick = () => $('trDsFileInput').click();
  $('trDsPickFolder').onclick = () => $('trDsFolderInput').click();
  $('trDsFileInput').onchange = (e) => {
    const items = Array.from(e.target.files).map((f) => ({ file: f, rel: f.webkitRelativePath || f.name }));
    trDsAddEntries(items);
    e.target.value = '';
  };
  $('trDsFolderInput').onchange = (e) => {
    const items = Array.from(e.target.files).map((f) => ({ file: f, rel: f.webkitRelativePath || f.name }));
    trDsAddEntries(items);
    e.target.value = '';
  };
  const drop = $('trDsDrop');
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('dragging'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('dragging'));
  drop.addEventListener('drop', async (e) => {
    e.preventDefault();
    drop.classList.remove('dragging');
    try {
      const items = await trDsReadDropped(e.dataTransfer);
      trDsAddEntries(items);
    } catch (_) {
      trDsAddEntries(Array.from(e.dataTransfer.files).map((f) => ({ file: f, rel: f.name })));
    }
  });
  $('trDsUploadBtn').onclick = trDsUpload;
  $('trDsClearBtn').onclick = () => {
    tr.dsPendingFiles = [];
    trRenderDsPending();
    $('trDsResult').classList.add('hidden');
  };
  $('trDsSyncBtn').onclick = trDsSyncDanluNow;
  $('trDsDiagBtn').onclick = trDsRunDiagnostics;
  $('trDsRefresh').onclick = () => trLoadDatasets(true, true);
  $('trDsWriteCaption').onclick = trDsBatchCaption;

  $('trOutRefresh').onclick = () => trLoadOutputs(true, tr.outDanlu, { fresh: true });
  if ($('trAutoRefreshComp')) $('trAutoRefreshComp').onchange = (e) => {
    tr.autoRefreshComp = e.target.checked;
    tr._compNextAt = Date.now() + 10000;
  };
  if ($('trBtnCompRefreshNow')) $('trBtnCompRefreshNow').onclick = () => refreshCurrentComponent(false);
  if ($('trBtnSelfHeal')) $('trBtnSelfHeal').onclick = () => selfHealCurrentComponent(true);
  ['trOutSelectAll', 'trOutSelectAllHead'].forEach((id) => {
    if (!$(id)) return;
    $(id).onchange = (e) => {
      const check = e.target.checked;
      tr.outSelected.clear();
      if (check) tr.outItems.forEach((it) => tr.outSelected.add(it.path));
      document.querySelectorAll('#trOutBody .tr-out-check').forEach((cb) => { cb.checked = check; });
      trUpdateOutSelUI();
    };
  });
  if ($('trOutPickDir')) $('trOutPickDir').onclick = () => trPickDownloadDir();
  if ($('trOutClearDir')) $('trOutClearDir').onclick = () => {
    tr.downloadDirHandle = null; tr.downloadDirName = '';
    trUpdateDirUI();
    toast('已清除指定文件夹，之后下载时会询问保存位置');
  };
  if ($('trOutDlBatchDir')) $('trOutDlBatchDir').onclick = () => trDownloadBatchByMode('dir');
  if ($('trOutBrowserBatch')) $('trOutBrowserBatch').onclick = () => trDownloadBatchByMode('browser');
  if ($('trOutZipBatch')) $('trOutZipBatch').onclick = () => trZipDownloadSelected();
  if ($('trBatchDlCancel')) $('trBatchDlCancel').onclick = () => {
    if (tr._batchAbort) tr._batchAbort.abort();
  };
  trUpdateDirUI();
  trUpdateOutSelUI();
  $('trModelsRefresh').onclick = () => trLoadModels(true);
  $('trModelUploadBtn').onclick = trUploadBaseModels;

  $('trLogAuto').onchange = () => {};
  $('trLogRefreshNow').onclick = () => { trLoadJobs(); trPollLog(); };

  document.querySelectorAll('[data-tr-install]').forEach((b) => {
    b.onclick = () => trStartInstall(b.dataset.trInstall);
  });
  $('trPathsSave').onclick = trSavePaths;
  $('trBtnCustomDanlu').onclick = () => openDanluModal('git');
  $('trBtnBuiltinPull').onclick = () => { switchTrPanel('install'); toast('选择要拉取的丹炉，或点击顶部每张丹炉卡片上的「拉取」'); };
  $('trBtnPullModel').onclick = () => openModelPullModal('');
  $('trModelsPullBtn').onclick = () => openModelPullModal('');
  $('trKrea2FixBtn').onclick = () => trFixKrea2();
}

function collectTrainPayload() {
  return {
    kind: tr.presetKind,
    name: `${$('trOutputName').value || 'lora'}-${tr.presetKind}`,
    base_model: $('trBaseModel').value.trim(),
    vae_path: $('trVaePath').value.trim(),
    te_path: $('trTePath').value.trim(),
    dataset_dir: $('trDatasetDir').value.trim(),
    output_dir: $('trOutputDir').value.trim(),
    output_name: $('trOutputName').value.trim(),
    trigger_word: $('trTrigger').value.trim(),
    steps: parseInt($('trSteps').value, 10) || 1500,
    save_every: parseInt($('trSaveEvery').value, 10) || 250,
    lr: parseFloat($('trLr').value) || 0.0001,
    batch_size: parseInt($('trBatchSize').value, 10) || 1,
    resolution: parseInt($('trResolution').value, 10) || 1024,
    network_dim: parseInt($('trDim').value, 10) || 16,
    network_alpha: parseInt($('trAlpha').value, 10) || 16,
    num_repeats: parseInt($('trRepeats').value, 10) || 1,
    seed: 42,
    optimizer: 'AdamW8bit',
    gpu: $('trGpu').value || '0',
    low_vram: true,
    quantize: false,
    extra_config: $('trExtra').value.trim(),
  };
}

async function trStartTraining() {
  const payload = collectTrainPayload();
  if (!payload.base_model) { toast('请填写底模路径', 'err'); return; }
  if (!payload.dataset_dir) { toast('请填写或选择训练集目录', 'err'); return; }
  const btn = $('trBtnStartTrain');
  btn.disabled = true;
  $('trFormMsg').textContent = '正在下发训练任务并写入配置文件…';
  try {
    const r = await trPost('/train/start', payload);
    toast(`训练任务已启动：${r.job.name} (PID ${r.job.pid})`, 'ok');
    $('trFormMsg').textContent = `已启动任务 ${r.job.job_id}，可在下方任务列表或左侧「训练日志」查看进度`;
    tr.logPath = r.job.log_path;
    await trLoadJobs();
    trLoadOutputs(false);
  } catch (err) {
    toast('启动训练失败：' + err.message, 'err');
    $('trFormMsg').textContent = '启动失败：' + err.message;
  } finally {
    btn.disabled = false;
  }
}

async function trFixKrea2() {
  const msgEl = $('trKrea2FixMsg');
  const setMsg = (t) => { if (msgEl) msgEl.textContent = t; };
  setMsg('正在扫描远端本地 Krea2 权重并检查 AI Toolkit 数据库...');
  if ($('trFormMsg')) $('trFormMsg').textContent = '正在修复 Krea2 403（绑定本地底模）...';
  try {
    const res = await trPost('/krea2/fix', {});
    setMsg(res.message || '');
    if (res.has_local_weight && res.ok !== false) {
      const n = res.fixed_count || 0;
      toast(n > 0 ? `已修复 ${n} 个 Krea2 任务的底模路径，请刷新内嵌 AI Toolkit 页面后重新运行任务` : '本地 Krea2 底模已绑定到当前预设（数据库中无待改任务）', 'ok');
      if ($('trFormMsg')) $('trFormMsg').textContent = `Krea2 本地底模：${res.base_model || ''}`;
      try {
        const pr = await trApi('/presets');
        tr.presets = pr.presets || tr.presets;
        if (tr.presetKind === 'krea2' && !document.querySelector('input:focus, textarea:focus')) trApplyPreset('krea2', false);
      } catch (_) {}
      trLoadModels(false);
    } else if (!res.has_local_weight) {
      const pull = confirm(
        (res.message || '远端未找到本地 Krea2-Raw 权重。') +
        '\n\n推荐直接走国内 ModelScope 免授权源下载 Krea2 底模三件套（约 34.5GB），下载完成后会自动把 AI Toolkit 中的受限仓库任务改绑到本地路径。\n\n现在立即开始下载吗？'
      );
      if (pull) {
        try {
          const r = await hubPost('/models/pull', { catalog_id: 'krea2', danlu_id: 'aitoolkit', mode: 'auto' });
          toast('Krea2 底模下载已启动（完成后自动修复 403 任务配置）', 'ok');
          if (r.task_id) openTaskModal(r.task_id);
        } catch (e) { toast('启动底模下载失败：' + e.message, 'err'); }
      }
    } else {
      toast(res.message || '修复未生效，请查看底模管理页提示', 'warn');
    }
    return res;
  } catch (e) {
    setMsg('修复请求失败：' + e.message);
    toast('修复失败：' + e.message, 'err');
    throw e;
  }
}

/* ---------------- 训练任务与日志 ---------------- */
function trLoadJobs(quiet = true) {
  return withInflight('tr-jobs', () => trLoadJobsInner(quiet));
}

async function trLoadJobsInner(quiet = true) {
  if (!state.sid) return;
  try {
    const r = await trApi('/train/jobs', { timeoutMs: 25000 });
    tr.jobs = r.items || [];
    renderTrJobs();
  } catch (e) {
    if (!quiet) toast(e.message, 'err');
  }
}

function trStatusBadge(st) {
  const map = {
    running: ['训练中', 'ok'], done: ['已完成', 'ok'], failed: ['失败', 'err'],
    stopped: ['已停止', 'warn'],
  };
  const [txt, cls] = map[st] || [st || '未知', ''];
  return `<span class="tr-badge ${cls}">${txt}</span>`;
}

function renderTrJobs() {
  const box = $('trJobList');
  if (!box) return;
  const sig = JSON.stringify(tr.jobs.slice(0, 12).map((j) => [j.job_id, j.status, j.progress, j.step, j.loss, j.output_dir]));
  if (sig === tr._jobsSig) return;
  tr._jobsSig = sig;
  if (!tr.jobs.length) {
    box.innerHTML = '<div class="muted small">还没有训练任务 —— 选好预设点「开始训练」即可在对面机器开跑</div>';
    $('trRunningBar').classList.add('hidden');
    return;
  }
  box.innerHTML = '';
  tr.jobs.slice(0, 12).forEach((j) => {
    const pct = (j.progress || '').replace('%', '') || (j.status === 'done' ? '100' : '0');
    const el = document.createElement('div');
    el.className = 'tr-job-item';
    el.innerHTML = `
      <div class="tr-job-top"><span>${escapeHtml(j.name)}</span>${trStatusBadge(j.status)}
        <span class="muted small">${escapeHtml(j.label || '')}</span>
        <span class="muted small" style="margin-left:auto">${escapeHtml(j.started_at || '')}</span></div>
      <div class="tr-job-progress"><i style="width:${Math.min(100, parseFloat(pct) || 0)}%"></i></div>
      <div class="tr-job-meta">步数 ${escapeHtml(j.step || '-')} (${escapeHtml(j.progress || '-')}) ${j.loss ? '· loss=' + escapeHtml(j.loss) : ''} · 输出: ${escapeHtml(j.output_dir)}</div>
      <div class="tr-inline">
        <button class="tool-btn small" data-act="log">查看日志</button>
        <button class="tool-btn small" data-act="out">输出目录</button>
        <button class="tool-btn small danger" data-act="stop" ${j.status === 'running' ? '' : 'disabled'}>停止任务</button>
      </div>`;
    el.querySelector('[data-act="log"]').onclick = () => { tr.logPath = j.log_path; switchTrPanel('logs'); };
    el.querySelector('[data-act="out"]').onclick = () => { switchTrPanel('outputs'); };
    el.querySelector('[data-act="stop"]').onclick = async () => {
      if (!confirm(`确定停止训练任务「${j.name}」吗？`)) return;
      try { await trPost('/train/stop', { job_id: j.job_id }); toast('已发送停止命令'); trLoadJobs(); } catch (e) { toast(e.message, 'err'); }
    };
    box.appendChild(el);
  });

  const running = tr.jobs.filter((j) => j.status === 'running');
  const bar = $('trRunningBar');
  if (running.length) {
    bar.classList.remove('hidden');
    const top = running[0];
    bar.innerHTML = `<b>▶ ${running.length} 个任务正在训练</b><span>${escapeHtml(top.name)} · 进度 ${escapeHtml(top.progress || '准备中')} · 当前步 ${escapeHtml(top.step || '-')} ${top.loss ? '· loss ' + escapeHtml(top.loss) : ''}</span><button class="tool-btn small primary" id="trBarViewLog" style="margin-left:auto">查看实时日志</button>`;
    $('trBarViewLog').onclick = () => { tr.logPath = top.log_path; switchTrPanel('logs'); };
  } else {
    bar.classList.add('hidden');
  }
}

function trRenderLogFiles() {
  const box = $('trLogFiles');
  box.innerHTML = '';
  tr.jobs.slice(0, 8).forEach((j) => {
    const b = document.createElement('button');
    b.className = 'tool-btn small' + (tr.logPath === j.log_path ? ' primary' : '');
    b.textContent = `${j.status === 'running' ? '●' : '○'} ${j.output_name}`;
    b.onclick = () => { tr.logPath = j.log_path; $('trLogCurrent').textContent = j.log_path; trRenderLogFiles(); trPollLog(); };
    box.appendChild(b);
  });
  // 安装日志快捷按钮
  if (tr.installLogPath) {
    const b = document.createElement('button');
    b.className = 'tool-btn small';
    b.innerHTML = svgIcon('wrench') + ' 丹炉安装日志';
    b.onclick = () => { tr.logPath = tr.installLogPath; $('trLogCurrent').textContent = tr.logPath; trRenderLogFiles(); trPollLog(); };
    box.appendChild(b);
  }
  (tr.hubTasks || []).slice(0, 10).forEach((t) => {
    if (!t.log_path) return;
    const b = document.createElement('button');
    b.className = 'tool-btn small' + (tr.logPath === t.log_path ? ' primary' : '');
    b.textContent = `${t.status === 'running' ? '●' : (t.status === 'failed' ? '✕' : '○')} ${t.title.slice(0, 16)}`;
    b.title = t.title;
    b.onclick = () => { tr.logPath = t.log_path; $('trLogCurrent').textContent = `${t.title} · ${t.log_path}`; trRenderLogFiles(); trPollLog(); };
    box.appendChild(b);
  });
  if (!tr.logPath && tr.jobs.length) tr.logPath = tr.jobs[0].log_path;
}

function trRefreshHubTasks() {
  return withInflight('hub-tasks', () => trRefreshHubTasksInner());
}

async function trRefreshHubTasksInner() {
  if (!state.sid) return;
  try {
    const r = await hubApi('/tasks', { timeoutMs: 20000 });
    tr.hubTasks = r.items || [];
  } catch (_) {}
}

function trPollLog() {
  return withInflight('tr-poll-log', () => trPollLogInner());
}

async function trPollLogInner() {
  if (!tr.logPath || !state.sid) return;
  try {
    const r = await trApi(`/train/log?path=${enc(tr.logPath)}&lines=220`, { timeoutMs: 20000 });
    $('trLogCurrent').textContent = tr.logPath;
    const pre = $('trLogPre');
    const stick = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 120;
    pre.textContent = r.text || '(暂无输出，模型正在加载中…)';
    if (stick) pre.scrollTop = pre.scrollHeight;
  } catch (e) {
    $('trLogPre').textContent = '读取日志失败：' + e.message;
  }
}

/* ---------------- 训练集 ---------------- */
async function trLoadDatasets(log = false, forceSync = false) {
  if (!state.sid) return;
  try {
    const r = await trApi(`/datasets?log=${log ? 1 : 0}&sync=${forceSync ? 1 : 0}`);
    tr.datasets = r.items || [];
    tr.danluVis = r.danlu || null;
    const sel = $('trDatasetSelect');
    const cur = $('trDatasetDir').value;
    sel.innerHTML = '<option value="">选择训练集目录…</option>' + tr.datasets.map((d) => `<option value="${escapeHtml(d.path)}">${escapeHtml(d.name)}（${d.images} 图/${d.captions} 标签）</option>`).join('');
    const m = tr.datasets.find((d) => d.path === cur);
    sel.value = m ? m.path : '';
    renderTrDsList();
    trDsRenderDanluVis(r.danlu);
  } catch (e) {
    if (log) toast(e.message, 'err');
  }
}

function trDsRenderDanluVis(d) {
  const box = $('trDsDanluVis');
  if (!box) return;
  if (!d) { box.innerHTML = '<div class="muted small">暂无同步检测结果</div>'; return; }
  const renderOne = (title, info, where) => {
    const ok = info && info.ok;
    const names = (info && info.visible) || [];
    const tags = names.length
      ? names.slice(0, 24).map((n) => `<span class="tr-ds-vis-tag">${svgIcon('folder')}${escapeHtml(n)}</span>`).join('') + (names.length > 24 ? `<span class="muted small">等 ${names.length} 个</span>` : '')
      : '<span class="muted small">（目录下还没有训练集文件夹，上传后立即可见）</span>';
    const errTxt = (info && (info.note || info.error)) || '未安装或未连通（WebUI 未运行时将在启动后自动生效）';
    return `<div class="tr-ds-vis-item">
      <div>${ok ? '✓' : '⚠︎'} <b>${escapeHtml(title)}</b> ${ok ? '<span style="color:#10b981">已指向共享目录</span>' : `<span style="color:#d97706">${escapeHtml(errTxt)}</span>`}</div>
      <div class="muted small" style="margin-top:2px">在丹炉里怎么选：${escapeHtml(where)}</div>
      <div class="tr-ds-vis-tags">${tags}</div>
    </div>`;
  };
  let html = '';
  const insts = d.instances || [];
  if (insts.length) {
    insts.forEach((it) => { html += renderOne(it.label || it.name, it, it.where || '训练参数中选择训练集目录'); });
  } else {
    html = renderOne('AI Toolkit 丹炉 · Target Dataset', d.aitoolkit, 'New Job → Dataset → Target Dataset 下拉框')
         + renderOne('秋叶训练器 · 选择训练集弹窗', d.akiba, '训练页面 → train_data_dir 右侧「选择训练集」按钮');
  }
  const customDs = (tr.danlus || []).filter((x) => x.kind !== 'aitoolkit' && x.kind !== 'akiba' && !(x.analysis && x.analysis.own_datasets_dir === d.root));
  if (customDs.length) {
    html += `<div class="muted small" style="margin-top:6px">※ 自定义训练器（${customDs.map((x) => escapeHtml(x.name)).join('、')}）训练时直接选择/填入共享训练集路径即可：<code>${escapeHtml(d.root || '')}</code></div>`;
  }
  box.innerHTML = html;
}

async function trDsSyncDanluNow() {
  $('trDsSyncBtn').disabled = true;
  try {
    const r = await trPost('/datasets/sync-danlu', {});
    trDsRenderDanluVis(r.danlu);
    toast(r.ok ? '目录映射同步成功：各丹炉内部已指向共享训练集目录' : '部分丹炉未同步成功（请确认其 WebUI 正在运行）', r.ok ? 'ok' : 'err');
    trLoadDatasets(false, false);
  } catch (e) {
    toast('同步失败：' + e.message, 'err');
  } finally {
    $('trDsSyncBtn').disabled = false;
  }
}

function renderTrDsList() {
  const box = $('trDsList');
  if (!tr.datasets.length) {
    box.innerHTML = '<div class="muted small">还没有训练集，在上方填写名称后选择文件上传即可自动创建</div>';
    return;
  }
  box.innerHTML = '';
  tr.datasets.forEach((d) => {
    const el = document.createElement('div');
    el.className = 'tr-ds-card';
    el.innerHTML = `<b>${svgIcon('folder')}${escapeHtml(d.name)}</b>
      <span class="muted">${escapeHtml(d.path)}</span>
      <span>图片 <b>${d.images}</b> 张 · 标签文件 <b>${d.captions}</b> 个</span>
      <div class="tr-ds-btns">
        <button class="tool-btn small" data-a="view">查看文件</button>
        <button class="tool-btn small primary" data-a="use">用它训练</button>
      </div>`;
    el.querySelector('[data-a="view"]').onclick = () => trViewDataset(d);
    el.querySelector('[data-a="use"]').onclick = () => {
      $('trDatasetDir').value = d.path;
      $('trDatasetSelect').value = d.path;
      switchTrPanel('train');
      toast(`已把「${d.name}」设为当前训练集`, 'ok');
    };
    box.appendChild(el);
  });
}

async function trViewDataset(d) {
  tr.selectedDs = d.path;
  try {
    const r = await trApi(`/datasets/files?path=${enc(d.path)}&log=1`);
    tr.dsFiles = r.items || [];
    $('trDsDetail').classList.remove('hidden');
    $('trDsDetailTitle').textContent = `${d.path}（共 ${tr.dsFiles.length} 个文件，最多显示 300 个）`;
    const fl = $('trDsFileList');
    fl.innerHTML = tr.dsFiles.map((f) => `<div><span>${escapeHtml(f.name)}</span><span class="muted">${fmtBytes(f.size)}</span></div>`).join('') || '<div class="muted">空目录</div>';
  } catch (e) { toast(e.message, 'err'); }
}

function trDsReadEntryAll(reader) {
  // Chrome 每次 readEntries 最多返回 100 项，必须循环读到空数组为止
  return new Promise((resolve, reject) => {
    const all = [];
    const step = () => reader.readEntries((batch) => {
      if (!batch.length) { resolve(all); return; }
      all.push(...batch);
      step();
    }, reject);
    step();
  });
}

async function trDsWalkEntry(entry, out) {
  if (entry.isFile) {
    const f = await new Promise((res, rej) => entry.file(res, rej));
    out.push({ file: f, rel: (entry.fullPath || f.name).replace(/^\/+/, '') });
  } else if (entry.isDirectory) {
    const kids = await trDsReadEntryAll(entry.createReader());
    for (const k of kids) await trDsWalkEntry(k, out);
  }
}

async function trDsReadDropped(dt) {
  const items = Array.from(dt.items || []);
  const entries = items.map((i) => (i.webkitGetAsEntry ? i.webkitGetAsEntry() : null)).filter(Boolean);
  if (!entries.length) return Array.from(dt.files || []).map((f) => ({ file: f, rel: f.webkitRelativePath || f.name }));
  const out = [];
  for (const en of entries) await trDsWalkEntry(en, out);
  return out;
}

function trDsAddEntries(items) {
  const clean = items.filter((it) => it && it.file && it.rel)
    .map((it) => ({ file: it.file, rel: String(it.rel).replace(/\\/g, '/').replace(/^\/+/, '') }))
    .filter((it) => !/(^|\/)(\.DS_Store|Thumbs\.db|desktop\.ini)$/i.test(it.rel) && !it.rel.includes('__MACOSX/'));
  if (!clean.length) return;

  // 单文件夹选择/拖入时：去掉外层根目录名作为目标训练集名称，内部子目录完整保留
  const roots = new Set(clean.map((it) => it.rel.split('/')[0]));
  if (roots.size === 1) {
    const rootName = [...roots][0];
    if (clean.some((it) => it.rel.startsWith(rootName + '/'))) {
      clean.forEach((it) => { if (it.rel.startsWith(rootName + '/')) it.rel = it.rel.slice(rootName.length + 1); });
      const curName = $('trDsName').value.trim();
      if (!curName || curName === 'anima_dataset' || curName === tr._dsAutoName) {
        const safeName = rootName.replace(/[\\/:*?"<>|]/g, '_').trim();
        if (safeName) { $('trDsName').value = safeName; tr._dsAutoName = safeName; }
      }
    }
  }

  const seen = new Set(tr.dsPendingFiles.map((it) => `${it.rel}::${it.file.size}`));
  for (const it of clean) {
    if (!it.rel) continue;
    const k = `${it.rel}::${it.file.size}`;
    if (!seen.has(k)) { seen.add(k); tr.dsPendingFiles.push(it); }
  }
  tr.dsPendingFiles.sort((a, b) => a.rel.localeCompare(b.rel));
  $('trDsResult').classList.add('hidden');
  trRenderDsPending();
}

function trRenderDsPending() {
  const list = tr.dsPendingFiles || [];
  const total = list.reduce((s, it) => s + (it.file.size || 0), 0);
  $('trDsUploadMsg').textContent = list.length
    ? `待传 ${list.length} 个文件 · 共 ${fmtBytes(total)}（子目录结构已保留）`
    : '未选择文件';
  const box = $('trDsPendingBox');
  box.classList.toggle('hidden', !list.length);
  if (list.length) {
    $('trDsPendingSummary').textContent = `查看待传文件清单（共 ${list.length} 个，${fmtBytes(total)}）`;
    $('trDsPendingList').innerHTML = list.slice(0, 200).map((it) => `<div><span>${escapeHtml(it.rel)}</span> <span class="muted">(${fmtBytes(it.file.size)})</span></div>`).join('')
      + (list.length > 200 ? `<div class="muted">…其余 ${list.length - 200} 个省略</div>` : '');
  }
}

function trDsUploadBatchOnce(batch, opts, onProgress) {
  return new Promise((resolve, reject) => {
    const fd = new FormData();
    fd.append('dataset', opts.name);
    fd.append('trigger', opts.trigger);
    fd.append('overwrite', opts.overwrite ? '1' : '0');
    fd.append('log', opts.log ? '1' : '0');
    fd.append('sync', opts.sync ? '1' : '0');
    batch.forEach((it) => { fd.append('paths', it.rel); fd.append('files', it.file, it.file.name); });
    const xhr = new XMLHttpRequest();
    xhr.open('POST', trUrl('/datasets/upload'));
    xhr.timeout = 180000;
    xhr.upload.onprogress = (ev) => { if (ev.lengthComputable && onProgress) onProgress(ev.loaded); };
    xhr.onload = () => {
      let j = null;
      try { j = JSON.parse(xhr.responseText); } catch (_) {}
      if (xhr.status >= 200 && xhr.status < 300 && j) resolve(j);
      else {
        const msg = (j && j.detail) ? (typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)) : `服务器返回 HTTP ${xhr.status}`;
        const e = new Error(msg); e.status = xhr.status; reject(e);
      }
    };
    xhr.onerror = () => { const e = new Error(`网络连接被重置或未收到响应（阶段：${xhr.readyState >= 4 ? '等待响应/写入远端' : '上传请求体'}）`); e.network = true; reject(e); };
    xhr.ontimeout = () => { const e = new Error('单批请求超时（180 秒未完成）'); e.network = true; reject(e); };
    xhr.send(fd);
  });
}

function trDsMakeBatches(items, maxBytes = 16 * 1024 * 1024, maxCount = 20) {
  const batches = [];
  let cur = [], curBytes = 0;
  for (const it of items) {
    const sz = it.file.size || 0;
    if (cur.length && (curBytes + sz > maxBytes || cur.length >= maxCount)) { batches.push(cur); cur = []; curBytes = 0; }
    cur.push(it); curBytes += sz;
  }
  if (cur.length) batches.push(cur);
  return batches;
}

const sleepMs = (ms) => new Promise((r) => setTimeout(r, ms));

async function trDsUpload() {
  if (tr.dsUploading) return;
  const pending = tr.dsPendingFiles || [];
  if (!pending.length) { toast('请先选择要上传的文件或文件夹', 'err'); return; }
  const name = $('trDsName').value.trim();
  if (!name) { toast('请填写训练集名称', 'err'); return; }

  const opts = {
    name,
    trigger: $('trDsTrigger').value.trim(),
    overwrite: !$('trDsSkipExisting').checked,
    sync: $('trDsSyncDanlu').checked,
  };
  const batches = trDsMakeBatches(pending);
  const totalBytes = pending.reduce((s, it) => s + (it.file.size || 0), 0) || 1;
  let doneBytes = 0, doneCount = 0, totalSaved = 0, totalSkipped = 0, totalCaps = 0, lastPath = '', lastDanlu = null;
  const failedFiles = [];
  const tStart = performance.now();

  tr.dsUploading = true;
  $('trDsUploadBtn').disabled = true;
  $('trDsClearBtn').disabled = true;
  $('trDsResult').classList.add('hidden');
  $('trDsProgress').classList.remove('hidden');
  $('trDsBar').style.width = '0%';
  $('trDsBar').style.background = '';
  $('trDsPct').textContent = '0%';
  $('trDsSpeedText').textContent = `准备上传 ${pending.length} 个文件（分 ${batches.length} 批）…`;

  try {
    for (let bi = 0; bi < batches.length; bi++) {
      const batch = batches[bi];
      const bBytes = batch.reduce((s, it) => s + (it.file.size || 0), 0);
      const bOpts = Object.assign({}, opts, { log: bi === batches.length - 1, sync: opts.sync && bi === batches.length - 1 });
      let res = null, lastErr = null;
      for (let attempt = 0; attempt < 4; attempt++) {
        if (attempt > 0) {
          const waitS = [1, 2, 4][attempt - 1] || 4;
          $('trDsSpeedText').textContent = `第 ${bi + 1}/${batches.length} 批遇到中断（${lastErr ? lastErr.message : ''}），${waitS} 秒后自动重试（第 ${attempt}/3 次）…`;
          await sleepMs(waitS * 1000);
        }
        const baseDone = doneBytes;
        const upT0 = performance.now();
        try {
          res = await trDsUploadBatchOnce(batch, bOpts, (loaded) => {
            const curDone = baseDone + Math.min(loaded, bBytes);
            const pct = Math.min(100, Math.round((curDone / totalBytes) * 100));
            $('trDsBar').style.width = pct + '%';
            $('trDsPct').textContent = pct + '%';
            const dtSec = (performance.now() - upT0) / 1000;
            const spd = dtSec > 0.2 ? (loaded / 1048576) / dtSec : 0;
            $('trDsSpeedText').textContent = `正在传第 ${bi + 1}/${batches.length} 批（已发 ${fmtBytes(loaded)}/${fmtBytes(bBytes)}${spd > 0 ? `，本地发送 ${spd.toFixed(1)} MB/s` : ''}）`;
          });
          break;
        } catch (e) {
          lastErr = e;
        }
      }
      if (!res) {
        // 本批彻底失败：未完成的文件留在待传列表里供一键续传
        tr.dsPendingFiles = batches.slice(bi).flat();
        trRenderDsPending();
        $('trDsBar').style.background = '#ef4444';
        const rb = document.createElement('div');
        rb.className = 'tr-ds-result err';
        rb.innerHTML = `<b>✕ 上传在第 ${bi + 1}/${batches.length} 批中断（已自动重试 3 次仍失败）</b><br>` +
          `原因：${escapeHtml(lastErr ? lastErr.message : '未知错误')}<br>` +
          `提示：已上传的部分已保留在远端，再次点击「开始上传」会自动跳过同名同大小文件继续传。建议先点「网络/链路诊断」查看瓶颈。 `;
        const btnRetry = document.createElement('button');
        btnRetry.type = 'button'; btnRetry.className = 'tool-btn small primary'; btnRetry.style.marginLeft = '8px';
        btnRetry.textContent = '重试剩余文件';
        btnRetry.onclick = trDsUpload;
        rb.appendChild(btnRetry);
        $('trDsResult').replaceWith(rb); rb.id = 'trDsResult';
        return;
      }
      doneBytes += bBytes;
      doneCount += batch.length;
      totalSaved += res.saved || 0;
      totalSkipped += res.skipped || 0;
      totalCaps += res.captions || 0;
      lastPath = res.path || lastPath;
      if (res.danlu) lastDanlu = res.danlu;
      if (res.errors && res.errors.length) failedFiles.push(...res.errors);
      const pctAll = Math.min(100, Math.round((doneBytes / totalBytes) * 100));
      $('trDsBar').style.width = pctAll + '%';
      $('trDsPct').textContent = pctAll + '%';
    }

    $('trDsBar').style.background = failedFiles.length ? '#f59e0b' : '#10b981';
    tr.dsPendingFiles = failedFiles.map((fe) => pending.find((it) => it.rel === fe.file)).filter(Boolean);
    trRenderDsPending();
    const secs = Math.max(1, (performance.now() - tStart) / 1000);
    const avgMbs = ((totalBytes - tr.dsPendingFiles.reduce((s, it) => s + it.file.size, 0)) / 1048576) / secs;
    $('trDsSpeedText').textContent = `已完成全部批次传输 · 平均 ${avgMbs >= 1 ? avgMbs.toFixed(1) : avgMbs.toFixed(2)} MB/s`;
    const rb = $('trDsResult');
    rb.className = 'tr-ds-result ' + (failedFiles.length ? 'warn' : 'ok');
    rb.innerHTML = `<b>${failedFiles.length ? '⚠︎ 上传完成但有少量文件失败' : '✓ 上传完成，各丹炉内部现在就能看到并选中！'}</b><br>` +
      `远端目录：<code>${escapeHtml(lastPath)}</code><br>` +
      `新写入 ${totalSaved} 个${totalSkipped ? `、跳过已存在 ${totalSkipped} 个` : ''}，补充触发词标签 ${totalCaps} 个，耗时 ${secs.toFixed(0)} 秒（平均 ${avgMbs.toFixed(1)} MB/s）` +
      (failedFiles.length ? `<br>失败文件：${escapeHtml(failedFiles.slice(0, 8).map((x) => x.file + '(' + x.error + ')').join('；'))}` : '') +
      `<div class="tr-inline" style="margin-top:8px">` +
      `<button type="button" class="tool-btn small primary" id="trDsGoAitk">去 AI Toolkit 选择此训练集</button>` +
      `<button type="button" class="tool-btn small" id="trDsGoAkiba">去秋叶训练器选择此训练集</button></div>`;
    $('trDsGoAitk').onclick = () => trStartAndOpenUi('aitoolkit', true);
    $('trDsGoAkiba').onclick = () => trStartAndOpenUi('akiba', true);
    toast(failedFiles.length ? '上传完成但有部分文件失败' : `训练集上传成功（${totalSaved + totalSkipped} 个文件），丹炉内已可选`, failedFiles.length ? 'err' : 'ok');
    trLoadDatasets(false, true);
  } finally {
    tr.dsUploading = false;
    $('trDsUploadBtn').disabled = false;
    $('trDsClearBtn').disabled = false;
  }
}

async function trDsRunDiagnostics() {
  if (tr.dsDiagRunning) return;
  tr.dsDiagRunning = true;
  const btn = $('trDsDiagBtn');
  btn.disabled = true;
  const box = $('trDsDiagBox');
  box.classList.remove('hidden');
  box.innerHTML = '<div class="muted">… 正在分两层检测：① 浏览器→本地后端回环上传 ② 后端→远端 SSH/SFTP 写入速度（约需 15~25 秒）…</div>';
  const rows = [];
  const addRow = (badge, label, detail, tip = '') => rows.push({ badge, label, detail, tip });

  try {
    // 1. 浏览器 → 本地后端 API 延迟
    let pingSum = 0;
    for (let i = 0; i < 3; i++) {
      const t0 = performance.now();
      await fetch('/api/health', { cache: 'no-store' });
      pingSum += performance.now() - t0;
    }
    addRow('✓', '浏览器 → 本地后端 API 延迟', `平均 ${(pingSum / 3).toFixed(1)} ms`);

    // 2. 浏览器 → 本地后端 8MB 原始请求体上传测试
    try {
      const buf = new Uint8Array(8 * 1024 * 1024);
      const t0 = performance.now();
      const resp = await fetch(trUrl('/diag/upload-echo'), { method: 'POST', body: buf });
      const dt = (performance.now() - t0) / 1000;
      const j = await resp.json();
      const mbs = 8 / Math.max(dt, 0.001);
      addRow(j.bytes === buf.length ? '✓' : '⚠︎', '浏览器 → 本地后端 8MB 上传测试',
        `收到 ${fmtBytes(j.bytes || 0)}，耗时 ${dt.toFixed(2)} 秒（${mbs.toFixed(1)} MB/s），HTTP ${resp.status}`,
        '若这一步就失败，说明本地 HTTP 通道（代理/防火墙/端口冲突）有问题，与 SSH 无关');
    } catch (e) {
      addRow('✕', '浏览器 → 本地后端 8MB 上传测试', `失败：${e.message}`, '本地 HTTP 大请求体被拦截或连接被重置');
    }

    // 3. 后端 → 远端 SSH / SFTP 实测
    const r = await trPost('/datasets/diag', {});
    for (const c of (r.checks || [])) {
      addRow(c.level === 'ok' ? '✓' : (c.level === 'warn' ? '⚠︎' : '✕'), c.label, c.detail, c.suggestion || '');
    }
    const localMbsRow = rows[1] && rows[1].detail.match(/（([\d.]+) MB\/s）/);
    const localMbs = localMbsRow ? parseFloat(localMbsRow[1]) : 999;
    const sftpMbs = (r.speed && r.speed.sftp_write_mbs) || 0;
    let verdict = '';
    if (sftpMbs > 0 && localMbs > sftpMbs * 2) {
      verdict = `结论：本地 HTTP 上传链路很快（${localMbs.toFixed(1)} MB/s），瓶颈在远端公网带宽/SFTP 链路（实测 ${sftpMbs.toFixed(1)} MB/s，1GB 约需 ${(1024 / sftpMbs / 60).toFixed(1)} 分钟）。新版已用流水线传输，点击上传会自动重试与断点续传。`;
    } else if (sftpMbs > 0) {
      verdict = `结论：两段链路速度接近（本地 ${localMbs.toFixed(1)} MB/s，远端 SFTP ${sftpMbs.toFixed(1)} MB/s），当前链路健康可正常上传。`;
    }
    box.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px"><b>${svgIcon('activity')} 上传链路诊断报告</b><button type="button" class="tool-btn small" id="trDiagClose">收起</button></div>`
      + rows.map((r2) => `<div class="tr-diag-row"><span class="tr-diag-badge">${r2.badge}</span><div><b>${escapeHtml(r2.label)}</b>：${escapeHtml(r2.detail)}${r2.tip ? `<div class="muted small">${escapeHtml(r2.tip)}</div>` : ''}</div></div>`).join('')
      + (verdict ? `<div class="tr-ds-result ok" style="margin-top:8px">${escapeHtml(verdict)}</div>` : '');
    $('trDiagClose').onclick = () => box.classList.add('hidden');
  } catch (e) {
    box.innerHTML = `<div class="tr-ds-result err">诊断请求失败：${escapeHtml(e.message)}</div>`;
  } finally {
    tr.dsDiagRunning = false;
    btn.disabled = false;
  }
}

async function trDsBatchCaption() {
  if (!tr.selectedDs) return;
  const cap = $('trDsBatchCaption').value.trim();
  if (!cap) { toast('请先输入要写入的标签内容', 'err'); return; }
  try {
    const r = await trPost('/datasets/caption', { path: tr.selectedDs, caption: cap, overwrite: false });
    toast(`已为 ${r.count} 张图片写入标签`, 'ok');
    const d = tr.datasets.find((x) => x.path === tr.selectedDs);
    if (d) { trLoadDatasets(false); trViewDataset(d); }
  } catch (e) { toast(e.message, 'err'); }
}

/* ---------------- 训练结果输出（勾选批量下载 + 自选保存位置） ---------------- */
function trLoadOutputs(log = false, danlu = '', opts = {}) {
  const keyDanlu = danlu || tr.outDanlu || '';
  return withInflight(`tr-outputs-${keyDanlu}`, () => trLoadOutputsInner(log, danlu, opts));
}

function trUpdateOutSelUI() {
  const total = tr.outItems.length;
  const sel = tr.outSelected.size;
  const info = $('trOutSelInfo');
  if (info) info.textContent = `已选 ${sel} / ${total} 项`;
  const allChecked = total > 0 && sel === total;
  ['trOutSelectAll', 'trOutSelectAllHead'].forEach((id) => {
    const cb = $(id);
    if (!cb) return;
    cb.checked = allChecked;
    cb.indeterminate = sel > 0 && sel < total;
  });
}

function trUpdateDirUI() {
  const label = $('trOutDirLabel');
  const clearBtn = $('trOutClearDir');
  if (!label) return;
  if (tr.downloadDirHandle && tr.downloadDirName) {
    label.textContent = `当前位置：📁 ${tr.downloadDirName}`;
    label.title = `所有下载将直接写入该本地文件夹（${tr.downloadDirName}）`;
    if (clearBtn) clearBtn.style.display = '';
  } else {
    label.textContent = '当前位置：每次下载时选择';
    label.title = '';
    if (clearBtn) clearBtn.style.display = 'none';
  }
}

async function trLoadOutputsInner(log = false, danlu = '', opts = {}) {
  if (!state.sid) return;
  try {
    const fresh = (opts.fresh || (log && !opts.auto)) ? 1 : 0;
    const r = await trApi(`/outputs?log=${log ? 1 : 0}&danlu=${encodeURIComponent(danlu || '')}&fresh=${fresh}`, { timeoutMs: 30000 });
    const rc = (r.roots || []).length || 1;
    $('trOutRoot').textContent = `已扫描全部丹炉输出目录（${rc} 个目录，含各丹炉默认产物目录与自定义目录） · 共 ${r.items.length} 个权重文件 · 按最新保存时间排序`;
    $('trOutRoot').title = (r.roots || [r.root]).filter(Boolean).join('\n');
    tr.outItems = r.items || [];
    const valid = new Set(tr.outItems.map((i) => i.path));
    for (const p of Array.from(tr.outSelected)) {
      if (!valid.has(p)) tr.outSelected.delete(p);
    }
    trUpdateOutSelUI();

    // 数据未变化时完全不动 DOM：不打断勾选、不闪屏、不丢滚动位置
    const sig = JSON.stringify(tr.outItems.map((i) => [i.path, i.size, i.mtime, i.source]));
    const body = $('trOutBody');
    if (sig === tr._outSig && body.dataset.rendered === '1') return;
    tr._outSig = sig;

    if (!tr.outItems.length) {
      body.innerHTML = '<tr><td colspan="6" class="muted">还没有训练产出的权重文件 —— 训练开始后达到保存步数会自动出现在这里</td></tr>';
      body.dataset.rendered = '1';
      return;
    }
    const wrap = $('trOutTableWrap');
    const prevScroll = wrap ? wrap.scrollTop : 0;
    body.innerHTML = '';
    tr.outItems.forEach((it) => {
      const trEl = document.createElement('tr');
      const srcBadge = it.source ? `<span style="font-size:11px;font-weight:500;padding:1px 6px;border-radius:4px;background:rgba(34,197,94,.14);color:#16a34a;margin-left:6px;white-space:nowrap">${escapeHtml(it.source)}</span>` : '';
      trEl.innerHTML = `<td style="text-align:center"><input type="checkbox" class="tr-out-check" ${tr.outSelected.has(it.path) ? 'checked' : ''}></td>
        <td style="font-weight:600">${escapeHtml(it.name)}${srcBadge}</td>
        <td>${escapeHtml(it.size_h)}</td><td>${escapeHtml(it.mtime)}</td>
        <td class="muted small" style="max-width:260px;word-break:break-all">${escapeHtml(it.dir)}</td>
        <td style="white-space:nowrap"><button class="tool-btn small primary">下载</button> <button class="tool-btn small">复制路径</button><span class="tr-batch-progress"></span></td>`;
      const cb = trEl.querySelector('.tr-out-check');
      cb.onchange = () => {
        if (cb.checked) tr.outSelected.add(it.path);
        else tr.outSelected.delete(it.path);
        trUpdateOutSelUI();
      };
      const dlBtn = trEl.querySelectorAll('button')[0];
      const pTxt = trEl.querySelector('.tr-batch-progress');
      dlBtn.onclick = () => downloadOutputItem(it, pTxt);
      trEl.querySelectorAll('button')[1].onclick = () => copyText(it.path);
      body.appendChild(trEl);
    });
    body.dataset.rendered = '1';
    if (wrap) wrap.scrollTop = prevScroll;
  } catch (e) { if (log) toast(e.message, 'err'); }
}

function trSetBatchProgress(visible, title, pct, text) {
  const box = $('trBatchDlBox');
  if (!box) return;
  box.classList.toggle('hidden', !visible);
  if (!visible) return;
  if (title !== undefined) $('trBatchDlTitle').textContent = title;
  if (pct !== undefined) $('trBatchDlBar').style.width = `${Math.max(0, Math.min(100, pct))}%`;
  if (text !== undefined) $('trBatchDlText').textContent = text;
}

async function _fetchAndWrite(url, writable, onProgress, signal, fetchInit = null) {
  let writerClosed = false;
  try {
    const resp = await fetch(url, { signal, cache: 'no-store', ...(fetchInit || {}) });
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try { const j = await resp.json(); detail = j.detail || JSON.stringify(j); } catch (_) { /* ignore */ }
      throw new Error(detail);
    }
    const total = Number(resp.headers.get('Content-Length')) || 0;
    const reader = resp.body.getReader();
    let received = 0;
    const t0 = performance.now();
    while (true) {
      if (signal && signal.aborted) {
        try { await reader.cancel(); } catch (_) {}
        throw new DOMException('Aborted', 'AbortError');
      }
      const { done, value } = await reader.read();
      if (done) break;
      received += value.byteLength;
      await writable.write(value);
      if (onProgress) {
        const secs = Math.max(0.1, (performance.now() - t0) / 1000);
        onProgress(received, total, received / secs);
      }
    }
    await writable.close();
    writerClosed = true;
    if (onProgress) onProgress(total || received, total || received, 0);
  } catch (err) {
    if (!writerClosed) {
      try { await writable.abort(err); } catch (_) {}
    }
    throw err;
  }
}

async function _downloadToDirHandle(dirHandle, fileName, url, onProgress, signal) {
  // 先请求确认响应成功后再打开目标文件句柄；失败时 abort 会丢弃临时写入，绝不留半截损坏权重
  const resp = await fetch(url, { signal, cache: 'no-store' });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try { const j = await resp.json(); detail = j.detail || JSON.stringify(j); } catch (_) {}
    throw new Error(detail);
  }
  const total = Number(resp.headers.get('Content-Length')) || 0;
  const fh = await dirHandle.getFileHandle(fileName, { create: true });
  const writable = await fh.createWritable();
  try {
    const reader = resp.body.getReader();
    let received = 0;
    const t0 = performance.now();
    while (true) {
      if (signal && signal.aborted) {
        try { await reader.cancel(); } catch (_) {}
        throw new DOMException('Aborted', 'AbortError');
      }
      const { done, value } = await reader.read();
      if (done) break;
      received += value.byteLength;
      await writable.write(value);
      if (onProgress) {
        const secs = Math.max(0.1, (performance.now() - t0) / 1000);
        onProgress(received, total, received / secs);
      }
    }
    await writable.close();
  } catch (err) {
    try { await writable.abort(err); } catch (_) {}
    throw err;
  }
}

async function downloadOutputItem(it, pTxt) {
  if (!state.sid) { toast('尚未连接 SSH', 'err'); return; }
  const url = trUrl(`/outputs/download?path=${enc(it.path)}`);
  const ctrl = new AbortController();
  const prog = (done, total, speed) => {
    if (!pTxt) return;
    const p = total ? Math.round(done * 100 / total) : 0;
    pTxt.textContent = `${p}% · ${fmtBytes(speed || 0)}/s`;
  };
  try {
    if (tr.downloadDirHandle) {
      toast(`正在下载到「${tr.downloadDirName}」：${it.name}`);
      await _downloadToDirHandle(tr.downloadDirHandle, it.name, url, prog, ctrl.signal);
      toast(`已保存到「${tr.downloadDirName}」：${it.name}`, 'ok');
      if (pTxt) pTxt.textContent = '已完成 ✓';
      return;
    }
    if (window.showSaveFilePicker) {
      let fh;
      try {
        fh = await window.showSaveFilePicker({ suggestedName: it.name });
      } catch (e) {
        if (e && e.name === 'AbortError') return;  // 用户取消另存为，不报错
        throw e;
      }
      const writable = await fh.createWritable();
      await _fetchAndWrite(url, writable, prog, ctrl.signal);
      toast('下载完成：' + it.name, 'ok');
      if (pTxt) pTxt.textContent = '已完成 ✓';
      return;
    }
    const a = document.createElement('a');
    a.href = url;
    a.download = it.name;
    document.body.appendChild(a); a.click(); a.remove();
    toast('已开始浏览器下载（中文文件名已适配）', 'ok');
  } catch (e) {
    if (e && e.name === 'AbortError') return;
    toast('下载失败：' + e.message, 'err');
    if (pTxt) pTxt.textContent = '下载失败';
  }
}

async function trPickDownloadDir() {
  if (!window.showDirectoryPicker) {
    toast('当前浏览器不支持直接写入指定文件夹，请用 Chrome / Edge 访问本工具，或使用「打包 ZIP 下载」', 'err');
    return null;
  }
  try {
    const handle = await window.showDirectoryPicker({ mode: 'readwrite', id: 'sshwb_weights' });
    tr.downloadDirHandle = handle;
    tr.downloadDirName = handle.name;
    trUpdateDirUI();
    toast(`已选定下载位置：${handle.name}（之后点「下载」或批量下载会直接存入此文件夹）`, 'ok');
    return handle;
  } catch (e) {
    if (e && e.name === 'AbortError') return null;
    toast('无法选择该文件夹：' + e.message, 'err');
    return null;
  }
}

async function trDownloadBatchByMode(mode) {
  if (!state.sid) return;
  if (tr._batchRunning) { toast('已有批量下载正在进行，可在进度条处取消'); return; }
  const items = tr.outItems.filter((i) => tr.outSelected.has(i.path));
  if (!items.length) { toast('请先勾选要下载的权重文件（可点左上角「全选」）', 'err'); return; }

  let dirHandle = null;
  if (mode === 'dir') {
    // 用户点击瞬间直接唤起系统文件夹选择框（满足浏览器手势要求），也可沿用已选位置
    if (tr.downloadDirHandle) {
      dirHandle = tr.downloadDirHandle;
    } else if (window.showDirectoryPicker) {
      const picked = await trPickDownloadDir();
      if (!picked) return;
      dirHandle = picked;
    } else {
      toast('当前浏览器不支持文件夹直写，已改为浏览器逐个下载；或点「打包 ZIP 下载」', '');
      mode = 'browser';
    }
  }

  const ctrl = new AbortController();
  tr._batchAbort = ctrl;
  tr._batchRunning = true;
  const btnIds = ['trOutPickDir', 'trOutDlBatchDir', 'trOutZipBatch', 'trOutBrowserBatch'];
  btnIds.forEach((id) => { if ($(id)) $(id).disabled = true; });
  const okList = [], failList = [];
  const tStart = performance.now();
  try {
    if (mode === 'browser') {
      // 浏览器原生下载逐个触发（间隔 1s，避免 Chrome 拦截多文件下载）
      trSetBatchProgress(true, `浏览器逐个下载 0/${items.length}`, 0, '如浏览器顶部提示「下载多个文件」，请点击允许');
      for (let i = 0; i < items.length; i++) {
        if (ctrl.signal.aborted) break;
        const it = items[i];
        const a = document.createElement('a');
        a.href = trUrl(`/outputs/download?path=${enc(it.path)}`);
        a.download = it.name;
        document.body.appendChild(a); a.click(); a.remove();
        okList.push(it.name);
        trSetBatchProgress(true, `浏览器逐个下载 ${i + 1}/${items.length}`, (i + 1) * 100 / items.length, `已触发：${it.name}（下载详情请看浏览器下载列表）`);
        await new Promise((r) => setTimeout(r, 1000));
      }
      toast(`已触发 ${okList.length} 个文件下载，请在浏览器下载列表查看进度`, 'ok');
      setTimeout(() => { if (!tr._batchRunning) trSetBatchProgress(false); }, 5000);
    } else {
      for (let i = 0; i < items.length; i++) {
        if (ctrl.signal.aborted) break;
        const it = items[i];
        const url = trUrl(`/outputs/download?path=${enc(it.path)}`);
        const onP = (done, total, speed) => {
          const filePct = total ? done / total : 0;
          trSetBatchProgress(true, `正在下载到「${dirHandle.name}」 (${i + 1}/${items.length})`,
            ((i + filePct) * 100) / items.length,
            `${it.name} · ${fmtBytes(done)} / ${fmtBytes(total || it.size)} · ${fmtBytes(speed || 0)}/s`);
        };
        try {
          await _downloadToDirHandle(dirHandle, it.name, url, onP, ctrl.signal);
          okList.push(it.name);
        } catch (e) {
          if (ctrl.signal.aborted || (e && e.name === 'AbortError')) break;
          failList.push(`${it.name}：${e.message}`);
        }
      }
      const secs = Math.round((performance.now() - tStart) / 1000);
      const summary = `完成 ${okList.length} 个${failList.length ? `，失败 ${failList.length} 个` : ''} · 用时 ${secs}s`;
      trSetBatchProgress(true, failList.length ? '批量下载结束（部分失败）' : '批量下载完成', failList.length ? undefined : 100, summary + (failList[0] ? ` · ${failList[0]}` : ''));
      toast(summary, failList.length ? 'err' : 'ok');
      if (failList.length) add_log_safe_batch(failList);
    }
  } finally {
    tr._batchRunning = false;
    tr._batchAbort = null;
    btnIds.forEach((id) => { if ($(id)) $(id).disabled = false; });
  }
}

function add_log_safe_batch(lines) {
  console.warn('批量下载失败项：', lines);
}

async function trZipDownloadSelected() {
  if (!state.sid) return;
  if (tr._batchRunning) { toast('已有批量下载正在进行，可在进度条处取消'); return; }
  const items = tr.outItems.filter((i) => tr.outSelected.has(i.path));
  if (!items.length) { toast('请先勾选要打包下载的权重文件', 'err'); return; }
  const fname = `weights_batch_${new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14)}.zip`;
  const url = trUrl('/outputs/download-zip');
  const bodyInit = { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ paths: items.map((i) => i.path) }) };

  let writable = null;
  let blobFallback = false;
  try {
    if (window.showSaveFilePicker) {
      let fh;
      try {
        fh = await window.showSaveFilePicker({ suggestedName: fname, types: [{ description: 'ZIP 压缩包', accept: { 'application/zip': ['.zip'] } }] });
      } catch (e) {
        if (e && e.name === 'AbortError') return;
        throw e;
      }
      writable = await fh.createWritable();
    } else {
      blobFallback = true;
    }
  } catch (e) {
    toast('无法准备保存位置：' + e.message, 'err');
    return;
  }

  const ctrl = new AbortController();
  tr._batchAbort = ctrl;
  tr._batchRunning = true;
  $('trOutZipBatch').disabled = true;
  try {
    trSetBatchProgress(true, `远端正在打包 ${items.length} 个权重文件为 ZIP…`, 5, '大文件打包需要一点时间，可点右上角取消');
    if (!blobFallback) {
      await _fetchAndWrite(url, writable, (done, total, speed) => {
        const p = total ? Math.round(done * 100 / total) : 50;
        trSetBatchProgress(true, `正在写入 ZIP 压缩包：${fname}`, p, `${fmtBytes(done)} / ${total ? fmtBytes(total) : '…'} · ${fmtBytes(speed || 0)}/s`);
      }, ctrl.signal, bodyInit);
    } else {
      const resp = await fetch(url, { ...bodyInit, signal: ctrl.signal });
      if (!resp.ok) { const j = await resp.json().catch(() => ({})); throw new Error(j.detail || `HTTP ${resp.status}`); }
      const blob = await resp.blob();
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = fname;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    }
    trSetBatchProgress(true, 'ZIP 打包下载完成 ✓', 100, `${items.length} 个权重已打包为 ${fname}`);
    toast('ZIP 下载完成', 'ok');
    setTimeout(() => { if (!tr._batchRunning) trSetBatchProgress(false); }, 6000);
  } catch (e) {
    if (e && e.name === 'AbortError') {
      trSetBatchProgress(true, '已取消 ZIP 下载', 0, '未生成完整压缩包，未产生残留文件');
      setTimeout(() => { if (!tr._batchRunning) trSetBatchProgress(false); }, 4000);
    } else {
      trSetBatchProgress(true, 'ZIP 下载失败', 0, e.message || String(e));
      toast('ZIP 下载失败：' + (e.message || e), 'err');
    }
  } finally {
    tr._batchRunning = false;
    tr._batchAbort = null;
    $('trOutZipBatch').disabled = false;
  }
}

/* ---------------- 底模管理 / 上传 ---------------- */
async function trLoadModels(log = false) {
  if (!state.sid) return;
  try {
    const r = await trApi(`/models?log=${log ? 1 : 0}`);
    tr.models = r;
    const box = $('trModelCards');
    box.innerHTML = '';
    (r.models || []).filter((m) => m && m.id !== 't8anima').forEach((m) => {
      const el = document.createElement('div');
      el.className = 'tr-model-card' + (m.exists ? ' ok' : '');
      el.innerHTML = `<h4><span>${escapeHtml(m.name)}</span><span class="tr-badge ${m.exists ? 'ok' : 'err'}">${m.exists ? '✓ 已就位' : '缺失'}</span></h4>
        <div class="muted small">${escapeHtml(m.role)} · 权重 ${fmtBytes(m.size || 0)}</div>
        <div class="muted small">${escapeHtml(m.extra || '')}</div>
        <div class="tr-model-path">${escapeHtml(m.path)}</div>
        <div class="tr-inline"><button class="tool-btn small primary" data-a="train">用它训练</button><button class="tool-btn small" data-a="copy">复制路径</button>${m.id === 'krea2' ? '<button class="tool-btn small" data-a="fix403">修复 Krea2 403</button>' : ''}</div>`;
      el.querySelector('[data-a="train"]').onclick = () => {
        switchTrPanel('train');
        if (m.kind && tr.presets[m.kind]) trApplyPreset(m.kind);
        else $('trBaseModel').value = m.path;
      };
      el.querySelector('[data-a="copy"]').onclick = () => copyText(m.path);
      const fbtn = el.querySelector('[data-a="fix403"]');
      if (fbtn) fbtn.onclick = () => trFixKrea2();
      box.appendChild(el);
    });
    $('trOtherModels').innerHTML = (r.others || []).map((o) => `<div><span>${escapeHtml(o.path)}</span><button class="tool-btn small" data-p="${escapeHtml(o.path)}">用作底模</button></div>`).join('') || '<span class="muted">无其它 safetensors</span>';
    $('trOtherModels').querySelectorAll('button[data-p]').forEach((b) => {
      b.onclick = () => { switchTrPanel('train'); $('trBaseModel').value = b.dataset.p; toast('已设为当前底模路径'); };
    });
  } catch (e) { if (log) toast(e.message, 'err'); }
}

async function trUploadBaseModels() {
  const input = $('trModelUploadInput');
  if (!input.files.length) { toast('请选择要上传的 .safetensors 底模文件', 'err'); return; }
  const fd = new FormData();
  fd.append('danlu', $('trModelUploadDanlu').value);
  fd.append('subdir', $('trModelUploadSubdir').value || 'user_models');
  Array.from(input.files).forEach((f) => fd.append('files', f, f.name));
  $('trModelUpProgress').classList.remove('hidden');
  try {
    await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', trUrl('/models/upload'));
      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable) {
          const p = Math.round((ev.loaded / ev.total) * 100);
          $('trModelUpBar').style.width = p + '%';
          $('trModelUpText').textContent = `上传中 ${p}% (${fmtBytes(ev.loaded)} / ${fmtBytes(ev.total)})`;
        }
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) resolve(JSON.parse(xhr.responseText));
        else reject(new Error('上传失败 ' + xhr.status));
      };
      xhr.onerror = () => reject(new Error('网络错误'));
      xhr.send(fd);
    }).then((r) => {
      toast('底模上传成功：' + (r.files[0] && r.files[0].path), 'ok');
      if (r.files[0]) { switchTrPanel('train'); $('trBaseModel').value = r.files[0].path; }
      trLoadModels(false);
    });
  } catch (e) { toast(e.message, 'err'); } finally { $('trModelUpProgress').classList.add('hidden'); }
}

/* ---------------- 配置保存/导入导出 & 路径配置 ---------------- */
function buildConfigPreview() {
  const payload = collectTrainPayload();
  if (payload.kind === 'anima') {
    return `# 由 SSH 工作台导出的 Anima 训练参数（表单备份 JSON 兼容说明见下方）\n# 导入此文件即可恢复表单\n${JSON.stringify(payload, null, 2)}\n`;
  }
  return JSON.stringify(payload, null, 2);
}

async function trSaveConfigRemote() {
  const name = $('trConfigFileName').value.trim() || `trainer-${tr.presetKind}-${Date.now()}.json`;
  try {
    const r = await trPost('/train/save-config', { filename: name, content: JSON.stringify(collectTrainPayload(), null, 2), kind: 'json' });
    toast('已保存到远端：' + r.path, 'ok');
    $('trConfigFileName').value = r.path;
  } catch (e) { toast(e.message, 'err'); }
}

function trExportConfigLocal() {
  const name = $('trConfigFileName').value.trim() || `trainer-${tr.presetKind}-config.json`;
  const blob = new Blob([JSON.stringify(collectTrainPayload(), null, 2)], { type: 'application/json;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = name.endsWith('.json') ? name : name + '.json';
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  toast('已导出配置到本地下载目录', 'ok');
}

function trImportConfigLocal() {
  const f = $('trImportFileInput').files[0];
  $('trImportFileInput').value = '';
  if (!f) return;
  const reader = new FileReader();
  reader.onload = () => {
    try {
      const text = String(reader.result || '');
      let obj = JSON.parse(text);
      if (obj.config && typeof obj.config === 'object') obj = obj.config;
      if (obj.kind && tr.presets[obj.kind]) trApplyPreset(obj.kind);
      const set = (id, key) => { if (obj[key] !== undefined) $(id).value = obj[key]; };
      set('trBaseModel', 'base_model'); set('trVaePath', 'vae_path'); set('trTePath', 'te_path');
      set('trDatasetDir', 'dataset_dir'); set('trOutputDir', 'output_dir'); set('trOutputName', 'output_name');
      set('trTrigger', 'trigger_word'); set('trSteps', 'steps'); set('trSaveEvery', 'save_every');
      set('trLr', 'lr'); set('trBatchSize', 'batch_size'); set('trResolution', 'resolution');
      set('trDim', 'network_dim'); set('trAlpha', 'network_alpha'); set('trRepeats', 'num_repeats'); set('trGpu', 'gpu');
      toast('已从本地文件导入训练参数', 'ok');
    } catch (_) {
      // 兼容 TOML 形式参数简单解析
      const text = String(reader.result || '');
      const get = (k) => { const re = new RegExp('^\\s*' + k + '\\s*=\\s*["\x27]?([^"\x27\\n#]+)', 'm'); const m = text.match(re); return m ? m[1].trim() : null; };
      const bm = get('pretrained_model_name_or_path'); if (bm) $('trBaseModel').value = bm;
      const st = get('max_train_steps'); if (st) $('trSteps').value = st;
      const lr = get('learning_rate'); if (lr) $('trLr').value = lr;
      toast('已解析 TOML 中的常用参数并填入表单', 'ok');
    }
  };
  reader.readAsText(f);
}

async function trLoadPaths() {
  try {
    const r = await trApi('/paths');
    const cfg = r.config || {};
    const labels = {
      datasets_dir: '训练集根目录', outputs_dir: '训练输出根目录', log_dir: '日志目录',
      aitk_models: 'AI Toolkit 底模目录', akiba_models: '秋叶底模目录', anima_models: 'Anima 底模目录',
      aitk_port: 'AI Toolkit WebUI 端口', akiba_port: '秋叶 WebUI 端口',
    };
    const form = $('trPathsForm');
    form.innerHTML = '';
    Object.keys(labels).forEach((k) => {
      const d = document.createElement('div');
      d.className = 'tr-field';
      d.innerHTML = `<label>${labels[k]} (${k})</label><input data-pk="${k}" value="${escapeHtml(String(cfg[k] ?? ''))}">`;
      form.appendChild(d);
    });
    $('trPathsToml').textContent = r.toml || '';
  } catch (e) { toast(e.message, 'err'); }
}

async function trSavePaths() {
  const cfg = {};
  $('trPathsForm').querySelectorAll('[data-pk]').forEach((i) => {
    const k = i.dataset.pk;
    cfg[k] = (k.endsWith('_port')) ? (parseInt(i.value, 10) || undefined) : i.value.trim();
  });
  try {
    const r = await trPost('/paths', { config: cfg });
    $('trPathsToml').textContent = r.toml;
    $('trPathsMsg').textContent = '已保存并同步写入远端 TOML 配置';
    toast('路径配置已保存', 'ok');
  } catch (e) { toast(e.message, 'err'); }
}

/* ---------------- 安装 / 自检 ---------------- */
async function trStartInstall(target) {
  const repair = $('trInstallRepair').checked;
  try {
    const r = await trPost('/install', { target, repair });
    tr.installLogPath = r.log_path;
    $('trInstallStatus').textContent = '正在安装，日志文件：' + r.log_path;
    toast(r.message, 'ok');
    const poll = async () => {
      if (!state.sid) return;
      try {
        const res = await trApi(`/install-log?path=${enc(tr.installLogPath)}&lines=200`);
        $('trInstallPre').textContent = res.text;
        $('trInstallPre').scrollTop = $('trInstallPre').scrollHeight;
        if (res.finished) {
          $('trInstallStatus').textContent = '安装脚本已执行结束（可查看上方退出码）';
          trRefreshOverview();
          if (tr.installPoll) { clearInterval(tr.installPoll); tr.installPoll = null; }
        }
      } catch (_) {}
    };
    if (tr.installPoll) clearInterval(tr.installPoll);
    tr.installPoll = setInterval(poll, 2000);
    poll();
  } catch (e) { toast(e.message, 'err'); }
}


/* ============================================================
 * 发布版新增：其他训练器弹窗、通用任务进度、底模拉取中心、解析详情
 * ============================================================ */
function openHubInfo(title, html) {
  $('hubInfoTitle').innerHTML = title;
  $('hubInfoBody').innerHTML = html;
  $('hubInfoModal').classList.remove('hidden');
}
$('hubInfoClose').onclick = () => $('hubInfoModal').classList.add('hidden');

/* ---------- 添加其他训练器弹窗 ---------- */
let dlUploadFile = null;

function setDlTab(tab) {
  tr.dlTab = tab;
  document.querySelectorAll('[data-dl-tab]').forEach((b) => b.classList.toggle('active', b.dataset.dlTab === tab));
  document.querySelectorAll('[data-dl-pane]').forEach((p) => p.classList.toggle('hidden', p.dataset.dlPane !== tab));
}
function openDanluModal(tab = 'git') {
  setDlTab(tab);
  $('dlModalMsg').className = 'tr-form-msg';
  $('dlModalMsg').textContent = '提交后会自动解析训练器内部文件（入口、端口、模型/数据集/输出目录、训练与打标脚本），生成顶部选择卡片和可视化操作图标。';
  $('danluModal').classList.remove('hidden');
}
$('danluModalClose').onclick = () => $('danluModal').classList.add('hidden');
$('dlModalCancel').onclick = () => $('danluModal').classList.add('hidden');
document.querySelectorAll('[data-dl-tab]').forEach((b) => { b.onclick = () => setDlTab(b.dataset.dlTab); });
$('dlPickArchiveBtn').onclick = (e) => { e.stopPropagation(); $('dlArchiveInput').click(); };
$('dlArchiveInput').onchange = (e) => {
  dlUploadFile = e.target.files[0] || null;
  if (dlUploadFile) $('dlUploadText').textContent = `已选择：${dlUploadFile.name}（${fmtBytes(dlUploadFile.size)}）`;
};
$('dlUploadDrop').addEventListener('dragover', (e) => { e.preventDefault(); $('dlUploadDrop').classList.add('dragging'); });
$('dlUploadDrop').addEventListener('dragleave', () => $('dlUploadDrop').classList.remove('dragging'));
$('dlUploadDrop').addEventListener('drop', (e) => {
  e.preventDefault(); e.stopPropagation();
  $('dlUploadDrop').classList.remove('dragging');
  const f = e.dataTransfer.files && e.dataTransfer.files[0];
  if (f) { dlUploadFile = f; $('dlUploadText').textContent = `已选择：${f.name}（${fmtBytes(f.size)}）`; }
});

$('dlModalSubmit').onclick = async () => {
  const btn = $('dlModalSubmit');
  const msg = $('dlModalMsg');
  btn.disabled = true;
  try {
    if (tr.dlTab === 'git') {
      const repo = $('dlGitUrl').value.trim();
      if (!repo) throw new Error('请填写 Git 仓库地址');
      msg.className = 'tr-form-msg'; msg.textContent = '正在提交拉取任务…';
      const r = await hubPost('/danlus/custom-git', {
        name: $('dlGitName').value.trim(), repo_url: repo, branch: $('dlGitBranch').value.trim(),
        dir: $('dlGitDir').value.trim(), port: parseInt($('dlGitPort').value, 10) || 0,
        install_cmd: $('dlGitInstall').value.trim(), start_cmd: $('dlGitStart').value.trim(),
        submodules: $('dlGitSubmodules').checked, start_after: $('dlGitStartAfter').checked,
      });
      $('danluModal').classList.add('hidden');
      toast(r.message || '已开始拉取', 'ok');
      await trRefreshOverview(true);
      if (r.task_id) openTaskModal(r.task_id);
    } else if (tr.dlTab === 'dir') {
      const dir = $('dlDirPath').value.trim();
      if (!dir) throw new Error('请填写远端目录绝对路径');
      msg.className = 'tr-form-msg'; msg.textContent = '正在解析远端目录并生成界面…';
      const r = await hubPost('/danlus/register-dir', {
        dir, name: $('dlDirName').value.trim(), port: parseInt($('dlDirPort').value, 10) || 0,
        start_cmd: $('dlDirStart').value.trim(),
      });
      $('danluModal').classList.add('hidden');
      toast(r.message || '已生成界面与图标', 'ok');
      await trRefreshOverview(true);
      tr.iconScope = r.danlu.id;
      renderTrIconScope(); renderTrIcons(); trRefreshOverview(true);
      openDanluInfoModal(r.danlu.id);
    } else {
      if (!dlUploadFile) throw new Error('请选择要上传的压缩包（.zip / .tar.gz / .tgz / .tar）');
      msg.className = 'tr-form-msg'; msg.textContent = '正在上传并解压解析，请勿关闭页面…';
      $('dlUpProgress').classList.remove('hidden');
      const fd = new FormData();
      fd.append('name', $('dlUpName').value.trim());
      fd.append('port', String(parseInt($('dlUpPort').value, 10) || 0));
      fd.append('start_cmd', $('dlUpStart').value.trim());
      fd.append('install_cmd', $('dlUpInstall').value.trim());
      fd.append('auto_install', $('dlUpAutoInstall').checked ? '1' : '0');
      fd.append('auto_start', $('dlUpAutoStart').checked ? '1' : '0');
      fd.append('create_icons', '1');
      fd.append('file', dlUploadFile, dlUploadFile.name);
      const r = await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open('POST', hubUrl('/danlus/upload'));
        xhr.upload.onprogress = (ev) => {
          if (ev.lengthComputable) {
            const p = Math.round((ev.loaded / ev.total) * 100);
            $('dlUpBar').style.width = p + '%';
            $('dlUpPct').textContent = `上传中 ${p}%（${fmtBytes(ev.loaded)} / ${fmtBytes(ev.total)}）`;
          }
        };
        xhr.onload = () => {
          if (xhr.status >= 200 && xhr.status < 300) { try { resolve(JSON.parse(xhr.responseText)); } catch (e) { reject(e); } }
          else { try { reject(new Error(JSON.parse(xhr.responseText).detail || xhr.responseText)); } catch (_) { reject(new Error('上传失败 HTTP ' + xhr.status)); } }
        };
        xhr.onerror = () => reject(new Error('网络连接中断，上传未完成'));
        xhr.send(fd);
      });
      $('dlUpProgress').classList.add('hidden');
      $('danluModal').classList.add('hidden');
      toast(r.message || '上传解析完成', 'ok');
      await trRefreshOverview(true);
      tr.iconScope = r.danlu.id;
      renderTrIconScope(); renderTrIcons(); trRefreshOverview(true);
      if (r.task_id) openTaskModal(r.task_id);
      else openDanluInfoModal(r.danlu.id);
    }
  } catch (e) {
    msg.className = 'tr-form-msg err';
    msg.textContent = '操作失败：' + e.message;
  } finally {
    btn.disabled = false;
  }
};

/* ---------- 通用后台任务进度弹窗 ---------- */
function openTaskModal(taskId) {
  if (tr.taskTimer) { clearInterval(tr.taskTimer); tr.taskTimer = null; }
  tr.taskId = taskId;
  $('taskModalLog').textContent = '加载任务日志…';
  $('taskModalSummary').textContent = '';
  $('taskModal').classList.remove('hidden');
  const poll = async () => {
    if (!$('taskModal') || $('taskModal').classList.contains('hidden')) return;
    try {
      const t = await hubApi('/tasks/' + encodeURIComponent(taskId));
      $('taskModalTitle').textContent = t.title || '后台任务';
      $('taskModalBadge').textContent = t.status;
      $('taskModalBadge').className = 'tr-badge ' + (t.status === 'done' ? 'ok' : (t.status === 'failed' ? 'err' : 'warn'));
      $('taskModalStatus').textContent = t.status === 'done' ? '✓ 已完成（界面与图标已自动刷新）' : (t.status === 'failed' ? '✕ 执行失败（可查看下方日志排查）' : '… 远端后台执行中…');
      const pct = t.status === 'done' ? 100 : Math.max(2, Math.min(100, (t.progress && t.progress.overall_percent) || 8));
      $('taskModalBar').style.width = pct + '%';
      $('taskModalProgWrap').style.display = t.kind === 'model_pull' || t.status === 'running' ? 'flex' : 'none';
      const pre = $('taskModalLog');
      const stick = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 120;
      pre.textContent = t.text || '(暂无日志输出)';
      if (stick) pre.scrollTop = pre.scrollHeight;
      if (t.status !== 'running') {
        const sr = t.start_results || {};
        const srList = Object.values(sr);
        let summary = '';
        if (srList.length) {
          summary = '自动启动结果：' + srList.map((s) => s.ok ? `✓ ${s.local_url || '已启动'}` : `⚠︎ ${s.message || '未启动成功'}`).join('；');
        }
        if (t.result && t.result.ok === false) summary += (summary ? '\n' : '') + '⚠︎ 部分步骤未完成：' + (t.result.summary || JSON.stringify(t.result.failed || []));
        const mi = t.meta_info || {};
        if (mi.krea2_fix) {
          summary += (summary ? '\n' : '') + `Krea2 403 自动绑定：${mi.krea2_fix.message || ''}`;
        }
        if (t.post_error) summary += '\n后处理提示：' + t.post_error;
        $('taskModalSummary').textContent = summary;
        if (tr.taskTimer) { clearInterval(tr.taskTimer); tr.taskTimer = null; }
        await trRefreshOverview(true);
        await trRefreshHubTasks();
        // 刷新预设绑定（模型拉取后路径自动填入）
        try { const pr = await trApi('/presets'); tr.presets = pr.presets || tr.presets; } catch (_) {}
      }
    } catch (e) {
      $('taskModalStatus').textContent = '读取任务状态失败：' + e.message;
    }
  };
  poll();
  tr.taskTimer = setInterval(poll, 2000);
}
$('taskModalClose').onclick = () => {
  $('taskModal').classList.add('hidden');
  if (tr.taskTimer) { clearInterval(tr.taskTimer); tr.taskTimer = null; }
};

/* ---------- 解析详情 / 配置样例 / 工具运行弹窗 ---------- */
function fmtList(arr) {
  return (arr && arr.length) ? arr.map((x) => `<span class="hub-chip">${escapeHtml(String(x))}</span>`).join('') : '<span class="muted small">未检测到</span>';
}

async function openDanluInfoModal(did) {
  let ent = (tr.danlus || []).find((d) => d.id === did);
  if (!ent) return;
  try { const r = await hubPost('/danlus/analyze', { danlu: did }); ent = r.danlu || ent; trRefreshOverview(true); } catch (_) {}
  const a = ent.analysis || {};
  const isBuiltin = ent.source === 'builtin' || did === 'aitoolkit' || did === 'akiba';
  const rows = [
    ['名称', ent.name], ['标识 ID', ent.id], ['类型 / 识别为', `${ent.kind} / ${a.kind_guess || '-'}`],
    ['目录', ent.dir], ['端口', ent.port], ['UI 类型', ent.ui_type || a.ui_type || '-'],
    ['Python 解释器', a.venv_python || ent.venv_python || '未检测到独立 venv（使用系统 python3）'],
    ['底模目录', ent.models_dir || a.models_dir || '-'],
    ['自身数据集目录', ent.own_datasets_dir || a.own_datasets_dir || '（将使用工作台共享训练集目录）'],
    ['输出目录', ent.outputs_dir || a.outputs_dir || '-'],
    ['启动候选入口', (a.start_candidates || []).join('、') || '-'],
  ];
  let html = `<table class="hub-kv-table">${rows.map(([k, v]) => `<tr><td>${k}</td><td>${escapeHtml(String(v))}</td></tr>`).join('')}</table>`;
  html += `<div class="muted small">解析到的能力：${escapeHtml(JSON.stringify(a.capabilities || []))}</div>`;
  html += `<div class="tr-sub-head">训练脚本</div><div class="hub-chip-list">${fmtList(a.train_scripts)}</div>`;
  html += `<div class="tr-sub-head">工具 / 打标脚本</div><div class="hub-chip-list">${fmtList(a.tool_scripts)}</div>`;
  html += `<div class="tr-sub-head">配置样例文件</div><div class="hub-chip-list">${fmtList(a.config_samples)}</div>`;
  html += `<div class="tr-inline" style="margin-top:12px;flex-wrap:wrap">
    <button class="tool-btn small primary" id="hubBtnReanalyze">重新解析并生成图标</button>
    <button class="tool-btn small" id="hubBtnInstallDeps">安装 / 初始化依赖</button>
    ${!isBuiltin ? '<button class="tool-btn small danger" id="hubBtnRemoveDl">从卡片移除该训练器</button>' : ''}
  </div>`;
  openHubInfo(`${svgIcon('search')} <span>${escapeHtml(ent.name)} · 结构与能力解析</span>`, html);
  $('hubBtnReanalyze').onclick = async () => {
    try {
      const r = await hubPost('/danlus/analyze', { danlu: did });
      toast(r.message || '重新解析完成', 'ok');
      await trRefreshOverview(true);
      openDanluInfoModal(did);
    } catch (e) { toast(e.message, 'err'); }
  };
  $('hubBtnInstallDeps').onclick = async () => {
    try {
      if (isBuiltin) {
        const r = await hubPost('/danlus/pull-builtin', { target: did, install_deps: true, start_ui: true });
        if (r.task_id) { $('hubInfoModal').classList.add('hidden'); openTaskModal(r.task_id); }
      } else {
        const r = await trPost('/install', { target: did });
        if (r.task_id) { $('hubInfoModal').classList.add('hidden'); openTaskModal(r.task_id); }
      }
    } catch (e) { toast(e.message, 'err'); }
  };
  if ($('hubBtnRemoveDl')) {
    $('hubBtnRemoveDl').onclick = async () => {
      if (!confirm(`确定从工作台卡片列表移除「${ent.name}」？\n（不会删除远端仓库文件，删除后仍可重新添加）`)) return;
      try {
        const r = await hubPost('/danlus/remove', { danlu_id: did, remove_files: false });
        toast(r.message || '已移除', 'ok');
        $('hubInfoModal').classList.add('hidden');
        if (tr.iconScope === did) tr.iconScope = '';
        await trRefreshOverview(true);
      } catch (e) { toast(e.message, 'err'); }
    };
  }
}

function openConfigsModal(did) {
  const ent = (tr.danlus || []).find((d) => d.id === did);
  if (!ent) return;
  const samples = ((ent.analysis || {}).config_samples) || [];
  let html = '<p class="muted small">点击下方样例文件名即可在线读取查看：</p><div class="hub-chip-list" id="cfgChipBox"></div><pre class="hub-cfg-preview" id="cfgPreviewBox">选择一个样例…</pre>';
  openHubInfo(`${svgIcon('sliders')} <span>${escapeHtml(ent.name)} · 配置样例</span>`, html);
  const box = $('cfgChipBox');
  samples.forEach((rel) => {
    const chip = document.createElement('span');
    chip.className = 'hub-chip clickable';
    chip.textContent = rel;
    chip.onclick = async () => {
      $('cfgPreviewBox').textContent = '读取中…';
      try {
        const fp = `${ent.dir.replace(/\/$/, '')}/${rel}`;
        const r = await api(`/api/files/${state.sid}/read?path=${encodeURIComponent(fp)}`);
        $('cfgPreviewBox').textContent = r.content || '(空文件)';
      } catch (e) { $('cfgPreviewBox').textContent = '读取失败：' + e.message; }
    };
    box.appendChild(chip);
  });
  if (!samples.length) box.innerHTML = '<span class="muted small">未在目录内解析到配置文件样例</span>';
}

function openRunCmdModal(did, mode, iconInfo) {
  const ent = (tr.danlus || []).find((d) => d.id === did);
  const dir = ent ? ent.dir : (tr.profile.home || '');
  const py = (ent && ent.venv_python) || 'python3';
  const script = mode === 'tool' && iconInfo && iconInfo.script ? iconInfo.script : '';
  let scripts = [];
  if (mode === 'train') scripts = ((ent && ent.analysis && ent.analysis.train_scripts) || []);
  else if (mode === 'tool') scripts = ((ent && ent.analysis && ent.analysis.tool_scripts) || []);

  let html = `<div class="muted small" style="margin-bottom:8px">执行目录：<code>${escapeHtml(dir)}</code></div>`;
  if (scripts.length) {
    html += `<div class="muted small">点击选择脚本填入下方命令：</div><div class="hub-chip-list" id="runScriptChips"></div>`;
  }
  html += `<label class="muted small">要执行的命令（支持 {python} 占位，自动指向丹炉 venv 解释器；也可直接写完整 shell 命令）</label>
    <textarea id="runCmdInput" rows="3" style="width:100%;margin-top:6px" spellcheck="false"></textarea>
    <div class="tr-inline" style="margin-top:12px;justify-content:flex-end">
      <button class="tool-btn primary" id="runCmdExecBtn">在远端后台执行并查看日志</button>
    </div>`;
  openHubInfo(mode === 'train' ? `${svgIcon('terminal')} 命令行训练` : `${svgIcon('tag')} ${escapeHtml(iconInfo && iconInfo.name ? iconInfo.name : '工具脚本')}`, html);
  const input = $('runCmdInput');
  input.value = script ? `{python} ${script}` : (scripts[0] ? `{python} ${scripts[0]}` : '{python} ');
  const chipBox = $('runScriptChips');
  if (chipBox) {
    scripts.forEach((s) => {
      const c = document.createElement('span');
      c.className = 'hub-chip clickable';
      c.textContent = s;
      c.onclick = () => { input.value = `{python} ${s} `; input.focus(); };
      chipBox.appendChild(c);
    });
  }
  $('runCmdExecBtn').onclick = async () => {
    const cmd = input.value.trim();
    if (!cmd) return;
    try {
      const r = await hubPost('/run-cmd', { danlu_id: did || '', command: cmd, name: mode === 'train' ? '命令行训练' : '训练器工具脚本' });
      $('hubInfoModal').classList.add('hidden');
      if (r.task_id) openTaskModal(r.task_id);
    } catch (e) { toast(e.message, 'err'); }
  };
}

/* ---------- 底模拉取中心 ---------- */
async function openModelPullModal(danluId, catalogId) {
  if (tr.mpTimer) { clearInterval(tr.mpTimer); tr.mpTimer = null; }
  $('mpFailBox').classList.add('hidden');
  $('modelPullModal').classList.remove('hidden');
  ensureMpStartBtn();
  if (!tr.danlus.length) {
    try { const r = await trApi('/overview'); tr.danlus = (r.danlus || []).filter((x) => x && x.id !== 't8anima'); } catch (_) {}
  }
  const sel = $('mpDanlu');
  sel.innerHTML = (tr.danlus || []).map((x) => `<option value="${escapeHtml(x.id)}">${escapeHtml(x.name)}${x.installed ? '' : '（未安装）'}</option>`).join('') || '<option value="aitoolkit">AI Toolkit 丹炉</option>';
  if (danluId && (tr.danlus || []).some((x) => x.id === danluId)) sel.value = danluId;
  else if (!catalogId) { if ((tr.danlus || []).some((x) => x.id === 'aitoolkit')) sel.value = 'aitoolkit'; }

  await loadMpCatalog(catalogId || tr.mpSelectedCat || 'krea2');
}
$('mpDanlu').onchange = () => loadMpCatalog(tr.mpSelectedCat);
$('mpMode').onchange = () => { if ($('mpStatusText').textContent.includes('失败')) $('mpRetryBtn').focus(); };

async function loadMpCatalog(keepId) {
  const did = $('mpDanlu').value || '';
  try {
    const r = await hubApi('/model-catalog?danlu_id=' + encodeURIComponent(did));
    tr.mpCatalog = r.catalog || [];
  } catch (e) {
    $('mpCatGrid').innerHTML = `<div class="muted small">读取模型目录失败：${escapeHtml(e.message)}</div>`;
    return;
  }
  if (keepId && tr.mpCatalog.some((c) => c.id === keepId)) tr.mpSelectedCat = keepId;
  else if (tr.mpCatalog.length) {
    // 默认按目标丹炉推荐模型
    const target = (tr.danlus || []).find((x) => x.id === did);
    const rec = target && (target.recommended_models || [])[0];
    tr.mpSelectedCat = rec && tr.mpCatalog.some((c) => c.id === rec) ? rec : tr.mpCatalog[0].id;
  }
  renderMpCatGrid();
}

function renderMpCatGrid() {
  const box = $('mpCatGrid');
  const known = (tr.overview && tr.overview.models) || [];
  box.innerHTML = '';
  tr.mpCatalog.forEach((c) => {
    const km = known.find((m) => m.kind === c.id && m.exists);
    const el = document.createElement('div');
    el.className = 'mp-cat-card' + (tr.mpSelectedCat === c.id ? ' active' : '');
    const target = (tr.danlus || []).find((x) => x.id === $('mpDanlu').value);
    el.innerHTML = `<h4><span>${escapeHtml(c.name)}</span>${km ? '<span class="tr-badge ok">对应预设已就位</span>' : ''}</h4>
      <div class="muted small">${escapeHtml(c.label || c.default_danlu)} · ${escapeHtml(c.size_text || (c.files_count + ' 个文件'))}</div>
      <div class="muted small">${escapeHtml(c.desc || '')}</div>
      <div class="mp-rel">主权重：<code>${escapeHtml(c.main_file_path || '')}</code></div>`;
    el.onclick = () => {
      tr.mpSelectedCat = c.id;
      if (target && c.default_danlu && (tr.danlus || []).some((d) => d.id === c.default_danlu)) {
        $('mpDanlu').value = c.default_danlu;
        loadMpCatalog(c.id);
        return;
      }
      renderMpCatGrid();
    };
    box.appendChild(el);
  });
  const cur = tr.mpCatalog.find((c) => c.id === tr.mpSelectedCat);
  if (cur) $('mpTargetDirText').textContent = `底模与配套编码器/VAE 将写入目标丹炉模型目录：${cur.resolved_models_root || ''}（拉取成功后训练表单自动填入路径）`;
}

$('mpCloseBtn').onclick = () => {
  $('modelPullModal').classList.add('hidden');
  if (tr.mpTimer) { clearInterval(tr.mpTimer); tr.mpTimer = null; }
};

$('mpRetryBtn').onclick = async () => {
  const curMode = $('mpMode').value;
  $('mpMode').value = curMode === 'global' ? 'cn' : 'global';
  toast('已切换下载源策略，重新拉取');
  await startMpTask();
};

let mpStartBtn = null;
function ensureMpStartBtn() {
  if (mpStartBtn && document.body.contains(mpStartBtn)) return mpStartBtn;
  mpStartBtn = document.createElement('button');
  mpStartBtn.className = 'tool-btn primary';
  mpStartBtn.type = 'button';
  mpStartBtn.innerHTML = svgIcon('download') + ' 开始拉取所选底模';
  mpStartBtn.onclick = startMpTask;
  const logPre = $('mpLogPre');
  logPre.parentNode.insertBefore(mpStartBtn, logPre);
  return mpStartBtn;
}

async function startMpTask() {
  ensureMpStartBtn();
  if (tr.mpTimer) { clearInterval(tr.mpTimer); tr.mpTimer = null; }
  $('mpFailBox').classList.add('hidden');
  const body = {
    catalog_id: $('mpCustomUrls').value.trim() ? '' : tr.mpSelectedCat,
    danlu_id: $('mpDanlu').value || '',
    mode: $('mpMode').value || 'auto',
    hf_token: $('mpHfToken').value.trim(),
    custom_urls: $('mpCustomUrls').value.trim(),
    custom_subdir: 'user_models',
  };
  $('mpStatusText').textContent = '正在启动远端下载任务…';
  $('mpLogPre').textContent = '初始化下载器与镜像源探测…';
  try {
    const r = await hubPost('/models/pull', body);
    tr.mpTaskId = r.task_id;
    $('mpTargetDirText').textContent = `${r.message}`;
    const poll = async () => {
      if ($('modelPullModal').classList.contains('hidden')) return;
      try {
        const t = await hubApi('/tasks/' + encodeURIComponent(tr.mpTaskId));
        const prog = t.progress || {};
        let pct = 0;
        if (t.status === 'done') pct = 100;
        else if (prog.overall_percent !== undefined && prog.overall_percent !== null) pct = Math.min(100, prog.overall_percent);
        $('mpBar').style.width = pct.toFixed(1) + '%';
        $('mpPctText').textContent = pct.toFixed(1) + '%';
        if (t.status === 'running') {
          $('mpStatusText').innerHTML = svgIcon('refresh') + ` 正在拉取底模（文件 ${prog.index || 1}/${prog.count || 1}）`;
          if (prog.rel) {
            $('mpFileText').textContent = `当前文件：${prog.rel} · 单文件 ${prog.file_percent || 0}% · 速度 ${prog.speed_mbs || 0} MB/s · 当前源：${prog.source || ''}`;
          }
        }
        const pre = $('mpLogPre');
        const stick = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 100;
        pre.textContent = t.text || '';
        if (stick) pre.scrollTop = pre.scrollHeight;

        if (t.status !== 'running') {
          if (tr.mpTimer) { clearInterval(tr.mpTimer); tr.mpTimer = null; }
          if (t.status === 'done' && t.result && t.result.ok !== false) {
            $('mpStatusText').innerHTML = svgIcon('checkCircle') + ' 底模拉取成功！已自动写入丹炉模型目录并更新训练预设绑定';
            $('mpFileText').textContent = `共成功 ${ (t.result.ok_files || []).length } 个文件，耗时 ${t.result.elapsed_s || 0} 秒。现在可直接打开训练页开始训练。`;
            $('mpBar').style.width = '100%'; $('mpPctText').textContent = '100%';
            toast('底模拉取成功，已自动同步到丹炉路径', 'ok');
            try { const pr = await trApi('/presets'); tr.presets = pr.presets || tr.presets; } catch (_) {}
            trLoadModels(false);
            trRefreshOverview(true);
          } else {
            $('mpStatusText').innerHTML = svgIcon('alertCircle') + ' 底模拉取失败';
            let reason = '';
            if (t.result) {
              if (t.result.summary) reason += t.result.summary + '\n';
              if (Array.isArray(t.result.failed) && t.result.failed.length) {
                reason += t.result.failed.map((f) => `• ${f.rel}: ${f.error}`).join('\n') + '\n';
              }
            }
            if (!reason) reason = '所有镜像源均未能完整下载（常见原因：网络不可达、仓库受限需要 HF Token，或代理阻断）。';
            reason += '可点击「换源重试」切换国内/国外源，或点击「改为手动上传本地底模」。';
            $('mpFailReason').textContent = reason;
            $('mpFailBox').classList.remove('hidden');
            toast('底模拉取失败，请换源重试或手动上传本地底模', 'err');
          }
        }
      } catch (e) {
        $('mpLogPre').textContent += '\n[读取进度异常] ' + e.message + '\n';
      }
    };
    poll();
    tr.mpTimer = setInterval(poll, 2000);
  } catch (e) {
    $('mpStatusText').innerHTML = svgIcon('alertCircle') + ' 启动拉取失败';
    $('mpFailReason').textContent = e.message;
    $('mpFailBox').classList.remove('hidden');
  }
}

// 手动上传回退：直接上传到当前弹窗选中的目标丹炉模型目录
$('mpManualUploadBtn').onclick = () => $('mpManualFileInput').click();
$('mpManualFileInput').onchange = async (e) => {
  const files = Array.from(e.target.files || []);
  if (!files.length) return;
  const did = $('mpDanlu').value || 'aitoolkit';
  const fd = new FormData();
  fd.append('danlu', did);
  fd.append('subdir', 'user_models');
  files.forEach((f) => fd.append('files', f, f.name));
  $('mpStatusText').innerHTML = svgIcon('upload') + ` 正在手动上传 ${files.length} 个底模文件到目标丹炉…`;
  try {
    await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', trUrl('/models/upload'));
      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable) {
          const p = Math.round((ev.loaded / ev.total) * 100);
          $('mpBar').style.width = p + '%';
          $('mpPctText').textContent = p + '%';
          $('mpFileText').textContent = `上传中 ${fmtBytes(ev.loaded)} / ${fmtBytes(ev.total)}`;
        }
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) { try { resolve(JSON.parse(xhr.responseText)); } catch (err) { reject(err); } }
        else { try { reject(new Error(JSON.parse(xhr.responseText).detail || '上传失败')); } catch (_) { reject(new Error('上传失败 HTTP ' + xhr.status)); } }
      };
      xhr.onerror = () => reject(new Error('上传网络错误'));
      xhr.send(fd);
    }).then((r) => {
      $('mpFailBox').classList.add('hidden');
      $('mpStatusText').innerHTML = svgIcon('checkCircle') + ' 手动上传成功！文件已放入目标丹炉模型目录';
      $('mpFileText').textContent = (r.files || []).map((f) => f.path).join('\n');
      toast('手动底模上传成功，路径已就绪', 'ok');
      if (r.files && r.files[0]) { switchTrPanel('train'); $('trBaseModel').value = r.files[0].path; }
      trLoadModels(false);
      trRefreshOverview(true);
    });
  } catch (err) {
    toast('手动上传失败：' + err.message, 'err');
    $('mpFailReason').textContent += '\n手动上传也失败了：' + err.message;
  } finally {
    e.target.value = '';
  }
};

window.__trDebug = { tr, state, switchTrPanel, trShowIframe, trUpdateOutSelUI, trUpdateDirUI, refreshCurrentComponent, selfHealCurrentComponent, trApplyPreset, trFixKrea2, pullDanluByCard, trStartAndOpenUi, trLayout, trResetLayout };

export { api };
