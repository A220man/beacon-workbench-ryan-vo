import pytest
from functools import lru_cache

from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, get_settings
from app.core.database import Base, get_session
from app.main import create_app
from app.api.deps import get_current_user, get_session as get_db_session

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

test_engine = create_async_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)

TestAsyncSessionMaker = async_sessionmaker(
    test_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def override_get_session():
    async with TestAsyncSessionMaker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


@pytest.fixture(scope="session", autouse=True)
async def init_test_db():
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await test_engine.dispose()


@pytest.fixture
async def client():
    # Clear the lru_cache on get_settings and override to disable OIDC for tests
    get_settings.cache_clear()
    
    def test_settings():
        s = Settings()
        s.oidc_enabled = False
        return s

    # Override the cached function
    import app.core.config as config_module
    original_get_settings = config_module.get_settings
    config_module.get_settings = lru_cache()(test_settings)

    app = create_app()
    
    # Override get_current_user to return dev user when OIDC is disabled
    # This is needed because the module-level import in deps.py doesn't
    # pick up the settings override automatically
    app.dependency_overrides[get_current_user] = lambda: {"sub": "dev-user", "roles": ["admin", "operator", "viewer"]}
    
    app.dependency_overrides[get_db_session] = override_get_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
    # Cleanup: clear overrides and restore original settings
    app.dependency_overrides.clear()
    config_module.get_settings = original_get_settings
    get_settings.cache_clear()
