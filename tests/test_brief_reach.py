from briefs import europe_brief, solo_brief


def test_without_reach_only_the_starting_and_destination_airports_are_used():
    brief = solo_brief()

    assert brief.origin_airports == frozenset({"BOS"})
    assert brief.destination_airports == frozenset({"HND"})


def test_reach_adds_airports_at_each_end():
    brief = europe_brief()

    assert brief.origin_airports == frozenset({"NCE", "CDG", "FCO", "MXP"})
    assert brief.destination_airports == frozenset({"LAX", "JFK", "EWR", "SFO"})
