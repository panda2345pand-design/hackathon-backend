"""起動時のマイグレーションを環境変数 RUN_MIGRATIONS_ON_STARTUP で止められる(最終 BE レビュー 5-2。0003 の巻き戻しの途中で当て直さないため)。"""
from fastapi.testclient import TestClient

import app.main as main
from app.config import Settings, settings


def _started(monkeypatch, run: bool) -> list:
    calls = []
    monkeypatch.setattr(settings, "run_migrations_on_startup", run)
    monkeypatch.setattr(main, "run_migrations", lambda engine: calls.append(engine))
    with TestClient(main.app) as c:
        assert c.get("/health").status_code == 200
    return calls


def test_migrations_run_on_startup_by_default(monkeypatch):
    monkeypatch.delenv("RUN_MIGRATIONS_ON_STARTUP", raising=False)
    assert Settings().run_migrations_on_startup is True
    assert len(_started(monkeypatch, True)) == 1


def test_migrations_can_be_skipped_on_startup(monkeypatch):
    monkeypatch.setenv("RUN_MIGRATIONS_ON_STARTUP", "false")
    assert Settings().run_migrations_on_startup is False
    assert _started(monkeypatch, False) == []
