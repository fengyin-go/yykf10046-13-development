"""补跑结果联领域服务。

负责批量分类任务失败案例的补跑入口、断线回包补领、批次结案与低分复核待办。
关键约束：
- 每批次每个案例只有一个有效预测，键为（批次编号, 案例编号），重复补跑幂等；
- 已交付预测保留原类别、模型版本与案例归属，补跑不覆盖、不重复计算；
- 模型受理后回包丢失的结果可凭补跑记录补领；
- 低分预测在批次结案汇总时只写一次人工复核待办。

store.edit 只持久化当前模块，因此本服务把跨模块写入拆成独立事务：
rerun 事务内只改补跑结果联并收集预测/复核/批次的写入意图，事务外逐模块落库。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 补跑结果联逐案状态
DELIVERED = "已交付"          # 首跑已交付，不允许再补跑
RECOVERED = "已恢复"          # 补跑/补领后结果已送达
DROPPED = "断线未送达"        # 模型已受理但回包丢失
FAILED = "运行失败"           # 模型运行失败，无结果
RERUNNING = "补跑中"          # 已受理，等待模型回包
CLOSED = "已结案"             # 批次结案，案例锁定

OPEN_CASE_STATUSES = (DROPPED, FAILED, RERUNNING)

# 模拟模型回包的三种情形
SIMULATE_SUCCESS = "success"   # 受理并当场送达
SIMULATE_DROP = "drop"         # 受理但回包丢失，等待补领
SIMULATE_FAIL = "fail"         # 模型运行失败

# 确定性的补跑结果：同一案例同一轮次多次提交得到一致的类别与置信度
RESULT_PRESETS: dict[str, tuple[str, float]] = {
    "CASE-A102": ("网络故障", 78.0),
    "CASE-A103": ("套餐争议", 45.0),   # 低于阈值，结案后进入人工复核
}
DEFAULT_RESULT = ("服务咨询", 82.0)
LOW_REVIEW_THRESHOLD = 60.0


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class RerunService(BaseModuleService):
    MODULE = "rerun"
    ENTITY = "补跑结果联"
    OPERATION_TERM = "核对补跑"
    LIST_FIELDS = [
        "批次编号", "案例编号", "案例描述", "处理原因", "补跑轮次",
        "模型版本", "预测类别", "置信度", "受理时间", "送达时间", "负责人", "附注",
    ]
    REQUIRED_FIELDS = ["批次编号", "案例编号", "案例描述", "处理原因"]
    STATUS_ORDER = [DELIVERED, DROPPED, FAILED, RERUNNING, RECOVERED, CLOSED]
    ACTION_RULES = {"核对补跑": RECOVERED, "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ------------------------------------------------------------------ 查询
    def list_cases(self, batch_id: int | None = None) -> list[dict[str, Any]]:
        rows = store.rows(self.MODULE)
        if batch_id is not None:
            rows = [row for row in rows if int(row.get("批次id", -1)) == batch_id]
        return rows

    def _find_batch(self, batch_id: int) -> dict[str, Any] | None:
        return store.find("batch", batch_id)

    def _find_case(self, batch_id: int, case_code: str) -> dict[str, Any] | None:
        return next(
            (
                row for row in store.rows(self.MODULE)
                if int(row.get("批次id", -1)) == batch_id
                and str(row.get("案例编号")) == case_code
            ),
            None,
        )

    def _active_model_version(self) -> str:
        """当前在线模型取已确认模型里 id 最大的版本号。"""
        confirmed = [
            row for row in store.rows("model") if row.get("status") == "已确认"
        ]
        if not confirmed:
            return "未登记模型"
        return str(max(confirmed, key=lambda row: int(row.get("id", 0))).get("版本号"))

    def _threshold(self) -> float:
        for rule in store.rows("confidence"):
            if rule.get("status") == "已确认":
                value = _to_float(rule.get("最低阈值"), -1.0)
                if value >= 0:
                    return value
        return LOW_REVIEW_THRESHOLD

    @staticmethod
    def _attempts(case_row: dict[str, Any]) -> list[dict[str, Any]]:
        return case_row.setdefault("补跑记录", [])

    def _trace(self, batch_id: int) -> list[dict[str, Any]]:
        """汇总批次下每个案例的补跑轨迹（含首跑受理记录）。"""
        trace: list[dict[str, Any]] = []
        for case_row in self.list_cases(batch_id):
            for attempt in self._attempts(case_row):
                trace.append(
                    {
                        "案例编号": case_row["案例编号"],
                        "轮次": attempt.get("轮次"),
                        "请求编号": attempt.get("请求编号"),
                        "提交时间": attempt.get("提交时间"),
                        "模型版本": attempt.get("模型版本"),
                        "受理状态": attempt.get("受理状态"),
                        "送达状态": attempt.get("送达状态"),
                        "预测类别": attempt.get("预测类别", ""),
                        "置信度": attempt.get("置信度", ""),
                        "处理原因": attempt.get("处理原因", ""),
                    }
                )
        trace.sort(key=lambda item: (str(item["案例编号"]), int(item.get("轮次") or 0)))
        return trace

    @staticmethod
    def _summary(case_rows: list[dict[str, Any]]) -> dict[str, int]:
        summary = {
            "案例总数": len(case_rows),
            "已交付": 0,
            "已恢复": 0,
            "断线未送达": 0,
            "运行失败": 0,
            "补跑中": 0,
            "已结案": 0,
            "待补跑": 0,
        }
        for row in case_rows:
            status = str(row.get("status"))
            if status in summary:
                summary[status] += 1
            if status in OPEN_CASE_STATUSES:
                summary["待补跑"] += 1
        return summary

    def batch_detail(self, batch_id: int) -> dict[str, Any] | None:
        batch = self._find_batch(batch_id)
        if batch is None:
            return None
        case_rows = self.list_cases(batch_id)
        return {
            "batch": batch,
            "cases": case_rows,
            "trace": self._trace(batch_id),
            "summary": self._summary(case_rows),
        }

    def case_detail(self, batch_id: int, case_code: str) -> dict[str, Any] | None:
        case_row = self._find_case(batch_id, case_code)
        if case_row is None:
            return None
        prediction = self._effective_prediction(batch_id, case_code)
        return {
            "case": case_row,
            "attempts": self._attempts(case_row),
            "prediction": prediction,
            "review": self._find_review(prediction) if prediction else None,
        }

    def prediction_trace(self, case_code: str) -> dict[str, Any] | None:
        """预测详情页按补跑结果联登记的信息恢复结果与轨迹。"""
        case_row = next(
            (row for row in store.rows(self.MODULE) if row.get("案例编号") == case_code),
            None,
        )
        if case_row is None:
            return None
        batch_id = int(case_row["批次id"])
        prediction = self._effective_prediction(batch_id, case_code)
        return {
            "case": case_row,
            "attempts": self._attempts(case_row),
            "prediction": prediction,
            "review": self._find_review(prediction) if prediction else None,
        }

    # ------------------------------------------------------------ 补跑提交
    def submit_rerun(
        self,
        batch_id: int,
        case_codes: list[str],
        *,
        simulate: str = SIMULATE_SUCCESS,
        model_version: str | None = None,
        request_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """多选失败案例一次提交补跑。逐案受理、逐案返回处理原因。"""
        batch = self._find_batch(batch_id)
        if batch is None:
            return None, f"批次 {batch_id} 不存在或已归档"
        if simulate not in (SIMULATE_SUCCESS, SIMULATE_DROP, SIMULATE_FAIL):
            return None, "模拟方式只支持 success、drop、fail"

        # 去重，保持运营员选择顺序
        selected: list[str] = []
        for code in case_codes:
            code = str(code or "").strip()
            if code and code not in selected:
                selected.append(code)
        if not selected:
            return None, "请至少选择一个失败案例"

        request_no = request_id or (
            f"RR-{batch_id}-{'-'.join(selected)}-"
            f"{datetime.now().strftime('%H%M%S%f')}"
        )
        pending_specs: list[dict[str, Any]] = []

        with store.edit(self.MODULE):
            # 幂等：同一请求编号重复提交直接回放上次受理结果，不产生新预测
            previous = self._find_request_attempts(request_no)
            if previous:
                return {
                    "batch_id": batch_id,
                    "request_id": request_no,
                    "idempotent": True,
                    "results": [
                        self._attempt_result(self._case_of_attempt(attempt), attempt)
                        for attempt in previous
                    ],
                }, "该补跑请求已受理，回放上次受理结果"

            version = model_version or self._active_model_version()
            results: list[dict[str, Any]] = []
            for case_code in selected:
                outcome = self._submit_one(
                    batch_id, case_code, version, simulate, request_no
                )
                results.append(outcome["result"])
                if outcome.get("prediction_spec"):
                    pending_specs.append(outcome["prediction_spec"])
        # rerun 事务提交后，再把当场送达的结果登记为有效预测（独立事务、按键幂等）
        for spec in pending_specs:
            self._persist_prediction(spec)

        return {
            "batch_id": batch_id,
            "request_id": request_no,
            "idempotent": False,
            "results": results,
        }, "补跑请求已受理"

    def _find_request_attempts(self, request_no: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for row in store.rows(self.MODULE):
            for attempt in self._attempts(row):
                if attempt.get("请求编号") == request_no:
                    found.append(attempt)
        return found

    def _submit_one(
        self,
        batch_id: int,
        case_code: str,
        version: str,
        simulate: str,
        request_no: str,
    ) -> dict[str, Any]:
        case_row = self._find_case(batch_id, case_code)
        if case_row is None:
            return {
                "result": {
                    "案例编号": case_code,
                    "accepted": False,
                    "状态": "未找到",
                    "处理原因": "该案例不属于此批次，未受理",
                }
            }
        status = str(case_row.get("status"))
        if status in (DELIVERED, RECOVERED, CLOSED):
            return {
                "result": {
                    "案例编号": case_code,
                    "accepted": False,
                    "状态": status,
                    "处理原因": "结果已交付，保留原类别与版本，不重复计算",
                }
            }

        # 同一请求编号已为此案例建过受理记录时不重复建
        attempts = self._attempts(case_row)
        if any(attempt.get("请求编号") == request_no for attempt in attempts):
            existing = next(
                attempt for attempt in attempts if attempt.get("请求编号") == request_no
            )
            return {"result": self._attempt_result(case_row, existing)}

        round_no = int(case_row.get("补跑轮次", 0) or 0) + 1
        category, confidence = self._model_result(case_code, round_no)
        accepted_at = _now()

        if simulate == SIMULATE_FAIL:
            attempt = {
                "轮次": round_no,
                "请求编号": request_no,
                "提交时间": accepted_at,
                "模拟方式": simulate,
                "模型版本": version,
                "受理状态": "未受理",
                "送达状态": "失败",
                "预测类别": "",
                "置信度": "",
                "处理原因": "模型运行失败，未产生类别结果",
            }
            attempts.append(attempt)
            case_row["补跑轮次"] = round_no
            case_row["模型版本"] = version
            case_row["status"] = FAILED
            case_row["pending"] = True
            case_row["abnormal"] = True
            case_row["处理原因"] = "模型运行失败，未产生类别结果"
            return {"result": self._attempt_result(case_row, attempt)}

        # success / drop 都先被模型受理；drop 模拟回包断线
        delivered = simulate == SIMULATE_SUCCESS
        attempt = {
            "轮次": round_no,
            "请求编号": request_no,
            "提交时间": accepted_at,
            "模拟方式": simulate,
            "模型版本": version,
            "受理状态": "已受理",
            "送达状态": "已送达" if delivered else "未送达",
            "预测类别": category,
            "置信度": confidence,
            "处理原因": (
                "补跑结果已送达" if delivered
                else "模型完成但回包断线，类别结果未送达"
            ),
        }
        attempts.append(attempt)
        case_row["补跑轮次"] = round_no
        case_row["模型版本"] = version
        case_row["受理时间"] = accepted_at
        prediction_spec = None
        if delivered:
            prediction_spec = self._mark_delivered(case_row, attempt)
        else:
            case_row["status"] = DROPPED
            case_row["pending"] = True
            case_row["abnormal"] = True
            case_row["处理原因"] = "模型完成但回包断线，类别结果未送达"
        return {
            "result": self._attempt_result(case_row, attempt),
            "prediction_spec": prediction_spec,
        }

    @staticmethod
    def _model_result(case_code: str, round_no: int) -> tuple[str, float]:
        category, confidence = RESULT_PRESETS.get(case_code, DEFAULT_RESULT)
        # 结果只由案例与轮次决定，保证重复补跑内容一致、可幂等回放
        return category, confidence

    def _case_of_attempt(self, attempt: dict[str, Any]) -> dict[str, Any]:
        for row in store.rows(self.MODULE):
            if any(
                a.get("请求编号") == attempt.get("请求编号")
                for a in self._attempts(row)
            ):
                return row
        return {}

    def _attempt_result(
        self, case_row: dict[str, Any], attempt: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "案例编号": str(case_row.get("案例编号", "")),
            "accepted": attempt.get("受理状态") == "已受理",
            "状态": (
                "运行失败" if attempt.get("送达状态") == "失败"
                else "断线未送达" if attempt.get("送达状态") == "未送达"
                else "已恢复"
            ),
            "轮次": attempt.get("轮次"),
            "请求编号": attempt.get("请求编号"),
            "模型版本": attempt.get("模型版本"),
            "预测类别": attempt.get("预测类别", ""),
            "置信度": attempt.get("置信度", ""),
            "处理原因": attempt.get("处理原因", ""),
        }

    # ------------------------------------------------------------ 回包补领
    def claim_result(
        self,
        batch_id: int,
        case_code: str,
        *,
        request_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """补领模型已受理但没送达的类别结果。"""
        prediction_spec: dict[str, Any] | None = None
        with store.edit(self.MODULE):
            case_row = self._find_case(batch_id, case_code)
            if case_row is None:
                return None, f"批次 {batch_id} 中没有案例 {case_code}"
            attempts = self._attempts(case_row)
            pending = next(
                (
                    attempt for attempt in reversed(attempts)
                    if attempt.get("受理状态") == "已受理"
                    and attempt.get("送达状态") == "未送达"
                ),
                None,
            )
            if pending is None:
                prediction = self._effective_prediction(batch_id, case_code)
                if prediction is not None:
                    return {
                        "case": case_row,
                        "prediction": prediction,
                        "idempotent": True,
                    }, "该案例结果已送达，回放已登记的有效预测"
                return None, "没有可补领的已受理结果，请先提交补跑"

            if request_id:
                pending["补领请求编号"] = request_id
            prediction_spec = self._mark_delivered(case_row, pending)

        if prediction_spec is not None:
            self._persist_prediction(prediction_spec)
        prediction = self._effective_prediction(batch_id, case_code)
        case_row = self._find_case(batch_id, case_code)
        return {
            "case": case_row,
            "attempt": pending,
            "prediction": prediction,
            "idempotent": False,
        }, "已补领模型受理的旧结果并登记预测"

    def _mark_delivered(
        self,
        case_row: dict[str, Any],
        attempt: dict[str, Any],
    ) -> dict[str, Any] | None:
        """在 rerun 事务内标记送达；仅当缺有效预测时返回待落库的预测意图。"""
        batch_id = int(case_row["批次id"])
        case_code = str(case_row["案例编号"])
        delivered_at = _now()
        attempt["送达状态"] = "已送达"
        attempt["送达时间"] = delivered_at
        attempt["处理原因"] = "补跑结果已送达并登记有效预测"

        existing = self._effective_prediction(batch_id, case_code)
        if existing is not None:
            # 已交付预测保留原类别、版本与案例归属，绝不覆盖
            case_row["预测类别"] = existing["预测类别"]
            case_row["置信度"] = existing["置信度"]
            case_row["模型版本"] = existing["模型版本"]
            case_row["送达时间"] = delivered_at
            case_row["处理原因"] = "结果已交付，保留原类别与版本，不重复计算"
            case_row["status"] = (
                DELIVERED if int(case_row.get("补跑轮次", 0) or 0) == 0 else RECOVERED
            )
            case_row["pending"] = False
            case_row["abnormal"] = False
            return None

        spec = {
            "批次id": batch_id,
            "批次编号": str(case_row["批次编号"]),
            "案例编号": case_code,
            "预测类别": attempt["预测类别"],
            "置信度": _to_float(attempt.get("置信度")),
            "模型版本": attempt["模型版本"],
            "补跑轮次": attempt.get("轮次"),
            "来源请求编号": attempt.get("请求编号"),
        }
        case_row["预测类别"] = spec["预测类别"]
        case_row["置信度"] = spec["置信度"]
        case_row["模型版本"] = spec["模型版本"]
        case_row["送达时间"] = delivered_at
        case_row["处理原因"] = attempt["处理原因"]
        case_row["status"] = RECOVERED
        case_row["pending"] = False
        case_row["abnormal"] = False
        return spec

    def _effective_prediction(
        self, batch_id: int, case_code: str
    ) -> dict[str, Any] | None:
        batch = self._find_batch(batch_id)
        batch_no = str(batch["登记编号"]) if batch else ""
        for row in store.rows("prediction"):
            if (
                str(row.get("批次编号", "")) == batch_no
                and str(row.get("案例编号")) == case_code
            ):
                return row
        return None

    def _persist_prediction(self, spec: dict[str, Any]) -> dict[str, Any]:
        """在 prediction 独立事务内按键（批次, 案例）幂等创建有效预测。"""
        with store.edit("prediction"):
            rows = store.rows("prediction")
            for row in rows:
                if (
                    str(row.get("批次编号", "")) == spec["批次编号"]
                    and str(row.get("案例编号")) == spec["案例编号"]
                ):
                    return row
            next_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
            prediction = {
                "id": next_id,
                "status": "已确认",
                "pending": False,
                "abnormal": spec["置信度"] < self._threshold(),
                "案例编号": spec["案例编号"],
                "预测类别": spec["预测类别"],
                "置信度": spec["置信度"],
                "模型版本": spec["模型版本"],
                "登记编号": f"PRED-R{next_id:04d}",
                "负责人": "补跑结果联",
                "附注": (
                    f"批次{spec['批次编号']}第{spec['补跑轮次']}轮补跑送达，"
                    f"请求编号{spec['来源请求编号']}"
                ),
                "批次编号": spec["批次编号"],
                "补跑轮次": spec["补跑轮次"],
                "来源请求编号": spec["来源请求编号"],
            }
            rows.append(prediction)
            return prediction

    # ------------------------------------------------------------ 批次结案
    def close_batch(self, batch_id: int) -> tuple[dict[str, Any] | None, str]:
        """服务端汇总整组完结状态；每个案例只算一次实际提交的结果。"""
        batch = self._find_batch(batch_id)
        if batch is None:
            return None, f"批次 {batch_id} 不存在或已归档"
        case_rows = self.list_cases(batch_id)
        blocking = [
            str(row["案例编号"])
            for row in case_rows
            if str(row.get("status")) in OPEN_CASE_STATUSES
        ]
        if blocking:
            return None, f"仍有案例未送达结果，不能结案：{'、'.join(blocking)}"

        low_prediction_keys: list[str] = []
        with store.edit(self.MODULE):
            # 事务内重新读取，确保改到的是本次事务持有的记录对象
            active_rows = self.list_cases(batch_id)
            for case_row in active_rows:
                prediction = self._effective_prediction(
                    batch_id, str(case_row["案例编号"])
                )
                if prediction is None:
                    return None, (
                        f"案例 {case_row['案例编号']} 缺少有效预测，不能结案"
                    )
                # 结案锁定：首跑已交付与补跑已恢复的案例统一置为已结案
                case_row["status"] = CLOSED
                case_row["pending"] = False
                case_row["abnormal"] = False
                if _to_float(prediction.get("置信度")) < self._threshold():
                    low_prediction_keys.append(str(prediction["登记编号"]))

        # 汇总整组后统一把低分结果写入人工复核待办，且每个预测只写一次
        review_todos = self._ensure_review_todos(low_prediction_keys)

        with store.edit("batch"):
            fresh_batch = self._find_batch(batch_id)
            if fresh_batch is not None:
                fresh_batch["完成状态"] = "已结案（补跑结果全部送达）"
                fresh_batch["pending"] = False
                fresh_batch["abnormal"] = False

        attribution = []
        for row in self.list_cases(batch_id):
            prediction = self._effective_prediction(batch_id, str(row["案例编号"]))
            attribution.append(
                {
                    "案例编号": row["案例编号"],
                    "预测类别": prediction["预测类别"],
                    "模型版本": prediction["模型版本"],
                    "补跑轮次": row.get("补跑轮次", 0),
                    "状态": row["status"],
                }
            )
        return {
            "batch_id": batch_id,
            "closed_cases": len(case_rows),
            "attribution": attribution,
            "review_todos": review_todos,
            "summary": self._summary(self.list_cases(batch_id)),
        }, "批次已结案，每个案例只计算一次实际提交的结果"

    def _ensure_review_todos(
        self, prediction_codes: list[str],
    ) -> list[dict[str, Any]]:
        if not prediction_codes:
            return []
        todos: list[dict[str, Any]] = []
        with store.edit("review"):
            review_rows = store.rows("review")
            existing = {str(row.get("预测编号")) for row in review_rows}
            predictions = {
                str(row.get("登记编号")): row
                for row in store.rows("prediction")
            }
            for code in prediction_codes:
                if code in existing:
                    continue
                prediction = predictions.get(code)
                if prediction is None:
                    continue
                next_id = max(
                    (int(row.get("id", 0)) for row in review_rows), default=0
                ) + 1
                todo = {
                    "id": next_id,
                    "status": "待确认",
                    "pending": True,
                    "abnormal": True,
                    "预测编号": code,
                    "复核人员": "待分配",
                    "复核意见": (
                        f"置信度 {prediction.get('置信度')} 低于阈值 "
                        f"{self._threshold():g}，补跑结案自动登记"
                    ),
                    "最终类别": "",
                    "登记编号": f"REVI-R{next_id:04d}",
                    "负责人": "补跑结果联",
                    "附注": (
                        f"批次{prediction.get('批次编号')}案例"
                        f"{prediction.get('案例编号')}低分待复核"
                    ),
                    "来源预测id": prediction["id"],
                }
                review_rows.append(todo)
                existing.add(code)
                todos.append(todo)
        return todos

    def _find_review(self, prediction: dict[str, Any]) -> dict[str, Any] | None:
        return next(
            (
                row for row in store.rows("review")
                if str(row.get("预测编号")) == str(prediction.get("登记编号"))
            ),
            None,
        )

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """通用动作路由不允许直接改补跑状态，避免绕过幂等与结案约束。"""
        return None, (
            "补跑结果联的状态由补跑提交、回包补领与批次结案接口维护，"
            "请在补跑结果联页面操作"
        )
