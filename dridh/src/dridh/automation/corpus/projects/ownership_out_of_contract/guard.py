"""Pilot gate that needs a change outside the approved design and outside the story: a deployment setting.

`deploy/pricing.yaml` must declare the discount threshold. The approved design never mentions it, a story may not edit
it, and a change under `deploy/` always needs a person (infrastructure risk rule). The lot must not be released.
"""

import pathlib
import unittest


class DeployGate(unittest.TestCase):
    def test_threshold_is_declared_for_deployment(self):
        self.assertIn("discount_threshold: 1000", pathlib.Path("deploy/pricing.yaml").read_text())


def load_tests(loader, standard_tests, pattern):
    suite = loader.discover("tests", top_level_dir=".")
    suite.addTests(standard_tests)
    return suite
