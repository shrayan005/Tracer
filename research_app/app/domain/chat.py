"""Questions over papers: answers, citations, the research agent's steps, chats and search hits."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


# ---------- Questions over papers (step 7.6b) ----------

class AnswerSentence(BaseModel):
    """What the LLM writes: one sentence, the excerpt it comes from, and the words that show it."""
    text: str = Field(description="one sentence of the answer")
    excerpt: str = Field(description="the id of the ONE excerpt this sentence comes from, e.g. 'E3'")
    quote: str = Field(description="words copied EXACTLY from that excerpt that support the sentence (max 30 words)")


class AgentDecision(BaseModel):
    """The research agent's next move (one LLM call): use a tool, or write the answer."""
    thought: str = Field(description="one short sentence for the user: what you will do next and why")
    action: Literal["search", "read_section", "list_papers", "answer"]
    query: str | None = Field(default=None, description="search: 2-8 words to look for")
    paper: int | None = Field(default=None, description="read_section, or search inside ONE paper: its number")
    section: str | None = Field(default=None, description="read_section: e.g. methods, results, discussion")


class AgentStepInfo(BaseModel):
    """One step of the research agent, as shown live and saved with the answer."""
    n: int
    thought: str
    action: Literal["search", "read_section", "list_papers", "answer", "check"]
    input: str | None = None         # the query, or "paper 2 · methods"
    result: str                      # "4 new passages from 3 papers", "2 of 5 sentences failed the check"


class AnswerDraft(BaseModel):
    sentences: list[AnswerSentence] = Field(default_factory=list, max_length=10)
    answered: bool = Field(description="false if the excerpts do not answer the question")
    missing: str | None = Field(default=None, description="what the excerpts do not cover, if anything")


class Citation(BaseModel):
    paper_id: int
    rank: int | None = None          # the paper's rank in the topic (opens it in the UI); None = an upload
    uploaded: bool = False           # the user's own uploaded PDF (no rank, not in the report's top list)
    filename: str | None = None      # for an upload: the file's name as the user uploaded it
    label: str                       # "(Brose et al., 2003)"
    section: str                     # "results", "abstract", ...
    quote: str
    chunk_id: int
    passage: str = ""               # the whole passage the quote is from (the UI highlights the quote in it)
    document_id: int | None = None   # the paper's stored file this user may open (None: none / not filled yet)
    pdf: bool = False                # True only if that file is a PDF this user may open (the PDF viewer)


class AnswerPart(BaseModel):
    text: str
    citation: Citation | None = None
    flags: list[str] = Field(default_factory=list)     # what code found wrong ("quote not found in the paper")


class Answer(BaseModel):
    """A CHECKED answer: every sentence points at a passage, and code checked its quote and numbers."""
    parts: list[AnswerPart] = Field(default_factory=list)
    answered: bool
    missing: str | None = None
    passages_searched: int = 0
    flags: list[str] = Field(default_factory=list)     # about the whole answer (e.g. papers not prepared)
    detail: Literal["short", "detailed", "agent"] = "short"   # how it was asked (the Ask box's answer setting)
    steps: list["AgentStepInfo"] = Field(default_factory=list)   # Agent answers: what it did, step by step


class ChatMessageInfo(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str
    answer: Answer | None = None
    created_at: datetime


class ChatInfo(BaseModel):
    id: int
    topic_id: int
    title: str
    created_at: datetime
    updated_at: datetime
    messages: list[ChatMessageInfo] = Field(default_factory=list)


class AskResult(BaseModel):
    chat_id: int
    question: ChatMessageInfo
    answer: ChatMessageInfo


class Readiness(BaseModel):
    """Is a topic ready for questions? (passages + embeddings, step 7.6a)"""
    papers: int
    prepared: int                    # papers with passages
    passages: int


class SearchHit(BaseModel):
    """A passage found by the Search page (no LLM)."""
    paper_id: int
    topic_id: int
    rank: int | None = None          # None = the user's uploaded PDF (opens the topic's Uploads tab)
    uploaded: bool = False
    label: str
    title: str
    section: str
    snippet: str                     # matched words wrapped in \u0002 ... \u0003
