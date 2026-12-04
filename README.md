# 租约调度网关

接收执行请求，按任务类型分配带过期时间的租约并核对抗体回执与超时回收。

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
| 接收端点 | `endpoint` | 接收端点 | 端点地址、协议类型、认证方式 |
| 租约分配 | `lease` | 租约 | 租约编号、任务类型、分配时间 |
| 回执核验 | `callback` | 回执 | 回执编号、关联租约、回执状态 |
| 超时回收 | `timeout` | 超时回收 | 租约编号、超时时长、回收时间 |
| 队列管理 | `queue` | 队列 | 队列名称、最大长度、当前积压 |
| 重试策略 | `retry` | 重试策略 | 策略名称、最大次数、退避间隔 |
| 流量控制 | `throttle` | 流量控制 | 控制名称、窗口时长、请求上限 |
| 执行器状态 | `worker` | 执行器 | 执行器编号、运行状态、当前任务 |
| 路由规则 | `routing` | 路由规则 | 规则名称、匹配条件、目标队列 |
| 审计日志 | `audit` | 审计日志 | 事件时间、事件类型、租约编号 |
| 黑名单 | `blacklist` | 黑名单 | 来源标识、封禁原因、封禁时间 |
| 配额配置 | `quota` | 配额 | 配额名称、周期类型、最大调用 |
| 定时任务 | `schedule` | 定时任务 | 任务名称、cron表达式、上次执行 |
| 依赖检查 | `dependency` | 依赖检查 | 检查名称、前置任务、超时阈值 |
| 优雅停服 | `drain` | 优雅停服 | 停服时间、排空窗口、未完成任务 |
| 告警规则 | `alert` | 告警规则 | 规则名称、监控指标、告警阈值 |
| 检查点 | `checkpoint` | 检查点 | 检查点名称、快照时间、恢复位置 |
| 死信队列 | `deadletter` | 死信 | 死信编号、原始队列、失败原因 |
| 命名空间 | `namespace` | 命名空间 | 空间名称、隔离级别、资源限制 |
| 熔断规则 | `circuit` | 熔断规则 | 规则名称、失败阈值、半开探测 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 配额周期结算（额度结算单）

配额配置页在原台账清单之外，新增按配额周期（如 Q7）展示的**额度结算视图**
（`frontend/src/views/QuotaSettlement.vue`），逐笔列示结算单上的占用、归还与待核事项。

领域逻辑在 `backend/app/services/settlement.py`（单例 `settlement`，同时注册为
`quota_ledger` / `quota_settlement` / `settlement` 服务），数据以周期结算单行
存于 `modules` 表的 `quota_ledger` 记录中，跨模块写入（租约登记 → 结算单 →
配额台账）通过 `Store.module_records` 复用同一事务原子提交。

核心口径与规则：

- 周期开立时给定额度上限（Q7 开 5 次即 `额度上限=5`）；
  `余额 = 额度上限 − 未归还占用数量（含已占用、待核、已核销）`。
- 租约分配提交（`POST /api/lease`）时按 `任务类型`/`配额周期` 命中周期，
  依据结算单建立唯一**占用编号**（`OCC-<周期>-<序号>`）并发出首次启动答复；
  同一占用编号重复扣减幂等，只扣一次。
- 撤回租约经 `POST /api/lease/{id}/actions`（`撤回记录`）回写结算单：
  已有启动答复但启动回执迟到的占用转入**待核**，额度保留、不得转给下一份登记，
  无争议余额仍可继续发放；无启动证据或补送「未启动」凭据的占用直接**归还**。
- 执行器重连后按原号补送凭据（`.../occupations/{编号}/receipt`，
  `credential=启动|未启动`）；当班人员据此 `reconcile`（核销，额度确认消耗）
  或 `release`（归还，额度退回，重复归还幂等）。
- 周期 `close`（结束）时按同一口径冻结快照；之后重新打开
  `GET /api/quota/settlement?period=Q7` 仍返回原周期计算结果，且冻结周期拒绝新占用。
- 尚未建立占用的租约执行 `租约确认` 会被拒绝（`ok=false`）。

主要接口（均有别名路径，详见 `backend/app/routers/settlement.py`）：

```text
GET  /api/quota/periods                         周期摘要列表
POST /api/quota/periods                          开立周期 {周期, 额度上限}
GET  /api/quota/settlement?period=Q7             周期结算视图（占用/归还/待核/余额）
GET  /api/quota/settlement/Q7                    同上（路径参数）
POST /api/quota/periods/Q7/close                 结束并冻结周期
POST /api/quota/periods/Q7/occupations           按编号幂等占用
POST /api/quota/periods/Q7/occupations/<号>/startup-reply
POST /api/quota/periods/Q7/occupations/<号>/receipt   {credential: 启动|未启动}
POST /api/quota/periods/Q7/occupations/<号>/reconcile
POST /api/quota/periods/Q7/occupations/<号>/release
POST /api/quota/settlement/action                中文动作名统一分派入口
```

验收剧本的服务级回归见 `backend/tests/test_quota_settlement.py`
（Q7 开 5 登记两份 → 两个占用编号与余额 3；结束后视图仍为 3；
撤回第一份产生唯一待核且不二次发放；补送凭据后核销/归还，下一份按实际额度办理；
无占用租约确认失败）。

