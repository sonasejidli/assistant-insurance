// A basic load test for k6: searches that repeat (answered from the cache), searches that are new, and the requests
// of a signed-in page. It asks no language model, so it costs nothing and measures the application itself.
//
//   docker run --rm -i --network ia-smoke_default -e BASE_URL=http://gateway:8000 grafana/k6:2.4.0 run - < scripts/load_test.js
//
// RATE: repeated searches per second (default 20). DURATION: default 60s. docs/operations.md holds the baseline.
// Run it against a test installation only: it registers an account and its searches fill the cache.
import http from 'k6/http';
import { check } from 'k6';

const BASE = __ENV.BASE_URL || 'http://127.0.0.1:8000';
const RATE = Number(__ENV.RATE || 20);
const DURATION = __ENV.DURATION || '60s';
const JSON_HEADERS = { 'Content-Type': 'application/json' };
const QUESTIONS = [
  'Sığorta hadisəsi baş verdikdə sığortalı hansı sənədləri təqdim etməlidir?',
  'Sığorta ödənişi hansı müddətdə verilməlidir?',
  'Sığortaçı sığorta ödənişindən hansı hallarda imtina edə bilər?',
  'İcbari sığorta müqaviləsi necə bağlanır?',
  'Sığorta haqqı vaxtında ödənilmədikdə nə baş verir?',
  'Sığorta müqaviləsinə hansı hallarda xitam verilir?',
  'Sığortalının əsas vəzifələri hansılardır?',
  'Sığorta məbləği necə müəyyən edilir?',
  'Avtonəqliyyat vasitələri sahiblərinin mülki məsuliyyətinin icbari sığortası nəyi əhatə edir?',
  'Sığorta hadisəsi barədə sığortaçıya nə vaxt xəbər verilməlidir?',
];

export const options = {
  // setup() asks every question once to fill the cache, and each takes many seconds of processor time.
  setupTimeout: '15m',
  scenarios: {
    repeated_searches: { executor: 'constant-arrival-rate', exec: 'repeated', rate: RATE, timeUnit: '1s', duration: DURATION,
                         preAllocatedVUs: 20, maxVUs: 100 },
    new_searches: { executor: 'constant-vus', exec: 'fresh', vus: 2, duration: DURATION },
    pages: { executor: 'constant-arrival-rate', exec: 'pages', rate: RATE, timeUnit: '1s', duration: DURATION,
             preAllocatedVUs: 10, maxVUs: 50 },
  },
  // Starting values, taken from the baseline with room to spare. A run that breaks one ends with an error.
  thresholds: {
    http_req_failed: ['rate<0.01'],
    dropped_iterations: ['count<10'],
    'http_req_duration{scenario:repeated_searches}': ['p(95)<300'],
    'http_req_duration{scenario:pages}': ['p(95)<300'],
    // A search that is not in the cache reranks its candidates on the processor, which takes many seconds.
    'http_req_duration{scenario:new_searches}': ['p(95)<60000'],
  },
  summaryTrendStats: ['avg', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
};

export function setup() {
  const account = { email: `load-${Date.now()}@example.com`, password: `load-${Math.random().toString(36).slice(2)}-test` };
  const created = http.post(`${BASE}/auth/register`, JSON.stringify(account), { headers: JSON_HEADERS });
  check(created, { 'account created': (reply) => reply.status === 201 });
  const cookie = (created.headers['Set-Cookie'] || '').split(';')[0];
  // Fill the cache once, so the first second measures the same as the last.
  QUESTIONS.forEach((question) => http.post(`${BASE}/search`, JSON.stringify({ question, limit: 5 }), { headers: JSON_HEADERS }));
  return { cookie };
}

export function repeated() {
  const question = QUESTIONS[Math.floor(Math.random() * QUESTIONS.length)];
  const reply = http.post(`${BASE}/search`, JSON.stringify({ question, limit: 5 }), { headers: JSON_HEADERS });
  check(reply, { 'search answered': (r) => r.status === 200 });
}

export function fresh() {
  const question = `${QUESTIONS[__ITER % QUESTIONS.length]} (${__VU}-${__ITER}-${Date.now()})`;
  const reply = http.post(`${BASE}/search`, JSON.stringify({ question, limit: 5 }), { headers: JSON_HEADERS });
  check(reply, { 'new search answered': (r) => r.status === 200 });
}

export function pages(data) {
  const headers = { Cookie: data.cookie };
  const path = ['/auth/session', '/claims/analyses?limit=20', '/health'][__ITER % 3];
  const reply = http.get(`${BASE}${path}`, { headers });
  check(reply, { 'page request answered': (r) => r.status === 200 });
}
