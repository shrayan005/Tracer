"""Tracer as an MCP server: the tools as an agent sees them (schemas, descriptions) and calls them, through a
real in-process MCP client. Fake services: no database, no LLM."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from mcp import Client

from app import mcp_server
from app.domain.errors import ConflictError, NotFoundError
from app.domain.schemas import Answer, AnswerPart, Citation, JobInfo, JobProgress
from app.integrations.llm.run_context import current_user_id
from app.mcp_server import Services, build_server, cut, describe_answer

NOW = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)


def job(status="running", progress=("planning and searching...",), **extra) -> JobInfo:
    return JobInfo(id=2606, kind="research", params={"topic": "caffeine and cycling"}, status=status,
                   progress=[JobProgress(at="2026-12-01T06:00:00", message=m) for m in progress],
                   created_at=NOW, **extra)


class FakeJobs:
    def __init__(self, states):
        self.states, self.submitted = list(states), []

    async def submit(self, kind, params, user_id):
        if any(p["topic"] == params["topic"] for _, p, _ in self.submitted):
            raise ConflictError("you already have a research running: wait for it to finish")
        self.submitted.append((kind, params, user_id))
        return job(status="queued", progress=())

    async def get(self, job_id, user_id):
        if job_id != 2606:
            raise NotFoundError(f"job {job_id} does not exist")
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]


class FakeResearch:
    async def topics(self, user_id, limit):
        return [SimpleNamespace(id=9196, query="caffeine and cycling", papers=10, created_at=NOW, has_results=True)]

    async def load(self, topic_id, user_id):
        if topic_id != 9196:
            raise NotFoundError(f"topic {topic_id} does not exist")
        return SimpleNamespace(topic_id=topic_id, ideas=None)


ANSWER = Answer(answered=True, parts=[
    AnswerPart(text="Caffeine improved time-trial performance by about 3%.",
               citation=Citation(paper_id=1, label="(Smith et al., 2020)", section="results",
                                 quote="performance improved by 3.1%", chunk_id=7)),
    AnswerPart(text="The effect was smaller in women.", flags=["quote not found in the paper"]),
])


class FakeAsking:
    def __init__(self, prepared=5):
        self.prepared, self.asked = prepared, []

    async def readiness(self, topic_id, user_id):
        return SimpleNamespace(papers=10, prepared=self.prepared, passages=40)

    async def ask(self, topic_id, user_id, question, detail="short"):
        self.asked.append((topic_id, question, detail, current_user_id()))
        return SimpleNamespace(chat_id=77, answer=SimpleNamespace(answer=ANSWER))

    async def search(self, user_id, query, topic_id=None, k=10):
        return [SimpleNamespace(label="(Smith et al., 2020)", topic_id=9196, section="results",
                                title="Caffeine and the 40 km time trial",
                                snippet="time trial \u0002performance\u0003 improved")]


def services(states=(None,), prepared=5):
    async def user_id():
        return 1
    return Services(jobs=FakeJobs([s or job() for s in states]), research=FakeResearch(),
                    asking=FakeAsking(prepared), user_id=user_id, render_report=lambda r: "# Report\n" + "x" * 50_000)


async def call(client, name, **arguments):
    result = await client.call_tool(name, arguments)
    return result.isError if hasattr(result, "isError") else result.is_error, result.content[0].text


@pytest.fixture(autouse=True)
def fast_polling(monkeypatch):
    monkeypatch.setattr(mcp_server, "POLL_S", 0.01)


async def test_the_agent_sees_seven_tools_with_schemas_and_hints():
    async with Client(build_server(services())) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {"list_topics", "start_research", "job_status", "get_report", "get_research_ideas", "ask",
                          "search_passages"}
    assert tools["get_research_ideas"].annotations.read_only_hint is True
    schema = tools["start_research"].input_schema if hasattr(tools["start_research"], "input_schema") \
        else tools["start_research"].inputSchema
    assert schema["properties"]["papers"]["enum"] == [5, 10, 15, 20]
    assert schema["properties"]["topic"]["minLength"] == 3 and schema["required"] == ["topic"]
    assert "job id AT ONCE" in tools["start_research"].description
    annotations = tools["list_topics"].annotations
    assert annotations.read_only_hint is True


async def test_without_the_llm_tools_the_agent_cannot_spend_tokens():
    s = services()
    async with Client(build_server(s, research_tool=False, ask_tool=False)) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert tools == {"list_topics", "job_status", "get_report", "get_research_ideas", "search_passages"}
        error, text = await call(client, "start_research", topic="caffeine and cycling")
        assert error and "start_research" in text                  # unknown tool, nothing submitted
        _, text = await call(client, "list_topics")
        assert "ask(" not in text and "search_passages(query, topic_id)" in text
    assert s.jobs.submitted == []


def test_the_instructions_only_name_the_tools_offered():
    assert "start_research" not in mcp_server.server_instructions(False, False)
    assert "ask(" not in mcp_server.server_instructions(False, False)
    only_ask = mcp_server.server_instructions(False, True)
    assert "ask(topic_id, question)" in only_ask and "start_research" not in only_ask
    assert mcp_server.server_instructions(True, True) == mcp_server.INSTRUCTIONS


async def test_list_topics_and_the_report_with_a_cut():
    async with Client(build_server(services())) as client:
        error, text = await call(client, "list_topics")
        assert not error and "topic 9196: caffeine and cycling · 10 papers" in text
        error, text = await call(client, "get_report", topic_id=9196, max_chars=2000)
        assert text.startswith("# Report") and "[... cut: " in text
        error, text = await call(client, "get_report", topic_id=1)
        assert error and "topic 1 does not exist" in text          # our own message reaches the agent
        error, text = await call(client, "get_research_ideas", topic_id=9196)
        assert error and "no research ideas yet" in text and "Ideas tab" in text


async def test_start_research_returns_a_job_at_once_and_refuses_a_second():
    s = services()
    async with Client(build_server(s)) as client:
        error, text = await call(client, "start_research", topic="caffeine and cycling", papers=5)
        assert not error and "Started job 2606" in text and "job_status(2606, wait_seconds=60)" in text
        assert s.jobs.submitted == [("research", {"topic": "caffeine and cycling", "papers": 5}, 1)]
        error, text = await call(client, "start_research", topic="caffeine and cycling")
        assert error and "already have a research running" in text
        error, _ = await call(client, "start_research", topic="hi")    # too short: the schema refuses it
        assert error


async def test_job_status_waits_for_the_end_and_says_what_to_call_next():
    states = [job(), job(progress=("planning and searching...", "screening papers 1-20...")),
              job(status="done", topic_id=9196, started_at=NOW, finished_at=NOW.replace(minute=1),
                  progress=("planning and searching...", "screening papers 1-20...", "saved"))]
    progress = []

    async def on_progress(value, total, message):
        progress.append(message)
    async with Client(build_server(services(states))) as client:
        result = await client.call_tool("job_status", {"job_id": 2606, "wait_seconds": 5},
                                        progress_callback=on_progress)
    text = result.content[0].text
    assert "DONE after 60s" in text and "Result: topic 9196. Next: get_report(9196)" in text
    assert progress == ["screening papers 1-20...", "saved"]       # each new step while the call was open


async def test_job_status_without_waiting_and_for_a_missing_job():
    async with Client(build_server(services())) as client:
        error, text = await call(client, "job_status", job_id=2606)
        assert not error and "RUNNING" in text and "job_status(2606, wait_seconds=60)" in text
        error, text = await call(client, "job_status", job_id=5)
        assert error and "job 5 does not exist" in text


async def test_ask_cites_checked_quotes_and_counts_toward_the_users_budget():
    s = services()
    async with Client(build_server(s)) as client:
        error, text = await call(client, "ask", topic_id=9196, question="does caffeine help cyclists?")
    assert not error
    assert "Caffeine improved time-trial performance by about 3%. [1]" in text
    assert '[1] (Smith et al., 2020), results: "performance improved by 3.1%"' in text
    assert "(warning: quote not found in the paper)" in text
    assert s.asking.asked == [(9196, "does caffeine help cyclists?", "short", 1)]   # user_scope: user 1's budget


async def test_ask_on_an_unprepared_topic_says_why_instead_of_answering():
    s = services(prepared=0)
    async with Client(build_server(s)) as client:
        error, text = await call(client, "ask", topic_id=9196, question="does caffeine help?")
    assert error and "not prepared for questions yet" in text and s.asking.asked == []


async def test_search_passages_marks_the_matched_words():
    async with Client(build_server(services())) as client:
        error, text = await call(client, "search_passages", query="performance")
    assert "[1] (Smith et al., 2020) · topic 9196 · results" in text and "**performance**" in text


async def test_the_report_is_also_a_resource():
    async with Client(build_server(services())) as client:
        result = await client.read_resource("tracer://topics/9196/report")
    assert result.contents[0].text.startswith("# Report")


def test_text_helpers():
    assert cut("abc", 10) == "abc"
    assert describe_answer(Answer(answered=False, missing="no paper measured women"), 1) == \
        "The papers don't answer this. no paper measured women"
