"""Bounded, offline LiveCodeBench cache conversion for personal imports."""

import hashlib
import re
from datetime import date
from pathlib import Path
from typing import Any, BinaryIO, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from api.files.parsing import bad, check_structure, filename_suffix, strict_json
from src.importers.livecodebench import LiveCodeBenchImporter
from src.models import Problem


class LiveCodeBenchOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    release: str = "release_v6"
    start_date: str | None = None
    end_date: str | None = None
    difficulty: Literal["easy", "medium", "hard"] | None = None
    limit: int | None = Field(default=None, ge=1, le=100000)

    @field_validator("limit", mode="before")
    @classmethod
    def integer_limit(cls, value: Any) -> Any:
        if isinstance(value, str) and not re.fullmatch(r"[0-9]+", value):
            raise ValueError("Limit must be an integer")
        return value

    @field_validator("release")
    @classmethod
    def supported_release(cls, value: str) -> str:
        if value not in LiveCodeBenchImporter.SUPPORTED_RELEASES:
            raise ValueError("Unsupported LiveCodeBench release")
        return value

    @field_validator("start_date", "end_date")
    @classmethod
    def valid_date(cls, value: str | None) -> str | None:
        if value is not None:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                raise ValueError("Use YYYY-MM-DD")
            date.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def date_order(self) -> "LiveCodeBenchOptions":
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("Start date must not follow end date")
        return self


def convert_cache(
    source: BinaryIO,
    filename: str | None,
    content_type: str | None,
    options: LiveCodeBenchOptions,
    max_bytes: int,
    max_items: int,
) -> tuple[list[Problem], dict[str, Any]]:
    suffix = Path(filename or "").suffix.lower()
    if suffix not in {".json", ".jsonl"}:
        raise HTTPException(415, "LiveCodeBench requires JSON or JSONL")
    # Apply the shared filename and media checks without enabling JSONL for
    # ordinary standard-dataset/config uploads.
    mime = (content_type or "").split(";")[0].strip().lower()
    if mime in {"application/x-ndjson", "application/jsonl", "application/jsonlines"}:
        content_type = "application/json"
    filename_suffix((filename or "")[: -len(suffix)] + ".json", content_type)
    raw = source.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise HTTPException(413, "LiveCodeBench cache exceeds size limit")
    digest = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError:
        raise bad("LiveCodeBench cache must be UTF-8 text") from None
    try:
        data: Any
        if suffix == ".jsonl":
            data = []
            for line in text.splitlines():
                if line.strip():
                    if len(data) >= max_items:
                        raise HTTPException(413, "Too many LiveCodeBench records")
                    data.append(strict_json(line))
        else:
            data = strict_json(text)
        if not isinstance(data, list):
            raise ValueError("Expected array")
        if len(data) > max_items:
            raise HTTPException(413, "Too many LiveCodeBench records")
        check_structure(data)
    except (ValueError, TypeError, RecursionError):
        raise bad("Invalid or unsafe LiveCodeBench JSON/JSONL cache") from None

    importer = LiveCodeBenchImporter(
        release_version=options.release,
        start_date=options.start_date,
        end_date=options.end_date,
        difficulty=options.difficulty,
        limit=options.limit,
    )
    importer.source_digest = digest
    problems = importer.transform_to_schema(data)
    failed_indices = sorted(
        {failure["index"] for failure in importer.transform_failures}
        | {index for index, record in enumerate(data) if not isinstance(record, dict)}
    )
    return problems, {
        "file_id": None,
        "source_version": options.release,
        "content_sha256": digest,
        "filters": options.model_dump(exclude={"release"}),
        "total": len(data),
        "selected": len(problems),
        "invalid": len(failed_indices),
        "errors": [{"index": index, "type": "invalid_record"} for index in failed_indices[:200]],
        "errors_truncated": len(failed_indices) > 200,
        "problems": [
            {
                "problem_id": p.problem_id,
                "title": p.title,
                "difficulty": p.difficulty,
                "input_output_mode": p.input_output_mode,
                "needs_manual_completion": p.needs_manual_completion,
                "manual_completion_notes": p.manual_completion_notes,
            }
            for p in problems
        ],
    }


class LiveCodeBenchSource(BaseModel):
    source_version: str | None
    content_sha256: str | None
    filters: dict[str, Any]
    input_output_mode: str
    entry_point: str
    public_test_count: int
    hidden_test_count: int
    manual_completion_notes: list[str]


def source_summary(problem: dict[str, Any]) -> LiveCodeBenchSource | None:
    if problem.get("source_platform") != "livecodebench":
        return None
    metadata = problem.get("source_metadata") or {}
    filters = metadata.get("filters")
    if not isinstance(filters, dict):
        filters = {}
    safe_filters: dict[str, Any] = {
        key: value if isinstance(value := filters.get(key), str) else None
        for key in ("start_date", "end_date", "difficulty")
    }
    limit = filters.get("limit")
    safe_filters["limit"] = limit if type(limit) is int else None
    digest = metadata.get("content_sha256")
    return LiveCodeBenchSource(
        source_version=problem.get("source_version"),
        content_sha256=digest if isinstance(digest, str) else None,
        filters=safe_filters,
        input_output_mode=problem.get("input_output_mode", "function"),
        entry_point=problem.get("entry_point", ""),
        public_test_count=len(problem.get("public_test_cases") or []),
        hidden_test_count=len(problem.get("hidden_test_cases") or []),
        manual_completion_notes=problem.get("manual_completion_notes") or [],
    )
