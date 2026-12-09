import os
from datetime import datetime, timedelta, timezone
from typing import Literal

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_db
from engine import account_balance, post_transfer, run_split
from models import Beneficiary, LedgerEntry, SplitRule, User, Wallet

load_dotenv()
SECRET = os.getenv("JWT_SECRET")
if not SECRET:
    raise RuntimeError("JWT_SECRET not found. Check your .env file.")

ph = PasswordHasher()
bearer = HTTPBearer()
app = FastAPI(title="PaySplit API")


class Credentials(BaseModel):
    email: EmailStr
    password: str


class WalletIn(BaseModel):
    name: str


class BeneficiaryIn(BaseModel):
    name: str
    bank_code: str
    account_number: str

class RuleIn(BaseModel):
    kind: Literal["fixed", "percent"]
    value: int = Field(gt=0)
    target_type: Literal["wallet", "beneficiary"]
    target_id: int


class IncomeIn(BaseModel):
    amount_kobo: int = Field(gt=0)


class RunIn(BaseModel):
    cycle_key: str | None = None

class RuleIn(BaseModel):
    kind: Literal["fixed", "percent"]
    value: int = Field(gt=0)
    target_type: Literal["wallet", "beneficiary"]
    target_id: int


class IncomeIn(BaseModel):
    amount_kobo: int = Field(gt=0)


class RunIn(BaseModel):
    cycle_key: str | None = None

def make_token(user_id: int) -> str:
    expires = datetime.now(timezone.utc) + timedelta(minutes=30)
    return jwt.encode({"sub": str(user_id), "exp": expires}, SECRET, algorithm="HS256")


def current_user(
    creds: HTTPAuthorizationCredentials = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    try:
        payload = jwt.decode(creds.credentials, SECRET, algorithms=["HS256"])
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return user


@app.post("/auth/signup", status_code=201)
def signup(data: Credentials, db: Session = Depends(get_db)):
    email = data.email.lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="Email already registered")
    db.add(User(email=email, password_hash=ph.hash(data.password)))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Email already registered")
    return {"message": "Account created"}


@app.post("/auth/login")
def login(data: Credentials, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == data.email.lower()))
    if not user:
        raise HTTPException(status_code=401, detail="Wrong email or password")
    try:
        ph.verify(user.password_hash, data.password)
    except VerifyMismatchError:
        raise HTTPException(status_code=401, detail="Wrong email or password")
    return {"access_token": make_token(user.id), "token_type": "bearer"}


@app.post("/wallets", status_code=201)
def create_wallet(
    data: WalletIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    wallet = Wallet(user_id=user.id, name=data.name)
    db.add(wallet)
    db.commit()
    db.refresh(wallet)
    return {"id": wallet.id, "name": wallet.name}


@app.get("/wallets")
def list_wallets(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    wallets = db.scalars(select(Wallet).where(Wallet.user_id == user.id)).all()
    return [{"id": w.id, "name": w.name} for w in wallets]


@app.post("/beneficiaries", status_code=201)
def create_beneficiary(
    data: BeneficiaryIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    beneficiary = Beneficiary(
        user_id=user.id,
        name=data.name,
        bank_code=data.bank_code,
        account_number=data.account_number,
    )
    db.add(beneficiary)
    db.commit()
    db.refresh(beneficiary)
    return {"id": beneficiary.id, "name": beneficiary.name}


@app.get("/beneficiaries")
def list_beneficiaries(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    rows = db.scalars(
        select(Beneficiary).where(Beneficiary.user_id == user.id)
    ).all()
    return [
        {
            "id": b.id,
            "name": b.name,
            "bank_code": b.bank_code,
            "account_number": b.account_number,
        }
        for b in rows
    ]

@app.post("/split-rules", status_code=201)
def create_rule(data: RuleIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    model = Wallet if data.target_type == "wallet" else Beneficiary
    target = db.get(model, data.target_id)
    if not target or target.user_id != user.id:
        raise HTTPException(status_code=404, detail="Target not found")
    if data.kind == "percent":
        used = db.scalar(
            select(func.coalesce(func.sum(SplitRule.value), 0)).where(
                SplitRule.user_id == user.id, SplitRule.kind == "percent"
            )
        )
        if used + data.value > 10000:
            raise HTTPException(status_code=422, detail="Percentages add up to more than 100%")
    rule = SplitRule(user_id=user.id, **data.model_dump())
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return {"id": rule.id}


@app.get("/split-rules")
def list_rules(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rules = db.scalars(select(SplitRule).where(SplitRule.user_id == user.id)).all()
    return [
        {"id": r.id, "kind": r.kind, "value": r.value,
         "target_type": r.target_type, "target_id": r.target_id}
        for r in rules
    ]


@app.delete("/split-rules/{rule_id}", status_code=204)
def delete_rule(rule_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    rule = db.get(SplitRule, rule_id)
    if not rule or rule.user_id != user.id:
        raise HTTPException(status_code=404, detail="Rule not found")
    db.delete(rule)
    db.commit()


@app.post("/income/simulate", status_code=201)
def simulate_income(data: IncomeIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    post_transfer(db, user.id, "external:salary", "collection", data.amount_kobo, "simulated salary")
    db.commit()
    return {"collection_kobo": account_balance(db, user.id, "collection")}


@app.post("/splits/run")
def trigger_split(data: RunIn = RunIn(), user: User = Depends(current_user), db: Session = Depends(get_db)):
    cycle_key = data.cycle_key or datetime.now(timezone.utc).strftime("%Y-%m")
    try:
        run, created = run_split(db, user.id, cycle_key)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {"run_id": run.id, "cycle_key": run.cycle_key,
            "income_kobo": run.income_kobo, "already_ran": not created}


@app.get("/balances")
def balances(user: User = Depends(current_user), db: Session = Depends(get_db)):
    wallets = db.scalars(select(Wallet).where(Wallet.user_id == user.id)).all()
    bens = db.scalars(select(Beneficiary).where(Beneficiary.user_id == user.id)).all()
    return {
        "collection_kobo": account_balance(db, user.id, "collection"),
        "wallets": [{"id": w.id, "name": w.name,
                     "balance_kobo": account_balance(db, user.id, f"wallet:{w.id}")} for w in wallets],
        "beneficiaries": [{"id": b.id, "name": b.name,
                           "received_kobo": account_balance(db, user.id, f"beneficiary:{b.id}")} for b in bens],
    }


@app.get("/transactions")
def transactions(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(
        select(LedgerEntry).where(LedgerEntry.user_id == user.id)
        .order_by(LedgerEntry.id.desc()).limit(100)
    ).all()
    return [{"id": e.id, "group_id": e.group_id, "account": e.account,
             "amount_kobo": e.amount_kobo, "memo": e.memo, "created_at": e.created_at}
            for e in rows]


@app.post("/split-rules", status_code=201)
def create_rule(data: RuleIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    model = Wallet if data.target_type == "wallet" else Beneficiary
    target = db.get(model, data.target_id)
    if not target or target.user_id != user.id:
        raise HTTPException(status_code=404, detail="Target not found")
    if data.kind == "percent":
        used = db.scalar(
            select(func.coalesce(func.sum(SplitRule.value), 0)).where(
                SplitRule.user_id == user.id, SplitRule.kind == "percent"
            )
        )
        if used + data.value > 10000:
            raise HTTPException(status_code=422, detail="Percentages add up to more than 100%")
    rule = SplitRule(user_id=user.id, **data.model_dump())
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return {"id": rule.id}


@app.get("/split-rules")
def list_rules(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rules = db.scalars(select(SplitRule).where(SplitRule.user_id == user.id)).all()
    return [
        {"id": r.id, "kind": r.kind, "value": r.value,
         "target_type": r.target_type, "target_id": r.target_id}
        for r in rules
    ]


@app.delete("/split-rules/{rule_id}", status_code=204)
def delete_rule(rule_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    rule = db.get(SplitRule, rule_id)
    if not rule or rule.user_id != user.id:
        raise HTTPException(status_code=404, detail="Rule not found")
    db.delete(rule)
    db.commit()


@app.post("/income/simulate", status_code=201)
def simulate_income(data: IncomeIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    post_transfer(db, user.id, "external:salary", "collection", data.amount_kobo, "simulated salary")
    db.commit()
    return {"collection_kobo": account_balance(db, user.id, "collection")}


@app.post("/splits/run")
def trigger_split(data: RunIn = RunIn(), user: User = Depends(current_user), db: Session = Depends(get_db)):
    cycle_key = data.cycle_key or datetime.now(timezone.utc).strftime("%Y-%m")
    try:
        run, created = run_split(db, user.id, cycle_key)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {"run_id": run.id, "cycle_key": run.cycle_key,
            "income_kobo": run.income_kobo, "already_ran": not created}


@app.get("/balances")
def balances(user: User = Depends(current_user), db: Session = Depends(get_db)):
    wallets = db.scalars(select(Wallet).where(Wallet.user_id == user.id)).all()
    bens = db.scalars(select(Beneficiary).where(Beneficiary.user_id == user.id)).all()
    return {
        "collection_kobo": account_balance(db, user.id, "collection"),
        "wallets": [{"id": w.id, "name": w.name,
                     "balance_kobo": account_balance(db, user.id, f"wallet:{w.id}")} for w in wallets],
        "beneficiaries": [{"id": b.id, "name": b.name,
                           "received_kobo": account_balance(db, user.id, f"beneficiary:{b.id}")} for b in bens],
    }


@app.get("/transactions")
def transactions(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(
        select(LedgerEntry).where(LedgerEntry.user_id == user.id)
        .order_by(LedgerEntry.id.desc()).limit(100)
    ).all()
    return [{"id": e.id, "group_id": e.group_id, "account": e.account,
             "amount_kobo": e.amount_kobo, "memo": e.memo, "created_at": e.created_at}
            for e in rows]