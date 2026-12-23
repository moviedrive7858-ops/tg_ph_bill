import aiosqlite
import random
from datetime import datetime, timedelta

DB_NAME = "bot_database.db"

PRIZES = [0, 50, 100, 150, 200, 300, 500, 1000]
WEIGHTS = [52.0, 28.0, 9.5, 4.5, 3.0, 1.6, 1.0, 0.4]

PITY_PRIZES = [50, 100, 150]
PITY_WEIGHTS = [70.0, 22.0, 8.0]

def get_db():
    return aiosqlite.connect(DB_NAME, timeout=30.0)

async def init_db():
    async with get_db() as db:
        await db.execute("PRAGMA journal_mode=WAL;")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                coins INTEGER DEFAULT 0,
                tokens INTEGER DEFAULT 0,
                consecutive_losses INTEGER DEFAULT 0,
                daily_spins INTEGER DEFAULT 0,
                last_spin_date TEXT,
                invite_link TEXT
            )
        """)
        try:
            await db.execute("ALTER TABLE users ADD COLUMN invite_link TEXT")
        except Exception:
            pass

        await db.execute("""
            CREATE TABLE IF NOT EXISTS invited_members (
                user_id INTEGER PRIMARY KEY,
                inviter_id INTEGER NOT NULL,
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS invite_links (
                invite_link TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS redemptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                reward_type TEXT DEFAULT 'bill',
                operator TEXT,
                phone TEXT,
                status TEXT DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        try:
            await db.execute("ALTER TABLE redemptions ADD COLUMN reward_type TEXT DEFAULT 'bill'")
        except Exception:
            pass

        await db.execute("""
            CREATE TABLE IF NOT EXISTS transfers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_id INTEGER NOT NULL,
                receiver_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                fee INTEGER DEFAULT 10,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        try:
            await db.execute("ALTER TABLE transfers ADD COLUMN fee INTEGER DEFAULT 10")
        except Exception:
            pass

        await db.execute("""
            CREATE TABLE IF NOT EXISTS duels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                player1_id INTEGER NOT NULL,
                player2_id INTEGER NOT NULL,
                winner_id INTEGER NOT NULL,
                win_amount INTEGER DEFAULT 45,
                loss_amount INTEGER DEFAULT 50,
                match_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        try:
            await db.execute("ALTER TABLE duels ADD COLUMN match_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE duels ADD COLUMN win_amount INTEGER DEFAULT 45")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE duels ADD COLUMN loss_amount INTEGER DEFAULT 50")
        except Exception:
            pass

        await db.execute("""
            CREATE TABLE IF NOT EXISTS expense_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                amount INTEGER NOT NULL,
                month_key TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.commit()

async def get_or_create_user(user_id: int, username: str, first_name: str):
    u_name = username or ""
    f_name = first_name or "User"
    async with get_db() as db:
        await db.execute(
            """
            INSERT INTO users (user_id, username, first_name) 
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = COALESCE(NULLIF(excluded.username, ''), users.username),
                first_name = COALESCE(NULLIF(excluded.first_name, ''), users.first_name)
            """,
            (user_id, u_name, f_name)
        )
        await db.commit()
        cursor = await db.execute(
            "SELECT user_id, username, first_name, coins, tokens, consecutive_losses, invite_link FROM users WHERE user_id = ?",
            (user_id,)
        )
        return await cursor.fetchone()

async def save_user_invite_link(user_id: int, invite_link: str):
    async with get_db() as db:
        await db.execute("UPDATE users SET invite_link = ? WHERE user_id = ?", (invite_link, user_id))
        await db.execute(
            "INSERT OR REPLACE INTO invite_links (invite_link, user_id) VALUES (?, ?)",
            (invite_link, user_id)
        )
        await db.commit()

async def get_inviter_by_link(invite_link: str):
    async with get_db() as db:
        cursor = await db.execute("SELECT user_id FROM invite_links WHERE invite_link = ?", (invite_link,))
        row = await cursor.fetchone()
        return row[0] if row else None

async def add_coins(user_id: int, amount: int):
    async with get_db() as db:
        await db.execute("UPDATE users SET coins = coins + ? WHERE user_id = ?", (amount, user_id))
        await db.commit()
        cursor = await db.execute("SELECT coins FROM users WHERE user_id = ?", (user_id,))
        res = await cursor.fetchone()
        return res[0] if res else 0

async def add_tokens(user_id: int, amount: int):
    async with get_db() as db:
        await db.execute("UPDATE users SET tokens = tokens + ? WHERE user_id = ?", (amount, user_id))
        await db.commit()
        cursor = await db.execute("SELECT tokens FROM users WHERE user_id = ?", (user_id,))
        res = await cursor.fetchone()
        return res[0] if res else 0

async def deduct_coins(user_id: int, amount: int, min_remaining: int = 0) -> tuple[bool, int]:
    async with get_db() as db:
        cursor = await db.execute(
            "UPDATE users SET coins = coins - ? WHERE user_id = ? AND (coins - ?) >= ?",
            (amount, user_id, amount, min_remaining)
        )
        await db.commit()
        success = (cursor.rowcount > 0)
        c = await db.execute("SELECT coins FROM users WHERE user_id = ?", (user_id,))
        row = await c.fetchone()
        current = row[0] if row else 0
        return success, current

async def deduct_tokens(user_id: int, amount: int) -> int:
    async with get_db() as db:
        await db.execute("UPDATE users SET tokens = MAX(0, tokens - ?) WHERE user_id = ?", (amount, user_id))
        await db.commit()
        cursor = await db.execute("SELECT tokens FROM users WHERE user_id = ?", (user_id,))
        row = await cursor.fetchone()
        return row[0] if row else 0

async def record_invitation(inviter_id: int, new_member_id: int) -> tuple[bool, int]:
    if inviter_id == new_member_id:
        return False, 0
    async with get_db() as db:
        cursor = await db.execute("SELECT user_id FROM invited_members WHERE user_id = ?", (new_member_id,))
        if await cursor.fetchone():
            return False, 0
        
        await db.execute("INSERT OR IGNORE INTO invited_members (user_id, inviter_id) VALUES (?, ?)", (new_member_id, inviter_id))
        count_cursor = await db.execute("SELECT COUNT(*) FROM invited_members WHERE inviter_id = ?", (inviter_id,))
        total_invites = (await count_cursor.fetchone())[0]
        
        token_added = False
        if total_invites % 2 == 0:
            await db.execute("UPDATE users SET tokens = tokens + 1 WHERE user_id = ?", (inviter_id,))
            token_added = True
            
        await db.commit()
        return token_added, total_invites

async def spin_wheel(user_id: int, is_owner: bool = False):
    today = datetime.now().strftime("%Y-%m-%d")
    async with get_db() as db:
        cursor = await db.execute("SELECT tokens, consecutive_losses, coins FROM users WHERE user_id = ?", (user_id,))
        user = await cursor.fetchone()
        if not user:
            return "NO_TOKEN", 0
        tokens, losses, coins = user

        if not is_owner and coins >= 10000:
            return "MAX_BALANCE_REACHED", coins

        if tokens < 1:
            return "NO_TOKEN", 0

        if losses >= 2:
            prize = random.choices(PITY_PRIZES, weights=PITY_WEIGHTS, k=1)[0]
            new_losses = 0
        else:
            prize = random.choices(PRIZES, weights=WEIGHTS, k=1)[0]
            new_losses = losses + 1 if prize == 0 else 0

        cursor = await db.execute("""
            UPDATE users 
            SET tokens = tokens - 1, 
                coins = coins + ?, 
                consecutive_losses = ?, 
                last_spin_date = ? 
            WHERE user_id = ? AND tokens >= 1
        """, (prize, new_losses, today, user_id))
        
        if cursor.rowcount == 0:
            return "NO_TOKEN", 0
            
        await db.commit()
        cursor = await db.execute("SELECT coins, tokens FROM users WHERE user_id = ?", (user_id,))
        res = await cursor.fetchone()
        return prize, res

async def transfer_gift_coins(sender_id: int, receiver_id: int, is_owner: bool = False):
    """လက်ခံသူ +50 Coins၊ လွှဲသူထံမှ 60 Coins (50 + fee 10) နုတ်ယူမည်"""
    send_amount = 50
    fee_amount = 10
    total_deduct = send_amount + fee_amount  # 60

    today_start = datetime.now().strftime("%Y-%m-%d 00:00:00")
    cooldown_ago = (datetime.now() - timedelta(hours=20)).strftime("%Y-%m-%d %H:%M:%S")

    async with get_db() as db:
        c = await db.execute("SELECT coins FROM users WHERE user_id = ?", (sender_id,))
        row = await c.fetchone()
        sender_coins = row[0] if row else 0

        if not is_owner:
            if sender_coins - total_deduct < 300:
                return False, "INSUFFICIENT_BALANCE", sender_coins

            c = await db.execute(
                "SELECT COUNT(*) FROM transfers WHERE sender_id = ? AND receiver_id = ? AND created_at >= ?",
                (sender_id, receiver_id, cooldown_ago)
            )
            if (await c.fetchone())[0] > 0:
                return False, "COOLDOWN_20H", sender_coins

            c = await db.execute(
                "SELECT COUNT(DISTINCT receiver_id) FROM transfers WHERE sender_id = ? AND created_at >= ?",
                (sender_id, today_start)
            )
            if (await c.fetchone())[0] >= 5:
                return False, "DAILY_LIMIT_REACHED", sender_coins

            cursor = await db.execute(
                "UPDATE users SET coins = coins - ? WHERE user_id = ? AND coins >= ?",
                (total_deduct, sender_id, 300 + total_deduct)
            )
            if cursor.rowcount == 0:
                return False, "INSUFFICIENT_BALANCE", sender_coins
        else:
            cursor = await db.execute(
                "UPDATE users SET coins = coins - ? WHERE user_id = ? AND coins >= ?",
                (total_deduct, sender_id, total_deduct)
            )
            if cursor.rowcount == 0:
                return False, "OWNER_INSUFFICIENT", sender_coins

        await db.execute("UPDATE users SET coins = coins + ? WHERE user_id = ?", (send_amount, receiver_id))
        await db.execute(
            "INSERT INTO transfers (sender_id, receiver_id, amount, fee) VALUES (?, ?, ?, ?)",
            (sender_id, receiver_id, send_amount, fee_amount)
        )
        await db.commit()

        c = await db.execute("SELECT coins FROM users WHERE user_id = ?", (sender_id,))
        new_sender_coins = (await c.fetchone())[0]
        return True, "SUCCESS", new_sender_coins

async def check_duel_eligibility(player1_id: int, player2_id: int, owner_id: int = 0):
    async with get_db() as db:
        c1 = await db.execute("SELECT coins FROM users WHERE user_id = ?", (player1_id,))
        c2 = await db.execute("SELECT coins FROM users WHERE user_id = ?", (player2_id,))
        r1, r2 = await c1.fetchone(), await c2.fetchone()

        p1_coins = r1[0] if r1 else 0
        p2_coins = r2[0] if r2 else 0

        if player1_id == owner_id:
            if p1_coins < 250:
                return False, "OWNER_INSUFFICIENT"
        else:
            if p1_coins < 350:
                return False, "P1_INSUFFICIENT"

        if player2_id == owner_id:
            if p2_coins < 250:
                return False, "OWNER_INSUFFICIENT"
        else:
            if p2_coins < 350:
                return False, "P2_INSUFFICIENT"

        return True, "ELIGIBLE"

async def record_duel_match(winner_id: int, loser_id: int, player1_id: int, player2_id: int, win_amount: int = 45, loss_amount: int = 50):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    async with get_db() as db:
        await db.execute("UPDATE users SET coins = coins + ? WHERE user_id = ?", (win_amount, winner_id))
        await db.execute("UPDATE users SET coins = MAX(0, coins - ?) WHERE user_id = ?", (loss_amount, loser_id))
        await db.execute(
            "INSERT INTO duels (player1_id, player2_id, winner_id, win_amount, loss_amount, match_time) VALUES (?, ?, ?, ?, ?, ?)",
            (player1_id, player2_id, winner_id, win_amount, loss_amount, now_str)
        )
        await db.commit()

        c = await db.execute("SELECT coins FROM users WHERE user_id = ?", (winner_id,))
        w_coins = (await c.fetchone())[0]
        c = await db.execute("SELECT coins FROM users WHERE user_id = ?", (loser_id,))
        l_coins = (await c.fetchone())[0]
        return w_coins, l_coins

async def create_redemption(user_id: int, operator: str, phone: str, reward_type: str = "bill"):
    async with get_db() as db:
        cursor = await db.execute(
            "INSERT INTO redemptions (user_id, reward_type, operator, phone, status) VALUES (?, ?, ?, ?, 'pending')",
            (user_id, reward_type, operator, phone)
        )
        await db.commit()
        return cursor.lastrowid

async def approve_redemption(redemption_id: int):
    async with get_db() as db:
        cursor = await db.execute("SELECT user_id, operator, phone, status, reward_type FROM redemptions WHERE id = ?", (redemption_id,))
        row = await cursor.fetchone()
        if row and row[3] == "pending":
            await db.execute("UPDATE redemptions SET status = 'approved' WHERE id = ?", (redemption_id,))
            await db.commit()
            return row
        return None

async def get_user_pending_redemptions(user_id: int):
    async with get_db() as db:
        cursor = await db.execute(
            "SELECT operator, phone, created_at, reward_type FROM redemptions WHERE user_id = ? AND status = 'pending' ORDER BY id DESC",
            (user_id,)
        )
        return await cursor.fetchall()

async def get_top_15():
    async with get_db() as db:
        cursor = await db.execute("SELECT user_id, first_name, username, coins, tokens FROM users ORDER BY coins DESC LIMIT 15")
        return await cursor.fetchall()

async def get_user_rank(user_id: int):
    async with get_db() as db:
        c = await db.execute("SELECT coins FROM users WHERE user_id = ?", (user_id,))
        row = await c.fetchone()
        if not row:
            return None
        user_coins = row[0]
        c_rank = await db.execute("SELECT COUNT(*) + 1 FROM users WHERE coins > ?", (user_coins,))
        return (await c_rank.fetchone())[0]

async def get_user_detail(user_id: int):
    seven_days_ago = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    async with get_db() as db:
        cursor = await db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        user = await cursor.fetchone()
        if not user:
            return None
        c_cursor = await db.execute(
            "SELECT COUNT(*) FROM invited_members WHERE inviter_id = ? AND joined_at >= ?",
            (user_id, seven_days_ago)
        )
        inv_count = (await c_cursor.fetchone())[0]
        return user, inv_count

async def get_user_by_username(username: str):
    clean_un = username.lstrip("@").strip()
    async with get_db() as db:
        cursor = await db.execute("SELECT user_id FROM users WHERE LOWER(username) = LOWER(?)", (clean_un,))
        row = await cursor.fetchone()
        return row[0] if row else None

async def record_expense(amount: int):
    current_month = datetime.now().strftime("%Y-%m")
    async with get_db() as db:
        await db.execute(
            "INSERT INTO expense_logs (amount, month_key) VALUES (?, ?)",
            (amount, current_month)
        )
        await db.commit()

async def get_financial_summary(owner_id: int = 0):
    current_month = datetime.now().strftime("%Y-%m")
    async with get_db() as db:
        c_month = await db.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM expense_logs WHERE month_key = ?",
            (current_month,)
        )
        monthly_spent = (await c_month.fetchone())[0]

        c_total = await db.execute("SELECT COALESCE(SUM(amount), 0) FROM expense_logs")
        total_spent = (await c_total.fetchone())[0]

        c_users = await db.execute(
            "SELECT COALESCE(SUM(coins), 0) FROM users WHERE user_id != ?",
            (owner_id,)
        )
        member_unclaimed = (await c_users.fetchone())[0]

        return monthly_spent, total_spent, member_unclaimed
