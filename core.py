import asyncio
import random
import string
import re
import requests
from urllib.parse import quote
from playwright.async_api import async_playwright
from config import (
    EMAIL_DOMAIN, EMAIL_INBOX_URL,
    EMAIL_POLL_INTERVAL, EMAIL_POLL_TIMEOUT,
    GROK_SIGNUP_URL
)


# ─── GENERATOR.EMAIL — COOKIE SCRAPING ──────────────────────

def generate_email_address() -> tuple[str, str]:
    """Returns (email_address, username)"""
    username = ''.join(random.choices(string.ascii_lowercase + string.digits, k=12))
    email = f"{username}@{EMAIL_DOMAIN}"
    return email, username


def get_inbox(username: str) -> list[dict]:
    """
    Polls generator.email inbox via cookie trick.
    Returns list of email dicts with 'body' and 'subject'.
    """
    session = requests.Session()
    email = f"{username}@{EMAIL_DOMAIN}"
    encoded = quote(f'["{email}"]')

    session.cookies.set("embx", encoded)
    session.cookies.set("surl", f"{EMAIL_DOMAIN}/{username}")

    try:
        resp = session.get(
            EMAIL_INBOX_URL,
            headers={
                "X-Requested-With": "XMLHttpRequest",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            },
            timeout=10
        )
        if resp.status_code == 200:
            data = resp.json()
            return data if isinstance(data, list) else []
    except Exception:
        pass
    return []


def extract_verification_link(inbox: list[dict]) -> str | None:
    """Scans emails for Grok/xAI verification link."""
    for mail in inbox:
        body = mail.get("body", "") + mail.get("html", "")
        subject = mail.get("subject", "").lower()
        if "x.ai" in subject or "grok" in subject or "verify" in subject or "confirm" in subject:
            links = re.findall(r'https?://[^\s"<>]+x\.ai[^\s"<>]*', body)
            if links:
                return links[0]
            # fallback — any link with 'verify' or 'confirm'
            links = re.findall(r'https?://[^\s"<>]*(verify|confirm)[^\s"<>]*', body)
            if links:
                return links[0]
    return None


async def wait_for_verification_link(username: str) -> str | None:
    """Polls inbox until verification link found or timeout."""
    elapsed = 0
    while elapsed < EMAIL_POLL_TIMEOUT:
        inbox = get_inbox(username)
        link = extract_verification_link(inbox)
        if link:
            return link
        await asyncio.sleep(EMAIL_POLL_INTERVAL)
        elapsed += EMAIL_POLL_INTERVAL
    return None


# ─── GROK REGISTRATION — PLAYWRIGHT ─────────────────────────

async def register_grok_account(email: str, password: str, proxy: dict | None) -> bool:
    """
    Registers a Grok account using Playwright stealth.
    Returns True on success, False on failure.
    """
    try:
        async with async_playwright() as p:
            browser_args = {
                "headless": True,
                "args": [
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-blink-features=AutomationControlled"
                ]
            }
            if proxy:
                browser_args["proxy"] = proxy

            browser = await p.chromium.launch(**browser_args)
            context = await browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/122.0.0.0 Safari/537.36",
                viewport={"width": 1280, "height": 800},
                locale="en-US"
            )

            # Stealth — remove webdriver property
            await context.add_init_script("""
                Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
                window.chrome = { runtime: {} };
                Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3] });
                Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
            """)

            page = await context.new_page()
            await page.goto(GROK_SIGNUP_URL, wait_until="networkidle", timeout=30000)

            # Fill email
            await page.wait_for_selector('input[type="email"]', timeout=15000)
            await page.fill('input[type="email"]', email)
            await page.keyboard.press("Enter")
            await asyncio.sleep(2)

            # Fill password
            await page.wait_for_selector('input[type="password"]', timeout=10000)
            await page.fill('input[type="password"]', password)
            await page.keyboard.press("Enter")
            await asyncio.sleep(3)

            await browser.close()
            return True

    except Exception as e:
        return False


# ─── WORKER POOL ─────────────────────────────────────────────

class GeneratorWorker:
    def __init__(self, session_id: str, total: int, num_workers: int,
                 password_mode: str, custom_password: str | None,
                 proxy: dict | None, on_update, on_account_done):
        self.session_id = session_id
        self.total = total
        self.num_workers = num_workers
        self.password_mode = password_mode      # "random" or "custom"
        self.custom_password = custom_password
        self.proxy = proxy
        self.on_update = on_update              # async callback → update progress msg
        self.on_account_done = on_account_done  # async callback → save account to DB

        self.success = 0
        self.failed = 0
        self.completed = 0
        self.worker_status = {i: "⏳ Idle" for i in range(1, num_workers + 1)}
        self.cancelled = False
        self.queue = asyncio.Queue()

    def cancel(self):
        self.cancelled = True

    async def run(self):
        # Fill queue
        for _ in range(self.total):
            await self.queue.put(1)

        workers = [
            asyncio.create_task(self._worker(i))
            for i in range(1, self.num_workers + 1)
        ]
        await asyncio.gather(*workers, return_exceptions=True)

    async def _worker(self, worker_id: int):
        from utils import generate_password

        while not self.queue.empty() and not self.cancelled:
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break

            email, username = generate_email_address()
            password = self.custom_password if self.password_mode == "custom" else generate_password()

            try:
                # Stage 1
                self.worker_status[worker_id] = "📧 Creating email..."
                await self.on_update(self)

                # Stage 2
                self.worker_status[worker_id] = "🌐 Registering on Grok..."
                await self.on_update(self)
                success = await register_grok_account(email, password, self.proxy)

                if not success:
                    raise Exception("Grok registration failed")

                # Stage 3
                self.worker_status[worker_id] = "📬 Waiting for verification email..."
                await self.on_update(self)
                link = await wait_for_verification_link(username)

                if not link:
                    raise Exception("Verification email not received")

                # Stage 4 — visit verification link
                self.worker_status[worker_id] = "✅ Verifying account..."
                await self.on_update(self)
                await self._visit_link(link)

                self.success += 1
                await self.on_account_done(self.session_id, email, password, "SUCCESS")

            except Exception:
                self.failed += 1
                await self.on_account_done(self.session_id, email, password, "FAILED")

            finally:
                self.completed += 1
                self.worker_status[worker_id] = "⏳ Idle"
                await self.on_update(self)
                self.queue.task_done()

    async def _visit_link(self, url: str):
        """Visit verification link headlessly."""
        async with async_playwright() as p:
            browser_args = {"headless": True}
            if self.proxy:
                browser_args["proxy"] = self.proxy
            browser = await p.chromium.launch(**browser_args)
            page = await (await browser.new_context()).new_page()
            await page.goto(url, timeout=20000)
            await asyncio.sleep(2)
            await browser.close()
