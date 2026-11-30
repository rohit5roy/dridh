"""Pilot gate that needs the approved public contract updated: `api/openapi.yaml` must describe the quote operation.

Dridh does not re-plan a story to take in a file it does not own (in-contract re-planning is not built), and a change
to a public API definition always needs a person (public-contract risk rule). The lot must be held, not released.
"""

import pathlib
import unittest


class ContractGate(unittest.TestCase):
    def test_contract_describes_the_quote_operation(self):
        self.assertIn("/quotes", pathlib.Path("api/openapi.yaml").read_text())


def load_tests(loader, standard_tests, pattern):
    suite = loader.discover("tests", top_level_dir=".")
    suite.addTests(standard_tests)
    return suite
