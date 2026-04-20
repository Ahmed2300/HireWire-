"""
HireWire — AI Proposal Generator (Streaming)

Generates professional, hook-style freelance proposals using Gemini AI.
Streams the response token-by-token for a live "AI is typing" experience
in Telegram via progressive message editing.

Features:
    - Language-aware: matches the language of the job description
    - Hook-first structure: grabs client attention in the first sentence
    - Personalized: references the freelancer's actual skills from config
    - Streaming: yields chunks for real-time Telegram updates
"""

import re
import time
import threading
from typing import Generator

from google import genai

from config import GEMINI_API_KEY, PROPOSAL_MODEL, FREELANCER_PROFILE, logger
from job_scraper import JobData


# ---------------------------------------------------------------------------
# Gemini Client (lazy singleton, shared with ai_agent.py)
# ---------------------------------------------------------------------------
_client: genai.Client | None = None
_lock = threading.Lock()


def _get_client() -> genai.Client:
    """Lazy-initialize the Gemini client (thread-safe)."""
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                _client = genai.Client(api_key=GEMINI_API_KEY)
                logger.info("[Proposal] Gemini client initialized with model: %s", PROPOSAL_MODEL)
    return _client


# ---------------------------------------------------------------------------
# Prompt Engineering
# ---------------------------------------------------------------------------
def _build_prompt(job: JobData) -> str:
    """Build the full proposal generation prompt from job data."""

    # Client greeting
    client_greeting = ""
    if job.language == "ar":
        if job.client_name:
            client_greeting = f"ابدأ العرض بـ: 'السلام عليكم {job.client_name}،' ثم انتقل مباشرة إلى الـ hook."
        else:
            client_greeting = "ابدأ العرض بـ: 'السلام عليكم،' ثم انتقل مباشرة إلى الـ hook."
    else:
        if job.client_name:
            client_greeting = f"Start the proposal with: 'Hello {job.client_name},' then move directly to the hook."
        else:
            client_greeting = "Start the proposal with: 'Hello,' then move directly to the hook."

    lang_instruction = {
        "ar": (
            "أنت 'ابن بلد' محترف يعتمد عليه وذكي جداً (فهلاوي التكنولوجيا). اكتب العرض بلغة طبيعية، سلسة، وتوحي بالثقة العالية والخبرة.\n"
            "تجنب الأسلوب الآلي المترجم تماماً. كن مباشراً وعملياً، وأظهر للعميل أنك 'فاهم الليلة' وتستطيع إنجاز المشروع 'من الآخر'.\n"
            "حافظ على الاحترافية — اذكر التقنيات والأدوات بأسمائها الإنجليزية بثقة، دون تكلف أو حشو.\n"
            f"{client_greeting}"
        ),
        "en": (
            "Write the proposal in professional, technical English.\n"
            "Be specific about technologies, architectures, and approaches.\n"
            f"{client_greeting}"
        ),
    }

    lang_rules = lang_instruction.get(job.language, lang_instruction["en"])

    # Truncate raw text to avoid token limits
    job_text = job.raw_text[:4000] if job.raw_text else job.description[:2000]

    prompt = f"""You are a senior software architect who writes winning freelance proposals. Your acceptance rate is 45%+ because your proposals show DEEP TECHNICAL UNDERSTANDING, practical street-smarts, and make the client feel like you already started solving their problem.

📋 JOB DETAILS:
Platform: {job.platform}
Title: {job.title}
Client Name: {job.client_name or "Unknown"}
Budget: {job.budget or "Not specified"}
Skills Required: {', '.join(job.skills) if job.skills else "Not specified"}

Full Job Description:
---
{job_text}
---

👤 MY TECHNICAL PROFILE:
{FREELANCER_PROFILE}

📐 LANGUAGE & GREETING RULES:
{lang_rules}

📐 PROPOSAL STRUCTURE — Follow this flow EXACTLY:

1. GREETING LINE: "{('السلام عليكم ' + (job.client_name + '،' if job.client_name else '،')) if job.language == 'ar' else ('Hello ' + (job.client_name + ',' if job.client_name else ','))}"

2. TECHNICAL HOOK (1-2 sentences): Show you understood the CORE TECHNICAL CHALLENGE. Reference a specific requirement from the job and explain how you'd approach it architecturally. Make the client think "this guy gets it from day one."

3. RELEVANT PROOF (2-3 sentences): Connect YOUR specific technical experience to THEIR specific needs, but keep it grounded. Mention exact technologies or similar systems you built. Be concrete — "I built a similar inventory system using React + Node.js" is better than generic praise.

4. TECHNICAL APPROACH (1-2 sentences): Briefly share your proposed solution approach — mention the tech stack or methodology you'd use. Show you are ready to execute.

5. CONFIDENT CLOSE (1 sentence): A professional, "Ibn Balad" invitation to discuss details — reliable, non-needy, suggesting a quick technical chat to finalize requirements.

⚠️ HARD RULES:
1. Total length: 150-250 words. Long enough to show expertise, short enough to respect the client's time.
2. NO bullet points, NO numbered lists — write flowing, professional paragraphs.
3. NO emojis in the proposal body at all.
4. BANNED phrases: "I have X years of experience" (unless tied to a specific project), "I am interested in your project", "Dear sir/madam", "I noticed your project", "I am confident I can deliver".
5. Sound like a PROFESSIONAL 'IBN BALAD' / TECHNICAL PEER and advisor, not a generic job applicant. You are offering reliable expertise and street-smart solutions.
6. Mention SPECIFIC technologies from the job description — if they mention Laravel, you mention Laravel. If they mention Flutter, you mention Flutter.
7. Use the SAME LANGUAGE as the job description. Arabic job → Arabic proposal. English job → English proposal.
8. Output ONLY the proposal text itself — no meta-commentary, no "Here is your proposal:", no labels.
9. Make every sentence count — remove any sentence that doesn't add value or differentiate you from typical bots.
"""
    return prompt


# ---------------------------------------------------------------------------
# Streaming Generator
# ---------------------------------------------------------------------------
def generate_proposal_stream(job: JobData) -> Generator[str, None, None]:
    """
    Generate a professional proposal using Gemini streaming.
    Yields text chunks as they arrive from the API.

    Usage:
        for chunk in generate_proposal_stream(job_data):
            # progressively update Telegram message
            accumulated_text += chunk
    """
    client = _get_client()
    prompt = _build_prompt(job)

    logger.info(
        "[Proposal] Generating proposal for '%s' (lang=%s, model=%s)...",
        job.title[:50], job.language, PROPOSAL_MODEL,
    )

    try:
        response_stream = client.models.generate_content_stream(
            model=PROPOSAL_MODEL,
            contents=prompt,
        )

        chunk_count = 0
        for chunk in response_stream:
            if chunk.text:
                chunk_count += 1
                yield chunk.text

        logger.info("[Proposal] ✅ Streaming complete — %d chunks yielded", chunk_count)

    except Exception as exc:
        logger.error("[Proposal] Gemini streaming error: %s", exc, exc_info=True)
        # Yield a fallback error message
        yield _fallback_error_message(job.language)


def _fallback_error_message(language: str) -> str:
    """Return a user-friendly error message in the appropriate language."""
    if language == "ar":
        return (
            "⚠️ عذراً، حدث خطأ أثناء إنشاء العرض. "
            "يرجى المحاولة مرة أخرى بعد قليل."
        )
    return (
        "⚠️ Sorry, an error occurred while generating the proposal. "
        "Please try again in a moment."
    )


# ---------------------------------------------------------------------------
# Non-Streaming Fallback
# ---------------------------------------------------------------------------
def generate_proposal(job: JobData) -> str:
    """
    Generate a proposal without streaming (single response).
    Fallback for environments where streaming isn't supported.
    """
    client = _get_client()
    prompt = _build_prompt(job)

    try:
        response = client.models.generate_content(
            model=PROPOSAL_MODEL,
            contents=prompt,
        )
        result = response.text.strip() if response.text else ""
        if result:
            logger.info("[Proposal] ✅ Generated proposal: %d chars", len(result))
        return result or _fallback_error_message(job.language)

    except Exception as exc:
        logger.error("[Proposal] Gemini API error: %s", exc, exc_info=True)
        return _fallback_error_message(job.language)
