"""
DB facade used by the whole app. SQL is written ONCE, with ``:name`` placeholders and explicit
``CAST(:x AS type)`` for dates/numerics/json, so it runs unchanged on:

  * Aurora PostgreSQL through the RDS Data API (AWS; no VPC, no connection pool), and
  * plain PostgreSQL through psycopg2 (local dev, CI, tests).

Rows come back as dicts with plain JSON-ish types (str/int/float/bool/None/list/dict) on both
drivers, so repository code never branches on the driver.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import decimal
import json
import re
import threading
from typing import Any, Iterator

from backend.config import get_settings

_PARAM = re.compile(r"(?<!:):([A-Za-z_][A-Za-z0-9_]*)")


def _plain(v: Any) -> Any:
    """Normalise a Python value into something both drivers accept."""
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return v


def _split_statements(script: str) -> list[str]:
    """Split a DDL script on ';' (the schema deliberately uses no $$ bodies or ';' in strings)."""
    lines = [ln for ln in script.splitlines() if not ln.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


class _PsycopgDriver:
    def __init__(self, url: str):
        self.url = url
        self._local = threading.local()

    def _conn(self):
        import psycopg2

        c = getattr(self._local, "conn", None)
        if c is None or c.closed:
            c = psycopg2.connect(self.url)
            c.autocommit = True
            self._local.conn = c
        return c

    @staticmethod
    def _convert(sql: str) -> str:
        return _PARAM.sub(r"%(\1)s", sql.replace("%", "%%"))

    @staticmethod
    def _row(row: dict) -> dict:
        out = {}
        for k, v in row.items():
            if isinstance(v, decimal.Decimal):
                v = float(v)
            elif isinstance(v, (dt.datetime, dt.date)):
                v = v.isoformat()
            out[k] = v
        return out

    def query(self, sql: str, params: dict | None) -> list[dict]:
        from psycopg2.extras import RealDictCursor

        with self._conn().cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(self._convert(sql), {k: _plain(v) for k, v in (params or {}).items()})
            return [self._row(r) for r in cur.fetchall()] if cur.description else []

    def execute(self, sql: str, params: dict | None) -> int:
        with self._conn().cursor() as cur:
            cur.execute(self._convert(sql), {k: _plain(v) for k, v in (params or {}).items()})
            return max(cur.rowcount, 0)

    def executemany(self, sql: str, rows: list[dict]) -> int:
        from psycopg2.extras import execute_batch

        with self._conn().cursor() as cur:
            execute_batch(cur, self._convert(sql), [{k: _plain(v) for k, v in r.items()} for r in rows], page_size=1000)
        return len(rows)

    def script(self, sql: str) -> None:
        with self._conn().cursor() as cur:
            for stmt in _split_statements(sql):
                cur.execute(stmt.replace("%", "%%"))

    @contextlib.contextmanager
    def transaction(self) -> Iterator[None]:
        c = self._conn()
        c.autocommit = False
        try:
            yield
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.autocommit = True


class _DataApiDriver:
    """Aurora Serverless v2 / provisioned Aurora via the RDS Data API (HTTPS, IAM-authenticated)."""

    MAX_BATCH = 1000

    def __init__(self, cluster_arn: str, secret_arn: str, database: str, region: str | None = None):
        import boto3

        self.client = boto3.client("rds-data", region_name=region)
        self.base = {"resourceArn": cluster_arn, "secretArn": secret_arn, "database": database}
        self._local = threading.local()

    @staticmethod
    def _field(v: Any) -> dict:
        v = _plain(v)
        if v is None:
            return {"isNull": True}
        if isinstance(v, bool):
            return {"booleanValue": v}
        if isinstance(v, int):
            return {"longValue": v}
        if isinstance(v, float):
            return {"doubleValue": v}
        return {"stringValue": str(v)}

    def _params(self, params: dict | None) -> list[dict]:
        return [{"name": k, "value": self._field(v)} for k, v in (params or {}).items()]

    def _tx(self) -> dict:
        tid = getattr(self._local, "tx", None)
        return {"transactionId": tid} if tid else {}

    def _call(self, fn: str, **kw):
        # Aurora Serverless v2 can be auto-paused: the first call after a pause can fail while it resumes.
        import time

        for attempt in range(6):
            try:
                return getattr(self.client, fn)(**self.base, **kw)
            except self.client.exceptions.DatabaseResumingException:
                time.sleep(5 + attempt * 3)
            except self.client.exceptions.BadRequestException as e:
                if "resum" in str(e).lower() and attempt < 5:
                    time.sleep(5 + attempt * 3)
                    continue
                raise
        raise RuntimeError("database did not resume in time")

    _TS = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}")

    @classmethod
    def _norm(cls, row: dict) -> dict:
        """Make Data API rows look like psycopg2 rows: ISO-8601 timestamps with a 'T'."""
        for k, v in row.items():
            if isinstance(v, str) and cls._TS.match(v):
                row[k] = v.replace(" ", "T", 1)
        return row

    def query(self, sql: str, params: dict | None) -> list[dict]:
        r = self._call("execute_statement", sql=sql, parameters=self._params(params), formatRecordsAs="JSON", **self._tx())
        return [self._norm(x) for x in json.loads(r["formattedRecords"])] if r.get("formattedRecords") else []

    def execute(self, sql: str, params: dict | None) -> int:
        r = self._call("execute_statement", sql=sql, parameters=self._params(params), **self._tx())
        return int(r.get("numberOfRecordsUpdated", 0))

    def executemany(self, sql: str, rows: list[dict]) -> int:
        total = 0
        for i in range(0, len(rows), self.MAX_BATCH):
            chunk = rows[i : i + self.MAX_BATCH]
            self._call("batch_execute_statement", sql=sql, parameterSets=[self._params(r) for r in chunk], **self._tx())
            total += len(chunk)
        return total

    def script(self, sql: str) -> None:
        for stmt in _split_statements(sql):
            self._call("execute_statement", sql=stmt, **self._tx())

    @contextlib.contextmanager
    def transaction(self) -> Iterator[None]:
        tid = self._call("begin_transaction")["transactionId"]
        self._local.tx = tid
        try:
            yield
            self.client.commit_transaction(resourceArn=self.base["resourceArn"], secretArn=self.base["secretArn"], transactionId=tid)
        except Exception:
            self.client.rollback_transaction(resourceArn=self.base["resourceArn"], secretArn=self.base["secretArn"], transactionId=tid)
            raise
        finally:
            self._local.tx = None


class DB:
    """Lazy facade: the driver is chosen from settings on first use (so imports never need a database)."""

    def __init__(self) -> None:
        self._driver = None
        self._lock = threading.Lock()

    def configure(self, driver) -> None:
        """Inject a driver explicitly (tests)."""
        self._driver = driver

    @property
    def driver(self):
        if self._driver is None:
            with self._lock:
                if self._driver is None:
                    s = get_settings()
                    if s.db_cluster_arn:
                        self._driver = _DataApiDriver(s.db_cluster_arn, s.db_secret_arn, s.db_name)
                    elif s.database_url:
                        self._driver = _PsycopgDriver(s.database_url)
                    else:
                        raise RuntimeError("no database configured: set DB_CLUSTER_ARN+DB_SECRET_ARN (AWS) or DATABASE_URL (local)")
        return self._driver

    @property
    def configured(self) -> bool:
        s = get_settings()
        return bool(self._driver or s.db_cluster_arn or s.database_url)

    def fetch_all(self, sql: str, params: dict | None = None) -> list[dict]:
        return self.driver.query(sql, params)

    def fetch_one(self, sql: str, params: dict | None = None) -> dict | None:
        rows = self.driver.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql: str, params: dict | None = None) -> int:
        return self.driver.execute(sql, params)

    def executemany(self, sql: str, rows: list[dict]) -> int:
        return self.driver.executemany(sql, rows) if rows else 0

    def script(self, sql: str) -> None:
        self.driver.script(sql)

    def transaction(self):
        return self.driver.transaction()


db = DB()
