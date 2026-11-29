"""Design and plan rules for several repositories: each component lives in one, contracts order the stories."""

from __future__ import annotations

from pathlib import Path

import pytest

from dridh.common.errors import DridhError
from dridh.designer.service import DesignerService
from dridh.planner.service import _assign_repositories, _topological, component_repository
from dridh.state.design import parse_tdd_model

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "document_contracts" / "feature_tdd.md"


def _component(key: str, repository: str | None = None, uses: list | None = None) -> dict:
    item = {"key": key, "name": key.title()}
    if repository is not None:
        item["repository"] = repository
    if uses is not None:
        item["uses"] = uses
    return item


def test_every_component_names_a_listed_repository_and_its_cross_repository_contracts():
    components = [_component("orders", "shop", [{"component_key": "charges", "contract": "POST /charges"}]), _component("charges", "payments")]
    DesignerService._check_repositories(components, ["shop", "payments"])
    assert components[0]["uses"] == [{"component_key": "charges", "contract": "POST /charges"}]
    with pytest.raises(DridhError, match="name the repository"):
        DesignerService._check_repositories([_component("orders")], ["shop", "payments"])
    with pytest.raises(DridhError, match="name the repository"):
        DesignerService._check_repositories([_component("orders", "billing")], ["shop", "payments"])
    with pytest.raises(DridhError, match="another defined component"):
        DesignerService._check_repositories([_component("orders", "shop", [{"component_key": "nope", "contract": "x"}])], ["shop"])


def test_a_single_repository_design_carries_no_repository_fields():
    components = [_component("orders", "shop", [])]
    DesignerService._check_repositories(components, [])
    assert "repository" not in components[0] and "uses" not in components[0]


def test_the_repository_survives_the_tdd_and_is_read_back_for_the_plan():
    text = FIXTURE.read_text(encoding="utf-8").replace(
        "- Responsibility: accepts, stores and cancels orders.\n",
        "- Responsibility: accepts, stores and cancels orders.\n- Repository: shop\n- Uses across repositories: CMP-02 (payments): POST /notify\n", 1)
    component = next(c for c in parse_tdd_model(text).components if c.component_id == "CMP-01")
    assert component_repository(component.definition_text) == {"repository": "shop", "uses": ["CMP-02"]}
    other = next(c for c in parse_tdd_model(text).components if c.component_id == "CMP-02")
    assert component_repository(other.definition_text) == {}


def _story(key: str, component: str, deps: list[str] | None = None) -> dict:
    return {"key": key, "component_id": component, "dependencies": list(deps or []), "dependency_rationale": {d: "x" for d in deps or []}}


def test_a_story_that_uses_another_repositorys_contract_is_ordered_after_its_providers():
    components = [{"id": "CMP-01", "repository": "shop", "uses": ["CMP-02"]}, {"id": "CMP-02", "repository": "payments", "uses": []},
                  {"id": "CMP-03", "repository": "shop", "uses": ["CMP-01"]}]
    stories = [_story("checkout", "CMP-01"), _story("charge", "CMP-02"), _story("refund", "CMP-02", ["charge"]), _story("ui", "CMP-03")]
    _assign_repositories(stories, components)
    by_key = {s["key"]: s for s in stories}
    assert [by_key[k]["repository"] for k in ("checkout", "charge", "refund", "ui")] == ["shop", "payments", "payments", "shop"]
    assert sorted(by_key["checkout"]["dependencies"]) == ["charge", "refund"]       # every story of the provider
    assert "payments" in by_key["checkout"]["dependency_rationale"]["charge"]
    assert by_key["ui"]["dependencies"] == []                                         # same repository: the planner's own call
    order, _ = _topological(stories)
    assert order.index("charge") < order.index("checkout") and order.index("refund") < order.index("checkout")


def test_a_single_repository_plan_is_unchanged():
    stories = [_story("a", "CMP-01")]
    _assign_repositories(stories, [{"id": "CMP-01"}])
    assert "repository" not in stories[0] and stories[0]["dependencies"] == []
