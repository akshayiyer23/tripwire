"""Run health on made-up runs: a source that stops reading firms or returns no events fails."""

from tripwire.health import Health, board_health, event_health


def test_a_board_that_stops_reading_firms_fails():
    prev = {f"f{i}": "workday" for i in range(5)} | {"g1": "lever", "g2": "lever"}
    now = {"f0": True, "f1": True, "f2": False, "f3": False, "f4": False, "g1": False, "g2": True}
    h = Health()
    board_health(prev, now, h)
    assert len(h.failures) == 1 and h.failures[0].startswith(
        "workday: read 2 of 5"
    )  # lever: too few firms to judge


def test_steady_boards_pass():
    h = Health()
    board_health(
        {"a": "workday", "b": "workday", "c": "workday"}, {"a": True, "b": True, "c": True}, h
    )
    assert h.ok and "3/3" in h.lines[0]


def test_a_source_with_no_events_fails_and_a_thin_one_warns():
    h = Health()
    event_health({"edgar_8k": [360, 365, 358], "form_d": [24, 22, 25], "prnewswire": [1, 0, 2]},
                 {"form_d": 9, "prnewswire": 0}, h)  # fmt: skip
    assert h.failures == ["edgar_8k: no events this run (median 360)"]
    assert any(w.startswith("form_d") for w in h.warnings)  # under half
    assert not any("prnewswire" in f for f in h.failures)  # too few events to call it broken
