# 实验记录协作台

实验室人员协同管理实验方案、试剂配制批次和观测记录，按项目归属核对实验结论。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 实验项目 | `project` | 实验项目 | 项目名称、立项日期、研究目标 |
| 实验方案 | `protocol` | 实验方案 | 方案编号、方案版本、适用范围 |
| 试剂配制 | `reagent` | 试剂配制 | 试剂名称、配制日期、批次编号 |
| 样本登记 | `sample` | 样本 | 样本编号、样本类型、采集日期 |
| 观测记录 | `observation` | 观测记录 | 观测时间、观测指标、测量数值 |
| 仪器校准 | `instrument` | 仪器校准 | 仪器名称、校准日期、校准结果 |
| 实验结论 | `conclusion` | 实验结论 | 结论编号、关联方案、结论摘要 |
| 偏差记录 | `deviation` | 偏差记录 | 偏差描述、发现时间、影响评估 |
| 温控日志 | `temperature` | 温控日志 | 记录时间、设定温度、实际温度 |
| 耗材领用 | `consumable` | 耗材领用 | 耗材名称、领用数量、领用日期 |
| 标本制作 | `specimen` | 标本制作 | 标本编号、来源样本、制作方法 |
| 培养监测 | `culture` | 培养监测 | 培养基批号、接种日期、生长状态 |
| 灭菌记录 | `sterilization` | 灭菌记录 | 灭菌方法、灭菌温度、持续时间 |
| 溶液标定 | `solution` | 溶液标定 | 溶液名称、标定日期、标定浓度 |
| 检测方法 | `method` | 检测方法 | 方法编号、方法来源、适用范围 |
| 方法验证 | `validation` | 方法验证 | 验证方法、验证参数、回收率值 |
| 废液处理 | `waste` | 废液处理 | 废液类型、产生日期、处理方式 |
| 安全巡检 | `safety` | 安全巡检 | 巡检日期、巡检区域、隐患描述 |
| 标准物质 | `reference` | 标准物质 | 物质名称、证书编号、定值日期 |
| 同行评审 | `review` | 同行评审 | 评审编号、评审意见、评审日期 |

## 批次领用对账（试剂配制 × 溶液标定）

试剂配制页内置「批次领用对账」面板（溶液标定页默认打开「标定领用清单」页签），
把**试剂剩余台账**、**批次领用申请/领取回执**与**溶液标定单**串成一条可对账链路：

- 批次台账按 `批次编号` 维护总量与剩余可领（题述演示数据：`R15` 仅剩 1 份、`R16` 备用 4 份，
  首次启动自动建账，可用 `POST /api/reconciliation/batches` 覆盖置数）。
- 领用申请以客户端 `request_id`（或系统 `LY-xxxxxx` 申请单号）幂等；提交即按原子条件扣量
  发放回执，也可先建申请再用「登记领件/回包」上报。
- 余量扣减在单个 SQLite 写事务内用
  `UPDATE rc_batch SET remaining_qty=remaining_qty-? WHERE batch_no=? AND remaining_qty>=?`
  并校验 rowcount，并发提交不会超发：R15 余量为 1 时甲、乙各领 1，只有一份量会被承诺。
- 领取回执在发放时**冻结当时的批次号与有效期**；之后「修订批次有效期」只改台账当前值，
  已确认标定单采用的回执仍能回查当时快照。
- 回执缺「有效期核对」时不计入标定已使用，也不能被标定单采用结账；
  申请人凭**原回执**补核对即可，不换回执、不产生新扣量。
- 回包（领件结果回调）按 `callback_id` 与申请单号幂等：断线重投返回同一张回执，
  余量不二次扣减；凭原申请/幂等号可查实际领取结果与完整轨迹。
- 批次不足时在**原申请单号**上更换批次（如乙从 R15 换到 R16），
  申请历史保留 `申请提交 → 缺量 → 换批 → 领取` 事件链。
- 标定经办人在「标定领用清单」对已核对回执执行「采用回执结账」，
  会创建/确认 `solution` 标定单并把回执快照（批次、有效期、回执号）写回标定记录；
  领用结果同步出 `GET /api/reconciliation/calibration-list`。

主要接口（同时提供 `/api/requisition/...`、`/api/requisitions/...`、`/api/batches`
等兼容路径，请求体兼容中文字段）：

| 动作 | 方法与路径 |
| --- | --- |
| 批次台账列表/登记 | `GET/POST /api/reconciliation/batches` |
| 修订批次有效期 | `POST /api/reconciliation/batches/{batch_no}/revise-expiry` |
| 领用申请列表/提交 | `GET/POST /api/reconciliation/applications` |
| 凭原申请查结果 | `GET /api/reconciliation/applications/by-request/{request_id}` |
| 登记领件/处理回包（幂等） | `POST /api/reconciliation/callbacks` 或 `/applications/{app_no}/receive` |
| 原回执补有效期核对 | `POST /api/reconciliation/applications/{app_no}/verify-expiry` |
| 原申请更换批次 | `POST /api/reconciliation/applications/{app_no}/switch-batch` |
| 回执回查（冻结快照） | `GET /api/reconciliation/receipts/{receipt_no}` |
| 标定领用清单 | `GET /api/reconciliation/calibration-list` |
| 标定单创建/采用回执结账 | `POST /api/reconciliation/calibrations`、`POST /calibrations/{id}/adopt-receipt` |

对账域状态保存在同一 SQLite 库的 `rc_batch / rc_application / rc_receipt / rc_event`
表中（`WORKBENCH_DB` 可改库路径），并把批次/标定同步镜像到通用 `reagent`、`solution`
模块记录，因此原有列表、导出与动作接口同样能看到对账结果。

验收：

```bash
make test-backend          # 含 tests/test_reconciliation_r15.py 的 8 个场景用例
# 先 make backend 起服务（建议用全新 WORKBENCH_DB），再：
make scenario-r15          # scripts/scenario_r15_http.py，27 项 HTTP 断言
```

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
