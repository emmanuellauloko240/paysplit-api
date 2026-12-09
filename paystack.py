import os

import httpx
from dotenv import load_dotenv

load_dotenv()
BASE_URL = "https://api.paystack.co"


def _headers():
    key = os.getenv("PAYSTACK_SECRET_KEY")
    if not key:
        raise RuntimeError("PAYSTACK_SECRET_KEY not found. Check your .env file.")
    return {"Authorization": f"Bearer {key}"}


def create_recipient(name, account_number, bank_code):
    """Tell Paystack who we want to pay. Paystack replies with a recipient code."""
    response = httpx.post(
        f"{BASE_URL}/transferrecipient",
        headers=_headers(),
        json={
            "type": "nuban",
            "name": name,
            "account_number": account_number,
            "bank_code": bank_code,
            "currency": "NGN",
        },
        timeout=30,
    )
    return response.status_code, response.json()

def initiate_transfer(amount_kobo, recipient_code, reference, reason="PaySplit payout"):
    """Ask Paystack to send money. The reference makes retries safe:
    Paystack refuses a second transfer that uses the same reference."""
    response = httpx.post(
        f"{BASE_URL}/transfer",
        headers=_headers(),
        json={
            "source": "balance",
            "amount": amount_kobo,
            "recipient": recipient_code,
            "reference": reference,
            "reason": reason,
        },
        timeout=30,
    )
    return response.status_code, response.json()