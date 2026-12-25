"""Import every model so SQLAlchemy can resolve all foreign keys."""
from app.models import catalog, commerce, identity  # noqa: F401
