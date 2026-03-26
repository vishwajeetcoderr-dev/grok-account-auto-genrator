import aiosqlite
import secrets
import string
import os
from config import DB_PATH, ACCOUNTS_PER_PAGE


# ─── DATABASE ───────────────────────────────────────────────

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT,
                email TEXT,
                password TEXT,
                status TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.commit()


async def save_account(session_id: str, email: str, password: str, status: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO accounts (session_id, email, password, status) VALUES (?, ?, ?, ?)",
            (session_id, email, password, status)
        )
        await db.commit()


async def fetch_accounts(session_id: str, page: int):
    offset = (page - 1) * ACCOUNTS_PER_PAGE
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT email, password, status FROM accounts WHERE session_id=? LIMIT ? OFFSET ?",
            (session_id, ACCOUNTS_PER_PAGE, offset)
        ) as cursor:
            rows = await cursor.fetchall()
        async with db.execute(
            "SELECT COUNT(*) FROM accounts WHERE session_id=?", (session_id,)
        ) as cursor:
            total = (await cursor.fetchone())[0]
    return rows, total


async def fetch_all_accounts(session_id: str):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT email, password, status FROM accounts WHERE session_id=?", (session_id,)
        ) as cursor:
            return await cursor.fetchall()


async def clear_accounts(session_id: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM accounts WHERE session_id=?", (session_id,))
        await db.commit()


# ─── PASSWORD GENERATOR ─────────────────────────────────────

def generate_password(length: int = 14) -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*"
    while True:
        pwd = ''.join(secrets.choice(alphabet) for _ in range(length))
        # Ensure at least one of each required type
        if (any(c.islower() for c in pwd) and
            any(c.isupper() for c in pwd) and
            any(c.isdigit() for c in pwd) and
            any(c in "!@#$%^&*" for c in pwd)):
            return pwd


# ─── PROXY VALIDATOR ────────────────────────────────────────

def parse_proxy(proxy_str: str) -> dict | None:
    """
    Accepts formats:
      http://user:pass@ip:port
      http://ip:port
      socks5://user:pass@ip:port
    Returns dict for httpx/playwright or None if invalid.
    """
    try:
        proxy_str = proxy_str.strip()
        if not proxy_str.startswith(("http://", "https://", "socks5://")):
            proxy_str = "http://" + proxy_str
        # Basic validation — must have host:port
        from urllib.parse import urlparse
        parsed = urlparse(proxy_str)
        if not parsed.hostname or not parsed.port:
            return None
        return {"server": proxy_str}
    except Exception:
        return None


# ─── TXT FILE BUILDER ───────────────────────────────────────

def build_txt_file(accounts: list, filename: str = "accounts.txt") -> str:
    with open(filename, "w") as f:
        f.write("email:password:status\n")
        f.write("─" * 40 + "\n")
        for email, password, status in accounts:
            f.write(f"{email}:{password}:{status}\n")
    return filename


# ─── PROGRESS BAR ───────────────────────────────────────────

def make_progress_bar(current: int, total: int, length: int = 20) -> str:
    filled = int(length * current / total) if total > 0 else 0
    bar = "█" * filled + "░" * (length - filled)
    percent = int(100 * current / total) if total > 0 else 0
    return f"[{bar}] {percent}%"
