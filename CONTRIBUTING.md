# Contributing to HireWire

Thanks for your interest in improving HireWire — an autonomous scout that
monitors freelance platforms (Mostaql, Nafezly, PeoplePerHour, Guru), filters
out unserious clients, analyzes projects with Google Gemini, and delivers
matching opportunities to Telegram.

## Getting started

1. Fork the repository and clone your fork.
2. Copy `.env.example` to `.env` and fill in your own values.
   Never commit real API keys or bot tokens.
3. Install the Python dependencies and Playwright browsers as described in
   the README.
4. Run the bot locally against your own Telegram chat before opening a PR.

## Making changes

- Keep changes focused: one fix or feature per pull request.
- Scrapers are fragile by nature. If a platform changes its markup, include
  the selector you changed and how you verified the new one.
- Do not commit logs, databases (`*.db`), or test output artifacts.
- Run a syntax check before submitting:

  ```bash
  python -m py_compile main.py scraper.py ai_agent.py config.py models.py
  ```

## Pull requests

- Describe what changed and why, and note how you tested it.
- If your change affects filtering or scheduling behavior, say so explicitly
  so existing users know what to expect after updating.

## Reporting issues

Open an issue with the platform involved, what you expected, what actually
happened, and any relevant (sanitized) log lines. Never paste your
`GEMINI_API_KEY` or `TELEGRAM_BOT_TOKEN` into an issue.
