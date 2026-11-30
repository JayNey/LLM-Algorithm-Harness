"""Offline tests for Codeforces API and statement conversion."""

from unittest.mock import Mock

import pytest

from src.importers.codeforces import CodeforcesImporter


class Response:
    def __init__(self, payload=None, text="", status_code=200):
        self._payload = payload
        self.text = text
        self.status_code = status_code

    def json(self):
        return self._payload


def _statement():
    return """
    <div class="problem-statement">
      <div class="header"><div class="title">A. Add One</div></div>
      <div class="statement"><p>Given x, output x plus one.</p></div>
      <div class="input-specification"><div class="section-title">Input</div><p>An integer x.</p></div>
      <div class="output-specification"><div class="section-title">Output</div><p>The answer.</p></div>
      <div class="sample-tests"><div class="sample-test">
        <div class="input"><div class="title">Input</div><pre>1</pre></div>
        <div class="output"><div class="title">Output</div><pre>2</pre></div>
      </div></div>
    </div>
    """


def test_fetch_filters_and_transforms_public_problem():
    session = Mock()
    session.get.side_effect = [
        Response(
            {
                "status": "OK",
                "result": {
                    "problems": [
                        {
                            "contestId": 1234,
                            "index": "A",
                            "name": "Add One",
                            "rating": 800,
                            "tags": ["dp"],
                        },
                        {
                            "contestId": 1234,
                            "index": "B",
                            "name": "Hard",
                            "rating": 2200,
                            "tags": ["graphs"],
                        },
                    ]
                },
            }
        ),
        Response(text=_statement()),
    ]
    importer = CodeforcesImporter(session=session, contest=1234, max_rating=1400)

    raw = importer.fetch_problems("codeforces-api")
    problems = importer.transform_to_schema(raw)

    assert [problem["index"] for problem in raw] == ["A"]
    assert len(problems) == 1
    problem = problems[0]
    assert problem.problem_id == "codeforces_1234_A"
    assert problem.difficulty == "easy"
    assert problem.tags == ["dynamic-programming"]
    assert problem.input_output_mode == "stdin_stdout"
    assert problem.public_test_cases[0].input == "1"
    assert problem.public_test_cases[0].expected_output == "2"
    assert problem.source_url.endswith("/1234/A")
    assert "An integer x." in problem.constraints
    assert "The answer." in problem.source_metadata["output_specification"]
    assert "The answer." not in problem.constraints


def test_rating_and_tag_filters_are_applied_before_detail_fetch():
    session = Mock()
    session.get.side_effect = [
        Response(
            {
                "status": "OK",
                "result": {
                    "problems": [
                        {
                            "contestId": 1,
                            "index": "A",
                            "name": "DP",
                            "rating": 1600,
                            "tags": ["dp"],
                        },
                        {
                            "contestId": 1,
                            "index": "B",
                            "name": "Math",
                            "rating": 1600,
                            "tags": ["math"],
                        },
                    ]
                },
            }
        ),
        Response(text=_statement()),
    ]
    importer = CodeforcesImporter(session=session, tags=["dp"], min_rating=1500, max_rating=1700)
    raw = importer.fetch_problems("codeforces-api")
    assert [item["index"] for item in raw] == ["A"]
    assert session.get.call_count == 2


def test_missing_statement_is_marked_for_manual_completion():
    importer = CodeforcesImporter()
    problem = importer.transform_to_schema(
        [
            {
                "contestId": 9,
                "index": "C",
                "name": "No Statement",
                "rating": 2300,
                "tags": ["graphs"],
                "_statement_error": "rate limited",
            }
        ]
    )[0]
    assert problem.needs_manual_completion is True
    assert problem.public_test_cases == []
    assert "rate limited" in problem.manual_completion_notes[0]


def test_difficulty_mapping_and_api_failures():
    assert CodeforcesImporter.map_difficulty(1400) == "easy"
    assert CodeforcesImporter.map_difficulty(1500) == "medium"
    assert CodeforcesImporter.map_difficulty(2200) == "hard"
    assert CodeforcesImporter.map_difficulty(None) == "medium"

    session = Mock()
    session.get.return_value = Response({"status": "FAILED", "comment": "limit"})
    importer = CodeforcesImporter(session=session)
    try:
        importer.fetch_problems("codeforces-api")
    except RuntimeError as exc:
        assert "limit" in str(exc)
    else:
        raise AssertionError("API failure must be surfaced")


def test_metadata_preview_applies_all_filters_and_does_not_fetch_statements():
    session = Mock()
    row = {"contestId": 12, "index": "A", "name": "DP", "rating": 1600, "tags": ["dp"]}
    session.get.return_value = Response(
        {
            "status": "OK",
            "result": {
                "problems": [
                    {**row, "index": "Z", "tags": ["math"]},
                    {**row, "index": "B", "tags": ["binary search"]},
                    {**row, "contestId": 13},
                    {**row, "index": "C", "rating": 1800},
                    {**row, "index": "D", "rating": None},
                    {**row, "index": "E", "type": "interactive"},
                    row,
                ]
            },
        }
    )
    importer = CodeforcesImporter(
        session=session,
        contest=12,
        min_rating=1500,
        max_rating=1700,
        tags=[" DP ", "binary search"],
        limit=2,
    )
    assert [row["index"] for row in importer.list_public_problems()] == ["A", "B"]
    assert session.get.call_count == 1


@pytest.mark.parametrize("contest,index", [(1, "../A"), ("1/../../", "A"), (True, "A")])
def test_statement_rejects_untrusted_path_before_request(contest, index):
    session = Mock()
    with pytest.raises(ValueError):
        CodeforcesImporter(session=session).fetch_statement(
            {"contestId": contest, "index": index}, strict=True
        )
    session.get.assert_not_called()


def test_web_statement_refuses_redirects_and_non_statement_content():
    session = Mock()
    importer = CodeforcesImporter(session=session, retries=0)
    row = {"contestId": 1, "index": "A"}
    for response in [Response(status_code=302), Response(text="<html>Challenge</html>")]:
        session.get.return_value = response
        with pytest.raises(ValueError):
            importer.fetch_statement(row, strict=True)
    assert session.get.call_args.kwargs["allow_redirects"] is False


def test_statement_keeps_every_sample_and_bounds_nested_specification_sections():
    content = """<div>Navigation</div><div class='problem-statement'>
      <p>Statement &lt; x</p><div class="input-specification"><p>Read x.</p></div>
      <div class="output-specification"><p>Print x.</p></div>
      <div class="sample-tests"><div class="sample-test">
        <div class="input"><pre><div class="test-example-line">1</div><div>2</div></pre></div>
        <div class="output"><pre>3</pre></div>
        <div class="input"><pre>4<br/>5</pre></div><div class="output"><pre>9</pre></div>
      </div></div><div class="note">Explanation after samples.</div></div><div>Footer</div>"""
    description, input_text, output_text, samples = CodeforcesImporter.parse_statement(content)
    assert "Navigation" not in description and "Footer" not in description
    assert "Statement < x" in description
    assert "Explanation after samples." in description
    assert input_text == "Read x."
    assert output_text == "Print x."
    assert samples == [("1\n2", "3"), ("4\n5", "9")]
