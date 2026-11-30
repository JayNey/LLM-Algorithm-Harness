"""Offline API contract for raw LiveCodeBench previews and owned imports."""

# ruff: noqa: F811

import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_api_evaluation_options import api, model_key  # noqa: F401

from api.files.livecodebench import source_summary
from src.importers.livecodebench import LiveCodeBenchImporter

BASE = "/api/v1/problems/import/livecodebench/preview"
FIXTURE = Path(__file__).parent / "fixtures/livecodebench.json"


@pytest.mark.parametrize(
    "metadata",
    [
        {},
        {"filters": []},
        {"filters": {"difficulty": {"secret": 1}, "limit": []}, "content_sha256": {}},
    ],
)
def test_source_summary_tolerates_nonstandard_uploaded_metadata(metadata):
    summary = source_summary({"source_platform": "livecodebench", "source_metadata": metadata})
    assert summary.content_sha256 is None
    assert summary.filters == {
        "start_date": None,
        "end_date": None,
        "difficulty": None,
        "limit": None,
    }


@pytest.fixture(autouse=True)
def queue(monkeypatch):
    monkeypatch.setattr(
        "src.task_manager.celery_app.send_task", Mock(return_value=Mock(id="queued"))
    )
    monkeypatch.setattr(
        "src.task_manager.celery_app.AsyncResult", Mock(return_value=Mock(state="PENDING"))
    )


def preview(api, raw=None, filename="cache.json", mime="application/json", user="alice", **options):
    _, client, users = api
    return client.post(
        BASE,
        headers=users[user][0],
        files={"file": (filename, FIXTURE.read_bytes() if raw is None else raw, mime)},
        data=options,
    )


def confirm(api, file_id, user="alice"):
    app, client, users = api
    response = client.post(
        "/api/v1/problems/import",
        headers=users[user][0],
        json={"file_id": file_id, "mode": "append"},
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["data"]["job_id"]
    app.state.files.process_job(job_id, users[user][1])
    return app.state.files.store.job(job_id, users[user][1])


@pytest.mark.parametrize("jsonl", [False, True])
def test_preview_matches_cli_and_confirm_preserves_every_field(api, tmp_path, jsonl):
    app, client, users = api
    raw = FIXTURE.read_bytes()
    if jsonl:
        raw = ("\n".join(json.dumps(row) for row in json.loads(raw)) + "\n").encode()
    name = "cache.jsonl" if jsonl else "cache.json"
    options = dict(
        release="release_v5",
        start_date="2024-01-01",
        end_date="2024-12-31",
        difficulty="hard",
        limit="1",
    )
    response = preview(
        api, raw, name, "application/x-ndjson" if jsonl else "application/json", **options
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["selected"] == 1
    assert data["source_version"] == "release_v5"
    assert data["content_sha256"] == hashlib.sha256(raw).hexdigest()
    assert app.state.files.store.dataset(users["alice"][1]) == []
    assert "hidden_test_cases" not in response.text
    path = tmp_path / name
    path.write_bytes(raw)
    importer = LiveCodeBenchImporter(
        release_version="release_v5",
        start_date="2024-01-01",
        end_date="2024-12-31",
        difficulty="hard",
        limit=1,
    )
    expected = [
        p.model_dump(mode="json")
        for p in importer.transform_to_schema(importer.fetch_problems(str(path)))
    ]
    _, staged = app.state.files.read_file(data["file_id"], users["alice"][1])
    assert json.loads(staged) == expected
    job = confirm(api, data["file_id"])
    assert job["status"] == "completed", job
    assert app.state.files.store.dataset(users["alice"][1]) == expected
    assert app.state.files.store.dataset(users["bob"][1]) == []
    assert confirm(api, data["file_id"])["result"]["duplicates"] == 1
    detail = client.get(
        "/api/v1/problems/personal/" + expected[0]["problem_id"], headers=users["alice"][0]
    )
    assert detail.status_code == 200
    summary = detail.json()["data"]["livecodebench"]
    assert summary["source_version"] == "release_v5"
    assert summary["content_sha256"] == data["content_sha256"]
    assert summary["filters"] == data["filters"]
    assert summary["input_output_mode"] == expected[0]["input_output_mode"]
    assert summary["hidden_test_count"] == len(expected[0]["hidden_test_cases"])
    assert "hidden_test_cases" not in detail.text
    assert (
        client.get(
            "/api/v1/problems/personal/" + expected[0]["problem_id"], headers=users["bob"][0]
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    "options",
    [
        {"release": "release_latest"},
        {"start_date": "2024-02-30"},
        {"end_date": "20240101"},
        {"start_date": "2024-03-01", "end_date": "2024-02-01"},
        {"difficulty": "impossible"},
        {"limit": "0"},
        {"limit": "-1"},
        {"limit": "1.5"},
        {"limit": "1.0"},
        {"limit": "100001"},
        {"url": "http://localhost"},
    ],
)
def test_invalid_options_are_explicit_and_do_not_write(api, options):
    response = preview(api, **options)
    assert response.status_code == 400, response.text
    assert "Invalid LiveCodeBench options" in response.text
    assert api[0].state.files.store.dataset(api[2]["alice"][1]) == []


@pytest.mark.parametrize(
    "raw,name,mime,status",
    [
        (b"[]", "cache.pkl", "application/octet-stream", 415),
        (b"[]", "../cache.json", "application/json", 400),
        (b"[]", "cache.json", "application/zip", 415),
        (b"\xff", "cache.json", "application/json", 400),
        (b"MZ\x00", "cache.json", "application/json", 400),
        (b'[{"question_id":"x","question_id":"y"}]', "cache.json", "application/json", 400),
        (b"[NaN]", "cache.json", "application/json", 400),
        (b"{}", "cache.json", "application/json", 400),
        (b"{}\nINVALID", "cache.jsonl", "text/plain", 400),
        (b"[" * 70 + b"0" + b"]" * 70, "cache.json", "application/json", 400),
    ],
)
def test_unsafe_formats_are_rejected(api, raw, name, mime, status):
    response = preview(api, raw, name, mime)
    assert response.status_code == status, response.text


def test_empty_filtered_and_bad_records_and_unsafe_tests(api):
    rows = json.loads(FIXTURE.read_bytes())
    rows.extend([42, {**rows[0], "difficulty": "invalid"}])
    response = preview(api, json.dumps(rows).encode())
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["invalid"] == 2
    assert [error["index"] for error in data["errors"]] == [3, 4]
    assert data["problems"][2]["needs_manual_completion"]
    assert any("pickle" in note for note in data["problems"][2]["manual_completion_notes"])
    for raw, options in [(b"[]", {}), (None, {"start_date": "2099-01-01"}), (b"[42]", {})]:
        data = preview(api, raw, **options).json()["data"]
        assert data["file_id"] is None
        assert data["selected"] == 0


def test_raw_item_and_byte_limits_apply_before_filtering(api):
    app, *_ = api
    app.state.files.settings.FILE_IMPORT_MAX_ITEMS = 1
    for name in ("cache.json", "cache.jsonl"):
        raw = b"[{},{}]" if name.endswith(".json") else b"{}\n{}\n"
        response = preview(api, raw, name, limit="1")
        assert response.status_code == 413, response.text
    app.state.files.settings.FILE_UPLOAD_MAX_BYTES = 20
    assert preview(api).status_code == 413


def test_preview_obeys_upload_boundary_and_quota(api):
    app, client, users = api
    assert client.post(BASE, files={"file": ("x.json", b"[]")}).status_code == 401
    app.state.files.settings.FILE_MAX_USER_BYTES = 1
    assert preview(api).status_code == 413
    app.state.files.settings.FILE_MAX_USER_BYTES = 1024 * 1024
    app.state.files.settings.FILE_UPLOAD_RATE_LIMIT = 1
    response = preview(api)
    assert response.status_code == 429, response.text


def test_foreign_expired_tampered_and_oversize_confirmation(api):
    app, client, users = api
    data = preview(api).json()["data"]
    file_id = data["file_id"]
    response = client.post(
        "/api/v1/problems/import", headers=users["bob"][0], json={"file_id": file_id}
    )
    assert response.status_code == 404
    with app.state.files.store.connection() as db:
        db.execute("UPDATE api_file_objects SET expires_at=0 WHERE id=?", (file_id,))
    assert (
        client.post(
            "/api/v1/problems/import", headers=users["alice"][0], json={"file_id": file_id}
        ).status_code
        == 404
    )
    data = preview(api).json()["data"]
    row = app.state.files.store.owned_file(data["file_id"], users["alice"][1])
    app.state.files.path(row["relative_path"], users["alice"][1]).write_bytes(b"[]")
    assert confirm(api, data["file_id"])["status"] == "failed"
    data = preview(api).json()["data"]
    app.state.files.settings.FILE_IMPORT_MAX_ITEMS = 1
    assert confirm(api, data["file_id"])["status"] == "failed"
    assert app.state.files.store.dataset(users["alice"][1]) == []


def test_imported_problem_is_resolved_for_evaluation_without_model_call(api, monkeypatch):
    app, client, users = api
    data = preview(api, difficulty="hard", limit="1").json()["data"]
    assert confirm(api, data["file_id"])["status"] == "completed"
    pid = data["problems"][0]["problem_id"]
    created = client.post(
        "/api/v1/evaluations/with-selection",
        headers=users["alice"][0],
        json={
            "api_key_id": model_key(app, users),
            "model": "test",
            "problem_ids": [pid],
            "strategy_names": ["vanilla"],
        },
    )
    assert created.status_code == 201, created.text
    monkeypatch.setattr("api.auth.config.AuthSettings", lambda: app.state.auth.settings)
    from api.db.models import Evaluation
    from src.tasks.evaluation import _freeze_problem, _resolve_execution_context

    with app.state.task_session_factory() as db:
        evaluation = db.get(Evaluation, created.json()["data"]["evaluation_id"])
        context = _resolve_execution_context(evaluation, app.state.task_session_factory)
        assert (
            _freeze_problem(context, pid)["problem"]
            == app.state.files.store.dataset(users["alice"][1])[0]
        )
