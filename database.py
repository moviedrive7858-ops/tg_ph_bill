import aiosqlite
import random
from datetime import datetime, timedelta

DB_NAME = "bot_database.db"

PRIZES = [10, 20, 50, 100, 200, 500, 1000]
WEIGHTS = [35, 30, 18, 10, 4.5, 2.0, 0.5]
MAX_COINS = 10000

async def init_db():
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                coins INTEGER DEFAULT 0,
                tokens INTEGER DEFAULT 0,
                created_at TEXT,
                invite_link TEXT
            )
        """)
        # အရင် backup ဖိုင်ဟောင်းတွေမှာ invite_link column မပါခဲ့ရင် ထပ်တိုးပေးမယ်
        async with db.execute("PRAGMA table_info(users)") as cursor:
            cols = [row[1] for row in await cursor.fetchall()]
        if "invite_link" not in cols:
            await db.execute("ALTER TABLE users ADD COLUMN invite_link TEXT")
        if "tokens" not in cols:
            await db.execute("ALTER TABLE users ADD COLUMN tokens INTEGER DEFAULT 0")
        if "coins" not in cols:
            await db.execute("ALTER TABLE users ADD COLUMN coins INTEGER DEFAULT 0")

        await db.execute("""
            CREATE TABLE IF NOT EXISTS invitations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                inviter_id INTEGER,
                invited_id INTEGER UNIQUE,
                created_at TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS redemptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                operator TEXT,
                phone TEXT,
                status TEXT DEFAULT 'pending',
                reward_type TEXT DEFAULT 'bill',
                created_at TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                amount INTEGER,
                month TEXT,
                created_at TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS gift_transfers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_id INTEGER,
                receiver_id INTEGER,
                created_at TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS duel_matches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                winner_id INTEGER,
                loser_id INTEGER,
                p1_id INTEGER,
                p2_id INTEGER,
                win_amount INTEGER,
                loss_amount INTEGER,
                created_at TEXT
            )
        """)
        await db.commit()

async def get_or_create_user(user_id: int, username: str = "", first_name: str = "User"):
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute(
            "SELECT user_id, username, first_name, coins, tokens, created_at, invite_link FROM users WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if row:
            if (username and username != row[1]) or (first_name and first_name != row[2]):
                await db.execute(
                    "UPDATE users SET username = ?, first_name = ? WHERE user_id = ?",
                    (username or row[1], first_name or row[2], user_id)
                )
                await db.commit()
                return (row[0], username or row[1], first_name or row[2], row[3], row[4], row[5], row[6])
            return row

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        await db.execute(
            "INSERT INTO users (user_id, username, first_name, coins, tokens, created_at, invite_link) VALUES (?, ?, ?, 0, 0, ?, NULL)",
            (user_id, username or "", first_name or "User", now_str)
        )
        await db.commit()
        return (user_id, username or "", first_name or "User", 0, 0, now_str, None)

async def save_user_invite_link(user_id: int, invite_link: str):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("UPDATE users SET invite_link = ? WHERE user_id = ?", (invite_link, user_id))
        await db.commit()

async def get_inviter_by_link(invite_link: str):
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT user_id FROM users WHERE invite_link = ?", (invite_link,)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else None

async def get_user_by_username(username: str):
    clean_un = username.lstrip("@").strip().lower()
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT user_id FROM users WHERE LOWER(username) = ?", (clean_un,)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else None

async def get_user_detail(user_id: int):
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute(
            "SELECT user_id, username, first_name, coins, tokens, created_at, invite_link FROM users WHERE user_id = ?",
            (user_id,)
        ) as cursor:
            u = await cursor.fetchone()
        if not u:
            return None
        seven_days_ago = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        async with db.execute(
            "SELECT COUNT(*) FROM invitations WHERE inviter_id = ? AND created_at >= ?",
            (user_id, seven_days_ago)
        ) as cursor:
            inv_count = (await cursor.fetchone())[0]
        return (u, inv_count)

async def add_coins(user_id: int, amount: int) -> int:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("UPDATE users SET coins = MIN(coins + ?, ?) WHERE user_id = ?", (amount, MAX_COINS, user_id))
        await db.commit()
        async with db.execute("SELECT coins FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0

async def deduct_coins(user_id: int, amount: int, min_remaining: int = 0) -> tuple[bool, int]:
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT coins FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
        bal = row[0] if row else 0
        if bal - amount < min_remaining:
            return False, bal
        new_bal = max(0, bal - amount)
        await db.execute("UPDATE users SET coins = ? WHERE user_id = ?", (new_bal, user_id))
        await db.commit()
        return True, new_bal

async def add_tokens(user_id: int, amount: int) -> int:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("UPDATE users SET tokens = tokens + ? WHERE user_id = ?", (amount, user_id))
        await db.commit()
        async with db.execute("SELECT tokens FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0

async def deduct_tokens(user_id: int, amount: int) -> int:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("UPDATE users SET tokens = MAX(0, tokens - ?) WHERE user_id = ?", (amount, user_id))
        await db.commit()
        async with db.execute("SELECT tokens FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0

async def spin_wheel(user_id: int, is_owner: bool = False):
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT coins, tokens FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
        if not row:
            return "NO_TOKEN", (0, 0)
        coins, tokens = row[0], row[1]
        if not is_owner and tokens <= 0:
            return "NO_TOKEN", (coins, tokens)
        if coins >= MAX_COINS:
            return "MAX_BALANCE_REACHED", (coins, tokens)

        prize = random.choices(PRIZES, weights=WEIGHTS, k=1)[0]
        new_coins = min(MAX_COINS, coins + prize)
        new_tokens = tokens if is_owner else max(0, tokens - 1)
        await db.execute(
            "UPDATE users SET coins = ?, tokens = ? WHERE user_id = ?",
            (new_coins, new_tokens, user_id)
        )
        await db.commit()
        return prize, (new_coins, new_tokens)

async def record_invitation(inviter_id: int, invited_id: int) -> bool:
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    async with aiosqlite.connect(DB_NAME) as db:
        try:
            await db.execute(
                "INSERT INTO invitations (inviter_id, invited_id, created_at) VALUES (?, ?, ?)",
                (inviter_id, invited_id, now_str)
            )
            async with db.execute("SELECT COUNT(*) FROM invitations WHERE inviter_id = ?", (inviter_id,)) as cursor:
                total_inv = (await cursor.fetchone())[0]
            if total_inv % 2 == 0:
                await db.execute("UPDATE users SET tokens = tokens + 1 WHERE user_id = ?", (inviter_id,))
            await db.commit()
            return True
        except aiosqlite.IntegrityError:
            return False

async def transfer_gift_coins(sender_id: int, receiver_id: int, is_owner: bool = False):
    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT coins FROM users WHERE user_id = ?", (sender_id,)) as cursor:
            s_row = await cursor.fetchone()
        s_coins = s_row[0] if s_row else 0

        if is_owner:
            if s_coins < 50:
                return False, "OWNER_INSUFFICIENT", s_coins
            await db.execute("UPDATE users SET coins = coins - 50 WHERE user_id = ?", (sender_id,))
            await db.execute("UPDATE users SET coins = MIN(coins + 50, ?) WHERE user_id = ?", (MAX_COINS, receiver_id))
            await db.commit()
            return True, "OK", s_coins - 50

        if s_coins < 360:
            return False, "INSUFFICIENT_BALANCE", s_coins

        cooldown_cutoff = (now - timedelta(hours=20)).strftime("%Y-%m-%d %H:%M:%S")
        async with db.execute(
            "SELECT COUNT(*) FROM gift_transfers WHERE sender_id = ? AND receiver_id = ? AND created_at >= ?",
            (sender_id, receiver_id, cooldown_cutoff)
        ) as cursor:
            if (await cursor.fetchone())[0] > 0:
                return False, "COOLDOWN_20H", s_coins

        day_start = now.strftime("%Y-%m-%d 00:00:00")
        async with db.execute(
            "SELECT COUNT(*) FROM gift_transfers WHERE sender_id = ? AND created_at >= ?",
            (sender_id, day_start)
        ) as cursor:
            if (await cursor.fetchone())[0] >= 5:
                return False, "DAILY_LIMIT_REACHED", s_coins

        await db.execute("UPDATE users SET coins = coins - 60 WHERE user_id = ?", (sender_id,))
        await db.execute("UPDATE users SET coins = MIN(coins + 50, ?) WHERE user_id = ?", (MAX_COINS, receiver_id))
        await db.execute(
            "INSERT INTO gift_transfers (sender_id, receiver_id, created_at) VALUES (?, ?, ?)",
            (sender_id, receiver_id, now_str)
        )
        await db.commit()
        return True, "OK", s_coins - 60

async def check_duel_eligibility(p1_id: int, p2_id: int, owner_id: int = 0) -> tuple[bool, str]:
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT user_id, coins FROM users WHERE user_id IN (?, ?)", (p1_id, p2_id)) as cursor:
            rows = {r[0]: r[1] for r in await cursor.fetchall()}
    p1_min = 250 if p1_id == owner_id else 350
    p2_min = 250 if p2_id == owner_id else 350
    if rows.get(p1_id, 0) < p1_min or rows.get(p2_id, 0) < p2_min:
        return False, "INSUFFICIENT"
    return True, "OK"

async def record_duel_match(winner_id: int, loser_id: int, p1_id: int, p2_id: int, win_amount: int, loss_amount: int):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("UPDATE users SET coins = MIN(coins + ?, ?) WHERE user_id = ?", (win_amount, MAX_COINS, winner_id))
        await db.execute("UPDATE users SET coins = MAX(0, coins - ?) WHERE user_id = ?", (loss_amount, loser_id))
        await db.execute(
            "INSERT INTO duel_matches (winner_id, loser_id, p1_id, p2_id, win_amount, loss_amount, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (winner_id, loser_id, p1_id, p2_id, win_amount, loss_amount, now_str)
        )
        await db.commit()

async def create_redemption(user_id: int, operator: str, phone: str, reward_type: str = "bill") -> int:
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "INSERT INTO redemptions (user_id, operator, phone, status, reward_type, created_at) VALUES (?, ?, ?, 'pending', ?, ?)",
            (user_id, operator, phone, reward_type, now_str)
        )
        await db.commit()
        return cursor.lastrowid

async def approve_redemption(redemption_id: int):
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute(
            "SELECT user_id, operator, phone, status, reward_type FROM redemptions WHERE id = ?",
            (redemption_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if not row or row[3] != "pending":
            return None
        await db.execute("UPDATE redemptions SET status = 'approved' WHERE id = ?", (redemption_id,))
        await db.commit()
        return row

async def get_user_pending_redemptions(user_id: int):
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute(
            "SELECT operator, phone, status, reward_type FROM redemptions WHERE user_id = ? AND status = 'pending' ORDER BY id DESC",
            (user_id,)
        ) as cursor:
            return await cursor.fetchall()

async def record_expense(amount: int):
    now = datetime.now()
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "INSERT INTO expenses (amount, month, created_at) VALUES (?, ?, ?)",
            (amount, now.strftime("%Y-%m"), now.strftime("%Y-%m-%d %H:%M:%S"))
        )
        await db.commit()

async def get_financial_summary(owner_id: int = 0):
    month_str = datetime.now().strftime("%Y-%m")
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE month = ?", (month_str,)) as cursor:
            monthly_spent = (await cursor.fetchone())[0]
        async with db.execute("SELECT COALESCE(SUM(amount), 0) FROM expenses") as cursor:
            total_spent = (await cursor.fetchone())[0]
        async with db.execute("SELECT COALESCE(SUM(coins), 0) FROM users WHERE user_id != ?", (owner_id,)) as cursor:
            member_unclaimed = (await cursor.fetchone())[0]
        return monthly_spent, total_spent, member_unclaimed

async def get_top_15():
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute(
            "SELECT user_id, first_name, username, coins, tokens FROM users ORDER BY coins DESC LIMIT 15"
        ) as cursor:
            return await cursor.fetchall()

async def get_user_rank(user_id: int) -> int:
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT coins FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
        if not row:
            return 0
        async with db.execute("SELECT COUNT(*) FROM users WHERE coins > ?", (row[0],)) as cursor:
            return (await cursor.fetchone())[0] + 1
