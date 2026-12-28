"""One-time schema and administrator setup for an explicitly selected cloud database."""
from app.config import IS_VERCEL, USING_SQLITE
from app.main import initialize_database

if __name__ == "__main__":
    if not IS_VERCEL or USING_SQLITE:
        raise SystemExit("Set VERCEL=1 and the isolated PostgreSQL DATABASE_URL before initializing.")
    initialize_database()
