"""Collection Agent 的 MySQL 存储客户端。

``DATABASE_URL=mysql+pymysql://user:pass@host:3306/dbname`` 为必填配置。
表结构由运维通过 ``deploy/mysql/agent_current_schema.sql`` 预先创建。
"""

import logging
import os

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker


LOGGER = logging.getLogger(__name__)

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
if not DATABASE_URL.startswith("mysql+pymysql://"):
    raise RuntimeError("Collection Agent requires DATABASE_URL=mysql+pymysql://...")


engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_recycle=1800)
Session = sessionmaker(engine, expire_on_commit=False)
DB_LOCATION = make_url(DATABASE_URL)
LOGGER.info("Using MySQL database: %s/%s", DB_LOCATION.host or "unknown", DB_LOCATION.database or "")


def _is_disconnect_error(exc: OperationalError) -> bool:
    original = getattr(exc, "orig", None)
    code = None
    if getattr(original, "args", None):
        code = original.args[0]
    return code in {2006, 2013, 2014, 2055}


class DBClient:
    """统一的存储客户端。接口与历史 MysqlClient 完全一致。"""

    @classmethod
    def execute(cls, sql, *params):
        try:
            with Session() as session:
                session.execute(sql, *params)
                session.commit()
        except OperationalError as exc:
            if not _is_disconnect_error(exc):
                raise
            LOGGER.warning(
                "Database connection dropped during execute; disposing pool and retrying once: %s",
                exc,
            )
            engine.dispose()
            with Session() as session:
                session.execute(sql, *params)
                session.commit()

    @classmethod
    def get_many(cls, sql, *params):
        with Session() as session:
            result = session.execute(sql, *params)
            columns = result.keys()
            values = result.fetchall()
            return [dict(zip(columns, value)) for value in values]

    @classmethod
    def get_one(cls, sql, *params):
        with Session() as session:
            result = session.execute(sql, *params)
            value = result.fetchone()
            if value:
                columns = result.keys()
                return dict(zip(columns, value))
            return value


MysqlClient = DBClient


def connection_and_select():
    """最简单的连通性自检。"""
    result_one = DBClient.get_one("SELECT 1 AS alive")
    assert result_one is not None, "数据库连接失败"
    assert result_one.get("alive") == 1, "SELECT 1 返回值异常"
    print("✓ 数据库连接正常")


if __name__ == "__main__":
    connection_and_select()
    print("\n存储后端: MySQL")
