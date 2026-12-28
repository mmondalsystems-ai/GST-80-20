"""Test archive confidentiality, integrity and transactional restoration."""
import tempfile
from pathlib import Path
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from app.models import Base, User, Run
from app.portable_backup import create_archive, read_archive, restore_tables


def main():
    with tempfile.TemporaryDirectory() as directory:
        engine = create_engine(f"sqlite:///{(Path(directory) / 'test.sqlite').as_posix()}")
        @event.listens_for(engine, "connect")
        def fk(dbapi, record):
            dbapi.execute("PRAGMA foreign_keys=ON")
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            user = User(email="backup@example.test", name="Example", password_hash="test-hash", role="admin")
            db.add(user); db.flush()
            db.add(Run(label="Frozen test", period_month="Jul-26", financial_year="2026-2027",
                       status="frozen", created_by_id=user.id))
            db.commit()
        with engine.connect() as connection:
            archive = create_archive(connection, "test-key")
        assert b"backup@example.test" not in archive
        payload = read_archive(archive, "test-key")
        for altered, key in ((archive, "wrong-key"), (archive[:-1] + bytes([archive[-1] ^ 1]), "test-key")):
            try:
                read_archive(altered, key)
                raise AssertionError("Invalid archive accepted")
            except ValueError:
                pass
        with engine.begin() as connection:
            connection.execute(Run.__table__.update().values(label="Modified"))
        with engine.begin() as connection:
            restore_tables(connection, payload)
        with engine.connect() as connection:
            assert connection.scalar(select(Run.label)) == "Frozen test"
            assert connection.scalar(select(Run.status)) == "frozen"
            assert connection.scalar(select(User.email)) == "backup@example.test"
        broken = read_archive(archive, "test-key")
        entry = broken["tables"]["runs"]
        entry["rows"][0][entry["columns"].index("created_by_id")] = 99999
        try:
            with engine.begin() as connection:
                restore_tables(connection, broken)
            raise AssertionError("Broken relationship accepted")
        except Exception as exc:
            assert not isinstance(exc, AssertionError)
        with engine.connect() as connection:
            assert connection.scalar(select(Run.label)) == "Frozen test"
        engine.dispose()
    print("PASS: encrypted archive, integrity and atomic restore rollback")


if __name__ == "__main__":
    main()
