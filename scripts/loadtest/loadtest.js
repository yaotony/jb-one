// 平台壓力測試（k6，#50）。用法與參數見 docs/OPERATIONS.md「效能測試」；一般用 `make loadtest` 啟動。
//
// 情境（每個 VU 屬於一個情境；LOADTEST_VUS 是「同時使用者」總數，依下列比例分配，
// 另外 AI 任務情境固定用 LOADTEST_AI_TASKS 個 VU，不計入同時使用者數）：
//   login         10%  登入（含密碼雜湊）
//   dashboard     25%  Dashboard 頁：Web HTML ＋ /auth/me ＋ /dashboard/summary（並行）
//   users         15%  使用者管理列表頁：Web HTML ＋ /users
//   conversation  25%  建立對話並送訊息
//   sse           15%  取得 ticket 後保持專案 SSE 連線 LOADTEST_SSE_HOLD_SECONDS 秒
//   web           10%  Web 各頁 HTML（login、dashboard、projects）
//   ai_tasks      固定  LOADTEST_AI_TASKS 個 AI 任務同時送出（假 Provider），用 SSE 等到任務結束
//
// 帳號：setup 用管理員帳號建立 LOADTEST_VUS 個 project_owner 帳號（員工編號 LT<runId>-n），
// 預先登入取得 token；teardown 把它們停用。

import http from 'k6/http';
import exec from 'k6/execution';
import { check, sleep } from 'k6';
import { Counter, Rate, Trend } from 'k6/metrics';

const env = (name, fallback) => (__ENV[name] !== undefined && __ENV[name] !== '' ? __ENV[name] : fallback);

const BASE = env('LOADTEST_BASE_URL', 'http://127.0.0.1:8000').replace(/\/$/, '');
const WEB = env('LOADTEST_WEB_URL', '').replace(/\/$/, ''); // 空字串＝不測 Web 頁面 HTML
const ADMIN_ID = env('LOADTEST_ADMIN_IDENTIFIER', '');
const ADMIN_PASSWORD = env('LOADTEST_ADMIN_PASSWORD', '');
const VUS = parseInt(env('LOADTEST_VUS', '20'), 10);
const DURATION = env('LOADTEST_DURATION', '2m');
const RAMP = env('LOADTEST_RAMP_UP', '10s');
const AI_TASKS = parseInt(env('LOADTEST_AI_TASKS', '10'), 10);
const AI_ROUNDS = parseInt(env('LOADTEST_AI_ROUNDS', '2'), 10);
const AI_TIMEOUT_SECONDS = parseInt(env('LOADTEST_AI_TIMEOUT_SECONDS', '120'), 10);
const SSE_HOLD_SECONDS = parseInt(env('LOADTEST_SSE_HOLD_SECONDS', '30'), 10);
const THINK_MIN = parseFloat(env('LOADTEST_THINK_MIN_SECONDS', '1'));
const THINK_MAX = parseFloat(env('LOADTEST_THINK_MAX_SECONDS', '3'));
const RUN_ID = env('LOADTEST_RUN_ID', String(Date.now()));
const WARMUP = env('LOADTEST_WARMUP', 'true') !== 'false';
const USER_PASSWORD = env('LOADTEST_USER_PASSWORD', 'LoadTest-Passw0rd!');
const API_P95_MS = parseInt(env('LOADTEST_API_P95_MS', '500'), 10);
const PAGE_P95_MS = parseInt(env('LOADTEST_PAGE_P95_MS', '3000'), 10);

if (!ADMIN_ID || !ADMIN_PASSWORD) {
  throw new Error('需要 LOADTEST_ADMIN_IDENTIFIER 與 LOADTEST_ADMIN_PASSWORD（建立測試帳號用）');
}

// ---- 指標：API 操作用 op 標籤；頁面用 page 標籤 ----
const API_OPS = [
  'login', 'dashboard_summary', 'auth_me', 'users_list',
  'conversation_create', 'message_send', 'ai_generate', 'sse_ticket', 'task_get',
];
const PAGES = ['dashboard', 'users', 'web_login', 'web_dashboard', 'web_projects'];

const pageLoad = new Trend('page_load', true);
const aiTaskComplete = new Trend('ai_task_complete', true);
const aiTaskOk = new Rate('ai_task_ok');
const sseHoldOk = new Rate('sse_hold_ok');
const sseHoldSeconds = new Trend('sse_hold_seconds');
const sseHeartbeats = new Counter('sse_heartbeats_seen');

export const options = {
  setupTimeout: '15m',
  teardownTimeout: '5m',
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(50)', 'p(90)', 'p(95)', 'p(99)'],
  scenarios: buildScenarios(),
  thresholds: buildThresholds(),
};

function share(percent) {
  return Math.max(1, Math.round((VUS * percent) / 100));
}

function userScenario(name, percent, exec_) {
  return {
    executor: 'ramping-vus',
    exec: exec_,
    startVUs: 0,
    stages: [
      { duration: RAMP, target: share(percent) },
      { duration: DURATION, target: share(percent) },
    ],
    gracefulRampDown: '5s',
    gracefulStop: `${SSE_HOLD_SECONDS + 10}s`,
    tags: { scenario_name: name },
  };
}

function buildScenarios() {
  const scenarios = {
    login: userScenario('login', 10, 'loginScenario'),
    dashboard: userScenario('dashboard', 25, 'dashboardScenario'),
    users: userScenario('users', 15, 'usersScenario'),
    conversation: userScenario('conversation', 25, 'conversationScenario'),
    sse: userScenario('sse', 15, 'sseScenario'),
    ai_tasks: {
      executor: 'per-vu-iterations',
      exec: 'aiTasksScenario',
      vus: AI_TASKS,
      iterations: AI_ROUNDS,
      startTime: RAMP, // 等其他使用者就位後才送，讓 AI 任務與一般流量重疊
      maxDuration: `${AI_TIMEOUT_SECONDS * AI_ROUNDS + 60}s`,
    },
  };
  if (WEB) scenarios.web = userScenario('web', 10, 'webScenario');
  return scenarios;
}

function buildThresholds() {
  // 閾值一方面讓子指標進摘要，一方面讓 k6 結束碼反映是否達標；詳細判定由 report.py 做。
  const t = {
    'ai_task_complete': [`p(95)<${AI_TIMEOUT_SECONDS * 1000}`],
    'ai_task_ok': ['rate>=0'],
    'sse_hold_ok': ['rate>=0'],
    'sse_hold_seconds': ['p(95)>=0'],
    'sse_heartbeats_seen': ['count>=0'],
  };
  for (const op of API_OPS) {
    t[`http_req_duration{op:${op}}`] = [`p(95)<${API_P95_MS}`];
    t[`http_req_failed{op:${op}}`] = ['rate<0.01'];
    t[`http_reqs{op:${op}}`] = ['count>=0'];
  }
  for (const page of PAGES) {
    t[`page_load{page:${page}}`] = [`p(95)<${PAGE_P95_MS}`];
  }
  return t;
}

// 狀態碼 200～399 視為成功；SSE 保持連線的請求另外用 responseCallback 處理
http.setResponseCallback(http.expectedStatuses({ min: 200, max: 399 }));

// ---- 輔助 ----
function jsonHeaders(token) {
  const headers = { 'Content-Type': 'application/json' };
  if (token) headers.Authorization = `Bearer ${token}`;
  return headers;
}

// 失敗的請求最多印 LOADTEST_MAX_FAILURE_LOGS 筆（狀態碼、k6 錯誤），方便對照伺服器日誌
let failureLogs = 0;
const MAX_FAILURE_LOGS = parseInt(env('LOADTEST_MAX_FAILURE_LOGS', '20'), 10);
function noteFailure(op, res) {
  if (res.status >= 200 && res.status < 400) return;
  if (failureLogs >= MAX_FAILURE_LOGS) return;
  failureLogs += 1;
  console.warn(`請求失敗 op=${op} status=${res.status} error=${res.error || '-'} code=${res.error_code}`);
}

function api(method, path, op, token, body, extra) {
  const params = Object.assign({ headers: jsonHeaders(token), tags: { op } }, extra || {});
  const payload = body === undefined ? null : JSON.stringify(body);
  const res = http.request(method, `${BASE}${path}`, payload, params);
  noteFailure(op, res);
  return res;
}

function dataOf(res) {
  try {
    return res.json('data');
  } catch (e) {
    return null;
  }
}

function think() {
  sleep(THINK_MIN + Math.random() * Math.max(THINK_MAX - THINK_MIN, 0));
}

function login(identifier, password, op) {
  const res = api('POST', '/api/v1/auth/login', op, null, { identifier, password });
  const ok = check(res, { 'login 200': (r) => r.status === 200 });
  return ok ? dataOf(res).access_token : null;
}

function me(data) {
  const index = (exec.vu.idInTest - 1) % data.users.length;
  return { index, user: data.users[index], token: data.tokens[index] };
}

// 每個測試帳號在 setup 先建好自己的專案（避免所有 VU 在測試開始的同一秒一起建專案，
// 那是人為的瞬間尖峰，不是使用者行為）
function ensureProject(data) {
  return data.projects[(exec.vu.idInTest - 1) % data.projects.length];
}

// ---- setup／teardown ----
export function setup() {
  const adminToken = login(ADMIN_ID, ADMIN_PASSWORD, 'admin_login');
  if (!adminToken) throw new Error('管理員登入失敗，請確認 LOADTEST_ADMIN_IDENTIFIER／PASSWORD');

  const depts = dataOf(api('GET', '/api/v1/departments', 'setup', adminToken));
  if (!depts || depts.length === 0) throw new Error('找不到任何部門，請先執行 make seed');
  const departmentId = depts[0].id;

  const total = VUS + AI_TASKS + 5;
  const users = [];
  for (let i = 0; i < total; i += 10) {
    const batch = [];
    for (let n = i; n < Math.min(i + 10, total); n++) {
      const employeeNo = `LT${RUN_ID}-${n}`;
      users.push({ employeeNo, email: `${employeeNo.toLowerCase()}@loadtest.invalid` });
      batch.push([
        'POST', `${BASE}/api/v1/users`,
        JSON.stringify({
          employee_no: employeeNo,
          username: employeeNo,
          email: `${employeeNo.toLowerCase()}@loadtest.invalid`,
          department_id: departmentId,
          role_codes: ['project_owner'],
          password: USER_PASSWORD,
        }),
        { headers: jsonHeaders(adminToken), tags: { op: 'setup' } },
      ]);
    }
    const responses = http.batch(batch);
    responses.forEach((r) => {
      if (r.status !== 201) throw new Error(`建立測試帳號失敗：${r.status} ${r.body}`);
      users[users.findIndex((u) => !u.id)].id = r.json('data').id;
    });
  }

  const tokens = [];
  for (let i = 0; i < users.length; i += 10) {
    const batch = users.slice(i, i + 10).map((u) => [
      'POST', `${BASE}/api/v1/auth/login`,
      JSON.stringify({ identifier: u.employeeNo, password: USER_PASSWORD }),
      { headers: jsonHeaders(null), tags: { op: 'setup' } },
    ]);
    http.batch(batch).forEach((r) => {
      if (r.status !== 200) throw new Error(`測試帳號登入失敗：${r.status} ${r.body}`);
      tokens.push(r.json('data').access_token);
    });
  }
  const projects = [];
  for (let i = 0; i < tokens.length; i += 10) {
    const batch = tokens.slice(i, i + 10).map((token, n) => [
      'POST', `${BASE}/api/v1/projects`, JSON.stringify({ name: `壓測專案 ${RUN_ID}-${i + n}` }),
      { headers: jsonHeaders(token), tags: { op: 'setup' } },
    ]);
    http.batch(batch).forEach((r) => {
      if (r.status !== 201) throw new Error(`建立測試專案失敗：${r.status} ${r.body}`);
      projects.push(r.json('data').id);
    });
  }
  if (WARMUP) warmUp(tokens);
  return { users, tokens, projects, adminToken };
}

// 暖機（不計入量測）：api 第一次建立 AI 任務時要載入 Celery、建立 broker 連線，worker 第一次跑 Agent
// 也要初始化；沒有暖機時，第一批同時送出的 AI 任務會被冷啟動拉高（實測 1.2～1.6 秒對暖機後 0.1～0.6 秒）。
function warmUp(tokens) {
  const token = tokens[0];
  const pending = [];
  for (let i = 0; i < 4; i++) {
    const project = dataOf(api('POST', '/api/v1/projects', 'warmup', token, { name: `壓測暖機 ${RUN_ID}-${i}` }));
    const conv = project && dataOf(api('POST', `/api/v1/projects/${project.id}/conversations`, 'warmup', token, { title: '暖機' }));
    if (!conv) continue;
    pending.push(['POST', `${BASE}/api/v1/ai/generate`,
      JSON.stringify({ project_id: project.id, conversation_id: conv.id, request: '暖機：設備借用管理系統需求分析。' }),
      { headers: jsonHeaders(token), tags: { op: 'warmup' } }]);
  }
  const taskIds = http.batch(pending).filter((r) => r.status === 202).map((r) => r.json('data').task_id);
  const deadline = Date.now() + 90000;
  let open = taskIds.slice();
  while (open.length > 0 && Date.now() < deadline) {
    sleep(1);
    open = open.filter((id) => {
      const status = (dataOf(api('GET', `/api/v1/ai/tasks/${id}`, 'warmup', token)) || {}).status;
      return status !== 'succeeded' && status !== 'failed' && status !== 'cancelled';
    });
  }
  console.log(`暖機完成：${taskIds.length} 個 AI 任務，${open.length} 個未結束`);
}

export function teardown(data) {
  // 停用測試帳號（平台沒有刪除使用者的功能）；拋棄式環境會整個移除，所以失敗只警告
  for (let i = 0; i < data.users.length; i += 10) {
    const batch = data.users.slice(i, i + 10).map((u) => [
      'PATCH', `${BASE}/api/v1/users/${u.id}`, JSON.stringify({ status: 'disabled' }),
      { headers: jsonHeaders(data.adminToken), tags: { op: 'teardown' } },
    ]);
    http.batch(batch);
  }
}

// ---- 情境 ----
export function loginScenario(data) {
  const who = data.users[(exec.vu.idInTest - 1) % data.users.length];
  login(who.employeeNo, USER_PASSWORD, 'login');
  think();
}

function timedPage(page, requests) {
  const responses = http.batch(requests);
  // 瀏覽器並行載入：頁面時間取最慢的那一個請求
  const slowest = Math.max(...responses.map((r) => r.timings.duration));
  pageLoad.add(slowest, { page });
  return responses;
}

export function dashboardScenario(data) {
  const { token } = me(data);
  const headers = { headers: jsonHeaders(token) };
  const requests = [
    ['GET', `${BASE}/api/v1/auth/me`, null, Object.assign({ tags: { op: 'auth_me' } }, headers)],
    ['GET', `${BASE}/api/v1/dashboard/summary`, null, Object.assign({ tags: { op: 'dashboard_summary' } }, headers)],
  ];
  if (WEB) requests.unshift(['GET', `${WEB}/dashboard`, null, { tags: { op: 'web_html' } }]);
  const responses = timedPage('dashboard', requests);
  check(responses, { 'dashboard 全部 2xx/3xx': (rs) => rs.every((r) => r.status >= 200 && r.status < 400) });
  think();
}

export function usersScenario(data) {
  const { token } = me(data);
  const headers = { headers: jsonHeaders(token) };
  const requests = [
    ['GET', `${BASE}/api/v1/users?page=1&page_size=20&sort=-created_at`, null,
      Object.assign({ tags: { op: 'users_list' } }, headers)],
  ];
  if (WEB) requests.unshift(['GET', `${WEB}/settings/users`, null, { tags: { op: 'web_html' } }]);
  const responses = timedPage('users', requests);
  check(responses, { 'users 全部 2xx/3xx': (rs) => rs.every((r) => r.status >= 200 && r.status < 400) });
  think();
}

export function conversationScenario(data) {
  const { token } = me(data);
  const projectId = ensureProject(data);
  const conv = api('POST', `/api/v1/projects/${projectId}/conversations`, 'conversation_create', token, {
    title: `壓測對話 ${exec.scenario.iterationInTest}`,
  });
  check(conv, { 'conversation 201': (r) => r.status === 201 });
  const convId = (dataOf(conv) || {}).id;
  if (convId) {
    think();
    const msg = api('POST', `/api/v1/conversations/${convId}/messages`, 'message_send', token, {
      content: '我想要一個設備借用管理系統，員工可以申請借用、主管核准、資訊人員登記歸還。',
    });
    check(msg, { 'message 201': (r) => r.status === 201 });
  }
  think();
}

export function sseScenario(data) {
  const { token } = me(data);
  const projectId = ensureProject(data);
  const ticketRes = api('POST', '/api/v1/ai/events/ticket', 'sse_ticket', token, { project_id: projectId });
  const ticket = (dataOf(ticketRes) || {}).ticket;
  if (!ticket) {
    sseHoldOk.add(false);
    sleep(1);
    return;
  }
  // k6 的 http 在回應結束前不會回傳，所以用 timeout 當作「保持了這麼久」：
  // 到時間仍連著（status 0、逾時）＝成功；伺服器提早結束或回錯誤＝失敗。
  const started = Date.now();
  const res = http.get(`${BASE}/api/v1/projects/${projectId}/events?ticket=${ticket}`, {
    timeout: `${SSE_HOLD_SECONDS}s`,
    headers: { Accept: 'text/event-stream' },
    tags: { op: 'sse_hold' },
    responseCallback: http.expectedStatuses(0),
  });
  const heldFor = (Date.now() - started) / 1000;
  const held = res.status === 0 && heldFor >= SSE_HOLD_SECONDS - 1;
  sseHoldOk.add(held);
  sseHoldSeconds.add(heldFor);
  if (res.body && String(res.body).includes('heartbeat')) sseHeartbeats.add(1);
  sleep(1);
}

export function webScenario() {
  const page = ['login', 'dashboard', 'projects'][Math.floor(Math.random() * 3)];
  const res = http.get(`${WEB}/${page}`, { tags: { op: 'web_html' } });
  pageLoad.add(res.timings.duration, { page: `web_${page}` });
  check(res, { 'web 2xx': (r) => r.status >= 200 && r.status < 400 });
  think();
}

export function aiTasksScenario(data) {
  const { token } = me(data);
  const projectId = ensureProject(data);
  const conv = api('POST', `/api/v1/projects/${projectId}/conversations`, 'conversation_create', token, {
    title: `壓測 AI 任務 ${exec.scenario.iterationInTest}`,
  });
  const convId = (dataOf(conv) || {}).id;
  if (!convId) {
    aiTaskOk.add(false);
    return;
  }
  const started = Date.now();
  const gen = api('POST', '/api/v1/ai/generate', 'ai_generate', token, {
    project_id: projectId,
    conversation_id: convId,
    request: '請幫我分析設備借用管理系統的需求：員工申請、主管核准、資訊人員登記歸還。',
  });
  const taskId = (dataOf(gen) || {}).task_id;
  if (gen.status !== 202 || !taskId) {
    aiTaskOk.add(false);
    return;
  }
  const ticketRes = api('POST', '/api/v1/ai/events/ticket', 'sse_ticket', token, { project_id: projectId });
  const ticket = (dataOf(ticketRes) || {}).ticket;
  let finished = false;
  if (ticket) {
    // 任務串流在任務結束後由伺服器關閉，所以這個請求回來就代表任務結束
    const stream = http.get(`${BASE}/api/v1/ai/tasks/${taskId}/events?ticket=${ticket}`, {
      timeout: `${AI_TIMEOUT_SECONDS}s`,
      headers: { Accept: 'text/event-stream' },
      tags: { op: 'task_events' },
      responseCallback: http.expectedStatuses({ min: 200, max: 399 }, 0),
    });
    finished = stream.status === 200;
  }
  const task = api('GET', `/api/v1/ai/tasks/${taskId}`, 'task_get', token);
  const status = (dataOf(task) || {}).status;
  const ok = finished && status === 'succeeded';
  aiTaskOk.add(ok);
  if (ok) aiTaskComplete.add(Date.now() - started);
  check(task, { 'AI 任務 succeeded': () => status === 'succeeded' });
}

// ---- 輸出：原始摘要 JSON，由 report.py 轉成 Markdown ----
export function handleSummary(data) {
  const out = env('LOADTEST_SUMMARY_FILE', '/results/summary.json');
  const meta = {
    vus: VUS, duration: DURATION, rampUp: RAMP, aiTasks: AI_TASKS, aiRounds: AI_ROUNDS,
    sseHoldSeconds: SSE_HOLD_SECONDS, baseUrl: BASE, webUrl: WEB, runId: RUN_ID,
    apiP95Ms: API_P95_MS, pageP95Ms: PAGE_P95_MS,
  };
  const files = {};
  files[out] = JSON.stringify({ meta, metrics: data.metrics, state: data.state }, null, 2);
  files.stdout = `\n壓測完成：摘要寫入 ${out}\n`;
  return files;
}
