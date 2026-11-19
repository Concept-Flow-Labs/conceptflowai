"""Assemble the forward trigger repair without a database or role changes."""

import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace


def statements(action: str) -> list[str]:
    path = Path(__file__).parents[2] / "migrations/versions/0016_generated_artifact_trigger.py"
    specification = importlib.util.spec_from_file_location("generated_artifact_migration", path)
    assert specification is not None and specification.loader is not None
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    result: list[str] = []
    module.__dict__["op"] = SimpleNamespace(execute=lambda value: result.append(str(value)))
    getattr(module, action)()
    return result


def test_upload_applicability_returns_before_the_private_runtime_query() -> None:
    sql = statements("upgrade")[0]
    early_return = "IF NEW.origin<>'GENERATED' OR NEW.state<>'READY' THEN RETURN NEW; END IF;"
    assert early_return in sql
    assert sql.index(early_return) < sql.index("IF NOT EXISTS(")
    assert sql.index("IF NOT EXISTS(") < sql.index("FROM public.run_steps")
    assert "SECURITY INVOKER SET search_path=pg_catalog" in sql
    assert "SECURITY DEFINER" not in sql


def test_generated_ready_outputs_keep_the_same_committed_success_proof() -> None:
    old = Path(__file__).parents[2] / "migrations/versions/0006_generated_artifacts.py"
    previous = re.search(
        r"SELECT 1 FROM public.run_steps s JOIN public.step_attempts a.*?\n\s*\) THEN",
        old.read_text(),
        re.DOTALL,
    )
    repaired = re.search(
        r"SELECT 1 FROM public.run_steps s JOIN public.step_attempts a.*?\n\s*\) THEN",
        statements("upgrade")[0],
        re.DOTALL,
    )
    assert previous is not None and repaired is not None
    assert previous.group() == repaired.group()
    assert "USING ERRCODE='23514'" in statements("upgrade")[0]


def test_repair_keeps_acl_trigger_and_retained_data_without_scanner_grants() -> None:
    for action in ("upgrade", "downgrade"):
        sql = "\n".join(statements(action))
        assert "REVOKE ALL ON FUNCTION generated_artifact_committed() FROM PUBLIC" in sql
        assert "REVOKE ALL ON FUNCTION conceptflowai_schema_revision() FROM PUBLIC" in sql
        assert (
            "GRANT EXECUTE ON FUNCTION conceptflowai_schema_revision() TO conceptflowai_app" in sql
        )
        assert "GRANT SELECT" not in sql and "CREATE ROLE" not in sql
        assert "DROP TRIGGER" not in sql and "DISABLE TRIGGER" not in sql
        assert "UPDATE public." not in sql and "DELETE FROM" not in sql
        assert "SECURITY DEFINER" not in sql


def test_readiness_advances_and_downgrade_restores_the_historical_expression() -> None:
    upgrade = "\n".join(statements("upgrade"))
    downgrade = "\n".join(statements("downgrade"))
    assert "SELECT '0016_generated_artifact_trigger'::text" in upgrade
    assert "SELECT '0015_source_polling'::text" in downgrade
    assert "NEW.origin='GENERATED' AND NEW.state='READY' AND NOT EXISTS(" in downgrade
    assert "THEN RETURN NEW; END IF;" not in downgrade
