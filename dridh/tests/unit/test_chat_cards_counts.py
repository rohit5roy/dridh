"""The dossier's form: what a short first page must still say."""

from __future__ import annotations

from dridh.approvals.chat_cards import dossier_summary


def test_the_report_line_counts_the_findings_so_a_short_form_still_says_them() -> None:
    session = {"session_id": "RS-001", "report": {"revision": 1}, "dossier": {"revision": 1}, "counts": {"findings": 8, "verified": 7}}
    body = {"sections": {"conclusions": ["Pilot Queue A"]}, "findings": [{"finding_id": "F-001", "claim": "It delivers once", "classification": "VERIFIED"}]}
    text = dossier_summary(session, body, True)
    assert "Readable report: written (revision 1). 8 findings, 7 verified." in text
    assert "Readable report: not ready yet. Approve appears when it is ready." in dossier_summary(session, body, False)
