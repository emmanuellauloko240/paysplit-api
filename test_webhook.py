import hashlib
import hmac
import json
import os
import uuid

import httpx
from dotenv import load_dotenv

load_dotenv()
secret = os.getenv("PAYSTACK_SECRET_KEY")
url = "http://127.0.0.1:8000/webhooks/paystack"

body = json.dumps(
    {"event": "transfer.success", "data": {"reference": "fake-" + uuid.uuid4().hex}}
).encode()
signature = hmac.new(secret.encode(), body, hashlib.sha512).hexdigest()


def send(label, sig):
    r = httpx.post(
        url, content=body,
        headers={"x-paystack-signature": sig, "content-type": "application/json"},
        timeout=30,
    )
    print(label, r.status_code, r.json())

send("1. wrong signature :", "not-the-real-signature")
send("2. right signature :", signature)
send("3. same event again:", signature)