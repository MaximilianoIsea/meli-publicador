import logging
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from meli.db.models import Base


def make_engine(database_url: str) -> Engine:
    if database_url.startswith("sqlite:///") and ":memory:" not in database_url:
        Path(database_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    return create_engine(database_url)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


log = logging.getLogger(__name__)


def init_db(engine: Engine) -> None:
    Base.metadata.create_all(engine)
    _add_missing_columns(engine)


def _add_missing_columns(engine: Engine) -> None:
    """Migración liviana: agrega columnas nuevas y opcionales (nullable) a tablas ya existentes.

    create_all crea tablas nuevas pero no modifica las existentes. Las columnas nuevas de los
    modelos tienen que ser nullable para poder agregarse así sin perder datos.
    """
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            present = {c["name"] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in present:
                    continue
                if not column.nullable:
                    raise RuntimeError(f"La columna nueva {table.name}.{column.name} tiene que ser nullable")
                col_type = column.type.compile(dialect=engine.dialect)
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {col_type}'))
                log.info("db_column_added", extra={"table": table.name, "column": column.name})


def as_utc(value: datetime) -> datetime:
    """SQLite devuelve datetimes sin zona horaria; los guardamos siempre en UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value
