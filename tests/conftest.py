from __future__ import annotations

import pytest

import db


@pytest.fixture(autouse=True)
def close_db_after_test():
    yield
    db.close()
