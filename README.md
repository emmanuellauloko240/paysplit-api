# PaySplit API

A backend that automatically splits a user's incoming salary into savings wallets and payouts to other people, based on rules the user defines. Built for the PaySplit backend assessment (internship practical project).

://paysplit-api-gyt6.onrender.com
- **Interactive docs (OpenAPI/Swagger):** https://paysplit-api-gyt6.onrender.com/docs
- **OpenAPI spec (JSON):** https://paysplit-api-gyt6.onrender.com/openapi.json
- **Demo video:** TODO_ADD_LINK
- **Tool-choice writeup:** see [TOOLS.md](TOOLS.md)

> The live API runs on a free host, so the first request after a quiet period can take 30-60 seconds while it wakes up.

## What works

| Area | Status |
|---|---|
| Sign up, login (JWT), password reset (single-use, expiring token) | Done |
| Object-level authorization (every query is filtered by the logged-in user) | Done |
| Wallets, beneficiaries, split rules: create, read, update, delete | Done (rules: create, read, delete) |
| Simulated salary into a collection account | Done (ledger-based simulation, see Limitations) |
| Split engine: fixed and percentage rules, exact totals | Done |
| Double-entry ledger, balances, transaction history | Done |
| Never double-runs a pay cycle | Done (database UNIQUE rule) |
| Paystack sandbox: recipient creation and transfer request | Integrated, see Limitations |
| Paystack webhook with signature check and duplicate protection | Done |
| Safe-to-retry transfers (idempotency key + unique reference) | Done |
| KYC gate: payouts blocked until verified | Done (provider lookup not connected, see Limitations) |
| Audit log of sensitive actions | Done |

## Limitations (honest list)

- **Paystack payouts are blocked on my sandbox account.** Paystack returns "You cannot initiate third party payouts as a starter business" for starter accounts. The integration is real: the recipient is created at Paystack, the transfer request is sent, and the refusal is stored as status `provider_blocked` with no ledger money moved. I could not complete a successful payout in the sandbox.
- **Collection account is simulated in the ledger,** not a Paystack dedicated virtual account. `POST /income/simulate` credits the `collection` ledger account; the split is funded from it. No external bank account is ever debited.
- **KYC provider lookup is not connected.** I could not create a Dojah sandbox account (its sign-up form rejected a personal email). The API stores only the ID type and the **last 4 digits** (never the full NIN/BVN), sets the status to `pending_provider`, and blocks payouts until the status is `verified`. For local demos only, `POST /kyc/sandbox-approve` flips the status when the environment variable `KYC_SANDBOX_MODE=true`. It is **off on the live server** (returns 404). No liveness check is implemented.
- **Not built:** notifications and transactional emails, the automatic pay-cycle scheduler (the manual trigger `POST /splits/run` uses the same guarded path an automatic job would), receipts/statements beyond the transaction history, rate limiting on auth endpoints, and a Postman collection (curl examples below).
- Password reset has no email provider: the token is only returned in the response when `DEV_RETURN_RESET_TOKEN=true` (local testing). It is off on the live server.

## Approach

**Money.** All amounts are whole integers in kobo (never floats). Percentages are stored in basis points (1000 = 10%, 10000 = 100%). A percentage share is `income * value // 10000`, so it rounds down to whole kobo; any leftover stays in the collection account, so the parts always add up to the income exactly. If the rules add up to more than the income, the run is rejected with a 422 and nothing moves.

**Ledger.** Every movement writes two lines that cancel out (minus from one account, plus to another). A balance is the sum of an account's lines, never an editable number. Lines are never edited or deleted; a reversal is a new pair of lines. Account names: `collection`, `wallet:<id>`, `beneficiary:<id>`, `external:salary`, `external:paystack`.

**No double runs.** `split_runs` has `UNIQUE(user_id, cycle_key)`. A second run for the same cycle returns `already_ran: true` and moves nothing, even if two requests arrive at the same moment.

**Safe transfers.** The client sends an `idempotency_key`. The server builds a reference (`ps-<user>-<key>`) **before** calling Paystack and stores it in a UNIQUE column. Repeating the same key returns the saved transfer without calling Paystack again. Payouts also require KYC `verified` and enough money allocated to that beneficiary.

**Webhooks.** `POST /webhooks/paystack` checks the HMAC-SHA512 signature of the raw body with the Paystack secret key, stores each event in a UNIQUE `event_key` table so a repeated event is ignored, and, for failed or reversed transfers, returns the money with new ledger lines.

**Security.** Passwords hashed with argon2. JWT access tokens expire after 30 minutes. Password-reset tokens are random, stored only as a SHA-256 hash, expire after 15 minutes and work once; the request endpoint gives the same reply whether or not the email exists. Inputs are validated with Pydantic. Secrets live in environment variables. Only the last 4 digits of an ID number are stored. Sensitive actions (login success/failure, KYC, password reset, transfers) are written to an audit log that users can read for their own account.

## Run it locally

Requires Python 3.10+ and a PostgreSQL database (I used a free Neon database).

```bash
git clone https://github.com/emmanuellauloko240/paysplit-api.git
cd paysplit-api
python -m venv venv
# Windows PowerShell: .\venv\Scripts\Activate.ps1      macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
```

Create a `.env` file (never commit it):

```
DATABASE_URL="postgresql://USER:PASSWORD@HOST/DBNAME?sslmode=require"
JWT_SECRET="a-long-random-string"
PAYSTACK_SECRET_KEY="sk_test_..."
# Local demo switches (leave unset in production):
KYC_SANDBOX_MODE="true"
DEV_RETURN_RESET_TOKEN="true"
```

Create the tables and start the server:

```bash
python create_tables.py
python -m uvicorn main:app --reload
```

Open http://127.0.0.1:8000/docs.

## Main endpoints

| Method and path | Purpose |
|---|---|
| `POST /auth/signup`, `POST /auth/login` | Account and token |
| `POST /auth/password-reset/request`, `POST /auth/password-reset/confirm` | Password reset |
| `GET/POST /wallets`, `PUT/DELETE /wallets/{id}` | Wallets |
| `GET/POST /beneficiaries`, `PUT/DELETE /beneficiaries/{id}` | People to pay |
| `GET/POST /split-rules`, `DELETE /split-rules/{id}` | Fixed or percent rules |
| `POST /income/simulate` | Simulated salary into the collection account |
| `POST /splits/run` | Run the split for a cycle (manual trigger) |
| `GET /balances`, `GET /transactions` | Balances and ledger history |
| `POST /kyc/submit`, `GET /kyc/status` | Identity verification status |
| `POST /transfers` | Pay a beneficiary through Paystack (safe to retry) |
| `POST /webhooks/paystack` | Paystack callbacks (signature-checked) |
| `GET /audit-logs` | Your own audit entries |

## curl examples

Use your own base URL (`https://paysplit-api-gyt6.onrender.com` or `http://127.0.0.1:8000`). On Windows PowerShell use `curl.exe` and run the commands from Git Bash or CMD if the quoting gives trouble; the `/docs` page also works for every call.

```bash
BASE=https://paysplit-api-gyt6.onrender.com

# 1. Sign up and log in
curl -X POST $BASE/auth/signup -H "Content-Type: application/json" \
  -d '{"email":"demo@example.com","password":"MyPass1234"}'
curl -X POST $BASE/auth/login -H "Content-Type: application/json" \
  -d '{"email":"demo@example.com","password":"MyPass1234"}'
# copy the access_token from the reply:
TOKEN=paste-token-here

# 2. Create a wallet and a beneficiary
curl -X POST $BASE/wallets -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"Savings"}'
curl -X POST $BASE/beneficiaries -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"Mother","bank_code":"057","account_number":"1000000001"}'

# 3. Rules: 10% to wallet 1, 100,000 naira (10,000,000 kobo) to beneficiary 1
curl -X POST $BASE/split-rules -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"kind":"percent","value":1000,"target_type":"wallet","target_id":1}'
curl -X POST $BASE/split-rules -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"kind":"fixed","value":10000000,"target_type":"beneficiary","target_id":1}'

# 4. Simulate a 600,000 naira salary, run the split, check balances
curl -X POST $BASE/income/simulate -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"amount_kobo":60000000}'
curl -X POST $BASE/splits/run -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{}'
curl $BASE/balances -H "Authorization: Bearer $TOKEN"

# 5. Run the same cycle again: returns "already_ran": true, balances unchanged
curl -X POST $BASE/splits/run -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{}'

# 6. Payout without verification is refused (403)
curl -X POST $BASE/transfers -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"beneficiary_id":1,"amount_kobo":1000000,"idempotency_key":"demo-key-0001"}'
```

Expected from step 3 onward with the example numbers: wallet 1 holds 6,000,000 kobo, the beneficiary 10,000,000 kobo, and the collection account 44,000,000 kobo (total 60,000,000).

## Project layout

| File | Purpose |
|---|---|
| `main.py` | All API endpoints and input validation |
| `models.py` | Database tables (SQLAlchemy) |
| `engine.py` | Ledger posting, balances, split calculation, guarded split run |
| `paystack.py` | Paystack sandbox calls (recipient, transfer) |
| `database.py` | Database connection |
| `create_tables.py` | Creates the tables |