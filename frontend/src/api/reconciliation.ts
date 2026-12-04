/** 批次领用对账接口封装：试剂台账、领用申请、回包回执、有效期核对、换批、标定结账。 */
import { request } from './client'

export type BatchRow = {
  batch_no: string
  批次编号: string
  reagent_name: string
  试剂名称: string
  expiry_date: string
  有效期至: string
  total_qty: number
  总量: number
  remaining_qty: number
  剩余可领: number
  unit: string
  单位: string
  remark?: string
  low_stock?: boolean
  [key: string]: unknown
}

export type ReceiptRow = {
  receipt_no: string
  回执号: string
  app_no: string
  申请单号: string
  request_id: string
  applicant: string
  申请人: string
  batch_no: string
  批次编号: string
  reagent_name: string
  expiry_date: string
  回执有效期: string
  qty: number
  数量: number
  stock_after: number
  expiry_verified: boolean
  有效期已核对: boolean
  核对状态: string
  expiry_verifier?: string
  callback_id?: string
  adopted_cal_id?: number | null
  adopted_cal_no?: string
  settled_at?: string | null
  issued_at?: string
  used?: boolean
  已使用?: boolean
  can_settle?: boolean
  events?: RcEvent[]
  [key: string]: unknown
}

export type RcEvent = {
  id?: number
  app_no: string
  batch_no: string
  kind: string
  detail: Record<string, unknown>
  created_at: string
}

export type ApplicationRow = {
  id: number
  app_no: string
  申请单号: string
  request_id: string
  幂等请求号: string
  applicant: string
  申请人: string
  materials_complete: boolean
  材料齐全: boolean
  original_batch_no: string
  申请批次: string
  batch_no: string
  当前批次: string
  qty: number
  数量: number
  calibration_no: string
  关联标定单: string
  status: string
  状态: string
  remark?: string
  附注?: string
  created_at: string
  创建时间: string
  receipts: ReceiptRow[]
  receipt: ReceiptRow | null
  receipt_no: string
  领取回执: string
  events: RcEvent[]
  granted: boolean
  已领取: boolean
  shortage: boolean
  used: boolean
  已使用: boolean
  result?: {
    granted: boolean
    status: string
    receipt_no?: string
    batch_no?: string
    expiry_date?: string
    message: string
  }
  grant?: {
    ok?: boolean
    granted: boolean
    replayed?: boolean
    reason?: string
    message?: string
    receipt?: ReceiptRow | null
  }
  [key: string]: unknown
}

export type CalibrationListItem = {
  receipt_no: string
  回执号: string
  app_no: string
  applicant: string
  申请人: string
  batch_no: string
  批次编号: string
  expiry_date: string
  回执有效期: string
  qty: number
  expiry_verified: boolean
  核对状态: string
  recon_status: string
  对账状态: string
  used: boolean
  已使用: boolean
  adopted_cal_id?: number | null
  adopted_cal_no: string
  标定单号: string
  calibration: { id: number; 标定单号: string; 溶液名称: string; status: string; 负责人: string } | null
  issued_at?: string
  settled_at?: string | null
}

export type CalibrationRow = {
  id: number
  status: string
  溶液名称: string
  标定日期: string
  标定浓度: string
  负责人: string
  标定单号?: string
  领用回执号?: string
  采用批次?: string
  回执有效期?: string
  对账状态?: string
  adopted_receipt?: ReceiptRow
  [key: string]: unknown
}

export type PageEnvelope<T> = { items: T[]; total: number }

async function rcRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const text = await response.text()
  let payload: unknown = null
  try {
    payload = text ? JSON.parse(text) : null
  } catch {
    payload = { detail: text }
  }
  if (!response.ok) {
    const body = payload as { message?: string; detail?: string } | null
    throw new Error(body?.message || body?.detail || `对账接口返回 ${response.status}`)
  }
  return payload as T
}

function post<T>(path: string, body: Record<string, unknown>): Promise<T> {
  return rcRequest<T>(path, { method: 'POST', body: JSON.stringify(body) })
}

export const rcApi = {
  snapshot: () =>
    rcRequest<{ remaining_total: number; receipt_count: number; pending_check: number; count: number }>(
      '/api/reconciliation/snapshot',
    ),
  listBatches: () => rcRequest<PageEnvelope<BatchRow>>('/api/reconciliation/batches'),
  registerBatch: (body: Record<string, unknown>) => post<BatchRow & { ok: boolean; message: string }>('/api/reconciliation/batches', body),
  reviseExpiry: (batchNo: string, body: { expiry_date: string; remark?: string; operator?: string }) =>
    post<BatchRow & { ok: boolean; message?: string }>(
      `/api/reconciliation/batches/${encodeURIComponent(batchNo)}/revise-expiry`,
      body,
    ),
  listApplications: (params: Record<string, string> = {}) => {
    const query = new URLSearchParams({ size: '200', ...params }).toString()
    return rcRequest<PageEnvelope<ApplicationRow>>(`/api/reconciliation/applications?${query}`)
  },
  createApplication: (body: Record<string, unknown>) =>
    post<ApplicationRow & { ok: boolean; message: string }>('/api/reconciliation/applications', body),
  getApplication: (ref: string) =>
    rcRequest<{ item: ApplicationRow; ok: boolean }>(
      `/api/reconciliation/applications/${encodeURIComponent(ref)}`,
    ).then((d) => d.item),
  queryRequest: (requestId: string) =>
    rcRequest<ApplicationRow & { ok: boolean }>(
      `/api/reconciliation/applications/by-request/${encodeURIComponent(requestId)}`,
    ),
  receive: (appRef: string, body: Record<string, unknown>) =>
    post<{ ok: boolean; granted: boolean; replayed: boolean; message: string; receipt?: ReceiptRow }>(
      `/api/reconciliation/applications/${encodeURIComponent(appRef)}/receive`,
      body,
    ),
  reportCallback: (body: Record<string, unknown>) =>
    post<{ ok: boolean; granted: boolean; replayed: boolean; message: string; receipt?: ReceiptRow }>(
      '/api/reconciliation/callbacks',
      body,
    ),
  verifyExpiry: (appRef: string, body: { verifier?: string }) =>
    post<{ ok: boolean; message: string; receipt: ReceiptRow }>(
      `/api/reconciliation/applications/${encodeURIComponent(appRef)}/verify-expiry`,
      body,
    ),
  switchBatch: (appRef: string, body: { batch_no: string; reason?: string; expiry_checked?: boolean }) =>
    post<ApplicationRow & { ok: boolean; message: string }>(
      `/api/reconciliation/applications/${encodeURIComponent(appRef)}/switch-batch`,
      body,
    ),
  listReceipts: (params: Record<string, string> = {}) => {
    const query = new URLSearchParams(params).toString()
    return rcRequest<PageEnvelope<ReceiptRow>>(`/api/reconciliation/receipts?${query}`)
  },
  getReceipt: (receiptNo: string) =>
    rcRequest<{ receipt: ReceiptRow; ok: boolean }>(
      `/api/reconciliation/receipts/${encodeURIComponent(receiptNo)}`,
    ).then((d) => d.receipt),
  calibrationList: () => rcRequest<PageEnvelope<CalibrationListItem>>('/api/reconciliation/calibration-list'),
  listCalibrations: () => rcRequest<PageEnvelope<CalibrationRow>>('/api/reconciliation/calibrations'),
  createCalibration: (body: Record<string, unknown>) =>
    post<CalibrationRow & { ok: boolean; message: string }>('/api/reconciliation/calibrations', body),
  adoptReceipt: (calRef: string | number, receiptNo: string, extra: Record<string, unknown> = {}) =>
    post<{ ok: boolean; message: string; item: CalibrationRow; receipt: ReceiptRow }>(
      `/api/reconciliation/calibrations/${encodeURIComponent(String(calRef))}/adopt-receipt`,
      { receipt_no: receiptNo, ...extra },
    ),
}
