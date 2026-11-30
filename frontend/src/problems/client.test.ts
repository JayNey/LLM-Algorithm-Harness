import assert from 'node:assert/strict'
import { test } from 'node:test'
import { ApiClientError, createHttpClient } from '../auth/http.ts'
import { createProblemClient } from './client.ts'
import { readListQuery, writeListQuery } from './validation.ts'

function clientFor(
  reply: (config: { method: string; url: string }) => unknown,
) {
  const seen: Array<Record<string, unknown>> = []
  const client = createProblemClient({
    get: async (url: string) => {
      seen.push({ method: 'GET', url })
      return (reply({ method: 'GET', url }) as { data: unknown }).data
    },
    post: async (url: string, body?: unknown) => {
      seen.push({ method: 'POST', url, body })
      return (reply({ method: 'POST', url }) as { data: unknown }).data
    },
  } as never)
  return { client, seen }
}

test('相似题扫描解析原题与保留题合并方案，保存仅发送审核选择', async () => {
  const original = {
    problem_id: 'a',
    title: 'Search',
    description: 'Original',
    tags: ['array'],
  }
  const merged = { ...original, merged_from: ['b'], tags: ['array', 'search'] }
  const preview = {
    preview_token: 'token',
    groups: [
      {
        group_id: 'g',
        recommended_primary_id: 'a',
        problems: [original, { ...original, problem_id: 'b' }],
        matches: [
          { left_id: 'a', right_id: 'b', fingerprint: true, similarity: 0.95 },
        ],
        merges: {
          a: merged,
          b: { ...merged, problem_id: 'b', merged_from: ['a'] },
        },
      },
    ],
  }
  const { client, seen } = clientFor(({ url }) => ({
    data: url.endsWith('/preview')
      ? preview
      : { id: 'v', name: 'Reviewed', problem_count: 1 },
  }))
  assert.deepEqual(
    await client.previewDeduplication({ threshold: 0.9 }),
    preview,
  )
  const request = {
    threshold: 0.9,
    preview_token: 'token',
    name: 'Reviewed',
    groups: [{ group_id: 'g', primary_id: 'b' }],
  }
  assert.equal((await client.saveDeduplication(request)).id, 'v')
  assert.deepEqual(seen[1], {
    method: 'POST',
    url: '/problems/governance/deduplication/versions',
    body: request,
  })
})

test('相似题接口拒绝非法分数及不完整合并方案', async () => {
  const original = { problem_id: 'a', title: 'A' }
  for (const similarity of [-1, 1.5, '0.9']) {
    const { client } = clientFor(() => ({
      data: {
        preview_token: 't',
        groups: [
          {
            group_id: 'g',
            recommended_primary_id: 'a',
            problems: [original, { ...original, problem_id: 'b' }],
            matches: [
              { left_id: 'a', right_id: 'b', fingerprint: true, similarity },
            ],
            merges: { a: original, b: { ...original, problem_id: 'b' } },
          },
        ],
      },
    }))
    await assert.rejects(() => client.previewDeduplication({ threshold: 0.9 }))
  }
})

test('来源选项与题目列表严格解析（元数据 4 字段）', async () => {
  const { client, seen } = clientFor(({ url }) => {
    if (url === '/evaluation-options')
      return {
        data: {
          strategies: [{ name: 'direct' }],
          sources: [
            { id: 'shared', label: '共享题目', problem_count: 21 },
            { id: 'personal', label: '个人题目', problem_count: 1 },
          ],
        },
      }
    return {
      data: {
        items: [
          {
            problem_id: 'p1',
            title: '两数之和',
            difficulty: 'easy',
            source: 'personal',
          },
        ],
        total: 1,
        limit: 20,
        offset: 0,
        has_more: false,
      },
    }
  })
  const options = await client.options()
  assert.equal(options.sources[0].problem_count, 21)
  const page = await client.problems({
    source: 'personal',
    limit: 20,
    offset: 0,
  })
  assert.equal(page.items[0].difficulty, 'easy')
  assert.deepEqual(Object.keys(page.items[0]).sort(), [
    'difficulty',
    'problem_id',
    'source',
    'title',
  ])
  assert.equal(seen[1].url, '/evaluation-options/problems')
})

test('列表响应夹带敏感字段也只取元数据；缺字段明确拒绝', async () => {
  const { client } = clientFor(() => ({
    data: {
      items: [
        {
          problem_id: 'p1',
          title: 'x',
          difficulty: null,
          source: 'shared',
          description: 'secret',
          test_cases: [{ expected: 'hidden' }],
          source_url: '/private/path',
        },
      ],
      total: 1,
      limit: 20,
      offset: 0,
      has_more: false,
    },
  }))
  const page = await client.problems({ source: 'all', limit: 20, offset: 0 })
  assert.deepEqual(page.items[0], {
    problem_id: 'p1',
    title: 'x',
    difficulty: null,
    source: 'shared',
  })

  const broken = clientFor(() => ({
    data: {
      items: [{ problem_id: 'p1' }],
      total: 1,
      limit: 20,
      offset: 0,
      has_more: false,
    },
  }))
  await assert.rejects(
    broken.client.problems({ source: 'all', limit: 20, offset: 0 }),
    /题目接口响应格式不兼容/,
  )
})

test('同步直导解析完整 validation 报告与错误明细', async () => {
  const { client, seen } = clientFor(({ method }) => {
    if (method === 'POST')
      return {
        data: {
          file_id: 'f1',
          job_id: 'j1',
          validation: {
            total: 5,
            valid: 3,
            invalid: 2,
            // api/files/parsing.py problem_error 真实形状
            errors: [
              {
                index: 1,
                errors: [
                  { field: 'description', type: 'missing' },
                  { field: 'tags', type: 'string_type' },
                ],
              },
              {
                index: 3,
                errors: [{ field: 'problem', type: 'invalid_schema' }],
              },
            ],
            errors_truncated: false,
            file_id: 'f1',
            duplicates: 1,
            imported: 3,
            dataset_total: 10,
          },
        },
      }
    return undefined
  })
  const result = await client.directImport(new File(['[]'], 'p.json'), 'append')
  assert.equal(result.validation.imported, 3)
  assert.equal(result.validation.duplicates, 1)
  assert.equal(result.validation.errors[0].index, 1)
  assert.deepEqual(result.validation.errors[0].errors, [
    { field: 'description', type: 'missing' },
    { field: 'tags', type: 'string_type' },
  ])
  assert.ok(seen[0].body instanceof FormData)
})

test('异步导入链路：上传 → 触发 → 进度含终态报告', async () => {
  const { client, seen } = clientFor(({ method, url }) => {
    if (method === 'POST' && url === '/files/upload')
      // 真实形状：data.file 元数据（service._persist）
      return {
        data: {
          file: {
            id: 'f9',
            filename: 'p.json',
            suffix: '.json',
            size: 1024,
          },
          parsed: true,
        },
      }
    if (method === 'POST' && url === '/problems/import')
      return { data: { job_id: 'j9', task_id: 't9', status: 'pending' } }
    if (url === '/imports/j9')
      return {
        data: {
          job_id: 'j9',
          status: 'completed',
          processed: 100,
          total: 150,
          // 真除法浮点进度（routes/files.py processed/total*100）
          percentage: 66.66666666666667,
          result: {
            total: 3,
            valid: 3,
            invalid: 0,
            errors: [],
            errors_truncated: false,
            file_id: 'f9',
            duplicates: 0,
            imported: 3,
            dataset_total: 6,
          },
        },
      }
    return undefined
  })
  const uploaded = await client.uploadFile(new File(['[]'], 'p.json'))
  assert.equal(uploaded.file_id, 'f9')
  assert.equal(uploaded.size_bytes, 1024)
  const started = await client.startImport('f9', 'append')
  assert.equal(started.task_id, 't9')
  const progress = await client.importJob('j9')
  assert.equal(progress.status, 'completed')
  assert.equal(progress.percentage, 66.66666666666667)
  assert.equal(progress.result?.imported, 3)
  assert.deepEqual(
    seen.map((c) => c.url),
    ['/files/upload', '/problems/import', '/imports/j9'],
  )
})

test('失败终态的 result 是 {status_code,detail} 而非报告', async () => {
  const { client } = clientFor(({ url }) => {
    if (url === '/imports/j-bad')
      return {
        data: {
          job_id: 'j-bad',
          status: 'failed',
          processed: 2,
          total: 5,
          percentage: 40,
          result: {
            status_code: 409,
            detail: 'Import interrupted or timed out',
          },
        },
      }
    return undefined
  })
  const failed = await client.importJob('j-bad')
  assert.equal(failed.status, 'failed')
  assert.equal(failed.result, null)
  assert.equal(failed.failureDetail, 'Import interrupted or timed out')
})

test('评估历史条目与可空指标解析', async () => {
  const { client } = clientFor(() => ({
    data: {
      items: [
        {
          problem_id: 'p1',
          strategy: 'direct',
          status: 'success',
          iterations: 2,
          tokens: 120,
          execution_time: 1.5,
          run_id: 'r1',
        },
        {
          problem_id: 'p1',
          strategy: 'reflexion',
          status: 'error',
          iterations: null,
          tokens: null,
          execution_time: null,
          run_id: null,
        },
      ],
      total: 2,
      limit: 20,
      offset: 0,
      has_more: false,
    },
  }))
  const history = await client.problemHistory('p1', { limit: 20, offset: 0 })
  assert.equal(history.items[0].status, 'success')
  assert.equal(history.items[1].tokens, null)
})

test('URL 来源筛选白名单回填', () => {
  const bogus = readListQuery(new URLSearchParams({ source: 'nope' }))
  assert.equal(bogus.source, 'all')
  const query = readListQuery(new URLSearchParams({ source: 'personal' }))
  const search = writeListQuery(query)
  assert.equal(search.get('source'), 'personal')
  const all = writeListQuery(readListQuery(new URLSearchParams()))
  assert.equal(all.get('source'), null)
})

test('题库导出使用会话 HTTP 刷新到期 Cookie 并保留文件字节', async () => {
  let session = { marker: 'owner', username: 'owner', expiresAt: 0 }
  const seen: string[] = []
  const blob = new Blob(['[]'], { type: 'application/json' })
  const http = createHttpClient({
    baseURL: '/api/v1',
    now: () => 1,
    read: () => session,
    write: (next) => {
      session = next
    },
    clear: () => assert.fail('valid refresh must keep the session'),
    adapter: async (config) => {
      seen.push(config.url ?? '')
      assert.equal(config.withCredentials, true)
      const isRefresh = config.url === '/auth/refresh'
      if (!isRefresh) {
        assert.equal(config.responseType, 'blob')
        assert.deepEqual(config.params, { format: 'json' })
      }
      return {
        config,
        status: 200,
        statusText: 'OK',
        headers: {},
        data: isRefresh ? { data: { expires_in: 60 } } : blob,
      }
    },
  })
  assert.equal(await createProblemClient(http).exportLibrary('json'), blob)
  assert.deepEqual(seen, ['/auth/refresh', '/problems/export'])
})

test('版本下载按版本 ID 选择完整数据或报告，保留 Blob、凭据和取消信号', async () => {
  let session = { marker: 'owner', username: 'owner', expiresAt: 0 }
  const signal = new AbortController().signal
  const seen: string[] = []
  const blob = new Blob(['[{"hidden_test_cases":[1]}]'], {
    type: 'application/json',
  })
  const http = createHttpClient({
    baseURL: '/api/v1',
    now: () => 1,
    read: () => session,
    write: (next) => {
      session = next
    },
    clear: () => assert.fail('valid refresh must keep the session'),
    adapter: async (config) => {
      seen.push(config.url ?? '')
      assert.equal(config.withCredentials, true)
      const isRefresh = config.url === '/auth/refresh'
      if (!isRefresh) {
        assert.equal(config.responseType, 'blob')
        assert.equal(config.signal, signal)
        assert.equal(config.params, undefined)
      }
      return {
        config,
        status: 200,
        statusText: 'OK',
        headers: {},
        data: isRefresh ? { data: { expires_in: 60 } } : blob,
      }
    },
  })
  const client = createProblemClient(http)
  assert.equal(
    await client.exportDatasetVersion('version/one', 'dataset', signal),
    blob,
  )
  assert.equal(
    await client.exportDatasetVersion('version/two', 'report', signal),
    blob,
  )
  assert.deepEqual(seen, [
    '/auth/refresh',
    '/problems/governance/versions/version%2Fone/export',
    '/problems/governance/versions/version%2Ftwo/report',
  ])
})

test('版本下载将 Blob 错误状态转为明确的版本与历史报告反馈', async () => {
  for (const [status, message] of [
    [404, '题集版本不存在或已清理'],
    [409, '此版本没有可追溯的历史变更报告'],
  ] as const) {
    const http = createHttpClient({
      baseURL: '/api/v1',
      now: () => 1,
      read: () => ({ marker: 'owner', username: 'owner', expiresAt: 100_000 }),
      write: () => {},
      clear: () => {},
      adapter: async (config) => {
        throw {
          config,
          response: { status, data: new Blob(['{"detail":"error"}']) },
        }
      },
    })
    await assert.rejects(
      () => createProblemClient(http).exportDatasetVersion('v', 'report'),
      (error) =>
        error instanceof ApiClientError &&
        error.status === status &&
        error.message === message,
    )
  }
})

test('previews LeetCode metadata and retries only the selected slug', async () => {
  const candidate = {
    slug: 'jump-game-ii',
    number: '45',
    title: 'Jump Game II',
    difficulty: 'medium',
    tags: ['Dynamic Programming'],
    source_url: 'https://leetcode.com/problems/jump-game-ii/',
  }
  const calls: unknown[] = []
  const client = createProblemClient({
    post: async (url: string, body: unknown) => {
      calls.push([url, body])
      if (url.endsWith('/preview')) return [candidate]
      return { job_id: 'next', task_id: 'task', status: 'pending' }
    },
    get: async () => ({
      job_id: 'job/1',
      status: 'completed',
      processed: 1,
      total: 1,
      percentage: 100,
      result: {
        kind: 'leetcode',
        items: [
          {
            slug: 'jump-game-ii',
            status: 'failed',
            error: 'timeout',
            retryable: true,
          },
        ],
        imported: 0,
        duplicates: 0,
        failed: 1,
      },
    }),
  } as never)

  const filters = {
    tags: ['Dynamic Programming'],
    difficulty: 'medium',
    limit: 10,
  } as const
  assert.deepEqual(
    await client.previewLeetCode({ ...filters, tags: [...filters.tags] }),
    [candidate],
  )
  await client.startLeetCodeBatch([candidate.slug])
  const progress = await client.importJob('job/1')
  assert.equal(progress.result, null)
  assert.equal(progress.batch?.items[0].error, 'timeout')
  assert.equal(progress.batch?.items[0].retryable, true)
  await client.retryLeetCodeBatch('job/1', [candidate.slug])
  assert.deepEqual(calls, [
    ['/problems/import/leetcode/preview', filters],
    ['/problems/import/leetcode/batch', { slugs: [candidate.slug] }],
    [
      '/problems/import/leetcode/batch/job%2F1/retry',
      { slugs: [candidate.slug] },
    ],
  ])
})

test('Codeforces sends every filter and preserves source-specific progress and retries', async () => {
  const candidate = {
    key: '1234_A',
    title: 'Add One',
    rating: 1600,
    tags: ['dp'],
    source_url: 'https://codeforces.com/problemset/problem/1234/A',
  }
  const calls: unknown[] = []
  const client = createProblemClient({
    post: async (url: string, body: unknown) => {
      calls.push([url, body])
      if (url.endsWith('/preview')) return [candidate]
      return { job_id: 'cf-next', task_id: 'task', status: 'pending' }
    },
    get: async (url: string) =>
      url.includes('/personal/')
        ? {
            description: 'Add one',
            source_url: candidate.source_url,
            needs_manual_completion: false,
          }
        : {
            job_id: 'cf/1',
            status: 'completed',
            processed: 2,
            total: 2,
            percentage: 100,
            result: {
              kind: 'codeforces',
              imported: 0,
              duplicates: 1,
              failed: 1,
              items: [
                { key: '1234_A', status: 'duplicate' },
                {
                  key: '1234_B',
                  status: 'failed',
                  error: 'rate_limit',
                  retryable: true,
                },
              ],
            },
          },
  } as never)
  const filters = {
    contest: 1234,
    min_rating: 1500,
    max_rating: 1700,
    tags: ['dp', 'binary search'],
    limit: 2,
  }
  assert.deepEqual(await client.previewCodeforces(filters), [candidate])
  await client.startCodeforcesBatch(['1234_A', '1234_B'])
  const progress = await client.importJob('cf/1')
  assert.equal(progress.batch, undefined)
  assert.equal(progress.result, null)
  assert.equal(progress.codeforcesBatch?.duplicates, 1)
  assert.equal(progress.codeforcesBatch?.items[1].error, 'rate_limit')
  assert.equal(progress.codeforcesBatch?.items[1].retryable, true)
  await client.retryCodeforcesBatch('cf/1', ['1234_B'])
  assert.deepEqual(calls, [
    ['/problems/import/codeforces/preview', filters],
    ['/problems/import/codeforces/batch', { keys: ['1234_A', '1234_B'] }],
    ['/problems/import/codeforces/batch/cf%2F1/retry', { keys: ['1234_B'] }],
  ])
  assert.equal(
    (await client.personalProblem('codeforces_1234_A')).source_url,
    candidate.source_url,
  )
})

test('Codeforces rejects unsafe candidate identities and mismatched sources', async () => {
  for (const candidate of [
    {
      key: '1234_../A',
      source_url: 'https://codeforces.com/problemset/problem/1234/A',
    },
    { key: '1234_A', source_url: 'https://codeforces.com.evil.test/1234/A' },
    {
      key: '1234_A',
      source_url: 'https://codeforces.com/problemset/problem/1234/B',
    },
  ]) {
    const client = createProblemClient({
      post: async () => [
        { title: 'Test', rating: null, tags: [], ...candidate },
      ],
    } as never)
    await assert.rejects(() =>
      client.previewCodeforces({
        contest: null,
        min_rating: null,
        max_rating: null,
        tags: [],
        limit: 1,
      }),
    )
  }
  const client = createProblemClient({
    get: async () => ({
      description: 'Test',
      source_url: 'https://codeforces.com.evil.test/1234/A',
      needs_manual_completion: true,
    }),
  } as never)
  assert.equal(
    (await client.personalProblem('codeforces_1234_A')).source_url,
    null,
  )
})

test('预览、逐项保存并重新打开题集版本', async () => {
  const base = '/problems/governance'
  const token = `${'a'.repeat(64)}.${'b'.repeat(64)}`
  const selection = {
    problem_ids: ['p1'],
    run_ids: ['e1'],
    easy_threshold: 0.7,
    hard_threshold: 0.3,
  }
  const version = { id: 'v1', name: 'Reviewed', problem_count: 1 }
  const { client, seen } = clientFor(({ method, url }) => ({
    data: url.endsWith('/preview')
      ? {
          preview_token: token,
          problems: [
            {
              problem_id: 'p1',
              title: 'Problem',
              original_tags: ['Array'],
              standard_tags: ['array'],
              suggestions: [],
              original_difficulty: 'easy',
              suggested_difficulty: 'easy',
              sample_count: 0,
              pass_rate: null,
            },
          ],
        }
      : url.endsWith('/v1')
        ? {
            ...version,
            problems: [
              {
                problem_id: 'p1',
                title: 'Problem',
                difficulty: 'easy',
                tags: ['array'],
              },
            ],
          }
        : method === 'GET'
          ? [version]
          : version,
  }))
  const preview = await client.previewGovernance(selection)
  assert.equal(preview.problems[0].pass_rate, null)
  const save = {
    preview: selection,
    preview_token: token,
    name: 'Reviewed',
    changes: [
      {
        problem_id: 'p1',
        normalize_tags: true,
        suggested_tags: [],
        apply_difficulty: false,
      },
    ],
  }
  assert.deepEqual(await client.saveDatasetVersion(save), version)
  assert.deepEqual(await client.datasetVersions(), [version])
  assert.deepEqual((await client.datasetVersion('v1')).problems[0].tags, [
    'array',
  ])
  assert.deepEqual(seen, [
    { method: 'POST', url: base + '/preview', body: selection },
    { method: 'POST', url: base + '/versions', body: save },
    { method: 'GET', url: base + '/versions' },
    { method: 'GET', url: base + '/versions/v1' },
  ])
})
