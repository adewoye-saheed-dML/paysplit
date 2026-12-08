"""Pure unit tests for the split allocation engine, money rounding, and expected salary date."""
import random
from datetime import date, datetime, timedelta, timezone

import pytest

from apps.accounts.services import next_expected_salary_date
from apps.core.money import major_to_minor, percent_of
from apps.splits.engine import RuleSnapshot, plan_split


def _snap(rule_id, priority, offset_sec, method, value, dest="wallet"):
    t0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    return RuleSnapshot(
        rule_id=rule_id,
        priority=priority,
        created_at=t0 + timedelta(seconds=offset_sec),
        method=method,
        fixed_amount_minor=value if method == "fixed" else None,
        percentage_bps=value if method == "percentage" else None,
        destination_type=dest,
    )


def test_brief_worked_example():
    # Brief example: 600,000 NGN = 60,000,000 kobo
    # 10% tithe, 100k mother, 50k brother, 200k savings -> 410k allocated, 190k remaining
    rules = [
        _snap("savings", 4, 40, "fixed", 20_000_000, "wallet"),
        _snap("tithe", 1, 10, "percentage", 1000, "beneficiary"),
        _snap("brother", 3, 30, "fixed", 5_000_000, "beneficiary"),
        _snap("mother", 2, 20, "fixed", 10_000_000, "beneficiary"),
    ]
    planned, remaining = plan_split(base_minor=60_000_000, available_minor=60_000_000, rules=rules)
    assert [p.rule_id for p in planned] == ["tithe", "mother", "brother", "savings"]
    assert [p.allocated_minor for p in planned] == [6_000_000, 10_000_000, 5_000_000, 20_000_000]
    assert all(p.status == "planned" for p in planned)
    assert remaining == 19_000_000


def test_insufficient_funds_skips_rule_and_percentage_uses_original_base():
    # Salary = 100,000 NGN (10,000,000 kobo)
    # P1: 80k fixed -> allocated (20k left)
    # P2: 50k fixed -> SKIPPED (insufficient funds; requested 50k, available 20k)
    # P3: 10% -> 10% of ORIGINAL 100k = 10k <= 20k -> allocated (10k left)
    rules = [
        _snap("p1", 1, 1, "fixed", 8_000_000),
        _snap("p2", 2, 2, "fixed", 5_000_000),
        _snap("p3", 3, 3, "percentage", 1000),
    ]
    planned, remaining = plan_split(base_minor=10_000_000, available_minor=10_000_000, rules=rules)
    assert planned[0].status == "planned" and planned[0].allocated_minor == 8_000_000
    assert planned[1].status == "skipped" and planned[1].skip_reason == "insufficient_funds"
    assert planned[1].requested_minor == 5_000_000 and planned[1].available_before_minor == 2_000_000
    assert planned[2].status == "planned" and planned[2].allocated_minor == 1_000_000
    assert remaining == 1_000_000


def test_equal_priority_tie_breaks_by_created_at():
    rules = [
        _snap("later", 2, 100, "fixed", 600),
        _snap("earlier", 2, 10, "fixed", 600),
    ]
    planned, remaining = plan_split(base_minor=1000, available_minor=1000, rules=rules)
    assert planned[0].rule_id == "earlier" and planned[0].status == "planned"
    assert planned[1].rule_id == "later" and planned[1].status == "skipped"
    assert remaining == 400


def test_floor_rounding_never_over_allocates():
    # Three 33.33% rules on 100 kobo -> 33 + 33 + 33 = 99, 1 kobo remains
    assert percent_of(100, 3333) == 33
    assert major_to_minor("1500.50") == 150050
    rules = [_snap(f"r{i}", i, i, "percentage", 3334) for i in range(1, 4)]
    planned, remaining = plan_split(base_minor=100, available_minor=100, rules=rules)
    assert sum(p.allocated_minor for p in planned) <= 100
    assert sum(p.allocated_minor for p in planned) + remaining == 100


def test_randomized_property_never_exceeds_available():
    rng = random.Random(42)
    for _ in range(100):
        base = rng.randint(1, 100_000_000)
        avail = rng.randint(0, base)
        rules = []
        for i in range(rng.randint(1, 10)):
            if rng.random() < 0.5:
                rules.append(_snap(f"r{i}", rng.randint(1, 10), i, "fixed", rng.randint(1, base)))
            else:
                rules.append(_snap(f"r{i}", rng.randint(1, 10), i, "percentage", rng.randint(1, 10000)))
        planned, rem = plan_split(base_minor=base, available_minor=avail, rules=rules)
        total = sum(p.allocated_minor for p in planned)
        assert total <= avail
        assert total + rem == avail


@pytest.mark.parametrize(
    "day,today,expected",
    [
        (31, date(2026, 2, 1), date(2026, 2, 28)),
        (31, date(2028, 2, 1), date(2028, 2, 29)),  # leap year
        (31, date(2026, 4, 15), date(2026, 4, 30)),
        (25, date(2026, 12, 26), date(2027, 1, 25)),  # rollover to next year
        (25, date(2026, 12, 25), date(2026, 12, 25)),
    ],
)
def test_expected_salary_date_clamping(day, today, expected):
    assert next_expected_salary_date(day, today=today) == expected
