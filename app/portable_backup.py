"""Encrypted application-data archives. Not yet exposed as a restore UI.

The caller must provide a durable pre-restore backup and coordinate writers
before calling restore. Database credentials and SECRET_KEY are never exported.
"""
import datetime as dt
import gzip
import hashlib
import json
import os
import zlib

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import Date, DateTime, Integer, func, select, text

from .models import Base

MAGIC = b"GST8020-BACKUP-1\n"
MAX_ARCHIVE_BYTES = 32_000_000
MAX_DATA_BYTES = 256_000_000


def application_tables():
    return [table for table in Base.metadata.sorted_tables if not table.info.get("backup_internal")]


def _key(secret):
    return hashlib.sha256(b"gst8020-portable-backup-v1\0" + secret.encode("utf-8")).digest()


def _columns(table):
    return [column.name for column in table.columns]


def _encode(value):
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return value


def create_archive(connection, secret):
    """Read all application tables using the caller's consistent transaction."""
    payload = {"format": 1, "created_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
               "tables": {}}
    for table in application_tables():
        columns = _columns(table)
        rows = [[_encode(value) for value in row] for row in connection.execute(select(table))]
        payload["tables"][table.name] = {"columns": columns, "rows": rows}
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > MAX_DATA_BYTES:
        raise ValueError("Backup is too large for this archive format.")
    nonce = os.urandom(12)
    result = MAGIC + nonce + AESGCM(_key(secret)).encrypt(nonce, gzip.compress(raw), MAGIC)
    if len(result) > MAX_ARCHIVE_BYTES:
        raise ValueError("Backup is too large for the current upload limit.")
    return result


def read_archive(content, secret):
    """Authenticate, bound expansion, and verify exact table and column shape."""
    if len(content) > MAX_ARCHIVE_BYTES or not content.startswith(MAGIC):
        raise ValueError("Invalid or oversized backup file.")
    try:
        nonce = content[len(MAGIC):len(MAGIC) + 12]
        compressed = AESGCM(_key(secret)).decrypt(nonce, content[len(MAGIC) + 12:], MAGIC)
        inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = inflater.decompress(compressed, MAX_DATA_BYTES + 1)
        if len(raw) > MAX_DATA_BYTES or not inflater.eof or inflater.unused_data:
            raise ValueError("Invalid or oversized backup contents.")
        payload = json.loads(raw)
    except (InvalidTag, ValueError, zlib.error, UnicodeDecodeError) as exc:
        raise ValueError("Backup is damaged or uses a different application secret.") from exc
    if not isinstance(payload, dict) or payload.get("format") != 1:
        raise ValueError("Unsupported backup format.")
    tables = payload.get("tables")
    if not isinstance(tables, dict) or set(tables) != {table.name for table in application_tables()}:
        raise ValueError("Backup does not match this application version.")
    for table in application_tables():
        entry = tables[table.name]
        if not isinstance(entry, dict) or entry.get("columns") != _columns(table):
            raise ValueError("Backup does not match this application version.")
        if not isinstance(entry.get("rows"), list) or any(
                not isinstance(row, list) or len(row) != len(table.columns) for row in entry["rows"]):
            raise ValueError("Backup has invalid table data.")
    return payload


def _decode(column, value):
    if value is None:
        return None
    if isinstance(column.type, DateTime):
        return dt.datetime.fromisoformat(value)
    if isinstance(column.type, Date):
        return dt.date.fromisoformat(value)
    return value


def restore_tables(connection, payload, before_replace=None):
    """Replace application rows inside the caller's transaction; caller commits."""
    tables = application_tables()
    if connection.dialect.name == "postgresql":
        names = ", ".join(connection.dialect.identifier_preparer.quote(t.name) for t in tables)
        connection.execute(text(f"LOCK TABLE {names} IN ACCESS EXCLUSIVE MODE"))
    if before_replace:
        before_replace(connection)
    for table in reversed(tables):
        connection.execute(table.delete())
    for table in tables:
        rows = payload["tables"][table.name]["rows"]
        for offset in range(0, len(rows), 500):
            batch = [dict(zip(_columns(table), (_decode(c, v) for c, v in zip(table.columns, row))))
                     for row in rows[offset:offset + 500]]
            connection.execute(table.insert(), batch)
        if connection.dialect.name == "postgresql":
            keys = list(table.primary_key.columns)
            if len(keys) == 1 and isinstance(keys[0].type, Integer):
                col = keys[0]
                sequence = connection.scalar(text("SELECT pg_get_serial_sequence(:t, :c)"),
                                             {"t": table.name, "c": col.name})
                if sequence:
                    max_id = connection.scalar(select(func.max(col)))
                    connection.execute(text("SELECT setval(CAST(:seq AS regclass), :v, :called)"),
                                       {"seq": sequence, "v": max_id or 1, "called": max_id is not None})
