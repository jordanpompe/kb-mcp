"""Questions people will ask the demo, and the note that must come first (or in the top 3, where
another note matches the words better but the assistant still reads it: keyword search can't tell)."""

import pytest

TOP_3 = [
    # the October notes name Little Harbour twice; the November ones hold the answer (12 kg a week)
    ("how much does Little Harbour order", "meetings/2026-11-03-ops-weekly.md"),
]

CASES = [
    ("who decided the subscription price", "decisions/2026-07-02-subscription-pricing.md"),
    ("why did we change oat milk supplier", "decisions/2026-09-14-oat-milk-supplier.md"),
    ("what happened with shipping labels on 1 November", "ops/2026-11-02-incident-shipping-labels.md"),
    ("how much is the house blend for cafes", "sales/wholesale-price-list-2026-11.md"),
    ("how often is the exhaust duct cleaned", "ops/team-handbook.md"),
    ("roaster bearing technician visit", "meetings/2026-10-06-ops-weekly.md"),
    ("decaf for Moss & Co", "meetings/2026-11-03-ops-weekly.md"),
    ("what should a new person do in their first week", "ops/team-handbook.md"),
    ("what is the churn target", "decisions/2026-07-02-subscription-pricing.md"),
]


@pytest.mark.parametrize("question,expected", CASES)
def test_demo_questions_find_the_right_note_first(store, question, expected):
    top = [h["id"] for h in store.search(question, limit=3)]
    assert top[0] == f"files:{expected}", top


@pytest.mark.parametrize("question,expected", TOP_3)
def test_demo_questions_find_the_right_note_in_the_top_3(store, question, expected):
    assert f"files:{expected}" in [h["id"] for h in store.search(question, limit=3)]
