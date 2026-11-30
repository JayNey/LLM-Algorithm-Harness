import { Alert, Button, Checkbox, Input, InputNumber, Space } from 'antd'
import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ApiClientError } from '@/auth/http.ts'
import { useAuthStore } from '@/store/auth.ts'
import { t } from '@/i18n/core.ts'
import type {
  CodeforcesBatchItem,
  CodeforcesCandidate,
  ProblemClient,
} from '@/problems/types.ts'

export type CodeforcesOutcome = CodeforcesBatchItem & { jobId: string }

const failures: Record<string, string> = {
  unavailable: 'Codeforces 题目不存在或无法公开访问。',
  timeout: 'Codeforces 请求超时，请重试。',
  rate_limit: 'Codeforces 请求触发限流，请稍后重试。',
  upstream: '暂时无法连接 Codeforces，请稍后重试。',
  conversion: 'Codeforces 题目转换失败，需人工检查。',
  library_limit: '个人题库已达到容量上限。',
}

function codeforcesError(cause: unknown): string {
  const status = cause instanceof ApiClientError ? cause.status : null
  return status === 408
    ? failures.timeout
    : status === 429
      ? failures.rate_limit
      : status === 400 || status === 422
        ? '请检查 Codeforces 筛选条件或选中题目。'
        : failures.upstream
}

export function CodeforcesBatchImport({
  client,
  blocked,
  submitting,
  submitError,
  outcomes,
  onSubmit,
}: {
  client: ProblemClient
  blocked: boolean
  submitting: boolean
  submitError: string | null
  outcomes: CodeforcesOutcome[]
  onSubmit: (keys: string[], retryJobId?: string) => void
}) {
  useTranslation()
  const id = useId()
  const [contest, setContest] = useState<number | null>(null)
  const [minRating, setMinRating] = useState<number | null>(null)
  const [maxRating, setMaxRating] = useState<number | null>(null)
  const [limit, setLimit] = useState<number | null>(20)
  const [tagInput, setTagInput] = useState('')
  const [previewing, setPreviewing] = useState(false)
  const [candidates, setCandidates] = useState<CodeforcesCandidate[] | null>(
    null,
  )
  const [selected, setSelected] = useState<string[]>([])
  const [error, setError] = useState<string | null>(null)
  const validInteger = (value: number | null, min: number, max: number) =>
    value === null || (Number.isInteger(value) && value >= min && value <= max)
  const valid =
    limit !== null &&
    validInteger(limit, 1, 50) &&
    validInteger(contest, 1, 999999999) &&
    validInteger(minRating, 0, 10000) &&
    validInteger(maxRating, 0, 10000) &&
    (minRating === null || maxRating === null || minRating <= maxRating)
  const failed = outcomes.filter((item) => item.status === 'failed')

  function clearPreview() {
    setCandidates(null)
    setSelected([])
    setError(null)
  }

  async function preview() {
    if (previewing || !valid || limit === null) return
    const tags = tagInput
      .split(/[,，]/)
      .map((tag) => tag.trim().toLowerCase())
      .filter(Boolean)
    if (
      tags.length > 10 ||
      tags.some((tag) => !/^[a-z0-9*][a-z0-9 *-]{0,79}$/.test(tag))
    ) {
      setError('请输入最多 10 个 Codeforces 英文标签，用逗号分隔。')
      return
    }
    const owner = useAuthStore.getState().session?.marker
    clearPreview()
    setPreviewing(true)
    try {
      const result = await client.previewCodeforces({
        contest,
        min_rating: minRating,
        max_rating: maxRating,
        tags,
        limit,
      })
      if (useAuthStore.getState().session?.marker === owner)
        setCandidates(result)
    } catch (cause) {
      if (useAuthStore.getState().session?.marker === owner)
        setError(codeforcesError(cause))
    } finally {
      setPreviewing(false)
    }
  }

  return (
    <section aria-labelledby={`${id}-heading`}>
      <h4 id={`${id}-heading`}>{t('从 Codeforces 筛选并导入')}</h4>
      <p>{t('标签任一匹配；其他筛选条件取交集。每批最多 50 题。')}</p>
      <p>
        {t('仅导入公开题面与样例；公开样例不代表独立隐藏测试或正式评测覆盖。')}
      </p>
      <p>{t('确认后追加到个人题库；按题目 ID 跳过已有记录，不覆盖原题。')}</p>
      <form
        onSubmit={(event) => {
          event.preventDefault()
          void preview()
        }}
      >
        <Space wrap align="end">
          {(
            [
              [
                'contest',
                'Codeforces 比赛号',
                contest,
                setContest,
                1,
                999999999,
              ],
              ['min-rating', '最低 rating', minRating, setMinRating, 0, 10000],
              ['max-rating', '最高 rating', maxRating, setMaxRating, 0, 10000],
              ['limit', 'Codeforces 数量上限（1–50）', limit, setLimit, 1, 50],
            ] as const
          ).map(([field, label, value, update, min, max]) => (
            <div key={field}>
              <label htmlFor={`${id}-${field}`}>{t(label)}</label>
              <br />
              <InputNumber
                id={`${id}-${field}`}
                min={min}
                max={max}
                precision={0}
                value={value}
                disabled={previewing}
                onChange={(next) => {
                  update(next)
                  clearPreview()
                }}
              />
            </div>
          ))}
          <div>
            <label htmlFor={`${id}-tags`}>
              {t('Codeforces 标签（逗号分隔）')}
            </label>
            <Input
              id={`${id}-tags`}
              value={tagInput}
              disabled={previewing}
              placeholder="dp, binary search"
              maxLength={810}
              onChange={(event) => {
                setTagInput(event.target.value)
                clearPreview()
              }}
            />
          </div>
          <Button htmlType="submit" loading={previewing} disabled={!valid}>
            {t('预览 Codeforces 公开题目')}
          </Button>
        </Space>
      </form>
      {!valid && (
        <Alert
          role="alert"
          type="error"
          title={t('请检查 Codeforces 筛选条件或选中题目。')}
        />
      )}
      {error && <Alert role="alert" type="error" title={t(error)} />}
      {submitError && (
        <Alert role="alert" type="error" title={t(submitError)} />
      )}
      {candidates?.length === 0 && (
        <p role="status">{t('没有符合条件的公开题目。')}</p>
      )}
      {!!candidates?.length && (
        <div aria-label={t('Codeforces 候选题目')}>
          <Checkbox
            checked={selected.length === candidates.length}
            indeterminate={
              selected.length > 0 && selected.length < candidates.length
            }
            onChange={(event) =>
              setSelected(
                event.target.checked ? candidates.map(({ key }) => key) : [],
              )
            }
          >
            {t('全选候选题')}
          </Checkbox>
          <ul style={{ maxHeight: 320, overflowY: 'auto' }}>
            {candidates.map((candidate) => (
              <li key={candidate.key}>
                <Space wrap>
                  <Checkbox
                    checked={selected.includes(candidate.key)}
                    onChange={(event) =>
                      setSelected((current) =>
                        event.target.checked
                          ? [...current, candidate.key]
                          : current.filter((key) => key !== candidate.key),
                      )
                    }
                  >
                    {candidate.key} · {candidate.title}
                  </Checkbox>
                  <span>rating: {candidate.rating ?? t('未记录')}</span>
                  <span>{candidate.tags.join(' · ')}</span>
                  <a
                    href={candidate.source_url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    {t('在 Codeforces 查看原题')}
                  </a>
                </Space>
              </li>
            ))}
          </ul>
          <Button
            type="primary"
            loading={submitting}
            disabled={blocked || selected.length === 0}
            onClick={() => onSubmit(selected)}
          >
            {t('确认导入 {{count}} 道题', { count: selected.length })}
          </Button>
        </div>
      )}
      {outcomes.length > 0 && (
        <div aria-label={t('Codeforces 批量导入结果')}>
          <p role="status">
            {t(
              '成功 {{imported}} · 跳过重复 {{duplicates}} · 失败 {{failed}}',
              {
                imported: outcomes.filter((item) => item.status === 'imported')
                  .length,
                duplicates: outcomes.filter(
                  (item) => item.status === 'duplicate',
                ).length,
                failed: failed.length,
              },
            )}
          </p>
          <ul>
            {outcomes.map((item) => (
              <li key={item.key}>
                <Space wrap>
                  <a
                    href={`https://codeforces.com/problemset/problem/${item.key.replace('_', '/')}`}
                    target="_blank"
                    rel="noreferrer"
                  >
                    {item.key}
                  </a>
                  <span>
                    {t(
                      item.status === 'failed'
                        ? (failures[item.error ?? ''] ?? '导入失败，请重试')
                        : item.status === 'duplicate'
                          ? '题目已存在，已跳过。'
                          : '题目已导入个人题库。',
                    )}
                  </span>
                  {item.status === 'failed' && item.retryable && (
                    <Button
                      size="small"
                      disabled={blocked}
                      onClick={() => onSubmit([item.key], item.jobId)}
                    >
                      {t('重试这道题')}
                    </Button>
                  )}
                </Space>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  )
}
