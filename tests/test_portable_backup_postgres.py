"""Run a rollback-only restore test in a temporary PostgreSQL schema."""
import uuid
from sqlalchemy import create_engine, select, text
from app.models import Base, User, Run
from app.portable_backup import create_archive, read_archive, restore_tables
import os


def main():
    engine = create_engine(os.environ["TEST_DATABASE_URL"], connect_args={"connect_timeout": 15})
    schema = "backup_test_" + uuid.uuid4().hex
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            Base.metadata.create_all(connection)
            user_id = connection.execute(User.__table__.insert().values(
                email="test@example.invalid", name="Test", password_hash="hash", role="admin")
                .returning(User.id)).scalar_one()
            connection.execute(Run.__table__.insert().values(label="Original", period_month="Jul-26",
                financial_year="2026-2027", status="frozen", created_by_id=user_id))
            archive = create_archive(connection, "test-secret")
            connection.execute(Run.__table__.update().values(label="Changed"))
            restore_tables(connection, read_archive(archive, "test-secret"))
            assert connection.scalar(select(Run.label)) == "Original"
            assert connection.scalar(select(Run.status)) == "frozen"
            new_id = connection.execute(User.__table__.insert().values(email="next@example.invalid",
                name="Next", password_hash="hash", role="viewer").returning(User.id)).scalar_one()
            assert new_id > user_id
        finally:
            transaction.rollback()
    engine.dispose()
    print("PASS: PostgreSQL archive restore and sequence handling (rolled back)")


if __name__ == "__main__":
    main()
