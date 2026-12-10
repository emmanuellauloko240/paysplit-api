# Tool-choice writeup

| Area | Choice | Why |
|---|---|---|
| Language | Python 3.14 | The language I know best, which let me spend time on money logic rather than syntax. |
| Framework | FastAPI | Generates the OpenAPI spec and the interactive `/docs` page automatically, which covers the documentation deliverable. Input validation comes from Pydantic models. |
| Database | PostgreSQL on Neon (free tier) | Money needs transactions and UNIQUE constraints; those constraints are what stop double runs, duplicate transfers and repeated webhook events. Neon is free and needs no card. |
| ORM | SQLAlchemy 2.0 with the psycopg 3 driver | Standard Python option; keeps queries parameterised (protection against SQL injection). |
| Password hashing | argon2-cffi | Argon2 is a current recommended password hash and is easy to use correctly. |
| Sessions | JWT (PyJWT), 30-minute expiry | Stateless tokens suit separate web and mobile clients. Short expiry limits damage if one leaks. |
| Payments | Paystack sandbox (test mode) via httpx | Suggested in the brief and available in Nigeria. Used for creating transfer recipients, initiating transfers and receiving signed webhooks. Limitation: my starter-business test account is not allowed to send payouts, so transfers come back as `provider_blocked`; this is stored and documented. |
| KYC | Not connected (planned: Dojah sandbox, NIN/BVN) | Dojah's sign-up form would not accept a personal email address. The KYC gate itself (payouts blocked until `verified`, only last 4 digits of the ID stored) is built, and the provider call is the missing piece. |
| Hosting | Render (free web service) | Runs a long-lived Python process, unlike serverless hosts such as Vercel, and deploys automatically from GitHub. |
| HTTP client | httpx | Simple synchronous client with timeouts for calling Paystack. |
| Config and secrets | python-dotenv locally, environment variables on Render | Keeps keys out of the repository (`.env` is git-ignored). |
| Source control | Git and GitHub | Small commits through the build; Render deploys from `main`. |
| Testing and docs | pytest, FastAPI `/docs`, a signed fake webhook script | Three pytest tests check the money logic (split totals, repeat runs, transfer idempotency). Every endpoint can be tried from the `/docs` page. No paid tools needed. |

## Design choices worth knowing

- Money is stored as integer kobo, with percentages in basis points, so there are no floating-point errors.
- Balances are the sum of append-only double-entry ledger lines; nothing is edited or deleted.
- Duplicate protection is done by the database (UNIQUE constraints), not just by application code, so it holds even when two requests arrive at the same time.

## What I would do with more time

Connect a KYC provider with liveness, add transactional emails and notifications, add an automatic scheduler for pay cycles, a real Paystack dedicated virtual account for the collection account (needs a registered business account), rate limiting on auth endpoints, database migrations (Alembic) and more automated tests.