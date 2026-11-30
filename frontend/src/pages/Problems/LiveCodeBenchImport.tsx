import { Alert, Button, Input, Select, Upload } from 'antd'
import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { t } from '../../i18n/core.ts'
import { difficultyLabel } from '../../problems/presentation.ts'
import type {
  LiveCodeBenchFilters,
  LiveCodeBenchPreview,
} from '../../problems/types.ts'

export function LiveCodeBenchFilterSummary({
  filters,
}: {
  filters: LiveCodeBenchPreview['filters']
}) {
  useTranslation()
  return (
    <p>
      {t('日期 {{start}} 至 {{end}} · 难度 {{difficulty}} · 数量 {{limit}}', {
        start: filters.start_date ?? t('不限'),
        end: filters.end_date ?? t('不限'),
        difficulty: filters.difficulty
          ? difficultyLabel(filters.difficulty)
          : t('全部难度'),
        limit: filters.limit ?? t('不限'),
      })}
    </p>
  )
}

export function LiveCodeBenchImport({
  blocked,
  onPreview,
  onConfirm,
}: {
  blocked: boolean
  onPreview: (
    file: File,
    filters: LiveCodeBenchFilters,
  ) => Promise<LiveCodeBenchPreview>
  onConfirm: (fileId: string) => void
}) {
  useTranslation()
  const [file, setFile] = useState<File | null>(null)
  const [release, setRelease] = useState('release_v6')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [difficulty, setDifficulty] =
    useState<LiveCodeBenchFilters['difficulty']>()
  const [limit, setLimit] = useState('')
  const [preview, setPreview] = useState<LiveCodeBenchPreview | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const lock = useRef(false)
  const invalidate = () => {
    setPreview(null)
    setError(null)
  }
  const validDate = (value: string) =>
    !value ||
    (/^\d{4}-\d{2}-\d{2}$/.test(value) &&
      Number.isFinite(new Date(value).getTime()) &&
      new Date(value).toISOString().slice(0, 10) === value)
  async function submit() {
    if (blocked || lock.current || !file) return
    invalidate()
    if (!/\.(json|jsonl)$/i.test(file.name)) {
      setError(t('LiveCodeBench 仅支持 JSON / JSONL 缓存。'))
      return
    }
    if (file.size > 100 * 1024 * 1024) {
      setError(t('LiveCodeBench 缓存不能超过 100MiB。'))
      return
    }
    if (!validDate(start) || !validDate(end) || (start && end && start > end)) {
      setError(t('请输入有效起止日期，开始日期不能晚于结束日期。'))
      return
    }
    if (
      limit &&
      (!/^\d+$/.test(limit) || Number(limit) < 1 || Number(limit) > 100000)
    ) {
      setError(t('数量上限须为 1–100000 的整数。'))
      return
    }
    lock.current = true
    setBusy(true)
    try {
      setPreview(
        await onPreview(file, {
          release,
          ...(start && { start_date: start }),
          ...(end && { end_date: end }),
          ...(difficulty && { difficulty }),
          ...(limit && { limit: Number(limit) }),
        }),
      )
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : t('预览失败，请重试。'))
    } finally {
      lock.current = false
      setBusy(false)
    }
  }
  return (
    <section aria-label={t('LiveCodeBench 原始缓存导入')}>
      <h4>{t('LiveCodeBench 原始缓存导入')}</h4>
      <p>
        {t(
          '上传 JSON / JSONL 原始缓存，预览不会修改题库；确认后追加并跳过重复题目。',
        )}
      </p>
      <Upload
        accept=".json,.jsonl"
        maxCount={1}
        disabled={blocked || busy}
        beforeUpload={(selected: File) => {
          invalidate()
          setFile(selected)
          return false
        }}
        onRemove={() => {
          invalidate()
          setFile(null)
        }}
        fileList={
          file ? [{ uid: '-lcb', name: file.name, status: 'done' }] : []
        }
      >
        <Button disabled={blocked || busy}>
          {t('选择 LiveCodeBench 缓存')}
        </Button>
      </Upload>
      <fieldset
        disabled={blocked || busy}
        style={{
          border: 0,
          padding: 0,
          display: 'grid',
          gap: 12,
          margin: '12px 0',
        }}
      >
        <label>
          {t('LiveCodeBench 版本')}
          <Select
            aria-label={t('LiveCodeBench 版本')}
            value={release}
            disabled={blocked || busy}
            style={{ width: '100%' }}
            options={Array.from({ length: 6 }, (_, i) => ({
              value: `release_v${i + 1}`,
              label: `release_v${i + 1}`,
            }))}
            onChange={(value: string) => {
              invalidate()
              setRelease(value)
            }}
          />
        </label>
        <label>
          {t('开始日期')}
          <Input
            aria-label={t('LiveCodeBench 开始日期')}
            type="date"
            value={start}
            onChange={(e) => {
              invalidate()
              setStart(e.target.value)
            }}
          />
        </label>
        <label>
          {t('结束日期')}
          <Input
            aria-label={t('LiveCodeBench 结束日期')}
            type="date"
            value={end}
            onChange={(e) => {
              invalidate()
              setEnd(e.target.value)
            }}
          />
        </label>
        <label>
          {t('难度')}
          <Select
            aria-label={t('LiveCodeBench 难度')}
            value={difficulty ?? ''}
            disabled={blocked || busy}
            style={{ width: '100%' }}
            options={[
              { value: '', label: t('全部难度') },
              ...(['easy', 'medium', 'hard'] as const).map((value) => ({
                value,
                label: difficultyLabel(value),
              })),
            ]}
            onChange={(
              value: '' | NonNullable<LiveCodeBenchFilters['difficulty']>,
            ) => {
              invalidate()
              setDifficulty(value === '' ? undefined : value)
            }}
          />
        </label>
        <label>
          {t('数量上限')}
          <Input
            aria-label={t('LiveCodeBench 数量上限')}
            inputMode="numeric"
            value={limit}
            onChange={(e) => {
              invalidate()
              setLimit(e.target.value)
            }}
          />
        </label>
      </fieldset>
      <Button
        disabled={!file || blocked || busy}
        loading={busy}
        onClick={() => void submit()}
      >
        {t('预览 LiveCodeBench')}
      </Button>
      {error && <Alert role="alert" type="error" title={error} />}
      {preview && (
        <div role="status" aria-label={t('LiveCodeBench 预览结果')}>
          <p>
            {preview.source_version} · SHA-256:{' '}
            <code style={{ overflowWrap: 'anywhere' }}>
              {preview.content_sha256}
            </code>
          </p>
          <p>
            {t(
              '原始 {{total}} 条 · 选中 {{selected}} 条 · 无效 {{invalid}} 条',
              {
                total: preview.total,
                selected: preview.selected,
                invalid: preview.invalid,
              },
            )}
          </p>
          <LiveCodeBenchFilterSummary filters={preview.filters} />
          {preview.selected === 0 && (
            <Alert
              type="info"
              title={t('没有可导入题目，请检查筛选条件和坏记录。')}
            />
          )}
          {preview.errors.length > 0 && (
            <ul>
              {preview.errors.map((error) => (
                <li key={error.index}>
                  {t('第 {{index}} 条记录无效', { index: error.index + 1 })}
                </li>
              ))}
            </ul>
          )}
          {preview.errors_truncated && (
            <p>{t('错误过多，仅显示前 200 条。')}</p>
          )}
          <ul>
            {preview.problems.map((p) => (
              <li key={p.problem_id}>
                <strong>{p.title}</strong> · {p.problem_id} ·{' '}
                {difficultyLabel(p.difficulty)} · {p.input_output_mode}
                {p.needs_manual_completion && (
                  <p>{t('部分测试或入口需人工补全。')}</p>
                )}
                {p.manual_completion_notes.map((note, i) => (
                  <p key={i}>{note}</p>
                ))}
              </li>
            ))}
          </ul>
          <Button
            type="primary"
            disabled={blocked || busy || !preview.file_id}
            onClick={() => {
              if (preview.file_id) onConfirm(preview.file_id)
            }}
          >
            {t('确认导入 LiveCodeBench')}
          </Button>
        </div>
      )}
    </section>
  )
}
