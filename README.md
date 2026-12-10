# PaySplit API

A backend that automatically splits a user's incoming salary into savings wallets and payouts to other people, based on rules the user defines. Built for the PaySplit backend assessment (internship practical project).

- **Live API docs:** https://paysplit-api-gyt6.onrender.com/docs
- **Demo video:** https://drive.google.com/file/d/1WxshuYa0qeZ9qDEhfZxufhmD28CT_bQo/view?usp=drive_link
- **Tool choices:** see [TOOLS.md](TOOLS.md)

> The live API runs on a free host, so the first request after a quiet period can take 30-60 seconds while it wakes up.

## What works

| Area | Status |
|---|---|
| Sign up, login (JWT), password reset (single-use, expiring token) | Done |
| Every query filtered by the logged-in user | Done |
| Wallets and beneficiaries: create, read, update, delete | Done |
| Split rules: create, read, delete | Done |
| Simulated salary into a collection account | Done (see Limitations) |
| Split engine: fixed and percentage rules, exact totals | Done |
| Double-entry ledger, balances, transaction history | Done |
| Never double-runs a pay cycle | Done |
| Paystack recipient creation and transfer request | Integrated (see Limitations) |
| Paystack webhook with signature check and duplicate protection | Done |
| Safe-to-retry transfers (idempotency key) | Done |
| KYC gate: payouts blocked until verified | Done (see Limitations) |
| Audit log of sensitive actions | Done |
| Automated tests (pytest) | Done |

## Limitations

- **Paystack payouts are blocked on my account.** Paystack refuses third-party payouts for starter business accounts. The recipient is created and the transfer request is sent, but the refusal is stored as `provider_blocked` and no ledger money moves.
- **Collection is simulated.** `POST /income/simulate` credits the `collection` ledger account. No real bank account is debited.
- **No KYC provider lookup.** Dojah's sign-up rejected a personal email. Only the ID type and **last 4 digits** are stored, status is `pending_provider`, and payouts stay blocked. For local demos, `POST /kyc/sandbox-approve` works only when `KYC_SANDBOX_MODE=true`. It is off on the live server. No liveness check.
- **Password reset has no email.** The token is returned in the response only when `DEV_RETURN_RESET_TOKEN=true` (local). Off on the live server.
- **Not built:** notifications and emails, an automatic monthly scheduler (`POST /splits/run` is the manual trigger), rate limiting on login, and a Postman collection (the `/docs` page covers every endpoint).

## Approach

**Money.** All amounts are integers in kobo, never floats. Percentages are basis points (1000 = 10%). A share is `income * value // 10000`. Any leftover stays in collection, so the parts always add up to the income exactly. If rules need more than the income, the run is rejected with 422 and nothing moves.

**Ledger.** Every movement writes two lines that cancel out (minus from one account, plus to another). A balance is the sum of an account's lines. Lines are never edited or deleted. A reversal is a new pair of lines.

**No double runs.** `split_runs` has `UNIQUE(user_id, cycle_key)`. Running the same cycle again returns `already_ran: true` and moves nothing.

**Safe transfers.** The client sends an `idempotency_key`. The server saves a unique reference (`ps-<user>-<key>`) **before** calling Paystack. Repeating the same key returns the saved transfer without calling Paystack again.

**Webhooks.** The HMAC-SHA512 signature is checked. Each event is stored with a unique key, so repeats are ignored. Failed or reversed transfers return the money with new ledger lines.

**Security.** argon2 password hashing. JWTs expire after 30 minutes. Reset tokens are stored only as a SHA-256 hash, expire after 15 minutes and work once. Inputs are validated with Pydantic. Secrets live in environment variables.

## Run it locally

```bash
git clone https://github.com/emmanuellauloko240/paysplit-api.git
cd paysplit-api
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Create a `.env` file (never commit it):

```
DATABASE_URL="postgresql://USER:PASSWORD@HOST/DBNAME?sslmode=require"
JWT_SECRET="a-long-random-string"
PAYSTACK_SECRET_KEY="sk_test_..."
KYC_SANDBOX_MODE="true"
DEV_RETURN_RESET_TOKEN="true"
```

The last two are for local testing only.

```bash
python create_tables.py
python -m uvicorn main:app --reload
```

Open http://127.0.0.1:8000/docs.

## Automated tests

`tests/test_splits.py` has three tests:

1. **Split totals add up exactly:** 100,001 kobo split 33.33% / 33.33% gives 33,330 + 33,330 + 33,341 leftover.
2. **Same cycle twice moves nothing,** even when new income arrives in between.
3. **Same idempotency key creates one transfer:** one database row, Paystack called once, money deducted once. Paystack is faked with pytest `monkeypatch`.

```bash
python -m pytest tests -v
```

Each test uses its own throwaway user.

## Main endpoints

| Method and path | Purpose |
|---|---|
| `POST /auth/signup`, `POST /auth/login` | Account and token |
| `POST /auth/password-reset/request`, `/confirm` | Password reset |
| `GET/POST /wallets`, `PUT/DELETE /wallets/{id}` | Wallets |
| `GET/POST /beneficiaries`, `PUT/DELETE /beneficiaries/{id}` | People to pay |
| `GET/POST /split-rules`, `DELETE /split-rules/{id}` | Fixed or percent rules |
| `POST /income/simulate` | Simulated salary |
| `POST /splits/run` | Run the split for a cycle |
| `GET /balances`, `GET /transactions` | Balances and ledger history |
| `POST /kyc/submit`, `GET /kyc/status` | Identity verification |
| `POST /transfers` | Pay a beneficiary (safe to retry) |
| `POST /webhooks/paystack` | Paystack callbacks |
| `GET /audit-logs` | Your own audit entries |

## Project layout

| File | Purpose |
|---|---|
| `main.py` | API endpoints |
| `models.py` | Database tables |
| `engine.py` | Ledger, balances, split engine |
| `paystack.py` | Paystack calls |
| `database.py` | Database connection |
| `create_tables.py` | Creates the tables |
| `tests/test_splits.py` | Automated tests |
| `test_webhook.py` | Sends a signed webhook twice to show duplicates are ignored |