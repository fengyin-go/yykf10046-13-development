"""补跑结果联验收测试（stdlib unittest，不引入额外依赖）。

覆盖验收要点：
1. 批次三项不同结果，逐案核对处理原因；
2. 已结束项回包丢一次后，预测详情可补领旧结果；
3. 更新模型后重跑失败项，结案时两个版本的归因按项可核对；
4. 同一失败项重复补跑只产生一个有效预测，低分结果只进一次待复核；
5. 已交付预测保留原类别、版本与案例归属；
6. 批次结案每案例只计算一次实际提交的结果；
7. 异常退出后可找回已受理未送达的类别结果。
"""
from __future__ import annotations

import copy
import os
import tempfile
import unittest

_tmp_dir = tempfile.mkdtemp(prefix="rerun-test-")
os.environ["WORKBENCH_DB"] = os.path.join(_tmp_dir, "workbench.sqlite3")

from app.seed import SEED_ROWS  # noqa: E402
from app.services.rerun import (  # noqa: E402
    DELIVERED,
    DROPPED,
    FAILED,
    RECOVERED,
    CLOSED,
    SIMULATE_DROP,
    SIMULATE_FAIL,
    SIMULATE_SUCCESS,
    RerunService,
)
from app.store import store  # noqa: E402

BATCH_ID = 4
CASE_OK = "CASE-A101"
CASE_DROP = "CASE-A102"
CASE_FAIL = "CASE-A103"


def reset_store() -> None:
    """每个用例前把所有模块恢复成种子数据，避免用例间状态串扰。"""
    import json
    import sqlite3

    with closing_connect() as db:
        db.execute("DELETE FROM modules")
        db.executemany(
            "INSERT INTO modules VALUES (?,?)",
            [
                (name, json.dumps(copy.deepcopy(rows), ensure_ascii=False))
                for name, rows in SEED_ROWS.items()
            ],
        )
        db.commit()


def closing_connect() -> sqlite3.Connection:
    return store.connect()


def predictions_for(batch_no: str = "BATC-0004") -> list[dict]:
    return [
        row for row in store.rows("prediction")
        if str(row.get("批次编号", "")) == batch_no
    ]


def review_codes() -> set[str]:
    return {
        str(row.get("预测编号"))
        for row in store.rows("review")
        if str(row.get("登记编号", "")).startswith("REVI-R")
    }


class RerunAcceptanceTest(unittest.TestCase):
    def setUp(self) -> None:
        reset_store()
        self.service = RerunService()

    # 1. 三项不同结果，逐案核对处理原因
    def test_01_batch_has_three_distinct_outcomes(self) -> None:
        detail = self.service.batch_detail(BATCH_ID)
        self.assertIsNotNone(detail)
        by_case = {row["案例编号"]: row for row in detail["cases"]}
        self.assertEqual(by_case[CASE_OK]["status"], DELIVERED)
        self.assertEqual(by_case[CASE_DROP]["status"], DROPPED)
        self.assertEqual(by_case[CASE_FAIL]["status"], FAILED)
        self.assertIn("首跑成功", by_case[CASE_OK]["处理原因"])
        self.assertIn("回包断线", by_case[CASE_DROP]["处理原因"])
        self.assertIn("运行失败", by_case[CASE_FAIL]["处理原因"])
        self.assertEqual(detail["summary"]["待补跑"], 2)
        # 已交付项的原预测保留原类别、版本和案例归属
        seed_pred = self.service._effective_prediction(BATCH_ID, CASE_OK)
        self.assertEqual(seed_pred["预测类别"], "计费争议")
        self.assertEqual(seed_pred["模型版本"], "v1.0")
        self.assertEqual(seed_pred["案例编号"], CASE_OK)
        self.assertEqual(seed_pred["id"], 4)

    # 2. 回包丢失的已结束项：预测详情补领旧结果（保留旧模型版本）
    def test_02_claim_old_result_after_dropped_callback(self) -> None:
        before = len(predictions_for())
        # 断线期间不允许结案
        closed, close_msg = self.service.close_batch(BATCH_ID)
        self.assertIsNone(closed)
        self.assertIn(CASE_DROP, close_msg)
        # 补领首跑模型已受理但没送达的旧结果（v1.0）
        claim, claim_msg = self.service.claim_result(BATCH_ID, CASE_DROP)
        self.assertIsNotNone(claim)
        self.assertFalse(claim["idempotent"])
        self.assertEqual(claim["prediction"]["预测类别"], "网络故障")
        self.assertEqual(claim["prediction"]["模型版本"], "v1.0")
        case_row = self.service._find_case(BATCH_ID, CASE_DROP)
        self.assertEqual(case_row["status"], RECOVERED)
        self.assertEqual(len(predictions_for()), before + 1)
        # 重复补领幂等：回放已登记预测，不新增
        again, _ = self.service.claim_result(BATCH_ID, CASE_DROP)
        self.assertTrue(again["idempotent"])
        self.assertEqual(len(predictions_for()), before + 1)
        # 预测详情页按补跑结果联登记恢复结果
        trace = self.service.prediction_trace(CASE_DROP)
        self.assertEqual(trace["prediction"]["预测类别"], "网络故障")
        self.assertTrue(any(a["送达状态"] == "已送达" for a in trace["attempts"]))

    # 3. 补跑过程异常退出：新受理结果断线后仍可找回
    def test_03_new_drop_can_be_recovered_after_crash(self) -> None:
        before = len(predictions_for())
        data, _ = self.service.submit_rerun(
            BATCH_ID, [CASE_FAIL], simulate=SIMULATE_DROP, request_id="REQ-DROP-NEW"
        )
        result = data["results"][0]
        self.assertTrue(result["accepted"])
        self.assertEqual(result["状态"], "断线未送达")
        self.assertEqual(len(predictions_for()), before)  # 未送达不登记预测
        # 模拟进程异常退出后重新打开任务，补领已受理结果（更新后的 v2.0）
        claim, _ = self.service.claim_result(BATCH_ID, CASE_FAIL)
        self.assertIsNotNone(claim)
        self.assertEqual(claim["prediction"]["模型版本"], "v2.0")
        self.assertEqual(claim["prediction"]["预测类别"], "套餐争议")
        self.assertEqual(len(predictions_for()), before + 1)

    # 4. 更新模型后重跑失败项；同请求重复提交幂等，不产生第二个预测
    def test_04_rerun_failed_with_new_model_and_idempotent_submit(self) -> None:
        self.assertEqual(self.service._active_model_version(), "v2.0")
        before = len(predictions_for())
        data, _ = self.service.submit_rerun(
            BATCH_ID, [CASE_FAIL], simulate=SIMULATE_SUCCESS, request_id="REQ-FAIL-1"
        )
        result = data["results"][0]
        self.assertTrue(result["accepted"])
        self.assertEqual(result["模型版本"], "v2.0")
        self.assertEqual(result["预测类别"], "套餐争议")
        self.assertEqual(result["置信度"], 45.0)
        self.assertEqual(len(predictions_for()), before + 1)
        first_pred = self.service._effective_prediction(BATCH_ID, CASE_FAIL)
        self.assertEqual(first_pred["模型版本"], "v2.0")
        # 同一请求编号重复补跑：只回放，不产生第二个有效预测
        replay, replay_msg = self.service.submit_rerun(
            BATCH_ID, [CASE_FAIL], simulate=SIMULATE_SUCCESS, request_id="REQ-FAIL-1"
        )
        self.assertTrue(replay["idempotent"])
        self.assertIn("已受理", replay_msg)
        self.assertEqual(len(predictions_for()), before + 1)
        # 换请求编号再次补跑已恢复项：拒绝重复计算，仍只有一个有效预测
        again, _ = self.service.submit_rerun(
            BATCH_ID, [CASE_FAIL], simulate=SIMULATE_SUCCESS, request_id="REQ-FAIL-2"
        )
        self.assertFalse(again["results"][0]["accepted"])
        self.assertIn("不重复计算", again["results"][0]["处理原因"])
        self.assertEqual(len(predictions_for()), before + 1)
        same_pred = self.service._effective_prediction(BATCH_ID, CASE_FAIL)
        self.assertEqual(same_pred["id"], first_pred["id"])

    # 5. 模型运行失败的补跑不产生预测，修复后可再次重跑
    def test_05_failed_rerun_can_be_retried(self) -> None:
        before = len(predictions_for())
        data, _ = self.service.submit_rerun(
            BATCH_ID, [CASE_FAIL], simulate=SIMULATE_FAIL, request_id="REQ-FAIL-F"
        )
        self.assertFalse(data["results"][0]["accepted"])
        self.assertEqual(data["results"][0]["状态"], "运行失败")
        self.assertEqual(len(predictions_for()), before)
        case_row = self.service._find_case(BATCH_ID, CASE_FAIL)
        self.assertEqual(case_row["status"], FAILED)
        # 再跑一次成功
        data, _ = self.service.submit_rerun(
            BATCH_ID, [CASE_FAIL], simulate=SIMULATE_SUCCESS, request_id="REQ-FAIL-R"
        )
        self.assertTrue(data["results"][0]["accepted"])
        self.assertEqual(len(predictions_for()), before + 1)

    # 6. 已交付案例不能被重复补跑，原预测保持不变
    def test_06_delivered_case_is_protected(self) -> None:
        pred_before = dict(self.service._effective_prediction(BATCH_ID, CASE_OK))
        data, _ = self.service.submit_rerun(
            BATCH_ID, [CASE_OK], simulate=SIMULATE_SUCCESS, request_id="REQ-OK-1"
        )
        self.assertFalse(data["results"][0]["accepted"])
        self.assertEqual(data["results"][0]["状态"], DELIVERED)
        pred_after = self.service._effective_prediction(BATCH_ID, CASE_OK)
        self.assertEqual(pred_after["id"], pred_before["id"])
        self.assertEqual(pred_after["预测类别"], pred_before["预测类别"])
        self.assertEqual(pred_after["模型版本"], pred_before["模型版本"])

    # 7. 结案：两个版本归因按项核对，低分只进一次待复核，每案只算一次
    def test_07_batch_close_attribution_and_single_review_todo(self) -> None:
        # A102 补领 v1.0 旧结果；A103 用更新后的 v2.0 重跑
        self.service.claim_result(BATCH_ID, CASE_DROP)
        self.service.submit_rerun(
            BATCH_ID, [CASE_FAIL], simulate=SIMULATE_SUCCESS, request_id="REQ-CLOSE"
        )
        detail = self.service.batch_detail(BATCH_ID)
        self.assertEqual(detail["summary"]["待补跑"], 0)

        reviews_before = review_codes()
        data, message = self.service.close_batch(BATCH_ID)
        self.assertIsNotNone(data)
        self.assertEqual(data["closed_cases"], 3)
        versions = {item["案例编号"]: item["模型版本"] for item in data["attribution"]}
        # v1.0（补领旧结果）与 v2.0（更新模型后重跑）两个版本归因都能按项核对
        self.assertEqual(versions[CASE_OK], "v1.0")
        self.assertEqual(versions[CASE_DROP], "v1.0")
        self.assertEqual(versions[CASE_FAIL], "v2.0")
        for item in data["attribution"]:
            self.assertEqual(item["状态"], CLOSED)
        # 批次记录被标记结案
        batch = store.find("batch", BATCH_ID)
        self.assertIn("已结案", batch["完成状态"])
        # 低分（CASE-A103=45）只写入一次人工复核待办
        reviews_after = review_codes()
        new_todos = reviews_after - reviews_before
        self.assertEqual(len(new_todos), 1)
        low_pred = self.service._effective_prediction(BATCH_ID, CASE_FAIL)
        self.assertIn(low_pred["登记编号"], new_todos)
        # 重复结案幂等：低分待办不会再写一次
        data2, _ = self.service.close_batch(BATCH_ID)
        self.assertIsNotNone(data2)
        self.assertEqual(review_codes(), reviews_after)
        # 高分案例没有复核待办
        high_pred = self.service._effective_prediction(BATCH_ID, CASE_DROP)
        self.assertNotIn(high_pred["登记编号"], reviews_after)
        # 批次内仍是每案例一个有效预测，共 3 条
        self.assertEqual(len(predictions_for()), 3)

    # 8. 结案后案例锁定，不能再补跑
    def test_08_closed_batch_rejects_rerun(self) -> None:
        self.service.claim_result(BATCH_ID, CASE_DROP)
        self.service.submit_rerun(
            BATCH_ID, [CASE_FAIL], simulate=SIMULATE_SUCCESS, request_id="REQ-LOCK"
        )
        self.service.close_batch(BATCH_ID)
        data, _ = self.service.submit_rerun(
            BATCH_ID, [CASE_FAIL], simulate=SIMULATE_SUCCESS, request_id="REQ-LATE"
        )
        self.assertFalse(data["results"][0]["accepted"])
        self.assertEqual(data["results"][0]["状态"], CLOSED)
        self.assertEqual(len(predictions_for()), 3)

    # 9. 通用动作入口不能绕过补跑约束直接改状态
    def test_09_generic_action_is_blocked(self) -> None:
        entry, message = self.service.run_action(1, "核对补跑")
        self.assertIsNone(entry)
        self.assertIn("补跑结果联页面", message)
        # 状态未被改动
        case_row = self.service._find_case(BATCH_ID, CASE_DROP)
        self.assertEqual(case_row["status"], DROPPED)

    # 10. 没有可补领结果时给出明确提示
    def test_10_claim_without_pending_attempt(self) -> None:
        # 运行失败项没有已受理记录，不能补领
        entry, message = self.service.claim_result(BATCH_ID, CASE_FAIL)
        self.assertIsNone(entry)
        self.assertIn("请先提交补跑", message)
        # 未知案例
        entry, message = self.service.claim_result(BATCH_ID, "CASE-NOPE")
        self.assertIsNone(entry)
        self.assertIn("没有案例", message)


class MultiSelectOneSubmitTest(unittest.TestCase):
    """多选失败项从批量页面一次提交。"""

    def setUp(self) -> None:
        reset_store()
        self.service = RerunService()

    def test_multi_select_in_one_call(self) -> None:
        # 初始状态下 A102/A103 都待补跑，一次提交两项（含重复选择，服务端去重）
        data, _ = self.service.submit_rerun(
            BATCH_ID,
            [CASE_DROP, CASE_FAIL, CASE_DROP],
            simulate=SIMULATE_SUCCESS,
            request_id="REQ-BULK-1",
        )
        self.assertEqual(len(data["results"]), 2)
        for result in data["results"]:
            self.assertTrue(result["accepted"])
        codes = {item["案例编号"] for item in data["results"]}
        self.assertEqual(codes, {CASE_DROP, CASE_FAIL})
        # 首跑已交付 1 条 + 两项补跑各 1 条，批次内共 3 条有效预测，无重复
        self.assertEqual(len(predictions_for()), 3)
        # 连同已交付项一起多选：已交付/已恢复项全部拒绝重复计算
        data, _ = self.service.submit_rerun(
            BATCH_ID,
            [CASE_OK, CASE_FAIL],
            simulate=SIMULATE_SUCCESS,
            request_id="REQ-BULK-2",
        )
        accepted = {r["案例编号"] for r in data["results"] if r["accepted"]}
        rejected = {r["案例编号"] for r in data["results"] if not r["accepted"]}
        self.assertEqual(accepted, set())
        self.assertEqual(rejected, {CASE_OK, CASE_FAIL})
        # 预测数量保持不变
        self.assertEqual(len(predictions_for()), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
