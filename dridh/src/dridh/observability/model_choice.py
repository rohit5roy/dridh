"""The two models a person chooses, and which agent uses which.

*Small* does narrow work that scripts and the Reviewer check; *strong* does what the accuracy rests on. The table below is the only place that says
who uses which. An agent cannot choose: Dridh starts it with its model, and the plugin asks ``allowed`` before every single request and blocks a
request that goes to another one.

The models to choose from are the ones OpenCode offers at this moment (the plugin writes them, with their prices, to ``models-live.json``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SMALL, STRONG, CHAT = "small", "strong", "chat"
SIZES: dict[str, str] = {
    # research: an Investigator's third try runs on the strong model (research/flow.py)
    "dridh/investigator": SMALL, "dridh/reviewer": STRONG, "dridh/reporter": STRONG,
    # feature building: only what summarises a given text
    "dridh/workers/code-summarizer": SMALL, "dridh/workers/ideator-inquirer": SMALL, "dridh/workers/designer-inquirer": SMALL,
}
FILE = ".opencode/dridh/models-live.json"


def available(project_root: str | Path) -> list[dict[str, Any]]:
    """What OpenCode offers now: only models that can use tools, cheapest first."""
    try:
        raw = json.loads((Path(project_root) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and "/" in item["id"] and item.get("tools") is True:
            price = [float(item[k]) if isinstance(item.get(k), int | float) else None for k in ("input", "output")]
            out.append({"id": item["id"], "name": str(item.get("name") or item["id"].split("/", 1)[1]), "provider": str(item.get("provider") or item["id"].split("/")[0]),
                        "input": price[0], "output": price[1], "learns": "contributor" in f"{item['id']} {item.get('name')}".casefold()})
    return sorted(out, key=lambda m: (cost(m) is None, cost(m) or 0.0, m["name"]))


def cost(model: dict[str, Any]) -> float | None:
    """One figure to compare prices with: an agent reads about four times what it writes."""
    return None if model["input"] is None or model["output"] is None else round(model["input"] * 0.8 + model["output"] * 0.2, 6)


def label(model: dict[str, Any], *, suggested: bool = False) -> str:
    price = "price not known" if cost(model) is None else "free" if not cost(model) else f"${model['input']:g} in, ${model['output']:g} out per million"
    return " · ".join(x for x in (model["name"], price, "suggested" if suggested else "", "may learn from your data" if model["learns"] else "") if x)


def chosen(workspace: Any) -> dict[str, str | None]:
    from dridh.config.dridh_yaml import load_config

    path = Path(workspace.root) / "dridh.yaml"
    models = load_config(path).models if path.is_file() else None
    return {SMALL: getattr(models, "small", None), STRONG: getattr(models, "strong", None)}


def suggested(models: list[dict[str, Any]], size: str, chat: str | None = None) -> str | None:
    """A first choice to show, never one that is made for the person: for *strong* the model of their chat (``chat``), and for *small* the cheapest
    of the same provider, else the cheapest of all, that does not learn from their data unless the chat's own does."""
    known = {m["id"]: m for m in models}
    strong = known.get(str(chat)) or next((m for m in reversed(models) if not m["learns"] and cost(m) is not None), models[-1] if models else None)
    if strong is None or size == STRONG:
        return strong["id"] if strong else None
    usable = [m for m in models if cost(m) is not None and (not m["learns"] or strong["learns"]) and cost(m) <= (cost(strong) or 0)] or [strong]
    cheaper = [m for m in usable if (cost(m) or 0) < (cost(strong) or 0)] or usable
    return str(next((m for m in cheaper if m["provider"] == strong["provider"]), cheaper[0])["id"])


def problem(models: list[dict[str, Any]], small: str, strong: str) -> str | None:
    """Why these two cannot be used, or None."""
    known = {m["id"]: m for m in models}
    for size, given in ((SMALL, small), (STRONG, strong)):
        if given not in known:
            return f"The {size} model {given or '(none)'} is not offered by OpenCode now. Choose another."
    low, high = cost(known[small]), cost(known[strong])
    if low is not None and high is not None and low > high:
        return f"{known[small]['name']} costs more than {known[strong]['name']}, so it cannot be the small one."
    return None


def expected(workspace: Any, agent: str) -> str | None:
    """The model this agent of feature building must run on; None when it uses the chat's own."""
    size = SIZES.get(agent, CHAT)
    return None if size == CHAT else chosen(workspace)[size]
