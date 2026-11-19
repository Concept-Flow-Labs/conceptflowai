import stat
from pathlib import Path
from unittest.mock import Mock

import pytest

from conceptflowai.scheduling import setup


def test_setup_refuses_to_replace_existing_configuration(tmp_path: Path) -> None:
    target = tmp_path / ".env.scheduler"
    target.write_text("SCHEDULER_DATABASE_URL=preserve-me\n")
    target.chmod(0o600)
    with pytest.raises(setup.LocalSetupError, match="Preserve existing"):
        setup.configure_local_scheduler(tmp_path)
    assert target.read_text() == "SCHEDULER_DATABASE_URL=preserve-me\n"


def test_setup_refuses_symlinks(tmp_path: Path) -> None:
    existing = tmp_path / "keep"
    existing.write_text("preserved")
    (tmp_path / ".env.scheduler").symlink_to(existing)
    with pytest.raises(setup.LocalSetupError, match="symlink"):
        setup.configure_local_scheduler(tmp_path)
    assert existing.read_text() == "preserved"


def test_setup_is_local_only_and_does_not_connect_before_origin_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIGRATION_DATABASE_URL", "postgresql://owner:private@production.invalid/db")
    connect = Mock()
    monkeypatch.setattr(setup, "create_database_engine", connect)
    with pytest.raises(setup.LocalSetupError, match="local development"):
        setup.configure_local_scheduler(tmp_path)
    connect.assert_not_called()


def test_setup_failure_never_prints_unexpected_exception_data(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    action = Mock(side_effect=ValueError("postgresql://private:secret@invalid/private"))
    monkeypatch.setattr(setup, "configure_local_scheduler", action)
    assert setup.main() == 1
    output = capsys.readouterr()
    assert "secret" not in output.err and "postgresql" not in output.err
    assert "failed" in output.err


def test_setup_writes_private_generated_credential_and_touches_only_fixed_roles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "MIGRATION_DATABASE_URL", "postgresql://owner:fixture@localhost:55432/conceptflowai"
    )
    monkeypatch.setattr(
        "conceptflowai.scheduling.setup.secrets.token_urlsafe",
        lambda count: "generated-test-fixture",
    )
    (tmp_path / "infra/env").mkdir(parents=True)
    (tmp_path / "infra/env/scheduler.env.example").write_text(
        "SCHEDULER_DATABASE_URL=placeholder\nSCHEDULES_ENABLED=false\n"
    )
    engine, context, connection = Mock(), Mock(), Mock()
    context.__enter__ = Mock(return_value=connection)
    context.__exit__ = Mock(return_value=False)
    engine.begin.return_value = context
    connection.scalar.side_effect = [False, False, True, True]
    monkeypatch.setattr(setup, "create_database_engine", Mock(return_value=engine))
    assert setup.configure_local_scheduler(tmp_path)
    target = tmp_path / ".env.scheduler"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert "generated-test-fixture" in target.read_text()
    assert "SCHEDULES_ENABLED=false" in target.read_text()
    ddl = " ".join(str(call.args[0]) for call in connection.execute.call_args_list)
    assert "CREATE ROLE conceptflowai_scheduler_worker LOGIN" in ddl
    assert "CREATE ROLE conceptflowai_scheduler_authorizer NOLOGIN" in ddl
    assert "ALTER ROLE conceptflowai_app" not in ddl
    assert "generated-test-fixture" not in ddl
    connection.connection.driver_connection.execute.assert_called_once()
    engine.dispose.assert_called_once()


@pytest.mark.parametrize(
    "content",
    [None, "", "SCHEDULES_ENABLED=false\n", "SCHEDULER_DATABASE_URL=a\nSCHEDULER_DATABASE_URL=b\n"],
)
def test_setup_checks_template_before_changing_database_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str | None
) -> None:
    monkeypatch.setenv(
        "MIGRATION_DATABASE_URL", "postgresql://owner:fixture@localhost:55432/conceptflowai"
    )
    if content is not None:
        (tmp_path / "infra/env").mkdir(parents=True)
        (tmp_path / "infra/env/scheduler.env.example").write_text(content)
    connect = Mock()
    monkeypatch.setattr(setup, "create_database_engine", connect)
    with pytest.raises(setup.LocalSetupError, match="public scheduler template"):
        setup.configure_local_scheduler(tmp_path)
    connect.assert_not_called()
    assert not (tmp_path / ".env.scheduler").exists()
