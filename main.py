import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_db
from engine import account_balance, post_transfer, run_split
from models import (
    AuditLog, Beneficiary, KycRecord, LedgerEntry, PasswordReset, PaystackTransfer,
    SplitRule, User, Wallet, WebhookEvent,
)
from paystack import create_recipient, initiate_transfer

load_dotenv()
SECRET = os.getenv("JWT_SECRET")
if not SECRET:
    raise RuntimeError("JWT_SECRET not found. Check your .env file.")

ph = PasswordHasher()
bearer = HTTPBearer()
app = FastAPI(title="PaySplit API")


# ---------- Input shapes (what clients send) ----------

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


class TransferIn(BaseModel):
    beneficiary_id: int
    amount_kobo: int = Field(gt=0)
    idempotency_key: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class KycIn(BaseModel):
    id_type: Literal["nin", "bvn"]
    id_number: str = Field(pattern=r"^\d{11}$")


class ResetRequestIn(BaseModel):
    email: EmailStr


class ResetConfirmIn(BaseModel):
    new_password: str = Field(min_length=8)
    token: str


# ---------- Helpers ----------

def make_token(user_id: int) -> str:
    expires = datetime.now(timezone.utc) + timedelta(minutes=30)
    return jwt.encode({"sub": str(user_id), "exp": expires}, SECRET, algorithm="HS256")


def audit(db: Session, user_id, action: str, detail: str = ""):
    """Write one permanent line to the audit log.
    Never put passwords, tokens or full ID numbers here."""
    db.add(AuditLog(user_id=user_id, action=action, detail=detail[:300]))
    db.commit()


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


# ---------- Auth ----------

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
        audit(db, None, "login_failed", "unknown email")
        raise HTTPException(status_code=401, detail="Wrong email or password")
    try:
        ph.verify(user.password_hash, data.password)
    except VerifyMismatchError:
        audit(db, user.id, "login_failed", "wrong password")
        raise HTTPException(status_code=401, detail="Wrong email or password")
    audit(db, user.id, "login_success")
    return {"access_token": make_token(user.id), "token_type": "bearer"}


@app.post("/auth/password-reset/request")
def password_reset_request(data: ResetRequestIn, db: Session = Depends(get_db)):
    # Same reply whether or not the email exists, so nobody can probe for accounts.
    response = {"message": "If that email exists, a reset link has been sent"}
    user = db.scalar(select(User).where(User.email == data.email.lower()))
    if not user:
        return response
    token = secrets.token_urlsafe(32)
    db.add(PasswordReset(
        user_id=user.id,
        token_hash=hashlib.sha256(token.encode()).hexdigest(),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
    ))
    db.commit()
    audit(db, user.id, "password_reset_requested")
    if os.getenv("DEV_RETURN_RESET_TOKEN", "").lower() == "true":
        response["dev_reset_token"] = token
    return response


@app.post("/auth/password-reset/confirm")
def password_reset_confirm(data: ResetConfirmIn, db: Session = Depends(get_db)):
    token_hash = hashlib.sha256(data.token.encode()).hexdigest()
    reset = db.scalar(select(PasswordReset).where(PasswordReset.token_hash == token_hash))
    if (
        not reset
        or reset.used
        or reset.expires_at < datetime.now(timezone.utc)
    ):
        raise HTTPException(status_code=400, detail="Invalid or expired reset token")
    user = db.get(User, reset.user_id)
    user.password_hash = ph.hash(data.new_password)
    reset.used = True
    db.commit()
    audit(db, user.id, "password_reset_completed")
    return {"message": "Password updated"}


# ---------- Wallets ----------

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


@app.put("/wallets/{wallet_id}")
def update_wallet(wallet_id: int, data: WalletIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    wallet = db.get(Wallet, wallet_id)
    if not wallet or wallet.user_id != user.id:
        raise HTTPException(status_code=404, detail="Wallet not found")
    wallet.name = data.name
    db.commit()
    return {"id": wallet.id, "name": wallet.name}


@app.delete("/wallets/{wallet_id}", status_code=204)
def delete_wallet(wallet_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    wallet = db.get(Wallet, wallet_id)
    if not wallet or wallet.user_id != user.id:
        raise HTTPException(status_code=404, detail="Wallet not found")
    if account_balance(db, user.id, f"wallet:{wallet.id}") != 0:
        raise HTTPException(status_code=409, detail="Wallet still holds money")
    rules = db.scalars(
        select(SplitRule).where(
            SplitRule.user_id == user.id,
            SplitRule.target_type == "wallet",
            SplitRule.target_id == wallet.id,
        )
    ).all()
    for rule in rules:
        db.delete(rule)
    db.delete(wallet)
    db.commit()


# ---------- Beneficiaries ----------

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


@app.put("/beneficiaries/{beneficiary_id}")
def update_beneficiary(beneficiary_id: int, data: BeneficiaryIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    ben = db.get(Beneficiary, beneficiary_id)
    if not ben or ben.user_id != user.id:
        raise HTTPException(status_code=404, detail="Beneficiary not found")
    ben.name = data.name
    ben.bank_code = data.bank_code
    ben.account_number = data.account_number
    db.commit()
    return {"id": ben.id, "name": ben.name}


@app.delete("/beneficiaries/{beneficiary_id}", status_code=204)
def delete_beneficiary(beneficiary_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    ben = db.get(Beneficiary, beneficiary_id)
    if not ben or ben.user_id != user.id:
        raise HTTPException(status_code=404, detail="Beneficiary not found")
    if account_balance(db, user.id, f"beneficiary:{ben.id}") != 0:
        raise HTTPException(status_code=409, detail="Beneficiary still has money allocated")
    if db.scalar(select(PaystackTransfer).where(PaystackTransfer.beneficiary_id == ben.id)):
        raise HTTPException(status_code=409, detail="Beneficiary has transfer history")
    rules = db.scalars(
        select(SplitRule).where(
            SplitRule.user_id == user.id,
            SplitRule.target_type == "beneficiary",
            SplitRule.target_id == ben.id,
        )
    ).all()
    for rule in rules:
        db.delete(rule)
    db.delete(ben)
    db.commit()


# ---------- Split rules, income, split engine ----------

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


# ---------- Payouts (Paystack) ----------

@app.post("/transfers", status_code=201)
def create_transfer(data: TransferIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    # The reference is created BEFORE calling Paystack, so a retry can never pay twice.
    reference = f"ps-{user.id}-{data.idempotency_key}".lower()

    existing = db.scalar(select(PaystackTransfer).where(PaystackTransfer.reference == reference))
    if existing:
        return {"transfer_id": existing.id, "reference": existing.reference,
                "status": existing.status, "already_submitted": True}

    kyc = db.scalar(select(KycRecord).where(KycRecord.user_id == user.id))
    if not kyc or kyc.status != "verified":
        raise HTTPException(status_code=403, detail="Identity verification required before payouts")

    ben = db.get(Beneficiary, data.beneficiary_id)
    if not ben or ben.user_id != user.id:
        raise HTTPException(status_code=404, detail="Beneficiary not found")

    available = account_balance(db, user.id, f"beneficiary:{ben.id}")
    if available < data.amount_kobo:
        raise HTTPException(status_code=422, detail="Not enough allocated to this beneficiary")

    code, body = create_recipient(ben.name, ben.account_number, ben.bank_code)
    if code not in (200, 201) or not body.get("status"):
        raise HTTPException(status_code=502, detail=body.get("message", "Paystack refused the recipient"))

    transfer = PaystackTransfer(
        user_id=user.id, beneficiary_id=ben.id, amount_kobo=data.amount_kobo,
        reference=reference, recipient_code=body["data"]["recipient_code"], status="pending",
    )
    db.add(transfer)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Duplicate request, try again")
    db.refresh(transfer)

    code, body = initiate_transfer(data.amount_kobo, transfer.recipient_code, reference)
    if code in (200, 201) and body.get("status"):
        transfer.transfer_code = body["data"].get("transfer_code")
        transfer.status = body["data"].get("status", "pending")
        post_transfer(db, user.id, f"beneficiary:{ben.id}", "external:paystack",
                      data.amount_kobo, f"paystack {reference}")
    elif body.get("code") == "transfer_unavailable":
        transfer.status = "provider_blocked"
    else:
        transfer.status = "failed"
    db.commit()

    audit(db, user.id, "transfer_created", f"{reference} {transfer.status}")
    return {"transfer_id": transfer.id, "reference": reference, "status": transfer.status,
            "provider_message": body.get("message"), "already_submitted": False}


@app.post("/webhooks/paystack")
async def paystack_webhook(request: Request, db: Session = Depends(get_db)):
    raw = await request.body()
    secret = os.getenv("PAYSTACK_SECRET_KEY", "")
    expected = hmac.new(secret.encode(), raw, hashlib.sha512).hexdigest()
    received = request.headers.get("x-paystack-signature", "")
    if not secret or not hmac.compare_digest(expected, received):
        raise HTTPException(status_code=401, detail="Invalid signature")

    payload = json.loads(raw)
    event = payload.get("event", "")
    data = payload.get("data", {})
    reference = data.get("reference", "")

    # Remember this event. The UNIQUE rule refuses a repeat.
    db.add(WebhookEvent(event_key=f"{event}:{reference}", event_type=event))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return {"status": "duplicate ignored"}

    transfer = db.scalar(
        select(PaystackTransfer).where(PaystackTransfer.reference == reference)
    )
    if transfer and event in ("transfer.success", "transfer.failed", "transfer.reversed"):
        new_status = event.split(".")[1]
        if new_status == "success":
            if transfer.status in ("pending", "otp"):
                transfer.status = "success"
        elif transfer.status in ("pending", "otp", "success"):
            # Payout did not complete: put the money back with a new ledger entry
            post_transfer(db, transfer.user_id, "external:paystack",
                          f"beneficiary:{transfer.beneficiary_id}",
                          transfer.amount_kobo, f"reversal {reference}")
            transfer.status = new_status
    db.commit()
    return {"status": "ok"}


# ---------- KYC ----------

@app.post("/kyc/submit")
def kyc_submit(data: KycIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    record = db.scalar(select(KycRecord).where(KycRecord.user_id == user.id))
    if record and record.status == "verified":
        return {"status": "verified"}
    if not record:
        record = KycRecord(user_id=user.id)
        db.add(record)
    record.id_type = data.id_type
    record.id_last4 = data.id_number[-4:]      # only the last 4 digits are kept
    record.status = "pending_provider"
    db.commit()
    audit(db, user.id, "kyc_submitted", f"{data.id_type} ending {data.id_number[-4:]}")
    return {
        "status": record.status,
        "id_type": record.id_type,
        "id_last4": record.id_last4,
        "note": "Identity provider check not completed. Payouts stay blocked.",
    }


@app.get("/kyc/status")
def kyc_status(user: User = Depends(current_user), db: Session = Depends(get_db)):
    record = db.scalar(select(KycRecord).where(KycRecord.user_id == user.id))
    if not record:
        return {"status": "unverified"}
    return {"status": record.status, "id_type": record.id_type, "id_last4": record.id_last4}


@app.post("/kyc/sandbox-approve")
def kyc_sandbox_approve(user: User = Depends(current_user), db: Session = Depends(get_db)):
    # Only works when KYC_SANDBOX_MODE is "true" (local demo). Off on the live server.
    if os.getenv("KYC_SANDBOX_MODE", "").lower() != "true":
        raise HTTPException(status_code=404, detail="Not found")
    record = db.scalar(select(KycRecord).where(KycRecord.user_id == user.id))
    if not record:
        raise HTTPException(status_code=422, detail="Submit KYC first")
    record.status = "verified"
    record.provider_ref = "sandbox-switch"
    db.commit()
    audit(db, user.id, "kyc_sandbox_approved")
    return {"status": record.status, "provider_ref": record.provider_ref}


# ---------- Audit log ----------

@app.get("/audit-logs")
def list_audit_logs(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(
        select(AuditLog).where(AuditLog.user_id == user.id)
        .order_by(AuditLog.id.desc()).limit(50)
    ).all()
    return [{"id": a.id, "action": a.action, "detail": a.detail, "created_at": a.created_at}
            for a in rows]