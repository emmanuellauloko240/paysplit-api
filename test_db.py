import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()  # reads your .env file
url = os.getenv("DATABASE_URL")

if not url:
    raise SystemExit("DATABASE_URL not found. Check your .env file.")

# Tell SQLAlchemy to use the psycopg driver
url = url.replace("postgresql://", "postgresql+psycopg://", 1)

engine = create_engine(url)
with engine.connect() as conn:
    version = conn.execute(text("select version()")).scalar()
    print("Connected!", version)