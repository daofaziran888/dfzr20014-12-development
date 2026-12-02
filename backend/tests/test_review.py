"""评分核查（考核复核令）业务测试。

覆盖需求不变量：
- 评分核查权限按考核周期与归属只读查看上诉证据；
- 受托人只能提交授权周期+指标内的证据，无法查看其他承运商采购资料；
- 授权无效佐证不进入得分；撤权不改写已采用历史与历史审定得分；
- 一次复核不能既无补件终结又把同一待核凭证计入新分数（终态互斥）；
- 审定后关联佐证并给出重算/维持回执；下一次分配按新审定结果办理整改资格。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
import unittest


class ReviewWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db_path = str(Path(self.tmp.name) / "test.sqlite3")
        os.environ["WORKBENCH_DB"] = db_path
        from contextlib import closing
        from app.store import store, _txn_ctx
        _txn_ctx.set(None)
        store.path = Path(db_path)
        store.path.parent.mkdir(parents=True, exist_ok=True)
        import json
        from app.seed import SEED_ROWS
        with closing(store.connect()) as db, db:
            db.execute("DROP TABLE IF EXISTS modules")
            db.execute("CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)")
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [(name, json.dumps(rows, ensure_ascii=False)) for name, rows in SEED_ROWS.items()],
            )
        from app.services.trust_auth import TrustAuthService
        from app.services.appeal_evidence import AppealEvidenceService
        from app.services.review_order import ReviewOrderService
        from app.services.rating import RatingService
        from app.services.performance import PerformanceService
        self.auth = TrustAuthService()
        self.evidence = AppealEvidenceService()
        self.review = ReviewOrderService()
        self.rating = RatingService()
        self.perf = PerformanceService()

    def tearDown(self):
        from app.store import _txn_ctx
        _txn_ctx.set(None)
        self.tmp.cleanup()

    # ── 辅助构造 ──

    def _new_order(self, carrier="顺达物流", period="2026-04"):
        entry, missing = self.review.create_entry({
            "考核周期": period, "归属承运商": carrier,
            "复核员": "评分复核组", "审定员": "考核审定岗",
        })
        self.assertEqual(missing, [])
        return entry

    def _submit_evidence(self, carrier="顺达物流", trustee="公信核查事务所",
                         period="2026-04", metric="完好率", value="96.0"):
        entry, missing = self.evidence.create_entry({
            "归属承运商": carrier, "考核周期": period, "考核指标": metric,
            "受托人": trustee, "凭证摘要": f"{carrier}{period}{metric}更正凭证",
            "更正数值": value,
        })
        self.assertEqual(missing, [])
        return entry

    # ── 1. 授权边界与归属隔离 ──

    def test_trustee_can_only_submit_within_authorization(self):
        # 授权内提交 -> 待核查
        ok = self._submit_evidence(metric="完好率")
        self.assertTrue(ok["授权有效"])
        self.assertEqual(ok["status"], "待核查")
        # 未授权指标 -> 授权无效
        bad_metric = self._submit_evidence(metric="准时率")
        self.assertFalse(bad_metric["授权有效"])
        self.assertEqual(bad_metric["status"], "授权无效")
        # 未授权承运商（跨归属）-> 授权无效
        other = self._submit_evidence(carrier="快捷货运", trustee="公信核查事务所", metric="完好率")
        self.assertFalse(other["授权有效"])

    def test_trustee_cannot_view_other_carrier_material(self):
        # 公信核查事务所仅授权顺达物流(完好率)与快捷货运(准时率)，不含通运物流
        self.assertTrue(self.evidence.can_view_carrier_material("公信核查事务所", "顺达物流"))
        self.assertFalse(self.evidence.can_view_carrier_material("公信核查事务所", "通运物流"))
        visible = self.auth.visible_carriers("公信核查事务所")
        self.assertEqual(set(visible), {"顺达物流", "快捷货运"})

    def test_unconfirmed_authorization_rejects_evidence(self):
        # 通运物流的受理范围授权仍为待确认，提交即授权无效
        entry = self._submit_evidence(
            carrier="通运物流", trustee="华东公估行", metric="受理范围", value=""
        )
        self.assertFalse(entry["授权有效"])
        self.assertEqual(entry["status"], "授权无效")

    def test_invalid_metric_rejected_at_creation(self):
        entry, missing = self.evidence.create_entry({
            "归属承运商": "顺达物流", "考核周期": "2026-04", "考核指标": "客户满意度",
            "受托人": "公信核查事务所", "凭证摘要": "越权指标",
        })
        self.assertIsNone(entry)
        self.assertIn("考核指标", missing[0])

    # ── 2. 只读查看的评分核查权限 ──

    def test_readonly_evidence_by_role_and_attribution(self):
        self._submit_evidence()
        order = self._new_order()
        # 评分复核/考核审定可按归属只读查看
        rows, msg = self.review.readonly_evidence(order["id"], "评分复核")
        self.assertEqual(msg, "")
        self.assertTrue(any(r["归属承运商"] == "顺达物流" for r in rows))
        rows2, _ = self.review.readonly_evidence(order["id"], "考核审定")
        self.assertEqual(len(rows), len(rows2))
        # 无权限角色
        none_rows, none_msg = self.review.readonly_evidence(order["id"], "普通调度员")
        self.assertIsNone(none_rows)
        self.assertIn("无权", none_msg)
        # 受托人仅见本人证据，且不能查无授权的归属
        trustee_rows, _ = self.review.readonly_evidence(
            order["id"], "受托人", trustee="公信核查事务所"
        )
        self.assertTrue(all(r["受托人"] == "公信核查事务所" for r in trustee_rows))
        denied_order = self._new_order(carrier="通运物流")
        denied, denied_msg = self.review.readonly_evidence(
            denied_order["id"], "受托人", trustee="公信核查事务所"
        )
        self.assertIsNone(denied)
        self.assertIn("无权查看", denied_msg)

    # ── 3. 终态互斥：无补件 vs 重算 ──

    def test_close_without_evidence_blocks_later_counting(self):
        order = self._new_order()
        ev = self._submit_evidence()  # 一笔待核凭证
        result, msg = self.review.close_without_evidence(order["id"])
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "无补件终结")
        # 终结后不得再把同一凭证计入
        again, again_msg = self.review.adopt_evidence(order["id"], ev["id"])
        self.assertIsNone(again)
        self.assertIn("已终结", again_msg)
        # 也不能重复终结或改走重算
        dup, dup_msg = self.review.close_without_evidence(order["id"])
        self.assertIsNone(dup)
        recalc, recalc_msg = self.review.submit_recalculation(order["id"])
        self.assertIsNone(recalc)
        self.assertIn("终态", recalc_msg)

    def test_recalculation_requires_adopted_evidence(self):
        order = self._new_order()
        # 无采用佐证直接重算送审 -> 拒绝
        result, msg = self.review.submit_recalculation(order["id"])
        self.assertIsNone(result)
        self.assertIn("没有任何采用佐证", msg)

    def test_cannot_close_without_evidence_after_adopting(self):
        order = self._new_order()
        ev = self._submit_evidence()
        adopted, amsg = self.review.adopt_evidence(order["id"], ev["id"])
        self.assertIsNotNone(adopted)
        blocked, bmsg = self.review.close_without_evidence(order["id"])
        self.assertIsNone(blocked)
        self.assertIn("不能终结为无补件", bmsg)
        # 移出后即可无补件终结
        self.review.release_evidence(order["id"], ev["id"])
        closed, _ = self.review.close_without_evidence(order["id"])
        self.assertEqual(closed["status"], "无补件终结")

    def test_invalid_evidence_cannot_be_adopted(self):
        order = self._new_order()
        invalid = self._submit_evidence(metric="准时率")  # 无授权 -> 授权无效
        self.assertEqual(invalid["status"], "授权无效")
        result, msg = self.review.adopt_evidence(order["id"], invalid["id"])
        self.assertIsNone(result)
        self.assertIn("授权无效", msg)
        # 通用动作入口也禁止脱离复核令采用佐证
        via_action, action_msg = self.evidence.run_action(invalid["id"], "采用佐证")
        self.assertIsNone(via_action)
        self.assertIn("考核复核令", action_msg)
        # 授权无效是终态留痕，不得借通用动作翻回待核查混入得分
        revived, revive_msg = self.evidence.run_action(invalid["id"], "提交佐证")
        self.assertIsNone(revived)
        self.assertIn("授权无效", revive_msg)

    def test_adopted_evidence_only_managed_by_review_order(self):
        order = self._new_order()
        ev = self._submit_evidence(metric="完好率", value="90.0")
        self.review.adopt_evidence(order["id"], ev["id"])
        # 已采用佐证经通用动作改状态一律拒绝，只能由复核令移出
        blocked, msg = self.evidence.run_action(ev["id"], "标记授权无效")
        self.assertIsNone(blocked)
        self.assertIn("考核复核令", msg)

    def test_cross_attribution_adoption_blocked(self):
        order = self._new_order(carrier="顺达物流")
        foreign = self._submit_evidence(
            carrier="快捷货运", trustee="公信核查事务所", metric="准时率", value="90.0"
        )
        result, msg = self.review.adopt_evidence(order["id"], foreign["id"])
        self.assertIsNone(result)
        self.assertIn("归属", msg)

    # ── 4. 重算 + 审定 + 回执 + 报告回写 ──

    def test_full_recalculation_workflow_and_receipt(self):
        # 顺达物流原评分：准时95 完好98 服务90 -> 33.25+34.3+27 = 94.55≈94.5
        self.assertAlmostEqual(self.rating.get_composite_score("顺达物流"), 94.5, places=1)
        order = self._new_order()
        ev = self._submit_evidence(metric="完好率", value="90.0")
        self.review.adopt_evidence(order["id"], ev["id"])
        sent, _ = self.review.submit_recalculation(order["id"])
        self.assertEqual(sent["status"], "已重算送审")
        # 重算：完好率98->90，综合分 95*.35 + 90*.35 + 90*.30 = 91.75≈91.8(银行舍入91.7)
        self.assertAlmostEqual(sent["重算得分"], round(95 * 0.35 + 90 * 0.35 + 90 * 0.30, 1), places=1)
        # 审定
        finalized, fmsg = self.review.finalize_recalculation(order["id"])
        self.assertEqual(finalized["status"], "已审定重算")
        self.assertEqual(finalized["回执类型"], "重算")
        self.assertIn("重算", fmsg)
        # 佐证已关联复核令与报告
        self.assertEqual(finalized["佐证关联"]["采用佐证"], [ev["id"]])
        # 评分记录已更正且保留历史版本
        rating_row = next(r for r in self.rating.list_entries()[0] if r["承运商"] == "顺达物流")
        self.assertEqual(rating_row["完好率"], "90.0")
        self.assertTrue(rating_row.get("历史版本"))

    def test_finalize_recalculation_writes_back_report_with_origin_retained(self):
        # 准备四月考核报告
        report = self.perf.evaluate_carrier("顺达物流", "2026-04")
        original_score = report["综合得分"]
        order = self._new_order()
        self.assertEqual(order["原版得分"], original_score)  # 原版快照
        ev = self._submit_evidence(metric="完好率", value="90.0")
        self.review.adopt_evidence(order["id"], ev["id"])
        self.review.submit_recalculation(order["id"])
        finalized, _ = self.review.finalize_recalculation(order["id"])
        updated = self.perf.get_entry(report["id"])
        self.assertNotEqual(updated["综合得分"], original_score)
        self.assertEqual(updated["综合得分"], finalized["重算得分"])
        # 原版可复查、版本递增、复核关联留痕
        self.assertTrue(updated.get("历史版本"))
        self.assertEqual(updated["历史版本"][0]["综合得分"], original_score)
        self.assertTrue(updated.get("复核关联"))

    def test_maintain_workflow_gives_maintain_receipt(self):
        order = self._new_order()
        self.review.close_without_evidence(order["id"])
        finalized, msg = self.review.finalize_maintain(order["id"])
        self.assertEqual(finalized["status"], "已审定维持")
        self.assertEqual(finalized["回执类型"], "维持")
        self.assertEqual(finalized["审定结果"], f"维持原版得分 {finalized['原版得分']}")
        self.assertIn("维持", msg)
        # 维持不能走重算审定
        bad, bad_msg = self.review.finalize_recalculation(order["id"])
        self.assertIsNone(bad)

    # ── 5. 撤权不改写历史 ──

    def test_revocation_after_adoption_keeps_history_score(self):
        order = self._new_order()
        ev = self._submit_evidence(metric="完好率", value="90.0")
        self.review.adopt_evidence(order["id"], ev["id"])
        self.review.submit_recalculation(order["id"])
        score_at_finalize = self.review.get_entry(order["id"])["重算得分"]
        self.review.finalize_recalculation(order["id"])
        # 审定后撤回代理
        self.auth.run_action(1, "撤回代理")  # AUTH-0001 顺达物流/完好率
        self.assertFalse(self.auth.is_authorized("顺达物流", "公信核查事务所", "2026-04", "完好率"))
        # 历史审定得分与佐证快照不被改写
        finalized = self.review.get_entry(order["id"])
        self.assertEqual(finalized["重算得分"], score_at_finalize)
        self.assertTrue(all(s["授权有效"] for s in finalized["采用佐证快照"]))
        # 撤权后新提交不再有效
        new_ev = self._submit_evidence(metric="完好率", value="88.0")
        self.assertFalse(new_ev["授权有效"])
        self.assertEqual(new_ev["status"], "授权无效")

    def test_revocation_before_submission_invalidates_new_evidence(self):
        self.auth.run_action(1, "撤回代理")
        ev = self._submit_evidence(metric="完好率")
        self.assertFalse(ev["授权有效"])
        self.assertEqual(ev["status"], "授权无效")

    # ── 6. 下一笔分配按新审定结果办理整改资格 ──

    def test_allocation_eligibility_after_recalculation(self):
        order = self._new_order()
        ev = self._submit_evidence(metric="完好率", value="90.0")
        self.review.adopt_evidence(order["id"], ev["id"])
        self.review.submit_recalculation(order["id"])
        self.review.finalize_recalculation(order["id"])
        info = self.review.allocation_eligibility("顺达物流", "2026-04")
        self.assertTrue(info["可办理下一笔分配"])
        self.assertEqual(info["审定得分"], self.review.get_entry(order["id"])["重算得分"])
        self.assertEqual(info["依据复核令"], order["登记编号"])

    def test_low_score_suspends_allocation(self):
        # 通运物流原始得分低，无补件维持 -> 暂缓分配
        order = self._new_order(carrier="通运物流")
        self.review.close_without_evidence(order["id"])
        self.review.finalize_maintain(order["id"])
        info = self.review.allocation_eligibility("通运物流", "2026-04")
        self.assertFalse(info["可办理下一笔分配"])
        self.assertIn("整改", info["整改资格"])

    # ── 7. 交错场景：撤权与四月凭证交错后再审定 ──

    def test_interleaved_revocation_and_evidence_then_finalize(self):
        order = self._new_order()
        # 先有一笔授权内凭证并采用
        first = self._submit_evidence(metric="完好率", value="91.0")
        self.review.adopt_evidence(order["id"], first["id"])
        # 交错：撤回代理
        self.auth.run_action(1, "撤回代理")
        # 撤回后再补办的凭证授权无效，不能进入同一复核
        late = self._submit_evidence(metric="完好率", value="99.0")
        self.assertFalse(late["授权有效"])
        adopt_late, _ = self.review.adopt_evidence(order["id"], late["id"])
        self.assertIsNone(adopt_late)
        # 已采用的历史凭证仍可重算并审定
        self.review.submit_recalculation(order["id"])
        finalized, _ = self.review.finalize_recalculation(order["id"])
        self.assertEqual(finalized["status"], "已审定重算")
        # 承运商据新得分办理下一笔分配
        info = self.review.allocation_eligibility("顺达物流", "2026-04")
        self.assertTrue(info["可办理下一笔分配"])

    # ── 8. 角色权限与模块注册 ──

    def test_review_role_permission(self):
        self.assertIsNone(self.review.require_review_role("评分复核"))
        self.assertIsNone(self.review.require_review_role("考核审定"))
        self.assertIn("评分核查权限", self.review.require_review_role("外部受托人"))

    def test_three_new_modules_registered(self):
        from app.services import service_for
        from app.seed import SEED_ROWS
        for module in ("trust_auth", "appeal_evidence", "review_order"):
            self.assertIsNotNone(service_for(module))
            self.assertIn(module, SEED_ROWS)
            self.assertEqual(len(SEED_ROWS[module]), 3)

    def test_generic_action_routes_through_guarded_workflow(self):
        order = self._new_order()
        ev = self._submit_evidence(metric="完好率", value="90.0")
        self.review.adopt_evidence(order["id"], ev["id"])
        # 通过通用动作入口执行重算送审，仍受同一守卫约束
        sent, _ = self.review.run_action(order["id"], "重算送审")
        self.assertEqual(sent["status"], "已重算送审")
        finalized, _ = self.review.run_action(order["id"], "考核审定")
        self.assertEqual(finalized["status"], "已审定重算")
        self.assertEqual(finalized["回执类型"], "重算")


if __name__ == "__main__":
    unittest.main()
