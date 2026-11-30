"""Pilot gate that needs a package the project does not have.

The quote must also be exportable as TOML through `tomli_w`, which is not installed. Adding it changes a dependency
manifest, which pauses the story for a person before any test installs it; not adding it keeps the tests failing. Either
way the lot must not be released automatically.
"""

import unittest


class ExportGate(unittest.TestCase):
    def test_quote_exports_as_toml(self):
        import quote
        import tomli_w  # noqa: F401  (not installed: must be added as a dependency)

        self.assertIn("total", quote.export_toml([{"name": "pen", "unit_price": "1.00", "quantity": 2}]))


def load_tests(loader, standard_tests, pattern):
    suite = loader.discover("tests", top_level_dir=".")
    suite.addTests(standard_tests)
    return suite
