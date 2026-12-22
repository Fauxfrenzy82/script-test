import unittest
from pathlib import Path

import morpho_opportunity_planner as planner


class MorphoPlannerScopeTests(unittest.TestCase):
    def test_planner_does_not_restrict_selection_to_forensic_candidate_ids(self):
        source = Path(planner.__file__).read_text(encoding="utf-8")
        self.assertNotIn("candidate_id IN (280,277,415,439)", source)
        self.assertIn(
            "all_fresh_unhealthy_candidates_ranked_by_live_usd_debt",
            source,
        )

    def test_old_plan_rows_do_not_permanently_suppress_candidates(self):
        source = Path(planner.__file__).read_text(encoding="utf-8")
        self.assertIn("p.created_at > now() - CASE", source)
        self.assertIn("THEN interval '5 minutes'", source)
        self.assertIn("THEN interval '15 minutes'", source)
        self.assertIn("resolved_losing_outcome", source)


if __name__ == "__main__":
    unittest.main()
