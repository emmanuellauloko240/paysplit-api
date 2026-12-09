import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models import LedgerEntry, SplitRule, SplitRun


def account_balance(db: Session, user_id: int, account: str) -> int:
    total = db.scalar(
        select(func.coalesce(func.sum(LedgerEntry.amount_kobo), 0)).where(
            LedgerEntry.user_id == user_id, LedgerEntry.account == account
        )
    )
    return int(total)


def post_transfer(db, user_id, from_account, to_account, amount, memo, run_id=None):
    """Two ledger lines that cancel out: money leaves one place, arrives in another."""
    group = str(uuid.uuid4())
    db.add(LedgerEntry(user_id=user_id, group_id=group, account=from_account,
                       amount_kobo=-amount, split_run_id=run_id, memo=memo))
    db.add(LedgerEntry(user_id=user_id, group_id=group, account=to_account,
                       amount_kobo=amount, split_run_id=run_id, memo=memo))


def calculate_split(income_kobo, rules):
    parts = []
    for rule in rules:
        if rule.kind == "fixed":
            amount = rule.value
        else:  # percent, stored in basis points: 10000 = 100%
            amount = income_kobo * rule.value // 10000   # whole kobo, rounded down
        parts.append((rule, amount))
    total = sum(amount for _, amount in parts)
    if total > income_kobo:
        raise ValueError("Split rules add up to more than the income")
    return parts, income_kobo - total   # leftover stays in the collection account


def run_split(db: Session, user_id: int, cycle_key: str):
    existing = db.scalar(
        select(SplitRun).where(SplitRun.user_id == user_id, SplitRun.cycle_key == cycle_key)
    )
    if existing:
        return existing, False

    income = account_balance(db, user_id, "collection")
    if income <= 0:
        raise ValueError("No money in the collection account")
    rules = db.scalars(
        select(SplitRule).where(SplitRule.user_id == user_id).order_by(SplitRule.id)
    ).all()
    if not rules:
        raise ValueError("No split rules set up")

    parts, _leftover = calculate_split(income, rules)

    run = SplitRun(user_id=user_id, cycle_key=cycle_key, income_kobo=income, status="completed")
    db.add(run)
    try:
        db.flush()   # the UNIQUE(user_id, cycle_key) rule is enforced here
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(SplitRun).where(SplitRun.user_id == user_id, SplitRun.cycle_key == cycle_key)
        )
        return existing, False

    for rule, amount in parts:
        if amount > 0:
            post_transfer(db, user_id, "collection",
                          f"{rule.target_type}:{rule.target_id}",
                          amount, f"split {cycle_key}", run.id)
    db.commit()
    return run, True