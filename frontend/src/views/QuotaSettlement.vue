<template>
  <div class="settlement-panel" data-testid="settlement-panel">
    <div class="settlement-head">
      <div class="settlement-heading">
        <h3 class="settlement-title">配额周期结算视图</h3>
        <p class="settlement-sub">按配额周期列示额度结算单上的占用、归还与待核事项，供租约分配逐笔办理。</p>
      </div>
      <div class="settlement-toolbar">
        <select
          class="native-select period-select"
          data-testid="settlement-period-select"
          :value="currentPeriod"
          @change="onPeriodChange"
        >
          <option v-for="period in periods" :key="period.周期" :value="period.周期">
            {{ period.周期 }}（{{ period.状态 }} · 余额 {{ period.余额 }}）
          </option>
        </select>
        <button class="btn" data-testid="settlement-refresh" type="button" @click="refreshAll">刷新视图</button>
        <button class="btn primary" data-testid="settlement-open-btn" type="button" @click="openOpenModal">开立周期</button>
        <button
          class="btn"
          data-testid="settlement-close-btn"
          type="button"
          :disabled="!view || view.已结束"
          @click="showCloseConfirm = true"
        >
          结束周期
        </button>
      </div>
    </div>

    <p v-if="loading" class="settlement-hint" role="status">正在读取额度结算单…</p>
    <p v-if="errorMessage" class="error-text settlement-message" role="alert" data-testid="settlement-error">
      {{ errorMessage }}
    </p>
    <p v-else-if="notice" class="settlement-notice settlement-message" role="status" data-testid="settlement-notice">
      {{ notice }}
    </p>

    <template v-if="view">
      <div class="stat-row settlement-stats">
        <article class="stat-card">
          <span class="stat-label">配额周期</span>
          <strong class="stat-value stat-period" data-testid="settlement-period-value">{{ view.周期 }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">额度上限（次）</span>
          <strong class="stat-value">{{ view.额度上限 }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">已占用（次）</span>
          <strong class="stat-value">{{ view.已占用 }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">已归还（次）</span>
          <strong class="stat-value">{{ view.已归还 }}</strong>
        </article>
        <article class="stat-card" :class="{ 'stat-warn': view.待核 > 0 }">
          <span class="stat-label">待核占用</span>
          <strong class="stat-value" data-testid="settlement-pending-count">{{ view.待核 }}</strong>
        </article>
        <article class="stat-card stat-balance">
          <span class="stat-label">剩余余额</span>
          <strong class="stat-value" data-testid="settlement-balance">{{ view.余额 }}</strong>
        </article>
      </div>

      <p class="settlement-meta" data-testid="settlement-meta">
        <span class="badge" :class="view.已结束 ? 'badge-closed' : 'badge-open'">{{ view.状态 }}</span>
        <span>{{ view.口径说明 }}</span>
        <span v-if="view.结束时间" class="muted">结束时间：{{ view.结束时间 }}</span>
      </p>

      <section v-if="view.待核事项.length" class="settlement-section pending-section" data-testid="settlement-pending-section">
        <h4>待核事项（{{ view.待核事项.length }}）· 已开始且尚未核清，额度保留且不得转给下一份登记</h4>
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr><th>事项编号</th><th>占用编号</th><th>租约编号</th><th>撤回时间</th><th>待核原因</th><th>当班办理</th></tr>
            </thead>
            <tbody>
              <tr v-for="item in view.待核事项" :key="item.事项编号" :data-testid="`settlement-pending-row-${item.占用编号}`">
                <td class="mono">{{ item.事项编号 }}</td>
                <td class="mono">{{ item.占用编号 }}</td>
                <td>{{ item.租约编号 || '—' }}</td>
                <td>{{ item.撤回时间 || '—' }}</td>
                <td class="pending-reason">{{ item.说明 }}</td>
                <td class="row-actions">
                  <button class="link" type="button" :data-testid="`settlement-pending-receipt-${item.占用编号}`" @click="openReceiptFor(item.占用编号)">补送凭据</button>
                  <button
                    class="link"
                    type="button"
                    :data-testid="`settlement-pending-reconcile-${item.占用编号}`"
                    :disabled="busy === `${item.占用编号}:reconcile`"
                    @click="doReconcileNo(item.占用编号)"
                  >核销</button>
                  <button
                    class="link danger"
                    type="button"
                    :data-testid="`settlement-pending-release-${item.占用编号}`"
                    :disabled="busy === `${item.占用编号}:release`"
                    @click="doReleaseNo(item.占用编号)"
                  >归还</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="settlement-section">
        <h4>占用明细（{{ view.占用.length }}）· 同一占用编号重复扣减只扣一次</h4>
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr>
                <th>占用编号</th>
                <th>租约编号</th>
                <th>数量</th>
                <th>状态</th>
                <th>首次启动答复</th>
                <th>启动回执</th>
                <th>登记时间</th>
                <th>逐笔办理</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="occ in view.占用"
                :key="occ.占用编号"
                :data-testid="`settlement-row-${occ.占用编号}`"
                :data-status="String(occ.状态)"
              >
                <td class="mono">{{ occ.占用编号 }}</td>
                <td>{{ occ.租约编号 || '—' }}</td>
                <td>{{ occ.数量 }}</td>
                <td><span class="badge" :class="statusBadge(String(occ.状态))">{{ occ.状态 }}</span></td>
                <td>
                  <span v-if="occ.启动答复" class="mono">{{ occ.启动答复.答复编号 }}</span>
                  <span v-else class="muted">未发出</span>
                </td>
                <td>
                  <span v-if="occ.启动回执">
                    <span class="badge" :class="occ.启动回执.凭据类型 === '启动' ? 'badge-done' : 'badge-returned'">
                      {{ occ.启动回执.凭据类型 }}
                    </span>
                    <span class="mono receipt-no">{{ occ.启动回执.回执编号 }}</span>
                  </span>
                  <span v-else class="muted">回执迟到</span>
                </td>
                <td>{{ occ.登记时间 || '—' }}</td>
                <td class="row-actions">
                  <template v-if="occ.状态 === '已占用' || occ.状态 === '待核'">
                    <button
                      v-if="!occ.启动答复"
                      class="link"
                      type="button"
                      :data-testid="`settlement-action-reply-${occ.占用编号}`"
                      :disabled="busy === `${occ.占用编号}:reply`"
                      @click="doReply(occ)"
                    >发出启动答复</button>
                    <button
                      class="link"
                      type="button"
                      :data-testid="`settlement-action-receipt-${occ.占用编号}`"
                      @click="openReceipt(occ)"
                    >补送启动凭据</button>
                    <button
                      class="link"
                      type="button"
                      :data-testid="`settlement-action-reconcile-${occ.占用编号}`"
                      :disabled="busy === `${occ.占用编号}:reconcile`"
                      @click="doReconcile(occ)"
                    >核销</button>
                    <button
                      class="link danger"
                      type="button"
                      :data-testid="`settlement-action-release-${occ.占用编号}`"
                      :disabled="busy === `${occ.占用编号}:release`"
                      @click="doRelease(occ)"
                    >归还</button>
                  </template>
                  <span v-else class="muted">
                    {{ occ.状态 === '已核销' ? '已核销结案（额度确认消耗）' : '已归还结案（额度已退回）' }}
                  </span>
                </td>
              </tr>
              <tr v-if="!view.占用.length">
                <td colspan="8" class="empty-state">该周期暂无占用；在租约分配中按本周期登记租约后，将在此逐笔列示占用编号与余额</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section v-if="view.归还.length" class="settlement-section">
        <h4>归还清单（{{ view.归还.length }}）</h4>
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr><th>归还编号</th><th>占用编号</th><th>租约编号</th><th>数量</th><th>时间</th><th>归还原因</th></tr>
            </thead>
            <tbody>
              <tr v-for="ret in view.归还" :key="ret.归还编号" :data-testid="`settlement-return-row-${ret.占用编号}`">
                <td class="mono">{{ ret.归还编号 }}</td>
                <td class="mono">{{ ret.占用编号 }}</td>
                <td>{{ ret.租约编号 || '—' }}</td>
                <td>{{ ret.数量 }}</td>
                <td>{{ ret.时间 }}</td>
                <td>{{ ret.原因 }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="settlement-section">
        <h4>结算事件流水</h4>
        <ul class="event-list" data-testid="settlement-event-list">
          <li v-for="(event, index) in [...view.事件].reverse().slice(0, 12)" :key="`${event.时间}-${index}`">
            <span class="event-time mono">{{ event.时间 }}</span>
            <span class="badge badge-event">{{ event.类型 }}</span>
            <span class="event-note">{{ event.说明 }}</span>
          </li>
          <li v-if="!view.事件.length" class="muted">暂无结算事件</li>
        </ul>
      </section>
    </template>

    <div v-else-if="!loading && !errorMessage" class="settlement-empty" data-testid="settlement-empty">
      <p>还没有配额周期结算单。先开立一个周期（例如 <strong>Q7</strong>，额度上限 <strong>5</strong> 次）；
        登记两份租约后，这里会展示两个占用编号和余额 3。</p>
      <button class="btn primary" data-testid="settlement-open-empty" type="button" @click="openOpenModal">
        开立配额周期
      </button>
    </div>

    <div v-if="showOpen" class="modal-backdrop" data-testid="settlement-open-modal" @click.self="showOpen = false">
      <form class="modal" @submit.prevent="submitOpen">
        <h3>开立配额周期</h3>
        <label class="create-field">
          <span>周期编号（如 Q7）</span>
          <input v-model="openForm.period" data-testid="settlement-period-input" required placeholder="Q7" />
        </label>
        <label class="create-field">
          <span>额度上限（开几次额度）</span>
          <input v-model.number="openForm.limit" type="number" min="1" step="1" data-testid="settlement-limit-input" required placeholder="5" />
        </label>
        <label class="create-field">
          <span>配额名称（可选，默认与周期相同）</span>
          <input v-model="openForm.name" data-testid="settlement-name-input" placeholder="Q7" />
        </label>
        <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="showOpen = false">取消</button>
          <button class="btn primary" data-testid="settlement-open-submit" type="submit" :disabled="opening">
            {{ opening ? '开立中…' : '确认开立' }}
          </button>
        </div>
      </form>
    </div>

    <div v-if="showCloseConfirm" class="modal-backdrop" data-testid="settlement-close-modal" @click.self="showCloseConfirm = false">
      <div class="modal">
        <h3>结束周期 {{ currentPeriod }}？</h3>
        <p class="settlement-hint">
          结束后结算视图将按当前口径冻结计算结果，不能再新增占用或办理流转；重新打开该周期的结算视图仍呈现原周期结果。
        </p>
        <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCloseConfirm = false">取消</button>
          <button class="btn primary" data-testid="settlement-close-confirm" type="button" :disabled="closing" @click="submitClose">
            {{ closing ? '结束中…' : '确认结束' }}
          </button>
        </div>
      </div>
    </div>

    <div v-if="showReceipt && receiptTarget" class="modal-backdrop" data-testid="settlement-receipt-modal" @click.self="showReceipt = false">
      <form class="modal" @submit.prevent="submitReceipt">
        <h3>补送原号启动凭据</h3>
        <p class="settlement-hint">
          占用编号：<strong class="mono" data-testid="settlement-receipt-target">{{ receiptTarget.占用编号 }}</strong>
          ；执行器重连后按原号补送，当班人员据此核销或归还。
        </p>
        <label class="create-field">
          <span>凭据类型</span>
          <select v-model="receiptForm.credential" class="native-select" data-testid="settlement-credential-type">
            <option value="启动">启动（执行器确实已凭答复开工）</option>
            <option value="未启动">未启动（执行器未开工）</option>
          </select>
        </label>
        <label class="create-field">
          <span>回执编号（可选）</span>
          <input v-model="receiptForm.receiptNo" data-testid="settlement-receipt-no" placeholder="RCP-原号-…" />
        </label>
        <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="showReceipt = false">取消</button>
          <button class="btn primary" data-testid="settlement-receipt-submit" type="submit" :disabled="submitting">
            {{ submitting ? '补送中…' : '补送凭据' }}
          </button>
        </div>
      </form>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import {
  closePeriod,
  getSettlement,
  issueStartupReply,
  listPeriods,
  openPeriod,
  reconcileOccupation,
  releaseOccupation,
  submitStartupReceipt,
} from '@/api/settlement'
import type { Occupation, PeriodSummary, SettlementView } from '@/api/settlement'

const emit = defineEmits<{ (event: 'changed'): void }>()

const periods = ref<PeriodSummary[]>([])
const currentPeriod = ref('')
const view = ref<SettlementView | null>(null)
const loading = ref(false)
const errorMessage = ref('')
const notice = ref('')
const busy = ref('')

const showOpen = ref(false)
const opening = ref(false)
const openForm = ref<{ period: string; limit: number; name: string }>({ period: '', limit: 5, name: '' })

const showCloseConfirm = ref(false)
const closing = ref(false)

const showReceipt = ref(false)
const submitting = ref(false)
const receiptTarget = ref<Occupation | null>(null)
const receiptForm = ref<{ credential: '启动' | '未启动'; receiptNo: string }>({
  credential: '启动',
  receiptNo: '',
})

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : '结算操作失败'
}

async function loadPeriods(prefer?: string): Promise<void> {
  const result = await listPeriods()
  periods.value = result.items
  if (prefer && result.items.some((item) => item.周期 === prefer)) {
    currentPeriod.value = prefer
  } else if (!currentPeriod.value || !result.items.some((item) => item.周期 === currentPeriod.value)) {
    const preferred = result.items.find((item) => item.状态 === '进行中') ?? result.items[0]
    currentPeriod.value = preferred?.周期 ?? ''
  }
}

async function loadView(): Promise<void> {
  if (!currentPeriod.value) {
    view.value = null
    return
  }
  loading.value = true
  errorMessage.value = ''
  try {
    view.value = await getSettlement(currentPeriod.value)
  } catch (error) {
    errorMessage.value = errorText(error)
    view.value = null
  } finally {
    loading.value = false
  }
}

async function refreshAll(): Promise<void> {
  notice.value = ''
  await loadPeriods()
  await loadView()
}

async function refreshAfterMutation(): Promise<void> {
  await loadPeriods(currentPeriod.value)
  await loadView()
  emit('changed')
}

function onPeriodChange(event: Event): void {
  currentPeriod.value = (event.target as HTMLSelectElement).value
  notice.value = ''
  void loadView()
}

function openOpenModal(): void {
  openForm.value = { period: '', limit: 5, name: '' }
  errorMessage.value = ''
  showOpen.value = true
}

async function submitOpen(): Promise<void> {
  const period = openForm.value.period.trim()
  const limit = Number(openForm.value.limit)
  if (!period) {
    errorMessage.value = '请填写周期编号（例如 Q7）'
    return
  }
  if (!Number.isInteger(limit) || limit <= 0) {
    errorMessage.value = '额度上限必须是正整数（开几次额度）'
    return
  }
  opening.value = true
  errorMessage.value = ''
  try {
    const result = await openPeriod(period, limit, openForm.value.name.trim() || undefined)
    showOpen.value = false
    notice.value = result.message
    await loadPeriods(period)
    currentPeriod.value = period
    await loadView()
    emit('changed')
  } catch (error) {
    errorMessage.value = errorText(error)
  } finally {
    opening.value = false
  }
}

async function submitClose(): Promise<void> {
  closing.value = true
  errorMessage.value = ''
  try {
    const result = await closePeriod(currentPeriod.value)
    showCloseConfirm.value = false
    notice.value = result.message
    await refreshAfterMutation()
  } catch (error) {
    errorMessage.value = errorText(error)
  } finally {
    closing.value = false
  }
}

function openReceipt(occ: Occupation): void {
  receiptTarget.value = occ
  receiptForm.value = { credential: '启动', receiptNo: '' }
  errorMessage.value = ''
  showReceipt.value = true
}

function openReceiptFor(occupationNo: string): void {
  const occ = view.value?.占用.find((item) => item.占用编号 === occupationNo)
  if (occ) openReceipt(occ)
}

async function submitReceipt(): Promise<void> {
  const occ = receiptTarget.value
  if (!occ) return
  submitting.value = true
  errorMessage.value = ''
  try {
    const result = await submitStartupReceipt(
      currentPeriod.value,
      occ.占用编号,
      receiptForm.value.credential,
      receiptForm.value.receiptNo.trim() || undefined,
    )
    showReceipt.value = false
    notice.value = result.message
    await refreshAfterMutation()
  } catch (error) {
    errorMessage.value = errorText(error)
  } finally {
    submitting.value = false
  }
}

type OccupationAction = 'reply' | 'reconcile' | 'release'

async function runAction(occupationNo: string, kind: OccupationAction): Promise<void> {
  busy.value = `${occupationNo}:${kind}`
  errorMessage.value = ''
  notice.value = ''
  try {
    let result
    if (kind === 'reply') {
      result = await issueStartupReply(currentPeriod.value, occupationNo)
    } else if (kind === 'reconcile') {
      result = await reconcileOccupation(currentPeriod.value, occupationNo)
    } else {
      result = await releaseOccupation(currentPeriod.value, occupationNo)
    }
    notice.value = result.message
    await refreshAfterMutation()
  } catch (error) {
    errorMessage.value = errorText(error)
  } finally {
    busy.value = ''
  }
}

const doReply = (occ: Occupation): void => {
  void runAction(occ.占用编号, 'reply')
}
const doReconcile = (occ: Occupation): void => {
  void runAction(occ.占用编号, 'reconcile')
}
const doRelease = (occ: Occupation): void => {
  void runAction(occ.占用编号, 'release')
}
const doReconcileNo = (occupationNo: string): void => {
  void runAction(occupationNo, 'reconcile')
}
const doReleaseNo = (occupationNo: string): void => {
  void runAction(occupationNo, 'release')
}

function statusBadge(status: string): string {
  if (status === '待核') return 'badge-pending'
  if (status === '已核销') return 'badge-done'
  if (status === '已归还') return 'badge-returned'
  return 'badge-held'
}

onMounted(async () => {
  try {
    await loadPeriods()
    await loadView()
  } catch (error) {
    errorMessage.value = errorText(error)
  }
})
</script>

<style scoped>
.settlement-panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 18px 20px;
  margin: 18px 0 22px;
}
.settlement-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 14px;
  flex-wrap: wrap;
}
.settlement-title {
  margin: 0;
  font-size: 18px;
  color: #192e27;
}
.settlement-sub {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 13px;
  max-width: 640px;
  line-height: 1.6;
}
.settlement-toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.native-select {
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px 10px;
  font: inherit;
  font-size: 13px;
  background: #fff;
  min-height: 40px;
}
.period-select {
  min-width: 220px;
}
.settlement-message {
  margin: 10px 0 0;
  font-size: 13px;
}
.settlement-notice {
  color: #175849;
  background: #e6ede7;
  border: 1px solid #cfdbd5;
  border-radius: 6px;
  padding: 8px 12px;
  line-height: 1.6;
}
.settlement-hint {
  color: var(--muted);
  font-size: 13px;
  line-height: 1.7;
}
.settlement-stats {
  margin-top: 14px;
}
.stat-period .stat-value {
  font-size: 22px;
}
.stat-balance {
  border-top-color: #b42318;
  background: #fff7f5;
}
.stat-balance .stat-value {
  color: #b42318;
}
.stat-warn {
  border-top-color: #ab6e29;
  background: #fdf6ec;
}
.stat-warn .stat-value {
  color: #ab6e29;
}
.settlement-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  margin: 6px 0 14px;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.6;
}
.settlement-section {
  margin-top: 18px;
}
.settlement-section h4 {
  margin: 0 0 8px;
  font-size: 14px;
  color: #344e40;
}
.pending-section {
  border: 1px solid #e7c9a3;
  background: #fdf8f0;
  border-radius: 10px;
  padding: 12px 14px;
}
.pending-reason {
  min-width: 220px;
  color: #7a4a12;
  font-size: 12px;
  line-height: 1.6;
}
.mono {
  font-family: 'IBM Plex Mono', ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
  white-space: nowrap;
}
.receipt-no {
  margin-left: 6px;
  color: var(--muted);
}
.muted {
  color: var(--muted);
}
.badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  line-height: 1.7;
  border: 1px solid transparent;
  white-space: nowrap;
}
.badge-open {
  background: #e6ede7;
  color: #175849;
  border-color: #cfdbd5;
}
.badge-closed {
  background: #eef0f2;
  color: #50665e;
  border-color: #d8dee6;
}
.badge-held {
  background: #e8f0fe;
  color: #1f6feb;
  border-color: #c7d8f5;
}
.badge-pending {
  background: #fdf0dd;
  color: #ab6e29;
  border-color: #ecd0a8;
}
.badge-done {
  background: #e7f4ec;
  color: #175849;
  border-color: #bfe0cc;
}
.badge-returned {
  background: #eef2f7;
  color: #475569;
  border-color: #d3dce8;
}
.badge-event {
  background: #f1f5f4;
  color: #344e40;
  border-color: #cfdbd5;
  margin-right: 8px;
}
.link.danger {
  color: #b42318;
}
.event-list {
  list-style: none;
  margin: 0;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: #fafbf9;
  max-height: 260px;
  overflow-y: auto;
}
.event-list li {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 8px 12px;
  border-bottom: 1px solid #eef1ee;
  font-size: 12px;
  line-height: 1.6;
}
.event-list li:last-child {
  border-bottom: none;
}
.event-time {
  color: var(--muted);
  flex: none;
}
.event-note {
  color: #334155;
}
.settlement-empty {
  text-align: center;
  padding: 26px 12px;
  color: var(--muted);
  font-size: 14px;
  line-height: 1.8;
}
.settlement-empty .btn {
  margin-top: 8px;
}
@media (max-width: 720px) {
  .settlement-panel {
    padding: 14px;
  }
  .settlement-toolbar {
    width: 100%;
  }
  .period-select {
    flex: 1 1 100%;
    min-width: 0;
  }
}
</style>
