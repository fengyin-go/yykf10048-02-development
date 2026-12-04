/** 配额周期结算视图接口：周期开立/结束、占用逐笔办理、迟到凭据与核销/归还。 */
import { request } from './client'

export type OccupationStatus = '已占用' | '待核' | '已核销' | '已归还'

export type StartupReply = {
  答复编号?: string
  时间?: string
  说明?: string
} | null

export type StartupReceipt = {
  凭据类型?: string
  回执编号?: string
  时间?: string
  说明?: string
} | null

export type Occupation = {
  占用编号: string
  occupation_no?: string
  周期: string
  租约id?: number | null
  租约编号?: string
  任务类型?: string
  数量: number
  状态: OccupationStatus | string
  status?: string
  来源?: string
  登记时间?: string
  启动答复?: StartupReply
  启动回执?: StartupReceipt
  撤回记录?: { 时间?: string; 备注?: string; 租约状态?: string } | null
  核销记录?: { 时间?: string; 操作人?: string; 说明?: string } | null
  归还记录?: { 时间?: string; 原因?: string; 操作人?: string } | null
  备注?: string
  事件?: SettlementEvent[]
  [key: string]: unknown
}

export type PendingItem = {
  事项编号: string
  占用编号: string
  周期: string
  租约编号?: string
  租约id?: number | null
  数量: number
  状态: string
  登记时间?: string
  撤回时间?: string
  说明: string
}

export type ReturnVoucher = {
  归还编号: string
  占用编号: string
  周期: string
  租约编号?: string
  租约id?: number | null
  数量: number
  时间: string
  原因: string
  操作人?: string
}

export type SettlementEvent = {
  时间: string
  类型: string
  占用编号?: string
  说明: string
}

export type PeriodSummary = {
  id?: number
  周期: string
  period?: string
  配额名称?: string
  状态: string
  status?: string
  额度上限: number
  已占用: number
  已归还: number
  待核: number
  余额: number
  开立时间?: string
  结束时间?: string
  已冻结: boolean
}

export type SettlementView = {
  ok: boolean
  id?: number
  周期: string
  period?: string
  配额名称?: string
  状态: string
  进行中?: boolean
  已结束?: boolean
  已冻结: boolean
  开立时间?: string
  结束时间?: string
  计算口径: string
  口径说明?: string
  快照?: {
    时间?: string
    额度上限?: number
    已占用?: number
    已归还?: number
    待核?: number
    余额?: number
    占用编号?: string[]
  } | null
  额度上限: number
  已占用: number
  已归还: number
  待核: number
  余额: number
  limit?: number
  occupied?: number
  returned?: number
  pending?: number
  balance?: number
  占用: Occupation[]
  occupations?: Occupation[]
  归还: ReturnVoucher[]
  returns?: ReturnVoucher[]
  待核事项: PendingItem[]
  pending_items?: PendingItem[]
  事件: SettlementEvent[]
  events?: SettlementEvent[]
}

export type SettlementActionResult = {
  ok: boolean
  message: string
  occupation?: Occupation
  view?: SettlementView
  period?: unknown
  deduplicated?: boolean
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  const data = (await response.json()) as T & { ok?: boolean; message?: string }
  if (!response.ok || data.ok === false) {
    throw new Error(data.message ?? `接口返回 ${response.status}，结算数据未更新`)
  }
  return data
}

async function postJson<T>(path: string, body: Record<string, unknown> = {}): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  const data = (await response.json()) as T & { ok?: boolean; message?: string }
  if (!response.ok || data.ok === false) {
    throw new Error(data.message ?? `接口返回 ${response.status}，结算操作未完成`)
  }
  return data
}

export function listPeriods(): Promise<{ ok: boolean; items: PeriodSummary[]; total: number }> {
  return getJson('/api/quota/periods')
}

export function getSettlement(period: string): Promise<SettlementView> {
  return getJson(`/api/quota/settlement?period=${encodeURIComponent(period)}`)
}

export function openPeriod(period: string, limit: number, name?: string): Promise<SettlementActionResult> {
  const body: Record<string, unknown> = { 周期: period, 额度上限: limit }
  if (name) body.配额名称 = name
  return postJson('/api/quota/periods', body)
}

export function closePeriod(period: string): Promise<SettlementActionResult> {
  return postJson(`/api/quota/periods/${encodeURIComponent(period)}/close`, {})
}

export function issueStartupReply(period: string, occupationNo: string): Promise<SettlementActionResult> {
  return postJson(
    `/api/quota/periods/${encodeURIComponent(period)}/occupations/${encodeURIComponent(occupationNo)}/startup-reply`,
    {},
  )
}

export function submitStartupReceipt(
  period: string,
  occupationNo: string,
  credential: '启动' | '未启动',
  receiptNo?: string,
): Promise<SettlementActionResult> {
  return postJson(
    `/api/quota/periods/${encodeURIComponent(period)}/occupations/${encodeURIComponent(occupationNo)}/receipt`,
    { credential, receipt_no: receiptNo || undefined },
  )
}

export function reconcileOccupation(period: string, occupationNo: string): Promise<SettlementActionResult> {
  return postJson(
    `/api/quota/periods/${encodeURIComponent(period)}/occupations/${encodeURIComponent(occupationNo)}/reconcile`,
    {},
  )
}

export function releaseOccupation(period: string, occupationNo: string, reason?: string): Promise<SettlementActionResult> {
  return postJson(
    `/api/quota/periods/${encodeURIComponent(period)}/occupations/${encodeURIComponent(occupationNo)}/release`,
    { reason: reason || undefined },
  )
}
