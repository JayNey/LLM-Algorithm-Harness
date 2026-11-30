// Real local browser/API acceptance; only Celery dispatch is replaced.
import assert from 'node:assert/strict'
import { Buffer } from 'node:buffer'
import { createHash } from 'node:crypto'
import { spawn } from 'node:child_process'
import { mkdtemp, readFile, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import process from 'node:process'
import console from 'node:console'
import { setTimeout } from 'node:timers/promises'
import { chromium } from 'playwright'

const root = resolve(import.meta.dirname, '../..')
const qa =
  process.env.LCB_QA_DIR || (await mkdtemp(resolve(tmpdir(), 'lcb-browser-')))
const base = 'http://127.0.0.1:5193'
const api = 'http://127.0.0.1:8093'
const python = `
import os, secrets, uuid
from pathlib import Path
from types import SimpleNamespace
from cryptography.fernet import Fernet
from api.config import settings
from api.auth.config import AuthSettings
from api.files.config import FileSettings
from api.main import create_app
from src.task_manager import TaskManager
import uvicorn
root = Path(os.environ['LCB_QA_DIR'])
settings.RESULTS_ROOT = str(root / 'results')
settings.CORS_ORIGINS = ['${base}']
app = create_app(
    AuthSettings(_env_file=None, SECRET_KEY=secrets.token_urlsafe(48), ENCRYPTION_KEY=Fernet.generate_key().decode(), AUTH_DATABASE_PATH=root/'auth.sqlite3', AUTH_RATE_LIMIT=1000, AUTH_PROTECTED_RATE_LIMIT=1000),
    FileSettings(_env_file=None, UPLOAD_DIR=root/'uploads', FILE_UPLOAD_RATE_LIMIT=1000),
    database_url='sqlite:///' + str(root/'business.sqlite3'),
)
def local_queue(self, **kwargs):
    app.state.files.process_job(kwargs['entity_id'], kwargs['user_id'])
    return SimpleNamespace(id=str(uuid.uuid4()))
TaskManager.enqueue_task = local_queue
uvicorn.run(app, host='127.0.0.1', port=8093, log_level='warning')
`
const env = {
  ...process.env,
  PYTHONPATH: root,
  MPLCONFIGDIR: resolve(qa, 'mpl'),
  LCB_QA_DIR: qa,
}
const backend = spawn(
  process.env.LCB_PYTHON || 'python3',
  ['-u', '-c', python],
  { cwd: root, env, stdio: ['ignore', 'pipe', 'pipe'] },
)
const frontend = spawn(
  process.execPath,
  [resolve(root, 'frontend/node_modules/vite/bin/vite.js'), '--port', '5193'],
  {
    cwd: resolve(root, 'frontend'),
    env: {
      ...env,
      VITE_API_BASE_URL: api + '/api/v1',
      VITE_WS_URL: 'ws://127.0.0.1:8093/api/v1/ws/progress',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  },
)
let logs = ''
for (const child of [backend, frontend]) {
  child.stdout.on('data', (data) => {
    logs += data.toString()
  })
  child.stderr.on('data', (data) => {
    logs += data.toString()
  })
}
let browser
let page
const checks = []
const check = (label) => {
  checks.push(label)
  console.log(label)
}
async function ready(url) {
  for (let i = 0; i < 120; i++) {
    if (backend.exitCode !== null || frontend.exitCode !== null)
      throw new Error('Local server exited: ' + logs)
    try {
      if (
        (
          await globalThis.fetch(url, {
            signal: globalThis.AbortSignal.timeout(1000),
          })
        ).ok
      )
        return
    } catch {
      /* starting */
    }
    await setTimeout(250)
  }
  throw new Error('Local server did not become ready: ' + logs)
}
try {
  await Promise.all([ready(base), ready(api + '/api/v1/health')])
  browser = await chromium.launch({
    headless: true,
    ...(process.env.LCB_BROWSER
      ? { executablePath: process.env.LCB_BROWSER }
      : {}),
  })
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1100 },
  })
  page = await context.newPage()
  const password = 'local-browser-532-password!'
  const registration = await context.request.post(
    api + '/api/v1/auth/register',
    {
      data: {
        username: 'lcb-browser',
        email: 'lcb-browser@example.org',
        password,
      },
    },
  )
  assert.equal(registration.status(), 201)
  await page.goto(base + '/login')
  await page.getByLabel('用户名或邮箱').fill('lcb-browser')
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: /登\s*录/ }).click()
  await page.waitForURL((url) => !url.pathname.includes('login'))
  await page.goto(base + '/problems?source=personal&import=1')
  const panel = page.getByRole('region', { name: 'LiveCodeBench 原始缓存导入' })
  await panel.waitFor()
  const requests = []
  page.on('request', (request) => {
    if (
      request.method() === 'POST' &&
      request.url().includes('/problems/import')
    )
      requests.push(request)
  })
  const file = panel.locator('input[type=file]')
  const previewButton = panel.getByRole('button', {
    name: /预览 LiveCodeBench$/,
  })
  await file.setInputFiles({
    name: 'cache.yaml',
    mimeType: 'text/plain',
    buffer: Buffer.from('[]'),
  })
  await previewButton.click()
  await panel
    .getByRole('alert')
    .filter({ hasText: '仅支持 JSON / JSONL' })
    .waitFor()
  assert.equal(requests.length, 0)
  check('Unsupported file rejected before upload')

  const records = JSON.parse(
    await readFile(resolve(root, 'tests/fixtures/livecodebench.json'), 'utf8'),
  )
  const raw = Buffer.from(
    records.map((record) => JSON.stringify(record)).join('\n') + '\n',
  )
  const digest = createHash('sha256').update(raw).digest('hex')
  await file.setInputFiles({
    name: 'cache.jsonl',
    mimeType: 'application/x-ndjson',
    buffer: raw,
  })
  await panel.getByRole('combobox', { name: 'LiveCodeBench 版本' }).click()
  await page
    .locator('.ant-select-dropdown:visible')
    .locator('.ant-select-item-option-content')
    .filter({ hasText: /^release_v5$/ })
    .click()
  await panel.getByLabel('LiveCodeBench 开始日期').fill('2024-12-31')
  await panel.getByLabel('LiveCodeBench 结束日期').fill('2024-02-01')
  await previewButton.click()
  await panel
    .getByRole('alert')
    .filter({ hasText: '开始日期不能晚于结束日期' })
    .waitFor()
  assert.equal(requests.length, 0)
  check('Date range rejected before upload')
  await panel.getByLabel('LiveCodeBench 开始日期').fill('2024-02-01')
  await panel.getByLabel('LiveCodeBench 结束日期').fill('2024-12-31')
  await panel.getByRole('combobox', { name: 'LiveCodeBench 难度' }).click()
  await page
    .locator('.ant-select-dropdown:visible')
    .locator('.ant-select-item-option-content')
    .filter({ hasText: /^困难$/ })
    .click()
  await panel.getByLabel('LiveCodeBench 数量上限').fill('1')
  const responsePromise = page.waitForResponse((response) =>
    response.url().endsWith('/problems/import/livecodebench/preview'),
  )
  await previewButton.click({ clickCount: 2 })
  const preview = panel.getByRole('status', { name: 'LiveCodeBench 预览结果' })
  await preview.getByText('Function Sum', { exact: true }).waitFor()
  assert.equal(requests.filter((r) => r.url().endsWith('/preview')).length, 1)
  const responseData = (await (await responsePromise).json()).data
  assert.equal(responseData.source_version, 'release_v5')
  assert.deepEqual(responseData.filters, {
    start_date: '2024-02-01',
    end_date: '2024-12-31',
    difficulty: 'hard',
    limit: 1,
  })
  assert.ok(
    requests[0].headers()['content-type'].startsWith('multipart/form-data;'),
  )
  assert.ok((await preview.innerText()).includes(digest))
  assert.deepEqual(
    await (await context.request.get(api + '/api/v1/problems/export')).json(),
    [],
  )
  check(
    'Actual multipart options, JSONL conversion, digest, no dataset write, duplicate preview prevention',
  )
  await panel.getByLabel('LiveCodeBench 数量上限').fill('2')
  assert.equal(await preview.count(), 0)
  check('Changing filters invalidates preview')
  await panel.getByLabel('LiveCodeBench 数量上限').fill('1')
  await previewButton.click()
  await preview.getByText('Function Sum', { exact: true }).waitFor()
  await preview
    .getByRole('button', { name: '确认导入 LiveCodeBench' })
    .click({ clickCount: 2 })
  const report = page.getByRole('status', { name: '导入报告' })
  await report.waitFor({ timeout: 15000 })
  assert.match(await report.innerText(), /本次导入\s*1/)
  assert.equal(
    requests.filter((r) => r.url().endsWith('/problems/import')).length,
    1,
  )
  assert.equal(requests.at(-1).postDataJSON().mode, 'append')
  const dataset = await (
    await context.request.get(api + '/api/v1/problems/export')
  ).json()
  assert.equal(dataset.length, 1)
  assert.equal(dataset[0].problem_id, 'livecodebench-lc-002')
  assert.equal(dataset[0].source_version, 'release_v5')
  assert.equal(dataset[0].source_metadata.content_sha256, digest)
  assert.equal(dataset[0].hidden_test_cases.length, 1)
  check(
    'Confirmation appends exact preview once, real import report and retained tests',
  )
  await page
    .getByRole('row', { name: /livecodebench-lc-002/ })
    .getByRole('button', { name: '题目详情' })
    .click()
  const detail = page.getByRole('region', { name: 'LiveCodeBench 来源信息' })
  await detail.getByText('release_v5', { exact: true }).waitFor()
  assert.ok((await detail.innerText()).includes(digest))
  await detail
    .getByText('公开测试 1 条 · 隐藏测试 1 条', { exact: true })
    .waitFor()
  await page.screenshot({ path: resolve(qa, 'source-detail.png') })
  await page.keyboard.press('Escape')
  await page.reload()
  await page
    .getByRole('row', { name: /livecodebench-lc-002/ })
    .getByRole('button', { name: '题目详情' })
    .click()
  await detail.getByText('release_v5', { exact: true }).waitFor()
  check('Source version, filters, digest and test counts survive reload')
  await page.keyboard.press('Escape')
  await page.goto(base + '/problems?source=personal&import=1')
  await panel.waitFor()
  await file.setInputFiles({
    name: 'cache.json',
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(records)),
  })
  await panel.getByLabel('LiveCodeBench 开始日期').fill('2099-01-01')
  await previewButton.click()
  await preview
    .getByText('没有可导入题目，请检查筛选条件和坏记录。', { exact: true })
    .waitFor()
  assert.equal(
    await preview
      .getByRole('button', { name: '确认导入 LiveCodeBench' })
      .isDisabled(),
    true,
  )
  check('Zero-match feedback disables confirmation')
  await panel.getByLabel('LiveCodeBench 开始日期').fill('')
  await file.setInputFiles({
    name: 'cache.json',
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify([...records, 42])),
  })
  await previewButton.click()
  await preview.getByText('第 4 条记录无效', { exact: true }).waitFor()
  await preview
    .getByText('部分测试或入口需人工补全。', { exact: true })
    .first()
    .waitFor()
  await page.screenshot({ path: resolve(qa, 'preview.png'), fullPage: true })
  check('Bad records and unsafe test payloads produce visible feedback')
  const captured = Promise.withResolvers()
  const release = Promise.withResolvers()
  const delivered = Promise.withResolvers()
  await page.route(
    '**/problems/import/livecodebench/preview',
    async (route) => {
      const response = await route.fetch()
      captured.resolve()
      await release.promise
      await route.fulfill({ response })
      delivered.resolve()
    },
  )
  await previewButton.click()
  await captured.promise
  await page.evaluate(async () => {
    const { useAuthStore } = await import('/src/store/auth.ts')
    useAuthStore.getState().clear()
  })
  await page.waitForURL((url) => url.pathname.includes('login'))
  release.resolve()
  await delivered.promise
  await page.unroute('**/problems/import/livecodebench/preview')
  await page.getByLabel('用户名或邮箱').fill('lcb-browser')
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: /登\s*录/ }).click()
  await page.waitForURL((url) => !url.pathname.includes('login'))
  await page.goto(base + '/problems?source=personal&import=1')
  await panel.waitFor()
  assert.equal(
    await panel.getByRole('status', { name: 'LiveCodeBench 预览结果' }).count(),
    0,
  )
  assert.equal(
    await panel.getByRole('button', { name: '确认导入 LiveCodeBench' }).count(),
    0,
  )
  check('Late preview response cannot cross login sessions')
  console.log(
    JSON.stringify({ result: 'passed', checks, artifacts: qa }, null, 2),
  )
} catch (error) {
  if (page) {
    console.error((await page.locator('body').innerText()).slice(-6000))
    await page.screenshot({ path: resolve(qa, 'failure.png'), fullPage: true })
  }
  throw error
} finally {
  await writeFile(resolve(qa, 'servers.log'), logs)
  await writeFile(resolve(qa, 'checks.json'), JSON.stringify(checks, null, 2))
  await browser?.close()
  for (const child of [frontend, backend]) {
    if (child.exitCode === null) {
      const closed = new Promise((done) => child.once('exit', done))
      child.kill('SIGTERM')
      await closed
    }
  }
}
