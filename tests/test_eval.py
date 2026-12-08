"""Stage 9 eval on made-up labels and rankings."""

from tripwire.eval import Row, as_labeled, pair_order, precision_rows


def labels():
    return {
        "a": {"label": "great", "verdict": "accept", "split": "holdout", "rank_at_label": 1},
        "b": {"label": "okay", "verdict": "accept", "split": "tune", "rank_at_label": 2},
        "c": {"label": "poor", "verdict": "dismiss", "split": "holdout", "rank_at_label": 3},
        "d": {"label": "great", "verdict": "accept", "split": "holdout", "rank_at_label": 30},
    }


def test_precision_counts_only_labeled_firms_in_the_top_k():
    rows = precision_rows({"m": ["a", "x", "c", "y", "b", "d"]}, labels())
    by = {(r.subset, r.k): r for r in rows}
    assert (by["holdout", 5].labeled, by["holdout", 5].accepted) == (2, 1)  # a, c (b is tune)
    assert (by["all", 5].labeled, by["all", 5].accepted) == (3, 2)
    assert by["all", 25].labeled == 4 and by["all", 25].great == 2


def test_as_labeled_uses_the_rank_at_label_time():
    by = {(r.subset, r.k): r for r in as_labeled(labels())}
    assert by["all", 5].labeled == 3 and by["all", 25].labeled == 3  # d was rank 30


def test_pair_order_rewards_putting_better_grades_first():
    perfect = pair_order({"m": ["a", "d", "b", "c"]}, labels())
    backwards = pair_order({"m": ["c", "b", "d", "a"]}, labels())
    allp = {r.subset: r for r in perfect}
    assert allp["all"].pairs == 5 and allp["all"].rate == 1.0  # a>b, a>c, d>b, d>c, b>c
    assert {r.subset: r for r in backwards}["all"].rate == 0.0
    assert allp["holdout"].pairs == 2  # a>c, d>c


def test_precision_and_interval():
    r = Row("m", "all", 5, 4, 3, 1)
    lo, hi = r.ci
    assert r.precision == 0.75 and 0.2 < lo < 0.75 < hi <= 1.0
