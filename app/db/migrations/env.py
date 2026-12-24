from alembic import context

from app.db.models import Base
from app.db.session import get_engine

target_metadata = Base.metadata


def run() -> None:
    # Tests pass their own connection; the command line uses DATABASE_URL.
    connection = context.config.attributes.get("connection")
    if connection is not None:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
        return
    with get_engine().connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


run()
