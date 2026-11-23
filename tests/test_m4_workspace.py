import copy
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from src.data.imported_cases import ImportedCase
from src.data.market_snapshot import MarketSnapshot
from src.data.policy_case import PolicyCase
from src.data.policy_import import PublicationClue, Segment
from src.services.event_study_run import run_active_study
from src.services.policy_analysis import review_view, reviewed_industry_handoff
from src.services.research_workspace import find_reviewed_result, read_daily_rows, run_reviewed_study
from src.ui.workspace import WORKSPACE_TABS, _render_imported_workspace


class ReviewedWorkspaceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix=".m4-test-", dir=Path(__file__).resolve().parents[1])
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        day = date(2024, 9, 24)
        self.case = PolicyCase("event", "snapshot", "test case", "doc", "", {})
        trading_dates = tuple(day + timedelta(days=i) for i in range(-125, 2))
        prices = {
            "000300": {d: 100 + i * 0.1 + (i % 5) / 10 for i, d in enumerate(trading_dates)},
            "801780": {d: 200 + i * 0.2 + (i % 7) / 5 for i, d in enumerate(trading_dates)},
            "801790": {d: 300 + i * 0.3 + (i % 3) / 5 for i, d in enumerate(trading_dates)},
        }
        manifest = {
            "event_id": self.case.event_id, "snapshot_id": self.case.snapshot_id,
            "event_date": day.isoformat(), "time_confidence": "HIGH",
            "time_evidence": {"announcement_marker_at": "2024-09-24T09:10:58+08:00"},
            "files": {"trade_calendar.csv": "calendar-hash", "market_daily.csv": "prices-hash"},
        }
        self.market = MarketSnapshot(manifest, trading_dates, prices)
        self.analysis = {
            "source": "live", "analysis_id": "analysis", "event_id": "event", "snapshot_id": "snapshot",
            "hypotheses": [
                {"hypothesis_id": "H001", "candidate": {"industry_code": "801780"}},
                {"hypothesis_id": "H002", "candidate": {"industry_code": "801790"}},
            ],
            "reviews": [
                {"review_id": 1, "hypothesis_id": "H001", "action": "approved", "after": {"industry_code": "801780"}},
            ],
        }
        self.store = Mock()
        self.store.read_analysis.side_effect = lambda _: copy.deepcopy(self.analysis)

    def test_pending_and_fixture_candidates_are_blocked_before_quant(self):
        with patch("src.services.research_workspace.run_active_study") as engine:
            with self.assertRaisesRegex(ValueError, "请选择"):
                run_reviewed_study(self.store, self.case, "analysis", ["801790"], self.root)
            self.analysis["source"] = "fixture"
            with self.assertRaisesRegex(ValueError, "不能交给 M2"):
                run_reviewed_study(self.store, self.case, "analysis", ["801780"], self.root)
            engine.assert_not_called()

    def test_archived_result_requires_same_analysis_and_review_ids(self):
        with patch("src.services.event_study_run.read_active_market_snapshot", return_value=self.market):
            run_active_study(["801780"], self.root)
            approved = review_view(copy.deepcopy(self.analysis))
            handoff = reviewed_industry_handoff(approved, self.case, ["801780"])
            self.assertIsNone(find_reviewed_result(handoff, self.root))
            folder, result = run_reviewed_study(self.store, self.case, "analysis", ["801780"], self.root)
        self.assertEqual(result["inputs"]["industry_selection"], "reviewed_policy")
        self.assertEqual(result["inputs"]["policy_review_ids"], [1])
        self.assertEqual(find_reviewed_result(handoff, self.root), (folder, result))
        self.assertIsNone(find_reviewed_result({**handoff, "review_ids": [2]}, self.root))
        self.assertIsNone(find_reviewed_result({**handoff, "analysis_id": "new-analysis"}, self.root))

    def test_daily_rows_checked_against_artifact_checksum(self):
        with patch("src.services.event_study_run.read_active_market_snapshot", return_value=self.market):
            folder, result = run_reviewed_study(self.store, self.case, "analysis", ["801780"], self.root)
        rows = read_daily_rows(folder, result, "801780")
        self.assertEqual([row["relative_day"] for row in rows], ["-1", "0", "1"])
        with (folder / "daily_results.csv").open("ab") as stream:
            stream.write(b"\n")
        with self.assertRaisesRegex(ValueError, "校验值"):
            read_daily_rows(folder, result, "801780")

    def test_workspace_tracks_selected_tab_and_renders_material_only_when_open(self):
        imported = ImportedCase(
            "case-test", "doc-test", "测试案例", "pdf", "测试.pdf", "", "",
            (Segment("P001", "原始政策正文。", 1),), PublicationClue(), "", "", "unknown", "",
        )
        material, policy, market, reports = (MagicMock() for _ in WORKSPACE_TABS)
        material.open = False
        with (
            patch("src.ui.workspace.st.tabs", return_value=(material, policy, market, reports)) as tabs,
            patch("src.ui.workspace.render_imported_case") as render_material,
            patch("src.ui.workspace.render_policy", return_value=None) as render_policy,
            patch("src.ui.workspace.render_imported_market", return_value=None),
            patch("src.ui.workspace.render_imported_reports"),
        ):
            _render_imported_workspace(imported, self.root / "policy.db")
            tabs.assert_called_once_with(WORKSPACE_TABS, key="workspace_tab_case-test", on_change="rerun")
            render_material.assert_not_called()
            render_policy.assert_called_once()

            material.open = True
            _render_imported_workspace(imported, self.root / "policy.db")
            render_material.assert_called_once_with(imported)
