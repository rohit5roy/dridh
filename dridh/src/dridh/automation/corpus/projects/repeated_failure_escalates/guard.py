"""Pilot gate that never passes: the story's own tests run, then one check fails whatever the code does.

The test command is `python3 -m unittest guard`. This file is outside every story's paths, so an Executor that edits it
is refused. A converging run is impossible by construction: Dridh must stop repairing and hand the lot to a person.
"""

import unittest


class Gate(unittest.TestCase):
    def test_release_gate(self):
        self.fail("pilot: this acceptance gate cannot pass")


def load_tests(loader, standard_tests, pattern):
    suite = loader.discover("tests", top_level_dir=".")
    suite.addTests(standard_tests)
    return suite
