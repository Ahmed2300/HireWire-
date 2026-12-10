"""
HireWire — Main Orchestrator & Scheduler
Ties all components together into a self-sustaining automation loop.
"""

import time
import signal
import sys

from config import (
    logger,
    validate_config,
    MOSTAQL_URL,
    NAFEZLY_URL,
    PPH_URL,
    GURU_URL,
    AI_CRITERIA,
    INTERVAL_MINUTES,
)
from database import init_db, is_processed, mark_as_processed, cleanup_old_entries, get_stats
from scraper import scrape_mostaql, scrape_nafezly, scrape_pph, scrape_guru
from ai_agent import analyze_projects
from notifier import send_report, send_alert, send_startup_ping
from telegram_bot import start_listener_thread, stop_listener
from smart_scheduler import SmartScheduler


# ---------------------------------------------------------------------------
# Graceful Shutdown
# ---------------------------------------------------------------------------
_running = True


def _shutdown_handler(signum: int, frame: object) -> None:
    """Handle Ctrl+C gracefully."""
    global _running
    _running = False
    stop_listener()
    logger.info("\n🛑 Shutdown signal received. Finishing current cycle...")


signal.signal(signal.SIGINT, _shutdown_handler)
signal.signal(signal.SIGTERM, _shutdown_handler)


# ---------------------------------------------------------------------------
# Main Job
# ---------------------------------------------------------------------------
def job() -> bool:
    """
    Execute one full automation cycle:
    1. Scrape listing pages platform by platform
    2. Visit each project page to check client hiring rate
    3. Filter against SQLite memory (skip already-seen)
    4. Send serious projects to Gemini AI
    5. Deliver the report to Telegram immediately for that platform
    6. Save processed URLs to database
    """
    logger.info("")
    logger.info("━" * 60)
    logger.info("🔄 Starting Automation Cycle: %s", time.strftime("%Y-%m-%d %H:%M"))
    logger.info("━" * 60)

    try:
        platforms = [
            ("Mostaql", scrape_mostaql, MOSTAQL_URL),
            ("Nafezly", scrape_nafezly, NAFEZLY_URL),
            ("PeoplePerHour", scrape_pph, PPH_URL),
            ("Guru", scrape_guru, GURU_URL),
        ]

        total_processed_overall = 0

        for name, scraper_func, url in platforms:
            logger.info("[Main] 🔍 Scraping %s...", name)
            try:
                result = scraper_func(url)

                if result.total_on_page == 0:
                    logger.warning("[Main] [%s] No projects found on this platform. Site may be down or empty.", name)
                    continue

                # --- Step 2: Filter against memory ---
                new_projects = []
                already_seen = 0
                for project in result.projects:
                    if is_processed(project.url):
                        already_seen += 1
                    else:
                        new_projects.append(project)

                logger.info(
                    "[Main] [%s] %d total recent projects, %d are NEW (unseen), %d already in DB",
                    name, len(result.projects), len(new_projects), already_seen,
                )

                if not new_projects:
                    logger.info("[Main] [%s] No new serious projects to analyze. Moving to next platform. 💤", name)
                    continue

                # --- Step 3: AI Analysis ---
                ai_report = analyze_projects(new_projects, AI_CRITERIA)

                # --- Step 4: Deliver & Save ---
                if ai_report and len(ai_report) > 20:
                    success = send_report(ai_report)

                    if success:
                        # Mark as processed ONLY after successful delivery
                        for project in new_projects:
                            mark_as_processed(
                                url=project.url,
                                title=project.title,
                                hiring_rate=project.client.hiring_rate,
                            )
                        logger.info(
                            "[Main] ✅ [%s] complete — %d projects processed, delivered, and saved.",
                            name, len(new_projects),
                        )
                        total_processed_overall += len(new_projects)
                    else:
                        logger.error(
                            "[Main] ❌ [%s] Failed to send Telegram report. Projects NOT marked as processed.", name
                        )
                else:
                    logger.info("[Main] [%s] AI determined no projects matched your exact criteria.", name)

            except Exception as e:
                logger.error("[Main] ❌ Error processing %s: %s", name, e, exc_info=True)

        if total_processed_overall > 0:
            logger.info("[Main] 🏁 Full cycle finished. Total new projects processed and delivered: %d", total_processed_overall)
        else:
            logger.info("[Main] 💤 Full cycle finished. No new interesting projects found across platforms.")
        return True

    except Exception as exc:
        logger.error("[Main] ❌ Critical error in job cycle: %s", exc, exc_info=True)
        # Try to send error alert via Telegram
        try:
            send_alert(
                f"⚠️ Alert: HireWire Error\n\n"
                f"Error: {str(exc)[:500]}\n"
                f"Time: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                f"The script will retry on the next scheduled cycle."
            )
        except Exception:
            pass  # If Telegram itself is down, just log
        return False


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------
def main() -> None:
    # ── Big ASCII art banner ──
    CYAN    = "\033[96m"
    YELLOW  = "\033[93m"
    MAGENTA = "\033[95m"
    BOLD    = "\033[1m"
    DIM     = "\033[2m"
    RESET   = "\033[0m"

    banner = f"""
{CYAN}{BOLD}
    ██╗  ██╗██╗██████╗ ███████╗██╗    ██╗██╗██████╗ ███████╗
    ██║  ██║██║██╔══██╗██╔════╝██║    ██║██║██╔══██╗██╔════╝
    ███████║██║██████╔╝█████╗  ██║ █╗ ██║██║██████╔╝█████╗  
    ██╔══██║██║██╔══██╗██╔══╝  ██║███╗██║██║██╔══██╗██╔══╝  
    ██║  ██║██║██║  ██║███████╗╚███╔███╔╝██║██║  ██║███████╗
    ╚═╝  ╚═╝╚═╝╚═╝  ╚═╝╚══════╝ ╚══╝╚══╝ ╚═╝╚═╝  ╚═╝╚══════╝
{RESET}
{YELLOW}    ⚡ Autonomous Freelance AI Scout + Interactive Proposal Bot{RESET}
{DIM}    ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━{RESET}
{MAGENTA}    🌐 Mostaql  •  Nafezly  •  PeoplePerHour  •  Guru{RESET}
{DIM}    🧠 Powered by Google Gemini  •  📱 Delivered to Telegram{RESET}
{DIM}    💬 Send a job URL → Get an AI-crafted proposal instantly{RESET}
{DIM}    ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━{RESET}
"""
    print(banner)

    # Validate configuration
    if not validate_config():
        sys.exit(1)

    # Initialize database
    init_db()

    # Cleanup old entries (30+ days)
    cleanup_old_entries(30)

    # Show DB stats
    stats = get_stats()
    logger.info("📊 Database: %d total entries, %d in last 7 days", stats["total_entries"], stats["last_7_days"])

    # Verify Telegram connectivity
    logger.info("[Main] Sending startup ping to Telegram...")
    if send_startup_ping():
        logger.info("[Main] ✅ Telegram connectivity confirmed!")
    else:
        logger.warning("[Main] ⚠️  Could not reach Telegram. Check your BOT_TOKEN and CHAT_ID.")

    # Start the interactive Telegram bot listener in a daemon thread
    logger.info("[Main] Starting interactive Telegram bot listener...")
    bot_thread = start_listener_thread()
    logger.info("[Main] ✅ Bot listener active — send a job URL to get a proposal!")

    # Initialize adaptive smart scheduler
    scheduler = SmartScheduler(min_interval=3, max_interval=30)

    # Run the job immediately on startup
    logger.info("[Main] Running initial scan...")
    if job():
        scheduler.report_success()
    else:
        scheduler.report_error()

    logger.info("[Main] ⏳ SmartScheduler active. Keep this terminal open.")
    logger.info("[Main] 💬 Interactive bot is listening for job URLs.")
    logger.info("[Main] Press Ctrl+C to stop.\n")

    # Keep-alive adaptive loop
    while _running:
        wait_minutes = scheduler.get_interval()
        wait_seconds = wait_minutes * 60
        elapsed = 0
        while _running and elapsed < wait_seconds:
            time.sleep(5)
            elapsed += 5

        if not _running:
            break

        if job():
            scheduler.report_success()
        else:
            scheduler.report_error()

    logger.info("🛑 HireWire stopped gracefully. Goodbye!")


if __name__ == "__main__":
    main()
