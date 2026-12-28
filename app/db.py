"""Database engine and session handling."""
from sqlalchemy import create_engine, inspect, text, event
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from .config import DATABASE_URL, IS_VERCEL

connect_args = {}
engine_options = {"pool_pre_ping": True, "future": True}
if DATABASE_URL.startswith("sqlite"):
    connect_args = {"check_same_thread": False}
else:
    # Render can recycle idle Postgres connections during deploys or maintenance.
    # Recycle them proactively and fail promptly instead of hanging a request.
    engine_options.update(pool_recycle=300, pool_timeout=30)
    if IS_VERCEL:
        engine_options.update(pool_size=1, max_overflow=0)
        connect_args = {"sslmode": "require", "connect_timeout": 15}

engine = create_engine(DATABASE_URL, connect_args=connect_args, **engine_options)


if DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _sqlite_integrity_pragmas(dbapi_connection, _connection_record):
        """Make SQLite enforce the relationships declared by the ORM.

        SQLite leaves foreign-key enforcement off per connection unless it is
        explicitly enabled. A bounded busy timeout also turns brief overlapping
        browser requests into a short wait instead of an immediate locked error.
        """
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
        finally:
            cursor.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


class Base(DeclarativeBase):
    pass


def migrate_schema():
    """Small additive migration for installations created before company/Drive support."""
    with engine.begin() as connection:
        # Reuse this transaction's connection: serverless pools can be sized to one.
        inspector = inspect(connection)
        tables = set(inspector.get_table_names())
        if "runs" in tables:
            columns = {item["name"] for item in inspector.get_columns("runs")}
            if "company_name" not in columns:
                connection.execute(text(
                    "ALTER TABLE runs ADD COLUMN company_name VARCHAR(200) NOT NULL DEFAULT ''"))
            if "assessment_year" not in columns:
                connection.execute(text(
                    "ALTER TABLE runs ADD COLUMN assessment_year VARCHAR(12) NOT NULL DEFAULT ''"))
            if "project_name" not in columns:
                connection.execute(text(
                    "ALTER TABLE runs ADD COLUMN project_name VARCHAR(160) NOT NULL DEFAULT 'All projects'"))
            connection.execute(text("DROP INDEX IF EXISTS uq_active_run_month"))
            connection.execute(text("DROP INDEX IF EXISTS uq_active_run_company_month"))
            connection.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_active_run_scope_month "
                "ON runs (assessment_year, company_name, project_name, period_month, financial_year) "
                "WHERE status <> 'superseded'"))
        if "creditors" in tables:
            columns = {item["name"]: item for item in inspector.get_columns("creditors")}
            if "company_name" not in columns:
                connection.execute(text(
                    "ALTER TABLE creditors ADD COLUMN company_name VARCHAR(200) NOT NULL DEFAULT ''"))
            name_key_length = getattr(columns.get("name_key", {}).get("type"), "length", None)
            if (engine.dialect.name == "postgresql" and name_key_length
                    and name_key_length < 500):
                connection.execute(text(
                    "ALTER TABLE creditors ALTER COLUMN name_key TYPE VARCHAR(500)"))
        if "users" in tables:
            columns = {item["name"] for item in inspector.get_columns("users")}
            if "drive_search_enabled" not in columns:
                # Preserve access for existing installations; newly created
                # users are explicitly entitled by an administrator.
                connection.execute(text(
                    "ALTER TABLE users ADD COLUMN drive_search_enabled BOOLEAN "
                    "NOT NULL DEFAULT TRUE"))
        if "invoice_links" in tables:
            columns = {item["name"] for item in inspector.get_columns("invoice_links")}
            if "is_manual" not in columns:
                connection.execute(text(
                    "ALTER TABLE invoice_links ADD COLUMN is_manual BOOLEAN NOT NULL DEFAULT FALSE"))
        if "ai_settings" in tables:
            columns = {item["name"] for item in inspector.get_columns("ai_settings")}
            if "provider" not in columns:
                connection.execute(text(
                    "ALTER TABLE ai_settings ADD COLUMN provider VARCHAR(20) "
                    "NOT NULL DEFAULT 'openrouter'"))
            if "openrouter_model" not in columns:
                connection.execute(text(
                    "ALTER TABLE ai_settings ADD COLUMN openrouter_model VARCHAR(100) "
                    "NOT NULL DEFAULT 'anthropic/claude-sonnet-5.5'"))
            if "anthropic_model" not in columns:
                connection.execute(text(
                    "ALTER TABLE ai_settings ADD COLUMN anthropic_model VARCHAR(100) "
                    "NOT NULL DEFAULT 'claude-sonnet-5'"))
        if "ai_usage" in tables:
            columns = {item["name"] for item in inspector.get_columns("ai_usage")}
            if "provider" not in columns:
                connection.execute(text(
                    "ALTER TABLE ai_usage ADD COLUMN provider VARCHAR(20) "
                    "NOT NULL DEFAULT 'openrouter'"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
