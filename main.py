from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr

SECRET = "change-me"   # later this goes in an environment variable
ph = PasswordHasher()  # hashes passwords safely (argon2)
bearer = HTTPBearer()
app = FastAPI(title="PaySplit API")

users = {}  # temporary storage; we replace this with PostgreSQL later


class Credentials(BaseModel):
    email: EmailStr
    password: str


def make_token(email: str) -> str:
    expires = datetime.now(timezone.utc) + timedelta(minutes=30)
    return jwt.encode({"sub": email, "exp": expires}, SECRET, algorithm="HS256")


def current_user(creds: HTTPAuthorizationCredentials = Depends(bearer)) -> str:
    try:
        payload = jwt.decode(creds.credentials, SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return payload["sub"]


@app.post("/auth/signup", status_code=201)
def signup(data: Credentials):
    if data.email in users:
        raise HTTPException(status_code=409, detail="Email already registered")
    users[data.email] = {"password_hash": ph.hash(data.password)}
    return {"message": "Account created"}


@app.post("/auth/login")
def login(data: Credentials):
    user = users.get(data.email)
    if not user:
        raise HTTPException(status_code=401, detail="Wrong email or password")
    try:
        ph.verify(user["password_hash"], data.password)
    except VerifyMismatchError:
        raise HTTPException(status_code=401, detail="Wrong email or password")
    return {"access_token": make_token(data.email), "token_type": "bearer"}


@app.get("/wallets")
def my_wallets(email: str = Depends(current_user)):
    # Fake data for now. Later this reads from the database,
    # filtered to ONLY this user's wallets.
    return [{"id": 1, "name": "Savings", "balance_kobo": 20000000}]