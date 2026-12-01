import os

os.environ.setdefault("COMPOSE_PROJECT_NAME", "signoff-test")
os.environ.setdefault("JWT_SECRET", "test-signing-secret-with-32-bytes-minimum")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("DEMO_PASSWORD", "test-password")
os.environ.setdefault("DB_DRIVER", "mysql+pymysql")
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_PASSWORD", "test")
os.environ.setdefault("DB_NAME", "test")
os.environ.setdefault("SEED_DEMO", "false")

import pytest
from sqlalchemy import create_engine

from src.models import metadata


@pytest.fixture()
def db_engine(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path}/signoff.db",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    metadata.create_all(engine)
    yield engine
    engine.dispose()
