import unittest
from pathlib import Path

import morpho_opportunity_planner as planner


class MorphoPlannerScopeTests(unittest.TestCase):
    def test_planner_does_not_restrict_selection_to_forensic_candidate_ids(self):
        source = Path(planner.__file__).read_text(encoding="utf-8")
        self.assertNotIn("candidate_id IN (280,277,415,439)", source)
        self.assertIn(
            "all_unhealthy_candidates_seen_within_7_days_ranked_by_usd_debt_and_reverified_onchain",
            source,
        )

    def test_stale_unhealthy_candidates_are_reverified_instead_of_dropped(self):
        source = Path(planner.__file__).read_text(encoding="utf-8")
        self.assertIn("c.observed_at >= now()-interval '7 days'", source)
        self.assertIn("c.verified_block", source)
        self.assertIn('"candidate_age_policy"', source)
        self.assertIn('"observed_at":str(row[6])', source)
        self.assertIn('"verified_block":int(row[9] or 0)', source)
        self.assertNotIn("c.verified_block >= %s", source)

    def test_old_plan_rows_do_not_permanently_suppress_candidates(self):
        source = Path(planner.__file__).read_text(encoding="utf-8")
        self.assertIn("p.created_at > now() - CASE", source)
        self.assertIn("interval '5 minutes'", source)
        self.assertIn("THEN interval '15 minutes'", source)
        self.assertIn("resolved_losing_outcome", source)


if __name__ == "__main__":
    unittest.main()
