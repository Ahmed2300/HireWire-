"""
HireWire — On-Demand Job Page Scraper

Scrapes a SINGLE job URL when a user sends it to the Telegram bot.
Unlike the bulk scraper (scraper.py) which processes listing pages,
this module handles individual project/job URLs on demand.

Features:
    - Auto-detects the platform from the URL domain
    - Launches a headless Playwright browser for full JS rendering
    - Extracts job title, description, budget, skills, client info
    - Detects the job language (Arabic vs English) for proposal matching
"""

import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from config import logger, SCRAPER_TIMEOUT_MS


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------
@dataclass
class JobData:
    """Structured job data extracted from a single page."""
    title: str = ""
    description: str = ""
    budget: str = ""
    skills: list[str] = field(default_factory=list)
    client_name: str = ""
    proposals_count: str = ""
    time_posted: str = ""
    platform: str = "unknown"
    language: str = "en"  # "ar" or "en"
    url: str = ""
    raw_text: str = ""     # Full page text for AI consumption


# ---------------------------------------------------------------------------
# Platform Detection
# ---------------------------------------------------------------------------
_PLATFORM_MAP: dict[str, str] = {
    "mostaql.com": "mostaql",
    "nafezly.com": "nafezly",
    "peopleperhour.com": "pph",
    "guru.com": "guru",
    "khamsat.com": "khamsat",
    "upwork.com": "upwork",
    "freelancer.com": "freelancer",
}


def detect_platform(url: str) -> str:
    """Detect the freelancing platform from a URL domain."""
    try:
        domain = urlparse(url).netloc.lower()
        # Strip www. prefix
        domain = domain.removeprefix("www.")
        for pattern, platform in _PLATFORM_MAP.items():
            if pattern in domain:
                return platform
    except Exception:
        pass
    return "unknown"


# ---------------------------------------------------------------------------
# Language Detection
# ---------------------------------------------------------------------------
_ARABIC_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]")


def detect_language(text: str) -> str:
    """
    Detect whether the text is primarily Arabic or English.
    Uses character ratio: if >30% of alphabetic chars are Arabic → 'ar'.
    """
    if not text:
        return "en"

    arabic_chars = len(_ARABIC_RE.findall(text))
    latin_chars = len(re.findall(r"[a-zA-Z]", text))
    total = arabic_chars + latin_chars

    if total == 0:
        return "en"

    return "ar" if (arabic_chars / total) > 0.3 else "en"


# ---------------------------------------------------------------------------
# URL Validation
# ---------------------------------------------------------------------------
_URL_RE = re.compile(
    r"https?://(?:www\.)?"
    r"(?:mostaql\.com|nafezly\.com|peopleperhour\.com|guru\.com"
    r"|khamsat\.com|upwork\.com|freelancer\.com)"
    r"/\S+",
    re.IGNORECASE,
)


def extract_job_url(text: str) -> str | None:
    """
    Extract a supported freelancing job URL from a message text.
    Returns the first matching URL, or None if no supported URL found.
    """
    match = _URL_RE.search(text)
    return match.group(0).rstrip(".,;:!?)") if match else None


# ---------------------------------------------------------------------------
# Page Scraper
# ---------------------------------------------------------------------------
def _clean_page_text(raw_text: str, max_chars: int = 8000) -> str:
    """Clean raw page text — collapse whitespace, strip noise."""
    if not raw_text:
        return ""

    text = re.sub(r"\n{3,}", "\n\n", raw_text)
    text = re.sub(r"[ \t]{3,}", "  ", text)

    # Remove cookie/consent banners
    noise = [
        r"(?i)we use cookies.*?(?:accept|reject|manage|close)[\s.]*",
        r"(?i)cookie\s*(?:policy|settings|preferences).*?\n",
    ]
    for pattern in noise:
        text = re.sub(pattern, "", text)

    return text.strip()[:max_chars]


def scrape_job_url(url: str) -> JobData:
    """
    Scrape a single job URL and return structured JobData.

    1. Launch headless Playwright browser
    2. Navigate to the URL
    3. Extract the full visible page text
    4. Detect platform and language
    5. Return JobData with raw_text for AI consumption
    """
    platform = detect_platform(url)
    logger.info("[JobScraper] Scraping URL: %s (platform: %s)", url, platform)

    job = JobData(url=url, platform=platform)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/125.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1920, "height": 1080},
                locale="ar-SA",
            )
            page = context.new_page()

            try:
                page.goto(url, timeout=SCRAPER_TIMEOUT_MS, wait_until="domcontentloaded")
                # Wait for content to settle
                time.sleep(2.5)

                # Extract full page text
                raw_text = page.inner_text("body")
                job.raw_text = _clean_page_text(raw_text)
                job.language = detect_language(job.raw_text)

                # Try to extract the page title
                title_text = page.title() or ""
                if title_text:
                    # Clean platform suffix from title
                    for suffix in ["| مستقل", "| نفذلي", "- PeoplePerHour", "| Guru", "- Khamsat"]:
                        title_text = title_text.replace(suffix, "").strip()
                    job.title = title_text

                logger.info(
                    "[JobScraper] ✅ Scraped successfully: %d chars, lang=%s, title='%s'",
                    len(job.raw_text), job.language, job.title[:60],
                )

                # Try to extract client/owner name
                try:
                    client_selectors = {
                        "mostaql": [
                            ".project-owner__name a",
                            ".user-info__name",
                            "a.profile-card__name",
                        ],
                        "nafezly": [
                            ".project-owner-name a",
                            ".owner-name",
                        ],
                        "pph": [
                            ".client-name",
                            ".js-buyerName",
                        ],
                        "guru": [
                            ".employer-name a",
                            ".empInfo__name",
                        ],
                        "khamsat": [
                            ".service-owner__name a",
                        ],
                    }
                    selectors = client_selectors.get(platform, [])
                    for sel in selectors:
                        try:
                            el = page.query_selector(sel)
                            if el:
                                name = el.inner_text().strip()
                                if name and len(name) < 60:
                                    job.client_name = name
                                    break
                        except Exception:
                            continue

                    # Fallback: look for common name patterns in raw text
                    if not job.client_name and job.raw_text:
                        # Arabic: "صاحب المشروع" pattern
                        ar_match = re.search(
                            r"صاحب المشروع[:\s]+([^\n]{2,40})", job.raw_text
                        )
                        if ar_match:
                            job.client_name = ar_match.group(1).strip()

                    if job.client_name:
                        logger.info("[JobScraper] 👤 Client: %s", job.client_name)
                except Exception:
                    pass  # Client name is optional

            except Exception as exc:
                logger.error("[JobScraper] Failed to load page %s: %s", url, exc)
            finally:
                browser.close()

    except Exception as exc:
        logger.error("[JobScraper] Playwright launch error: %s", exc)

    return job
