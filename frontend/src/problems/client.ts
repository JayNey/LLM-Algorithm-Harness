import type { AxiosInstance } from 'axios'
import { ApiClientError } from '../auth/http.ts'
import type {
  ApiPage,
  CodeforcesBatchItem,
  CodeforcesBatchResult,
  CodeforcesCandidate,
  DatasetVersion,
  DatasetVersionDetail,
  DeduplicationPreview,
  DuplicateProblem,
  DirectImportResult,
  EvaluationOptionsMeta,
  GovernancePreview,
  ImportJobProgress,
  ImportJobStarted,
  ImportValidation,
  LeetCodeBatchItem,
  LeetCodeBatchResult,
  LeetCodeCandidate,
  LiveCodeBenchPreview,
  LiveCodeBenchSource,
  PersonalProblemDetail,
  ProblemClient,
  ProblemHistoryItem,
  ProblemOption,
  UploadedFile,
} from './types.ts'

function protocol(field: string): never {
  throw new ApiClientError('题目接口响应格式不兼容', undefined, { field })
}
function record(value: unknown, field: string): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value))
    protocol(field)
  return value as Record<string, unknown>
}
function text(value: unknown, field: string, allowEmpty = false): string {
  if (typeof value !== 'string' || (!allowEmpty && !value.trim()))
    protocol(field)
  return value
}
function boolean(value: unknown, field: string): boolean {
  if (typeof value !== 'boolean') protocol(field)
  return value
}
function count(value: unknown, field: string): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0)
    protocol(field)
  return value
}
function nullableNumber(value: unknown, field: string): number | null {
  return value === null ? null : count(value, field)
}
function nullableFloat(value: unknown, field: string): number | null {
  if (value === null) return null
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0)
    protocol(field)
  return value
}
function array<T>(
  value: unknown,
  read: (value: unknown, field: string) => T,
  field: string,
): T[] {
  if (!Array.isArray(value)) protocol(field)
  return value.map((item, index) => read(item, `${field}.${index}`))
}
function page<T>(
  value: unknown,
  read: (value: unknown, field: string) => T,
  field: string,
): ApiPage<T> {
  const data = record(value, field)
  const limit = count(data.limit, `${field}.limit`)
  if (limit < 1 || limit > 100) protocol(`${field}.limit`)
  return {
    items: array(data.items, read, `${field}.items`),
    total: count(data.total, `${field}.total`),
    limit,
    offset: count(data.offset, `${field}.offset`),
    has_more: boolean(data.has_more, `${field}.has_more`),
  }
}
function problemSource(value: unknown, field: string) {
  if (value !== 'shared' && value !== 'personal') protocol(field)
  return value
}

function problemOption(value: unknown, field: string): ProblemOption {
  const data = record(value, field)
  return {
    problem_id: text(data.problem_id, `${field}.problem_id`),
    title: text(data.title, `${field}.title`, true),
    difficulty:
      data.difficulty === null || data.difficulty === undefined
        ? null
        : text(data.difficulty, `${field}.difficulty`),
    source: problemSource(data.source, `${field}.source`),
  }
}

function personalProblem(value: unknown): PersonalProblemDetail {
  const data = record(value, 'personal-problem')
  const source = data.source_url
  return {
    ...(data.livecodebench == null
      ? {}
      : { livecodebench: readLiveCodeBenchSource(data.livecodebench) }),
    description: text(data.description, 'personal-problem.description'),
    source_url:
      typeof source === 'string' &&
      /^(?:https:\/\/leetcode\.com\/problems\/[a-z0-9]+(?:-[a-z0-9]+)*\/|https:\/\/codeforces\.com\/problemset\/problem\/[1-9][0-9]{0,8}\/[A-Z][A-Z0-9]{0,9})$/.test(
        source,
      )
        ? source
        : null,
    needs_manual_completion: boolean(
      data.needs_manual_completion,
      'personal-problem.needs_manual_completion',
    ),
  }
}

function readLiveCodeBenchFilters(
  value: unknown,
): LiveCodeBenchSource['filters'] {
  const row = record(value, 'livecodebench.filters')
  const nullableText = (key: string) =>
    row[key] === null ? null : text(row[key], `livecodebench.filters.${key}`)
  return {
    start_date: nullableText('start_date'),
    end_date: nullableText('end_date'),
    difficulty: nullableText('difficulty'),
    limit: nullableNumber(row.limit, 'livecodebench.filters.limit'),
  }
}

function readLiveCodeBenchSource(value: unknown): LiveCodeBenchSource {
  const row = record(value, 'livecodebench')
  return {
    source_version:
      row.source_version === null
        ? null
        : text(row.source_version, 'livecodebench.source_version'),
    content_sha256:
      row.content_sha256 === null
        ? null
        : text(row.content_sha256, 'livecodebench.content_sha256'),
    filters: readLiveCodeBenchFilters(row.filters),
    input_output_mode: text(
      row.input_output_mode,
      'livecodebench.input_output_mode',
    ),
    entry_point: text(row.entry_point, 'livecodebench.entry_point', true),
    public_test_count: count(
      row.public_test_count,
      'livecodebench.public_test_count',
    ),
    hidden_test_count: count(
      row.hidden_test_count,
      'livecodebench.hidden_test_count',
    ),
    manual_completion_notes: array(
      row.manual_completion_notes,
      text,
      'livecodebench.manual_completion_notes',
    ),
  }
}

function readLiveCodeBenchPreview(value: unknown): LiveCodeBenchPreview {
  const row = record(value, 'livecodebench-preview')
  const preview = {
    file_id:
      row.file_id === null
        ? null
        : text(row.file_id, 'livecodebench-preview.file_id'),
    source_version: text(
      row.source_version,
      'livecodebench-preview.source_version',
    ),
    content_sha256: text(
      row.content_sha256,
      'livecodebench-preview.content_sha256',
    ),
    filters: readLiveCodeBenchFilters(row.filters),
    total: count(row.total, 'livecodebench-preview.total'),
    selected: count(row.selected, 'livecodebench-preview.selected'),
    invalid: count(row.invalid, 'livecodebench-preview.invalid'),
    errors_truncated: boolean(
      row.errors_truncated,
      'livecodebench-preview.errors_truncated',
    ),
    errors: array(
      row.errors,
      (value, path) => {
        const error = record(value, path)
        return {
          index: count(error.index, path + '.index'),
          type: text(error.type, path + '.type'),
        }
      },
      'livecodebench-preview.errors',
    ),
    problems: array(
      row.problems,
      (value, path) => {
        const p = record(value, path)
        return {
          problem_id: text(p.problem_id, path + '.problem_id'),
          title: text(p.title, path + '.title', true),
          difficulty: text(p.difficulty, path + '.difficulty'),
          input_output_mode: text(
            p.input_output_mode,
            path + '.input_output_mode',
          ),
          needs_manual_completion: boolean(
            p.needs_manual_completion,
            path + '.needs_manual_completion',
          ),
          manual_completion_notes: array(
            p.manual_completion_notes,
            text,
            path + '.manual_completion_notes',
          ),
        }
      },
      'livecodebench-preview.problems',
    ),
  }
  if (
    preview.selected !== preview.problems.length ||
    (preview.selected === 0) !== (preview.file_id === null)
  )
    protocol('livecodebench-preview.selected')
  return preview
}

function optionsMeta(value: unknown): EvaluationOptionsMeta {
  const data = record(value, 'options')
  return {
    sources: array(
      data.sources,
      (item, field) => {
        const row = record(item, field)
        return {
          id: problemSource(row.id, `${field}.id`),
          label: text(row.label, `${field}.label`),
          problem_count: count(row.problem_count, `${field}.problem_count`),
        }
      },
      'options.sources',
    ),
  }
}

function validation(value: unknown): ImportValidation {
  const data = record(value, 'validation')
  return {
    total: count(data.total, 'validation.total'),
    valid: count(data.valid, 'validation.valid'),
    invalid: count(data.invalid, 'validation.invalid'),
    errors: array(
      data.errors,
      (item, field) => {
        // api/files/parsing.py problem_error：{index, errors:[{field,type}]}
        const row = record(item, field)
        return {
          index: count(row.index, `${field}.index`),
          errors: array(
            row.errors,
            (detail, detailField) => {
              const cell = record(detail, detailField)
              return {
                field: text(cell.field, `${detailField}.field`, true),
                type: text(cell.type, `${detailField}.type`, true),
              }
            },
            `${field}.errors`,
          ),
        }
      },
      'validation.errors',
    ),
    errors_truncated: boolean(
      data.errors_truncated,
      'validation.errors_truncated',
    ),
    file_id:
      data.file_id === null || data.file_id === undefined
        ? null
        : text(data.file_id, 'validation.file_id'),
    duplicates: count(data.duplicates, 'validation.duplicates'),
    imported: count(data.imported, 'validation.imported'),
    dataset_total: count(data.dataset_total, 'validation.dataset_total'),
  }
}

function directImportResult(value: unknown): DirectImportResult {
  const data = record(value, 'import')
  return {
    file_id: text(data.file_id, 'import.file_id'),
    job_id: text(data.job_id, 'import.job_id'),
    validation: validation(data.validation),
  }
}

function uploadedFile(value: unknown): UploadedFile {
  // /files/upload 的 data 形状：{file: {id, filename, size, ...}, parsed}
  const data = record(value, 'upload')
  const file = record(data.file, 'upload.file')
  return {
    file_id: text(file.id, 'upload.file.id'),
    filename:
      file.filename === null || file.filename === undefined
        ? null
        : text(file.filename, 'upload.file.filename'),
    size_bytes: nullableNumber(file.size, 'upload.file.size'),
  }
}

function importStarted(value: unknown): ImportJobStarted {
  const data = record(value, 'import-start')
  return {
    job_id: text(data.job_id, 'import-start.job_id'),
    task_id: text(data.task_id, 'import-start.task_id'),
    status: text(data.status, 'import-start.status'),
  }
}

function leetCodeSlug(value: unknown, field: string): string {
  const slug = text(value, field)
  if (!/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(slug)) protocol(field)
  return slug
}

function leetCodeCandidate(value: unknown, field: string): LeetCodeCandidate {
  const data = record(value, field)
  const slug = leetCodeSlug(data.slug, `${field}.slug`)
  const { difficulty } = data
  if (difficulty !== 'easy' && difficulty !== 'medium' && difficulty !== 'hard')
    protocol(`${field}.difficulty`)
  const source = `https://leetcode.com/problems/${slug}/`
  if (data.source_url !== source) protocol(`${field}.source_url`)
  return {
    slug,
    number: text(data.number, `${field}.number`),
    title: text(data.title, `${field}.title`),
    difficulty,
    tags: array(data.tags, text, `${field}.tags`),
    source_url: source,
  }
}

function leetCodeBatchItem(value: unknown, field: string): LeetCodeBatchItem {
  const data = record(value, field)
  const { status } = data
  if (
    status !== 'pending' &&
    status !== 'imported' &&
    status !== 'duplicate' &&
    status !== 'failed'
  )
    protocol(`${field}.status`)
  const item: LeetCodeBatchItem = {
    slug: leetCodeSlug(data.slug, `${field}.slug`),
    status,
  }
  if (status !== 'failed') return item
  return {
    ...item,
    error: text(data.error, `${field}.error`),
    retryable: boolean(data.retryable, `${field}.retryable`),
  }
}

function codeforcesKey(value: unknown, field: string): string {
  const key = text(value, field)
  if (!/^[1-9][0-9]{0,8}_[A-Z][A-Z0-9]{0,9}$/.test(key)) protocol(field)
  return key
}

function codeforcesCandidate(
  value: unknown,
  field: string,
): CodeforcesCandidate {
  const data = record(value, field)
  const key = codeforcesKey(data.key, `${field}.key`)
  const source = `https://codeforces.com/problemset/problem/${key.replace('_', '/')}`
  if (data.source_url !== source) protocol(`${field}.source_url`)
  return {
    key,
    title: text(data.title, `${field}.title`),
    rating: nullableNumber(data.rating, `${field}.rating`),
    tags: array(data.tags, text, `${field}.tags`),
    source_url: source,
  }
}

function codeforcesBatchItem(
  value: unknown,
  field: string,
): CodeforcesBatchItem {
  const data = record(value, field)
  const key = codeforcesKey(data.key, `${field}.key`)
  const { status } = data
  if (
    status !== 'pending' &&
    status !== 'imported' &&
    status !== 'duplicate' &&
    status !== 'failed'
  )
    protocol(`${field}.status`)
  if (status !== 'failed') return { key, status }
  return {
    key,
    status,
    error: text(data.error, `${field}.error`),
    retryable: boolean(data.retryable, `${field}.retryable`),
  }
}

function importProgress(value: unknown): ImportJobProgress {
  const data = record(value, 'import-job')
  const status = text(data.status, 'import-job.status')
  // percentage 是浮点（processed/total*100 真除法），不能走整数校验
  const percentage = data.percentage
  if (
    typeof percentage !== 'number' ||
    !Number.isFinite(percentage) ||
    percentage < 0 ||
    percentage > 100
  )
    protocol('import-job.percentage')
  let result: ImportValidation | null = null
  let batch: LeetCodeBatchResult | undefined
  let codeforcesBatch: CodeforcesBatchResult | undefined
  let failureDetail: string | null = null
  if (data.result !== null && data.result !== undefined) {
    const report = record(data.result, 'import-job.result')
    if (report.kind === 'leetcode') {
      batch = {
        items: array(
          report.items,
          leetCodeBatchItem,
          'import-job.result.items',
        ),
        imported: count(report.imported, 'import-job.result.imported'),
        duplicates: count(report.duplicates, 'import-job.result.duplicates'),
        failed: count(report.failed, 'import-job.result.failed'),
      }
    }
    if (report.kind === 'codeforces') {
      codeforcesBatch = {
        items: array(
          report.items,
          codeforcesBatchItem,
          'import-job.result.items',
        ),
        imported: count(report.imported, 'import-job.result.imported'),
        duplicates: count(report.duplicates, 'import-job.result.duplicates'),
        failed: count(report.failed, 'import-job.result.failed'),
      }
    }
    if (status === 'completed' && !batch && !codeforcesBatch) {
      result = validation(data.result)
    } else if (status === 'failed') {
      // 失败终态的 result 是 {status_code, detail}；detail 也可能是
      // {message, errors} 字典（bad(...) 全部无效时），字符串才透传
      const failure = report
      if (typeof failure.detail === 'string') {
        failureDetail = text(failure.detail, 'import-job.result.detail', true)
      } else if (
        typeof failure.detail === 'object' &&
        failure.detail !== null &&
        typeof (failure.detail as Record<string, unknown>).message === 'string'
      ) {
        failureDetail = text(
          (failure.detail as Record<string, unknown>).message,
          'import-job.result.detail.message',
          true,
        )
      }
    }
  }
  return {
    job_id: text(data.job_id, 'import-job.job_id'),
    status,
    processed: count(data.processed, 'import-job.processed'),
    total: count(data.total, 'import-job.total'),
    percentage,
    result,
    ...(batch ? { batch } : {}),
    ...(codeforcesBatch ? { codeforcesBatch } : {}),
    failureDetail,
  }
}

function historyItem(value: unknown, field: string): ProblemHistoryItem {
  const data = record(value, field)
  return {
    problem_id: text(data.problem_id, `${field}.problem_id`),
    strategy: text(data.strategy, `${field}.strategy`),
    status: text(data.status, `${field}.status`),
    iterations: nullableNumber(data.iterations, `${field}.iterations`),
    tokens: nullableNumber(data.tokens, `${field}.tokens`),
    execution_time: nullableFloat(
      data.execution_time,
      `${field}.execution_time`,
    ),
    run_id:
      data.run_id === null || data.run_id === undefined
        ? null
        : text(data.run_id, `${field}.run_id`),
  }
}

// 导入管道（create_job）只接受 .json/.csv；YAML 仅存在于解析层，不走导入
const ALLOWED_SUFFIXES = ['.json', '.csv']
export const DIRECT_IMPORT_MAX_BYTES = 5 * 1024 * 1024

const governance = '/problems/governance'

function duplicateProblem(value: unknown, field: string): DuplicateProblem {
  const data = record(value, field)
  return {
    ...data,
    problem_id: text(data.problem_id, field + '.problem_id'),
    title: text(data.title, field + '.title', true),
  }
}

function readDeduplication(value: unknown): DeduplicationPreview {
  const data = record(value, 'deduplication')
  return {
    preview_token: text(data.preview_token, 'preview_token'),
    groups: array(
      data.groups,
      (value, path) => {
        const group = record(value, path)
        const problems = array(
          group.problems,
          duplicateProblem,
          path + '.problems',
        )
        const recommended = text(
          group.recommended_primary_id,
          path + '.recommended_primary_id',
        )
        const variants = record(group.merges, path + '.merges')
        const merges = Object.fromEntries(
          Object.entries(variants).map(([id, value]) => [
            id,
            duplicateProblem(value, path + '.merges.' + id),
          ]),
        )
        const ids = new Set(problems.map((p) => p.problem_id))
        if (
          ids.size < 2 ||
          ids.size !== problems.length ||
          !ids.has(recommended) ||
          Object.keys(merges).length !== ids.size ||
          [...ids].some(
            (id) => !Object.hasOwn(merges, id) || merges[id].problem_id !== id,
          )
        )
          protocol(path)
        return {
          group_id: text(group.group_id, path + '.group_id'),
          recommended_primary_id: recommended,
          problems,
          merges,
          matches: array(
            group.matches,
            (value, path) => {
              const match = record(value, path)
              const similarity = nullableFloat(
                match.similarity,
                path + '.similarity',
              )
              const left_id = text(match.left_id, path + '.left_id')
              const right_id = text(match.right_id, path + '.right_id')
              if (
                (similarity !== null && similarity > 1) ||
                !ids.has(left_id) ||
                !ids.has(right_id) ||
                left_id === right_id
              )
                protocol(path)
              return {
                left_id,
                right_id,
                similarity,
                fingerprint: boolean(match.fingerprint, path + '.fingerprint'),
              }
            },
            path + '.matches',
          ),
        }
      },
      'groups',
    ),
  }
}

function readGovernancePreview(value: unknown): GovernancePreview {
  const data = record(value, 'preview')
  return {
    preview_token: text(data.preview_token, 'preview.preview_token'),
    problems: array(
      data.problems,
      (item, field) => {
        const row = record(item, field)
        return {
          problem_id: text(row.problem_id, field + '.problem_id'),
          title: text(row.title, field + '.title', true),
          original_tags: array(
            row.original_tags,
            (tag, path) => text(tag, path, true),
            field + '.original_tags',
          ),
          standard_tags: array(
            row.standard_tags,
            text,
            field + '.standard_tags',
          ),
          suggestions: array(
            row.suggestions,
            (value, path) => {
              const suggestion = record(value, path)
              const confidence = nullableFloat(
                suggestion.confidence,
                path + '.confidence',
              )
              if (confidence === null || confidence > 1)
                protocol(path + '.confidence')
              return {
                tag: text(suggestion.tag, path + '.tag'),
                confidence,
                matched_keywords: array(
                  suggestion.matched_keywords,
                  text,
                  path + '.matched_keywords',
                ),
              }
            },
            field + '.suggestions',
          ),
          original_difficulty: text(
            row.original_difficulty,
            field + '.original_difficulty',
          ),
          suggested_difficulty: text(
            row.suggested_difficulty,
            field + '.suggested_difficulty',
          ),
          sample_count: count(row.sample_count, field + '.sample_count'),
          pass_rate: nullableFloat(row.pass_rate, field + '.pass_rate'),
        }
      },
      'preview.problems',
    ),
  }
}

function readDatasetVersion(value: unknown, field = 'version'): DatasetVersion {
  const data = record(value, field)
  return {
    id: text(data.id, field + '.id'),
    name: text(data.name, field + '.name'),
    problem_count: count(data.problem_count, field + '.problem_count'),
  }
}

function readDatasetVersionDetail(value: unknown): DatasetVersionDetail {
  const data = record(value, 'version')
  return {
    ...readDatasetVersion(data),
    problems: array(
      data.problems,
      (item, field) => {
        const problem = record(item, field)
        return {
          problem_id: text(problem.problem_id, field + '.problem_id'),
          title: text(problem.title, field + '.title', true),
          difficulty: text(problem.difficulty, field + '.difficulty'),
          tags: array(
            problem.tags,
            (tag, path) => text(tag, path, true),
            field + '.tags',
          ),
          ...(problem.merged_from === undefined
            ? {}
            : {
                merged_from: array(
                  problem.merged_from,
                  text,
                  field + '.merged_from',
                ),
              }),
        }
      },
      'version.problems',
    ),
  }
}

// 注入 useAuthStore 提供的同一已解包实例，沿用 Cookie、CSRF 和共享刷新。
export function createProblemClient(http: AxiosInstance): ProblemClient {
  async function get<T>(
    url: string,
    read: (value: unknown) => T,
    params?: unknown,
    signal?: AbortSignal,
    timeout = 10_000,
  ): Promise<T> {
    return read(
      await http.get<unknown, unknown>(url, { params, signal, timeout }),
    )
  }
  return {
    previewDeduplication: async (request, signal) =>
      readDeduplication(
        await http.post<unknown, unknown>(
          governance + '/deduplication/preview',
          request,
          { signal, timeout: 120_000 },
        ),
      ),
    saveDeduplication: async (request) =>
      readDatasetVersion(
        await http.post<unknown, unknown>(
          governance + '/deduplication/versions',
          request,
          { timeout: 120_000 },
        ),
      ),
    previewGovernance: async (request, signal) =>
      readGovernancePreview(
        await http.post<unknown, unknown>(governance + '/preview', request, {
          signal,
          timeout: 20_000,
        }),
      ),
    saveDatasetVersion: async (request) =>
      readDatasetVersion(
        await http.post<unknown, unknown>(governance + '/versions', request, {
          timeout: 20_000,
        }),
      ),
    datasetVersions: (signal) =>
      get(
        governance + '/versions',
        (value) => array(value, readDatasetVersion, 'versions'),
        undefined,
        signal,
      ),
    datasetVersion: (id, signal) =>
      get(
        governance + '/versions/' + encodeURIComponent(id),
        readDatasetVersionDetail,
        undefined,
        signal,
      ),
    exportDatasetVersion: async (id, kind, signal) => {
      try {
        return await http.get<unknown, Blob>(
          `${governance}/versions/${encodeURIComponent(id)}/${kind === 'report' ? 'report' : 'export'}`,
          { responseType: 'blob', signal, timeout: 60_000 },
        )
      } catch (error) {
        if (error instanceof ApiClientError) {
          if (error.status === 404)
            throw new ApiClientError('题集版本不存在或已清理', 404)
          if (error.status === 409)
            throw new ApiClientError('此版本没有可追溯的历史变更报告', 409)
        }
        throw error
      }
    },
    options: async (signal) =>
      get('/evaluation-options', optionsMeta, undefined, signal),
    problems: (query, signal) =>
      get(
        '/evaluation-options/problems',
        (value) => page(value, problemOption, 'problems'),
        { source: query.source, limit: query.limit, offset: query.offset },
        signal,
      ),
    uploadFile: async (file) => {
      const form = new FormData()
      form.append('file', file)
      const data = await http.post<unknown, unknown>('/files/upload', form, {
        timeout: 120_000,
      })
      return uploadedFile(data)
    },
    directImport: async (file, mode) => {
      const form = new FormData()
      form.append('file', file)
      form.append('mode', mode)
      form.append('validate', 'true')
      const data = await http.post<unknown, unknown>('/problems/upload', form, {
        timeout: 120_000,
      })
      return directImportResult(data)
    },
    importLeetCode: async (url) => {
      const data = record(
        await http.post<unknown, unknown>(
          '/problems/import/leetcode',
          { url },
          { timeout: 20_000 },
        ),
        'leetcode-import',
      )
      return {
        problem_id: text(data.problem_id, 'leetcode-import.problem_id'),
        imported: boolean(data.imported, 'leetcode-import.imported'),
      }
    },
    previewLeetCode: async (filters) =>
      array(
        await http.post<unknown, unknown>(
          '/problems/import/leetcode/preview',
          filters,
          {
            timeout: 20_000,
          },
        ),
        leetCodeCandidate,
        'leetcode-preview',
      ),
    previewLiveCodeBench: async (file, filters) => {
      const form = new FormData()
      form.append('file', file)
      for (const [key, value] of Object.entries(filters)) {
        if (value !== undefined) form.append(key, String(value))
      }
      return readLiveCodeBenchPreview(
        await http.post<unknown, unknown>(
          '/problems/import/livecodebench/preview',
          form,
          { timeout: 120_000 },
        ),
      )
    },
    startLeetCodeBatch: async (slugs) =>
      importStarted(
        await http.post<unknown, unknown>(
          '/problems/import/leetcode/batch',
          { slugs },
          { timeout: 20_000 },
        ),
      ),
    retryLeetCodeBatch: async (jobId, slugs) =>
      importStarted(
        await http.post<unknown, unknown>(
          `/problems/import/leetcode/batch/${encodeURIComponent(jobId)}/retry`,
          { slugs },
          { timeout: 20_000 },
        ),
      ),
    previewCodeforces: async (filters) =>
      array(
        await http.post<unknown, unknown>(
          '/problems/import/codeforces/preview',
          filters,
          { timeout: 20_000 },
        ),
        codeforcesCandidate,
        'codeforces-preview',
      ),
    startCodeforcesBatch: async (keys) =>
      importStarted(
        await http.post<unknown, unknown>(
          '/problems/import/codeforces/batch',
          { keys },
          { timeout: 20_000 },
        ),
      ),
    retryCodeforcesBatch: async (jobId, keys) =>
      importStarted(
        await http.post<unknown, unknown>(
          `/problems/import/codeforces/batch/${encodeURIComponent(jobId)}/retry`,
          { keys },
          { timeout: 20_000 },
        ),
      ),
    personalProblem: (problemId, signal) =>
      get(
        `/problems/personal/${encodeURIComponent(problemId)}`,
        personalProblem,
        undefined,
        signal,
      ),
    startImport: async (fileId, mode) => {
      const data = await http.post<unknown, unknown>(
        '/problems/import',
        { file_id: fileId, mode },
        { timeout: 20_000 },
      )
      return importStarted(data)
    },
    importJob: async (jobId, signal) =>
      get(
        `/imports/${encodeURIComponent(jobId)}`,
        importProgress,
        undefined,
        signal,
      ),
    problemHistory: async (problemId, query, signal) =>
      get(
        `/results/problems/${encodeURIComponent(problemId)}`,
        (value) => page(value, historyItem, 'history'),
        { limit: query.limit, offset: query.offset },
        signal,
      ),
    exportLibrary: (format) =>
      http.get<unknown, Blob>('/problems/export', {
        params: { format },
        responseType: 'blob',
        timeout: 60_000,
      }),
  }
}

export function validateImportFile(file: {
  name: string
  size: number
}): string | null {
  const lower = file.name.toLowerCase()
  if (!ALLOWED_SUFFIXES.some((suffix) => lower.endsWith(suffix)))
    return `仅支持 ${ALLOWED_SUFFIXES.join(' / ')} 格式`
  if (file.size <= 0) return '文件不能为空'
  return null
}
