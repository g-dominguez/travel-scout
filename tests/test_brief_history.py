from dataclasses import replace

import pytest

from travel_scout.brief import BriefHistory, CashLimit, InvalidBrief

from briefs import europe_brief


def test_nothing_runs_from_a_draft():
    history = BriefHistory(europe_brief())

    assert history.runnable() is None


def test_approved_version_runs():
    brief = europe_brief()
    history = BriefHistory(brief)

    history.approve(1)

    assert history.runnable() == brief


def test_a_change_is_a_new_version_that_waits_for_approval():
    original = europe_brief()
    changed = replace(original, cash_limit=CashLimit(usd=3_000))
    history = BriefHistory(original)
    history.approve(1)

    version = history.revise(changed)

    assert version == 2
    assert history.runnable() == original

    history.approve(2)

    assert history.runnable() == changed


def test_an_invalid_version_cannot_be_approved():
    original = europe_brief()
    history = BriefHistory(original)
    history.approve(1)
    version = history.revise(replace(original, cash_limit=None))

    with pytest.raises(InvalidBrief) as refused:
        history.approve(version)

    assert refused.value.reasons == ["No Cash Limit"]
    assert history.runnable() == original


@pytest.mark.parametrize("version", [0, 2])
def test_approving_a_version_that_does_not_exist_is_refused(version):
    history = BriefHistory(europe_brief())

    with pytest.raises(ValueError, match=f"No version {version}"):
        history.approve(version)

    assert history.runnable() is None
