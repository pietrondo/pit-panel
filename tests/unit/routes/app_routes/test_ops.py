"""Tests for app_routes/ops.py — restart, stop, delete, status, containers, env."""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from pit_panel.config import Settings, init_settings
from pit_panel.db.models import User
from pit_panel.web.app import create_app


@pytest.fixture
def client(monkeypatch, tmp_path):
    db_path = tmp_path / "test.db"
    s = Settings(
        secret_key="test-secret-key-32chars!!",
        database_url=f"sqlite+aiosqlite:///{db_path}",
        debug=True,
    )
    init_settings()
    monkeypatch.setattr("pit_panel.config._settings", s)
    monkeypatch.setattr("pit_panel.db.session._engine", None)
    monkeypatch.setattr("pit_panel.db.session._sessionmaker", None)
    app = create_app(s)
    return TestClient(app)


def _setup_session(client, monkeypatch, mock_sd=None):
    from pit_panel.db.session import get_db

    async def mock_get_user(*args, **kwargs):
        return User(id=1, username="admin", is_admin=True)

    for module in ("ops", "ops_files", "ops_terminal"):
        monkeypatch.setattr(f"pit_panel.web.routes.app_routes.{module}.get_user", mock_get_user)

    class MockSD:
        id = 1
        subdomain = "blog"
        base_domain = "example.com"
        is_main_domain = False
        app_type = "wordpress"
        last_deployed = None

    sd = mock_sd or MockSD()

    class MockResult:
        def scalar_one_or_none(self):
            return sd

    class MockSession:
        async def execute(self, *args, **kwargs):
            return MockResult()

        async def close(self):
            pass

        async def commit(self):
            pass

        def add(self, obj):
            pass

    async def override_get_db():
        yield MockSession()

    client.app.dependency_overrides[get_db] = override_get_db
    return sd


def test_restart_authenticated(client, monkeypatch):
    _setup_session(client, monkeypatch)
    mock_compose = AsyncMock()
    monkeypatch.setattr("pit_panel.core.docker_ops.DockerManager.run_compose_command", mock_compose)

    try:
        resp = client.post("/apps/1/restart", follow_redirects=False)
        assert resp.status_code == 200
        assert resp.headers.get("HX-Redirect") == "/apps/1"
        mock_compose.assert_called_once()
    finally:
        client.app.dependency_overrides.clear()


def test_stop_authenticated(client, monkeypatch):
    _setup_session(client, monkeypatch)
    mock_compose = AsyncMock()
    monkeypatch.setattr("pit_panel.core.docker_ops.DockerManager.run_compose_command", mock_compose)

    try:
        resp = client.post("/apps/1/stop", follow_redirects=False)
        assert resp.status_code == 302
        assert resp.headers["location"] == "/apps"
    finally:
        client.app.dependency_overrides.clear()


def test_delete_authenticated(client, monkeypatch):
    from pit_panel.config import Settings

    _setup_session(client, monkeypatch)
    monkeypatch.setattr(
        "pit_panel.web.routes.app_routes.ops.get_settings",
        lambda: Settings(secret_key="test", base_domain="example.com"),
    )
    mock_compose = AsyncMock()
    monkeypatch.setattr("pit_panel.core.docker_ops.DockerManager.run_compose_command", mock_compose)
    mock_remove = AsyncMock()
    monkeypatch.setattr("pit_panel.core.caddy.CaddyManager.remove_subdomain", mock_remove)

    try:
        resp = client.post("/apps/1/delete", follow_redirects=False)
        assert resp.status_code == 302
        assert resp.headers["location"] == "/apps"
    finally:
        client.app.dependency_overrides.clear()


def test_status_authenticated(client, monkeypatch):
    _setup_session(client, monkeypatch)
    mock_docker_mgr = AsyncMock()
    mock_docker_mgr.compose_ps.return_value = [
        {"Name": "blog-web", "State": "running", "Status": "Up 2 hours"},
        {"Name": "blog-db", "State": "exited", "Status": "Exited (0)"},
    ]
    monkeypatch.setattr(
        "pit_panel.web.routes.app_routes.ops_files.DockerManager", lambda *args: mock_docker_mgr
    )

    try:
        resp = client.get("/apps/1/status")
        assert resp.status_code == 200
        assert "Active" in resp.text
        assert "1/2" in resp.text
    finally:
        client.app.dependency_overrides.clear()


def test_update_authenticated(client, monkeypatch):
    _setup_session(client, monkeypatch)
    mock_compose = AsyncMock()
    mock_compose.return_value = {"success": True}
    monkeypatch.setattr("pit_panel.core.docker_ops.DockerManager.run_compose_command", mock_compose)

    try:
        resp = client.post("/apps/1/update", follow_redirects=False)
        assert resp.status_code == 200
        assert resp.headers.get("HX-Redirect") == "/apps/1"
        assert mock_compose.call_count == 2  # pull + up -d
    finally:
        client.app.dependency_overrides.clear()


def test_containers_requires_login(client):
    resp = client.get("/apps/1/containers", follow_redirects=False)
    assert resp.status_code in (200, 302)
    if resp.status_code == 200:
        assert resp.headers.get("HX-Redirect") == "/login"


def test_env_get_authenticated(client, monkeypatch, tmp_path):
    from pit_panel.config import Settings

    sd = _setup_session(client, monkeypatch)
    app_dir = tmp_path / "apps" / sd.subdomain
    app_dir.mkdir(parents=True)
    env_file = app_dir / ".env"
    env_file.write_text("KEY=value\nPORT=8081\n")

    settings = Settings(secret_key="test", apps_dir=str(tmp_path / "apps"))
    monkeypatch.setattr("pit_panel.web.routes.app_routes.ops_files.get_settings", lambda: settings)

    try:
        resp = client.get("/apps/1/env")
        assert resp.status_code == 200
        assert "KEY=value" in resp.text
    finally:
        client.app.dependency_overrides.clear()


def test_clone_authenticated(client, monkeypatch, tmp_path):
    from pit_panel.config import Settings

    sd = _setup_session(client, monkeypatch)
    app_dir = tmp_path / "apps" / sd.subdomain
    app_dir.mkdir(parents=True)
    (app_dir / "docker-compose.yml").write_text("services:\n  web:\n    image: nginx\n")
    (app_dir / ".env").write_text("PORT=8080\n")

    settings = Settings(secret_key="test", apps_dir=str(tmp_path / "apps"))
    monkeypatch.setattr("pit_panel.web.routes.app_routes.ops.get_settings", lambda: settings)

    try:
        resp = client.post("/apps/1/clone", follow_redirects=False)
        assert resp.status_code == 302
        assert "/apps/" in resp.headers["location"]
        assert (tmp_path / "apps" / "blog-clone1").exists()
    finally:
        client.app.dependency_overrides.clear()


def test_backup_restore_authenticated(client, monkeypatch, tmp_path):
    from pit_panel.config import Settings

    sd = _setup_session(client, monkeypatch)
    app_dir = tmp_path / "apps" / sd.subdomain
    app_dir.mkdir(parents=True)
    (app_dir / "docker-compose.yml").write_text("services:\n  web:\n    image: nginx\n")

    dd = str(tmp_path / "data")
    settings = Settings(secret_key="test", apps_dir=str(tmp_path / "apps"), data_dir=dd)
    monkeypatch.setattr("pit_panel.web.routes.app_routes.ops_files.get_settings", lambda: settings)
    monkeypatch.setattr("pit_panel.core.docker_ops.DockerManager.run_compose_command", AsyncMock())

    # Create a fake backup
    import tarfile

    back_dir = tmp_path / "data" / "backups" / "blog"
    back_dir.mkdir(parents=True)
    with tarfile.open(back_dir / "test_backup.tar.gz", "w:gz") as tf:
        tf.add(app_dir, arcname=sd.subdomain)

    try:
        url = "/apps/1/backup/restore"
        resp = client.post(url, data={"name": "test_backup"}, follow_redirects=False)
        assert resp.status_code == 200
        assert "Restored" in resp.text
    finally:
        client.app.dependency_overrides.clear()


def test_safe_extract_tar_rejects_path_traversal(tmp_path):
    import io
    import tarfile

    from pit_panel.web.routes.app_routes.ops_files import _safe_extract_tar

    archive_path = tmp_path / "unsafe.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        info = tarfile.TarInfo("../../outside.txt")
        payload = b"unsafe"
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))

    with tarfile.open(archive_path, "r:gz") as archive, pytest.raises(ValueError, match="Unsafe"):
        _safe_extract_tar(archive, tmp_path / "apps")


def test_backup_run_authenticated(client, monkeypatch, tmp_path):
    from pit_panel.config import Settings

    sd = _setup_session(client, monkeypatch)
    app_dir = tmp_path / "apps" / sd.subdomain
    app_dir.mkdir(parents=True)
    (app_dir / "test.txt").write_text("hello")

    dd = str(tmp_path / "data")
    settings = Settings(secret_key="test", apps_dir=str(tmp_path / "apps"), data_dir=dd)
    monkeypatch.setattr("pit_panel.web.routes.app_routes.ops_files.get_settings", lambda: settings)

    try:
        resp = client.post("/apps/1/backup/run", follow_redirects=False)
        assert resp.status_code == 200
        assert "Backup created" in resp.text
        backup_files = list((tmp_path / "data" / "backups" / "blog").iterdir())
        assert len(backup_files) == 1
        assert backup_files[0].suffix == ".gz"
    finally:
        client.app.dependency_overrides.clear()


def test_files_list_authenticated(client, monkeypatch, tmp_path):
    from pit_panel.config import Settings

    sd = _setup_session(client, monkeypatch)
    app_dir = tmp_path / "apps" / sd.subdomain
    app_dir.mkdir(parents=True)
    (app_dir / "test.txt").write_text("hello world")
    (app_dir / "subdir").mkdir()
    (app_dir / "subdir" / "nested.txt").write_text("nested")

    settings = Settings(secret_key="test", apps_dir=str(tmp_path / "apps"))
    monkeypatch.setattr("pit_panel.web.routes.app_routes.ops_files.get_settings", lambda: settings)

    try:
        resp = client.get("/apps/1/files", follow_redirects=False)
        assert resp.status_code == 200
        assert "test.txt" in resp.text
        assert "subdir" in resp.text
    finally:
        client.app.dependency_overrides.clear()


def test_files_view_authenticated(client, monkeypatch, tmp_path):
    from pit_panel.config import Settings

    sd = _setup_session(client, monkeypatch)
    app_dir = tmp_path / "apps" / sd.subdomain
    app_dir.mkdir(parents=True)
    (app_dir / "test.txt").write_text("hello world")

    settings = Settings(secret_key="test", apps_dir=str(tmp_path / "apps"))
    monkeypatch.setattr("pit_panel.web.routes.app_routes.ops_files.get_settings", lambda: settings)

    try:
        resp = client.get("/apps/1/files?path=test.txt", follow_redirects=False)
        assert resp.status_code == 200
        assert "hello world" in resp.text
    finally:
        client.app.dependency_overrides.clear()


def test_terminal_requires_login(client):
    resp = client.get("/apps/1/terminal", follow_redirects=False)
    assert resp.status_code in (302, 307)


def test_terminal_get_authenticated(client, monkeypatch, tmp_path):
    from pit_panel.config import Settings

    sd = _setup_session(client, monkeypatch)
    app_dir = tmp_path / "apps" / sd.subdomain
    app_dir.mkdir(parents=True)
    compose = app_dir / "docker-compose.yml"
    compose.write_text("services:\n  web:\n    image: nginx\n")

    settings = Settings(secret_key="test", apps_dir=str(tmp_path / "apps"))
    monkeypatch.setattr(
        "pit_panel.web.routes.app_routes.ops_terminal.get_settings", lambda: settings
    )

    try:
        resp = client.get("/apps/1/terminal", follow_redirects=False)
        assert resp.status_code == 200
        assert "xterm" in resp.text.lower()
        assert "web" in resp.text  # first non-db service
    finally:
        client.app.dependency_overrides.clear()


def test_env_post_authenticated(client, monkeypatch, tmp_path):
    from pit_panel.config import Settings

    sd = _setup_session(client, monkeypatch)
    app_dir = tmp_path / "apps" / sd.subdomain
    app_dir.mkdir(parents=True)

    settings = Settings(secret_key="test", apps_dir=str(tmp_path / "apps"))
    monkeypatch.setattr("pit_panel.web.routes.app_routes.ops_files.get_settings", lambda: settings)

    try:
        resp = client.post("/apps/1/env", data={"env_content": "NEW_KEY=hello\n"})
        assert resp.status_code == 200
        assert ".env file" in resp.text.lower() or "success" in resp.text.lower()

        bad_inputs = [
            "NEW_KEY=hello;",
            "NEW_KEY=hello|world",
            "NEW_KEY=hello&world",
            "NEW_KEY=$(hello)",
            "NEW_KEY=`hello`",
            "NEW_KEY=hello\\",
            'NEW_KEY="hello"',
            "NEW_KEY='hello'",
        ]
        for bad_input in bad_inputs:
            bad_resp = client.post("/apps/1/env", data={"env_content": bad_input})
            assert bad_resp.status_code == 400
            assert "not allowed" in bad_resp.text.lower()
    finally:
        client.app.dependency_overrides.clear()


def test_files_save_rejects_compose_edit(client, monkeypatch, tmp_path):
    from pit_panel.config import Settings

    sd = _setup_session(client, monkeypatch)
    app_dir = tmp_path / "apps" / sd.subdomain
    app_dir.mkdir(parents=True)
    compose = app_dir / "docker-compose.yml"
    compose.write_text("services: {}\n")

    settings = Settings(secret_key="test", apps_dir=str(tmp_path / "apps"))
    monkeypatch.setattr("pit_panel.web.routes.app_routes.ops_files.get_settings", lambda: settings)

    try:
        resp = client.post(
            "/apps/1/files/save",
            data={"path": "docker-compose.yml", "content": "services: {}\n"},
        )
        assert resp.status_code == 403
        assert compose.read_text() == "services: {}\n"
    finally:
        client.app.dependency_overrides.clear()


def test_env_post_rejects_port_tampering(client, monkeypatch, tmp_path):
    from pit_panel.config import Settings

    sd = _setup_session(client, monkeypatch)
    sd.host_port = 8081
    app_dir = tmp_path / "apps" / sd.subdomain
    app_dir.mkdir(parents=True)

    settings = Settings(secret_key="test", apps_dir=str(tmp_path / "apps"))
    monkeypatch.setattr("pit_panel.web.routes.app_routes.ops_files.get_settings", lambda: settings)

    try:
        for payload in ("PORT=2019\n", "PMA_PORT=8080\n", "PORT=8082\n"):
            resp = client.post("/apps/1/env", data={"env_content": payload})
            assert resp.status_code == 400
        assert not (app_dir / ".env").exists()
    finally:
        client.app.dependency_overrides.clear()
