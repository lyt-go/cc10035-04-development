import { request } from './client'

export type ReceiptLine = {
  line_id: number
  库区: string
  探头编号: string
  标签: string
  读数编号: string
  时段开始: string
  时段结束: string
  读数均值: number | string
  读数单位: string
  关系编号: string
  标签版本: string
  绑定时间: string
  行状态: '可领取' | '已签收' | '已退出'
  签收时间: string
  退出时间: string
  退出原因: string
  补领次数: number
  备注: string
}

export type Receipt = {
  id: number
  单据编号: string
  库区: string
  标签列表: string[]
  时间开始: string
  时间结束: string
  创建时间: string
  签收时间: string
  状态: string
  lines: ReceiptLine[]
  excluded: { 探头编号: string; 库区: string; 标签: string; 原因: string }[]
  unmatched_labels: string[]
  统计: { 可领取: number; 已签收: number; 已退出: number; total: number }
}

export type ReceiptOptions = {
  ok: boolean
  zones: string[]
  zone_labels: Record<string, { 标签: string; 探头编号: string; 探头状态: string; 关系编号: string }[]>
}

async function unwrap<T>(response: Response): Promise<T> {
  const body = await response.json().catch(() => ({}))
  if (!response.ok) {
    throw new Error(body.detail ?? `接口返回 ${response.status}`)
  }
  return body as T
}

export async function fetchReceiptOptions(): Promise<ReceiptOptions> {
  return unwrap(await request('/api/sampling-receipts/options'))
}

export async function createReceipt(payload: {
  zone: string
  labels: string[]
  time_start: string
  time_end: string
}): Promise<{ ok: boolean; message: string; receipt: Receipt }> {
  return unwrap(
    await request('/api/sampling-receipts', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  )
}

export async function fetchReceipt(id: number): Promise<{ ok: boolean; receipt: Receipt }> {
  return unwrap(await request(`/api/sampling-receipts/${id}`))
}

export async function listReceipts(): Promise<{
  ok: boolean
  total: number
  items: Omit<Receipt, 'lines' | 'excluded'>[]
}> {
  return unwrap(await request('/api/sampling-receipts'))
}

export async function signReceipt(
  id: number,
  lineIds: number[],
): Promise<{
  ok: boolean
  conflict: boolean
  message: string
  signed: number[]
  withdrawn: { line_id: number; 原因: string }[]
  receipt: Receipt
}> {
  return unwrap(
    await request(`/api/sampling-receipts/${id}/sign`, {
      method: 'POST',
      body: JSON.stringify({ line_ids: lineIds }),
    }),
  )
}

export async function reissueReceipt(
  id: number,
  lineIds: number[],
): Promise<{ ok: boolean; message: string; restored: number[]; rejected: unknown[]; receipt: Receipt }> {
  return unwrap(
    await request(`/api/sampling-receipts/${id}/reissue`, {
      method: 'POST',
      body: JSON.stringify({ line_ids: lineIds }),
    }),
  )
}

export async function downloadReceipt(id: number): Promise<void> {
  const response = await request(`/api/sampling-receipts/${id}/download`)
  if (!response.ok) throw new Error('签收单下载失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `SCR-${String(id).padStart(4, '0')}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}
