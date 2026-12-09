"""Source relationships decided with Code Reacher (RESEARCH.md §5.4): a test exercises a symbol when the call graph says
it calls it, not when it merely names it; code is copied when Code Reacher's duplicate detection finds it
near-identical, not when it is merely similar. Each relationship records how it was decided."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from dridh.research import evidence, findings, relationships
from dridh.state.store import StateStore, utc_now
from dridh.workspace.layout import init_workspace

ACTOR = "agent:dridh/researcher"
DRIDH = Path(sys.executable).with_name("dridh")
REFUND = '''def refund(order_id, amount):
    """Refund an order: validate the amount and record the refund."""
    if amount <= 0:
        raise ValueError(amount)
    record = {"order": order_id, "amount": amount}
    LEDGER.append(record)
    return record
'''
COPY = '''# kept in sync by hand
def refund_again(order_id, amount):
    if amount <= 0:
        raise ValueError(amount)

    record = {"order": order_id,   "amount": amount}
    LEDGER.append(record)
    return record
'''
SIMILAR = '''def charge(order_id, total):
    if total < 1:
        return None
    return {"order": order_id, "charged": total * 100}
'''
CALLING_TEST = '''from orders.payments import refund


def test_refund_records_it():
    assert refund("o1", 5)["amount"] == 5
'''
NAMING_TEST = '''def test_unrelated():
    message = "refund is described in the payments module"
    assert "refund" in message
'''


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


@pytest.fixture
def indexed(tmp_path: Path):
    root = tmp_path / "shop"
    files = {"orders/payments.py": "LEDGER = []\n\n\n" + REFUND, "orders/legacy.py": "LEDGER = []\n\n\n" + COPY,
             "orders/billing.py": SIMILAR, "tests/test_payments.py": CALLING_TEST, "tests/test_docs.py": NAMING_TEST,
             "orders/__init__.py": "", "tests/__init__.py": ""}
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "orders")
    git(root, "commit", "-q", "-m", "shop")
    git(root, "add", "tests")  # the tests come in their own change: not the same change as the code
    git(root, "commit", "-q", "-m", "tests")
    info, _ = init_workspace(root, mode="existing")
    done = subprocess.run([str(DRIDH), "index", "--project", str(root)], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-500:]
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        now = utc_now()
        connection.execute("INSERT INTO research_session (id, workspace_id, number, question, mode, folder, created_by, "
                           "created_at, updated_at) VALUES ('RS-001', ?, 1, 'Refunds', 'codebase', '001-refunds', 'cli:t', ?, ?)",
                           (info.workspace_id, now, now))
    return info


def capture(info, path: str, lines: tuple[int, int]) -> tuple[str, int]:
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        record = evidence.capture_code(connection, info, session_id="RS-001", repository="shop", root=info.project_root,
                                       path=path, lines=lines, actor=ACTOR)
    return record["evidence_id"], 1


def related(info, a, b) -> list[dict]:
    with StateStore(info.state_db, info.workspace_id) as store:
        return relationships.relationships(store.read(), a, b)


def test_a_test_that_calls_the_symbol_exercises_it_by_the_call_graph(indexed) -> None:
    impl = capture(indexed, "orders/payments.py", (4, 10))
    test = capture(indexed, "tests/test_payments.py", (4, 5))
    found = {r["kind"]: r["detail"] for r in related(indexed, impl, test)}
    assert "tests_symbol" in found and found["tests_symbol"].startswith("Code Reacher call graph:")


def test_a_test_that_only_names_the_symbol_does_not_exercise_it(indexed) -> None:
    impl = capture(indexed, "orders/payments.py", (4, 10))
    naming = capture(indexed, "tests/test_docs.py", (1, 3))
    assert "tests_symbol" not in {r["kind"] for r in related(indexed, impl, naming)}


def test_near_identical_code_is_a_copy_found_by_duplicate_detection(indexed) -> None:
    impl = capture(indexed, "orders/payments.py", (4, 10))
    copy = capture(indexed, "orders/legacy.py", (5, 11))
    found = {r["kind"]: r["detail"] for r in related(indexed, impl, copy)}
    assert "copied_from" in found and "Code Reacher duplicate detection" in found["copied_from"]
    with StateStore(indexed.state_db, indexed.workspace_id) as store:
        verdict = relationships.independence(store.read(), impl, copy, "BEHAVIOUR")
    assert verdict["independent"] is False  # a copy never corroborates its original


def test_merely_similar_code_is_not_a_copy(indexed) -> None:
    impl = capture(indexed, "orders/payments.py", (4, 10))
    similar = capture(indexed, "orders/billing.py", (1, 4))
    assert "copied_from" not in {r["kind"] for r in related(indexed, impl, similar)}


def test_without_an_index_the_name_match_is_used_and_says_so(tmp_path: Path) -> None:
    root = tmp_path / "plain"
    (root / "orders").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "orders" / "payments.py").write_text(REFUND)
    (root / "tests" / "test_payments.py").write_text(CALLING_TEST)
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "orders")
    git(root, "commit", "-q", "-m", "plain")
    git(root, "add", "tests")
    git(root, "commit", "-q", "-m", "tests")
    info, _ = init_workspace(root, mode="existing")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        now = utc_now()
        connection.execute("INSERT INTO research_session (id, workspace_id, number, question, mode, folder, created_by, "
                           "created_at, updated_at) VALUES ('RS-001', ?, 1, 'R', 'codebase', '001-r', 'cli:t', ?, ?)",
                           (info.workspace_id, now, now))
        a = evidence.capture_code(connection, info, session_id="RS-001", repository="plain", root=root,
                                  path="orders/payments.py", lines=(1, 7), actor=ACTOR)
        b = evidence.capture_code(connection, info, session_id="RS-001", repository="plain", root=root,
                                  path="tests/test_payments.py", lines=(4, 5), actor=ACTOR)
    found = {r["kind"]: r["detail"] for r in related(info, (a["evidence_id"], 1), (b["evidence_id"], 1))}
    assert "name match; the code is not indexed" in found["tests_symbol"]
    with StateStore(info.state_db, info.workspace_id) as store:
        verdict = relationships.independence(store.read(), (a["evidence_id"], 1), (b["evidence_id"], 1), "BEHAVIOUR")
    assert verdict["independent"] is None  # a name match never counts like the call graph towards corroboration


def test_a_test_the_call_graph_shows_exercising_the_code_is_a_second_source_for_behaviour(indexed) -> None:
    impl = capture(indexed, "orders/payments.py", (4, 10))
    test = capture(indexed, "tests/test_payments.py", (4, 5))
    with StateStore(indexed.state_db, indexed.workspace_id) as store:
        assert relationships.independence(store.read(), impl, test, "BEHAVIOUR")["independent"] is True
        assert relationships.independence(store.read(), impl, test, "INTENT")["independent"] is False
    assert findings  # the module under test is findings' independence analysis; imported for its registration
