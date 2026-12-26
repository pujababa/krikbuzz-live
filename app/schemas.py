from datetime import datetime
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# --- Auth ---
class SignupRequest(BaseModel):
    username: str | None = Field(default=None, min_length=3, max_length=50, pattern=r"^[a-zA-Z0-9_.-]+$")
    name: str | None = Field(default=None, min_length=2, max_length=80)
    email: str = Field(..., min_length=5, max_length=120)
    password: str = Field(..., min_length=6, max_length=128)
    role: Literal["fan"] = "fan"

    @model_validator(mode="after")
    def ensure_username_from_name(self) -> "SignupRequest":
        if self.username:
            return self
        if self.name and self.name.strip():
            derived = re.sub(r"[^a-zA-Z0-9_.-]+", "_", self.name.strip()).strip("_")
            if len(derived) >= 3:
                self.username = derived[:50]
                return self
        raise ValueError("username (3-50 chars: letters, numbers, _, ., -) or valid name is required")

    @field_validator("email")
    @classmethod
    def validate_email_format(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if not EMAIL_REGEX.match(cleaned):
            raise ValueError("Please enter a valid email address")
        return cleaned


class LoginRequest(BaseModel):
    username: str | None = Field(default=None, min_length=1, max_length=120)
    email: str | None = Field(default=None, min_length=1, max_length=120)
    password: str = Field(..., min_length=1, max_length=128)

    @model_validator(mode="after")
    def ensure_identifier(self) -> "LoginRequest":
        ident = (self.username or self.email or "").strip()
        if not ident:
            raise ValueError("username or email is required")
        self.username = ident
        return self


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    email: str
    role: str
    avatar_url: str | None = None
    bio: str | None = None
    is_active: bool = True
    created_at: datetime


class AuthResponse(BaseModel):
    token: str
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


# --- Balls & Scoreboard ---
class BallEvent(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    type: str = "ball"
    id: int
    match_id: str
    seq: int
    innings: int
    over_number: int
    ball_in_over: int
    over_display: str
    striker: str
    non_striker: str
    bowler: str
    runs_off_bat: int
    extras: int
    extra_type: str | None = None
    total_runs_on_ball: int = 0
    is_legal: bool
    is_wicket: bool
    wicket_type: str | None = None
    dismissed_player: str | None = None
    commentary: str
    ai_commentary: str | None = None
    created_at: datetime


class BallsResponse(BaseModel):
    balls: list[BallEvent]


class BatterStat(BaseModel):
    name: str
    runs: int
    balls: int
    fours: int
    sixes: int
    strike_rate: float
    is_out: bool
    dismissal: str | None = None
    on_strike: bool = False


class BowlerStat(BaseModel):
    name: str
    overs: str
    maidens: int
    runs: int
    wickets: int
    economy: float
    wides: int
    noballs: int


class MatchSummary(BaseModel):
    id: str
    title: str
    format: str
    venue: str
    status: str
    team_a: str
    team_a_short: str
    team_b: str
    team_b_short: str
    batting_team: str
    bowling_team: str
    total_overs: int
    current_innings: int
    target: int | None = None
    runs: int
    wickets: int
    overs: str
    legal_balls: int
    current_over_number: int
    current_over_started: bool
    run_rate: float
    required_run_rate: float | None = None
    extras_total: int
    last_seq: int
    simulator_running: bool = False


class MatchDetail(MatchSummary):
    batters: list[BatterStat]
    bowlers: list[BowlerStat]
    recent_balls: list[BallEvent]


# --- Predictions & Leaderboard ---
PredictionBucket = Literal["0-5", "6-10", "11-15", "16+", "11+"]


class PredictionCreate(BaseModel):
    innings: int | None = Field(default=None, ge=1, le=2)
    over_number: int = Field(..., ge=1, le=50)
    bucket: PredictionBucket


class PredictionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    match_id: str
    user_id: int
    innings: int = 1
    over_number: int
    bucket: str
    points_awarded: int | None = None
    actual_runs: int | None = None
    created_at: datetime


class LeaderboardEntry(BaseModel):
    rank: int
    user_id: int
    username: str
    total_points: int
    predictions_count: int
    exact_hits: int
    adjacent_hits: int


# --- Chat ---
class ChatCreate(BaseModel):
    message: str = Field(..., min_length=1, max_length=500)


class ChatMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    match_id: str
    user_id: int
    username: str
    message: str
    created_at: datetime


# --- Ask the Match ---
class AskRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=500)


class AskResponse(BaseModel):
    answer: str
    grounded: bool = True
    answered: bool = True
    source: str = "match_data"
    snapshot_seq: int | None = None
    snapshot_at: str | None = None


class AISummaryResponse(BaseModel):
    match_id: str
    innings: int | None = None
    summary: str
    highlights: list[str]
    match_situation: str
    key_insights: list[str]
    source: str = "match_data"
    grounded: bool = True


class AIPlayerAnalysisRequest(BaseModel):
    player_name: str = Field(..., min_length=1, max_length=80)
    role: Literal["auto", "batter", "bowler"] = "auto"


class AIPlayerAnalysisResponse(BaseModel):
    match_id: str
    player_name: str
    role: str
    batting: BatterStat | None = None
    bowling: BowlerStat | None = None
    analysis: str
    source: str = "match_data"
    grounded: bool = True


# --- Admin Simulation ---
class SimulateRequest(BaseModel):
    action: Literal["start", "stop", "step", "custom", "reset"] = "step"
    interval_seconds: float = Field(default=3.0, ge=0.5, le=30.0)
    runs_off_bat: int = Field(default=0, ge=0, le=6)
    extra_type: Literal["wide", "noball", "bye", "legbye"] | None = None
    extras: int = Field(default=0, ge=0, le=5)
    is_wicket: bool = False
    wicket_type: str | None = None
    commentary: str | None = None


class SimulateResponse(BaseModel):
    status: str
    simulator_running: bool
    ball: BallEvent | None = None
    match: MatchSummary


# --- Advanced Cricket Analytics ---
class OverProgressionPoint(BaseModel):
    over_number: int
    runs: int
    cumulative_runs: int
    wickets: int
    cumulative_wickets: int
    crr: float
    rrr: float | None = None


class PartnershipStat(BaseModel):
    wicket_number: int
    batters: list[str]
    runs: int
    balls: int
    start_over: str
    end_over: str
    active: bool


class FallOfWicket(BaseModel):
    wicket_number: int
    score: str
    runs: int
    over: str
    player: str
    dismissal: str


class WinProbability(BaseModel):
    batting_team: str
    bowling_team: str
    batting_win_pct: float
    bowling_win_pct: float
    basis: str
    methodology: str = "Deterministic estimate from CRR, RRR/par pace, and wickets in hand"
    is_estimate: bool = True


class WinProbPoint(BaseModel):
    over_number: int
    batting_win_pct: float
    bowling_win_pct: float


class MomentumPoint(BaseModel):
    over_number: int
    runs: int
    wickets: int
    momentum_delta: float


class MomentumAnalysis(BaseModel):
    recent_balls_count: int
    recent_runs: int
    recent_run_rate: float
    baseline_run_rate: float
    momentum_score: float
    trend: Literal["surging", "steady", "stalling"]
    series: list[MomentumPoint]


class ChasePressureIndex(BaseModel):
    target: int
    runs_needed: int
    balls_remaining: int
    required_run_rate: float
    current_run_rate: float
    pressure_index: float
    pressure_level: Literal["Low", "Moderate", "High", "Extreme"]
    explanation: str


class TurningPoint(BaseModel):
    seq: int
    over: str
    event_type: str
    impact_score: float
    description: str


class WicketImpact(BaseModel):
    wicket_number: int
    player: str
    runs_scored: int
    balls_faced: int
    over: str
    impact_score: float
    dismissal: str


class RunDistribution(BaseModel):
    dots: int = 0
    ones: int = 0
    twos: int = 0
    threes: int = 0
    fours: int = 0
    sixes: int = 0
    extras_runs: int = 0
    boundary_pct: float = 0.0


# --- Fan Profile, Badges, Favourites & Global Leaderboard ---
class BadgeResponse(BaseModel):
    code: str
    name: str
    description: str


class ProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    avatar_url: str | None = Field(default=None, max_length=255)
    bio: str | None = Field(default=None, max_length=240)


class UserProfileResponse(UserResponse):
    total_points: int = 0
    predictions_count: int = 0
    exact_hits: int = 0
    adjacent_hits: int = 0
    badges: list[BadgeResponse] = []


class GlobalLeaderboardResponse(BaseModel):
    items: list[LeaderboardEntry]
    total: int
    limit: int
    offset: int


class FavouriteResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    match_id: str
    created_at: datetime


# --- Admin Management ---
class MatchCreateRequest(BaseModel):
    id: str = Field(..., min_length=2, max_length=50, pattern=r"^[a-zA-Z0-9_-]+$")
    title: str = Field(..., min_length=3, max_length=160)
    format: str = Field(default="T20", min_length=2, max_length=20)
    venue: str = Field(..., min_length=2, max_length=160)
    status: Literal["upcoming", "live", "completed"] = "live"
    team_a: str = Field(..., min_length=2, max_length=80)
    team_a_short: str = Field(..., min_length=2, max_length=10)
    team_b: str = Field(..., min_length=2, max_length=80)
    team_b_short: str = Field(..., min_length=2, max_length=10)
    batting_team: str = Field(..., min_length=2, max_length=80)
    bowling_team: str = Field(..., min_length=2, max_length=80)
    total_overs: int = Field(default=20, ge=1, le=50)


class MatchUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=160)
    venue: str | None = Field(default=None, min_length=2, max_length=160)
    status: Literal["upcoming", "live", "completed"] | None = None
    batting_team: str | None = Field(default=None, min_length=2, max_length=80)
    bowling_team: str | None = Field(default=None, min_length=2, max_length=80)
    current_innings: int | None = Field(default=None, ge=1, le=2)
    target: int | None = Field(default=None, ge=1)
    total_overs: int | None = Field(default=None, ge=1, le=50)


class AdminUserUpdateRequest(BaseModel):
    is_active: bool | None = None
    role: Literal["fan", "admin"] | None = None


class AdminStatsResponse(BaseModel):
    active_ws_connections: int
    ws_total_broadcasts: int = 0
    ws_dropped_events: int = 0
    ws_avg_broadcast_ms: float = 0.0
    total_users: int
    active_users: int
    total_matches: int
    total_balls: int
    total_predictions: int
    total_chat_messages: int
    running_simulators: list[str]
    prediction_accuracy_pct: float
    moderation_actions_count: int


class InningsScorecard(BaseModel):
    innings: int
    batting_team: str
    bowling_team: str
    runs: int
    wickets: int
    overs: str
    legal_balls: int
    run_rate: float
    required_run_rate: float | None = None
    extras_total: int
    batters: list[BatterStat]
    bowlers: list[BowlerStat]


class MatchAnalytics(BaseModel):
    match_id: str
    available_innings: list[int]
    selected_innings: int
    innings_scorecard: InningsScorecard
    over_progression: list[OverProgressionPoint]
    worm_innings: dict[int, list[OverProgressionPoint]] = {}
    partnerships: list[PartnershipStat]
    fall_of_wickets: list[FallOfWicket]
    win_probability: WinProbability
    win_prob_timeline: list[WinProbPoint] = []
    momentum: MomentumAnalysis | None = None
    chase_pressure: ChasePressureIndex | None = None
    turning_points: list[TurningPoint] = []
    wicket_impacts: list[WicketImpact] = []
    run_distribution: RunDistribution | None = None
    shot_data_available: bool = False


class AITacticalResponse(BaseModel):
    match_id: str
    situation_analysis: str
    tactical_recommendations: list[str]
    turning_point_explanation: str
    post_match_report: str | None = None
    source: str = "match_data"
    grounded: bool = True


class AIPlayerCompareRequest(BaseModel):
    player_a: str = Field(..., min_length=1, max_length=80)
    player_b: str = Field(..., min_length=1, max_length=80)


class AIPlayerCompareResponse(BaseModel):
    match_id: str
    player_a: str
    player_b: str
    comparison: str
    source: str = "match_data"
    grounded: bool = True


# --- Krikbuzz Match Intelligence Lab ---
class ReplayTimelinePoint(BaseModel):
    seq: int
    innings: int
    over_number: int
    over_display: str
    label: str
    is_wicket: bool
    runs_on_ball: int


class ReplaySnapshotResponse(BaseModel):
    match_id: str
    selected_innings: int
    available_innings: list[int]
    current_seq: int
    min_seq: int
    max_seq: int
    total_deliveries_in_innings: int
    is_replay: bool = True
    state: MatchDetail
    timeline: list[ReplayTimelinePoint]


class WhatIfRequest(BaseModel):
    base_seq: int | None = Field(default=None, ge=0)
    hypothetical_runs: int = Field(default=12, ge=-50, le=200)
    hypothetical_wickets: int = Field(default=0, ge=0, le=10)
    hypothetical_overs: float = Field(default=1.0, ge=0.0, le=20.0)
    override_seq: int | None = Field(default=None, ge=1)
    override_outcome: Literal["0", "1", "2", "3", "4", "6", "wicket"] | None = None


class WhatIfScenarioState(BaseModel):
    runs: int
    wickets: int
    overs: str
    run_rate: float
    runs_needed: int | None = None
    required_run_rate: float | None = None
    batting_win_pct: float
    bowling_win_pct: float


class WhatIfResponse(BaseModel):
    match_id: str
    base_seq: int
    is_simulated: bool = True
    actual: WhatIfScenarioState
    simulated: WhatIfScenarioState
    assumptions: list[str]


class PlayerBattleStat(BaseModel):
    batter: str
    bowler: str
    balls: int
    runs: int
    dots: int
    fours: int
    sixes: int
    wickets: int
    strike_rate: float
    bowler_economy: float


class PlayerBattlesResponse(BaseModel):
    match_id: str
    selected_innings: int
    available_innings: list[int]
    battles: list[PlayerBattleStat]
    batters: list[str]
    bowlers: list[str]
    scope: Literal["match", "historical"] = "match"
    sample_matches_count: int = 1
    historical_available: bool = False
    historical_note: str = "Historical cross-match records are not stored; displaying persisted deliveries from this match only."


class PlayerTrendMatchPoint(BaseModel):
    match_id: str
    match_title: str
    innings: int
    bat_runs: int
    bat_balls: int
    bat_strike_rate: float
    bowl_overs: str
    bowl_runs: int
    bowl_wickets: int
    bowl_economy: float


class HistoricalPlayerIntelligenceResponse(BaseModel):
    player_name: str
    matches_played: int
    innings_count: int
    total_bat_runs: int
    total_bat_balls: int
    career_strike_rate: float
    total_bowl_wickets: int
    total_bowl_runs: int
    career_economy: float
    consistency_std_dev: float | None = None
    consistency_label: str
    sample_size_label: str
    data_coverage_label: str
    match_trends: list[PlayerTrendMatchPoint]


class AIMatchReportResponse(BaseModel):
    match_id: str
    title: str
    score_line: str
    summary: str
    turning_points: list[str]
    top_performers: list[str]
    tactical_observations: list[str]
    source: str = "match_data"
    grounded: bool = True


class SystemCommandCenterResponse(BaseModel):
    api_health: str
    database_connected: bool
    database_latency_ms: float
    redis_configured: bool
    redis_connected: bool
    redis_mode: str
    redis_reconnect_attempts: int = 0
    redis_last_error: str | None = None
    active_ws_connections: int
    ws_total_broadcasts: int
    ws_dropped_events: int
    ws_avg_broadcast_ms: float
    running_simulators: list[str]
    background_tasks_count: int
    recent_errors: list[str]
