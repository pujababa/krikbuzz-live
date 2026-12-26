import asyncio
import json
import re
import httpx

from app.config import get_settings
from app.database import SessionLocal
from app.models import Ball
from app.schemas import (
    AIMatchReportResponse,
    AIPlayerAnalysisResponse,
    AIPlayerCompareResponse,
    AISummaryResponse,
    AITacticalResponse,
    AskResponse,
    BatterStat,
    BowlerStat,
    MatchAnalytics,
    MatchDetail,
)
from app.services.ws_manager import ws_manager

ABUSIVE_PATTERNS = [
    r"\bfuck\b",
    r"\bshit\b",
    r"\bbitch\b",
    r"\basshole\b",
    r"\bbastard\b",
    r"\bidiot\b",
    r"\bmoron\b",
    r"\bstupid\b",
    r"\bkill yourself\b",
    r"\bkys\b",
    r"\btrash\b",
    r"\bslut\b",
    r"\bwhore\b",
    r"\bcunt\b",
    r"\bdick\b",
    r"\bnigger\b",
    r"\bfaggot\b",
    r"\bhate you\b",
    r"\bdie\b",
]
_COMPILED_ABUSIVE = [re.compile(pat, re.IGNORECASE) for pat in ABUSIVE_PATTERNS]

UNANSWERABLE_TOPICS = (
    "weather",
    "rain",
    "temperature",
    "toss",
    "pitch",
    "umpire",
    "crowd",
    "ticket",
    "career",
    "ranking",
    "world cup",
    "who will win",
    "predict the winner",
    "captain",
    "coach",
)


def _has_keyword(text: str, keywords: tuple[str, ...]) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(k)}(?!\w)", text, re.IGNORECASE) for k in keywords)


async def _call_gemini(
    prompt: str,
    system_instruction: str = "",
    timeout: float = 8.0,
    max_tokens: int = 350,
    json_mode: bool = False,
    max_retries: int = 1,
) -> str | None:
    settings = get_settings()
    if not settings.gemini_api_key:
        return None

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.gemini_model}:generateContent?key={settings.gemini_api_key}"
    )
    gen_config: dict = {"temperature": 0.25, "maxOutputTokens": max_tokens}
    if json_mode:
        gen_config["responseMimeType"] = "application/json"

    body: dict = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": gen_config,
    }
    if system_instruction:
        body["systemInstruction"] = {"parts": [{"text": system_instruction}]}

    for attempt in range(max_retries + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(url, json=body)
                if resp.status_code == 200:
                    data = resp.json()
                    candidates = data.get("candidates", [])
                    if not candidates:
                        return None
                    parts = candidates[0].get("content", {}).get("parts", [])
                    text = "".join(p.get("text", "") for p in parts).strip()
                    return text or None
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                    await asyncio.sleep(0.4)
                    continue
                return None
        except (httpx.TimeoutException, httpx.TransportError):
            if attempt < max_retries:
                await asyncio.sleep(0.4)
                continue
            return None
        except Exception:
            return None
    return None


async def moderate_chat_message(message: str) -> tuple[bool, str]:
    cleaned = message.strip()
    if not cleaned:
        return False, "Message cannot be empty."

    for pattern in _COMPILED_ABUSIVE:
        if pattern.search(cleaned):
            return False, "Message blocked by moderation: abusive or disrespectful language is not allowed."

    settings = get_settings()
    if settings.gemini_api_key:
        verdict = await _call_gemini(
            prompt=f'Classify this live cricket fan chat message for abuse, hate speech, harassment, or profanity.\nMessage: "{cleaned}"\nReply with exactly ALLOW or BLOCK.',
            system_instruction="You are a strict sports chat moderator. Reply only ALLOW or BLOCK.",
            timeout=5.0,
            max_tokens=20,
        )
        if verdict and verdict.upper().startswith("BLOCK"):
            return False, "Message blocked by AI moderation: violates community guidelines."

    return True, "ok"


def _build_fallback_ai_commentary(ball: Ball) -> str:
    if ball.is_wicket:
        return (
            f"AI Insight: Massive breakthrough for {ball.bowler}! "
            f"{ball.dismissed_player or ball.striker} departs ({ball.wicket_type or 'out'}), "
            f"shifting momentum at {ball.over_display}."
        )
    if ball.extra_type == "wide":
        return f"AI Insight: Pressure telling on {ball.bowler} — strays off target for a wide."
    if ball.extra_type == "noball":
        return f"AI Insight: Costly overstep by {ball.bowler}! Free hit coming up for {ball.striker}."
    if ball.runs_off_bat == 6:
        return f"AI Insight: Clean bat swing from {ball.striker}! Dispatched {ball.bowler} into the stands for maximum."
    if ball.runs_off_bat == 4:
        return f"AI Insight: Precision timing by {ball.striker} — pierces the infield off {ball.bowler} for four."
    if ball.runs_off_bat == 0:
        return f"AI Insight: Tight discipline from {ball.bowler}, cramping {ball.striker} for room."
    return f"AI Insight: Smart strike rotation from {ball.striker}, keeping the scoreboard ticking."


async def generate_ai_commentary_task(ball_id: int, match_id: str) -> None:
    db = SessionLocal()
    try:
        ball = db.get(Ball, ball_id)
        if ball is None:
            return

        prompt = (
            f"Write 1 energetic, concise broadcast commentary sentence (max 28 words) using ONLY this delivery data:\n"
            f"Over: {ball.over_display}, Bowler: {ball.bowler}, Striker: {ball.striker}, "
            f"Runs off bat: {ball.runs_off_bat}, Extras: {ball.extras} ({ball.extra_type or 'none'}), "
            f"Wicket: {ball.is_wicket} ({ball.wicket_type or 'none'}), Base note: {ball.commentary}"
        )
        try:
            ai_text = await _call_gemini(
                prompt=prompt,
                system_instruction="You are an expert live cricket TV commentator. Use only the provided ball data. Never invent other stats.",
                timeout=6.0,
                max_tokens=100,
            )
        except Exception:
            ai_text = None
        if not ai_text:
            ai_text = _build_fallback_ai_commentary(ball)

        ball.ai_commentary = ai_text
        db.commit()

        await ws_manager.broadcast(
            match_id,
            {
                "type": "commentary_update",
                "match_id": match_id,
                "ball_id": ball.id,
                "seq": ball.seq,
                "ai_commentary": ai_text,
            },
        )
    finally:
        db.close()


def _format_match_context(detail: MatchDetail, analytics: MatchAnalytics, balls: list[Ball]) -> str:
    batters_lines = [
        f"- {b.name}: {b.runs} ({b.balls}b, 4s:{b.fours}, 6s:{b.sixes}, SR:{b.strike_rate})"
        + (" [OUT: " + (b.dismissal or "") + "]" if b.is_out else (" *" if b.on_strike else ""))
        for b in detail.batters
    ]
    bowlers_lines = [
        f"- {bw.name}: {bw.overs} ov, {bw.maidens}M, {bw.runs}R, {bw.wickets}W, Econ:{bw.economy}, WD:{bw.wides}, NB:{bw.noballs}"
        for bw in detail.bowlers
    ]
    partnership_lines = [
        f"- Wicket {p.wicket_number} ({' & '.join(p.batters)}): {p.runs} runs off {p.balls} balls ({'active' if p.active else 'ended'})"
        for p in analytics.partnerships
    ]
    fow_lines = [
        f"- {f.score} ({f.over} ov): {f.player} ({f.dismissal})"
        for f in analytics.fall_of_wickets
    ]
    recent_lines = [
        f"seq {b.seq} ({b.over_display}): {b.bowler} to {b.striker} -> {b.runs_off_bat + b.extras} runs"
        + (f" [{b.extra_type}]" if b.extra_type else "")
        + (f" [WICKET: {b.wicket_type}]" if b.is_wicket else "")
        for b in balls[-12:]
    ]
    return (
        f"Match: {detail.title} ({detail.format}) at {detail.venue}\n"
        f"Status: {detail.status} | Innings: {detail.current_innings} | Batting: {detail.batting_team} | Bowling: {detail.bowling_team}\n"
        f"Score: {detail.runs}/{detail.wickets} in {detail.overs} overs (RR: {detail.run_rate}, Extras: {detail.extras_total}"
        + (f", Target: {detail.target}, RRR: {detail.required_run_rate}" if detail.target else "")
        + ")\n"
        f"Win Probability: {analytics.win_probability.batting_team} {analytics.win_probability.batting_win_pct}% vs "
        f"{analytics.win_probability.bowling_team} {analytics.win_probability.bowling_win_pct}% ({analytics.win_probability.basis})\n"
        f"Batters:\n" + ("\n".join(batters_lines) if batters_lines else "None yet") + "\n"
        f"Bowlers:\n" + ("\n".join(bowlers_lines) if bowlers_lines else "None yet") + "\n"
        f"Partnerships:\n" + ("\n".join(partnership_lines) if partnership_lines else "None yet") + "\n"
        f"Fall of Wickets:\n" + ("\n".join(fow_lines) if fow_lines else "None yet") + "\n"
        f"Recent Balls:\n" + ("\n".join(recent_lines) if recent_lines else "No balls bowled yet")
    )


def _fallback_match_summary(detail: MatchDetail, analytics: MatchAnalytics, balls: list[Ball]) -> AISummaryResponse:
    if not balls:
        return AISummaryResponse(
            match_id=detail.id,
            summary=f"{detail.title} at {detail.venue} is {detail.status}, with 0/0 in 0.0 overs.",
            highlights=[
                f"Match scheduled at {detail.venue} ({detail.format} format, {detail.total_overs} overs).",
                f"{detail.batting_team} yet to face their first delivery against {detail.bowling_team}.",
                "No wickets, boundaries, or extras recorded yet.",
            ],
            match_situation=f"Innings {detail.current_innings} is about to begin.",
            key_insights=["Deliveries will populate live highlights once play starts."],
            source="match_data",
            grounded=True,
        )

    top_batter = max(detail.batters, key=lambda b: (b.runs, -b.balls)) if detail.batters else None
    top_bowler = max(detail.bowlers, key=lambda bw: (bw.wickets, -bw.runs)) if detail.bowlers else None
    best_over = max(analytics.over_progression, key=lambda o: o.runs) if analytics.over_progression else None
    total_fours = sum(b.fours for b in detail.batters)
    total_sixes = sum(b.sixes for b in detail.batters)

    h1 = (
        f"{top_batter.name} leads the batting with {top_batter.runs} runs off {top_batter.balls} balls (SR {top_batter.strike_rate})."
        if top_batter
        else f"{detail.batting_team} have scored {detail.runs} runs."
    )
    if top_bowler and top_bowler.wickets > 0:
        h2 = f"{top_bowler.name} has taken {top_bowler.wickets} wicket(s) for {top_bowler.runs} runs in {top_bowler.overs} overs."
    else:
        h2 = f"Boundary count stands at {total_fours} four(s) and {total_sixes} six(es) with {detail.extras_total} extra(s) conceded."

    if best_over:
        h3 = f"Most productive over so far: Over {best_over.over_number} yielded {best_over.runs} runs (cumulative {best_over.cumulative_runs}/{best_over.cumulative_wickets})."
    else:
        h3 = f"{detail.batting_team} stand at {detail.runs}/{detail.wickets} in {detail.overs} overs."

    boundary_runs = total_fours * 4 + total_sixes * 6
    boundary_pct = round((boundary_runs / detail.runs * 100.0), 1) if detail.runs > 0 else 0.0

    insights = [
        f"Boundary percentage: {boundary_pct}% of team runs ({boundary_runs}/{detail.runs}) came from 4s and 6s.",
        f"Win probability: {analytics.win_probability.batting_team} {analytics.win_probability.batting_win_pct}% vs {analytics.win_probability.bowling_team} {analytics.win_probability.bowling_win_pct}%.",
    ]
    if analytics.partnerships:
        active_p = analytics.partnerships[-1]
        insights.append(
            f"Latest partnership ({' & '.join(active_p.batters)}): {active_p.runs} runs off {active_p.balls} balls."
        )

    return AISummaryResponse(
        match_id=detail.id,
        summary=(
            f"{detail.batting_team} are {detail.runs}/{detail.wickets} in {detail.overs} overs "
            f"against {detail.bowling_team} at {detail.venue} (CRR {detail.run_rate})."
        ),
        highlights=[h1, h2, h3],
        match_situation=analytics.win_probability.basis,
        key_insights=insights,
        source="match_data",
        grounded=True,
    )


async def generate_match_summary(
    detail: MatchDetail,
    analytics: MatchAnalytics,
    balls: list[Ball],
) -> AISummaryResponse:
    fallback = _fallback_match_summary(detail, analytics, balls)
    settings = get_settings()
    if not settings.gemini_api_key or not balls:
        return fallback

    context = _format_match_context(detail, analytics, balls)
    prompt = (
        f"MATCH DATA:\n{context}\n\n"
        "Return a JSON object with keys:\n"
        '- "summary": 1-2 sentence factual match summary\n'
        '- "highlights": array of EXACTLY 3 concise, meaningful highlights grounded in the numbers above\n'
        '- "match_situation": 1 sentence describing the current situation\n'
        '- "key_insights": array of 2-3 data-backed insights\n'
        "Use ONLY numbers present in MATCH DATA. Never invent stats."
    )
    raw = await _call_gemini(
        prompt=prompt,
        system_instruction="You are a senior cricket analyst. Output valid JSON only. Never invent statistics.",
        timeout=8.0,
        max_tokens=450,
        json_mode=True,
    )
    if not raw:
        return fallback

    try:
        parsed = json.loads(raw)
        summary = str(parsed.get("summary") or fallback.summary).strip()
        highlights = [str(x).strip() for x in (parsed.get("highlights") or []) if str(x).strip()]
        if len(highlights) != 3:
            highlights = (highlights + fallback.highlights)[:3]
        situation = str(parsed.get("match_situation") or fallback.match_situation).strip()
        insights = [str(x).strip() for x in (parsed.get("key_insights") or []) if str(x).strip()]
        if not insights:
            insights = fallback.key_insights
        return AISummaryResponse(
            match_id=detail.id,
            summary=summary,
            highlights=highlights,
            match_situation=situation,
            key_insights=insights,
            source="gemini_match_data",
            grounded=True,
        )
    except Exception:
        return fallback


def _find_player_stats(
    player_name: str,
    role: str,
    detail: MatchDetail,
) -> tuple[BatterStat | None, BowlerStat | None]:
    target = player_name.strip().lower()
    batter = next((b for b in detail.batters if b.name.lower() == target), None)
    bowler = next((bw for bw in detail.bowlers if bw.name.lower() == target), None)
    if role == "batter":
        bowler = None
    elif role == "bowler":
        batter = None
    return batter, bowler


def _fallback_player_analysis(
    display_name: str,
    batter: BatterStat | None,
    bowler: BowlerStat | None,
) -> str:
    parts: list[str] = []
    if batter:
        status_str = f"out ({batter.dismissal})" if batter.is_out else ("at the crease on strike" if batter.on_strike else "not out")
        parts.append(
            f"{batter.name} has scored {batter.runs} runs off {batter.balls} balls "
            f"(SR {batter.strike_rate}, {batter.fours}x4, {batter.sixes}x6) and is currently {status_str}."
        )
    if bowler:
        parts.append(
            f"With the ball, {bowler.name} has bowled {bowler.overs} overs ({bowler.maidens} maiden(s)), "
            f"conceding {bowler.runs} runs for {bowler.wickets} wicket(s) at an economy of {bowler.economy} "
            f"(WD: {bowler.wides}, NB: {bowler.noballs})."
        )
    return " ".join(parts) if parts else f"No recorded statistics for {display_name}."


async def analyze_player_performance(
    player_name: str,
    role: str,
    detail: MatchDetail,
) -> AIPlayerAnalysisResponse | None:
    batter, bowler = _find_player_stats(player_name, role, detail)
    if batter is None and bowler is None:
        return None

    display_name = batter.name if batter else bowler.name
    if batter and bowler:
        resolved_role = "all-rounder"
    elif batter:
        resolved_role = "batter"
    else:
        resolved_role = "bowler"

    fallback_text = _fallback_player_analysis(display_name, batter, bowler)
    settings = get_settings()
    if not settings.gemini_api_key:
        return AIPlayerAnalysisResponse(
            match_id=detail.id,
            player_name=display_name,
            role=resolved_role,
            batting=batter,
            bowling=bowler,
            analysis=fallback_text,
            source="match_data",
            grounded=True,
        )

    stats_block = fallback_text + f" Match context: {detail.batting_team} {detail.runs}/{detail.wickets} in {detail.overs} ov (CRR {detail.run_rate})."
    ans = await _call_gemini(
        prompt=f"Analyze this player's performance in 2-3 concise sentences using ONLY these verified stats:\n{stats_block}",
        system_instruction="You are a cricket performance analyst. Never invent any numbers not present in the input.",
        timeout=8.0,
        max_tokens=220,
    )
    return AIPlayerAnalysisResponse(
        match_id=detail.id,
        player_name=display_name,
        role=resolved_role,
        batting=batter,
        bowling=bowler,
        analysis=ans or fallback_text,
        source="gemini_match_data" if ans else "match_data",
        grounded=True,
    )


def _grounded_fallback_answer(
    question: str,
    detail: MatchDetail,
    analytics: MatchAnalytics,
    balls: list[Ball],
) -> AskResponse:
    q = question.lower().strip()

    if _has_keyword(q, UNANSWERABLE_TOPICS):
        return AskResponse(
            answer="I can only answer questions using recorded match data (scores, batters, bowlers, partnerships, wickets, and deliveries). That information is not available in the match database.",
            grounded=True,
            answered=False,
            source="match_data",
        )

    if _has_keyword(q, ("partnership", "partnerships", "stand", "stands")):
        if not analytics.partnerships:
            return AskResponse(answer="No partnerships are recorded yet in this match.", grounded=True, answered=True)
        latest_p = analytics.partnerships[-1]
        best_p = max(analytics.partnerships, key=lambda p: p.runs)
        return AskResponse(
            answer=(
                f"Current/latest partnership ({' & '.join(latest_p.batters)}): {latest_p.runs} runs off {latest_p.balls} balls. "
                f"Highest partnership: {best_p.runs} runs off {best_p.balls} balls ({' & '.join(best_p.batters)})."
            ),
            grounded=True,
            answered=True,
        )

    if _has_keyword(q, ("fall of wicket", "fall of wickets", "fow", "wicket", "wickets", "dismiss", "dismissed", "dismissal", "out")):
        if not analytics.fall_of_wickets:
            return AskResponse(
                answer=f"No wickets have fallen yet; {detail.batting_team} are {detail.runs}/{detail.wickets} in {detail.overs} overs.",
                grounded=True,
                answered=True,
            )
        fow_str = "; ".join(f"{f.score} {f.player} ({f.over} ov, {f.dismissal})" for f in analytics.fall_of_wickets)
        return AskResponse(
            answer=f"Fall of wickets ({detail.wickets} total): {fow_str}.",
            grounded=True,
            answered=True,
        )

    if _has_keyword(q, ("win prob", "win probability", "probability", "win %", "chance", "chances")):
        wp = analytics.win_probability
        return AskResponse(
            answer=f"Win probability: {wp.batting_team} {wp.batting_win_pct}% vs {wp.bowling_team} {wp.bowling_win_pct}% ({wp.basis}).",
            grounded=True,
            answered=True,
        )

    asks_scorer_or_leader = _has_keyword(
        q,
        ("top scorer", "leading", "highest", "run scorer", "best batter", "best bowler", "best bowling"),
    )
    if _has_keyword(q, ("score", "scores", "run", "runs", "total", "status", "how many")) and not asks_scorer_or_leader:
        return AskResponse(
            answer=(
                f"{detail.batting_team} are {detail.runs}/{detail.wickets} in {detail.overs} overs "
                f"(Run Rate: {detail.run_rate}, Extras: {detail.extras_total})."
            ),
            grounded=True,
            answered=True,
        )

    if _has_keyword(q, ("run rate", "rr", "rate")):
        return AskResponse(
            answer=f"Current run rate is {detail.run_rate} runs per over ({detail.runs} runs in {detail.overs} overs).",
            grounded=True,
            answered=True,
        )

    asks_current = _has_keyword(q, ("current", "currently", "now", "at the crease", "on strike", "crease"))
    asks_batter = _has_keyword(q, ("batter", "batters", "batsman", "batsmen", "striker", "strikers", "batting", "crease", "on strike"))
    asks_bowler = _has_keyword(q, ("bowler", "bowlers", "bowling"))
    asks_superlative = _has_keyword(q, ("top scorer", "highest", "leading", "best batter", "best bowling"))
    if asks_current and (asks_batter or asks_bowler) and not asks_superlative:
        parts: list[str] = []
        if asks_batter:
            active = [b for b in detail.batters if not b.is_out][:2] if balls else []
            if active:
                formatted_batters = [
                    f"{b.name}* ({b.runs} off {b.balls}, on strike)" if b.on_strike else f"{b.name} ({b.runs} off {b.balls})"
                    for b in active
                ]
                parts.append(f"Current batters: {', '.join(formatted_batters)}.")
            else:
                parts.append("No active batters are currently recorded at the crease.")
        if asks_bowler:
            if balls:
                curr_name = balls[-1].bowler
                curr_bw = next((bw for bw in detail.bowlers if bw.name == curr_name), None)
                if curr_bw:
                    parts.append(
                        f"Current bowler: {curr_bw.name} ({curr_bw.overs} ov, {curr_bw.runs}R, {curr_bw.wickets}W, Econ {curr_bw.economy})."
                    )
                else:
                    parts.append(f"Current bowler: {curr_name}.")
            else:
                parts.append("No current bowler is recorded yet because no deliveries have been bowled.")
        return AskResponse(answer=" ".join(parts), grounded=True, answered=True)

    if _has_keyword(q, ("bowler", "bowlers", "best bowling", "economy", "leading bowler", "top bowler", "best bowler")):
        if not detail.bowlers:
            return AskResponse(answer="No bowling statistics are recorded yet in this match.", grounded=True, answered=True)
        top_bw = max(detail.bowlers, key=lambda bw: (bw.wickets, -bw.runs))
        return AskResponse(
            answer=(
                f"Leading bowler is {top_bw.name} with {top_bw.wickets} wicket(s) for {top_bw.runs} runs "
                f"in {top_bw.overs} overs (Economy: {top_bw.economy})."
            ),
            grounded=True,
            answered=True,
        )

    if _has_keyword(q, ("top scorer", "highest", "leading", "best batter", "batsman", "batsmen", "batter", "batters")):
        if not detail.batters:
            return AskResponse(answer="No batting statistics are recorded yet in this match.", grounded=True, answered=True)
        top = max(detail.batters, key=lambda b: (b.runs, -b.balls))
        return AskResponse(
            answer=f"Top scorer so far is {top.name} with {top.runs} runs off {top.balls} balls (SR {top.strike_rate}).",
            grounded=True,
            answered=True,
        )

    if _has_keyword(q, ("extra", "extras", "wide", "wides", "noball", "noballs", "no-ball", "no-balls")):
        return AskResponse(answer=f"Total extras conceded so far: {detail.extras_total}.", grounded=True, answered=True)

    if _has_keyword(q, ("last ball", "latest", "recent")):
        if not balls:
            return AskResponse(answer="No deliveries have been bowled yet.", grounded=True, answered=True)
        lb = balls[-1]
        return AskResponse(
            answer=f"Latest ball ({lb.over_display}, seq {lb.seq}): {lb.bowler} to {lb.striker} — {lb.commentary}",
            grounded=True,
            answered=True,
        )

    if _has_keyword(q, ("who", "crease", "batting", "striker", "strikers")):
        active = [b for b in detail.batters if not b.is_out]
        if not active:
            return AskResponse(answer="No active batters are currently at the crease.", grounded=True, answered=True)
        names = ", ".join(f"{b.name} ({b.runs} off {b.balls})" for b in active[:2])
        return AskResponse(answer=f"Currently at the crease: {names}.", grounded=True, answered=True)

    return AskResponse(
        answer="I cannot answer that from the recorded match database. Please ask about score, run rate, batters, bowlers, wickets, partnerships, extras, or recent balls.",
        grounded=True,
        answered=False,
        source="match_data",
    )


async def answer_match_question(
    question: str,
    detail: MatchDetail,
    analytics: MatchAnalytics,
    balls: list[Ball],
) -> AskResponse:
    q_lower = question.lower().strip()
    if _has_keyword(q_lower, UNANSWERABLE_TOPICS):
        return _grounded_fallback_answer(question, detail, analytics, balls)

    context = _format_match_context(detail, analytics, balls)
    settings = get_settings()
    if settings.gemini_api_key:
        prompt = f"MATCH DATA:\n{context}\n\nUSER QUESTION: {question}"
        system_instruction = (
            "You are 'Ask the Match', a factual cricket match assistant. "
            "Answer ONLY using the provided MATCH DATA. Never invent statistics, players, or events. "
            "If the requested information is not in MATCH DATA, refuse politely and state that it is not available in the recorded match data."
        )
        ans = await _call_gemini(prompt=prompt, system_instruction=system_instruction, timeout=8.0, max_tokens=280)
        if ans:
            refused = "not available in the recorded match data" in ans.lower() or "cannot answer" in ans.lower()
            return AskResponse(answer=ans, grounded=True, answered=not refused, source="gemini_match_data")

    return _grounded_fallback_answer(question, detail, analytics, balls)


async def generate_tactical_brief(
    detail: MatchDetail,
    analytics: MatchAnalytics,
    balls: list[Ball],
) -> AITacticalResponse:
    mom = analytics.momentum
    cp = analytics.chase_pressure
    tp_text = (
        analytics.turning_points[0].description
        if analytics.turning_points
        else "No decisive turning point recorded yet."
    )
    situation = (
        f"{detail.batting_team} stand at {detail.runs}/{detail.wickets} in {detail.overs} overs "
        f"(CRR {detail.run_rate}). Momentum is {mom.trend if mom else 'steady'} "
        f"({mom.recent_run_rate if mom else detail.run_rate} RPO over last {mom.recent_balls_count if mom else 0} balls)."
    )
    recs: list[str] = []
    if cp:
        recs.append(f"Chase Pressure ({cp.pressure_level}, {cp.pressure_index}/100): {cp.explanation}.")
    if mom and mom.trend == "surging":
        recs.append(f"{detail.bowling_team} should look for a pace/line variation to break the {mom.recent_run_rate} RPO surge.")
    else:
        recs.append(f"{detail.batting_team} should rotate strike to build on the {detail.run_rate} RPO foundation.")
    if analytics.partnerships:
        active_p = analytics.partnerships[-1]
        recs.append(f"Key focus on {' & '.join(active_p.batters)} ({active_p.runs} runs off {active_p.balls} balls).")

    post_report = None
    if detail.status == "completed":
        post_report = (
            f"Post-Match Report: {detail.batting_team} finished {detail.runs}/{detail.wickets} in {detail.overs} overs "
            f"at {detail.venue}. Key turning point: {tp_text}"
        )

    fallback = AITacticalResponse(
        match_id=detail.id,
        situation_analysis=situation,
        tactical_recommendations=recs[:3],
        turning_point_explanation=tp_text,
        post_match_report=post_report,
        source="match_data",
        grounded=True,
    )

    settings = get_settings()
    if not settings.gemini_api_key or not balls:
        return fallback

    context = _format_match_context(detail, analytics, balls)
    raw = await _call_gemini(
        prompt=(
            f"MATCH DATA:\n{context}\n\n"
            "Return JSON with keys:\n"
            '- "situation_analysis": 2 sentences on current match situation\n'
            '- "tactical_recommendations": array of 2-3 tactical recommendations grounded in stats\n'
            '- "turning_point_explanation": 1 sentence explaining the biggest turning point\n'
            '- "post_match_report": null if live, or 2 sentences if completed\n'
            "Use ONLY verified numbers from MATCH DATA."
        ),
        system_instruction="You are a cricket tactician. Output valid JSON only. Never invent stats.",
        timeout=8.0,
        max_tokens=420,
        json_mode=True,
    )
    if not raw:
        return fallback
    try:
        parsed = json.loads(raw)
        return AITacticalResponse(
            match_id=detail.id,
            situation_analysis=str(parsed.get("situation_analysis") or fallback.situation_analysis).strip(),
            tactical_recommendations=[str(x).strip() for x in (parsed.get("tactical_recommendations") or fallback.tactical_recommendations)][:3],
            turning_point_explanation=str(parsed.get("turning_point_explanation") or fallback.turning_point_explanation).strip(),
            post_match_report=str(parsed["post_match_report"]).strip() if parsed.get("post_match_report") else fallback.post_match_report,
            source="gemini_match_data",
            grounded=True,
        )
    except Exception:
        return fallback


async def compare_players(
    player_a: str,
    player_b: str,
    detail: MatchDetail,
) -> AIPlayerCompareResponse | None:
    bat_a, bowl_a = _find_player_stats(player_a, "auto", detail)
    bat_b, bowl_b = _find_player_stats(player_b, "auto", detail)
    if (bat_a is None and bowl_a is None) or (bat_b is None and bowl_b is None):
        return None

    name_a = bat_a.name if bat_a else bowl_a.name
    name_b = bat_b.name if bat_b else bowl_b.name
    summary_a = _fallback_player_analysis(name_a, bat_a, bowl_a)
    summary_b = _fallback_player_analysis(name_b, bat_b, bowl_b)
    fallback_cmp = f"{summary_a} | {summary_b}"

    settings = get_settings()
    if not settings.gemini_api_key:
        return AIPlayerCompareResponse(
            match_id=detail.id,
            player_a=name_a,
            player_b=name_b,
            comparison=fallback_cmp,
            source="match_data",
            grounded=True,
        )

    ans = await _call_gemini(
        prompt=f"Compare these two players concisely using ONLY these verified match stats:\nA: {summary_a}\nB: {summary_b}",
        system_instruction="You are a cricket analyst. Never invent stats.",
        timeout=8.0,
        max_tokens=220,
    )
    return AIPlayerCompareResponse(
        match_id=detail.id,
        player_a=name_a,
        player_b=name_b,
        comparison=ans or fallback_cmp,
        source="gemini_match_data" if ans else "match_data",
        grounded=True,
    )


async def generate_structured_match_report(
    detail: MatchDetail,
    analytics: MatchAnalytics,
    balls: list[Ball],
) -> AIMatchReportResponse:
    summary_res = await generate_match_summary(detail, analytics, balls)
    tactical_res = await generate_tactical_brief(detail, analytics, balls)

    top_performers: list[str] = []
    if detail.batters:
        top_bat = max(detail.batters, key=lambda b: (b.runs, -b.balls))
        top_performers.append(
            f"Top Batter: {top_bat.name} — {top_bat.runs} ({top_bat.balls}b, {top_bat.fours}x4, {top_bat.sixes}x6, SR {top_bat.strike_rate})"
        )
    if detail.bowlers:
        top_bowl = max(detail.bowlers, key=lambda bw: (bw.wickets, -bw.runs))
        top_performers.append(
            f"Top Bowler: {top_bowl.name} — {top_bowl.wickets}/{top_bowl.runs} in {top_bowl.overs} ov (Econ {top_bowl.economy})"
        )
    if not top_performers:
        top_performers.append("No player performances recorded yet.")

    turning_points = [tp.description for tp in analytics.turning_points[:4] if tp.description] or summary_res.highlights
    if not turning_points:
        turning_points = ["No major turning points recorded yet."]
    score_line = f"{detail.batting_team} {detail.runs}/{detail.wickets} ({detail.overs} ov, CRR {detail.run_rate})"
    summary_text = (summary_res.summary or "").strip() or f"{detail.title}: {score_line}."
    tactical_obs = [t for t in (tactical_res.tactical_recommendations or []) if str(t).strip()] or [
        "Continue monitoring run rate and wicket preservation from persisted deliveries."
    ]

    return AIMatchReportResponse(
        match_id=detail.id,
        title=detail.title,
        score_line=score_line,
        summary=summary_text,
        turning_points=turning_points,
        top_performers=top_performers,
        tactical_observations=tactical_obs,
        source=summary_res.source,
        grounded=True,
    )


def _pdf_escape(text: str) -> str:
    # Normalize common Unicode punctuation so latin-1 Helvetica PDFs never emit '?'
    replacements = {
        "\u2014": "-",   # em-dash
        "\u2013": "-",   # en-dash
        "\u2018": "'",   # left single quote
        "\u2019": "'",   # right single quote
        "\u201c": '"',   # left double quote
        "\u201d": '"',   # right double quote
        "\u2026": "...", # ellipsis
        "\u2192": "->",  # right arrow
        "\u00a0": " ",   # non-breaking space
    }
    normalized = text
    for src, dst in replacements.items():
        normalized = normalized.replace(src, dst)
    safe = normalized.encode("latin-1", "replace").decode("latin-1")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _wrap_text(text: str, width: int = 86) -> list[str]:
    words = text.split()
    lines: list[str] = []
    cur: list[str] = []
    for w in words:
        if sum(len(x) for x in cur) + len(cur) + len(w) > width:
            if cur:
                lines.append(" ".join(cur))
                cur = [w]
            else:
                lines.append(w[:width])
        else:
            cur.append(w)
    if cur:
        lines.append(" ".join(cur))
    return lines or [""]


def render_match_report_pdf(report: AIMatchReportResponse) -> bytes:
    """Generate a valid single-page PDF 1.4 document from a grounded AIMatchReportResponse."""
    rows: list[tuple[str, int]] = [
        (f"KRIKBUZZ LIVE - AI MATCH REPORT ({report.source.upper()})", 14),
        (f"{report.title}", 12),
        (f"Score: {report.score_line}", 10),
        ("", 8),
        ("SUMMARY:", 11),
    ]
    for line in _wrap_text(report.summary):
        rows.append((line, 10))
    rows.append(("", 8))
    rows.append(("KEY TURNING POINTS:", 11))
    for tp in report.turning_points:
        for idx, line in enumerate(_wrap_text(tp, 82)):
            rows.append((("- " + line) if idx == 0 else ("  " + line), 10))
    rows.append(("", 8))
    rows.append(("TOP PERFORMERS:", 11))
    for perf in report.top_performers:
        for idx, line in enumerate(_wrap_text(perf, 82)):
            rows.append((("- " + line) if idx == 0 else ("  " + line), 10))
    rows.append(("", 8))
    rows.append(("TACTICAL OBSERVATIONS:", 11))
    for tac in report.tactical_observations:
        for idx, line in enumerate(_wrap_text(tac, 82)):
            rows.append((("- " + line) if idx == 0 else ("  " + line), 10))

    stream_lines = ["BT", "48 760 Td", "14 TL"]
    for text, size in rows[:45]:
        stream_lines.append(f"/F1 {size} Tf")
        stream_lines.append(f"({_pdf_escape(text)}) Tj T*")
    stream_lines.append("ET")
    content_bytes = "\n".join(stream_lines).encode("latin-1")

    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        f"5 0 obj << /Length {len(content_bytes)} >> stream\n".encode("latin-1") + content_bytes + b"\nendstream endobj\n",
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf.extend(obj)

    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    pdf.extend(f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1"))
    return bytes(pdf)


async def generate_tactical_brief(
    detail: MatchDetail,
    analytics: MatchAnalytics,
    balls: list[Ball],
) -> AITacticalResponse:
    mom = analytics.momentum
    cp = analytics.chase_pressure
    tp_text = (
        analytics.turning_points[0].description
        if analytics.turning_points
        else "No decisive turning point recorded yet."
    )
    situation = (
        f"{detail.batting_team} stand at {detail.runs}/{detail.wickets} in {detail.overs} overs "
        f"(CRR {detail.run_rate}). Momentum is {mom.trend if mom else 'steady'} "
        f"({mom.recent_run_rate if mom else detail.run_rate} RPO over last {mom.recent_balls_count if mom else 0} balls)."
    )
    recs: list[str] = []
    if cp:
        recs.append(f"Chase Pressure ({cp.pressure_level}, {cp.pressure_index}/100): {cp.explanation}.")
    if mom and mom.trend == "surging":
        recs.append(f"{detail.bowling_team} should look for a pace/line variation to break the {mom.recent_run_rate} RPO surge.")
    else:
        recs.append(f"{detail.batting_team} should rotate strike to build on the {detail.run_rate} RPO foundation.")
    if analytics.partnerships:
        active_p = analytics.partnerships[-1]
        recs.append(f"Key focus on {' & '.join(active_p.batters)} ({active_p.runs} runs off {active_p.balls} balls).")

    post_report = None
    if detail.status == "completed":
        post_report = (
            f"Post-Match Report: {detail.batting_team} finished {detail.runs}/{detail.wickets} in {detail.overs} overs "
            f"at {detail.venue}. Key turning point: {tp_text}"
        )

    fallback = AITacticalResponse(
        match_id=detail.id,
        situation_analysis=situation,
        tactical_recommendations=recs[:3],
        turning_point_explanation=tp_text,
        post_match_report=post_report,
        source="match_data",
        grounded=True,
    )

    settings = get_settings()
    if not settings.gemini_api_key or not balls:
        return fallback

    context = _format_match_context(detail, analytics, balls)
    raw = await _call_gemini(
        prompt=(
            f"MATCH DATA:\n{context}\n\n"
            "Return JSON with keys:\n"
            '- "situation_analysis": 2 sentences on current match situation\n'
            '- "tactical_recommendations": array of 2-3 tactical recommendations grounded in stats\n'
            '- "turning_point_explanation": 1 sentence explaining the biggest turning point\n'
            '- "post_match_report": null if live, or 2 sentences if completed\n'
            "Use ONLY verified numbers from MATCH DATA."
        ),
        system_instruction="You are a cricket tactician. Output valid JSON only. Never invent stats.",
        timeout=8.0,
        max_tokens=420,
        json_mode=True,
    )
    if not raw:
        return fallback
    try:
        parsed = json.loads(raw)
        return AITacticalResponse(
            match_id=detail.id,
            situation_analysis=str(parsed.get("situation_analysis") or fallback.situation_analysis).strip(),
            tactical_recommendations=[str(x).strip() for x in (parsed.get("tactical_recommendations") or fallback.tactical_recommendations)][:3],
            turning_point_explanation=str(parsed.get("turning_point_explanation") or fallback.turning_point_explanation).strip(),
            post_match_report=str(parsed["post_match_report"]).strip() if parsed.get("post_match_report") else fallback.post_match_report,
            source="gemini_match_data",
            grounded=True,
        )
    except Exception:
        return fallback


async def compare_players(
    player_a: str,
    player_b: str,
    detail: MatchDetail,
) -> AIPlayerCompareResponse | None:
    bat_a, bowl_a = _find_player_stats(player_a, "auto", detail)
    bat_b, bowl_b = _find_player_stats(player_b, "auto", detail)
    if (bat_a is None and bowl_a is None) or (bat_b is None and bowl_b is None):
        return None

    name_a = bat_a.name if bat_a else bowl_a.name
    name_b = bat_b.name if bat_b else bowl_b.name
    summary_a = _fallback_player_analysis(name_a, bat_a, bowl_a)
    summary_b = _fallback_player_analysis(name_b, bat_b, bowl_b)
    fallback_cmp = f"{summary_a} | {summary_b}"

    settings = get_settings()
    if not settings.gemini_api_key:
        return AIPlayerCompareResponse(
            match_id=detail.id,
            player_a=name_a,
            player_b=name_b,
            comparison=fallback_cmp,
            source="match_data",
            grounded=True,
        )

    ans = await _call_gemini(
        prompt=f"Compare these two players concisely using ONLY these verified match stats:\nA: {summary_a}\nB: {summary_b}",
        system_instruction="You are a cricket analyst. Never invent stats.",
        timeout=8.0,
        max_tokens=220,
    )
    return AIPlayerCompareResponse(
        match_id=detail.id,
        player_a=name_a,
        player_b=name_b,
        comparison=ans or fallback_cmp,
        source="gemini_match_data" if ans else "match_data",
        grounded=True,
    )


async def generate_structured_match_report(
    detail: MatchDetail,
    analytics: MatchAnalytics,
    balls: list[Ball],
) -> AIMatchReportResponse:
    summary_res = await generate_match_summary(detail, analytics, balls)
    tactical_res = await generate_tactical_brief(detail, analytics, balls)

    top_performers: list[str] = []
    if detail.batters:
        top_bat = max(detail.batters, key=lambda b: (b.runs, -b.balls))
        top_performers.append(
            f"Top Batter: {top_bat.name} — {top_bat.runs} ({top_bat.balls}b, {top_bat.fours}x4, {top_bat.sixes}x6, SR {top_bat.strike_rate})"
        )
    if detail.bowlers:
        top_bowl = max(detail.bowlers, key=lambda bw: (bw.wickets, -bw.runs))
        top_performers.append(
            f"Top Bowler: {top_bowl.name} — {top_bowl.wickets}/{top_bowl.runs} in {top_bowl.overs} ov (Econ {top_bowl.economy})"
        )
    if not top_performers:
        top_performers.append("No player performances recorded yet.")

    turning_points = [tp.description for tp in analytics.turning_points[:4] if tp.description] or summary_res.highlights
    if not turning_points:
        turning_points = ["No major turning points recorded yet."]
    score_line = f"{detail.batting_team} {detail.runs}/{detail.wickets} ({detail.overs} ov, CRR {detail.run_rate})"
    summary_text = (summary_res.summary or "").strip() or f"{detail.title}: {score_line}."
    tactical_obs = [t for t in (tactical_res.tactical_recommendations or []) if str(t).strip()] or [
        "Continue monitoring run rate and wicket preservation from persisted deliveries."
    ]

    return AIMatchReportResponse(
        match_id=detail.id,
        title=detail.title,
        score_line=score_line,
        summary=summary_text,
        turning_points=turning_points,
        top_performers=top_performers,
        tactical_observations=tactical_obs,
        source=summary_res.source,
        grounded=True,
    )


def _pdf_escape(text: str) -> str:
    # Normalize common Unicode punctuation so latin-1 Helvetica PDFs never emit '?'
    replacements = {
        "\u2014": "-",   # em-dash
        "\u2013": "-",   # en-dash
        "\u2018": "'",   # left single quote
        "\u2019": "'",   # right single quote
        "\u201c": '"',   # left double quote
        "\u201d": '"',   # right double quote
        "\u2026": "...", # ellipsis
        "\u2192": "->",  # right arrow
        "\u00a0": " ",   # non-breaking space
    }
    normalized = text
    for src, dst in replacements.items():
        normalized = normalized.replace(src, dst)
    safe = normalized.encode("latin-1", "replace").decode("latin-1")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _wrap_text(text: str, width: int = 86) -> list[str]:
    words = text.split()
    lines: list[str] = []
    cur: list[str] = []
    for w in words:
        if sum(len(x) for x in cur) + len(cur) + len(w) > width:
            if cur:
                lines.append(" ".join(cur))
                cur = [w]
            else:
                lines.append(w[:width])
        else:
            cur.append(w)
    if cur:
        lines.append(" ".join(cur))
    return lines or [""]


def render_match_report_pdf(report: AIMatchReportResponse) -> bytes:
    """Generate a valid single-page PDF 1.4 document from a grounded AIMatchReportResponse."""
    rows: list[tuple[str, int]] = [
        (f"KRIKBUZZ LIVE - AI MATCH REPORT ({report.source.upper()})", 14),
        (f"{report.title}", 12),
        (f"Score: {report.score_line}", 10),
        ("", 8),
        ("SUMMARY:", 11),
    ]
    for line in _wrap_text(report.summary):
        rows.append((line, 10))
    rows.append(("", 8))
    rows.append(("KEY TURNING POINTS:", 11))
    for tp in report.turning_points:
        for idx, line in enumerate(_wrap_text(tp, 82)):
            rows.append((("- " + line) if idx == 0 else ("  " + line), 10))
    rows.append(("", 8))
    rows.append(("TOP PERFORMERS:", 11))
    for perf in report.top_performers:
        for idx, line in enumerate(_wrap_text(perf, 82)):
            rows.append((("- " + line) if idx == 0 else ("  " + line), 10))
    rows.append(("", 8))
    rows.append(("TACTICAL OBSERVATIONS:", 11))
    for tac in report.tactical_observations:
        for idx, line in enumerate(_wrap_text(tac, 82)):
            rows.append((("- " + line) if idx == 0 else ("  " + line), 10))

    stream_lines = ["BT", "48 760 Td", "14 TL"]
    for text, size in rows[:45]:
        stream_lines.append(f"/F1 {size} Tf")
        stream_lines.append(f"({_pdf_escape(text)}) Tj T*")
    stream_lines.append("ET")
    content_bytes = "\n".join(stream_lines).encode("latin-1")

    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        f"5 0 obj << /Length {len(content_bytes)} >> stream\n".encode("latin-1") + content_bytes + b"\nendstream endobj\n",
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf.extend(obj)

    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    pdf.extend(f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1"))
    return bytes(pdf)
