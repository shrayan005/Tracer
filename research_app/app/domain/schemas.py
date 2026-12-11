"""Shared data shapes (Pydantic) that move between layers.

The models live in one module per area (app/domain/llm.py, papers.py, reports.py, ...); this module
re-exports them all, so `from app.domain.schemas import X` keeps working."""

from app.domain.llm import (  # noqa: F401
    LlmResult, LlmCallRecord, JobStepUsage, LlmTrace, JobDetails,
)
from app.domain.health import (  # noqa: F401
    ComponentHealth, HealthReport, ProviderStatus,
)
from app.domain.papers import (  # noqa: F401
    CitationLink, CitationLinks,
    PaperRecord, FoundBy, Candidate, ResearchPlan, DiscoveryResult, StudyType, PaperScreening,
    ScreeningBatch, TrustLabel, FieldFamily, TrustAssessment, Finding, PaperSummary, SummarizedPaper,
    CriterionKind, CriterionAnswer, Criterion, ScreeningCriteria, CriteriaScreening, CriteriaScreeningBatch,
)
from app.domain.fulltext import (  # noqa: F401
    FullTextLink, FoundLinks, FetchResult, UploadMetadata, UploadInfo, ExtractionResult, PaperDocument, LocateRequest,
    PdfMatch, PdfLocation,
)
from app.domain.analysis import (  # noqa: F401
    Direction, FactValue, Claim, Fact, Appraisal, PaperAnalysis, AnalyzedPaper, NO_RESULT, ReadClaim,
    PaperReading, BatchedReading, ReadingBatch, Stance, Relation, GroupMember, ClaimGroup, Connections,
    ConnectionMember, Connection,
    GapWriteUp, SynthesisAnswer, SharedLimitation, EvidenceGaps,
)
from app.domain.ideas import (  # noqa: F401
    EvidenceKind, IdeaKind, IdeaDesign, EvidenceItem, IdeaDraft, IdeaDrafts, SimilarWork, GuideStep, SampleSize,
    IdeaGuide, ResearchIdea, TopicIdeas,
)
from app.domain.reports import (  # noqa: F401
    ReportPaper, ResearchReport, SectionInfo, DocumentInfo, PaperDetail, TopicSummary,
)
from app.domain.chat import (  # noqa: F401
    AnswerSentence, AgentDecision, AgentStepInfo, AnswerDraft, Citation, AnswerPart, Answer, ChatMessageInfo,
    ChatInfo, AskResult, Readiness, SearchHit,
)
from app.domain.users import (  # noqa: F401
    UserInfo, AuthProviders, CodeChallenge, Notice, GoogleIdentity, ProviderUsage, UsageInfo, ConnectedApp,
)
from app.domain.jobs import (  # noqa: F401
    JobKind, JobStatus, JobProgress, JobInfo, TimelineSpan, TimeShare, TimelineSummary, JobTimeline,
)
from app.domain.admin import (  # noqa: F401
    AdminMe, AdminUser, AdminUserUpdate, AdminJob, AdminUserDetail, DayUsage, Budget, PurposeSpend, AdminOverview,
    AdminActionInfo, UnblockRequest, ActionCost, ActionCosts, StepShare,
)
from app.domain.drafts import (  # noqa: F401
    DraftType, DraftAudience, DraftLength, DraftDepth, CitationStyle, DraftStatus, DraftBrief,
    PerspectiveQuestion, OutlineSection, DraftOutline, DraftPart, DraftSection, DraftStats, DraftInfo,
    DraftSummary, DraftSupport, ReviseInstruction, DraftRevision,
)
