import os
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_db
from models import User, Wallet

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

    wallets = db.scalars(select(Wallet).where(Wallet.user_id == user.id)).all()

    return {"id": wallet.id, "name": wallet.name}