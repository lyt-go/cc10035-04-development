<template>
  <section class="page sampling-page">
    <header class="page-head">
      <div>
        <h2>取样签收单</h2>
        <p class="page-desc">
          按库区与探头标签发起质检交付：服务端审定成员范围，仅纳入该库区内有效绑定探头的时段读数；
          签收与解绑冲突时，以服务端实际获准范围为准。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn ghost" type="button" @click="backToExport">返回批量导出</button>
      </div>
    </header>

    <!-- 建单区 -->
    <form class="analysis-form" @submit.prevent="submitCreate">
      <label>
        库区
        <select v-model="form.zone" data-testid="zone-select" @change="onZoneChange">
          <option value="" disabled>请选择库区</option>
          <option v-for="zone in options.zones" :key="zone" :value="zone">{{ zone }}</option>
        </select>
      </label>
      <label>
        开始时间
        <input v-model="form.timeStart" type="datetime-local" data-testid="time-start" />
      </label>
      <label>
        结束时间
        <input v-model="form.timeEnd" type="datetime-local" data-testid="time-end" />
      </label>
      <div class="tag-picker">
        <span class="tag-picker-label">探头标签（{{ form.labels.length }} 项）</span>
        <div class="tag-options">
          <label
            v-for="tag in zoneTagChoices"
            :key="tag"
            class="tag-chip"
            :class="{ active: form.labels.includes(tag) }"
          >
            <input v-model="form.labels" type="checkbox" :value="tag" hidden />
            {{ tag }}
          </label>
          <span v-if="form.zone && !zoneTagChoices.length" class="empty-hint">该库区暂无有效绑定标签</span>
        </div>
      </div>
      <button class="btn primary" data-testid="create-receipt" type="submit" :disabled="creating">
        {{ creating ? '审定中…' : '发起取样签收单' }}
      </button>
    </form>

    <!-- 当前单据 -->
    <article v-if="receipt" class="receipt-panel" data-testid="receipt-panel">
      <header class="receipt-head">
        <div>
          <h3>{{ receipt.单据编号 }} <span class="state-badge" :class="badgeClass(receipt.状态)">{{ receipt.状态 }}</span></h3>
          <p class="page-desc">
            {{ receipt.库区 }} · 标签 {{ receipt.标签列表.join('、') }} ·
            {{ receipt.时间开始 }} 至 {{ receipt.时间结束 }}
          </p>
        </div>
        <div class="page-actions">
          <button class="btn" type="button" data-testid="refresh-receipt" @click="refreshCurrent">
            刷新核对（旧链接）
          </button>
          <button class="btn" type="button" data-testid="download-receipt" @click="onDownload">
            下载交付 CSV
          </button>
        </div>
      </header>

      <div class="stat-row">
        <article class="stat-card">
          <span class="stat-label">可领取</span>
          <strong class="stat-value claimable">{{ receipt.统计.可领取 }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">已有效签收</span>
          <strong class="stat-value signed">{{ receipt.统计.已签收 }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">已退出（资格缩小）</span>
          <strong class="stat-value withdrawn">{{ receipt.统计.已退出 }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">交付总行数</span>
          <strong class="stat-value">{{ receipt.统计.total }}</strong>
        </article>
      </div>

      <div v-if="conflictNotice" class="conflict-banner" data-testid="conflict-banner">
        {{ conflictNotice }}
      </div>

      <table class="data-table receipt-table">
        <thead>
          <tr>
            <th style="width: 36px">
              <input
                type="checkbox"
                data-testid="check-all"
                :checked="allClaimableChecked"
                :disabled="!claimableLines.length"
                @change="toggleAllClaimable"
              />
            </th>
            <th>行号</th>
            <th>库区</th>
            <th>标签</th>
            <th>探头编号</th>
            <th>读数编号</th>
            <th>读数时段</th>
            <th>读数</th>
            <th>当时绑定（快照）</th>
            <th>行状态</th>
            <th>签收时间 / 退出原因</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="line in receipt.lines"
            :key="line.line_id"
            :data-testid="`line-${line.line_id}`"
            :data-status="line.行状态"
            :class="`row-state-${line.行状态}`"
          >
            <td>
              <input
                v-if="line.行状态 === '可领取'"
                type="checkbox"
                :value="line.line_id"
                v-model="selectedLineIds"
                :data-testid="`check-${line.line_id}`"
              />
            </td>
            <td>{{ line.line_id }}</td>
            <td>{{ line.库区 }}</td>
            <td>{{ line.标签 }}</td>
            <td>{{ line.探头编号 }}</td>
            <td>{{ line.读数编号 }}</td>
            <td>{{ line.时段开始 }} ~ {{ line.时段结束 }}</td>
            <td>{{ line.读数均值 }}{{ line.读数单位 }}</td>
            <td class="snapshot-cell">
              <div>{{ line.关系编号 }} · v{{ line.标签版本 || '—' }}</div>
              <div class="muted">{{ line.绑定时间 }}</div>
            </td>
            <td>
              <span class="state-badge" :class="badgeClass(line.行状态)">{{ line.行状态 }}</span>
              <span v-if="line.补领次数" class="reissue-flag">补领 {{ line.补领次数 }} 次</span>
            </td>
            <td>
              <div v-if="line.行状态 === '已签收'">{{ line.签收时间 }}</div>
              <div v-else-if="line.行状态 === '已退出'" class="error-text">{{ line.退出原因 }}（{{ line.退出时间 }}）</div>
              <div v-else class="muted">待签收</div>
            </td>
          </tr>
        </tbody>
      </table>

      <div class="receipt-actions">
        <button
          class="btn primary"
          data-testid="sign-selected"
          type="button"
          :disabled="!selectedLineIds.length || busy"
          @click="onSign"
        >
          签收选中行（{{ selectedLineIds.length }}）
        </button>
        <button class="btn" data-testid="reissue-selected" type="button" :disabled="!withdrawnSelected.length || busy" @click="onReissue">
          异常补领选中行（{{ withdrawnSelected.length }}）
        </button>
      </div>

      <section v-if="receipt.excluded.length" class="excluded-panel">
        <h4>服务端审定未交付项（不进入签收与下载范围）</h4>
        <ul>
          <li v-for="(item, index) in receipt.excluded" :key="`${item.探头编号}-${index}`">
            <strong>{{ item.探头编号 }}</strong>（{{ item.库区 }}
            <template v-if="item.标签"> / 标签 {{ item.标签 }}</template>）：{{ item.原因 }}
          </li>
        </ul>
      </section>
    </article>

    <!-- 历史签收单 -->
    <section class="history-panel">
      <h3>历史签收单回查</h3>
      <table class="data-table">
        <thead>
          <tr>
            <th>单据编号</th>
            <th>库区</th>
            <th>标签</th>
            <th>时间段</th>
            <th>状态</th>
            <th>可领取/已签收/已退出</th>
            <th>创建时间</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in history" :key="item.id">
            <td>{{ item.单据编号 }}</td>
            <td>{{ item.库区 }}</td>
            <td>{{ item.标签列表.join('、') }}</td>
            <td>{{ item.时间开始 }} ~ {{ item.时间结束 }}</td>
            <td><span class="state-badge" :class="badgeClass(item.状态)">{{ item.状态 }}</span></td>
            <td>{{ item.统计.可领取 }} / {{ item.统计.已签收 }} / {{ item.统计.已退出 }}</td>
            <td>{{ item.创建时间 }}</td>
            <td>
              <button class="link" type="button" :data-testid="`open-${item.id}`" @click="openReceipt(item.id)">
                打开核对
              </button>
            </td>
          </tr>
          <tr v-if="!history.length">
            <td colspan="8" class="empty-state">暂无历史签收单</td>
          </tr>
        </tbody>
      </table>
    </section>

    <footer class="page-foot">
      <span v-if="message" :class="messageIsError ? 'error-text' : 'ok-text'">{{ message }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import {
  createReceipt,
  downloadReceipt,
  fetchReceipt,
  fetchReceiptOptions,
  listReceipts,
  reissueReceipt,
  signReceipt,
} from '@/api/sampling-service'
import type { Receipt, ReceiptOptions } from '@/api/sampling-service'

const router = useRouter()

const options = ref<ReceiptOptions>({ ok: true, zones: [], zone_labels: {} })
const form = ref({
  zone: '',
  labels: [] as string[],
  timeStart: defaultInputTime(-7),
  timeEnd: defaultInputTime(0),
})
const receipt = ref<Receipt | null>(null)
const history = ref<Receipt[]>([])
const selectedLineIds = ref<number[]>([])
const message = ref('')
const messageIsError = ref(false)
const creating = ref(false)
const busy = ref(false)
const conflictNotice = ref('')

const zoneTagChoices = computed(() => {
  const entries = options.value.zone_labels[form.value.zone] ?? []
  return [...new Set(entries.map((item) => item.标签))]
})

const claimableLines = computed(() =>
  receipt.value ? receipt.value.lines.filter((line) => line.行状态 === '可领取') : [],
)
const allClaimableChecked = computed(
  () =>
    claimableLines.value.length > 0 &&
    claimableLines.value.every((line) => selectedLineIds.value.includes(line.line_id)),
)
const withdrawnSelected = computed(() =>
  receipt.value
    ? receipt.value.lines
        .filter((line) => line.行状态 === '已退出' && selectedLineIds.value.includes(line.line_id))
        .map((line) => line.line_id)
    : [],
)

function defaultInputTime(offsetDays: number): string {
  const date = new Date(Date.now() + offsetDays * 24 * 60 * 60 * 1000)
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function badgeClass(state: string): string {
  if (state === '已签收' || state === '签收完成') return 'badge-signed'
  if (state === '已退出') return 'badge-withdrawn'
  if (state === '部分签收') return 'badge-partial'
  return 'badge-claimable'
}

function onZoneChange() {
  form.value.labels = []
}

function toggleAllClaimable(event: Event) {
  const checked = (event.target as HTMLInputElement).checked
  const claimableIds = claimableLines.value.map((line) => line.line_id)
  selectedLineIds.value = checked
    ? [...new Set([...selectedLineIds.value, ...claimableIds])]
    : selectedLineIds.value.filter((id) => !claimableIds.includes(id))
}

function notify(text: string, isError = false) {
  message.value = text
  messageIsError.value = isError
}

async function loadOptions() {
  options.value = await fetchReceiptOptions()
}

async function loadHistory() {
  const payload = await listReceipts()
  history.value = payload.items as Receipt[]
}

async function submitCreate() {
  if (!form.value.zone) return notify('请先选择库区', true)
  if (!form.value.labels.length) return notify('至少选择一个探头标签', true)
  creating.value = true
  conflictNotice.value = ''
  try {
    const payload = await createReceipt({
      zone: form.value.zone,
      labels: form.value.labels,
      time_start: toIso(form.value.timeStart),
      time_end: toIso(form.value.timeEnd),
    })
    receipt.value = payload.receipt
    selectedLineIds.value = []
    notify(payload.message)
    await loadHistory()
  } catch (error) {
    notify(error instanceof Error ? error.message : '建单失败', true)
  } finally {
    creating.value = false
  }
}

async function openReceipt(id: number) {
  conflictNotice.value = ''
  try {
    const payload = await fetchReceipt(id)
    receipt.value = payload.receipt
    selectedLineIds.value = []
    notify(`已按服务端最新审定结果打开 ${payload.receipt.单据编号}`)
  } catch (error) {
    notify(error instanceof Error ? error.message : '单据读取失败', true)
  }
}

async function refreshCurrent() {
  if (!receipt.value) return
  await openReceipt(receipt.value.id)
}

async function onSign() {
  if (!receipt.value || !selectedLineIds.value.length) return
  busy.value = true
  try {
    const payload = await signReceipt(receipt.value.id, [...selectedLineIds.value])
    receipt.value = payload.receipt
    selectedLineIds.value = []
    if (payload.conflict) {
      // 页面超时后用原链接核对：服务端已按实际资格落状态
      conflictNotice.value =
        `检测到签收与标签解绑冲突：已签收 ${payload.signed.length} 行，` +
        `${payload.withdrawn.length} 行因资格变化退出，请以当前列表为准继续操作。`
      notify(conflictNotice.value, true)
    } else {
      notify(payload.message)
    }
    await loadHistory()
  } catch (error) {
    // 全部所选行都不具备资格（HTTP 409）：刷新单据拿到最新审定结果
    await refreshCurrent()
    notify(error instanceof Error ? error.message : '签收失败，已刷新为最新资格范围', true)
  } finally {
    busy.value = false
  }
}

async function onReissue() {
  if (!receipt.value || !withdrawnSelected.value.length) return
  busy.value = true
  try {
    const payload = await reissueReceipt(receipt.value.id, withdrawnSelected.value)
    receipt.value = payload.receipt
    selectedLineIds.value = []
    notify(payload.message)
  } catch (error) {
    notify(error instanceof Error ? error.message : '异常补领失败', true)
  } finally {
    busy.value = false
  }
}

async function onDownload() {
  if (!receipt.value) return
  try {
    await downloadReceipt(receipt.value.id)
    notify('CSV 已按实际获准范围生成下载')
  } catch (error) {
    notify(error instanceof Error ? error.message : '下载失败', true)
  }
}

function toIso(localInput: string): string {
  if (!localInput) return ''
  return new Date(localInput).toISOString()
}

function backToExport() {
  void router.push('/batch_export')
}

onMounted(async () => {
  try {
    await loadOptions()
    await loadHistory()
  } catch (error) {
    notify(error instanceof Error ? error.message : '初始化失败', true)
  }
})
</script>

<style scoped>
.sampling-page {
  display: block;
}
.tag-picker {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.tag-picker-label,
.muted {
  font-size: 12px;
  color: var(--muted);
}
.tag-options {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.tag-chip {
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 4px 12px;
  font-size: 12px;
  cursor: pointer;
  background: #fff;
}
.tag-chip.active {
  background: var(--brand);
  border-color: var(--brand);
  color: #fff;
}
.empty-hint {
  font-size: 12px;
  color: var(--muted);
}
.receipt-panel,
.history-panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 14px;
  margin: 16px 0;
}
.receipt-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}
.receipt-head h3 {
  margin: 0 0 4px;
}
.state-badge {
  display: inline-block;
  border-radius: 999px;
  padding: 2px 10px;
  font-size: 12px;
  font-weight: 600;
}
.badge-claimable {
  background: #e0e7ff;
  color: #3730a3;
}
.badge-signed {
  background: #dcfce7;
  color: #166534;
}
.badge-withdrawn {
  background: #fee2e2;
  color: #991b1b;
}
.badge-partial {
  background: #fef3c7;
  color: #92400e;
}
.row-state-已退出 {
  background: #fef2f2;
}
.row-state-已签收 {
  background: #f0fdf4;
}
.conflict-banner {
  background: #fff7ed;
  border: 1px solid #fdba74;
  color: #9a3412;
  border-radius: 6px;
  padding: 10px 12px;
  font-size: 13px;
  margin: 10px 0;
}
.receipt-actions {
  display: flex;
  gap: 10px;
  margin-top: 12px;
}
.reissue-flag {
  margin-left: 6px;
  font-size: 11px;
  color: #92400e;
}
.snapshot-cell {
  font-size: 12px;
}
.excluded-panel {
  margin-top: 14px;
  border-top: 1px dashed var(--border);
  padding-top: 10px;
}
.excluded-panel h4 {
  margin: 0 0 6px;
  font-size: 13px;
}
.excluded-panel ul {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
  color: var(--muted);
}
.ok-text {
  color: #166534;
}
</style>
