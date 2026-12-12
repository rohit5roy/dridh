"""The engineering rules an approved Technical Design states, and the checks built on them.

* ``model``  reads them from the design's Markdown (Standards 2.4.0) into stable IDs: layers ``LAY-NN``,
             architecture rules ``AR-NN``, bounded contexts ``BC-NN``, aggregates ``AGG-NN``, invariants
             ``INV-NN`` and interfaces ``IF-NN``. A design that predates them defines nothing, and every check
             says "not defined in the design" instead of passing or blocking.
* ``checks`` what can be decided deterministically: design consistency, dependency edges against layers,
             contexts and contracts, invariants and interface contract tests, and the measured proxies.
"""

from dridh.engineering.checks import Finding, design_findings, edge_findings, measured_warnings
from dridh.engineering.model import EngineeringRules, parse_rules

__all__ = ["EngineeringRules", "Finding", "design_findings", "edge_findings", "measured_warnings", "parse_rules"]
