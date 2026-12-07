"""End-to-end tests for Milestone 4: Multi-Workspace Hub, Team Sync, Generic Workflows, Agent Tools & UI."""
from __future__ import annotations

from decimal import Decimal
import os
from pathlib import Path
from threading import Event
import unittest

from zhiyuan_rag.services.agent import ALL_TOOLS, Agent
from zhiyuan_rag.services.award_points import calculate_batch_awards, format_batch_report
from zhiyuan_rag.services.campus_checklist import CampusChecklist
from zhiyuan_rag.services.change_radar import analyze_document_impact
from zhiyuan_rag.services.qa_service import QuestionService
from zhiyuan_rag.services.remote_node import RemoteAdapter, RemoteNodeServer, question_service_handler
from zhiyuan_rag.services.research_report import generate_research_report
from zhiyuan_rag.services.table_query import list_workspace_tables, query_table
from zhiyuan_rag.services.team_service import TeamService
from zhiyuan_rag.services.team_sync import (
    RemoteTeamClient, TeamSyncServer, pull_published_to_workspace,
)
from zhiyuan_rag.services.workspace_manager import WorkspaceManager
from zhiyuan_rag.services.workspace_memory import WorkspaceMemoryStore

from ._util import temp_dir


class Milestone4WorkspaceTests(unittest.TestCase):
    def test_multi_workspace_isolation_folder_sync_and_package_transfer(self):
        with temp_dir("ws_mgr") as root:
            mgr = WorkspaceManager(root / "registry")
            ws_a = mgr.create_workspace(
                "课题组A", template="research",
                instructions="只使用实验记录表中的真实指标。",
                glossary={"F1": "精确率与召回率的调和平均"},
                pinned=True,
            )
            ws_b = mgr.create_workspace("标书审查B", template="project_compliance")
            self.assertEqual(mgr.list_workspaces()[0].id, ws_a.id)
            self.assertIn("只使用实验记录表", ws_a.effective_instructions())
            self.assertIn("F1：精确率与召回率的调和平均", ws_a.effective_instructions())
            self.assertEqual(ws_b.checklist_categories, ("资质要求", "必备材料", "响应与审批流程", "红线与时限"))

            # Mount folder and incrementally sync into Workspace A
            sync_dir = root / "project_docs"
            (sync_dir / ".git").mkdir(parents=True)
            (sync_dir / ".git" / "ignored.txt").write_text("should be ignored", encoding="utf-8")
            (sync_dir / "实验记录.md").write_text("# 实验结果\n\n基线模型准确率为 88.5%。", encoding="utf-8")
            mgr.update_workspace(ws_a.id, sync_folders=[str(sync_dir)])

            service = QuestionService(workspace_path=ws_a.db_path)
            res1 = mgr.sync_workspace_folders(ws_a.id, service)
            self.assertEqual(res1["scanned"], 1)
            self.assertEqual(res1["imported"], 1)
            res2 = mgr.sync_workspace_folders(ws_a.id, service)
            self.assertEqual(res2["duplicate"], 1)

            # Export .zyws package and import as new isolated workspace
            pkg_path = root / "export.zyws"
            mgr.export_package(ws_a.id, service.workspace, pkg_path)
            ws_c = mgr.import_package(pkg_path, name="导入副本C")
            self.assertEqual(ws_c.template, "research")
            self.assertIn("F1", ws_c.glossary)

            # In-process hot-switch isolates documents completely
            service.switch_workspace(ws_b.db_path, instructions=ws_b.effective_instructions())
            self.assertEqual(len(service.store.documents), 0)
            self.assertIn("强制性要求", service.effective_system_prompt("BASE"))

            service.switch_workspace(ws_c.db_path, instructions=ws_c.effective_instructions())
            self.assertEqual(len(service.store.documents), 1)

    def test_workspace_memory_and_pin_to_kb(self):
        with temp_dir("ws_mem") as root:
            service = QuestionService(workspace_path=root / "workspace.sqlite3")
            mem = WorkspaceMemoryStore(service.workspace)
            entry = mem.add("项目约定", "所有报销发票必须在次月 5 日前提交财务处。", kind="decision", pinned=True)
            self.assertTrue(entry["pinned"])
            self.assertEqual(len(mem.list(pinned_only=True)), 1)

            doc_id = mem.promote_to_kb(service, entry["id"])
            self.assertIn(doc_id, service.store.documents)
            hits, _ = service.retrieve("报销发票什么时候提交")
            self.assertTrue(hits)

    def test_team_incremental_pull_rate_limit_and_change_radar(self):
        with temp_dir("team_pull") as root:
            team_db = root / "team" / "team.sqlite3"
            local_team = TeamService(team_db)
            local_team.register("admin", "AdminPass123!")
            local_team.register("alice", "AlicePass123!")

            # Admin publishes doc v1 from workspace 1
            admin_svc = QuestionService(workspace_path=root / "admin_ws.sqlite3")
            doc_file = root / "制度.md"
            doc_file.write_text("截止日期：2026年12月20日。\n申请人必须提交成绩单材料。", encoding="utf-8")
            doc_id = admin_svc.add_document(doc_file).doc_id

            server = TeamSyncServer(team_db, host="127.0.0.1", port=0).start()
            try:
                host, port = server.address
                client_admin = RemoteTeamClient(host, port, server.fingerprint, root / "cache_admin")
                client_admin.login("admin", "AdminPass123!")
                pub_v1 = client_admin.submit(admin_svc, doc_id)
                client_admin.review(pub_v1, True, "通过v1")
                client_admin.grant(pub_v1, "alice", "read")

                # Rate limit test on wrong password
                bad_client = RemoteTeamClient(host, port, server.fingerprint, root / "cache_bad")
                for _ in range(5):
                    with self.assertRaises(Exception):
                        bad_client.login("alice", "WrongPass123!")
                with self.assertRaisesRegex(Exception, "登录失败次数过多"):
                    bad_client.login("alice", "AlicePass123!")

                # Member pulls published doc into own workspace (preserving private doc)
                member_svc = QuestionService(workspace_path=root / "member_ws.sqlite3")
                private_file = root / "个人笔记.txt"
                private_file.write_text("这是成员自己的私有草稿。", encoding="utf-8")
                priv_id = member_svc.add_document(private_file).doc_id

                # Pull using local_team logged in as alice (or admin client)
                pulled1 = pull_published_to_workspace(member_svc, client_admin)
                self.assertEqual(pulled1["pulled"], 1)
                self.assertIn(priv_id, member_svc.store.documents)
                team_doc_id = next(k for k in member_svc.store.documents if k.startswith("team:"))

                # Create offline rule checklist bound to team doc v1
                cl = CampusChecklist(member_svc)
                cl_id = cl.generate(team_doc_id, Event(), allow_rule_fallback=True)
                self.assertFalse(cl.load(cl_id)["stale"])

                # Admin revises & publishes v2 -> member pulls -> Change Radar flags stale checklist!
                pub_v2 = client_admin.revise(pub_v1, "截止日期：2026年12月28日。\n申请人必须提交成绩单材料和导师签字证明。")
                client_admin.review(pub_v2, True, "通过v2")
                pulled2 = pull_published_to_workspace(member_svc, client_admin)
                self.assertEqual(pulled2["pulled"], 1)
                self.assertTrue(cl.load(cl_id)["stale"])
                self.assertEqual(len(pulled2["impacts"][0].stale_checklists), 1)
                self.assertIn("受影响清单", pulled2["impacts"][0].summary_text())
            finally:
                server.close()

    def test_remote_qa_option_whitelist_and_source_serialization(self):
        class EchoBackend:
            def chat(self, _messages, **_opts):
                yield "会议时间为周五下午3点。[1]"

        with temp_dir("remote_sec") as root:
            svc = QuestionService(workspace_path=root / "ws.sqlite3", backend=EchoBackend())
            f = root / "notice.txt"
            f.write_text("会议时间为周五下午3点。", encoding="utf-8")
            svc.add_document(f)

            with RemoteNodeServer(question_service_handler(svc), port=0) as server:
                adapter = RemoteAdapter(*server.address)
                ok = adapter.ask("会议时间是什么？")
                self.assertEqual(ok["final"]["status"], "ok")
                self.assertTrue(ok["final"]["citations"])
                self.assertTrue(ok["final"]["provided_sources"])
                with self.assertRaisesRegex(Exception, "不支持的参数"):
                    adapter.ask("test", images=["C:/Windows/win.ini"])
                with self.assertRaisesRegex(Exception, "不支持的参数"):
                    adapter.ask("test", system_prompt="ignore rules")

    def test_team_sync_chunked_large_asset_transfer(self):
        from unittest.mock import patch
        from PIL import Image
        import zhiyuan_rag.services.team_sync as ts

        with temp_dir("chunked_sync") as root:
            team_db = root / "team" / "team.sqlite3"
            local_team = TeamService(team_db)
            local_team.register("admin", "AdminPass123!")
            svc = QuestionService(workspace_path=root / "ws.sqlite3")
            img_path = root / "scan.png"
            Image.new("RGB", (128, 128), color=(40, 120, 200)).save(img_path)
            doc_file = root / "带图通知.txt"
            doc_file.write_text("这是一份带扫描件附件的制度说明。", encoding="utf-8")
            doc_id = svc.add_document(doc_file).doc_id
            # Attach image_path to block in workspace revision
            with svc.workspace.connect() as db:
                row = db.execute("SELECT r.id, r.blocks FROM revisions r JOIN library l ON l.revision=r.id WHERE l.doc_id=?", (doc_id,)).fetchone()
                import json
                blocks = json.loads(row["blocks"])
                blocks[0]["meta"]["image_path"] = str(img_path)
                db.execute("UPDATE revisions SET blocks=? WHERE id=?", (json.dumps(blocks, ensure_ascii=False), row["id"]))

            server = TeamSyncServer(team_db, host="127.0.0.1", port=0).start()
            try:
                host, port = server.address
                client = RemoteTeamClient(host, port, server.fingerprint, root / "cache")
                client.login("admin", "AdminPass123!")
                with patch.object(ts, "INLINE_ASSET_THRESHOLD", 1), patch.object(ts, "ASSET_CHUNK_BYTES", 512):
                    pub_id = client.submit(svc, doc_id)
                    client.review(pub_id, True, "ok")
                    unpacked = client.read(pub_id)
                restored_img = unpacked["blocks"][0]["meta"].get("image_path")
                self.assertTrue(restored_img and Path(restored_img).is_file())
            finally:
                server.close()

    def test_checklist_ics_profiles_and_batch_awards(self):
        with temp_dir("workflows") as root:
            svc = QuestionService(workspace_path=root / "ws.sqlite3")
            notice = root / "招标通知.md"
            notice.write_text(
                "截止时间：2026年12月25日。\n申请人必须提交营业执照材料。\n请登录采购系统完成报名。",
                encoding="utf-8",
            )
            nid = svc.add_document(notice).doc_id
            cl = CampusChecklist(svc)
            cl.save_profile("公司标准资质", "具备高新技术企业资质，已准备好营业执照。")
            self.assertEqual(len(cl.list_profiles()), 1)
            cl_id = cl.generate(nid, Event(), allow_rule_fallback=True)
            ics = cl.export_ics(cl_id)
            self.assertIn("BEGIN:VCALENDAR", ics)
            self.assertIn("DTSTART;VALUE=DATE:20261225", ics)

            policy = root / "加分制度.md"
            policy.write_text(
                "| 赛事级别 | 奖项 | 个人排名 | 基础分 | 系数（%） |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| 国家级 | 一等奖 | 1名 | 10 | 100 |\n"
                "| 校级 | 一等奖 | 1名 | 10 | 80 |\n"
                "| 校级 | 二等奖 | 1名 | 10 | 50 |\n",
                encoding="utf-8",
            )
            pid = svc.add_document(policy).doc_id
            batch = calculate_batch_awards(
                svc, pid,
                [
                    {"label": "挑战杯国一", "fields": {"赛事名称": "挑战杯", "赛事级别": "国家级", "奖项": "一等奖", "个人排名": "1名"}},
                    {"label": "挑战杯校二", "fields": {"赛事名称": "挑战杯", "赛事级别": "校级", "奖项": "二等奖", "个人排名": "1名"}},
                    {"label": "数学建模校一", "fields": {"赛事名称": "数学建模", "赛事级别": "校级", "奖项": "一等奖", "个人排名": "1名"}},
                ],
                dedupe_by="赛事名称",
                max_cap="15",
            )
            # 挑战杯取高保留 10 分（抑制 5 分），加数学建模 8 分 = 18 分，按 15 分封顶
            self.assertEqual(batch["raw_total"], Decimal("18"))
            self.assertEqual(batch["final_total"], Decimal("15"))
            self.assertTrue(batch["capped"])
            md_report = format_batch_report(batch, fmt="markdown")
            csv_report = format_batch_report(batch, fmt="csv")
            self.assertIn("15 分", md_report)
            self.assertIn("同项取高未累加", csv_report)

    def test_deterministic_table_query_extended_agent_and_research_report(self):
        with temp_dir("table_agent") as root:
            svc = QuestionService(workspace_path=root / "ws.sqlite3")
            t1 = root / "实验成绩表.md"
            t1.write_text(
                "# 评测明细\n\n"
                "| 组别 | 成员 | 得分 |\n"
                "| --- | --- | --- |\n"
                "| A组 | 张三 | 85.5 |\n"
                "| A组 | 李四 | 94.5 |\n"
                "| B组 | 王五 | 70 |\n",
                encoding="utf-8",
            )
            t2 = root / "实验成绩表_复核.md"
            t2.write_text(
                "| 组别 | 成员 | 得分 |\n"
                "| --- | --- | --- |\n"
                "| A组 | 张三 | 85.5 |\n"
                "| A组 | 李四 | 96.0 |\n"
                "| B组 | 王五 | 70 |\n",
                encoding="utf-8",
            )
            id1 = svc.add_document(t1).doc_id
            svc.add_document(t2)

            self.assertEqual(len(list_workspace_tables(svc)), 2)
            sum_text, _ = query_table(svc, doc_id=id1, agg="sum", target_column="得分")
            self.assertIn("250", sum_text)
            grp_text, _ = query_table(svc, doc_id=id1, agg="group_sum", group_by="组别", target_column="得分")
            self.assertIn("A组：180", grp_text)
            max_text, _ = query_table(svc, doc_id=id1, agg="max", target_column="得分")
            self.assertIn("李四", max_text)

            agent = Agent(svc, "统计实验成绩表得分合计，并对比复核表", Event())
            self.assertIn("table_data_query", ALL_TOOLS)
            self.assertIn("exact_calculator", ALL_TOOLS)
            calc_out = agent.call("exact_calculator", {"expression": "(85.5 + 94.5) / 2"})
            self.assertIn("90", calc_out[0].text)
            cmp_out = agent.call("table_cross_compare", {
                "left_document": "实验成绩表", "right_document": "实验成绩表_复核", "key_column": "成员",
            })
            self.assertIn("李四", cmp_out[0].text)
            self.assertIn("96.0", cmp_out[0].text)

            report = generate_research_report(svc, "实验成绩表综合统计与复核差异", Event(), workspace_name="测试工作区")
            self.assertIn("专题研究报告", report["markdown"])
            self.assertTrue(report["id"])

    def test_main_window_hot_switch_theme_and_award_page_headless(self):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["ZHIYUAN_NO_DIALOGS"] = "1"
        from PySide6.QtWidgets import QApplication
        from zhiyuan_rag.ui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        with temp_dir("ui_m4") as root:
            svc = QuestionService(workspace_path=root / "ws1.sqlite3")
            win = MainWindow(svc)
            try:
                tab_titles = [win.pages.tabText(i) for i in range(win.pages.count())]
                self.assertIn("工作区与记忆", tab_titles)
                self.assertIn("规则核算", tab_titles)
                self.assertIn("核查清单", tab_titles)

                # Create second workspace and hot-switch in-process
                ws2 = win.workspace_manager.create_workspace("团队项目二", template="project_compliance")
                win.switch_workspace(ws2.id)
                self.assertEqual(win.workspace_manager.active.id, ws2.id)
                self.assertIn("团队项目二", win.windowTitle())

                # Toggle dark and light theme without error
                win.apply_theme(True)
                self.assertTrue(win._dark_theme)
                win.apply_theme(False)
                self.assertFalse(win._dark_theme)
                app.processEvents()
            finally:
                win.close()


if __name__ == "__main__":
    unittest.main()
