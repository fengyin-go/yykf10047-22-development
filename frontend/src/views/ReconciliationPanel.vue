<template>
  <section class="rc-panel" data-testid="reconciliation-panel" :data-tab="tab">
    <header class="rc-head">
      <div class="rc-title">
        <h3>批次领用对账</h3>
        <p>
          试剂剩余台账与溶液标定使用回执一一对应；领取回执冻结当时的批次与有效期，
          刷新后标定经办人仍可按自己已领取的批次核对。
        </p>
      </div>
      <div class="rc-head-actions">
        <button class="btn" data-testid="rc-refresh" type="button" :disabled="loading" @click="reloadAll">
          {{ loading ? '加载中…' : '刷新对账' }}
        </button>
        <button class="btn" data-testid="rc-create-batch" type="button" @click="openBatchModal">登记批次台账</button>
        <button class="btn primary" data-testid="rc-create-app" type="button" @click="openAppModal">新建领用申请</button>
      </div>
    </header>

    <div class="rc-tabs" role="tablist">
      <button
        v-for="item in tabs"
        :key="item.key"
        class="rc-tab"
        :class="{ active: tab === item.key }"
        :data-testid="`rc-tab-${item.key}`"
        type="button"
        role="tab"
        :aria-selected="tab === item.key"
        @click="switchTab(item.key)"
      >
        {{ item.label }}
      </button>
      <span class="rc-snapshot" data-testid="rc-snapshot">
        台账余量合计 {{ snap.remaining_total ?? 0 }} 份 · 回执 {{ snap.receipt_count ?? 0 }} 张 ·
        待有效期核对 {{ snap.pending_check ?? 0 }} 张 · 已结账 {{ snap.settled ?? 0 }} 张
      </span>
    </div>

    <p v-if="error" class="error-text rc-banner" role="alert" data-testid="rc-error">{{ error }}</p>
    <p v-if="notice" class="rc-notice" role="status" data-testid="rc-notice">{{ notice }}</p>

    <!-- ============================ 批次剩余台账 ============================ -->
    <div v-if="tab === 'batches'" data-testid="rc-batches-pane">
      <div class="table-scroll">
        <table class="data-table rc-table">
          <thead>
            <tr>
              <th>批次编号</th>
              <th>试剂名称</th>
              <th>当前有效期至</th>
              <th>总量</th>
              <th>剩余可领</th>
              <th>单位</th>
              <th>备注</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="b in batches"
              :key="b.batch_no"
              :data-testid="`rc-batch-row-${b.batch_no}`"
              :class="{ 'rc-row-zero': b.remaining_qty <= 0 }"
            >
              <td><strong>{{ b.batch_no }}</strong></td>
              <td>{{ b.reagent_name || '—' }}</td>
              <td>
                <span :data-testid="`rc-batch-expiry-${b.batch_no}`">{{ b.expiry_date || '—' }}</span>
              </td>
              <td>{{ b.total_qty }}</td>
              <td>
                <span class="rc-qty" :class="{ zero: b.remaining_qty <= 0 }" data-testid="`rc-batch-remaining-${b.batch_no}`">
                  {{ b.remaining_qty }}
                </span>
              </td>
              <td>{{ b.unit || '份' }}</td>
              <td class="rc-muted">{{ b.remark || '—' }}</td>
              <td class="row-actions">
                <button
                  class="link"
                  :data-testid="`rc-revise-expiry-${b.batch_no}`"
                  type="button"
                  @click="openReviseModal(b)"
                >
                  修订有效期
                </button>
              </td>
            </tr>
            <tr v-if="!batches.length">
              <td colspan="8" class="empty-state">台账暂无批次，先登记 R15 等试剂批次</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="rc-hint">修订批次有效期只更新台账当前值；已发放回执保留领取当时冻结的批次与有效期，已确认标定仍可打开原回执。</p>
    </div>

    <!-- ============================ 领用申请 ============================ -->
    <div v-else-if="tab === 'apps'" data-testid="rc-apps-pane">
      <form class="filter-bar rc-filter" @submit.prevent="submitQuery">
        <label class="filter-item">
          <span>凭原申请单号 / 幂等号查询</span>
          <input v-model="queryKey" data-testid="rc-query-input" placeholder="如 jia-r15-01、LY-000001" />
        </label>
        <button class="btn primary" data-testid="rc-query-submit" type="submit">查询实际结果</button>
        <label class="filter-item">
          <span>申请人</span>
          <input v-model="appFilter.applicant" data-testid="rc-app-filter-applicant" placeholder="甲 / 乙" />
        </label>
        <label class="filter-item">
          <span>状态</span>
          <select v-model="appFilter.status" data-testid="rc-app-filter-status">
            <option value="">全部</option>
            <option v-for="s in APP_STATUSES" :key="s" :value="s">{{ s }}</option>
          </select>
        </label>
        <button class="btn" data-testid="rc-app-filter-query" type="button" @click="loadApps">筛选</button>
        <button class="btn ghost" type="button" @click="resetAppFilter">重置</button>
      </form>

      <div class="table-scroll">
        <table class="data-table rc-table">
          <thead>
            <tr>
              <th>申请单号</th>
              <th>幂等请求号</th>
              <th>申请人</th>
              <th>申请批次 → 当前批次</th>
              <th>数量</th>
              <th>材料</th>
              <th>状态</th>
              <th>领取回执 / 核对</th>
              <th>关联标定单</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="a in filteredApps"
              :key="a.app_no"
              :data-testid="`rc-app-row-${a.app_no}`"
              :data-status="a.status"
            >
              <td><strong>{{ a.app_no }}</strong></td>
              <td class="rc-muted">{{ a.request_id }}</td>
              <td>{{ a.applicant }}</td>
              <td>
                {{ a.original_batch_no }}
                <template v-if="a.batch_no !== a.original_batch_no">
                  → <strong class="rc-switch-batch" :data-testid="`rc-app-current-${a.app_no}`">{{ a.batch_no }}</strong>
                </template>
                <template v-else>{{ a.batch_no }}</template>
              </td>
              <td>{{ a.qty }}</td>
              <td>
                <span :class="a.materials_complete ? 'rc-ok' : 'rc-muted'">{{ a.materials_complete ? '齐全' : '未带齐/未登记' }}</span>
              </td>
              <td><span class="rc-status" :data-status="a.status">{{ a.status }}</span></td>
              <td>
                <template v-if="a.receipt">
                  <button class="link" :data-testid="`rc-view-receipt-${a.app_no}`" type="button" @click="openDrawerFromApp(a)">
                    {{ a.receipt_no }}
                  </button>
                  <br />
                  <span :class="a.receipt.expiry_verified ? 'rc-ok' : 'rc-warn'" :data-testid="`rc-verify-state-${a.app_no}`">
                    {{ a.receipt.核对状态 }}
                  </span>
                </template>
                <span v-else class="rc-muted">—</span>
              </td>
              <td class="rc-muted">{{ a.calibration_no || '—' }}</td>
              <td class="row-actions rc-actions-cell">
                <button class="link" :data-testid="`rc-result-${a.app_no}`" type="button" @click="openDrawerFromApp(a)">
                  查结果
                </button>
                <button class="link" :data-testid="`rc-receive-${a.app_no}`" type="button" @click="openReceiveModal(a)">
                  登记领件/回包
                </button>
                <button
                  v-if="a.receipt && !a.receipt.expiry_verified"
                  class="link rc-link-warn"
                  :data-testid="`rc-verify-${a.app_no}`"
                  type="button"
                  @click="verifyExpiry(a)"
                >
                  补有效期核对
                </button>
                <button
                  v-if="!a.receipt"
                  class="link rc-link-warn"
                  :data-testid="`rc-switch-${a.app_no}`"
                  type="button"
                  @click="openSwitchModal(a)"
                >
                  更换批次
                </button>
              </td>
            </tr>
            <tr v-if="!filteredApps.length">
              <td colspan="10" class="empty-state">暂无领用申请，可新建申请或用上方单号查询</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- ============================ 标定领用清单 ============================ -->
    <div v-else data-testid="rc-list-pane">
      <div class="rc-list-head">
        <button class="btn primary" data-testid="rc-create-cal" type="button" @click="openCalModal">新建标定单</button>
        <span class="rc-hint-inline">
          领用结果同步到标定领用清单；未完成有效期核对的申请不能显示为已经使用，也不能采用结账。
        </span>
      </div>
      <div class="table-scroll">
        <table class="data-table rc-table">
          <thead>
            <tr>
              <th>领取回执</th>
              <th>申请单号</th>
              <th>申请人/经办人</th>
              <th>当时批次</th>
              <th>回执有效期（快照）</th>
              <th>数量</th>
              <th>有效期核对</th>
              <th>对账状态</th>
              <th>标定单</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in calRows" :key="row.receipt_no" :data-testid="`rc-calrow-${row.receipt_no}`">
              <td><button class="link" type="button" :data-testid="`rc-cal-receipt-${row.receipt_no}`" @click="openReceiptDrawer(row.receipt_no)">{{ row.receipt_no }}</button></td>
              <td class="rc-muted">{{ row.app_no }}</td>
              <td>{{ row.applicant }}</td>
              <td><strong>{{ row.batch_no }}</strong></td>
              <td>
                <span class="rc-snapshot-expiry" :data-testid="`rc-cal-expiry-${row.receipt_no}`">{{ row.expiry_date }}</span>
              </td>
              <td>{{ row.qty }}</td>
              <td>
                <span :class="row.expiry_verified ? 'rc-ok' : 'rc-warn'">{{ row.核对状态 }}</span>
              </td>
              <td><span class="rc-status" :data-status="row.对账状态">{{ row.对账状态 }}</span></td>
              <td class="rc-muted">{{ row.标定单号 || '—' }}</td>
              <td class="row-actions">
                <button class="link" type="button" @click="openReceiptDrawer(row.receipt_no)">查看回执</button>
                <button
                  v-if="row.expiry_verified && !row.used"
                  class="link rc-link-primary"
                  :data-testid="`rc-adopt-${row.receipt_no}`"
                  type="button"
                  @click="openAdoptModal(row)"
                >
                  采用回执结账
                </button>
                <span v-else-if="!row.expiry_verified" class="rc-muted">先补核对</span>
              </td>
            </tr>
            <tr v-if="!calRows.length">
              <td colspan="10" class="empty-state">标定领用清单暂无回执；先在“领用申请”中登记领件</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- ============================ 批次登记/修订弹窗 ============================ -->
    <div v-if="batchModal.open" class="modal-backdrop" data-testid="rc-batch-modal">
      <form class="modal rc-modal" @submit.prevent="submitBatchModal">
        <h3>{{ batchModal.mode === 'create' ? '登记试剂批次台账' : `修订 ${batchModal.batchNo} 有效期` }}</h3>
        <template v-if="batchModal.mode === 'create'">
          <label class="create-field"><span>批次编号 *</span>
            <input v-model="batchModal.form.batch_no" data-testid="rc-batch-form-no" placeholder="如 R15" required />
          </label>
          <label class="create-field"><span>试剂名称</span>
            <input v-model="batchModal.form.reagent_name" data-testid="rc-batch-form-name" placeholder="如 标定用基准试剂 R15" />
          </label>
          <label class="create-field"><span>有效期至</span>
            <input v-model="batchModal.form.expiry_date" type="date" data-testid="rc-batch-form-expiry" />
          </label>
          <div class="rc-form-row">
            <label class="create-field"><span>总量（份）</span>
              <input v-model.number="batchModal.form.total_qty" type="number" min="0" data-testid="rc-batch-form-total" />
            </label>
            <label class="create-field"><span>剩余可领（份）*</span>
              <input v-model.number="batchModal.form.remaining_qty" type="number" min="0" data-testid="rc-batch-form-remaining" required />
            </label>
          </div>
          <label class="create-field"><span>单位</span>
            <input v-model="batchModal.form.unit" data-testid="rc-batch-form-unit" />
          </label>
          <label class="create-field"><span>备注</span>
            <input v-model="batchModal.form.remark" data-testid="rc-batch-form-remark" />
          </label>
        </template>
        <template v-else>
          <label class="create-field"><span>新有效期至 *</span>
            <input v-model="batchModal.form.expiry_date" type="date" data-testid="rc-revise-form-expiry" required />
          </label>
          <label class="create-field"><span>修订原因</span>
            <input v-model="batchModal.form.remark" data-testid="rc-revise-form-remark" placeholder="如 有效期复核延长" />
          </label>
          <p class="rc-hint">已发放回执的有效期快照不会被改写。</p>
        </template>
        <div class="page-actions">
          <button class="btn" type="button" @click="batchModal.open = false">取消</button>
          <button class="btn primary" data-testid="rc-batch-submit" type="submit" :disabled="submitting">{{ submitting ? '提交中…' : '保存' }}</button>
        </div>
      </form>
    </div>

    <!-- ============================ 新建申请弹窗 ============================ -->
    <div v-if="appModal.open" class="modal-backdrop" data-testid="rc-app-modal">
      <form class="modal rc-modal" @submit.prevent="submitAppModal">
        <h3>新建批次领用申请</h3>
        <div class="rc-form-row">
          <label class="create-field"><span>申请人 *（甲/乙等）</span>
            <input v-model="appModal.form.applicant" data-testid="rc-app-form-applicant" placeholder="如 甲" required />
          </label>
          <label class="create-field"><span>申请批次 *</span>
            <select v-model="appModal.form.batch_no" data-testid="rc-app-form-batch" required>
              <option value="" disabled>选择批次</option>
              <option v-for="b in batches" :key="b.batch_no" :value="b.batch_no">
                {{ b.batch_no }}（剩余 {{ b.remaining_qty }}{{ b.unit || '份' }}，有效期 {{ b.expiry_date || '—' }}）
              </option>
            </select>
          </label>
        </div>
        <div class="rc-form-row">
          <label class="create-field"><span>数量（份）</span>
            <input v-model.number="appModal.form.qty" type="number" min="1" data-testid="rc-app-form-qty" />
          </label>
          <label class="create-field"><span>原申请单号/幂等号（重试凭此查询）</span>
            <input v-model="appModal.form.request_id" data-testid="rc-app-form-request" placeholder="留空则系统生成" />
          </label>
        </div>
        <label class="create-field"><span>关联标定单号（可选）</span>
          <input v-model="appModal.form.calibration_no" data-testid="rc-app-form-cal" placeholder="如 CAL-R15-001" />
        </label>
        <div class="rc-checks">
          <label><input type="checkbox" v-model="appModal.form.materials_complete" data-testid="rc-app-form-materials" /> 材料带齐</label>
          <label><input type="checkbox" v-model="appModal.form.auto_claim" data-testid="rc-app-form-auto" /> 提交后立即登记领件回包（原子扣量）</label>
          <label><input type="checkbox" v-model="appModal.form.expiry_checked" data-testid="rc-app-form-expiry-checked" /> 回包已含有效期核对（不勾=未核完整领件）</label>
        </div>
        <label class="create-field"><span>回包号 callback_id（断线重投幂等用，可选）</span>
          <input v-model="appModal.form.callback_id" data-testid="rc-app-form-callback" placeholder="如 cb-jia-1" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="appModal.open = false">取消</button>
          <button class="btn primary" data-testid="rc-app-submit" type="submit" :disabled="submitting">{{ submitting ? '提交中…' : '提交申请' }}</button>
        </div>
      </form>
    </div>

    <!-- ============================ 登记领件/回包弹窗 ============================ -->
    <div v-if="receiveModal.open && receiveModal.app" class="modal-backdrop" data-testid="rc-receive-modal">
      <form class="modal rc-modal" @submit.prevent="submitReceive">
        <h3>登记领件 / 处理回包 — {{ receiveModal.app.app_no }}（{{ receiveModal.app.applicant }}）</h3>
        <label class="create-field"><span>领取批次</span>
          <select v-model="receiveModal.form.batch_no" data-testid="rc-receive-batch">
            <option v-for="b in batches" :key="b.batch_no" :value="b.batch_no">{{ b.batch_no }}（剩余 {{ b.remaining_qty }}）</option>
          </select>
        </label>
        <div class="rc-form-row">
          <label class="create-field"><span>数量</span>
            <input v-model.number="receiveModal.form.qty" type="number" min="1" data-testid="rc-receive-qty" />
          </label>
          <label class="create-field"><span>回包号（重投幂等）</span>
            <input v-model="receiveModal.form.callback_id" data-testid="rc-receive-callback" placeholder="同一回包重投返回同一回执" />
          </label>
        </div>
        <label class="rc-check"><input type="checkbox" v-model="receiveModal.form.expiry_checked" data-testid="rc-receive-expiry" /> 本次领件已完成有效期核对</label>
        <div class="page-actions">
          <button class="btn" type="button" @click="receiveModal.open = false">取消</button>
          <button class="btn primary" data-testid="rc-receive-submit" type="submit" :disabled="submitting">登记并扣减台账</button>
        </div>
      </form>
    </div>

    <!-- ============================ 更换批次弹窗 ============================ -->
    <div v-if="switchModal.open && switchModal.app" class="modal-backdrop" data-testid="rc-switch-modal">
      <form class="modal rc-modal" @submit.prevent="submitSwitch">
        <h3>原申请 {{ switchModal.app.app_no }} 更换批次</h3>
        <p class="rc-hint">原申请单号与历史缺量/领取结果保留；请按实际还可领取的份额选择批次。</p>
        <label class="create-field"><span>新批次 *</span>
          <select v-model="switchModal.form.batch_no" data-testid="rc-switch-batch" required>
            <option value="" disabled>选择可领批次</option>
            <option v-for="b in switchableBatches" :key="b.batch_no" :value="b.batch_no">
              {{ b.batch_no }}（剩余 {{ b.remaining_qty }}{{ b.unit || '份' }}，有效期 {{ b.expiry_date || '—' }}）
            </option>
          </select>
        </label>
        <label class="create-field"><span>更换原因</span>
          <input v-model="switchModal.form.reason" data-testid="rc-switch-reason" placeholder="如 R15 唯一份额已由他人领取" />
        </label>
        <label class="rc-check"><input type="checkbox" v-model="switchModal.form.expiry_checked" data-testid="rc-switch-expiry" /> 换批领取时已完成有效期核对</label>
        <div class="page-actions">
          <button class="btn" type="button" @click="switchModal.open = false">取消</button>
          <button class="btn primary" data-testid="rc-switch-submit" type="submit" :disabled="submitting">在原申请上换批并领取</button>
        </div>
      </form>
    </div>

    <!-- ============================ 新建标定单弹窗 ============================ -->
    <div v-if="calModal.open" class="modal-backdrop" data-testid="rc-cal-modal">
      <form class="modal rc-modal" @submit.prevent="submitCalModal">
        <h3>新建溶液标定单</h3>
        <div class="rc-form-row">
          <label class="create-field"><span>标定单号（留空自动）</span>
            <input v-model="calModal.form.标定单号" data-testid="rc-cal-form-no" placeholder="如 CAL-R15-001" />
          </label>
          <label class="create-field"><span>溶液名称 *</span>
            <input v-model="calModal.form.溶液名称" data-testid="rc-cal-form-name" required />
          </label>
        </div>
        <div class="rc-form-row">
          <label class="create-field"><span>标定日期 *</span>
            <input v-model="calModal.form.标定日期" type="date" data-testid="rc-cal-form-date" required />
          </label>
          <label class="create-field"><span>标定浓度</span>
            <input v-model="calModal.form.标定浓度" data-testid="rc-cal-form-conc" placeholder="如 0.1000 mol/L" />
          </label>
        </div>
        <label class="create-field"><span>标定经办人 / 负责人</span>
          <input v-model="calModal.form.负责人" data-testid="rc-cal-form-handler" placeholder="标定经办人" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="calModal.open = false">取消</button>
          <button class="btn primary" data-testid="rc-cal-submit" type="submit" :disabled="submitting">创建标定单</button>
        </div>
      </form>
    </div>

    <!-- ============================ 采用回执结账弹窗 ============================ -->
    <div v-if="adoptModal.open && adoptModal.row" class="modal-backdrop" data-testid="rc-adopt-modal">
      <form class="modal rc-modal" @submit.prevent="submitAdopt">
        <h3>标定单采用回执 {{ adoptModal.row.receipt_no }} 结账</h3>
        <div class="rc-adopt-snapshot">
          <div>申请人：{{ adoptModal.row.applicant }}</div>
          <div>当时批次：<strong>{{ adoptModal.row.batch_no }}</strong></div>
          <div>回执有效期（快照）：<strong data-testid="rc-adopt-expiry">{{ adoptModal.row.expiry_date }}</strong></div>
          <div>核对状态：{{ adoptModal.row.核对状态 }}</div>
        </div>
        <label class="rc-check"><input type="radio" value="existing" v-model="adoptModal.mode" data-testid="rc-adopt-existing" /> 采用到已有标定单</label>
        <label class="create-field" v-if="adoptModal.mode === 'existing'">
          <span>选择标定单 *</span>
          <select v-model="adoptModal.calRef" data-testid="rc-adopt-cal-select">
            <option value="" disabled>选择标定单</option>
            <option v-for="c in cals" :key="c.id" :value="String(c.id)">
              {{ c['标定单号'] || `CAL-${c.id}` }} · {{ c['溶液名称'] }} · {{ c.status }}
            </option>
          </select>
        </label>
        <label class="rc-check"><input type="radio" value="new" v-model="adoptModal.mode" data-testid="rc-adopt-new" /> 新建标定单并直接结账</label>
        <template v-if="adoptModal.mode === 'new'">
          <div class="rc-form-row">
            <label class="create-field"><span>标定单号</span>
              <input v-model="adoptModal.calForm.标定单号" data-testid="rc-adopt-cal-no" />
            </label>
            <label class="create-field"><span>溶液名称 *</span>
              <input v-model="adoptModal.calForm.溶液名称" data-testid="rc-adopt-cal-name" required />
            </label>
          </div>
          <div class="rc-form-row">
            <label class="create-field"><span>标定日期</span>
              <input v-model="adoptModal.calForm.标定日期" type="date" data-testid="rc-adopt-cal-date" />
            </label>
            <label class="create-field"><span>标定浓度</span>
              <input v-model="adoptModal.calForm.标定浓度" data-testid="rc-adopt-cal-conc" />
            </label>
          </div>
          <label class="create-field"><span>标定经办人</span>
            <input v-model="adoptModal.calForm.负责人" data-testid="rc-adopt-cal-handler" />
          </label>
        </template>
        <div class="page-actions">
          <button class="btn" type="button" @click="adoptModal.open = false">取消</button>
          <button class="btn primary" data-testid="rc-adopt-submit" type="submit" :disabled="submitting">确认标定并保留原回执</button>
        </div>
      </form>
    </div>

    <!-- ============================ 回执/申请详情抽屉 ============================ -->
    <div v-if="drawer.open" class="modal-backdrop" data-testid="rc-drawer" @click.self="drawer.open = false">
      <aside class="modal rc-drawer" role="dialog" aria-label="回执与申请轨迹">
        <div class="rc-drawer-head">
          <h3>{{ drawer.title }}</h3>
          <button class="btn ghost" data-testid="rc-drawer-close" type="button" @click="drawer.open = false">关闭</button>
        </div>
        <template v-if="drawer.app">
          <dl class="rc-detail">
            <dt>申请单号</dt><dd data-testid="rc-drawer-app-no">{{ drawer.app.app_no }}</dd>
            <dt>原申请幂等号</dt><dd>{{ drawer.app.request_id }}</dd>
            <dt>申请人</dt><dd>{{ drawer.app.applicant }}</dd>
            <dt>状态</dt><dd>{{ drawer.app.status }}</dd>
            <dt>申请/当前批次</dt><dd>{{ drawer.app.original_batch_no }} → {{ drawer.app.batch_no }}</dd>
            <dt>数量</dt><dd>{{ drawer.app.qty }}</dd>
            <dt>实际结果</dt><dd>{{ drawer.app.result?.message || (drawer.app.receipt ? `已领取 ${drawer.app.receipt.receipt_no}` : '尚未领取') }}</dd>
          </dl>
          <h4>领取回执（当时快照）</h4>
          <div v-for="r in drawer.app.receipts" :key="r.receipt_no" class="rc-receipt-card" data-testid="rc-drawer-receipt">
            <div><strong>{{ r.receipt_no }}</strong> <span class="rc-status" :data-status="r.核对状态">{{ r.核对状态 }}</span></div>
            <dl class="rc-detail">
              <dt>当时批次</dt><dd>{{ r.batch_no }}</dd>
              <dt>当时有效期（冻结）</dt><dd data-testid="rc-drawer-expiry">{{ r.expiry_date }}</dd>
              <dt>数量 / 扣后余量</dt><dd>{{ r.qty }} / {{ r.stock_after }}</dd>
              <dt>有效期核对人/时间</dt><dd>{{ r.expiry_verifier || '—' }} {{ r.expiry_verified_at || '' }}</dd>
              <dt>回包号</dt><dd>{{ r.callback_id || '—' }}</dd>
              <dt>标定采用</dt><dd>{{ r.adopted_cal_no || '未结账' }}</dd>
            </dl>
          </div>
          <h4>办理轨迹</h4>
          <ol class="rc-timeline" data-testid="rc-drawer-timeline">
            <li v-for="e in drawer.app.events" :key="e.id ?? `${e.kind}-${e.created_at}`">
              <span class="rc-tl-time">{{ e.created_at }}</span>
              <span class="rc-tl-kind">{{ eventLabel(e.kind) }}</span>
              <span class="rc-tl-detail">{{ eventDetail(e) }}</span>
            </li>
          </ol>
        </template>
        <template v-else-if="drawer.receipt">
          <dl class="rc-detail">
            <dt>回执号</dt><dd>{{ drawer.receipt.receipt_no }}</dd>
            <dt>申请单号</dt><dd>{{ drawer.receipt.app_no }}</dd>
            <dt>申请人</dt><dd>{{ drawer.receipt.applicant }}</dd>
            <dt>当时批次</dt><dd>{{ drawer.receipt.batch_no }}</dd>
            <dt>当时有效期（冻结）</dt><dd data-testid="rc-drawer-expiry">{{ drawer.receipt.expiry_date }}</dd>
            <dt>数量</dt><dd>{{ drawer.receipt.qty }}</dd>
            <dt>核对状态</dt><dd>{{ drawer.receipt.核对状态 }}</dd>
            <dt>核对人/时间</dt><dd>{{ drawer.receipt.expiry_verifier || '—' }} {{ drawer.receipt.expiry_verified_at || '' }}</dd>
            <dt>标定单</dt><dd>{{ drawer.receipt.adopted_cal_no || '未结账' }}</dd>
          </dl>
          <h4>办理轨迹</h4>
          <ol class="rc-timeline">
            <li v-for="e in drawer.receipt.events || []" :key="e.id ?? `${e.kind}-${e.created_at}`">
              <span class="rc-tl-time">{{ e.created_at }}</span>
              <span class="rc-tl-kind">{{ eventLabel(e.kind) }}</span>
              <span class="rc-tl-detail">{{ eventDetail(e) }}</span>
            </li>
          </ol>
        </template>
      </aside>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  rcApi,
  type ApplicationRow,
  type BatchRow,
  type CalibrationListItem,
  type CalibrationRow,
  type ReceiptRow,
  type RcEvent,
} from '@/api/reconciliation'

const props = withDefaults(defineProps<{ initialTab?: string }>(), { initialTab: 'batches' })

const APP_STATUSES = ['待办理', '缺量待换批', '已领取', '已结账']
const tabs = [
  { key: 'batches', label: '试剂剩余台账' },
  { key: 'apps', label: '批次领用申请' },
  { key: 'list', label: '标定领用清单' },
] as const

type TabKey = (typeof tabs)[number]['key']

const tab = ref<TabKey>((['batches', 'apps', 'list'].includes(props.initialTab) ? props.initialTab : 'batches') as TabKey)
const loading = ref(false)
const submitting = ref(false)
const error = ref('')
const notice = ref('')

const batches = ref<BatchRow[]>([])
const apps = ref<ApplicationRow[]>([])
const calRows = ref<CalibrationListItem[]>([])
const cals = ref<CalibrationRow[]>([])
const snap = ref<{ remaining_total?: number; receipt_count?: number; pending_check?: number; settled?: number }>({})

const queryKey = ref('')
const appFilter = reactive({ applicant: '', status: '' })

const batchModal = reactive({
  open: false,
  mode: 'create' as 'create' | 'revise',
  batchNo: '',
  form: reactive({ batch_no: '', reagent_name: '', expiry_date: '', total_qty: 1, remaining_qty: 1, unit: '份', remark: '' }),
})
const appModal = reactive({
  open: false,
  form: reactive({
    applicant: '', batch_no: '', qty: 1, request_id: '', calibration_no: '',
    materials_complete: false, auto_claim: true, expiry_checked: false, callback_id: '',
  }),
})
const receiveModal = reactive({
  open: false,
  app: null as ApplicationRow | null,
  form: reactive({ batch_no: '', qty: 1, callback_id: '', expiry_checked: false }),
})
const switchModal = reactive({
  open: false,
  app: null as ApplicationRow | null,
  form: reactive({ batch_no: '', reason: '', expiry_checked: true }),
})
const calModal = reactive({
  open: false,
  form: reactive({ 标定单号: '', 溶液名称: '', 标定日期: today(), 标定浓度: '', 负责人: '标定经办人' }),
})
const adoptModal = reactive({
  open: false,
  row: null as CalibrationListItem | null,
  mode: 'existing' as 'existing' | 'new',
  calRef: '',
  calForm: reactive({ 标定单号: '', 溶液名称: '', 标定日期: today(), 标定浓度: '', 负责人: '标定经办人' }),
})
const drawer = reactive({
  open: false,
  title: '',
  app: null as ApplicationRow | null,
  receipt: null as ReceiptRow | null,
})

const filteredApps = computed(() => {
  return apps.value.filter((a) => {
    if (appFilter.applicant && !a.applicant.includes(appFilter.applicant.trim())) return false
    if (appFilter.status && a.status !== appFilter.status) return false
    return true
  })
})

const switchableBatches = computed(() =>
  batches.value.filter((b) => b.remaining_qty > 0).sort((a, b) => a.batch_no.localeCompare(b.batch_no)),
)

function today(): string {
  return new Date().toISOString().slice(0, 10)
}

function flash(message: string) {
  notice.value = message
  window.setTimeout(() => {
    if (notice.value === message) notice.value = ''
  }, 5000)
}

async function run<T>(task: () => Promise<T>, success?: (value: T) => void): Promise<T | undefined> {
  error.value = ''
  submitting.value = true
  try {
    const value = await task()
    success?.(value)
    return value
  } catch (e) {
    error.value = e instanceof Error ? e.message : '对账操作失败'
    return undefined
  } finally {
    submitting.value = false
  }
}

async function loadBatches() {
  const data = await rcApi.listBatches()
  batches.value = data.items
}
async function loadApps() {
  const params: Record<string, string> = {}
  if (appFilter.applicant.trim()) params.applicant = appFilter.applicant.trim()
  if (appFilter.status) params.status = appFilter.status
  const data = await rcApi.listApplications(params)
  apps.value = data.items
}
async function loadCalRows() {
  const [list, calList, snapshot] = await Promise.all([
    rcApi.calibrationList(),
    rcApi.listCalibrations(),
    rcApi.snapshot(),
  ])
  calRows.value = list.items
  cals.value = calList.items
  snap.value = snapshot
}
async function reloadAll() {
  loading.value = true
  error.value = ''
  try {
    await Promise.all([loadBatches(), loadApps(), loadCalRows()])
  } catch (e) {
    error.value = e instanceof Error ? e.message : '对账数据读取失败'
  } finally {
    loading.value = false
  }
}

function switchTab(key: TabKey) {
  tab.value = key
  error.value = ''
  if (key === 'list') void loadCalRows()
  if (key === 'apps') void loadApps()
  if (key === 'batches') void loadBatches()
}

function resetAppFilter() {
  appFilter.applicant = ''
  appFilter.status = ''
  void loadApps()
}

// ------------------------------------------------------------------ 批次弹窗
function openBatchModal() {
  batchModal.mode = 'create'
  batchModal.batchNo = ''
  Object.assign(batchModal.form, {
    batch_no: '', reagent_name: '', expiry_date: today(), total_qty: 1,
    remaining_qty: 1, unit: '份', remark: '',
  })
  batchModal.open = true
}

function openReviseModal(b: BatchRow) {
  batchModal.mode = 'revise'
  batchModal.batchNo = b.batch_no
  Object.assign(batchModal.form, { expiry_date: b.expiry_date || today(), remark: '' })
  batchModal.open = true
}

async function submitBatchModal() {
  if (batchModal.mode === 'create') {
    const f = batchModal.form
    const result = await run(() =>
      rcApi.registerBatch({
        batch_no: f.batch_no.trim(),
        reagent_name: f.reagent_name.trim(),
        expiry_date: f.expiry_date,
        total_qty: Number(f.total_qty) || 0,
        remaining_qty: Number(f.remaining_qty) || 0,
        unit: f.unit || '份',
        remark: f.remark,
      }),
    )
    if (result) {
      batchModal.open = false
      flash(result.message || '批次台账已登记')
      await reloadAll()
    }
  } else {
    const result = await run(() =>
      rcApi.reviseExpiry(batchModal.batchNo, {
        expiry_date: batchModal.form.expiry_date,
        remark: batchModal.form.remark,
        operator: '标定经办人',
      }),
    )
    if (result) {
      batchModal.open = false
      flash(result.message || `批次 ${batchModal.batchNo} 有效期已修订，历史回执快照不变`)
      await reloadAll()
    }
  }
}

// ------------------------------------------------------------------ 申请弹窗
function openAppModal() {
  Object.assign(appModal.form, {
    applicant: '', batch_no: batches.value[0]?.batch_no || '', qty: 1, request_id: '',
    calibration_no: '', materials_complete: false, auto_claim: true,
    expiry_checked: false, callback_id: '',
  })
  appModal.open = true
}

async function submitAppModal() {
  const f = appModal.form
  const result = await run(() =>
    rcApi.createApplication({
      applicant: f.applicant.trim(),
      batch_no: f.batch_no,
      qty: Number(f.qty) || 1,
      request_id: f.request_id.trim(),
      calibration_no: f.calibration_no.trim(),
      materials_complete: f.materials_complete,
      auto_claim: f.auto_claim,
      expiry_checked: f.expiry_checked,
      callback_id: f.callback_id.trim(),
    }),
  )
  if (result) {
    appModal.open = false
    const grantMsg = result.grant?.message
    flash(result.ok ? grantMsg || result.message || `申请 ${result.app_no} 已受理` : '申请已提交')
    await reloadAll()
    if (result.status === '缺量待换批') {
      tab.value = 'apps'
    }
  }
}

async function submitQuery() {
  const key = queryKey.value.trim()
  if (!key) return
  const result = await run(() => rcApi.queryRequest(key))
  if (result) {
    drawer.title = `原申请查询 — ${result.app_no}`
    drawer.app = result as ApplicationRow
    drawer.receipt = null
    drawer.open = true
  }
}

// ------------------------------------------------------------------ 领件/回包
function openReceiveModal(a: ApplicationRow) {
  receiveModal.app = a
  Object.assign(receiveModal.form, {
    batch_no: a.batch_no, qty: a.qty, callback_id: a.receipt?.callback_id || '',
    expiry_checked: a.receipt?.expiry_verified || false,
  })
  receiveModal.open = true
}

async function submitReceive() {
  const app = receiveModal.app
  if (!app) return
  const f = receiveModal.form
  const result = await run(() =>
    rcApi.receive(app.app_no, {
      batch_no: f.batch_no,
      qty: Number(f.qty) || 1,
      callback_id: f.callback_id.trim(),
      expiry_checked: f.expiry_checked,
    }),
  )
  if (result) {
    receiveModal.open = false
    flash(result.message)
    await reloadAll()
  }
}

async function verifyExpiry(a: ApplicationRow) {
  const result = await run(() => rcApi.verifyExpiry(a.app_no, { verifier: '标定经办人' }))
  if (result) {
    flash(result.message || `回执 ${result.receipt.receipt_no} 已补上有效期核对`)
    await reloadAll()
  }
}

// ------------------------------------------------------------------ 换批次
function openSwitchModal(a: ApplicationRow) {
  switchModal.app = a
  const first = switchableBatches.value.find((b) => b.batch_no !== a.batch_no) || switchableBatches.value[0]
  Object.assign(switchModal.form, { batch_no: first?.batch_no || '', reason: '', expiry_checked: true })
  switchModal.open = true
}

async function submitSwitch() {
  const app = switchModal.app
  if (!app) return
  const f = switchModal.form
  const result = await run(() =>
    rcApi.switchBatch(app.app_no, {
      batch_no: f.batch_no,
      reason: f.reason,
      expiry_checked: f.expiry_checked,
    }),
  )
  if (result) {
    switchModal.open = false
    flash(result.message || '已在原申请上更换批次并领取')
    await reloadAll()
  }
}

// ------------------------------------------------------------------ 标定单/结账
function openCalModal() {
  Object.assign(calModal.form, { 标定单号: '', 溶液名称: '', 标定日期: today(), 标定浓度: '', 负责人: '标定经办人' })
  calModal.open = true
}

async function submitCalModal() {
  const f = calModal.form
  const result = await run(() =>
    rcApi.createCalibration({
      标定单号: f.标定单号.trim(),
      溶液名称: f.溶液名称.trim(),
      标定日期: f.标定日期,
      标定浓度: f.标定浓度,
      负责人: f.负责人 || '标定经办人',
    }),
  )
  if (result) {
    calModal.open = false
    flash(result.message || `标定单 ${result['标定单号']} 已创建`)
    await loadCalRows()
  }
}

function openAdoptModal(row: CalibrationListItem) {
  adoptModal.row = row
  adoptModal.mode = cals.value.length ? 'existing' : 'new'
  adoptModal.calRef = cals.value[0] ? String(cals.value[0].id) : ''
  Object.assign(adoptModal.calForm, {
    标定单号: '', 溶液名称: '', 标定日期: today(), 标定浓度: '', 负责人: '标定经办人',
  })
  adoptModal.open = true
}

async function submitAdopt() {
  const row = adoptModal.row
  if (!row) return
  let calRef: string | number = adoptModal.calRef
  if (adoptModal.mode === 'new') {
    const f = adoptModal.calForm
    const created = await run(() =>
      rcApi.createCalibration({
        标定单号: f.标定单号.trim(),
        溶液名称: f.溶液名称.trim(),
        标定日期: f.标定日期,
        标定浓度: f.标定浓度,
        负责人: f.负责人 || '标定经办人',
      }),
    )
    if (!created) return
    calRef = created.id
    await loadCalRows()
  }
  if (!calRef) {
    error.value = '请选择已有标定单或填写新标定单信息'
    return
  }
  const result = await run(() => rcApi.adoptReceipt(calRef, row.receipt_no, { operator: '标定经办人' }))
  if (result) {
    adoptModal.open = false
    flash(result.message || '标定单已采用原回执并确认')
    await reloadAll()
  }
}

// ------------------------------------------------------------------ 详情抽屉
async function openDrawerFromApp(a: ApplicationRow) {
  // 列表数据已含轨迹；再拉一次保证是最新结果（如回包重投后）。
  const fresh = await run(() => rcApi.getApplication(a.app_no))
  if (fresh) {
    drawer.title = `申请 ${fresh.app_no} 详情`
    drawer.app = fresh
    drawer.receipt = null
    drawer.open = true
  } else {
    drawer.title = `申请 ${a.app_no} 详情`
    drawer.app = a
    drawer.receipt = null
    drawer.open = true
  }
}

async function openReceiptDrawer(receiptNo: string) {
  const receipt = await run(() => rcApi.getReceipt(receiptNo))
  if (receipt) {
    drawer.title = `领取回执 ${receipt.receipt_no}`
    drawer.receipt = receipt
    drawer.app = (receipt.application as ApplicationRow | undefined) ?? null
    drawer.open = true
  }
}

function eventLabel(kind: string): string {
  const map: Record<string, string> = {
    application_created: '申请提交',
    collection_received: '领件回包/领取',
    shortage: '库存缺量',
    callback_retry: '回包重投',
    expiry_verified: '有效期核对',
    batch_switched: '原申请换批',
    calibration_created: '标定单创建',
    calibration_adopted: '标定采用回执结账',
    batch_registered: '批次登记',
    expiry_revised: '批次有效期修订',
    stock_adjusted: '台账余量调整',
  }
  return map[kind] || kind
}

function eventDetail(e: RcEvent): string {
  const d = e.detail || {}
  if (e.kind === 'shortage') return `申请 ${d.requested_qty} 份，实际可领 ${d.available} 份`
  if (e.kind === 'collection_received') {
    return `回执 ${d.receipt_no}｜批次 ${d.batch_no}｜冻结有效期 ${d.expiry_snapshot}｜扣后余量 ${d.stock_after}｜有效期核对=${d.expiry_checked ? '是' : '否'}`
  }
  if (e.kind === 'expiry_verified') return `回执 ${d.receipt_no} 核对人 ${d.verifier}，快照有效期 ${d.snapshot_expiry}`
  if (e.kind === 'batch_switched') return `${d.from_batch} → ${d.to_batch}（${d.reason || '缺量换批'}）`
  if (e.kind === 'callback_retry') return `回包 ${d.callback_id || ''} 重投：${d.message || '返回原回执，不重复扣量'}`
  if (e.kind === 'calibration_adopted') return `标定单 ${d.calibration_no || d.calibration_id} 采用回执 ${d.receipt_no}，快照 ${d.snapshot_expiry}`
  if (e.kind === 'expiry_revised') return `${d.old_expiry} → ${d.new_expiry}${d.remark ? `（${d.remark}）` : ''}`
  if (e.kind === 'application_created') return `申请人 ${d.applicant}｜批次 ${d.batch_no}｜数量 ${d.qty}`
  return Object.entries(d).map(([k, v]) => `${k}=${String(v)}`).join('，')
}

onMounted(reloadAll)
</script>

<style scoped>
.rc-panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 16px;
  margin: 12px 0 18px;
}
.rc-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}
.rc-title h3 {
  margin: 0;
  font-size: 17px;
}
.rc-title p {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 12.5px;
  max-width: 760px;
  line-height: 1.6;
}
.rc-head-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.rc-tabs {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 14px 0 12px;
  border-bottom: 1px solid var(--border);
  flex-wrap: wrap;
}
.rc-tab {
  border: 1px solid transparent;
  background: transparent;
  padding: 7px 14px;
  border-radius: 8px 8px 0 0;
  cursor: pointer;
  font-size: 13.5px;
  color: var(--muted);
}
.rc-tab.active {
  color: var(--brand);
  border-color: var(--border);
  border-bottom-color: #fff;
  background: #f0f6ff;
  font-weight: 600;
}
.rc-snapshot {
  margin-left: auto;
  font-size: 12px;
  color: var(--muted);
  padding-bottom: 8px;
}
.rc-banner {
  background: #fef3f2;
  border: 1px solid #fecdca;
  padding: 8px 12px;
  border-radius: 8px;
}
.rc-notice {
  background: #ecfdf3;
  border: 1px solid #abefc6;
  color: #067647;
  padding: 8px 12px;
  border-radius: 8px;
  font-size: 13px;
}
.rc-table {
  font-size: 12.5px;
}
.rc-table th,
.rc-table td {
  padding: 7px 8px;
  vertical-align: top;
}
.rc-muted {
  color: var(--muted);
}
.rc-ok {
  color: #067647;
  font-weight: 600;
}
.rc-warn {
  color: #b54708;
  font-weight: 600;
}
.rc-qty {
  font-weight: 700;
  color: #175cd3;
}
.rc-qty.zero {
  color: #b42318;
}
.rc-row-zero {
  background: #fff7f6;
}
.rc-status {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  background: #eef2f6;
  color: #475467;
  white-space: nowrap;
}
.rc-status[data-status='已领取'],
.rc-status[data-status='有效期已核对'] {
  background: #ecfdf3;
  color: #067647;
}
.rc-status[data-status='已结账'],
.rc-status[data-status='已计入标定（已结账）'] {
  background: #e0f2fe;
  color: #0369a1;
}
.rc-status[data-status='缺量待换批'],
.rc-status[data-status='凭证待有效期核对'],
.rc-status[data-status='待有效期核对'] {
  background: #fffaeb;
  color: #b54708;
}
.rc-status[data-status='已核对待结账'] {
  background: #f0f6ff;
  color: #175cd3;
}
.rc-link-warn {
  color: #b54708;
}
.rc-link-primary {
  font-weight: 600;
}
.rc-actions-cell {
  flex-wrap: wrap;
  gap: 4px 8px;
  max-width: 230px;
}
.rc-filter {
  margin-bottom: 10px;
}
.rc-list-head {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}
.rc-hint,
.rc-hint-inline {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}
.rc-hint {
  margin: 8px 2px 0;
}
.rc-form-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.rc-checks {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 4px 0 10px;
  font-size: 13px;
}
.rc-check,
.rc-checks label {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
.rc-modal {
  width: min(620px, 100%);
}
.rc-drawer {
  width: min(720px, 100%);
  max-height: 88vh;
  overflow: auto;
}
.rc-drawer-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}
.rc-drawer-head h3 {
  margin: 0;
  font-size: 16px;
}
.rc-detail {
  display: grid;
  grid-template-columns: 130px 1fr;
  gap: 4px 10px;
  margin: 8px 0;
  font-size: 13px;
}
.rc-detail dt {
  color: var(--muted);
}
.rc-detail dd {
  margin: 0;
  word-break: break-all;
}
.rc-receipt-card {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 12px;
  margin: 8px 0;
  background: #fafcff;
}
.rc-adopt-snapshot {
  border: 1px dashed var(--border);
  border-radius: 8px;
  padding: 10px 12px;
  margin: 8px 0 12px;
  font-size: 13px;
  line-height: 1.9;
  background: #f8fafc;
}
.rc-timeline {
  list-style: none;
  padding: 0;
  margin: 8px 0;
  border-left: 2px solid var(--border);
}
.rc-timeline li {
  position: relative;
  padding: 4px 0 10px 14px;
  font-size: 12.5px;
}
.rc-timeline li::before {
  content: '';
  position: absolute;
  left: -5px;
  top: 8px;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--brand);
}
.rc-tl-time {
  color: var(--muted);
  margin-right: 8px;
  font-variant-numeric: tabular-nums;
}
.rc-tl-kind {
  font-weight: 600;
  margin-right: 8px;
}
.rc-tl-detail {
  color: #475467;
}
.rc-snapshot-expiry {
  font-variant-numeric: tabular-nums;
}
</style>
