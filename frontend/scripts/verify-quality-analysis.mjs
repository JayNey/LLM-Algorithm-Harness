/* global localStorage */
import assert from 'node:assert/strict'
import { mkdir, writeFile } from 'node:fs/promises'
import process from 'node:process'
import console from 'node:console'
import { URL } from 'node:url'
import { chromium } from 'playwright'

const base = process.env.QUALITY_BASE_URL || 'http://127.0.0.1:5178'
const out = process.env.QUALITY_QA_DIR || '/tmp/530-browser'
await mkdir(out, { recursive: true })
const browser = await chromium.launch({
  headless: true,
  ...(process.env.CHROME_PATH
    ? { executablePath: process.env.CHROME_PATH }
    : {}),
})
const context = await browser.newContext({
  viewport: { width: 1440, height: 1000 },
})
const page = await context.newPage()
const errors = [],
  requests = []
page.on('pageerror', (error) => errors.push(error.message))
await context.addInitScript(() =>
  localStorage.setItem(
    'llm-harness-session',
    JSON.stringify({
      marker: 'quality-fixture',
      username: 'offline',
      expiresAt: Date.now() + 3600000,
    }),
  ),
)
const evaluation = {
  evaluation_id: 'quality',
  status: 'completed',
  can_start: false,
  can_cancel: false,
  execution_progress: { completed_units: 5, total_units: 5, percentage: 100 },
  created_at: '2026-11-29T00:00:00Z',
  updated_at: '2026-11-29T00:00:00Z',
  strategy_names: ['vanilla'],
  model: 'model-a',
  problem_count: 5,
  spent_usd: 0,
  budget_cap_usd: null,
  error_message: null,
  progress: null,
  enable_quality_analysis: true,
}
const scores = {
  overall_score: 80,
  time_score: 85,
  static_complexity: 'O(n)',
  memory_score: 90,
  peak_memory_bytes: 128,
  readability_score: 70,
  style_score: 80,
}
const analysis = {
  status: 'available',
  reason: null,
  metrics: scores,
  notes: [],
  iterations: [
    { iteration: 1, metrics: scores },
    { iteration: 2, metrics: scores },
  ],
  evolution: { available: true, reason: null, drops: [] },
}
const states = [
  analysis,
  {
    ...analysis,
    status: 'disabled',
    reason: 'disabled',
    metrics: null,
    iterations: [],
    evolution: { available: false, reason: 'disabled', drops: [] },
  },
  {
    ...analysis,
    iterations: [analysis.iterations[0]],
    evolution: { available: false, reason: 'insufficient_rounds', drops: [] },
  },
  {
    ...analysis,
    status: 'partial',
    reason: 'partial_metrics',
    metrics: { ...scores, memory_score: null, peak_memory_bytes: null },
    notes: ['memory_score_unavailable'],
  },
  {
    ...analysis,
    status: 'failed',
    reason: 'analysis_failed',
    metrics: null,
    iterations: [],
    evolution: { available: false, reason: 'insufficient_rounds', drops: [] },
  },
]
const pageOf = (items) => ({
  items,
  total: items.length,
  limit: 20,
  offset: 0,
  has_more: false,
})
await context.route('**/api/v1/**', async (route) => {
  const req = route.request(),
    path = new URL(req.url()).pathname.replace('/api/v1', '')
  const headers = {
    'access-control-allow-origin': base,
    'access-control-allow-credentials': 'true',
    'access-control-allow-headers': 'content-type,x-csrf-token',
    'access-control-allow-methods': 'GET,POST,OPTIONS',
  }
  const send = (data, status = 200) =>
    route.fulfill({
      status,
      headers,
      json: { success: true, data, message: '' },
    })
  if (req.method() === 'OPTIONS') return route.fulfill({ status: 204, headers })
  if (path === '/users/me')
    return send({
      username: 'offline',
      email: 'offline@example.org',
      role: 'user',
      created_at: '2026-11-29',
    })
  if (path === '/notifications')
    return send({
      items: [],
      next_cursor: null,
      unread_count: 0,
      server_time: new Date().toISOString(),
    })
  if (path === '/api-keys')
    return send([
      {
        id: 'key-a',
        key_name: '密钥 A',
        provider: 'openai',
        created_at: 1792533600,
        last_used_at: null,
        verified: true,
        usage_count: 0,
        masked_preview: null,
      },
    ])
  if (path === '/evaluation-options')
    return send({
      strategies: [{ name: 'vanilla' }],
      sources: [{ id: 'shared', label: '共享题目', problem_count: 1 }],
    })
  if (path === '/evaluation-options/models')
    return send({ provider: 'openai', models: ['model-a'], complete: true })
  if (path === '/evaluation-options/problems')
    return send(
      pageOf([
        {
          problem_id: 'p1',
          title: '固定样本',
          difficulty: 'easy',
          source: 'shared',
        },
      ]),
    )
  if (path === '/evaluations' && req.method() === 'POST') {
    requests.push(req.postDataJSON())
    return send(evaluation, 201)
  }
  if (path === '/evaluations/quality') return send(evaluation)
  if (path === '/results/quality')
    return send({
      run_id: null,
      status: 'completed',
      created_at: evaluation.created_at,
      completed_at: evaluation.updated_at,
      strategies: [],
      problems: pageOf(
        states.map((quality_analysis, index) => ({
          problem_id: 'quality-' + index,
          strategy: 'vanilla',
          status: 'success',
          iterations: quality_analysis.iterations.length,
          tokens: 2,
          execution_time: 0.1,
          quality_analysis,
        })),
      ),
    })
  return route.fulfill({
    status: 503,
    headers,
    json: { success: false, message: 'Outside quality fixture' },
  })
})
try {
  await page.goto(base + '/evaluations/new')
  const checkbox = page.getByRole('checkbox', {
    name: '代码质量与演化分析',
    exact: true,
  })
  await checkbox.waitFor()
  assert.equal(await checkbox.isChecked(), false)
  const choose = async (label, text) => {
    await page.getByRole('combobox', { name: label, exact: true }).click()
    await page
      .locator('.ant-select-dropdown:visible .ant-select-item-option')
      .filter({ hasText: text })
      .click()
    await page.keyboard.press('Escape')
  }
  await choose('API 密钥', '密钥 A · openai')
  await choose('模型', 'model-a')
  await choose('策略', 'vanilla')
  await page.getByRole('checkbox', { name: '选择题目 p1', exact: true }).check()
  await checkbox.check()
  assert.equal(await checkbox.isChecked(), true)
  await page
    .locator('.ant-select-dropdown:visible')
    .waitFor({ state: 'hidden' })
  await page.screenshot({
    path: out + '/create.png',
    fullPage: true,
    animations: 'disabled',
  })
  await page.getByRole('button', { name: '创建并启动', exact: true }).click()
  await page.waitForURL('**/evaluations/quality')
  assert.equal(requests.length, 1)
  assert.equal(requests[0].enable_quality_analysis, true)
  await page.goto(base + '/results/quality')
  await page.getByText('quality-4', { exact: true }).waitFor()
  await page
    .locator('td details > summary')
    .evaluateAll((nodes) => nodes.forEach((node) => node.click()))
  for (const text of [
    '演化分析可用',
    '没有相邻可比较轮次，暂无演化数据',
    '内存采样不可用',
    '质量分析失败',
    '未开启质量分析',
  ])
    assert.ok(await page.getByText(text, { exact: true }).count(), text)
  assert.ok(await page.getByText('128', { exact: true }).count())
  assert.ok(await page.getByText('O(n)', { exact: true }).count())
  await page.screenshot({
    path: out + '/results.png',
    fullPage: true,
    animations: 'disabled',
  })
  await page.reload()
  await page.getByText('quality-4', { exact: true }).waitFor()
  await page.getByRole('combobox', { name: '界面语言' }).selectOption('en-US')
  assert.ok(
    await page.getByText('Quality analysis failed', { exact: true }).count(),
  )
  await page
    .locator('td details > summary')
    .evaluateAll((nodes) => nodes.forEach((node) => node.click()))
  assert.ok(
    await page
      .getByText('No adjacent comparable rounds; evolution data unavailable', {
        exact: true,
      })
      .count(),
  )
  assert.equal(errors.length, 0, errors.join('\n'))
  await writeFile(
    out + '/report.json',
    JSON.stringify(
      {
        layer: 'offline browser fixture; not backend E2E',
        assertions: [
          'default off',
          'real form request carries opt-in',
          'final and round metrics',
          'five availability states',
          'reopen preserves fixture projection',
        ],
        requests,
        pageErrors: errors,
      },
      null,
      2,
    ),
  )
  console.log('Quality browser fixture passed; evidence: ' + out)
} finally {
  await browser.close()
}
