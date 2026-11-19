import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from conceptflowai.operations.erasure_journal import (
    ErasureEvent,
    ErasureJournalError,
    FileErasureJournal,
    JournalWatermark,
)


def event() -> ErasureEvent:
    return ErasureEvent(uuid4(), uuid4(), uuid4(), datetime(2026, 11, 19, tzinfo=UTC))


def fixture(tmp_path: Path) -> FileErasureJournal:
    directory = tmp_path.resolve() / "external-journal"
    directory.mkdir(mode=0o700)
    key = tmp_path.resolve() / "operator-key"
    key.write_bytes(bytes(range(32)))
    key.chmod(0o600)
    return FileErasureJournal(directory, key, "fixture-key-v1")


def test_append_is_durable_authenticated_and_requires_trusted_latest_watermark(
    tmp_path: Path,
) -> None:
    journal = fixture(tmp_path)
    first, second = event(), event()
    receipt = journal.append(first, JournalWatermark())
    assert receipt.watermark.sequence == 1
    assert journal.verified(receipt.watermark) == (receipt,)
    assert journal.append(first, receipt.watermark) == receipt
    # Exact recovery after a lost first append response is idempotent.
    assert journal.append(first, JournalWatermark()) == receipt
    next_receipt = journal.append(second, receipt.watermark)
    assert next_receipt.watermark.sequence == 2
    assert journal.verified(next_receipt.watermark) == (receipt, next_receipt)
    with pytest.raises(ErasureJournalError, match="ERASURE_WATERMARK_MISMATCH"):
        journal.verified(receipt.watermark)
    with pytest.raises(ErasureJournalError, match="ERASURE_WATERMARK_MISMATCH"):
        journal.append(event(), receipt.watermark)
    assert journal.directory.joinpath("erasure.jsonl").stat().st_mode & 0o777 == 0o600


def test_valid_prefix_truncation_is_rejected_by_external_watermark(tmp_path: Path) -> None:
    journal = fixture(tmp_path)
    first = journal.append(event(), JournalWatermark())
    second = journal.append(event(), first.watermark)
    path = journal.directory / "erasure.jsonl"
    original = path.read_bytes()
    path.write_bytes(original.splitlines(keepends=True)[0])
    with pytest.raises(ErasureJournalError, match="ERASURE_WATERMARK_MISMATCH"):
        journal.verified(second.watermark)


def test_repeating_nonfinal_event_cannot_return_an_old_latest_watermark(tmp_path: Path) -> None:
    journal = fixture(tmp_path)
    original = event()
    first = journal.append(original, JournalWatermark())
    latest = journal.append(event(), first.watermark)
    before = (journal.directory / "erasure.jsonl").read_bytes()
    with pytest.raises(ErasureJournalError, match="ERASURE_EVENT_CONFLICT"):
        journal.append(original, latest.watermark)
    # Earlier records remain valid erasure authority under the actual latest
    # anchor; only re-appending them as if they were the last event is rejected.
    assert journal.verified(latest.watermark) == (first, latest)
    assert (journal.directory / "erasure.jsonl").read_bytes() == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("workspace_id", str(uuid4())),
        ("generation", str(uuid4())),
        ("requested_at", "2026-11-19T01:00:00+00:00"),
    ],
)
def test_modified_event_fails_authentication(tmp_path: Path, field: str, value: str) -> None:
    journal = fixture(tmp_path)
    receipt = journal.append(event(), JournalWatermark())
    path = journal.directory / "erasure.jsonl"
    row = json.loads(path.read_bytes())
    row["event"][field] = value
    path.write_text(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
    with pytest.raises(ErasureJournalError, match="ERASURE_JOURNAL_INVALID"):
        journal.verified(receipt.watermark)


@pytest.mark.parametrize(
    "content",
    [b"{", b"{}\n", b"[]\n", b"true\n", b'{"format":1,"format":2}\n', b"NaN\n", b"\xff\n"],
)
def test_corrupt_or_incomplete_journal_is_never_repaired_by_truncating(
    tmp_path: Path, content: bytes
) -> None:
    journal = fixture(tmp_path)
    path = journal.directory / "erasure.jsonl"
    path.write_bytes(content)
    path.chmod(0o600)
    with pytest.raises(ErasureJournalError):
        journal.append(event(), JournalWatermark())
    assert path.read_bytes() == content


def test_wrong_key_or_key_id_cannot_verify_or_extend_journal(tmp_path: Path) -> None:
    journal = fixture(tmp_path)
    receipt = journal.append(event(), JournalWatermark())
    wrong = FileErasureJournal(journal.directory, journal.key_path, "different-key-id")
    with pytest.raises(ErasureJournalError, match="ERASURE_JOURNAL_INVALID"):
        wrong.verified(receipt.watermark)
    journal.key_path.write_bytes(b"x" * 32)
    with pytest.raises(ErasureJournalError, match="ERASURE_JOURNAL_INVALID"):
        journal.verified(receipt.watermark)


@pytest.mark.parametrize("size", [0, 31, 33])
def test_invalid_key_length_fails_without_creating_journal(tmp_path: Path, size: int) -> None:
    journal = fixture(tmp_path)
    journal.key_path.write_bytes(b"x" * size)
    with pytest.raises(ErasureJournalError, match="ERASURE_KEY_INVALID"):
        journal.append(event(), JournalWatermark())
    assert not (journal.directory / "erasure.jsonl").exists()


def test_private_modes_symlinks_and_hardlinks_are_enforced(tmp_path: Path) -> None:
    journal = fixture(tmp_path)
    journal.key_path.chmod(0o644)
    with pytest.raises(ErasureJournalError, match="ERASURE_FILE_PERMISSIONS"):
        journal.append(event(), JournalWatermark())
    journal.key_path.chmod(0o600)
    link = journal.directory / "erasure.jsonl"
    link.symlink_to(journal.key_path)
    with pytest.raises(ErasureJournalError):
        journal.append(event(), JournalWatermark())
    link.unlink()
    os.link(journal.key_path, link)
    with pytest.raises(ErasureJournalError, match="ERASURE_FILE_PERMISSIONS"):
        journal.append(event(), JournalWatermark())


def test_conflicting_reuse_of_generation_cannot_change_erasure_scope(tmp_path: Path) -> None:
    journal = fixture(tmp_path)
    original = event()
    receipt = journal.append(original, JournalWatermark())
    with pytest.raises(ErasureJournalError, match="ERASURE_EVENT_CONFLICT"):
        journal.append(replace(original, workspace_id=uuid4()), receipt.watermark)


@pytest.mark.parametrize(
    "sequence,digest", [(True, "0" * 64), (-1, "0" * 64), (1, "0" * 64), (0, "a" * 64), (1, "bad")]
)
def test_watermark_is_canonical_and_explicit(sequence: int, digest: str) -> None:
    with pytest.raises(ErasureJournalError, match="ERASURE_WATERMARK_INVALID"):
        JournalWatermark(sequence, digest)
