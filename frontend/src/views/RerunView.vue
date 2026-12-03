<template>
  <section class="page" data-testid="rerun-page">
    <header class="page-head">
      <div>
        <h2>补跑结果联</h2>
        <p class="page-desc">
          打开已开始的分类任务，逐案核对哪些案例已有模型结果、哪些需要再送一次；
          已交付预测保留原类别、版本与案例归属，不重复计算。
        </p>
      </div>
      <div class="page-actions">
        <label class="filter-item">
          <span>选择批次</span>
          <select v-model.number="batchId" data-testid="batch-select" @change="reload">
            <option v-for="batch in batches" :key="String(batch.id)" :value="Number(batch.id)">
              {{ batch['登记编号'] }}｜{{ batch['任务名称'] }}
            </option>
          </select>
        </label>
      </div>
    </header>

    <p v-if="errorMessage" class="error-text" data-testid="rerun-error">{{ errorMessage }}</p>

    <template v-if="detail">
      <div class="stat-row" data-testid="rerun-summary">
        <article v-for="item in summaryCards" :key="item.label" class="stat-card">
          <span class="stat-label">{{ item.label }}</span>
          <strong class="stat-value" :class="item.tone">{{ item.value }}</strong>
        </article>
      </div>

      <p class="status-legend">
        <span class="legend-item">批次状态：{{ detail.batch.status }}｜{{ detail.batch['完成状态'] }}</span>
      </p>

      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th class="col-check">
                <input
                  type="checkbox"
                  data-testid="select-all"
                  :checked="allOpenSelected"
                  :disabled="openCases.length === 0"
                  @change="toggleAll"
                />
              </th>
              <th>案例编号</th>
              <th>案例描述</th>
              <th>逐案状态</th>
              <th>处理原因</th>
              <th>预测类别</th>
              <th>置信度</th>
              <th>模型版本</th>
              <th>补跑轮次</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in detail.cases"
              :key="String(row.id)"
              :data-testid="`rerun-row-${row['案例编号']}`"
              :data-status="String(row.status)"
            >
              <td>
                <input
                  v-if="isOpen(row)"
                  type="checkbox"
                  :value="String(row['案例编号'])"
                  v-model="selected"
                  :data-testid="`select-${row['案例编号']}`"
                />
                <span v-else class="muted-text">—</span>
              </td>
              <td>{{ row['案例编号'] }}</td>
              <td>{{ row['案例描述'] }}</td>
              <td><span class="status-pill" :class="statusTone(row.status)">{{ row.status }}</span></td>
              <td>{{ row['处理原因'] }}</td>
              <td>{{ row['预测类别'] || '—' }}</td>
              <td>{{ row['置信度'] === '' || row['置信度'] == null ? '—' : row['置信度'] }}</td>
              <td>{{ row['模型版本'] || '—' }}</td>
              <td>{{ row['补跑轮次'] }}</td>
              <td class="row-actions">
                <button
                  v-if="row.status === '断线未送达'"
                  class="link"
                  type="button"
                  :data-testid="`claim-${row['案例编号']}`"
                  @click="claimOne(String(row['案例编号']))"
                >
                  补领结果
                </button>
                <button
                  class="link"
                  type="button"
                  :data-testid="`trace-${row['案例编号']}`"
                  @click="openTrace(row)"
                >
                  补跑轨迹
                </button>
              </td>
            </tr>
            <tr v-if="!detail.cases.length">
              <td colspan="10" class="empty-state">该批次暂无补跑案例登记</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="bulk-bar">
        <div class="bulk-info">
          已选失败项 <strong>{{ selected.length }}</strong> 个
          <span v-if="selected.length" class="muted-text">（{{ selected.join('、') }}）</span>
        </div>
        <div class="page-actions">
          <button
            class="btn"
            type="button"
            data-testid="submit-rerun-success"
            :disabled="!selected.length || busy"
            @click="submit('success')"
          >
            补跑选中项（正常送达）
          </button>
          <button
            class="btn"
            type="button"
            data-testid="submit-rerun-drop"
            :disabled="!selected.length || busy"
            @click="submit('drop')"
          >
            模拟回包断线
          </button>
          <button
            class="btn"
            type="button"
            data-testid="submit-rerun-fail"
            :disabled="!selected.length || busy"
            @click="submit('fail')"
          >
            模拟模型失败
          </button>
          <button
            class="btn primary"
            type="button"
            data-testid="close-batch"
            :disabled="busy || batchClosed"
            @click="closeBatch"
          >
            汇总并结案
          </button>
        </div>
      </div>

      <div v-if="lastResults.length" class="table-scroll result-panel" data-testid="submit-results">
        <h3>本次提交逐案回执</h3>
        <table class="data-table">
          <thead>
            <tr><th>案例编号</th><th>是否受理</th><th>状态</th><th>模型版本</th><th>预测类别</th><th>置信度</th><th>处理原因</th></tr>
          </thead>
          <tbody>
            <tr v-for="item in lastResults" :key="item['案例编号']">
              <td>{{ item['案例编号'] }}</td>
              <td>{{ item.accepted ? '已受理' : '未受理' }}</td>
              <td>{{ item['状态'] }}</td>
              <td>{{ item['模型版本'] || '—' }}</td>
              <td>{{ item['预测类别'] || '—' }}</td>
              <td>{{ item['置信度'] === '' || item['置信度'] == null ? '—' : item['置信度'] }}</td>
              <td>{{ item['处理原因'] }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>

    <div v-if="traceCase" class="modal-backdrop" data-testid="trace-modal" @click.self="traceCase = null">
      <div class="modal">
        <h3>补跑轨迹｜{{ traceCase['案例编号'] }}</h3>
        <p class="page-desc">{{ traceCase['案例描述'] }}</p>
        <table class="data-table">
          <thead>
            <tr><th>轮次</th><th>请求编号</th><th>模型版本</th><th>受理</th><th>送达</th><th>类别/置信度</th><th>处理原因</th></tr>
          </thead>
          <tbody>
            <tr v-for="attempt in traceAttempts" :key="String(attempt['请求编号'])">
              <td>{{ attempt['轮次'] }}</td>
              <td class="mono-text">{{ attempt['请求编号'] }}</td>
              <td>{{ attempt['模型版本'] }}</td>
              <td>{{ attempt['受理状态'] }}</td>
              <td>{{ attempt['送达状态'] }}</td>
              <td>{{ attempt['预测类别'] || '—' }}<template v-if="attempt['置信度'] !== '' && attempt['置信度'] != null"> / {{ attempt['置信度'] }}</template></td>
              <td>{{ attempt['处理原因'] }}</td>
            </tr>
            <tr v-if="!traceAttempts.length"><td colspan="7" class="empty-state">暂无补跑记录</td></tr>
          </tbody>
        </table>
        <div class="page-actions modal-foot">
          <button
            v-if="traceCase.status === '断线未送达'"
            class="btn primary"
            type="button"
            data-testid="modal-claim"
            @click="claimOne(String(traceCase['案例编号']))"
          >
            补领已受理结果
          </button>
          <button class="btn" type="button" @click="traceCase = null">关闭</button>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  claimRerunResult,
  closeRerunBatch,
  listEntries,
  loadBatchRerun,
  submitRerun,
} from '@/api/backend-service'
import type {
  BatchRerunDetail,
  EntryRow,
  RerunCase,
  RerunSubmitResult,
} from '@/data/types'

const OPEN_STATUSES = ['断线未送达', '运行失败', '补跑中']

const batches = ref<EntryRow[]>([])
const batchId = ref(4)
const detail = ref<BatchRerunDetail | null>(null)
const selected = ref<string[]>([])
const busy = ref(false)
const errorMessage = ref('')
const lastResults = ref<RerunSubmitResult['results']>([])
const traceCase = ref<RerunCase | null>(null)

const openCases = computed(() =>
  (detail.value?.cases ?? []).filter((row) => OPEN_STATUSES.includes(String(row.status))),
)
const allOpenSelected = computed(
  () => openCases.value.length > 0 && selected.value.length === openCases.value.length,
)
const batchClosed = computed(() =>
  String(detail.value?.batch['完成状态'] ?? '').includes('已结案'),
)
const traceAttempts = computed(() => traceCase.value?.补跑记录 ?? [])

const summaryCards = computed(() => {
  const summary = detail.value?.summary ?? {}
  return [
    { label: '案例总数', value: summary['案例总数'] ?? 0, tone: '' },
    { label: '已交付', value: summary['已交付'] ?? 0, tone: 'tone-ok' },
    { label: '已恢复', value: summary['已恢复'] ?? 0, tone: 'tone-ok' },
    { label: '断线未送达', value: summary['断线未送达'] ?? 0, tone: 'tone-warn' },
    { label: '运行失败', value: summary['运行失败'] ?? 0, tone: 'tone-bad' },
    { label: '待补跑', value: summary['待补跑'] ?? 0, tone: 'tone-warn' },
    { label: '已结案', value: summary['已结案'] ?? 0, tone: 'tone-ok' },
  ]
})

function isOpen(row: RerunCase): boolean {
  return OPEN_STATUSES.includes(String(row.status))
}

function statusTone(status: string): string {
  if (status === '已交付' || status === '已恢复' || status === '已结案') return 'tone-ok'
  if (status === '断线未送达' || status === '补跑中') return 'tone-warn'
  if (status === '运行失败') return 'tone-bad'
  return ''
}

function toggleAll(event: Event): void {
  const checked = (event.target as HTMLInputElement).checked
  selected.value = checked ? openCases.value.map((row) => String(row['案例编号'])) : []
}

async function reload(): Promise<void> {
  errorMessage.value = ''
  try {
    detail.value = (await loadBatchRerun(batchId.value)) as BatchRerunDetail
    selected.value = selected.value.filter((code) =>
      detail.value?.cases.some((row) => String(row['案例编号']) === code && isOpen(row)),
    )
    if (traceCase.value) {
      const fresh = detail.value.cases.find(
        (row) => String(row['案例编号']) === String(traceCase.value?.['案例编号']),
      )
      traceCase.value = fresh ?? null
    }
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '补跑结果联读取失败'
  }
}

async function submit(simulate: 'success' | 'drop' | 'fail'): Promise<void> {
  if (!selected.value.length) return
  busy.value = true
  errorMessage.value = ''
  try {
    const result = await submitRerun(batchId.value, selected.value, { simulate })
    if (!result.ok) throw new Error(result.message)
    const entry = result.entry as unknown as RerunSubmitResult
    lastResults.value = entry.results
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '补跑提交失败'
  } finally {
    busy.value = false
  }
}

async function claimOne(caseCode: string): Promise<void> {
  busy.value = true
  errorMessage.value = ''
  try {
    const result = await claimRerunResult(batchId.value, caseCode)
    if (!result.ok) throw new Error(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '补领失败'
  } finally {
    busy.value = false
  }
}

async function closeBatch(): Promise<void> {
  busy.value = true
  errorMessage.value = ''
  try {
    const result = await closeRerunBatch(batchId.value)
    if (!result.ok) throw new Error(result.message)
    const entry = result.entry as { review_todos?: unknown[]; closed_cases?: number }
    lastResults.value = [
      {
        案例编号: `批次结案 ${entry.closed_cases ?? 0} 案`,
        accepted: true,
        状态: '已结案',
        处理原因:
          (entry.review_todos?.length ?? 0) > 0
            ? `结案完成，${entry.review_todos?.length} 条低分结果已写入人工复核待办`
            : '结案完成，本批无低分待复核项',
      },
    ]
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '批次结案失败'
  } finally {
    busy.value = false
  }
}

function openTrace(row: RerunCase): void {
  traceCase.value = row
}

onMounted(async () => {
  try {
    const page = await listEntries('batch', {})
    batches.value = page.items
    if (!batches.value.some((row) => Number(row.id) === batchId.value)) {
      batchId.value = Number(batches.value[0]?.id ?? 4)
    }
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '批次列表读取失败'
  }
})
</script>
