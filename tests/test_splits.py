import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

import main
from database import engine as db_engine
from engine import account_balance, post_transfer, run_split
from models import Beneficiary, KycRecord, PaystackTransfer, SplitRule, User, Wallet


def make_user(db):
    user = User(
        email=f"pytest-{uuid.uuid4().hex[:8]}@test.com",
        password_hash="not-a-real-hash",
    )
    db.add(user)
    db.commit()
    return user


def test_split_totals_add_up_exactly():
    with Session(db_engine) as db:
        user = make_user(db)

        wallet = Wallet(user_id=user.id, name="Savings")
        ben = Beneficiary(user_id=user.id, name="Mum",
                          bank_code="057", account_number="1000000001")
        db.add_all([wallet, ben])
        db.commit()

        db.add_all([
            SplitRule(user_id=user.id, kind="percent", value=3333,
                      target_type="wallet", target_id=wallet.id),
            SplitRule(user_id=user.id, kind="percent", value=3333,
                      target_type="beneficiary", target_id=ben.id),
        ])
        db.commit()

        income = 100001
        post_transfer(db, user.id, "external:salary", "collection", income, "test salary")
        db.commit()

        run, created = run_split(db, user.id, "test-cycle")
        assert created is True

        wallet_kobo = account_balance(db, user.id, f"wallet:{wallet.id}")
        ben_kobo = account_balance(db, user.id, f"beneficiary:{ben.id}")
        collection_kobo = account_balance(db, user.id, "collection")

        assert wallet_kobo == 33330
        assert ben_kobo == 33330
        assert collection_kobo == 33341
        assert wallet_kobo + ben_kobo + collection_kobo == income


def test_second_run_of_same_cycle_moves_nothing():
    with Session(db_engine) as db:
        user = make_user(db)

        wallet = Wallet(user_id=user.id, name="Savings")
        db.add(wallet)
        db.commit()

        db.add(SplitRule(user_id=user.id, kind="percent", value=5000,
                         target_type="wallet", target_id=wallet.id))
        db.commit()

        post_transfer(db, user.id, "external:salary", "collection", 200000, "test salary")
        db.commit()

        first_run, created = run_split(db, user.id, "same-cycle")
        assert created is True
        assert account_balance(db, user.id, f"wallet:{wallet.id}") == 100000
        assert account_balance(db, user.id, "collection") == 100000

        post_transfer(db, user.id, "external:salary", "collection", 50000, "late income")
        db.commit()

        second_run, created = run_split(db, user.id, "same-cycle")
        assert created is False
        assert second_run.id == first_run.id
        assert account_balance(db, user.id, f"wallet:{wallet.id}") == 100000
        assert account_balance(db, user.id, "collection") == 150000


def test_same_idempotency_key_creates_only_one_transfer(monkeypatch):
    calls = []

    def fake_create_recipient(name, account_number, bank_code):
        return 201, {"status": True, "data": {"recipient_code": "RCP_pytest"}}

    def fake_initiate_transfer(amount_kobo, recipient_code, reference):
        calls.append(reference)
        return 200, {"status": True, "message": "Transfer queued",
                     "data": {"transfer_code": "TRF_pytest", "status": "pending"}}

    monkeypatch.setattr(main, "create_recipient", fake_create_recipient)
    monkeypatch.setattr(main, "initiate_transfer", fake_initiate_transfer)

    with Session(db_engine) as db:
        user = make_user(db)

        ben = Beneficiary(user_id=user.id, name="Mum",
                          bank_code="057", account_number="1000000001")
        db.add(ben)
        db.add(KycRecord(user_id=user.id, status="verified"))
        db.commit()

        db.add(SplitRule(user_id=user.id, kind="percent", value=10000,
                         target_type="beneficiary", target_id=ben.id))
        db.commit()

        post_transfer(db, user.id, "external:salary", "collection", 100000, "test salary")
        db.commit()
        run_split(db, user.id, "transfer-cycle")
        assert account_balance(db, user.id, f"beneficiary:{ben.id}") == 100000

        data = main.TransferIn(beneficiary_id=ben.id, amount_kobo=30000,
                               idempotency_key="pytest-key-123")

        first = main.create_transfer(data, user, db)
        assert first["already_submitted"] is False

        second = main.create_transfer(data, user, db)
        assert second["already_submitted"] is True
        assert second["transfer_id"] == first["transfer_id"]

        assert len(calls) == 1

        count = db.scalar(
            select(func.count()).select_from(PaystackTransfer)
            .where(PaystackTransfer.user_id == user.id)
        )
        assert count == 1

        assert account_balance(db, user.id, f"beneficiary:{ben.id}") == 70000