"""Column defaults shared by every declarative model.

SQLAlchemy resolves ``default=`` callables at flush time, so these must stay
plain module-level functions rather than lambdas defined per module.
"""

from datetime import UTC, datetime
from uuid import uuid4


def utc_now() -> datetime:
    """Timezone-aware now, so stored timestamps never depend on the host zone."""
    return datetime.now(UTC)


def new_uuid() -> str:
    """String form of a random UUID for primary keys declared as VARCHAR."""
    return str(uuid4())
