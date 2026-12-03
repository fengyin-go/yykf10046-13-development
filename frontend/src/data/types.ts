/** 工作台的记录、分页结果与操作回执。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: string | number | boolean
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  hold?: { action: string; source: string; match_field: string; source_status: string; message: string } | null
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
  entry?: Record<string, unknown> | null
}

export type RerunAttempt = {
  轮次?: number
  请求编号?: string
  提交时间?: string
  模型版本?: string
  受理状态?: string
  送达状态?: string
  预测类别?: string
  置信度?: number | string
  处理原因?: string
  模拟方式?: string
  送达时间?: string
}

export type RerunCase = EntryRow & {
  批次编号: string
  批次id: number
  案例编号: string
  案例描述: string
  处理原因: string
  补跑轮次: number
  模型版本: string
  预测类别: string
  置信度: number | string
  受理时间: string
  送达时间: string
  补跑记录?: RerunAttempt[]
}

export type BatchRerunDetail = {
  batch: EntryRow
  cases: RerunCase[]
  trace: (RerunAttempt & { 案例编号?: string })[]
  summary: Record<string, number>
}

export type RerunSubmitResult = {
  batch_id: number
  request_id: string
  idempotent: boolean
  results: {
    案例编号: string
    accepted: boolean
    状态: string
    轮次?: number
    请求编号?: string
    模型版本?: string
    预测类别?: string
    置信度?: number | string
    处理原因: string
  }[]
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
