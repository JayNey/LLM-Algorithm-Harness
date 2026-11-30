"""Codeforces public problemset importer."""

from __future__ import annotations

import html
import re
import time
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Literal, cast

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None  # type: ignore[assignment]

from src.importers.base import ImportResult, ProblemImporter
from src.importers.local_json import LocalJsonImporter
from src.models import Problem
from src.utils.logging import get_logger

logger = get_logger(__name__)


class CodeforcesHTTPError(RuntimeError):
    """Upstream HTTP status, retained for safe service-level error mapping."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"Codeforces HTTP error: {status_code}")


class _TextParser(HTMLParser):
    """Small dependency-free HTML to text converter for public statements."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"br", "p", "div", "li", "section", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"p", "div", "li", "section", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def text(self) -> str:
        value = html.unescape("".join(self.parts))
        value = re.sub(r"[ \t]+", " ", value)
        value = re.sub(r"\n[ \t]+", "\n", value)
        return re.sub(r"\n{3,}", "\n\n", value).strip()


class _SectionTextParser(_TextParser):
    """Read a specification div including nested markup, without adjacent sections."""

    def __init__(self, section: str) -> None:
        super().__init__()
        self.section = section
        self.depth = 0
        self.finished = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "div":
            classes = (dict(attrs).get("class") or "").split()
            if self.depth:
                self.depth += 1
            elif not self.finished and self.section in classes:
                self.depth = 1
        if self.depth:
            super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if self.depth:
            super().handle_endtag(tag)
            if tag == "div":
                self.depth -= 1
                self.finished = self.depth == 0

    def handle_data(self, data: str) -> None:
        if self.depth:
            super().handle_data(data)


class _StatementParser(HTMLParser):
    """Extract the statement div while respecting nested div boundaries."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.depth = 0
        self.found = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "div":
            if self.depth:
                self.depth += 1
            elif not self.found and "problem-statement" in (dict(attrs).get("class") or "").split():
                self.depth = 1
                self.found = True
        if self.depth:
            self.parts.append(self.get_starttag_text() or "")

    def handle_endtag(self, tag: str) -> None:
        if self.depth:
            self.parts.append(f"</{tag}>")
            if tag == "div":
                self.depth -= 1

    def handle_data(self, data: str) -> None:
        if self.depth:
            self.parts.append(data)

    def handle_entityref(self, name: str) -> None:
        self.handle_data(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.handle_data(f"&#{name};")


class _SampleTextParser(_TextParser):
    """Preserve preformatted sample whitespace and Codeforces line divs."""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self.parts.append("\n")
        elif tag == "div" and self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "div" and self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")

    def text(self) -> str:
        return "".join(self.parts).strip("\n")


class _SampleParser(HTMLParser):
    """Capture every input/output pre in the public sample-test container."""

    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.kind: str | None = None
        self.pre: _TextParser | None = None
        self.inputs: list[str] = []
        self.outputs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "div":
            classes = (dict(attrs).get("class") or "").split()
            if self.depth:
                self.depth += 1
                if "input" in classes:
                    self.kind = "input"
                elif "output" in classes:
                    self.kind = "output"
            elif "sample-test" in classes:
                self.depth = 1
        if self.depth and tag == "pre" and self.kind:
            self.pre = _SampleTextParser()
        elif self.pre is not None:
            self.pre.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag == "pre" and self.pre is not None:
            values = self.inputs if self.kind == "input" else self.outputs
            values.append(self.pre.text())
            self.pre = None
        elif self.pre is not None:
            self.pre.handle_endtag(tag)
        if tag == "div" and self.depth:
            self.depth -= 1
            if not self.depth:
                self.kind = None

    def handle_data(self, data: str) -> None:
        if self.pre is not None:
            self.pre.handle_data(data)


class CodeforcesImporter(ProblemImporter):
    """Import public Codeforces statements and examples without login."""

    api_endpoint = "https://codeforces.com/api/problemset.problems"
    problem_url = "https://codeforces.com/problemset/problem/{contest_id}/{index}"
    tag_mapping = {
        "dp": "dynamic-programming",
        "graphs": "graph",
        "trees": "tree",
        "greedy": "greedy",
        "math": "math",
        "data structures": "data-structures",
        "binary search": "binary-search",
    }

    def __init__(
        self,
        *,
        contest: int | str | None = None,
        min_rating: int | None = None,
        max_rating: int | None = None,
        tags: list[str] | None = None,
        limit: int | None = None,
        session: Any = None,
        timeout: float = 20.0,
        retries: int = 2,
        backoff_seconds: float = 0.5,
        sleep: Any = time.sleep,
    ) -> None:
        if min_rating is not None and max_rating is not None and min_rating > max_rating:
            raise ValueError("min_rating cannot exceed max_rating")
        if limit is not None and limit < 1:
            raise ValueError("limit must be positive")
        self.contest = str(contest) if contest is not None else None
        self.min_rating = min_rating
        self.max_rating = max_rating
        self.tags = {tag.strip().lower() for tag in tags or [] if tag.strip()}
        self.limit = limit
        self.session = session or (requests.Session() if requests else None)
        self.timeout = timeout
        self.retries = max(0, retries)
        self.backoff_seconds = max(0.0, backoff_seconds)
        self.sleep = sleep
        self.transform_failures: list[dict[str, Any]] = []
        self.selected_problem_ids: list[str] = []

    def fetch_problems(self, source: str) -> list[dict[str, Any]]:
        """Fetch and filter the public problemset, then fetch statements."""
        selected = self.list_public_problems()
        output = [self.fetch_statement(problem) for problem in selected]
        self.selected_problem_ids = [self._problem_id(item) for item in output]
        return output

    def list_public_problems(self) -> list[dict[str, Any]]:
        """Read filtered metadata without fetching statements or writing a dataset."""
        if self.session is None:
            raise ImportError("requests package is required for Codeforces import")
        response = self._request(self.api_endpoint)
        payload = response.json()
        if payload.get("status") != "OK":
            if str(payload.get("comment", "")).lower().startswith("call limit exceeded"):
                raise CodeforcesHTTPError(429)
            raise RuntimeError(f"Codeforces API error: {payload.get('comment', 'unknown error')}")
        problems = (payload.get("result") or {}).get("problems") or []
        selected = [
            problem
            for problem in problems
            if self._matches(problem) and str(problem.get("type", "")).lower() != "interactive"
        ]
        selected.sort(key=lambda item: (item.get("contestId", 0), str(item.get("index", ""))))
        if self.limit:
            selected = selected[: self.limit]
        return selected

    def fetch_statement(self, problem: dict[str, Any], *, strict: bool = False) -> dict[str, Any]:
        """Fetch one canonical problem path; Web callers retain per-item failures."""
        item = dict(problem)
        contest_id, index = item.get("contestId"), item.get("index")
        try:
            if (
                not isinstance(contest_id, int)
                or isinstance(contest_id, bool)
                or contest_id < 1
                or not isinstance(index, str)
                or re.fullmatch(r"[A-Z][A-Z0-9]{0,9}", index, re.ASCII) is None
            ):
                raise ValueError("Invalid Codeforces problem identifier")
            item["_source_url"] = self.problem_url.format(contest_id=contest_id, index=index)
            statement = self._request(item["_source_url"]).text
            if strict and not re.search(r"class=[\"\'][^\"\']*problem-statement\b", statement):
                raise ValueError("Public Codeforces statement unavailable")
            item["_statement_html"] = statement
        except Exception as exc:
            if strict:
                raise
            item["_statement_error"] = str(exc)
        return item

    def transform_to_schema(self, raw_data: Any) -> list[Problem]:
        items = raw_data if isinstance(raw_data, list) else [raw_data]
        self.transform_failures = []
        transformed = []
        for index, item in enumerate(items):
            try:
                transformed.append(self._transform_problem(item))
            except Exception as exc:
                self.transform_failures.append(
                    {"index": index, "problem_id": self._problem_id(item), "error": str(exc)}
                )
                logger.warning("codeforces_problem_transform_failed", index=index, error=str(exc))
        return transformed

    def detect_duplicates(
        self, problems: list[Problem], existing_problems: list[Problem], update_strategy: str
    ) -> tuple[list[Problem], list[str], list[str]]:
        return LocalJsonImporter().detect_duplicates(problems, existing_problems, update_strategy)

    def generate_report(
        self, result: ImportResult, source: str, output_path: str, preview: bool
    ) -> dict[str, Any]:
        return {
            "timestamp": datetime.now().isoformat(),
            "source": "codeforces",
            "input_path": source,
            "output_path": output_path,
            "preview_mode": preview,
            "filters": {
                "contest": self.contest,
                "min_rating": self.min_rating,
                "max_rating": self.max_rating,
                "tags": sorted(self.tags),
                "limit": self.limit,
            },
            "summary": {
                "total_attempted": result.total_attempted,
                "successful": len(result.successful),
                "failed": len(result.failed),
                "duplicates_skipped": len(result.duplicates_skipped),
                "duplicates_overwritten": len(result.duplicates_overwritten),
            },
            "successful_problems": [problem.problem_id for problem in result.successful],
            "failed_problems": result.failed,
            "warnings": result.warnings,
            "selected_problem_ids": self.selected_problem_ids,
        }

    def _request(self, url: str) -> Any:
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                response = self.session.get(  # type: ignore[union-attr]
                    url,
                    headers={"User-Agent": "LLM-Algorithm-Harness/0.1"},
                    timeout=self.timeout,
                    allow_redirects=False,
                )
                status = int(getattr(response, "status_code", 200))
                if 300 <= status < 400:
                    raise ValueError("Codeforces redirect refused")
                if status == 404:
                    raise ValueError(f"Codeforces resource not found: {url}")
                if status in {403, 429} or status >= 500:
                    raise CodeforcesHTTPError(status)
                if status >= 400:
                    raise ValueError(f"Codeforces request failed: HTTP {status}")
                return response
            except ValueError:
                raise
            except Exception as exc:
                last_error = exc
                if attempt >= self.retries:
                    break
                self.sleep(self.backoff_seconds * (2**attempt))
        raise RuntimeError(f"Unable to fetch Codeforces resource: {last_error}") from last_error

    def _matches(self, problem: dict[str, Any]) -> bool:
        if self.contest is not None and str(problem.get("contestId")) != self.contest:
            return False
        rating = problem.get("rating")
        if self.min_rating is not None and (rating is None or int(rating) < self.min_rating):
            return False
        if self.max_rating is not None and (rating is None or int(rating) > self.max_rating):
            return False
        tags = {str(tag).lower() for tag in problem.get("tags") or []}
        return not self.tags or bool(tags & self.tags)

    @classmethod
    def _problem_id(cls, item: dict[str, Any]) -> str:
        return f"codeforces_{item.get('contestId', 'unknown')}_{item.get('index', 'unknown')}"

    def _transform_problem(self, item: dict[str, Any]) -> Problem:
        problem_id = self._problem_id(item)
        rating = item.get("rating")
        difficulty = cast(Literal["easy", "medium", "hard"], self.map_difficulty(rating))
        tags = [self.tag_mapping.get(str(tag).lower(), str(tag)) for tag in item.get("tags") or []]
        statement_html = item.get("_statement_html") or ""
        description, input_text, output_text, samples = self.parse_statement(statement_html)
        notes = []
        if item.get("_statement_error"):
            notes.append(f"Statement unavailable: {item['_statement_error']}")
        if not description:
            notes.append("Codeforces statement requires manual completion")

        from src.models import TestCase

        public_cases = [
            TestCase(input=sample[0], expected_output=sample[1])
            for sample in samples
            if sample[0].strip() and sample[1].strip()
        ]
        if not public_cases:
            notes.append("No reliable public samples were parsed")
        return Problem(
            schema_version="1.1",
            problem_id=problem_id,
            title=str(item.get("name") or problem_id),
            description=description or str(item.get("name") or problem_id),
            difficulty=difficulty,
            tags=tags,
            constraints=input_text or None,
            source_platform="codeforces",
            source_problem_id=f"{item.get('contestId', 'unknown')}_{item.get('index', 'unknown')}",
            source_url=item.get("_source_url")
            or self.problem_url.format(contest_id=item.get("contestId"), index=item.get("index")),
            source_version="codeforces-api-v1",
            input_output_mode="stdin_stdout",
            entry_point="main()",
            public_test_cases=public_cases,
            needs_manual_completion=bool(notes),
            manual_completion_notes=notes,
            source_metadata={
                "rating": rating,
                "contest_id": item.get("contestId"),
                "index": item.get("index"),
                "output_specification": output_text,
            },
        )

    @staticmethod
    def map_difficulty(rating: Any) -> str:
        if rating is None:
            return "medium"
        rating = int(rating)
        if rating <= 1400:
            return "easy"
        if rating <= 2100:
            return "medium"
        return "hard"

    @staticmethod
    def parse_statement(content: str) -> tuple[str, str, str, list[tuple[str, str]]]:
        if not content:
            return "", "", "", []
        statement = _StatementParser()
        statement.feed(content)
        body = "".join(statement.parts) if statement.found else content
        sample_parser = _SampleParser()
        sample_parser.feed(body)
        samples = (
            list(zip(sample_parser.inputs, sample_parser.outputs))
            if len(sample_parser.inputs) == len(sample_parser.outputs)
            else []
        )
        input_parser = _SectionTextParser("input-specification")
        output_parser = _SectionTextParser("output-specification")
        input_parser.feed(body)
        output_parser.feed(body)
        input_text, output_text = input_parser.text(), output_parser.text()
        return _clean_text(body), input_text, output_text, samples


def _clean_text(content: str) -> str:
    parser = _TextParser()
    parser.feed(content)
    return parser.text()
