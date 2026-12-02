import hashlib
import json
from pathlib import Path

import pytest

from wikipedia_era_benchmark.core import (
    ERAS,
    baseline,
    create_review_batches,
    download_dump,
    extract_candidates,
    generate_questions,
    load_candidates,
    merge_reviews,
    quality_report,
    read_jsonl,
    validate_records,
)

FIXTURE = Path(__file__).parent / "fixtures" / "jawiki-mini.xml"


def test_download_writes_verified_manifest(tmp_path):
    digest = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    output = download_dump(
        "20250101", tmp_path, url=FIXTURE.as_uri(), expected_sha256=digest
    )
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert output.read_bytes() == FIXTURE.read_bytes()
    assert manifest["sha256"] == digest
    assert manifest["dump_date"] == "20250101"


def test_download_rejects_bad_checksum(tmp_path):
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        download_dump("20250101", tmp_path, url=FIXTURE.as_uri(), expected_sha256="0" * 64)
    assert not list(tmp_path.glob("*.part"))


def test_fixture_end_to_end(tmp_path):
    candidates_path = tmp_path / "candidates.jsonl"
    assert extract_candidates(FIXTURE, candidates_path) == 8
    candidates = load_candidates(candidates_path)
    assert all(candidate.source.license == "CC BY-SA 4.0" for candidate in candidates)

    dataset = tmp_path / "questions.jsonl"
    records = generate_questions(candidates, dataset, per_era=1, seed=7)
    assert len(records) == 5
    assert {record["era"] for record in records} == set(ERAS)
    assert not validate_records(read_jsonl(dataset))
    assert all(len(record["multiple_choice"]["choices"]) == 4 for record in records)

    metrics = quality_report(records)
    assert metrics["valid"]
    assert metrics["questions"] == 5
    assert baseline(records, seed=3)["questions"] == 5


def test_future_leak_and_duplicate_detection(tmp_path):
    candidate_path = tmp_path / "candidates.jsonl"
    extract_candidates(FIXTURE, candidate_path)
    records = generate_questions(load_candidates(candidate_path), tmp_path / "q.jsonl", per_era=1)
    records[0]["known_from"] = "2100-01-01"
    records[1]["prompt"] = records[0]["prompt"]
    errors = validate_records(records)
    assert any("future leak" in error for error in errors)
    assert any("duplicate prompt" in error for error in errors)


def test_two_person_review_workflow(tmp_path):
    candidate_path = tmp_path / "candidates.jsonl"
    dataset_path = tmp_path / "q.jsonl"
    extract_candidates(FIXTURE, candidate_path)
    generate_questions(load_candidates(candidate_path), dataset_path, per_era=1)
    sheets = create_review_batches(read_jsonl(dataset_path), tmp_path / "reviews", ["alice", "bob"])

    for sheet in sheets:
        rows = read_jsonl(sheet)
        for row in rows:
            row["decision"] = "approve"
            row["checks"] = {key: True for key in row["checks"]}
        sheet.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
            encoding="utf-8",
        )

    merged = merge_reviews(dataset_path, sheets, tmp_path / "approved.jsonl")
    assert not validate_records(merged, require_reviews=True)
    assert all(record["review"]["status"] == "approved" for record in merged)


def test_reviewers_must_be_distinct(tmp_path):
    with pytest.raises(ValueError, match="distinct"):
        create_review_batches([], tmp_path, ["alice", "alice"])
