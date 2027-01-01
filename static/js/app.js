// ===================== 工具函数 =====================

// 全局仓库缓存
let _factories = [];
let _factoriesLoaded = false;
// 登录态：是否处于“首次登录必须改密”状态 / 记下待进入系统的用户信息
let _mustChangePwd = false;
let _pendingUser = null;
// 当前登录用户（系统管理页据此显示个人设置与管理员页签）
let _currentUsername = '';
let _currentRole = '';






function showToast(msg, type = 'success', duration = 2500) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.className = 'toast show ' + type;
  setTimeout(() => { t.className = 'toast'; }, duration);
}

function showPage(id) {
  // 未完成首次改密前不允许进入任何功能页
  if (_mustChangePwd && id !== 'page-login') return;
  document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
  document.getElementById(id).classList.add('active');
  if (id === 'page-system-manage') initSystemManagePage();
  if (id === 'page-inbound') initIbPage();
  if (id === 'page-outbound') initObPage();
  if (id === 'page-inbound-query') initIbQueryPage();
  if (id === 'page-outbound-query') initObQueryPage();
  if (id === 'page-inventory') initInventoryPage();
}

// ===================== 仓库公共加载 =====================

async function loadFactoriesCache() {
  if (_factoriesLoaded) return _factories;
  try {
    const res = await api('GET', '/api/factories');
    if (res.code === 200) {
      _factories = res.data || [];
      _factoriesLoaded = true;
    }
  } catch (e) {
    console.error('加载仓库失败', e);
  }
  // 兜底：如果接口失败，使用默认值
  if (_factories.length === 0) {
    _factories = [{ id: 1, name: '仓库1', sort_order: 1 }, { id: 2, name: '仓库2', sort_order: 2 }];
    _factoriesLoaded = true;
  }
  return _factories;
}

function invalidateFactoriesCache() {
  _factoriesLoaded = false;
  _factories = [];
}

/** 渲染 radio 组（入库/出库页面用） */
function renderFactoryRadio(containerId, radioName, checkedName) {
  const container = document.getElementById(containerId);
  if (!container) return;
  const factories = _factories;
  container.innerHTML = factories.map((f, i) => `
    <label class="radio-label">
      <input type="radio" name="${radioName}" value="${escHtml(f.name)}" ${i === 0 || f.name === checkedName ? 'checked' : ''}> ${escHtml(f.name)}
    </label>
  `).join('');
}

/** 渲染 select 下拉（入库/出库查询用） */
function renderFactorySelect(selectId) {
  const sel = document.getElementById(selectId);
  if (!sel) return;
  // 保留第一个 option（如"全部"/"请选择"），若无则直接重建
  const firstOpt = sel.options[0];
  sel.innerHTML = '';
  if (firstOpt) sel.appendChild(firstOpt);
  _factories.forEach(f => {
    const opt = document.createElement('option');
    opt.value = f.name;
    opt.textContent = f.name;
    sel.appendChild(opt);
  });
}

/**
 * 统一的 API 请求封装。
 * - 统一附带 X-Requested-With 头，供后端 CSRF 同源校验
 * - POST/PUT/DELETE 支持 JSON 或 FormData（FormData 不设 Content-Type）
 * - GET 自动加 _t 时间戳，避免 304 缓存导致数据不刷新
 * - 网络异常 / 非 JSON 响应统一返回 {code, msg}，不向上抛
 */
async function api(method, url, body, isForm = false) {
  // 支持子路径部署（如 /wms/）：页面通过 <base> 或 BASE_PATH 提供前缀
  if (window.WMS_BASE_PATH && url.startsWith('/')) {
    url = window.WMS_BASE_PATH.replace(/\/+$/, '') + url;
  }
  const opts = {
    method,
    credentials: 'include',
    headers: { 'X-Requested-With': 'XMLHttpRequest' }
  };
  if (isForm) {
    opts.body = body;
  } else {
    opts.headers['Content-Type'] = 'application/json';
    if (body !== undefined && body !== null) opts.body = JSON.stringify(body);
  }
  if (method === 'GET') {
    url += (url.includes('?') ? '&' : '?') + '_t=' + Date.now();
  }
  try {
    const res = await fetch(url, opts);
    let data;
    try {
      data = await res.json();
    } catch (e) {
      return { code: res.status, msg: `服务器错误 (${res.status})` };
    }
    // 会话失效：回到登录页
    if (data && data.code === 401 && !/\/api\/(login|me|logout)(\?|$)/.test(url)) {
      _resetToLogin(data.msg || '登录状态已失效，请重新登录');
      return data;
    }
    // 未完成首次改密：本应被后端拦截，兜底弹出强制改密框
    if (data && data.code === 403 && data.must_change_pwd && !/\/api\/change-password/.test(url)) {
      checkSession();
    }
    return data;
  } catch (e) {
    return { code: -1, msg: '网络异常，请检查连接后重试' };
  }
}

// ===================== 登录 / 改密 =====================
function _resetToLogin(msg) {
  _mustChangePwd = false;
  _pendingUser = null;
  _currentUsername = '';
  _currentRole = '';
  const overlay = document.getElementById('force-pwd-overlay');
  if (overlay) overlay.classList.remove('show');
  const navbar = document.getElementById('navbar');
  if (navbar) navbar.style.display = 'none';
  showPage('page-login');
  if (msg) showToast(msg, 'error');
}

function enterApp(username, role) {
  _currentUsername = username || '';
  _currentRole = role || '';
  document.getElementById('nav-username').textContent = '👤 ' + username;
  document.getElementById('navbar').style.display = '';
  showPage('page-menu');
}

function showForcePwdModal(username) {
  _mustChangePwd = true;
  document.getElementById('force-pwd-user').textContent = username || '';
  document.getElementById('force-pwd-old').value = '';
  document.getElementById('force-pwd-new').value = '';
  document.getElementById('force-pwd-confirm').value = '';
  document.getElementById('navbar').style.display = 'none';
  showPage('page-login');
  document.getElementById('force-pwd-overlay').classList.add('show');
  setTimeout(() => {
    try { document.getElementById('force-pwd-old').focus(); } catch (_) {}
  }, 50);
}

async function doLogin() {
  const btn = document.getElementById('login-btn');
  if (btn && btn.disabled) return;
  const username = document.getElementById('login-username').value.trim();
  const password = document.getElementById('login-password').value.trim();
  if (!username || !password) { showToast('请输入用户名和密码', 'error'); return; }
  if (btn) { btn.disabled = true; btn.textContent = '登录中…'; }
  try {
    const res = await api('POST', '/api/login', { username, password });
    if (res.code === 200) {
      // 清空登录框
      document.getElementById('login-username').value = '';
      document.getElementById('login-password').value = '';
      _pendingUser = { username: res.username, role: res.role };
      if (res.must_change_pwd) {
        showToast('首次登录，请先修改密码', 'success');
        showForcePwdModal(res.username);
      } else {
        _pendingUser = null;
        showToast('登录成功', 'success');
        enterApp(res.username, res.role);
      }
    } else {
      showToast(res.msg || '登录失败', 'error');
    }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '登 录'; }
  }
}

async function logout() {
  await api('POST', '/api/logout');
  _resetToLogin();
  showToast('已退出登录');
}

// 检查登录状态
async function checkSession() {
  const res = await api('GET', '/api/me');
  if (res.code === 200) {
    _pendingUser = { username: res.user, role: res.role };
    if (res.must_change_pwd) {
      showForcePwdModal(res.user);
    } else {
      _pendingUser = null;
      enterApp(res.user, res.role);
    }
  }
}

async function submitForcePwd() {
  const btn = document.getElementById('force-pwd-submit');
  if (btn && btn.disabled) return;
  const oldPwd = document.getElementById('force-pwd-old').value.trim();
  const newPwd = document.getElementById('force-pwd-new').value.trim();
  const confirmPwd = document.getElementById('force-pwd-confirm').value.trim();
  if (!oldPwd || !newPwd || !confirmPwd) { showToast('请填写完整的密码信息', 'error'); return; }
  if (newPwd.length < 6) { showToast('新密码长度至少 6 位', 'error'); return; }
  if (newPwd === oldPwd) { showToast('新密码不能与原密码相同', 'error'); return; }
  if (newPwd !== confirmPwd) { showToast('两次输入的新密码不一致', 'error'); return; }
  if (btn) { btn.disabled = true; btn.textContent = '提交中…'; }
  try {
    const res = await api('POST', '/api/change-password', { old_password: oldPwd, new_password: newPwd });
    if (res.code === 200 && !res.must_change_pwd) {
      document.getElementById('force-pwd-overlay').classList.remove('show');
      _mustChangePwd = false;
      showToast('密码修改成功', 'success');
      const u = _pendingUser;
      _pendingUser = null;
      if (u) enterApp(u.username, u.role);
    } else {
      showToast(res.msg || '密码修改失败', 'error');
    }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '确认修改'; }
  }
}

// ===================== 系统管理 =====================

const SYS_ADMIN_TABS = ['users', 'factories', 'backup', 'audit'];

/** 打开系统管理页：根据当前角色重置个人设置并隐藏管理员页签 */
function initSystemManagePage() {
  const isAdmin = _currentRole === 'admin';
  document.querySelectorAll('.sys-admin-tab').forEach(el => {
    el.style.display = isAdmin ? '' : 'none';
  });
  document.querySelectorAll('.sys-admin-pane').forEach(el => {
    el.style.display = isAdmin ? '' : 'none';
  });
  const unameEl = document.getElementById('sys-profile-username');
  if (unameEl) unameEl.textContent = _currentUsername || '';
  const roleEl = document.getElementById('sys-profile-role');
  if (roleEl) roleEl.textContent = isAdmin ? '管理员' : '普通用户';
  const builtinAdmin = _currentUsername === 'admin';
  const input = document.getElementById('sys-new-username');
  const btn = document.getElementById('sys-username-submit');
  const tip = document.getElementById('sys-username-tip');
  if (input) {
    input.value = '';
    input.disabled = builtinAdmin;
  }
  if (btn) btn.disabled = builtinAdmin;
  if (tip) {
    tip.textContent = builtinAdmin
      ? '内置管理员账号（admin）不能修改用户名。'
      : '修改后请使用新用户名登录；当前登录保持有效。';
  }
  resetOwnProfileForm();
  switchSysTab('profile');
}

/** 切换系统管理页签（普通用户只能访问账号设置） */
function switchSysTab(tab) {
  if (_currentRole !== 'admin' && SYS_ADMIN_TABS.includes(tab)) tab = 'profile';
  document.querySelectorAll('#page-system-manage .sys-tab').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.sysTab === tab);
  });
  document.querySelectorAll('#page-system-manage .sys-pane').forEach(pane => {
    pane.classList.toggle('active', pane.id === 'sys-pane-' + tab);
  });
  if (tab === 'users') loadUsers();
  else if (tab === 'factories') loadFactories();
  else if (tab === 'backup') initBackupTab();
  else if (tab === 'audit') loadAuditLogs(1);
}

function resetOwnProfileForm() {
  ['sys-new-username', 'sys-pwd-old', 'sys-pwd-new', 'sys-pwd-confirm'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = '';
  });
}

let _changeUsernameBusy = false;
async function changeOwnUsername() {
  if (_changeUsernameBusy) return;
  if (_currentUsername === 'admin') { showToast('内置管理员账号不能修改用户名', 'error'); return; }
  const input = document.getElementById('sys-new-username');
  const newUsername = (input ? input.value : '').trim();
  if (!newUsername) { showToast('请输入新用户名', 'error'); return; }
  if (newUsername === _currentUsername) { showToast('新用户名与原用户名相同', 'error'); return; }
  if (newUsername.length > 64) { showToast('用户名不能超过 64 个字符', 'error'); return; }
  _changeUsernameBusy = true;
  const btn = document.getElementById('sys-username-submit');
  if (btn) btn.disabled = true;
  try {
    const res = await api('POST', '/api/change-username', { new_username: newUsername });
    if (res.code === 200) {
      _currentUsername = res.username || newUsername;
      const nav = document.getElementById('nav-username');
      if (nav) nav.textContent = '👤 ' + _currentUsername;
      const shown = document.getElementById('sys-profile-username');
      if (shown) shown.textContent = _currentUsername;
      if (input) input.value = '';
      showToast('用户名修改成功', 'success');
    } else {
      showToast(res.msg || '用户名修改失败', 'error');
    }
  } finally {
    _changeUsernameBusy = false;
    if (btn) btn.disabled = (_currentUsername === 'admin');
  }
}

let _changeOwnPwdBusy = false;
async function changeOwnPassword() {
  if (_changeOwnPwdBusy) return;
  const oldPwd = (document.getElementById('sys-pwd-old').value || '').trim();
  const newPwd = (document.getElementById('sys-pwd-new').value || '').trim();
  const confirmPwd = (document.getElementById('sys-pwd-confirm').value || '').trim();
  if (!oldPwd || !newPwd || !confirmPwd) { showToast('请填写完整的密码信息', 'error'); return; }
  if (newPwd.length < 6) { showToast('新密码长度至少 6 位', 'error'); return; }
  if (newPwd === oldPwd) { showToast('新密码不能与原密码相同', 'error'); return; }
  if (newPwd !== confirmPwd) { showToast('两次输入的新密码不一致', 'error'); return; }
  _changeOwnPwdBusy = true;
  const btn = document.getElementById('sys-pwd-submit');
  if (btn) btn.disabled = true;
  try {
    const res = await api('POST', '/api/change-password', { old_password: oldPwd, new_password: newPwd });
    if (res.code === 200) {
      ['sys-pwd-old', 'sys-pwd-new', 'sys-pwd-confirm'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.value = '';
      });
      showToast('密码修改成功', 'success');
    } else {
      showToast(res.msg || '密码修改失败', 'error');
    }
  } finally {
    _changeOwnPwdBusy = false;
    if (btn) btn.disabled = false;
  }
}

// ===================== 入库 =====================
let ibItems = [];

async function initIbPage() {
  ibItems = [];
  await loadFactoriesCache();
  renderFactoryRadio('ib-factory-group', 'ib-factory');
  // 包装形式默认选中标包
  document.getElementById('ib-pkgtype-std').checked = true;
  renderIbTable();
  addIbRow(); // 默认一行
}

// 通用函数：同步 tbody 中所有 input 的当前值到数组（防止手机端 oninput 未及时触发）
function syncCurrentInputs(tbodyId, items) {
  const tbody = document.getElementById(tbodyId);
  const rows = tbody.querySelectorAll('tr');
  rows.forEach((tr, i) => {
    if (i >= items.length) return;
    const inputs = tr.querySelectorAll('input');
    // 直接按 input 顺序同步到数组对应字段
    if (inputs[0]) items[i].batch_no = inputs[0].value;
    if (inputs[1]) items[i].equipment = inputs[1].value;   // 正整数字符串
    if (inputs[2]) items[i].package_no = inputs[2].value;  // 正整数字符串
    if (inputs[3]) items[i].weight = parseFloat(inputs[3].value) || 0;
  });
}

function renderIbTable() {
  const tbody = document.getElementById('ib-tbody');
  if (ibItems.length === 0) {
    tbody.innerHTML = '<tr><td colspan="5" class="no-data" style="padding:20px;text-align:center;color:#bbb;">暂无数据，请添加物料</td></tr>';
    return;
  }
  tbody.innerHTML = ibItems.map((item, i) => `
    <tr>
      <td class="td-no" data-row="1">${i + 1}</td>
      <td data-row="2"><input type="text" value="${escHtml(item.batch_no)}" oninput="ibItems[${i}].batch_no=this.value" placeholder="物料批号"></td>
      <td class="row-break" aria-hidden="true"></td>
      <td data-row="3"><input type="text" inputmode="numeric" pattern="[0-9]*" value="${escHtml(item.equipment)}" oninput="this.value=this.value.replace(/[^0-9]/g,'');ibItems[${i}].equipment=this.value" placeholder="设备"></td>
      <td data-row="3"><input type="text" inputmode="numeric" pattern="[0-9]*" value="${escHtml(item.package_no)}" oninput="this.value=this.value.replace(/[^0-9]/g,'');ibItems[${i}].package_no=this.value" placeholder="包号"></td>
      <td data-row="3"><input type="number" step="any" min="0.01" value="${escHtml(item.weight||'')}" oninput="ibItems[${i}].weight=parseFloat(this.value)||0" placeholder="质量" title="质量（kg）"></td>
      <td data-row="1"><button class="btn btn-danger btn-sm" onclick="removeIbRow(${i})">删</button></td>
    </tr>
  `).join('');
}

function addIbRow() {
  if (ibItems.length >= 500) { showToast('单次入库最多录入 500 条', 'error'); return; }
  // 添加行前先同步当前所有 input 的值到数组（防止手机端 oninput 未及时触发）
  syncCurrentInputs('ib-tbody', ibItems);

  const last = ibItems[ibItems.length - 1];
  const pkgType = document.querySelector('input[name="ib-package-type"]:checked')?.value || '标包';

  let newPkg = '';
  if (last && last.package_no) {
    const num = parseInt(last.package_no);
    newPkg = isNaN(num) ? last.package_no : String(num + 1);
  }

  if (pkgType === '非标包') {
    ibItems.push({
      batch_no: last ? last.batch_no : '',
      equipment: last ? last.equipment : '',
      package_no: newPkg,
      weight: ''
    });
  } else {
    ibItems.push({
      batch_no: last ? last.batch_no : '',
      equipment: last ? last.equipment : '',
      package_no: newPkg,
      weight: last ? last.weight : ''
    });
  }

  renderIbTable();

  setTimeout(() => {
    const rows = document.getElementById('ib-tbody').querySelectorAll('tr');
    const lastRow = rows[rows.length - 1];
    const inputs = lastRow.querySelectorAll('input');
    if (inputs.length > 0) {
      const focusIdx = pkgType === '非标包' ? 3 : (ibItems.length === 1 ? 0 : 1);
      inputs[Math.min(focusIdx, inputs.length - 1)].focus();
    }
  }, 50);
}

function removeIbRow(i) {
  syncCurrentInputs('ib-tbody', ibItems);
  ibItems.splice(i, 1);
  renderIbTable();
}

function previewInbound() {
  const factory = document.querySelector('input[name="ib-factory"]:checked')?.value || '';
  const pkgType = document.querySelector('input[name="ib-package-type"]:checked')?.value || '';
  if (!factory) { showToast('请选择仓库', 'error'); return; }
  if (ibItems.length === 0) { showToast('请至少录入一行物料', 'error'); return; }
  // 验证所有行
  for (let i = 0; i < ibItems.length; i++) {
    if (!ibItems[i].batch_no.trim()) { showToast(`第${i + 1}行批号不能为空`, 'error'); return; }
    if (!ibItems[i].equipment.trim()) { showToast(`第${i + 1}行设备不能为空`, 'error'); return; }
    if (!ibItems[i].package_no.toString().trim()) { showToast(`第${i + 1}行包号不能为空`, 'error'); return; }
    if (!ibItems[i].weight || ibItems[i].weight <= 0) { showToast(`第${i + 1}行质量须大于0`, 'error'); return; }
  }

  // 取第一行的设备作为主设备显示
  const line = ibItems[0].equipment.trim();

  // 生成预览单号（使用本地时间，与后端一致）
  const now = new Date();
  const pad = (n, l) => String(n).padStart(l || 2, '0');
  const preview = 'RK' + now.getFullYear() + pad(now.getMonth()+1) + pad(now.getDate())
    + pad(now.getHours()) + pad(now.getMinutes()) + pad(now.getSeconds()) + pad(now.getMilliseconds(), 3);
  document.getElementById('ib-order-no-preview').textContent = preview;
  document.getElementById('ib-confirm-factory').textContent = factory;
  document.getElementById('ib-confirm-line').textContent = line;
  document.getElementById('ib-confirm-pkgtype').textContent = pkgType;

  const tbody = document.getElementById('ib-confirm-tbody');
  let totalWeight = 0;
  tbody.innerHTML = ibItems.map((item, i) => {
    const listNo = `${item.batch_no}-${item.equipment}-${item.package_no}`;
    totalWeight += (item.weight || 0);
    return `<tr><td>${i + 1}</td><td>${escHtml(listNo)}</td><td>${escHtml(item.weight)}</td></tr>`;
  }).join('');
  document.getElementById('ib-confirm-total').textContent = ibItems.length;
  document.getElementById('ib-confirm-weight').textContent = totalWeight.toFixed(2);

  document.getElementById('ib-confirm-overlay').classList.add('show');
}

function closeIbConfirm() {
  document.getElementById('ib-confirm-overlay').classList.remove('show');
}

let _ibSubmitting = false;
async function submitInbound() {
  if (_ibSubmitting) return;
  const btn = document.getElementById('ib-confirm-submit');
  _ibSubmitting = true;
  if (btn) { btn.disabled = true; btn.textContent = '提交中…'; }
  try {
    const factory = document.querySelector('input[name="ib-factory"]:checked')?.value || '';
    const pkgType = document.querySelector('input[name="ib-package-type"]:checked')?.value || '';
    const line = ibItems[0].equipment.trim();
    const res = await api('POST', '/api/inbound', {
      factory, equipment: line, package_type: pkgType, items: ibItems
    });
    if (res.code === 200) {
      closeIbConfirm();
      showToast(`入库成功！单号：${res.order_no}`, 'success', 4000);
      initIbPage();
      showPage('page-menu');
    } else {
      showToast(res.msg || '提交失败', 'error');
    }
  } finally {
    _ibSubmitting = false;
    if (btn) { btn.disabled = false; btn.textContent = '✔ 确认入库'; }
  }
}

// ===================== 入库查询 =====================
let lastIbQueryData = [];
let lastIbSummaryData = [];
let lastIbSummaryQuery = { date_start: '', date_end: '', factory: '', equipment: '', batch_no: '' };
let lastIbSummaryDetailData = [];

function _ibFilterValues() {
  return {
    date_start: document.getElementById('iq-start').value.replace('T', ' '),
    date_end: document.getElementById('iq-end').value.replace('T', ' '),
    factory: document.getElementById('iq-factory').value,
    equipment: document.getElementById('iq-line').value.trim(),
    batch_no: document.getElementById('iq-batch').value.trim()
  };
}

function _resetIbSummaryView() {
  lastIbSummaryData = [];
  document.getElementById('iq-summary-card').style.display = 'none';
  document.getElementById('iq-summary-count').textContent = '';
  document.getElementById('iq-summary-tbody').innerHTML =
    '<tr><td colspan="5" class="no-data">请设置条件后点击「汇总」按钮</td></tr>';
}

function _resetIbListView() {
  lastIbQueryData = [];
  document.getElementById('iq-list-card').style.display = 'none';
  document.getElementById('iq-count').textContent = '';
  document.getElementById('iq-tbody').innerHTML =
    '<tr><td colspan="8" class="no-data">请设置条件后点击「查询」按钮</td></tr>';
}

async function initIbQueryPage() {
  // 默认：昨日8:00 ~ 今日8:00
  const today = new Date();
  today.setHours(8, 0, 0, 0);
  const yesterday = new Date(today);
  yesterday.setDate(yesterday.getDate() - 1);
  const fmt = (d) => {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const dd = String(d.getDate()).padStart(2, '0');
    const h = String(d.getHours()).padStart(2, '0');
    const mi = String(d.getMinutes()).padStart(2, '0');
    return `${y}-${m}-${dd}T${h}:${mi}`;
  };
  document.getElementById('iq-start').value = fmt(yesterday);
  document.getElementById('iq-end').value = fmt(today);
  await loadFactoriesCache();
  renderFactorySelect('iq-factory');
  lastIbSummaryQuery = { date_start: '', date_end: '', factory: '', equipment: '', batch_no: '' };
  _resetIbSummaryView();
  _resetIbListView();
}

function clearIbQuery() {
  document.getElementById('iq-start').value = '';
  document.getElementById('iq-end').value = '';
  const factorySel = document.getElementById('iq-factory');
  if (factorySel) factorySel.value = '';
  document.getElementById('iq-line').value = '';
  document.getElementById('iq-batch').value = '';
  lastIbSummaryQuery = { date_start: '', date_end: '', factory: '', equipment: '', batch_no: '' };
  _resetIbSummaryView();
  _resetIbListView();
}

async function queryInbound() {
  const params = new URLSearchParams(_ibFilterValues());
  const res = await api('GET', '/api/inbound/query?' + params);
  document.getElementById('iq-summary-card').style.display = 'none';
  document.getElementById('iq-list-card').style.display = '';
  const tbody = document.getElementById('iq-tbody');
  const countEl = document.getElementById('iq-count');
  if (res.code !== 200) {
    lastIbQueryData = [];
    countEl.textContent = '';
    tbody.innerHTML = `<tr><td colspan="8" class="no-data">查询失败：${escHtml(res.msg || '未知错误')}</td></tr>`;
    return;
  }
  const data = res.data || [];
  if (!data.length) {
    tbody.innerHTML = '<tr><td colspan="8" class="no-data">暂无数据</td></tr>';
    countEl.textContent = '';
    lastIbQueryData = [];
    return;
  }
  lastIbQueryData = data;
  if (res.truncated) {
    countEl.textContent =
      `已显示前 ${data.length} 条（结果超过上限 ${res.limit || 5000} 条，已截断，请缩小查询范围）`;
    showToast(`查询结果超过 ${res.limit || 5000} 条，已截断，请缩小查询范围`, 'error', 4000);
  } else {
    countEl.textContent = `共 ${data.length} 条`;
  }
  tbody.innerHTML = data.map(r => `
    <tr>
      <td class="pc-only">${escHtml(r.order_no)}</td>
      <td class="pc-only">${escHtml(r.created_at)}</td>
      <td class="pc-only">${escHtml(r.factory)}</td>
      <td class="pc-only">${escHtml(r.equipment)}</td>
      <td>${escHtml(r.seq)}</td>
      <td>${escHtml(r.list_no)}</td>
      <td>${escHtml(r.weight)}</td>
      <td class="pc-only">${escHtml(r.operator)}</td>
    </tr>
  `).join('');
}

function exportInbound() {
  if (!lastIbQueryData.length) { showToast('暂无数据可导出，请先查询', 'error'); return; }
  const headers = ['入库单号', '入库时间', '仓库', '设备', '序号', '清单包号', '重量(kg)', '操作员'];
  const rows = lastIbQueryData.map(r => [r.order_no, r.created_at, r.factory, r.equipment, r.seq, r.list_no, r.weight, r.operator]);
  if (downloadXLSX(`入库查询_${_todayLocal()}.xlsx`, headers, rows)) showToast('导出成功', 'success');
}

async function summaryInbound() {
  const query = _ibFilterValues();
  lastIbSummaryQuery = query;
  const res = await api('GET', '/api/inbound/summary?' + new URLSearchParams(query));
  document.getElementById('iq-list-card').style.display = 'none';
  document.getElementById('iq-summary-card').style.display = '';
  const tbody = document.getElementById('iq-summary-tbody');
  const countEl = document.getElementById('iq-summary-count');
  if (res.code !== 200) {
    lastIbSummaryData = [];
    countEl.textContent = '';
    tbody.innerHTML = `<tr><td colspan="5" class="no-data">汇总失败：${escHtml(res.msg || '未知错误')}</td></tr>`;
    return;
  }
  const data = res.data || [];
  lastIbSummaryData = data;
  const truncated = !!res.truncated;
  const groups = res.group_count ?? data.length;
  const totalText = `合计 ${res.total_packages ?? 0} 包 / ${res.total_weight ?? 0} kg`;
  countEl.textContent = truncated
    ? `共 ${groups} 组，${totalText}，当前显示前 ${data.length} 组（已截断，请缩小汇总范围）`
    : `共 ${groups} 组，${totalText}`;
  if (truncated) {
    showToast(`汇总结果超过 ${res.limit || 5000} 组，已截断，请缩小汇总范围`, 'error', 4000);
  }
  if (!data.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="no-data">暂无入库汇总数据</td></tr>';
    return;
  }
  tbody.innerHTML = data.map((r, i) => `
    <tr class="inv-stat-row" data-action="view-iq-summary-detail" data-index="${i}" title="点击查看对应明细">
      <td>${escHtml(r.factory)}</td>
      <td>${escHtml(r.batch_no)}</td>
      <td>${escHtml(r.equipment)}</td>
      <td>${escHtml(r.pkg_count)}</td>
      <td>${escHtml(r.total_weight)}</td>
    </tr>
  `).join('');
}

function exportInboundSummary() {
  if (!lastIbSummaryData.length) { showToast('暂无数据可导出，请先汇总', 'error'); return; }
  const headers = ['仓库', '物料批次', '设备', '数量（包）', '质量合计（kg）'];
  const rows = lastIbSummaryData.map(r => [r.factory, r.batch_no, r.equipment, r.pkg_count, r.total_weight]);
  if (downloadXLSX(`入库汇总_${_todayLocal()}.xlsx`, headers, rows)) showToast('导出成功', 'success');
}

async function showIbSummaryDetail(index) {
  const row = lastIbSummaryData[index];
  if (!row) return;
  const params = new URLSearchParams({
    date_start: lastIbSummaryQuery.date_start || '',
    date_end: lastIbSummaryQuery.date_end || '',
    factory: row.factory ?? '',
    batch_no: row.batch_no ?? '',
    equipment: row.equipment ?? ''
  });
  const res = await api('GET', '/api/inbound/summary/details?' + params);
  if (res.code !== 200) {
    showToast(res.msg || '加载明细失败', 'error');
    return;
  }
  const data = res.data || [];
  lastIbSummaryDetailData = data;
  const total = typeof res.total === 'number' ? res.total : data.length;
  const truncated = !!res.truncated || total > data.length;
  document.getElementById('iq-summary-detail-title').textContent =
    `仓库：${row.factory ?? ''}　物料批次：${row.batch_no ?? ''}　设备：${row.equipment ?? ''}`;
  document.getElementById('iq-summary-detail-total').textContent = total;
  document.getElementById('iq-summary-detail-weight').textContent = res.total_weight ?? row.total_weight ?? 0;
  document.getElementById('iq-summary-detail-tip').textContent = truncated
    ? `（明细共 ${total} 条，仅显示前 ${data.length} 条，请缩小汇总范围）`
    : '';
  const tbody = document.getElementById('iq-summary-detail-tbody');
  if (!data.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="no-data">暂无明细数据</td></tr>';
  } else {
    tbody.innerHTML = data.map((item, i) => `
      <tr>
        <td>${i + 1}</td>
        <td>${escHtml(item.list_no)}</td>
        <td>${escHtml(item.weight)}</td>
        <td>${escHtml(item.factory)}</td>
        <td>${escHtml(item.package_type || '-')}</td>
        <td>${escHtml(item.inbound_time || '')}</td>
      </tr>
    `).join('');
  }
  document.getElementById('iq-summary-detail-overlay').classList.add('show');
  if (truncated) {
    showToast(`明细共 ${total} 条，仅显示前 ${data.length} 条，请缩小汇总范围`, 'error', 4000);
  }
}

function closeInboundSummaryDetail() {
  document.getElementById('iq-summary-detail-overlay').classList.remove('show');
}

function exportInboundSummaryDetail() {
  if (!lastIbSummaryDetailData.length) { showToast('暂无数据可导出', 'error'); return; }
  const headers = ['序号', '清单包号', '质量（kg）', '仓库', '包装形式', '入库时间'];
  const rows = lastIbSummaryDetailData.map((r, i) => [
    i + 1, r.list_no, r.weight, r.factory, r.package_type || '', r.inbound_time || ''
  ]);
  if (downloadXLSX(`入库汇总明细_${_todayLocal()}.xlsx`, headers, rows)) showToast('导出成功', 'success');
}

// ===================== 出库 =====================
let obItems = [];

async function initObPage() {
  obItems = [];
  await loadFactoriesCache();
  renderFactoryRadio('ob-factory-group', 'ob-factory');
  document.getElementById('ob-trip').value = '';
  renderObTable();
  addObRow();
}

function renderObTable() {
  const tbody = document.getElementById('ob-tbody');
  if (obItems.length === 0) {
    tbody.innerHTML = '<tr><td colspan="6" class="no-data" style="padding:20px;text-align:center;color:#bbb;">暂无数据，请添加物料</td></tr>';
    return;
  }
  tbody.innerHTML = obItems.map((item, i) => `
    <tr>
      <td class="td-no" data-row="1">${i + 1}</td>
      <td data-row="2"><input type="text" value="${escHtml(item.batch_no)}" oninput="obItems[${i}].batch_no=this.value" placeholder="物料批号"></td>
      <td class="row-break" aria-hidden="true"></td>
      <td data-row="3"><input type="text" inputmode="numeric" pattern="[0-9]*" value="${escHtml(item.equipment)}" oninput="this.value=this.value.replace(/[^0-9]/g,'');obItems[${i}].equipment=this.value" placeholder="设备"></td>
      <td data-row="3"><input type="text" inputmode="numeric" pattern="[0-9]*" value="${escHtml(item.package_no)}" oninput="this.value=this.value.replace(/[^0-9]/g,'');obItems[${i}].package_no=this.value" placeholder="包号"></td>
      <td data-row="3"><input type="number" step="any" min="0.01" value="${escHtml(item.weight||'')}" oninput="obItems[${i}].weight=parseFloat(this.value)||0" placeholder="质量" title="质量（kg）"></td>
      <td data-row="1"><button class="btn btn-danger btn-sm" onclick="removeObRow(${i})">删</button></td>
    </tr>
  `).join('');
}

function addObRow() {
  if (obItems.length >= 500) { showToast('单次出库最多录入 500 条', 'error'); return; }
  syncCurrentInputs('ob-tbody', obItems);

  const last = obItems[obItems.length - 1];
  obItems.push({
    batch_no: last ? last.batch_no : '',
    equipment: last ? last.equipment : '',
    package_no: '',
    weight: last ? last.weight : ''
  });

  renderObTable();

  setTimeout(() => {
    const rows = document.getElementById('ob-tbody').querySelectorAll('tr');
    const lastRow = rows[rows.length - 1];
    const inputs = lastRow.querySelectorAll('input');
    if (inputs.length > 2) inputs[2].focus();
    else if (inputs.length > 0) inputs[0].focus();
  }, 50);
}

function removeObRow(i) {
  syncCurrentInputs('ob-tbody', obItems);
  obItems.splice(i, 1);
  renderObTable();
}

function previewOutbound() {
  const factory = document.querySelector('input[name="ob-factory"]:checked')?.value || '';
  const trip = document.getElementById('ob-trip').value.trim();
  if (!factory) { showToast('请选择仓库', 'error'); return; }
  if (!trip) { showToast('请输入车次', 'error'); return; }
  if (obItems.length === 0) { showToast('请至少录入一行物料', 'error'); return; }
  for (let i = 0; i < obItems.length; i++) {
    if (!obItems[i].batch_no.trim()) { showToast(`第${i + 1}行批号不能为空`, 'error'); return; }
    if (!obItems[i].equipment.trim()) { showToast(`第${i + 1}行设备不能为空`, 'error'); return; }
    if (!obItems[i].package_no.toString().trim()) { showToast(`第${i + 1}行包号不能为空`, 'error'); return; }
    if (!obItems[i].weight || obItems[i].weight <= 0) { showToast(`第${i + 1}行质量须大于0`, 'error'); return; }
  }

  const now = new Date();
  const pad = (n, l) => String(n).padStart(l || 2, '0');
  const preview = 'CK' + now.getFullYear() + pad(now.getMonth()+1) + pad(now.getDate())
    + pad(now.getHours()) + pad(now.getMinutes()) + pad(now.getSeconds()) + pad(now.getMilliseconds(), 3);
  document.getElementById('ob-order-no-preview').textContent = preview;
  document.getElementById('ob-confirm-factory').textContent = factory;
  document.getElementById('ob-confirm-trip').textContent = trip;

  const tbody = document.getElementById('ob-confirm-tbody');
  let totalWeight = 0;
  tbody.innerHTML = obItems.map((item, i) => {
    const listNo = `${item.batch_no}-${item.equipment}-${item.package_no}`;
    totalWeight += (item.weight || 0);
    return `<tr><td>${i + 1}</td><td>${escHtml(listNo)}</td><td>${escHtml(item.weight)}</td></tr>`;
  }).join('');
  document.getElementById('ob-confirm-total').textContent = obItems.length;
  document.getElementById('ob-confirm-weight').textContent = totalWeight.toFixed(2);

  document.getElementById('ob-confirm-overlay').classList.add('show');
}

function closeObConfirm() {
  document.getElementById('ob-confirm-overlay').classList.remove('show');
}

let _obSubmitting = false;
async function submitOutbound() {
  if (_obSubmitting) return;
  const btn = document.getElementById('ob-confirm-submit');
  _obSubmitting = true;
  if (btn) { btn.disabled = true; btn.textContent = '校验中…'; }
  try {
    // 先校验库存
    const checkRes = await api('POST', '/api/outbound/check', { items: obItems });
    if (checkRes.code !== 200) {
      showToast(checkRes.msg || '库存校验失败', 'error');
      return;
    }

    if (checkRes.no_stock_count > 0) {
      // 有无库存条目，弹窗提醒
      const tbody = document.getElementById('ob-no-stock-tbody');
      tbody.innerHTML = checkRes.no_stock.map(item => {
        const listNo = item.list_no || `${item.batch_no}-${item.equipment}-${item.package_no}`;
        const reason = '未入库或已出库';
        return `<tr><td>${escHtml(listNo)}</td><td style="color:#ff4d4f;">${reason}</td></tr>`;
      }).join('');

      const tip = document.getElementById('ob-stock-warn-tip');
      if (checkRes.in_stock_count > 0) {
        tip.innerHTML = `有库存：<strong style="color:#52c41a;">${checkRes.in_stock_count} 条</strong>，无库存：<strong style="color:#ff4d4f;">${checkRes.no_stock_count} 条</strong>。点击下方按钮可仅出库有库存的条目。`;
        document.getElementById('ob-stock-warn-ok').style.display = '';
      } else {
        tip.innerHTML = `<strong style="color:#ff4d4f;">所有条目均无库存</strong>，无法出库，请检查物料录入是否正确。`;
        document.getElementById('ob-stock-warn-ok').style.display = 'none';
      }

      document.getElementById('ob-stock-warn-overlay').classList.add('show');
      return;
    }

    // 全部有库存，直接提交
    await doSubmitOutbound(true);
  } finally {
    _obSubmitting = false;
    if (btn) { btn.disabled = false; btn.textContent = '✔ 确认出库'; }
  }
}

function closeObStockWarn() {
  document.getElementById('ob-stock-warn-overlay').classList.remove('show');
}

async function doSubmitOutbound(alreadyLocked = false) {
  if (!alreadyLocked) {
    if (_obSubmitting) return;
    _obSubmitting = true;
  }
  const btn = document.getElementById('ob-stock-warn-ok');
  if (btn) btn.disabled = true;
  try {
    closeObStockWarn();
    const factory = document.querySelector('input[name="ob-factory"]:checked')?.value || '';
    const trip = document.getElementById('ob-trip').value.trim();
    const res = await api('POST', '/api/outbound', { factory, trip, items: obItems });
    if (res.code === 200) {
      closeObConfirm();
      let msg = `出库成功！单号：${res.order_no}`;
      if (res.no_stock_count > 0) {
        msg += `\n（${res.no_stock_count} 条无库存已跳过）`;
      }
      showToast(msg, 'success', 5000);
      initObPage();
      showPage('page-menu');
    } else {
      showToast(res.msg || '提交失败', 'error');
    }
  } finally {
    if (!alreadyLocked) _obSubmitting = false;
    if (btn) btn.disabled = false;
  }
}

// ===================== 出库查询 =====================
let lastObQueryData = [];
let lastObOrderMap = {};  // order_no -> { order info + items[] }
let lastObSummaryData = [];
let lastObSummaryQuery = { date: '', factory: '', trip: '', batch_no: '' };
let lastObSummaryDetailData = [];

function _obQueryFilterValues() {
  return {
    date: document.getElementById('oq-date').value,
    factory: document.getElementById('oq-factory').value,
    trip: document.getElementById('oq-trip').value.trim(),
    batch_no: document.getElementById('oq-batch').value.trim()
  };
}

function _resetOqSummaryView() {
  lastObSummaryData = [];
  document.getElementById('oq-summary-card').style.display = 'none';
  document.getElementById('oq-summary-count').textContent = '';
  document.getElementById('oq-summary-tbody').innerHTML =
    '<tr><td colspan="5" class="no-data">请设置条件后点击「汇总」按钮</td></tr>';
}

function _resetOqListView() {
  lastObQueryData = [];
  lastObOrderMap = {};
  document.getElementById('oq-list-card').style.display = 'none';
  document.getElementById('oq-count').textContent = '';
  document.getElementById('oq-tbody').innerHTML =
    '<tr><td colspan="8" class="no-data">请设置条件后点击「查询」按钮</td></tr>';
}

async function initObQueryPage() {
  const el = document.getElementById('oq-date');
  if (el && !el.value) {
    const now = new Date();
    const y = now.getFullYear();
    const m = String(now.getMonth() + 1).padStart(2, '0');
    const d = String(now.getDate()).padStart(2, '0');
    el.value = `${y}-${m}-${d}`;
  }
  await loadFactoriesCache();
  renderFactorySelect('oq-factory');
  lastObSummaryQuery = { date: '', factory: '', trip: '', batch_no: '' };
  _resetOqSummaryView();
  _resetOqListView();
}

function clearObQuery() {
  document.getElementById('oq-date').value = '';
  const factorySel = document.getElementById('oq-factory');
  if (factorySel) factorySel.value = '';
  document.getElementById('oq-trip').value = '';
  document.getElementById('oq-batch').value = '';
  lastObSummaryQuery = { date: '', factory: '', trip: '', batch_no: '' };
  _resetOqSummaryView();
  _resetOqListView();
}

async function queryOutbound() {
  const params = new URLSearchParams(_obQueryFilterValues());
  const res = await api('GET', '/api/outbound/query?' + params);
  document.getElementById('oq-summary-card').style.display = 'none';
  document.getElementById('oq-list-card').style.display = '';
  const tbody = document.getElementById('oq-tbody');
  if (res.code !== 200) {
    tbody.innerHTML = `<tr><td colspan="8" class="no-data">查询失败：${escHtml(res.msg || '未知错误')}</td></tr>`;
    document.getElementById('oq-count').textContent = '';
    lastObQueryData = [];
    lastObOrderMap = {};
    return;
  }
  if (!res.data || !res.data.length) {
    tbody.innerHTML = '<tr><td colspan="8" class="no-data">暂无数据</td></tr>';
    document.getElementById('oq-count').textContent = '';
    lastObQueryData = [];
    lastObOrderMap = {};
    return;
  }
  lastObQueryData = res.data;

  // 按出库单号汇总
  const orderMap = {};
  res.data.forEach(r => {
    if (!orderMap[r.order_no]) {
      orderMap[r.order_no] = {
        order_no: r.order_no,
        created_at: r.created_at,
        factory: r.factory,
        trip: r.trip,
        operator: r.operator,
        items: [],
        totalWeight: 0
      };
    }
    orderMap[r.order_no].items.push(r);
    orderMap[r.order_no].totalWeight += (r.weight || 0);
  });
  lastObOrderMap = orderMap;

  const orderList = Object.values(orderMap);
  if (res.truncated) {
    document.getElementById('oq-count').textContent =
      `共 ${orderList.length} 单（明细已达上限 ${res.limit || 5000} 条，已截断，请缩小查询范围）`;
    showToast(`查询结果超过 ${res.limit || 5000} 条，已截断，请缩小查询范围`, 'error', 4000);
  } else {
    document.getElementById('oq-count').textContent = `共 ${orderList.length} 单`;
  }
  tbody.innerHTML = orderList.map(o => `
    <tr>
      <td><span class="order-link" data-action="show-ob-detail" data-order-no="${escHtml(o.order_no)}">${escHtml(o.order_no)}</span></td>
      <td>${escHtml(o.created_at)}</td>
      <td>${escHtml(o.factory)}</td>
      <td>${escHtml(o.trip)}</td>
      <td>${o.items.length}</td>
      <td>${o.totalWeight.toFixed(2)}</td>
      <td>${escHtml(o.operator)}</td>
      <td><button class="btn btn-primary btn-sm" data-action="show-ob-detail" data-order-no="${escHtml(o.order_no)}">详情</button></td>
    </tr>
  `).join('');
}

function exportOutbound() {
  if (!lastObQueryData.length) { showToast('暂无数据可导出，请先查询', 'error'); return; }
  const headers = ['出库单号', '出库时间', '仓库', '车次', '物料批号', '设备', '包号', '清单包号', '重量(kg)', '操作员'];
  const rows = lastObQueryData.map(r => [r.order_no, r.created_at, r.factory, r.trip, r.batch_no, r.equipment, r.package_no, r.list_no, r.weight, r.operator]);
  if (downloadXLSX(`出库查询_${_todayLocal()}.xlsx`, headers, rows)) showToast('导出成功', 'success');
}

async function summaryOutbound() {
  const query = _obQueryFilterValues();
  lastObSummaryQuery = query;
  const res = await api('GET', '/api/outbound/summary?' + new URLSearchParams(query));
  document.getElementById('oq-list-card').style.display = 'none';
  document.getElementById('oq-summary-card').style.display = '';
  const tbody = document.getElementById('oq-summary-tbody');
  const countEl = document.getElementById('oq-summary-count');
  if (res.code !== 200) {
    lastObSummaryData = [];
    countEl.textContent = '';
    tbody.innerHTML = `<tr><td colspan="5" class="no-data">汇总失败：${escHtml(res.msg || '未知错误')}</td></tr>`;
    return;
  }
  const data = res.data || [];
  lastObSummaryData = data;
  const truncated = !!res.truncated;
  const groups = res.group_count ?? data.length;
  const totalText = `合计 ${res.total_packages ?? 0} 包 / ${res.total_weight ?? 0} kg`;
  countEl.textContent = truncated
    ? `共 ${groups} 组，${totalText}，当前显示前 ${data.length} 组（已截断，请缩小汇总范围）`
    : `共 ${groups} 组，${totalText}`;
  if (truncated) {
    showToast(`汇总结果超过 ${res.limit || 5000} 组，已截断，请缩小汇总范围`, 'error', 4000);
  }
  if (!data.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="no-data">暂无出库汇总数据</td></tr>';
    return;
  }
  tbody.innerHTML = data.map((r, i) => `
    <tr class="inv-stat-row" data-action="view-oq-summary-detail" data-index="${i}" title="点击查看对应明细">
      <td>${escHtml(r.factory)}</td>
      <td>${escHtml(r.trip)}</td>
      <td>${escHtml(r.batch_no)}</td>
      <td>${escHtml(r.pkg_count)}</td>
      <td>${escHtml(r.total_weight)}</td>
    </tr>
  `).join('');
}

function exportOutboundSummary() {
  if (!lastObSummaryData.length) { showToast('暂无数据可导出，请先汇总', 'error'); return; }
  const headers = ['仓库', '车次', '物料批次', '数量（包）', '质量合计（kg）'];
  const rows = lastObSummaryData.map(r => [r.factory, r.trip, r.batch_no, r.pkg_count, r.total_weight]);
  if (downloadXLSX(`出库汇总_${_todayLocal()}.xlsx`, headers, rows)) showToast('导出成功', 'success');
}

async function showOqSummaryDetail(index) {
  const row = lastObSummaryData[index];
  if (!row) return;
  const params = new URLSearchParams({
    date: lastObSummaryQuery.date || '',
    factory: row.factory ?? '',
    trip: row.trip ?? '',
    batch_no: row.batch_no ?? ''
  });
  const res = await api('GET', '/api/outbound/summary/details?' + params);
  if (res.code !== 200) {
    showToast(res.msg || '加载明细失败', 'error');
    return;
  }
  const data = res.data || [];
  lastObSummaryDetailData = data;
  const total = typeof res.total === 'number' ? res.total : data.length;
  const truncated = !!res.truncated || total > data.length;
  document.getElementById('oq-summary-detail-title').textContent =
    `仓库：${row.factory ?? ''}　车次：${row.trip ?? ''}　物料批次：${row.batch_no ?? ''}`;
  document.getElementById('oq-summary-detail-total').textContent = total;
  document.getElementById('oq-summary-detail-weight').textContent = res.total_weight ?? row.total_weight ?? 0;
  document.getElementById('oq-summary-detail-tip').textContent = truncated
    ? `（明细共 ${total} 条，仅显示前 ${data.length} 条，请缩小汇总范围）`
    : '';
  const tbody = document.getElementById('oq-summary-detail-tbody');
  if (!data.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="no-data">暂无明细数据</td></tr>';
  } else {
    tbody.innerHTML = data.map((item, i) => `
      <tr>
        <td>${i + 1}</td>
        <td>${escHtml(item.list_no)}</td>
        <td>${escHtml(item.weight)}</td>
        <td>${escHtml(item.factory)}</td>
        <td>${escHtml(item.trip)}</td>
        <td>${escHtml(item.outbound_time || '')}</td>
      </tr>
    `).join('');
  }
  document.getElementById('oq-summary-detail-overlay').classList.add('show');
  if (truncated) {
    showToast(`明细共 ${total} 条，仅显示前 ${data.length} 条，请缩小汇总范围`, 'error', 4000);
  }
}

function closeOutboundSummaryDetail() {
  document.getElementById('oq-summary-detail-overlay').classList.remove('show');
}

function exportOutboundSummaryDetail() {
  if (!lastObSummaryDetailData.length) { showToast('暂无数据可导出', 'error'); return; }
  const headers = ['序号', '清单包号', '质量（kg）', '仓库', '车次', '出库时间'];
  const rows = lastObSummaryDetailData.map((r, i) => [
    i + 1, r.list_no, r.weight, r.factory, r.trip, r.outbound_time || ''
  ]);
  if (downloadXLSX(`出库汇总明细_${_todayLocal()}.xlsx`, headers, rows)) showToast('导出成功', 'success');
}

function showObDetail(orderNo) {
  const order = lastObOrderMap[orderNo];
  if (!order) return;
  document.getElementById('ob-detail-order-no').textContent = order.order_no;
  document.getElementById('ob-detail-factory').textContent = order.factory;
  document.getElementById('ob-detail-trip').textContent = order.trip;
  document.getElementById('ob-detail-operator').textContent = order.operator;
  document.getElementById('ob-detail-time').textContent = order.created_at;
  document.getElementById('ob-detail-total').textContent = order.items.length;
  document.getElementById('ob-detail-weight').textContent = order.totalWeight.toFixed(2);

  const tbody = document.getElementById('ob-detail-tbody');
  tbody.innerHTML = order.items.map((item, i) => `
    <tr>
      <td>${i + 1}</td>
      <td class="pc-only">${escHtml(item.batch_no)}</td>
      <td class="pc-only">${escHtml(item.equipment)}</td>
      <td class="pc-only">${escHtml(item.package_no)}</td>
      <td>${escHtml(item.list_no)}</td>
      <td>${escHtml(item.weight)}</td>
    </tr>
  `).join('');

  document.getElementById('ob-detail-overlay').classList.add('show');
}

function closeObDetail() {
  document.getElementById('ob-detail-overlay').classList.remove('show');
}

function exportOutboundDetail() {
  const orderNo = document.getElementById('ob-detail-order-no').textContent;
  const order = lastObOrderMap[orderNo];
  if (!order || !order.items.length) { showToast('无数据可导出', 'error'); return; }
  const headers = ['序号', '物料批号', '设备', '包号', '清单包号', '重量(kg)'];
  const rows = order.items.map((item, i) => [i + 1, item.batch_no, item.equipment, item.package_no, item.list_no, item.weight]);
  if (downloadXLSX(`出库单_${orderNo}.xlsx`, headers, rows)) showToast('导出成功', 'success');
}

// ===================== 仓库管理 =====================

async function loadFactories() {
  const res = await api('GET', '/api/factories');
  const tbody = document.getElementById('fm-tbody');
  if (res.code !== 200) {
    tbody.innerHTML = '<tr><td colspan="5" class="no-data">加载失败</td></tr>';
    return;
  }
  _factories = res.data || [];
  _factoriesLoaded = true;
  if (_factories.length === 0) {
    tbody.innerHTML = '<tr><td colspan="5" class="no-data">暂无仓库数据</td></tr>';
    return;
  }
  tbody.innerHTML = _factories.map(f => `
    <tr>
      <td>${escHtml(f.id)}</td>
      <td>${escHtml(f.name)}</td>
      <td>${escHtml(f.sort_order)}</td>
      <td>${escHtml(f.created_at || '')}</td>
      <td>
        <button class="btn btn-primary btn-sm" data-action="edit-factory" data-id="${escHtml(f.id)}" data-name="${escHtml(f.name)}" data-order="${escHtml(f.sort_order)}">改</button>
        <button class="btn btn-danger btn-sm" data-action="delete-factory" data-id="${escHtml(f.id)}" data-name="${escHtml(f.name)}">删</button>
      </td>
    </tr>
  `).join('');
}

let _addFactoryBusy = false;
async function addFactory() {
  if (_addFactoryBusy) return;
  const name = document.getElementById('fm-name').value.trim();
  const order = parseInt(document.getElementById('fm-order').value) || 0;
  if (!name) { showToast('请输入仓库名称', 'error'); return; }
  _addFactoryBusy = true;
  try {
    const res = await api('POST', '/api/factories', { name, sort_order: order });
    if (res.code === 200) {
      showToast('添加成功');
      document.getElementById('fm-name').value = '';
      document.getElementById('fm-order').value = '0';
      invalidateFactoriesCache();
      loadFactories();
    } else {
      showToast(res.msg || '添加失败', 'error');
    }
  } finally {
    _addFactoryBusy = false;
  }
}

function openEditFactory(id, name, order) {
  document.getElementById('edit-fid').value = id;
  document.getElementById('edit-fname').value = name;
  document.getElementById('edit-forder').value = order;
  document.getElementById('edit-factory-overlay').classList.add('show');
}

function closeEditFactory() {
  document.getElementById('edit-factory-overlay').classList.remove('show');
}

let _saveEditFactoryBusy = false;
async function saveEditFactory() {
  if (_saveEditFactoryBusy) return;
  const id = document.getElementById('edit-fid').value;
  const name = document.getElementById('edit-fname').value.trim();
  const order = parseInt(document.getElementById('edit-forder').value) || 0;
  if (!name) { showToast('仓库名称不能为空', 'error'); return; }
  _saveEditFactoryBusy = true;
  try {
    const res = await api('PUT', `/api/factories/${id}`, { name, sort_order: order });
    if (res.code === 200) {
      showToast('修改成功');
      closeEditFactory();
      invalidateFactoriesCache();
      loadFactories();
    } else {
      showToast(res.msg || '修改失败', 'error');
    }
  } finally {
    _saveEditFactoryBusy = false;
  }
}

function deleteFactory(id, name) {
  showGenericConfirm('删除仓库', `确认删除仓库「${name}」？此操作不可撤销。`, '确认删除', async function() {
    const res = await api('DELETE', `/api/factories/${id}`);
    if (res.code === 200) {
      showToast('删除成功');
      invalidateFactoriesCache();
      loadFactories();
    } else {
      showToast(res.msg || '删除失败', 'error');
    }
  });
}

// ===================== 库存管理（库存查询 + 库存统计） =====================

let lastInvQueryData = [];

function _invFilterValues() {
  return {
    date_start: document.getElementById('ist-start').value,
    date_end: document.getElementById('ist-end').value,
    factory: document.getElementById('ist-factory').value,
    equipment: document.getElementById('ist-equipment').value.trim(),
    list_no: document.getElementById('ist-list-no').value.trim()
  };
}

async function initInventoryPage() {
  await loadFactoriesCache();
  renderFactorySelect('ist-factory');
  renderFactorySelect('inv-edit-factory');
  // 清空查询/统计条件和结果，等待用户手动统计或查询
  document.getElementById('ist-start').value = '';
  document.getElementById('ist-end').value = '';
  const factorySel = document.getElementById('ist-factory');
  if (factorySel) factorySel.value = '';
  document.getElementById('ist-equipment').value = '';
  document.getElementById('ist-list-no').value = '';
  lastInvQueryData = [];
  document.getElementById('inv-list-card').style.display = 'none';
  document.getElementById('inv-tbody').innerHTML = '<tr><td colspan="9" class="no-data">请设置条件后点击「查询」按钮</td></tr>';
  document.getElementById('inv-count').textContent = '';
  _resetInvStatsView();
}

async function queryInventory() {
  const params = new URLSearchParams(_invFilterValues());
  const res = await api('GET', `/api/inventory?${params}`);
  document.getElementById('ist-result-card').style.display = 'none';
  document.getElementById('inv-list-card').style.display = '';
  const tbody = document.getElementById('inv-tbody');
  const countEl = document.getElementById('inv-count');
  if (res.code !== 200) {
    lastInvQueryData = [];
    tbody.innerHTML = `<tr><td colspan="9" class="no-data">查询失败：${escHtml(res.msg || '未知错误')}</td></tr>`;
    countEl.textContent = '';
    return;
  }
  const data = res.data || [];
  lastInvQueryData = data;
  const total = typeof res.total === 'number' ? res.total : data.length;
  const truncated = !!res.truncated || total > data.length;
  if (!data.length) {
    countEl.textContent = '';
    tbody.innerHTML = '<tr><td colspan="9" class="no-data">暂无库存记录</td></tr>';
    return;
  }
  countEl.textContent = truncated
    ? `共 ${total} 条，当前显示前 ${data.length} 条（已截断，请缩小查询范围）`
    : `共 ${total} 条`;
  if (truncated) {
    showToast(`库存共 ${total} 条，当前仅显示前 ${data.length} 条，请缩小查询范围`, 'error', 4000);
  }
  tbody.innerHTML = data.map(item => `
    <tr>
      <td>${escHtml(item.batch_no)}</td>
      <td>${escHtml(item.equipment)}</td>
      <td>${escHtml(item.package_no)}</td>
      <td>${escHtml(item.list_no)}</td>
      <td>${escHtml(item.weight)}</td>
      <td>${escHtml(item.factory)}</td>
      <td>${escHtml(item.package_type || '-')}</td>
      <td>${escHtml(item.inbound_time || '')}</td>
      <td><button class="btn btn-primary btn-sm" data-action="edit-inv" data-id="${item.id}" data-batch="${escHtml(item.batch_no)}" data-equipment="${escHtml(item.equipment)}" data-pkg="${escHtml(item.package_no)}" data-weight="${item.weight}" data-factory="${escHtml(item.factory)}">修改</button></td>
    </tr>
  `).join('');
}

function exportInventory() {
  if (!lastInvQueryData.length) { showToast('暂无数据可导出，请先查询', 'error'); return; }
  const headers = ['物料批次', '设备', '包号', '清单包号', '质量（kg）', '仓库', '包装形式', '入库时间'];
  const rows = lastInvQueryData.map(r => [
    r.batch_no, r.equipment, r.package_no, r.list_no, r.weight,
    r.factory, r.package_type || '', r.inbound_time || ''
  ]);
  if (downloadXLSX(`库存查询_${_todayLocal()}.xlsx`, headers, rows)) showToast('导出成功', 'success');
}

// ===================== 库存统计 =====================

let lastInvStatsData = [];
let lastInvStatsQuery = { date_start: '', date_end: '', factory: '', equipment: '', list_no: '' };
let lastInvStatDetailData = [];

function _resetInvStatsView() {
  lastInvStatsData = [];
  document.getElementById('ist-result-card').style.display = 'none';
  document.getElementById('ist-count').textContent = '';
  document.getElementById('ist-tbody').innerHTML =
    '<tr><td colspan="5" class="no-data">请设置条件后点击「统计」按钮</td></tr>';
}

async function queryInventoryStats() {
  const query = _invFilterValues();
  lastInvStatsQuery = query;
  const params = new URLSearchParams(query);
  const res = await api('GET', '/api/inventory/stats?' + params);
  document.getElementById('inv-list-card').style.display = 'none';
  document.getElementById('ist-result-card').style.display = '';
  const tbody = document.getElementById('ist-tbody');
  const countEl = document.getElementById('ist-count');
  if (res.code !== 200) {
    lastInvStatsData = [];
    countEl.textContent = '';
    tbody.innerHTML = `<tr><td colspan="5" class="no-data">统计失败：${escHtml(res.msg || '未知错误')}</td></tr>`;
    return;
  }
  const data = res.data || [];
  lastInvStatsData = data;
  const truncated = !!res.truncated;
  countEl.textContent = truncated
    ? `共 ${res.group_count ?? data.length} 组，当前显示前 ${data.length} 组（已截断，请缩小统计范围）`
    : `共 ${res.group_count ?? data.length} 组`;
  if (truncated) {
    showToast(`统计结果超过 ${res.limit || 5000} 组，已截断，请缩小统计范围`, 'error', 4000);
  }
  if (!data.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="no-data">暂无库存统计数据</td></tr>';
    return;
  }
  tbody.innerHTML = data.map((r, i) => `
    <tr class="inv-stat-row" data-action="view-inv-stat-detail" data-index="${i}" title="点击查看对应明细">
      <td>${escHtml(r.factory)}</td>
      <td>${escHtml(r.batch_no)}</td>
      <td>${escHtml(r.equipment)}</td>
      <td>${escHtml(r.pkg_count)}</td>
      <td>${escHtml(r.total_weight)}</td>
    </tr>
  `).join('');
}

async function showInvStatDetail(index) {
  const row = lastInvStatsData[index];
  if (!row) return;
  const params = new URLSearchParams({
    date_start: lastInvStatsQuery.date_start || '',
    date_end: lastInvStatsQuery.date_end || '',
    factory: row.factory ?? '',
    batch_no: row.batch_no ?? '',
    equipment: row.equipment ?? '',
    list_no: lastInvStatsQuery.list_no || ''
  });
  const res = await api('GET', '/api/inventory/stats/details?' + params);
  if (res.code !== 200) {
    showToast(res.msg || '加载明细失败', 'error');
    return;
  }
  const data = res.data || [];
  lastInvStatDetailData = data;
  const total = typeof res.total === 'number' ? res.total : data.length;
  const truncated = !!res.truncated || total > data.length;
  document.getElementById('ist-detail-title').textContent =
    `仓库：${row.factory ?? ''}　物料批次：${row.batch_no ?? ''}　设备：${row.equipment ?? ''}`;
  document.getElementById('ist-detail-total').textContent = total;
  document.getElementById('ist-detail-weight').textContent = res.total_weight ?? row.total_weight ?? 0;
  document.getElementById('ist-detail-tip').textContent = truncated
    ? `（明细共 ${total} 条，仅显示前 ${data.length} 条，请缩小统计范围）`
    : '';
  const tbody = document.getElementById('ist-detail-tbody');
  if (!data.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="no-data">暂无明细数据</td></tr>';
  } else {
    tbody.innerHTML = data.map((item, i) => `
      <tr>
        <td>${i + 1}</td>
        <td>${escHtml(item.list_no)}</td>
        <td>${escHtml(item.weight)}</td>
        <td>${escHtml(item.factory)}</td>
        <td>${escHtml(item.package_type || '-')}</td>
        <td>${escHtml(item.inbound_time || '')}</td>
      </tr>
    `).join('');
  }
  document.getElementById('ist-detail-overlay').classList.add('show');
  if (truncated) {
    showToast(`明细共 ${total} 条，仅显示前 ${data.length} 条，请缩小统计范围`, 'error', 4000);
  }
}

function closeInvStatDetail() {
  document.getElementById('ist-detail-overlay').classList.remove('show');
}

function exportInvStatDetail() {
  if (!lastInvStatDetailData.length) { showToast('暂无数据可导出', 'error'); return; }
  const headers = ['序号', '清单包号', '质量（kg）', '仓库', '包装形式', '入库时间'];
  const rows = lastInvStatDetailData.map((r, i) => [
    i + 1, r.list_no, r.weight, r.factory, r.package_type || '', r.inbound_time || ''
  ]);
  if (downloadXLSX(`库存统计明细_${_todayLocal()}.xlsx`, headers, rows)) showToast('导出成功', 'success');
}

function clearInvStatsQuery() {
  document.getElementById('ist-start').value = '';
  document.getElementById('ist-end').value = '';
  const factorySel = document.getElementById('ist-factory');
  if (factorySel) factorySel.value = '';
  document.getElementById('ist-equipment').value = '';
  document.getElementById('ist-list-no').value = '';
  lastInvQueryData = [];
  document.getElementById('inv-list-card').style.display = 'none';
  document.getElementById('inv-tbody').innerHTML =
    '<tr><td colspan="9" class="no-data">请设置条件后点击「查询」按钮</td></tr>';
  document.getElementById('inv-count').textContent = '';
  lastInvStatsQuery = { date_start: '', date_end: '', factory: '', equipment: '', list_no: '' };
  _resetInvStatsView();
}

function exportInventoryStats() {
  if (!lastInvStatsData.length) { showToast('暂无数据可导出，请先统计', 'error'); return; }
  const headers = ['仓库', '物料批次', '设备', '数量（包）', '质量合计（kg）'];
  const rows = lastInvStatsData.map(r => [r.factory, r.batch_no, r.equipment, r.pkg_count, r.total_weight]);
  if (downloadXLSX(`库存统计_${_todayLocal()}.xlsx`, headers, rows)) showToast('导出成功', 'success');
}

// ===================== 库存导入 =====================

const INV_IMPORT_HEADERS = {
  list_no: ['清单包号', '清单号'],
  batch_no: ['物料批次', '物料批号', '批次', '批号'],
  equipment: ['设备'],
  package_no: ['包号'],
  weight: ['质量（kg）', '质量', '重量（kg）', '重量'],
  factory: ['仓库', '厂区'],
  package_type: ['包装形式']
};

function _normImportHeader(s) {
  return String(s == null ? '' : s).trim().replace(/\s+/g, '')
    .replace(/\(/g, '（').replace(/\)/g, '）').toUpperCase();
}

// 从清单包号「物料批次-设备-包号」识别三项；批次可包含短横线，从右侧拆分
function splitInventoryListNo(value) {
  const s = String(value == null ? '' : value).trim();
  const i = s.lastIndexOf('-');
  const j = i > 0 ? s.lastIndexOf('-', i - 1) : -1;
  if (i <= 0 || j <= 0 || i <= j + 1 || i >= s.length - 1) return null;
  const batch_no = s.slice(0, j).trim();
  const equipment = s.slice(j + 1, i).trim();
  const package_no = s.slice(i + 1).trim();
  if (!batch_no || !equipment || !package_no) return null;
  return { batch_no, equipment, package_no };
}

// 把二维表（首行表头）解析为后端 /api/inventory/import 需要的 items
function parseInventoryImportRows(rows) {
  if (!Array.isArray(rows) || !rows.length) return { error: '文件内容为空' };
  const lookup = {};
  Object.keys(INV_IMPORT_HEADERS).forEach(k => {
    INV_IMPORT_HEADERS[k].forEach(name => { lookup[_normImportHeader(name)] = k; });
  });
  let headerIdx = -1;
  let cols = null;
  for (let r = 0; r < Math.min(rows.length, 10); r++) {
    const row = rows[r] || [];
    const map = {};
    row.forEach((cell, ci) => {
      const key = lookup[_normImportHeader(cell)];
      if (key && map[key] === undefined) map[key] = ci;
    });
    if (Object.keys(map).length >= 2) { headerIdx = r; cols = map; break; }
  }
  if (headerIdx < 0) {
    return { error: '未找到表头行，请使用模板或确保首行包含：清单包号、质量（kg）、仓库' };
  }
  const hasListNo = cols.list_no !== undefined;
  const required = hasListNo
    ? [['list_no', '清单包号'], ['weight', '质量（kg）'], ['factory', '仓库']]
    : [
      ['batch_no', '物料批次'], ['equipment', '设备'], ['package_no', '包号'],
      ['weight', '质量（kg）'], ['factory', '仓库']
    ];
  const missing = required.filter(([k]) => cols[k] === undefined).map(([, name]) => name);
  if (missing.length) return { error: '缺少必填列：' + missing.join('、') };

  const items = [];
  for (let r = headerIdx + 1; r < rows.length; r++) {
    const row = rows[r] || [];
    if (row.every(c => String(c == null ? '' : c).trim() === '')) continue;
    const rec = { row: r + 1 };
    Object.keys(cols).forEach(k => {
      const v = row[cols[k]];
      rec[k] = v == null ? '' : String(v).trim();
    });
    if (hasListNo) {
      const parts = splitInventoryListNo(rec.list_no);
      rec.batch_no = parts ? parts.batch_no : '';
      rec.equipment = parts ? parts.equipment : '';
      rec.package_no = parts ? parts.package_no : '';
    }
    items.push(rec);
  }
  if (!items.length) return { error: '文件中没有可导入的数据行' };
  if (items.length > 2000) return { error: `单次最多导入 2000 条，当前 ${items.length} 条` };
  return { items };
}

async function readInventoryImportFile(file) {
  const name = (file.name || '').toLowerCase();
  const buf = await file.arrayBuffer();
  let wb;
  if (name.endsWith('.csv')) {
    let text = new TextDecoder('utf-8').decode(buf);
    if (text.includes('\ufffd')) {
      try { text = new TextDecoder('gbk').decode(buf); } catch (e) { /* 保持 UTF-8 结果 */ }
    }
    wb = XLSX.read(text, { type: 'string' });
  } else {
    wb = XLSX.read(buf, { type: 'array' });
  }
  const ws = wb.Sheets[wb.SheetNames[0]];
  if (!ws) return { error: '文件中没有工作表' };
  const rows = XLSX.utils.sheet_to_json(ws, { header: 1, defval: '', raw: false, blankrows: true });
  return parseInventoryImportRows(rows);
}

function openImportInventory() {
  document.getElementById('import-inv-file').value = '';
  const box = document.getElementById('import-inv-result');
  box.style.display = 'none';
  box.innerHTML = '';
  document.getElementById('import-inv-overlay').classList.add('show');
}

function closeImportInventory() {
  document.getElementById('import-inv-overlay').classList.remove('show');
}

function downloadInventoryTemplate() {
  const sampleFactory = (_factories[0] && _factories[0].name) || '仓库1';
  // 模板仅需清单包号、质量、仓库；导入时按「物料批次-设备-包号」自动补全三项
  const headers = ['清单包号', '质量（kg）', '仓库'];
  const rows = [['PB-A100-11-1', 25.5, sampleFactory]];
  if (downloadXLSX('库存导入模板.xlsx', headers, rows)) showToast('模板已下载', 'success');
}

async function doImportInventory() {
  const input = document.getElementById('import-inv-file');
  const resultBox = document.getElementById('import-inv-result');
  if (!input.files.length) { showToast('请选择要导入的 Excel / CSV 文件', 'error'); return; }
  const file = input.files[0];
  const btn = document.getElementById('import-inv-submit');
  btn.disabled = true;
  btn.textContent = '导入中…';
  const showErr = (msg, errors) => {
    resultBox.style.display = '';
    resultBox.style.background = '#fff1f0';
    resultBox.style.border = '1px solid #ffa39e';
    resultBox.style.color = '#333';
    let html = `<div style="font-weight:600;color:#cf1322;margin-bottom:6px;">${escHtml(msg)}</div>`;
    if (errors && errors.length) {
      html += '<div style="max-height:200px;overflow:auto;">' +
        errors.map(e => '• ' + escHtml(e)).join('<br>') + '</div>';
    }
    resultBox.innerHTML = html;
  };
  try {
    let parsed;
    try {
      parsed = await readInventoryImportFile(file);
    } catch (e) {
      showErr('文件解析失败：' + (e && e.message ? e.message : '格式不支持'));
      return;
    }
    if (parsed.error) { showErr(parsed.error); return; }
    const res = await api('POST', '/api/inventory/import', { filename: file.name, items: parsed.items });
    if (res.code === 200) {
      closeImportInventory();
      showToast(res.msg || '导入成功', 'success');
      await queryInventory();
    } else {
      showErr(res.msg || '导入失败', res.errors);
    }
  } finally {
    btn.disabled = false;
    btn.textContent = '开始导入';
  }
}

function openInvEdit(id, batch, equipment, packageNo, weight, factory) {
  document.getElementById('inv-edit-id').value = id;
  document.getElementById('inv-edit-batch').value = batch;
  document.getElementById('inv-edit-equipment').value = equipment;
  document.getElementById('inv-edit-package').value = packageNo;
  document.getElementById('inv-edit-weight').value = weight;
  // 加载仓库选项后设置当前值
  loadFactoriesCache().then(() => {
    renderFactorySelect('inv-edit-factory');
    document.getElementById('inv-edit-factory').value = factory;
  });
  document.getElementById('inv-edit-overlay').classList.add('show');
}

function closeInvEdit() {
  document.getElementById('inv-edit-overlay').classList.remove('show');
}

let _saveInvEditBusy = false;
async function saveInvEdit() {
  if (_saveInvEditBusy) return;
  const id = document.getElementById('inv-edit-id').value;
  const batch_no = document.getElementById('inv-edit-batch').value.trim();
  const equipment = document.getElementById('inv-edit-equipment').value.trim();
  const package_no = document.getElementById('inv-edit-package').value.trim();
  const weight = parseFloat(document.getElementById('inv-edit-weight').value);
  const factory = document.getElementById('inv-edit-factory').value;

  if (!batch_no || !equipment || !package_no) {
    showToast('批次、设备、包号不能为空', 'error'); return;
  }
  if (isNaN(weight) || !isFinite(weight) || weight <= 0) {
    showToast('质量须为大于 0 的数字', 'error'); return;
  }
  if (!factory) {
    showToast('请选择仓库', 'error'); return;
  }

  _saveInvEditBusy = true;
  try {
    const res = await api('PUT', `/api/inventory/${id}`, { batch_no, equipment, package_no, weight, factory });
    if (res.code === 200) {
      showToast('修改成功', 'success');
      closeInvEdit();
      queryInventory();
    } else {
      showToast(res.msg || '修改失败', 'error');
    }
  } finally {
    _saveInvEditBusy = false;
  }
}

// ===================== 账号管理 =====================

async function loadUsers() {
  const res = await api('GET', '/api/users');
  const tbody = document.getElementById('um-tbody');
  if (res.code !== 200) {
    tbody.innerHTML = `<tr><td colspan="5" class="no-data">${res.msg || '加载失败'}</td></tr>`;
    return;
  }
  if (!res.data.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="no-data">暂无账号</td></tr>';
    return;
  }
  tbody.innerHTML = res.data.map(u => `
    <tr>
      <td>${escHtml(u.id)}</td>
      <td>${escHtml(u.username)}</td>
      <td><span class="${u.role === 'admin' ? 'tag-admin' : 'tag-user'}">${u.role === 'admin' ? '管理员' : '普通用户'}</span></td>
      <td>${escHtml(u.created_at)}</td>
      <td>
        <button class="btn btn-warning btn-sm" data-action="edit-user" data-id="${escHtml(u.id)}" data-username="${escHtml(u.username)}" data-role="${escHtml(u.role)}">修改</button>
        ${u.username !== 'admin' ? `<button class="btn btn-danger btn-sm" style="margin-left:6px;" data-action="delete-user" data-id="${escHtml(u.id)}" data-username="${escHtml(u.username)}">删除</button>` : ''}
      </td>
    </tr>
  `).join('');
}

let _addUserBusy = false;
async function addUser() {
  if (_addUserBusy) return;
  const username = document.getElementById('um-username').value.trim();
  const password = document.getElementById('um-password').value.trim();
  const role = document.getElementById('um-role').value;
  if (!username || !password) { showToast('用户名和密码不能为空', 'error'); return; }
  if (password.length < 6) { showToast('密码长度至少 6 位', 'error'); return; }
  _addUserBusy = true;
  try {
    const res = await api('POST', '/api/users', { username, password, role });
    if (res.code === 200) {
      showToast('添加成功', 'success');
      document.getElementById('um-username').value = '';
      document.getElementById('um-password').value = '';
      loadUsers();
    } else {
      showToast(res.msg, 'error');
    }
  } finally {
    _addUserBusy = false;
  }
}

function openEditUser(id, username, role) {
  document.getElementById('edit-uid').value = id;
  document.getElementById('edit-uname').value = username;
  document.getElementById('edit-pwd').value = '';
  document.getElementById('edit-role').value = role;
  document.getElementById('edit-user-overlay').classList.add('show');
}

function closeEditUser() {
  document.getElementById('edit-user-overlay').classList.remove('show');
}

let _saveEditUserBusy = false;
async function saveEditUser() {
  if (_saveEditUserBusy) return;
  const uid = document.getElementById('edit-uid').value;
  const password = document.getElementById('edit-pwd').value.trim();
  const role = document.getElementById('edit-role').value;
  if (password && password.length < 6) { showToast('密码长度至少 6 位', 'error'); return; }
  _saveEditUserBusy = true;
  try {
    const res = await api('PUT', `/api/users/${uid}`, { password, role });
    if (res.code === 200) {
      showToast('修改成功', 'success');
      closeEditUser();
      loadUsers();
    } else {
      showToast(res.msg, 'error');
    }
  } finally {
    _saveEditUserBusy = false;
  }
}

async function deleteUser(id, username) {
  showGenericConfirm('删除账号', `确认删除账号「${username}」？此操作不可撤销。`, '确认删除', async function() {
    const res = await api('DELETE', `/api/users/${id}`);
    if (res.code === 200) {
      showToast('删除成功', 'success');
      loadUsers();
    } else {
      showToast(res.msg, 'error');
    }
  });
}

// ===================== 导入/导出账号 =====================
async function exportUsers() {
  try {
    showToast('正在导出...', 'success');
    const res = await api('GET', '/api/users');
    if (!res || res.code !== 200) { showToast((res && res.msg) || '导出失败', 'error'); return; }
    const headers = ['用户名', '角色', '创建时间'];
    const rows = res.data.map(u => [u.username, u.role === 'admin' ? '管理员' : '普通用户', u.created_at]);
    // 手动拼 CSV
    let csv = '\ufeff' + headers.join(',') + '\n';
    rows.forEach(r => { csv += r.map(v => '"' + v + '"').join(',') + '\n'; });
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'users_export.csv';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    showToast('导出成功', 'success');
  } catch (e) {
    showToast('导出失败：' + e.message, 'error');
  }
}

function openImportUsers() {
  document.getElementById('import-users-file').value = '';
  document.getElementById('import-users-overlay').classList.add('show');
}

function closeImportUsers() {
  document.getElementById('import-users-overlay').classList.remove('show');
}

async function doImportUsers() {
  const btn = document.getElementById('import-users-submit');
  if (btn && btn.disabled) return;
  const fileInput = document.getElementById('import-users-file');
  if (!fileInput.files.length) { showToast('请选择 CSV 文件', 'error'); return; }
  if (btn) { btn.disabled = true; btn.textContent = '导入中…'; }
  try {
    const formData = new FormData();
    formData.append('file', fileInput.files[0]);
    const data = await api('POST', '/api/users/import', formData, true);
    if (data.code === 200) {
      closeImportUsers();
      let msg = data.msg;
      if (data.errors && data.errors.length) {
        msg += '\n' + data.errors.join('\n');
      }
      showToast(msg, 'success');
      loadUsers();
    } else {
      showToast(data.msg || '导入失败', 'error');
    }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '开始导入'; }
  }
}

// ===================== 通用确认弹窗 =====================
let genericConfirmCallback = null;

function showGenericConfirm(title, msg, okText, callback) {
  document.getElementById('generic-confirm-title').textContent = title;
  document.getElementById('generic-confirm-msg').textContent = msg;
  const okBtn = document.getElementById('generic-confirm-ok');
  okBtn.textContent = okText || '确认';
  genericConfirmCallback = callback;
  okBtn.onclick = function() {
    const cb = genericConfirmCallback;
    closeGenericConfirm();
    if (cb) cb();
  };
  document.getElementById('generic-confirm-overlay').classList.add('show');
}

function closeGenericConfirm() {
  document.getElementById('generic-confirm-overlay').classList.remove('show');
  genericConfirmCallback = null;
}

// ===================== 数据库备份管理 =====================
let backupFilterDate = '';  // 当前查询筛选日期

function initBackupTab() {
  backupFilterDate = '';
  document.getElementById('backup-query-date').value = '';
  document.getElementById('backup-delete-btn').style.display = 'none';
  document.getElementById('backup-result-tip').style.display = 'none';
  document.getElementById('backup-list-title').textContent = '现有备份文件';
  loadBackupList();
}

function _formatSize(bytes) {
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
  return (bytes / 1024 / 1024).toFixed(2) + ' MB';
}

function _renderBackupList(list) {
  const wrap = document.getElementById('backup-list-wrap');
  if (!list || list.length === 0) {
    wrap.innerHTML = '<div style="text-align:center;color:#bbb;padding:24px 0;font-size:13px;">没有匹配的备份文件</div>';
    return;
  }
  let html = '<table style="width:100%;border-collapse:collapse;font-size:13px;">';
  html += '<thead><tr style="background:#f5f5f5;">' +
    '<th style="padding:8px 10px;text-align:left;font-weight:600;">文件名</th>' +
    '<th style="padding:8px 10px;text-align:center;font-weight:600;">备份时间</th>' +
    '<th style="padding:8px 10px;text-align:right;font-weight:600;">大小</th>' +
    '</tr></thead><tbody>';
  list.forEach((f, i) => {
    const bg = i % 2 === 0 ? '#fff' : '#fafafa';
    html += '<tr style="background:' + bg + ';">' +
      '<td style="padding:7px 10px;color:#555;">' + escHtml(f.filename) + '</td>' +
      '<td style="padding:7px 10px;text-align:center;color:#333;">' + escHtml(f.display) + '</td>' +
      '<td style="padding:7px 10px;text-align:right;color:#888;">' + _formatSize(f.size) + '</td>' +
      '</tr>';
  });
  html += '</tbody></table>';
  wrap.innerHTML = html;
}

async function loadBackupList() {
  const wrap = document.getElementById('backup-list-wrap');
  wrap.innerHTML = '<div style="text-align:center;color:#bbb;padding:24px 0;font-size:13px;">加载中…</div>';
  const data = await api('GET', '/api/backup/list');
  if (data.code !== 200) { wrap.innerHTML = '<div style="color:#ff4d4f;padding:12px;">获取列表失败</div>'; return; }
  const keepDays = data.keep_days || 7;
  const keepTip = document.getElementById('backup-keep-tip');
  if (keepTip) {
    keepTip.textContent = `备份文件最多保留 ${keepDays} 天，超过 ${keepDays} 天的旧备份将自动清理（启动、创建备份或查看列表时触发）。`
      + (data.cleaned ? `本次已自动清理 ${data.cleaned} 个过期备份。` : '');
  }
  if (data.cleaned) showToast(`已自动清理 ${data.cleaned} 个超过 ${keepDays} 天的旧备份`, 'success', 4000);
  _renderBackupList(data.data);
}

async function queryBackupList() {
  const date = document.getElementById('backup-query-date').value;
  if (!date) { showToast('请先选择日期', 'error'); return; }
  backupFilterDate = date;

  const wrap = document.getElementById('backup-list-wrap');
  const tip = document.getElementById('backup-result-tip');
  wrap.innerHTML = '<div style="text-align:center;color:#bbb;padding:24px 0;font-size:13px;">查询中…</div>';
  tip.style.display = 'none';
  document.getElementById('backup-delete-btn').style.display = 'none';

  const data = await api('GET', '/api/backup/list');
  if (data.code !== 200) { wrap.innerHTML = '<div style="color:#ff4d4f;padding:12px;">查询失败</div>'; return; }

  const cutoff = date.replaceAll('-', '');
  const filtered = (data.data || []).filter(f => f.date <= cutoff);

  document.getElementById('backup-list-title').textContent = date + ' 之前的备份';

  if (filtered.length === 0) {
    tip.style.display = 'block';
    tip.style.background = '#f6ffed';
    tip.style.border = '1px solid #b7eb8f';
    tip.innerHTML = '✅ ' + date + ' 之前没有备份文件';
    document.getElementById('backup-delete-btn').style.display = 'none';
  } else {
    tip.style.display = 'block';
    tip.style.background = '#fff7e6';
    tip.style.border = '1px solid #ffd591';
    tip.innerHTML = '查询到 <strong>' + filtered.length + '</strong> 个备份文件';
    document.getElementById('backup-delete-btn').style.display = '';
  }
  _renderBackupList(filtered);
}

async function doCreateBackup() {
  const btn = document.getElementById('backup-create-btn');
  btn.disabled = true;
  btn.textContent = '备份中…';
  try {
    const data = await api('POST', '/api/backup/create');
    if (data.code === 200) {
      showToast(data.cleaned ? `${data.msg}，并自动清理 ${data.cleaned} 个过期备份` : data.msg, 'success');
      // 如果当前有查询筛选，刷新查询结果；否则刷新全部列表
      if (backupFilterDate) {
        queryBackupList();
      } else {
        loadBackupList();
      }
    } else {
      showToast(data.msg || '备份失败', 'error');
    }
  } finally {
    btn.disabled = false;
    btn.textContent = '立即备份';
  }
}

async function doDeleteBackups() {
  if (!backupFilterDate) { showToast('请先查询备份', 'error'); return; }
  showGenericConfirm('确认删除', '确认删除查询结果中的所有备份文件？\n此操作不可撤销！', '确认删除', async function() {
    const data = await api('POST', '/api/backup/delete', { before_date: backupFilterDate });
    if (data.code === 200) {
      showToast(data.msg, 'success');
      queryBackupList();
    } else {
      showToast(data.msg || '删除失败', 'error');
    }
  });
}

// ===================== 审计日志（管理员） =====================

let _auditPage = 1;
const _AUDIT_PAGE_SIZE = 50;
let _auditTotal = 0;
const AUDIT_DETAIL_PREVIEW_LEN = 20;

function _auditDetailIsLong(text) {
  return Array.from(String(text || '')).length > AUDIT_DETAIL_PREVIEW_LEN;
}

function _auditDetailPreview(text) {
  return Array.from(String(text || ''))
    .slice(0, AUDIT_DETAIL_PREVIEW_LEN)
    .join('')
    .replace(/\s+/g, ' ');
}

function toggleAuditDetail(btn) {
  const cell = btn.closest('.audit-detail');
  if (!cell) return;
  const span = cell.querySelector('.audit-detail-text');
  if (!span) return;
  const expanded = btn.getAttribute('aria-expanded') === 'true';
  if (expanded) {
    span.textContent = _auditDetailPreview(span.dataset.full || '') + '…';
    btn.textContent = '展开';
    btn.setAttribute('aria-expanded', 'false');
    cell.classList.remove('is-expanded');
  } else {
    span.textContent = span.dataset.full || '';
    btn.textContent = '收起';
    btn.setAttribute('aria-expanded', 'true');
    cell.classList.add('is-expanded');
  }
}

async function loadAuditLogs(page = 1) {
  _auditPage = Math.max(1, parseInt(page, 10) || 1);
  const params = new URLSearchParams({
    page: _auditPage,
    page_size: _AUDIT_PAGE_SIZE,
    module: document.getElementById('audit-module').value,
    username: document.getElementById('audit-username').value.trim(),
    date_start: document.getElementById('audit-start').value,
    date_end: document.getElementById('audit-end').value,
    keyword: document.getElementById('audit-keyword').value.trim(),
  });
  const tbody = document.getElementById('audit-tbody');
  const countEl = document.getElementById('audit-count');
  const pager = document.getElementById('audit-pager');
  tbody.innerHTML = '<tr><td colspan="6" class="no-data">加载中…</td></tr>';
  const res = await api('GET', `/api/audit/logs?${params}`);
  if (res.code !== 200) {
    countEl.textContent = '';
    pager.style.display = 'none';
    tbody.innerHTML = `<tr><td colspan="6" class="no-data">${escHtml(res.msg || '加载失败')}</td></tr>`;
    return;
  }
  const data = res.data || [];
  _auditTotal = res.total || 0;
  countEl.textContent = `共 ${_auditTotal} 条`;
  if (!data.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="no-data">暂无日志记录</td></tr>';
  } else {
    tbody.innerHTML = data.map(r => {
      const who = r.username
        ? `${escHtml(r.username)}${r.role ? `<span class="audit-role">${r.role === 'admin' ? '管理员' : '普通用户'}</span>` : ''}`
        : '<span style="color:#bbb;">—</span>';
      const mod = (r.module || 'other').replace(/[^a-z_]/g, '');
      const detailText = r.detail || '—';
      const detailLong = _auditDetailIsLong(detailText);
      const detailShown = detailLong ? _auditDetailPreview(detailText) + '…' : detailText;
      const detailHtml = detailLong
        ? `<span class="audit-detail-text" data-full="${escHtml(detailText)}">${escHtml(detailShown)}</span> <button type="button" class="audit-detail-toggle" data-action="toggle-audit-detail" aria-expanded="false">展开</button>`
        : `<span class="audit-detail-text">${escHtml(detailShown)}</span>`;
      return `<tr>
        <td class="audit-time">${escHtml(r.ts)}</td>
        <td class="audit-user">${who}</td>
        <td><span class="audit-badge audit-badge-${mod}">${escHtml(r.action_label || r.action)}</span></td>
        <td class="audit-target">${escHtml(r.target) || '<span style="color:#bbb;">—</span>'}</td>
        <td class="audit-detail">${detailHtml}</td>
        <td class="audit-ip">${escHtml(r.ip || '—')}</td>
      </tr>`;
    }).join('');
  }
  const totalPages = Math.max(1, Math.ceil(_auditTotal / _AUDIT_PAGE_SIZE));
  if (_auditTotal > _AUDIT_PAGE_SIZE) {
    pager.style.display = 'flex';
    document.getElementById('audit-page-info').textContent = `第 ${_auditPage} / ${totalPages} 页`;
    document.getElementById('audit-prev').disabled = _auditPage <= 1;
    document.getElementById('audit-next').disabled = _auditPage >= totalPages;
  } else {
    pager.style.display = 'none';
  }
}

function auditPage(delta) {
  const totalPages = Math.max(1, Math.ceil(_auditTotal / _AUDIT_PAGE_SIZE));
  const target = Math.min(Math.max(1, _auditPage + delta), totalPages);
  if (target !== _auditPage) loadAuditLogs(target);
}

function resetAuditQuery() {
  ['audit-module', 'audit-username', 'audit-start', 'audit-end', 'audit-keyword'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = '';
  });
  loadAuditLogs(1);
}

// ===================== XSS防护 =====================
function escHtml(str) {
  if (str === null || str === undefined) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

// ===================== 日期 / Excel 导出工具 =====================
// 本地日期（YYYY-MM-DD），避免 toISOString() 的 UTC 时区偏移导致文件名日期错误
function _todayLocal() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function downloadXLSX(filename, headers, rows) {
  if (typeof XLSX === 'undefined' || !XLSX || !XLSX.utils) {
    showToast('Excel 组件加载失败，请刷新页面后重试', 'error', 4000);
    return false;
  }
  try {
    const data = [headers, ...rows];
    const ws = XLSX.utils.aoa_to_sheet(data);
    // 设置列宽
    ws['!cols'] = headers.map(() => ({ wch: 18 }));
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, 'Sheet1');
    XLSX.writeFile(wb, filename);
    return true;
  } catch (e) {
    showToast('导出失败：' + (e && e.message ? e.message : '未知错误'), 'error');
    return false;
  }
}

// ===================== 初始化 =====================
window.onload = function () {
  checkSession();
  // 所有文本输入自动转大写（排除用户名框）。
  // 必须用捕获阶段：内联 oninput 在 target 阶段执行，若冒泡阶段才改 DOM，
  // ibItems/obItems 数组里存的会是转大写前的值，导致提交与显示不一致。
  document.addEventListener('input', function(e) {
    const t = e.target;
    if (t.tagName === 'INPUT' && t.type === 'text' && !t.classList.contains('no-uppercase')) {
      const pos = t.selectionStart;
      const val = t.value.toUpperCase();
      if (val !== t.value) {
        t.value = val;
        try { t.setSelectionRange(pos, pos); } catch (_) {}
      }
    }
  }, true);  // capture = true
  setupDelegatedClicks();
};

/**
 * 事件委托：所有带 data-action 的点击统一在此分发，避免在 onclick="...('${值}')"
 * 里拼接用户数据（HTML 属性会解码 &quot;/&#39;，是 XSS 入口）。
 * 各函数从 dataset 读取参数，值来自 data-* 属性而非 JS 字符串字面量。
 */
function setupDelegatedClicks() {
  document.addEventListener('click', function(e) {
    const el = e.target.closest('[data-action]');
    if (!el) return;
    const d = el.dataset;
    switch (d.action) {
      case 'show-ob-detail':   showObDetail(d.orderNo); break;
      case 'edit-factory':     openEditFactory(Number(d.id), d.name, Number(d.order)); break;
      case 'delete-factory':   deleteFactory(Number(d.id), d.name); break;
      case 'edit-inv':         openInvEdit(Number(d.id), d.batch, d.equipment, d.pkg, Number(d.weight), d.factory); break;
      case 'view-inv-stat-detail': showInvStatDetail(Number(d.index)); break;
      case 'view-iq-summary-detail': showIbSummaryDetail(Number(d.index)); break;
      case 'view-oq-summary-detail': showOqSummaryDetail(Number(d.index)); break;
      case 'edit-user':        openEditUser(Number(d.id), d.username, d.role); break;
      case 'delete-user':      deleteUser(Number(d.id), d.username); break;
      case 'toggle-audit-detail': toggleAuditDetail(el); break;
    }
  });
}
