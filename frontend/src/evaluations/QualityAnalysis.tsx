import { useTranslation } from 'react-i18next'
import { t } from '../i18n/core.ts'
import type { QualityAnalysis as Analysis, QualityScores } from './types.ts'
import { metricLabel } from './presentation.ts'

const messages: Record<string, string> = {
  disabled: '未开启质量分析',
  available: '质量分析可用',
  partial: '部分质量指标可用',
  partial_metrics: '部分维度缺少工具或有效样本',
  failed: '质量分析失败',
  analysis_failed: '质量分析失败',
  unavailable: '质量数据不可用',
  not_recorded: '未保存质量数据',
  no_code: '没有可分析的代码',
  no_quality_data: '没有有效质量指标',
  insufficient_rounds: '没有相邻可比较轮次，暂无演化数据',
  evolution_disabled: '未开启演化分析',
  time_score_unavailable: '时间复杂度指标不可用',
  memory_score_unavailable: '内存采样不可用',
  readability_score_unavailable: '可读性指标不可用',
  style_score_unavailable: '样式指标不可用',
  analysis_errors: '部分分析发生错误',
}
function reason(code: string): string {
  return t(messages[code] ?? '质量数据不可用')
}
function Scores({ metrics }: { metrics: QualityScores | null }) {
  if (!metrics) return <p>{t('没有有效质量指标')}</p>
  return (
    <dl>
      {(
        [
          ['综合质量分', metrics.overall_score],
          ['时间复杂度评分', metrics.time_score],
          ['内存评分', metrics.memory_score],
          ['内存峰值（字节）', metrics.peak_memory_bytes],
          ['可读性评分', metrics.readability_score],
          ['样式评分', metrics.style_score],
        ] as const
      ).map(([label, value]) => (
        <div key={label}>
          <dt>{t(label)}</dt>
          <dd>{metricLabel(value)}</dd>
        </div>
      ))}
      <dt>{t('静态复杂度估计')}</dt>
      <dd>{metrics.static_complexity ?? t('暂无数据')}</dd>
    </dl>
  )
}
export function QualityAnalysis({ analysis }: { analysis?: Analysis }) {
  useTranslation()
  if (!analysis) return <span>{t('未保存质量数据')}</span>
  return (
    <details>
      <summary>
        {reason(analysis.status)}
        {analysis.metrics?.overall_score != null &&
          ` · ${metricLabel(analysis.metrics.overall_score)}`}
      </summary>
      {analysis.reason && <p>{reason(analysis.reason)}</p>}
      <Scores metrics={analysis.metrics} />
      <p>
        {t(
          '复杂度为静态估计；内存为沙箱内公开用例的 Python 分配峰值，并非进程 RSS。',
        )}
      </p>
      {analysis.notes.map((note) => (
        <p key={note}>{reason(note)}</p>
      ))}
      {analysis.iterations.map((item) => (
        <details key={item.iteration}>
          <summary>
            {t('第 {{iteration}} 轮', { iteration: item.iteration })} ·{' '}
            {metricLabel(item.metrics?.overall_score ?? null)}
          </summary>
          <Scores metrics={item.metrics} />
        </details>
      ))}
      {analysis.evolution.available ? (
        <>
          <p>{t('演化分析可用')}</p>
          {!analysis.evolution.drops.length && (
            <p>{t('未检测到显著质量下降')}</p>
          )}
          {analysis.evolution.drops.map((drop, index) => (
            <p key={index}>
              {t('第 {{iteration}} 轮', { iteration: drop.iteration })} ·{' '}
              {t(
                (
                  {
                    overall_score: '综合质量分',
                    time_complexity: '时间复杂度评分',
                    space_complexity: '内存评分',
                    readability: '可读性评分',
                    style_consistency: '样式评分',
                  } as Record<string, string>
                )[drop.metric] ?? '质量数据不可用',
              )}
              ：{metricLabel(drop.previous)} → {metricLabel(drop.current)}
            </p>
          ))}
        </>
      ) : (
        <p>{reason(analysis.evolution.reason ?? 'insufficient_rounds')}</p>
      )}
    </details>
  )
}
