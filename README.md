# 案例归因台

本地文本分类模型根据标注案例判断问题归属类别，展示判断依据，并将低置信度预测交给人工复核。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/views/RerunView.vue          补跑结果联专用页面
│   ├── src/data/modules.ts              18个通用业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/rerun.py     补跑结果联专用接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/rerun.py    补跑提交、回包补领、批次结案
│   ├── app/services/base.py     共享服务骨架
│   ├── app/store.py          内存数据仓库与示例数据
│   └── tests/test_rerun.py   补跑结果联验收测试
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
| 案例登记 | `case` | 案例 | 案例描述、收集渠道、收件日期 |
| 分类树 | `category` | 类别 | 类别名称、父级类别、判定说明 |
| 标注样本 | `annotation` | 标注样本 | 案例编号、标注类别、标注人员 |
| 模型版本 | `model` | 模型版本 | 版本号、训练日期、训练样本数 |
| 预测结果 | `prediction` | 预测结果 | 案例编号、预测类别、置信度 |
| 置信度规则 | `confidence` | 置信度规则 | 规则名称、最低阈值、适用类别 |
| 人工复核 | `review` | 人工复核 | 预测编号、复核人员、复核意见 |
| 纠错反馈 | `feedback` | 纠错反馈 | 预测编号、错误说明、正确类别 |
| 性能指标 | `metric` | 性能指标 | 指标名称、当前值、基线值 |
| 实体提取 | `entity` | 实体提取 | 案例编号、实体名称、实体类型 |
| 关键词映射 | `keyword` | 关键词映射 | 关键词、映射类别、权重系数 |
| 批量处理 | `batch` | 批量处理 | 任务名称、案例数量、开始时间 |
| 补跑结果联 | `rerun` | 补跑案例 | 批次编号、案例编号、处理原因、补跑轮次、模型版本 |
| 数据来源 | `source` | 数据来源 | 来源名称、来源类型、接入方式 |
| 导出报告 | `export` | 导出报告 | 报告名称、时间范围、包含类别 |
| 审计追踪 | `audit` | 审计追踪 | 操作时间、操作类型、操作人员 |
| 阈值配置 | `threshold` | 阈值配置 | 配置名称、阈值参数、生效范围 |
| 重训触发 | `retrain` | 重训触发 | 触发原因、触发时间、新增样本数 |
| 对比视图 | `comparison` | 对比视图 | 对比名称、版本A、版本B |
| 标签建议 | `tag` | 标签建议 | 案例编号、建议标签、关联案例 |
| 超时提醒 | `overdue` | 超时提醒 | 案例编号、超时时长、提醒次数 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 补跑结果联（失败分类请求补跑）

批量任务出现部分失败时，运营员在「补跑结果联」（`/rerun`）打开已开始的批次，
逐案核对处理原因，并多选失败项一次提交补跑。示例批次 `BATC-0004` 预置了三种结果：
首跑已交付、模型完成但回包断线、模型运行失败。

领域约束（见 `app/services/rerun.py`）：

- 有效预测按（批次编号, 案例编号）幂等，每批次每案例只计算一次实际提交的结果；
- 已交付预测保留原类别、模型版本与案例归属，重复补跑直接拒绝、不覆盖；
- 模型已受理但回包丢失的结果保留在补跑记录里，异常退出后可补领旧结果；
- 批次结案在服务端汇总整组完结状态，低分预测只写一次人工复核待办；
- 结案后案例锁定，不能再补跑；补跑状态只能经专用接口流转，通用动作接口已拦截。

专用接口（路由 `app/routers/rerun.py`）：

| 方法与路径 | 用途 |
| --- | --- |
| `GET /api/rerun/batches/{id}` | 批次逐案状态、补跑轨迹与整组汇总 |
| `GET /api/rerun/batches/{id}/cases/{case}` | 单案例补跑详情与关联预测、复核待办 |
| `GET /api/rerun/predictions/{case}/trace` | 预测详情页按补跑结果联登记恢复结果 |
| `POST /api/rerun/batches/{id}/submit` | 多选失败项一次提交（`simulate`: success/drop/fail） |
| `POST /api/rerun/batches/{id}/cases/{case}/claim` | 补领已受理未送达的类别结果 |
| `POST /api/rerun/batches/{id}/close` | 汇总结案并登记低分复核待办 |

后端验收测试（仅用标准库，无额外依赖）：

```bash
cd backend
python3 -m unittest tests.test_rerun -v
```
