"""Pure, deterministic salary split allocation engine (FR-15, FR-19).

No Django ORM, no database, and no payment-provider imports.
"""
from dataclasses import dataclass
from datetime import datetime

from apps.core.money import percent_of


@dataclass(frozen=True)
class RuleSnapshot:
    rule_id: str
    priority: int
    created_at: datetime
    method: str  # "fixed" | "percentage"
    fixed_amount_minor: int | None
    percentage_bps: int | None
    destination_type: str  # "wallet" | "beneficiary"


@dataclass(frozen=True)
class PlannedAllocation:
    rule_id: str
    requested_minor: int
    allocated_minor: int
    status: str  # "planned" | "skipped"
    skip_reason: str | None  # "insufficient_funds" | "zero_amount"
    available_before_minor: int


def plan_split(
    *,
    base_minor: int,
    available_minor: int,
    rules: list[RuleSnapshot],
) -> tuple[list[PlannedAllocation], int]:
    """Evaluate rules in deterministic priority order.

    Rules:
    - Ordered by ascending priority (1 = highest, 10 = lowest), then earliest `created_at`, then `rule_id`.
    - Percentage rules always use `base_minor` (the original confirmed salary), NEVER the post-rule remainder.
    - Floor rounding (`percent_of`) ensures total allocations never exceed `available_minor`.
    - If a rule's full requested amount exceeds remaining funds, it is skipped (never partially fulfilled)
      and subsequent rules are still evaluated against remaining funds.
    - Returns `(planned_allocations, unallocated_remainder_minor)`.
    """
    if base_minor < 0 or available_minor < 0:
        raise ValueError("base_minor and available_minor must be >= 0")

    remaining = available_minor
    ordered = sorted(rules, key=lambda r: (r.priority, r.created_at, r.rule_id))
    planned: list[PlannedAllocation] = []

    for rule in ordered:
        if rule.method == "fixed":
            requested = int(rule.fixed_amount_minor or 0)
        elif rule.method == "percentage":
            requested = percent_of(base_minor, int(rule.percentage_bps or 0))
        else:
            raise ValueError(f"Unsupported allocation method: {rule.method}")

        if requested <= 0:
            planned.append(
                PlannedAllocation(
                    rule_id=rule.rule_id,
                    requested_minor=requested,
                    allocated_minor=0,
                    status="skipped",
                    skip_reason="zero_amount",
                    available_before_minor=remaining,
                )
            )
        elif requested > remaining:
            planned.append(
                PlannedAllocation(
                    rule_id=rule.rule_id,
                    requested_minor=requested,
                    allocated_minor=0,
                    status="skipped",
                    skip_reason="insufficient_funds",
                    available_before_minor=remaining,
                )
            )
        else:
            planned.append(
                PlannedAllocation(
                    rule_id=rule.rule_id,
                    requested_minor=requested,
                    allocated_minor=requested,
                    status="planned",
                    skip_reason=None,
                    available_before_minor=remaining,
                )
            )
            remaining -= requested

    return planned, remaining
