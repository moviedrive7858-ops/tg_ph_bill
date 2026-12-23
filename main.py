import os
import hmac
import hashlib
import json
import time
import asyncio
import random
import secrets
import string
import re
import html
import sqlite3
from urllib.parse import parse_qsl
from datetime import datetime
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command, StateFilter
from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, BufferedInputFile, ChatMemberUpdated
from aiogram.fsm.storage.memory import MemoryStorage

import database as db

BOT_TOKEN = os.environ.get("BOT_TOKEN")
OWNER_ID = int(os.environ.get("OWNER_ID", 0))
ADMIN_LOG_GROUP_ID = int(os.environ.get("ADMIN_LOG_GROUP_ID", -1003314192971))
WEBAPP_URL = os.environ.get("WEBAPP_URL", "").rstrip("/")
SHORT_NAME = os.environ.get("SHORT_NAME", "game")

SPIN_GROUP_ID = -1002672484902
GENERAL_TOPIC_ID = 1
GAME_TOPIC_ID = 1328866

if not BOT_TOKEN:
    raise ValueError("ERROR: Render Environment Variables တွင် BOT_TOKEN မသတ်မှတ်ရသေးပါ။")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())
BOT_USERNAME = ""

claim_lock = asyncio.Lock()
duel_lock = asyncio.Lock()
gift_lock = asyncio.Lock()
invite_lock = asyncio.Lock()

active_duels = {}
last_duel_created_time = 0
announcement_queue: asyncio.Queue = asyncio.Queue()

# Telegram Profile Gift Animation Cache
GIFT_MEDIA_MAP = {}        # key -> {"file_id": ..., "thumb_id": ..., "is_tgs": bool}
GIFT_BYTES_CACHE = {}      # file_id -> (bytes, content_type)
GIFT_CACHE_READY = False

MESSAGE_TARGET = 130
CHAT_PARTICIPATION_PERCENT = 0.05

chat_stats = {
    "count": 0,
    "last_user_id": None,
    "user_consecutive_counts": 0,
    "user_counts": {},
    "claim_eligible_counts": {},
    "active_drop_code": None,
    "drop_type": None,
    "drop_message_id": None,
    "claimed_drop_msg_id": None
}

GIFT_ITEMS = {
    "heart": {"name": "💝 အသည်းဖဲကြိုး", "emoji": "💝", "price": 1500, "stars": 15},
    "bear": {"name": "🧸 ဝက်ဝံရုပ်", "emoji": "🧸", "price": 1500, "stars": 15},
    "giftbox": {"name": "🎁 လက်ဆောင်ဘူး", "emoji": "🎁", "price": 2500, "stars": 25},
    "rose": {"name": "🌹 နှင်းဆီပန်း", "emoji": "🌹", "price": 2500, "stars": 25},
    "cake": {"name": "🎂 ကိတ်မုန့်", "emoji": "🎂", "price": 5000, "stars": 50},
    "bouquet": {"name": "💐 ပန်းစည်း", "emoji": "💐", "price": 5000, "stars": 50},
    "rocket": {"name": "🚀 ဒုံးပျံ", "emoji": "🚀", "price": 5000, "stars": 50},
    "champagne": {"name": "🍾 ရှန်ပိန်ပုလင်း", "emoji": "🍾", "price": 5000, "stars": 50},
    "trophy": {"name": "🏆 ဆုဖလား", "emoji": "🏆", "price": 10000, "stars": 100},
    "ring": {"name": "💍 စိန်လက်စွပ်", "emoji": "💍", "price": 10000, "stars": 100},
    "diamond": {"name": "💎 စိန်တုံး", "emoji": "💎", "price": 10000, "stars": 100},
}

SUITS = ["♣️", "♦️", "♥️", "♠️"]
RANKS = ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]
sys_rand = secrets.SystemRandom()

def clean_name(name: str) -> str:
    return html.escape(str(name)) if name else "User"

def generate_drop_code() -> str:
    letters = random.choices(string.ascii_uppercase, k=4)
    digits = random.choices(string.digits, k=3)
    combined = letters + digits
    random.shuffle(combined)
    return "".join(combined)

def get_random_drop_reward() -> tuple:
    reward_types = ["token", "coin_50", "coin_100"]
    reward_weights = [92.0, 6.0, 2.0]
    chosen = random.choices(reward_types, weights=reward_weights, k=1)[0]
    if chosen == "token":
        return "token", "🎟️ Free Spin Token ၁ ခု"
    elif chosen == "coin_50":
        return "coin_50", "🪙 50 Coins"
    else:
        return "coin_100", "💎 100 Coins"

def is_valid_chat_message(text: str) -> bool:
    clean_text = text.strip()
    return not (len(clean_text) < 3 or clean_text.isdigit() or re.fullmatch(r"[\W_]+", clean_text))

def is_general_topic(message: types.Message) -> bool:
    return message.message_thread_id is None or message.message_thread_id == GENERAL_TOPIC_ID

def is_game_topic(message: types.Message) -> bool:
    return message.message_thread_id == GAME_TOPIC_ID

# Telegram Profile Gift များကို ၁ ကြိမ်ပဲ လှမ်းယူပြီး Emoji အလိုက် ချိတ်ပေးမည်
async def load_telegram_gifts_cache():
    global GIFT_CACHE_READY
    if GIFT_CACHE_READY:
        return
    try:
        res = await bot.get_available_gifts()
        available = getattr(res, "gifts", []) or []
        emoji_to_gift = {}
        for g in available:
            st = getattr(g, "sticker", None)
            if not st:
                continue
            em = (getattr(st, "emoji", "") or "").strip()
            if em and em not in emoji_to_gift:
                emoji_to_gift[em] = g

        for key, item in GIFT_ITEMS.items():
            em = item["emoji"]
            matched = emoji_to_gift.get(em)
            if not matched:
                continue
            st = matched.sticker
            thumb = getattr(st, "thumbnail", None)
            GIFT_MEDIA_MAP[key] = {
                "file_id": getattr(st, "file_id", ""),
                "thumb_id": getattr(thumb, "file_id", "") if thumb else "",
                "is_animated": bool(getattr(st, "is_animated", False))
            }
        GIFT_CACHE_READY = True
        print(f"Loaded {len(GIFT_MEDIA_MAP)} Telegram Profile Gift animations.")
    except Exception as e:
        print(f"Load Telegram Gifts Cache Error: {e}")

# FloodWait ကာကွယ်ပြီး Game Topic ထဲ တန်းစီပို့ပေးမယ့် Worker
async def announce_game_topic(text: str, pin: bool = False):
    await announcement_queue.put((text, pin))

async def announcement_worker_task():
    while True:
        text, pin = await announcement_queue.get()
        try:
            msg = await bot.send_message(
                chat_id=SPIN_GROUP_ID,
                message_thread_id=GAME_TOPIC_ID,
                text=text,
                parse_mode="HTML"
            )
            if pin:
                await bot.pin_chat_message(
                    chat_id=SPIN_GROUP_ID,
                    message_id=msg.message_id,
                    disable_notification=True
                )
            await asyncio.sleep(1.2)
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
            await announcement_queue.put((text, pin))
        except Exception as e:
            print(f"Announce Queue Error: {e}")
        finally:
            announcement_queue.task_done()

async def delete_msg_later(chat_id: int, message_id: int, delay: int = 15):
    await asyncio.sleep(delay)
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass

# ==========================================================
# 🔐 Telegram Mini App initData Verification
# ==========================================================
def verify_telegram_init_data(init_data: str) -> dict | None:
    if not init_data:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
        if "hash" not in parsed:
            return None
        received_hash = parsed.pop("hash")
        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        calculated_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated_hash, received_hash):
            return None
        user_json = parsed.get("user")
        return json.loads(user_json) if user_json else None
    except Exception:
        return None

async def auth_user(request: web.Request):
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    user_info = verify_telegram_init_data(init_data)
    if not user_info:
        return None
    uid = int(user_info["id"])
    uname = user_info.get("username", "")
    fname = user_info.get("first_name", "User")
    await db.get_or_create_user(uid, uname, fname)
    return {"id": uid, "username": uname, "first_name": fname}

# ==========================================================
# 🃏 Shan Koe Mee Helpers
# ==========================================================
def get_card_value(rank: str) -> int:
    if rank == "A":
        return 1
    if rank in ["10", "J", "Q", "K"]:
        return 0
    return int(rank)

def calculate_hand_score(hand: list) -> int:
    return sum(get_card_value(c[0]) for c in hand) % 10

def is_natural_win(hand: list) -> bool:
    return len(hand) == 2 and calculate_hand_score(hand) in [8, 9]

def is_three_of_a_kind(hand: list) -> bool:
    return len(hand) == 3 and (hand[0][0] == hand[1][0] == hand[2][0])

def is_same_suit(hand: list) -> bool:
    return len(hand) >= 2 and all(c[1] == hand[0][1] for c in hand)

def get_hand_multiplier(hand: list) -> int:
    if is_three_of_a_kind(hand):
        return 5
    if len(hand) == 3 and is_same_suit(hand):
        return 3
    if len(hand) == 2 and is_same_suit(hand):
        return 2
    return 1

def get_hand_payout_details(hand: list) -> tuple:
    mult = get_hand_multiplier(hand)
    if mult == 5:
        return 5, 200, 225
    elif mult == 3:
        return 3, 120, 135
    elif mult == 2:
        return 2, 80, 90
    return 1, 45, 50

def get_hand_title(hand: list) -> str:
    total_score = calculate_hand_score(hand)
    mult = get_hand_multiplier(hand)
    m_tag = f" ({mult}x)" if mult > 1 else ""
    if is_three_of_a_kind(hand):
        return f"👑 ဇာတ်တူ ၃ ချပ် ({hand[0][0]}){m_tag}"
    if len(hand) == 2 and total_score == 9:
        return f"🔥 ရှမ်းကိုး (၉){m_tag}"
    if len(hand) == 2 and total_score == 8:
        return f"⚡ ရှစ်ဒေါင်း (၈){m_tag}"
    if total_score == 0:
        return f"💀 ဘူး (၀){m_tag}"
    return f"{total_score} မှတ်{m_tag}"

def get_hand_rank(hand: list) -> tuple:
    score = calculate_hand_score(hand)
    is_two = (len(hand) == 2)
    if is_two and score == 9:
        tier = 100
    elif is_two and score == 8:
        tier = 95
    elif is_three_of_a_kind(hand):
        tier = 90
    else:
        tier = (score * 8) + (2 if is_two else 1)
    sorted_cards = tuple(sorted(((RANKS.index(c[0]) * 4) + SUITS.index(c[1]) for c in hand), reverse=True))
    return (tier, sorted_cards)

def compare_shan_hands(p1_hand: list, p2_hand: list) -> str:
    r1, r2 = get_hand_rank(p1_hand), get_hand_rank(p2_hand)
    if r1 > r2:
        return "p1"
    if r2 > r1:
        return "p2"
    return sys_rand.choice(["p1", "p2"])

def deal_duel_hands(challenger_id: int, accepter_id: int):
    deck = [(r, s) for r in RANKS for s in SUITS]
    for _ in range(3):
        sys_rand.shuffle(deck)

    owner_in_match = (challenger_id == OWNER_ID) or (accepter_id == OWNER_ID)
    roll = sys_rand.random()

    if owner_in_match and roll < 0.60:
        if roll < 0.28:
            hand_a = [deck.pop(), deck.pop()]
            hand_b = [deck.pop(), deck.pop()]
            better, other = (hand_a, hand_b) if get_hand_rank(hand_a) >= get_hand_rank(hand_b) else (hand_b, hand_a)
            p1_hand, p2_hand = (better, other) if challenger_id == OWNER_ID else (other, better)
        else:
            opp_hand = [deck.pop(), deck.pop()]
            if is_natural_win(opp_hand):
                deck.extend(opp_hand)
                sys_rand.shuffle(deck)
                opp_hand = [deck.pop(), deck.pop()]
            owner_low = None
            for i in range(len(deck)):
                for j in range(i + 1, len(deck)):
                    cand = [deck[i], deck[j]]
                    if calculate_hand_score(cand) <= 3:
                        owner_low = cand
                        deck.pop(j)
                        deck.pop(i)
                        break
                if owner_low:
                    break
            if not owner_low:
                owner_low = [deck.pop(), deck.pop()]
            win_idx = next((idx for idx, c in enumerate(deck) if get_hand_rank(owner_low + [c]) > get_hand_rank(opp_hand)), None)
            if win_idx is not None:
                win_card = deck.pop(win_idx)
                deck.append(win_card)
            p1_hand, p2_hand = (owner_low, opp_hand) if challenger_id == OWNER_ID else (opp_hand, owner_low)
    else:
        p1_hand = [deck.pop(), deck.pop()]
        p2_hand = [deck.pop(), deck.pop()]
    return p1_hand, p2_hand, deck

async def finalize_duel_match(match_id: str):
    global last_duel_created_time
    duel = active_duels.get(match_id)
    if not duel or duel["status"] == "finished":
        return

    duel["status"] = "finished"
    p1_hand, p2_hand, deck = duel["p1_hand"], duel["p2_hand"], duel["deck"]

    if not (is_natural_win(p1_hand) or is_natural_win(p2_hand)):
        if len(p1_hand) == 2 and calculate_hand_score(p1_hand) <= 3 and deck:
            p1_hand.append(deck.pop())
        if len(p2_hand) == 2 and calculate_hand_score(p2_hand) <= 3 and deck:
            p2_hand.append(deck.pop())

    winner_key = compare_shan_hands(p1_hand, p2_hand)
    if winner_key == "p1":
        w_id, l_id, w_name, l_name, w_hand = duel["p1_id"], duel["p2_id"], duel["p1_name"], duel["p2_name"], p1_hand
    else:
        w_id, l_id, w_name, l_name, w_hand = duel["p2_id"], duel["p1_id"], duel["p2_name"], duel["p1_name"], p2_hand

    mult, win_amt, loss_amt = get_hand_payout_details(w_hand)
    await db.record_duel_match(w_id, l_id, duel["p1_id"], duel["p2_id"], win_amount=win_amt, loss_amount=loss_amt)

    duel["winner_key"] = winner_key
    duel["winner_id"] = w_id
    duel["win_amt"] = win_amt
    duel["mult"] = mult
    duel["finished_at"] = time.time()
    duel["dismissed_by"] = set()
    last_duel_created_time = time.time()

    w_mention = f'<a href="tg://user?id={w_id}">{clean_name(w_name)}</a>'
    l_mention = f'<a href="tg://user?id={l_id}">{clean_name(l_name)}</a>'
    await announce_game_topic(
        f"🃏 {w_mention} သည် {l_mention} ဆီက ရှမ်းကိုးမီးဆော့ရာမှာ <b>+{win_amt:,} Coins</b> အနိုင်ရရှိသွားပါသည်! 👑"
    )

async def auto_resolve_duel_task(match_id: str, delay: int = 20):
    await asyncio.sleep(delay)
    async with duel_lock:
        duel = active_duels.get(match_id)
        if duel and duel["status"] == "playing":
            await finalize_duel_match(match_id)

async def expire_waiting_duel_task(match_id: str, delay: int = 60):
    await asyncio.sleep(delay)
    async with duel_lock:
        duel = active_duels.get(match_id)
        if duel and duel["status"] == "waiting":
            active_duels.pop(match_id, None)

async def cleanup_finished_duels_task():
    while True:
        await asyncio.sleep(5)
        now = time.time()
        async with duel_lock:
            to_del = [
                k for k, v in active_duels.items()
                if v["status"] == "finished" and now - v.get("finished_at", now) > 10
            ]
            for k in to_del:
                active_duels.pop(k, None)

def serialize_duel_for_user(match_id: str, duel: dict, uid: int) -> dict:
    status = duel["status"]
    if status == "waiting":
        return {
            "match_id": match_id,
            "status": "waiting",
            "p1_id": duel["p1_id"],
            "p1_name": duel["p1_name"],
            "is_p1": uid == duel["p1_id"]
        }
    is_p1 = (uid == duel["p1_id"])
    is_p2 = (uid == duel["p2_id"])
    is_player = is_p1 or is_p2

    if status == "playing":
        my_hand = duel["p1_hand"] if is_p1 else (duel["p2_hand"] if is_p2 else [])
        my_score = calculate_hand_score(my_hand) if my_hand else 0
        my_action = duel["p1_action"] if is_p1 else (duel["p2_action"] if is_p2 else False)
        return {
            "match_id": match_id,
            "status": "playing",
            "p1_id": duel["p1_id"],
            "p1_name": duel["p1_name"],
            "p2_id": duel["p2_id"],
            "p2_name": duel["p2_name"],
            "p1_action": duel["p1_action"],
            "p2_action": duel["p2_action"],
            "is_player": is_player,
            "my_hand": my_hand,
            "my_score": my_score,
            "my_title": get_hand_title(my_hand) if my_hand else "",
            "my_action": my_action,
            "can_stand": len(my_hand) == 2 and my_score > 3
        }
    return {
        "match_id": match_id,
        "status": "finished",
        "p1_id": duel["p1_id"],
        "p1_name": duel["p1_name"],
        "p2_id": duel["p2_id"],
        "p2_name": duel["p2_name"],
        "p1_hand": duel["p1_hand"],
        "p2_hand": duel["p2_hand"],
        "p1_title": get_hand_title(duel["p1_hand"]),
        "p2_title": get_hand_title(duel["p2_hand"]),
        "winner_key": duel["winner_key"],
        "winner_id": duel["winner_id"],
        "win_amt": duel["win_amt"],
        "mult": duel["mult"]
    }

# ==========================================================
# 🌐 Mini App API Routes
# ==========================================================
async def serve_index(request):
    html_path = os.path.join(os.path.dirname(__file__), "index.html")
    if os.path.exists(html_path):
        with open(html_path, "r", encoding="utf-8") as f:
            return web.Response(text=f.read(), content_type="text/html")
    return web.Response(text="Bot is running active!")

async def api_gift_media(request):
    file_id = request.match_info.get("file_id", "")
    if not file_id:
        return web.Response(status=404)

    if file_id in GIFT_BYTES_CACHE:
        data, ctype = GIFT_BYTES_CACHE[file_id]
        return web.Response(
            body=data,
            content_type=ctype,
            headers={"Cache-Control": "public, max-age=86400"}
        )

    try:
        file_info = await bot.get_file(file_id)
        buf = await bot.download_file(file_info.file_path)
        data = buf.read()
        fp = (file_info.file_path or "").lower()
        if fp.endswith(".tgs"):
            ctype = "application/octet-stream"
        elif fp.endswith(".webp"):
            ctype = "image/webp"
        else:
            ctype = "image/png"
        GIFT_BYTES_CACHE[file_id] = (data, ctype)
        return web.Response(
            body=data,
            content_type=ctype,
            headers={"Cache-Control": "public, max-age=86400"}
        )
    except Exception as e:
        print(f"Gift Media Proxy Error ({file_id}): {e}")
        return web.Response(status=404)

async def api_me(request):
    user = await auth_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    if not GIFT_CACHE_READY:
        await load_telegram_gifts_cache()

    u = await db.get_or_create_user(user["id"], user["username"], user["first_name"])
    invite_link = u[6]
    if not invite_link:
        try:
            created = await bot.create_chat_invite_link(
                chat_id=SPIN_GROUP_ID,
                name=f"ref_{user['id']}"
            )
            invite_link = created.invite_link
            await db.save_user_invite_link(user["id"], invite_link)
        except Exception as e:
            print(f"Create Invite Link Error: {e}")
            invite_link = f"https://t.me/{BOT_USERNAME}"

    gift_list = []
    for k, v in GIFT_ITEMS.items():
        media = GIFT_MEDIA_MAP.get(k, {})
        fid = media.get("file_id", "")
        tid = media.get("thumb_id", "")
        gift_list.append({
            "key": k,
            "name": v["name"],
            "emoji": v["emoji"],
            "price": v["price"],
            "tgs_url": f"/api/gift-media/{fid}" if (fid and media.get("is_animated")) else "",
            "img_url": f"/api/gift-media/{tid or fid}" if (tid or fid) else ""
        })

    pending = await db.get_user_pending_redemptions(user["id"])
    return web.json_response({
        "user_id": u[0],
        "username": u[1],
        "first_name": u[2],
        "coins": u[3],
        "tokens": u[4],
        "invite_link": invite_link,
        "gift_items": gift_list,
        "pending": [{"operator": op, "phone": ph, "created_at": ca, "type": rt} for op, ph, ca, rt in pending]
    })

async def api_spin(request):
    user = await auth_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    uid = user["id"]
    is_owner = (uid == OWNER_ID)

    result, data = await db.spin_wheel(uid, is_owner=is_owner)
    if result == "NO_TOKEN":
        return web.json_response({"ok": False, "error": "Spin Token မရှိတော့ပါ။ သူငယ်ချင်းများကို ဖိတ်ခေါ်ပေးပါ!"})
    if result == "MAX_BALANCE_REACHED":
        return web.json_response({"ok": False, "error": "သင့်အကောင့်တွင် 10,000 Coins ပြည့်နေပါပြီ။"})

    prize_index = db.PRIZES.index(result) if result in db.PRIZES else 0
    if result > 0:
        w_mention = f"@{html.escape(user['username'])}" if user["username"] else clean_name(user["first_name"])
        is_jackpot = (result == max(db.PRIZES))
        await announce_game_topic(
            f"🎡 <b>{w_mention}</b> သည် Lucky Spin မှ <b>+{result:,} Coins</b> ကံထူးသွားပါသည်! 🎉",
            pin=is_jackpot
        )

    return web.json_response({
        "ok": True,
        "prize": result,
        "prize_index": prize_index,
        "coins": data[0],
        "tokens": data[1]
    })

async def api_top15(request):
    user = await auth_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    rows = await db.get_top_15()
    my_rank = await db.get_user_rank(user["id"])
    return web.json_response({
        "top": [
            {"rank": i, "user_id": r[0], "name": r[1], "username": r[2], "coins": r[3]}
            for i, r in enumerate(rows, 1)
        ],
        "my_rank": my_rank
    })

async def api_redeem(request):
    user = await auth_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    body = await request.json()
    r_type = body.get("type")
    uid = user["id"]

    if r_type == "bill":
        operator = body.get("operator", "").strip()
        phone = re.sub(r"[\s\-]", "", body.get("phone", "").strip())
        if operator not in ["MPT", "ATOM", "Ooredoo", "Mytel"]:
            return web.json_response({"ok": False, "error": "အော်ပရေတာ မှားယွင်းနေပါသည်။"})
        if not re.fullmatch(r"09\d{7,9}", phone):
            return web.json_response({"ok": False, "error": "09 ဖြင့်စသော ဖုန်းနံပါတ် အမှန်ကို ထည့်ပေးပါ။"})
        price = 1000
        success, new_bal = await db.deduct_coins(uid, price, min_remaining=0)
        if not success:
            return web.json_response({"ok": False, "error": "Coins မလုံလောက်ပါ (1,000 Coins လိုအပ်သည်)။"})
        redemption_id = await db.create_redemption(uid, operator, phone, reward_type="bill")
        label = f"📱 ဖုန်းဘေလ် ၁,၀၀၀ ကျပ် ({operator})"
        target_info = phone
    elif r_type == "gift":
        item_key = body.get("item_key", "")
        target_un = body.get("username", "").strip().split()[0] if body.get("username") else ""
        if item_key not in GIFT_ITEMS:
            return web.json_response({"ok": False, "error": "Gift ရွေးချယ်မှု မှားယွင်းနေပါသည်။"})
        if not target_un.startswith("@"):
            target_un = f"@{target_un}"
        if len(target_un) < 4:
            return web.json_response({"ok": False, "error": "Telegram Username အမှန်ကို ထည့်ပေးပါ။"})
        item = GIFT_ITEMS[item_key]
        price = item["price"]
        success, new_bal = await db.deduct_coins(uid, price, min_remaining=0)
        if not success:
            return web.json_response({"ok": False, "error": f"{item['name']} လဲရန် {price:,} Coins လိုအပ်ပါသည်။"})
        redemption_id = await db.create_redemption(uid, item["name"], target_un, reward_type="gift")
        label = f"{item['name']} ({price:,} Coins)"
        target_info = target_un
    else:
        return web.json_response({"ok": False, "error": "Invalid request"})

    admin_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ ပေးပို့ပြီးပြီ", callback_data=f"approve_{redemption_id}")]
    ])
    safe_uname = f"@{html.escape(user['username'])}" if user["username"] else clean_name(user["first_name"])
    admin_log = (
        f"🔔 <b>[Redeem Order အသစ်]</b>\n\n"
        f"👤 အကောင့်: {safe_uname} (<code>{uid}</code>)\n"
        f"🎁 အမျိုးအစား: {label}\n"
        f"📞/🔗 အချက်အလက်: <code>{html.escape(target_info)}</code>\n"
        f"📅 အချိန်: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    )
    try:
        await bot.send_message(chat_id=ADMIN_LOG_GROUP_ID or OWNER_ID, text=admin_log, reply_markup=admin_kb, parse_mode="HTML")
    except Exception as e:
        print(f"Admin Log Error: {e}")

    return web.json_response({"ok": True, "coins": new_bal})

async def api_duel_state(request):
    user = await auth_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    uid = user["id"]
    async with duel_lock:
        my_match_id = None
        my_duel = None
        waiting_rooms = []

        for mid, duel in active_duels.items():
            if uid in [duel.get("p1_id"), duel.get("p2_id")]:
                if duel["status"] == "finished" and uid in duel.get("dismissed_by", set()):
                    continue
                my_match_id = mid
                my_duel = duel
                break
            elif duel["status"] == "waiting":
                waiting_rooms.append({
                    "match_id": mid,
                    "p1_id": duel["p1_id"],
                    "p1_name": duel["p1_name"],
                    "created_at": duel.get("created_at", 0)
                })

        if my_duel:
            return web.json_response({
                "duel": serialize_duel_for_user(my_match_id, my_duel, uid),
                "waiting_rooms": []
            })

        return web.json_response({
            "duel": None,
            "waiting_rooms": waiting_rooms
        })

async def api_duel_dismiss(request):
    user = await auth_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    uid = user["id"]
    async with duel_lock:
        for mid, duel in list(active_duels.items()):
            if duel["status"] == "finished" and uid in [duel.get("p1_id"), duel.get("p2_id")]:
                duel.setdefault("dismissed_by", set()).add(uid)
                if len(duel["dismissed_by"]) >= 2:
                    active_duels.pop(mid, None)
    return web.json_response({"ok": True})

async def api_duel_create(request):
    user = await auth_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    uid = user["id"]
    is_owner = (uid == OWNER_ID)
    async with duel_lock:
        for mid, duel in active_duels.items():
            if uid in [duel.get("p1_id"), duel.get("p2_id")]:
                if duel["status"] == "finished" and uid in duel.get("dismissed_by", set()):
                    continue
                return web.json_response({"ok": False, "error": "သင်သည် အခြားစားပွဲတစ်ခုတွင် ပါဝင်နေပြီးသား ဖြစ်ပါသည်။"})

        u = await db.get_or_create_user(uid, user["username"], user["first_name"])
        min_req = 250 if is_owner else 350
        if u[3] < min_req:
            return web.json_response({"ok": False, "error": f"အနည်းဆုံး {min_req} Coins ရှိမှသာ ကစားနိုင်ပါသည်။"})

        mid = f"d_{uid}_{int(time.time() * 1000)}"
        active_duels[mid] = {
            "status": "waiting",
            "p1_id": uid,
            "p1_name": user["first_name"],
            "created_at": time.time()
        }
        asyncio.create_task(expire_waiting_duel_task(mid, delay=60))
        return web.json_response({"ok": True, "duel": serialize_duel_for_user(mid, active_duels[mid], uid)})

async def api_duel_join(request):
    user = await auth_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    uid = user["id"]
    try:
        body = await request.json()
    except Exception:
        body = {}
    target_mid = body.get("match_id")

    async with duel_lock:
        for mid, duel in active_duels.items():
            if uid in [duel.get("p1_id"), duel.get("p2_id")]:
                if duel["status"] == "finished" and uid in duel.get("dismissed_by", set()):
                    continue
                return web.json_response({"ok": False, "error": "သင်သည် အခြားစားပွဲတစ်ခုတွင် ပါဝင်နေပြီးသား ဖြစ်ပါသည်။"})

        if target_mid and target_mid in active_duels:
            mid = target_mid
            duel = active_duels[mid]
        else:
            found = next(((m, d) for m, d in active_duels.items() if d["status"] == "waiting"), None)
            if not found:
                return web.json_response({"ok": False, "error": "စိန်ခေါ်ထားသော စားပွဲ မရှိတော့ပါ။"})
            mid, duel = found

        if duel["status"] != "waiting":
            return web.json_response({"ok": False, "error": "ဤပွဲစဉ် စတင်နေပါပြီ။"})
        if duel["p1_id"] == uid:
            return web.json_response({"ok": False, "error": "မိမိဖွင့်ထားသော စားပွဲကို ပြန်ဝင်၍မရပါ။"})

        eligible, _ = await db.check_duel_eligibility(duel["p1_id"], uid, owner_id=OWNER_ID)
        if not eligible:
            return web.json_response({"ok": False, "error": "ကစားသူတစ်ဦးတွင် Coins မလုံလောက်ပါ။"})

        p1_hand, p2_hand, deck = deal_duel_hands(duel["p1_id"], uid)
        duel.update({
            "status": "playing",
            "p2_id": uid,
            "p2_name": user["first_name"],
            "p1_hand": p1_hand,
            "p2_hand": p2_hand,
            "deck": deck,
            "p1_action": is_natural_win(p1_hand),
            "p2_action": is_natural_win(p2_hand),
        })
        if is_natural_win(p1_hand) or is_natural_win(p2_hand):
            await finalize_duel_match(mid)
        else:
            asyncio.create_task(auto_resolve_duel_task(mid, delay=20))
        return web.json_response({"ok": True, "duel": serialize_duel_for_user(mid, duel, uid)})

async def api_duel_action(request):
    user = await auth_user(request)
    if not user:
        return web.json_response({"error": "Unauthorized"}, status=401)
    body = await request.json()
    action = body.get("action")
    uid = user["id"]

    async with duel_lock:
        found = next(((m, d) for m, d in active_duels.items() if d["status"] == "playing" and uid in [d.get("p1_id"), d.get("p2_id")]), None)
        if not found:
            return web.json_response({"ok": False, "error": "ပွဲစဉ်ပြီးဆုံးသွားပါပြီ။"})
        mid, duel = found

        key = "p1" if uid == duel["p1_id"] else "p2"
        hand = duel[f"{key}_hand"]
        if duel[f"{key}_action"]:
            return web.json_response({"ok": True, "duel": serialize_duel_for_user(mid, duel, uid)})

        if action == "hit":
            if len(hand) == 2 and duel["deck"]:
                hand.append(duel["deck"].pop())
            duel[f"{key}_action"] = True
        elif action == "stand":
            if len(hand) == 2 and calculate_hand_score(hand) <= 3:
                return web.json_response({"ok": False, "error": "၃ မှတ်အောက်ဖြစ်နေ၍ ဖဲဆွဲပေးရပါမည်။"})
            duel[f"{key}_action"] = True

        if duel["p1_action"] and duel["p2_action"]:
            await finalize_duel_match(mid)
        return web.json_response({"ok": True, "duel": serialize_duel_for_user(mid, duel, uid)})

async def start_web_server():
    app = web.Application()
    app.router.add_get("/", serve_index)
    app.router.add_get("/game", serve_index)
    app.router.add_get("/api/gift-media/{file_id}", api_gift_media)
    app.router.add_get("/api/me", api_me)
    app.router.add_post("/api/spin", api_spin)
    app.router.add_get("/api/top15", api_top15)
    app.router.add_post("/api/redeem", api_redeem)
    app.router.add_get("/api/duel/state", api_duel_state)
    app.router.add_post("/api/duel/create", api_duel_create)
    app.router.add_post("/api/duel/join", api_duel_join)
    app.router.add_post("/api/duel/action", api_duel_action)
    app.router.add_post("/api/duel/dismiss", api_duel_dismiss)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

# ==========================================================
# 📦 Auto Backup
# ==========================================================
def create_safe_backup_file(backup_filename: str):
    src = sqlite3.connect(db.DB_NAME)
    dst = sqlite3.connect(backup_filename)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()

async def auto_backup_task():
    while True:
        await asyncio.sleep(21600)
        try:
            now_stamp = datetime.now().strftime("%Y-%m-%d_%H-%M")
            if os.path.exists(db.DB_NAME) and ADMIN_LOG_GROUP_ID != 0:
                temp_filename = f"backup_auto_{now_stamp}.db"
                await asyncio.to_thread(create_safe_backup_file, temp_filename)
                if os.path.exists(temp_filename) and os.path.getsize(temp_filename) > 0:
                    with open(temp_filename, "rb") as f:
                        backup_file = BufferedInputFile(f.read(), filename=temp_filename)
                    await bot.send_document(
                        chat_id=ADMIN_LOG_GROUP_ID,
                        document=backup_file,
                        caption=f"📦 6-Hour Auto Database Backup ({now_stamp})"
                    )
                if os.path.exists(temp_filename):
                    os.remove(temp_filename)
        except Exception as e:
            print(f"Auto Backup Error: {e}")

# ==========================================================
# 👥 Invite Tracking
# ==========================================================
async def process_invite_reward(inviter_id: int, inviter_uname: str, inviter_fname: str, new_member: types.User):
    if not new_member or new_member.is_bot or inviter_id == new_member.id:
        return
    async with invite_lock:
        await db.get_or_create_user(inviter_id, inviter_uname, inviter_fname)
        await db.get_or_create_user(new_member.id, new_member.username, new_member.first_name)
        await db.record_invitation(inviter_id, new_member.id)

@dp.message(F.new_chat_members)
async def new_member_message_handler(message: types.Message):
    if message.chat.id != SPIN_GROUP_ID:
        return
    inviter = message.from_user
    if not inviter or inviter.is_bot:
        return
    for new_member in message.new_chat_members:
        await process_invite_reward(inviter.id, inviter.username, inviter.first_name, new_member)

@dp.chat_member()
async def chat_member_update_handler(event: ChatMemberUpdated):
    if event.chat.id != SPIN_GROUP_ID:
        return
    old_s, new_s = event.old_chat_member.status, event.new_chat_member.status
    if old_s in ["left", "kicked"] and new_s in ["member", "administrator"]:
        new_member = event.new_chat_member.user
        inviter_id = None
        if event.invite_link and event.invite_link.invite_link:
            inviter_id = await db.get_inviter_by_link(event.invite_link.invite_link)
        if inviter_id:
            await process_invite_reward(inviter_id, "", "User", new_member)
        elif event.from_user and event.from_user.id != new_member.id and not event.from_user.is_bot:
            await process_invite_reward(event.from_user.id, event.from_user.username, event.from_user.first_name, new_member)

# ==========================================================
# 🎮 Group Commands (Game Topic ID = 1328866)
# ==========================================================
@dp.message(Command("lucky"))
async def cmd_lucky_group(message: types.Message):
    if message.chat.id != SPIN_GROUP_ID or not is_game_topic(message):
        return
    app_url = f"https://t.me/{BOT_USERNAME}/{SHORT_NAME}"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎁 Gift Box ဖွင့်မည်", url=app_url)]
    ])
    sent = await message.reply(
        "𝓒𝓻𝔂𝓼𝓽𝓪𝓵 ✨𝓜𝓸𝓸𝓷𝓵𝓲𝓰𝓱𝓽",
        reply_markup=kb
    )
    asyncio.create_task(delete_msg_later(message.chat.id, sent.message_id, delay=15))

@dp.message(Command("gf"))
async def cmd_gift_coin(message: types.Message):
    if message.chat.id != SPIN_GROUP_ID or not is_general_topic(message):
        return

    sender = message.from_user
    if not sender or sender.is_bot:
        return
    if not message.reply_to_message or not message.reply_to_message.from_user:
        help_msg = await message.reply("💡 လက်ဆောင်ပေးလိုသူ၏ စာကို Reply ထောက်ပြီး <code>/gf</code> ဟု ရိုက်ပေးပါ။", parse_mode="HTML")
        await asyncio.sleep(4)
        try:
            await help_msg.delete()
            await message.delete()
        except Exception:
            pass
        return

    receiver = message.reply_to_message.from_user
    if receiver.is_bot or receiver.id == sender.id:
        return

    async with gift_lock:
        await db.get_or_create_user(sender.id, sender.username, sender.first_name)
        await db.get_or_create_user(receiver.id, receiver.username, receiver.first_name)
        is_owner = (sender.id == OWNER_ID)
        success, reason, _ = await db.transfer_gift_coins(sender.id, receiver.id, is_owner=is_owner)

    if not success:
        err_map = {
            "OWNER_INSUFFICIENT": "❌ Owner လက်ကျန် Coins မလုံလောက်ပါ။",
            "INSUFFICIENT_BALANCE": "❌ အနည်းဆုံး 350 Coins ရှိမှသာ လွှဲခွင့်ရှိပါသည်။",
            "COOLDOWN_20H": "❌ ဤ Member ထံသို့ နာရီ ၂၀ အတွင်း ၁ ကြိမ်သာ လွှဲခွင့်ရှိပါသည်။",
            "DAILY_LIMIT_REACHED": "❌ တစ်ရက်လျှင် လူ ၅ ဦးထံသာ လွှဲခွင့်ရှိပါသည်။"
        }
        err_msg = await message.reply(err_map.get(reason, "❌ လွှဲ၍မရပါ။"))
        await asyncio.sleep(4)
        try:
            await err_msg.delete()
            await message.delete()
        except Exception:
            pass
        return

    s_mention = f"@{html.escape(sender.username)}" if sender.username else f'<a href="tg://user?id={sender.id}">{clean_name(sender.first_name)}</a>'
    r_mention = f"@{html.escape(receiver.username)}" if receiver.username else f'<a href="tg://user?id={receiver.id}">{clean_name(receiver.first_name)}</a>'
    await message.reply(
        f"🎁 <b>လက်ဆောင်ပေးပို့မှု အောင်မြင်ပါသည်!</b>\n"
        f"👤 ပေးပို့သူ: {s_mention}\n"
        f"🎯 လက်ခံသူ: {r_mention}\n"
        f"🪙 ပမာဏ: <b>+40 Coins</b> ရောက်ရှိသွားပါပြီ! 🎉",
        parse_mode="HTML"
    )

# ==========================================================
# 👑 Admin Approval & Commands
# ==========================================================
@dp.callback_query(lambda c: c.data.startswith("approve_"))
async def handle_approve_btn(callback: types.CallbackQuery):
    if int(callback.from_user.id) != OWNER_ID:
        await callback.answer("Owner သာ နှိပ်ခွင့်ရှိပါသည်!", show_alert=True)
        return
    redemption_id = int(callback.data.split("_")[1])
    res = await db.approve_redemption(redemption_id)
    if not res:
        await callback.answer("ပြီးစီးပြီးဖြစ်သည် သို့မဟုတ် မှတ်တမ်းမရှိပါ!", show_alert=True)
        return

    uid, operator, phone, _, r_type = res
    detail = await db.get_user_detail(uid)
    user_name = f"@{html.escape(detail[0][1])}" if (detail and detail[0][1]) else f'<a href="tg://user?id={uid}">{clean_name(detail[0][2] if detail else "User")}</a>'

    if r_type == "gift":
        announce_text = f"🎉 ဂုဏ်ယူပါတယ်! <b>{user_name}</b> တောင်းဆိုထားသော အကောင့်ထဲသို့ <b>{html.escape(operator)}</b> Profile Gift ကို ပေးပို့ပြီးပါပြီ!"
        user_notify = f"🎉 သင်တောင်းဆိုထားသော {operator} Profile Gift ကို ပို့ပေးပြီးပါပြီ!"
        spent_amount = next((v["price"] for v in GIFT_ITEMS.values() if v["name"] == operator), 1500)
    else:
        announce_text = f"🎉 ဂုဏ်ယူပါတယ်! <b>{user_name}</b> တောင်းဆိုထားသော ဖုန်းနံပါတ်ထဲသို့ ဖုန်းဘေလ် ၁,၀၀၀ ကျပ် ({html.escape(operator)}) ထည့်ပေးပြီးပါပြီ!"
        user_notify = f"✅ သင့်တောင်းဆိုထားသော ဖုန်းဘေလ် ၁,၀၀၀ ကျပ် ({operator}) ကို ထည့်ပေးပြီးပါပြီ။"
        spent_amount = 1000

    await db.record_expense(spent_amount)
    monthly_spent, total_spent, _ = await db.get_financial_summary(owner_id=OWNER_ID)
    await callback.message.edit_text(
        f"✅ Approved: {user_name} ({html.escape(str(phone))})\n"
        f"💸 ယခုထုတ်ပေးငွေ: <b>{spent_amount:,} ကျပ်</b>\n"
        f"📅 ယခုလထွက်ငွေ: <b>{monthly_spent:,} ကျပ်</b> | 🧾 စုစုပေါင်း: <b>{total_spent:,} ကျပ်</b>",
        parse_mode="HTML"
    )
    await callback.answer("မှတ်တမ်းတင်ပြီးပါပြီ။")
    await announce_game_topic(announce_text, pin=True)
    try:
        await bot.send_message(chat_id=uid, text=user_notify)
    except Exception:
        pass

@dp.message(Command("budget"))
async def cmd_check_budget(message: types.Message):
    if int(message.from_user.id) != OWNER_ID:
        return
    month_label = datetime.now().strftime("%b %Y")
    monthly_spent, total_spent, member_unclaimed = await db.get_financial_summary(owner_id=OWNER_ID)
    await message.reply(
        f"🏦 <b>Bot ငွေစာရင်း ရှင်းတမ်း</b>\n\n"
        f"📅 ယခုလ ထွက်ငွေ ({month_label}): <b>{monthly_spent:,} ကျပ်</b>\n"
        f"💸 စုစုပေါင်း ထွက်ငွေ: <b>{total_spent:,} ကျပ်</b>\n"
        f"👥 မန်ဘာများ လက်ကျန် Coins: <b>{member_unclaimed:,}</b>",
        parse_mode="HTML"
    )

@dp.message(Command("top15"))
async def cmd_top15(message: types.Message):
    if int(message.from_user.id) != OWNER_ID:
        return
    rows = await db.get_top_15()
    text = "🏆 <b>Top 15 Coins အများဆုံး စာရင်း</b>\n\n"
    for i, (_, fn, un, c, _) in enumerate(rows, 1):
        text += f"{i}. {f'@{html.escape(un)}' if un else clean_name(fn)} — <b>{c:,} Coins</b>\n"
    await message.reply(text, parse_mode="HTML")

@dp.message(Command("detail"))
async def cmd_detail(message: types.Message):
    if int(message.from_user.id) != OWNER_ID:
        return

    target_id = None
    if message.reply_to_message and message.reply_to_message.from_user:
        t = message.reply_to_message.from_user
        target_id = t.id
        await db.get_or_create_user(target_id, t.username, t.first_name)
    else:
        args = message.text.split()
        if len(args) > 1:
            param = args[1].strip()
            if param.isdigit():
                target_id = int(param)
            elif param.startswith("@"):
                target_id = await db.get_user_by_username(param)

    if not target_id:
        await message.reply("💡 <b>အသုံးပြုနည်း:</b> <code>/detail @username</code> သို့မဟုတ် စာကို Reply ထောက်၍ ရိုက်ပါ။", parse_mode="HTML")
        return

    data = await db.get_user_detail(target_id)
    if not data:
        await message.reply("❌ မှတ်တမ်း မတွေ့ပါ။")
        return

    u, inv_count = data
    u_display = f"@{html.escape(u[1])}" if u[1] else clean_name(u[2])
    await message.reply(
        f"🔍 <b>အကောင့် စစ်ဆေးချက်:</b>\n\n"
        f"👤 အမည်: {clean_name(u[2])} ({u_display})\n"
        f"🆔 User ID: <code>{u[0]}</code>\n"
        f"🪙 Coins: <b>{u[3]:,}</b> | 🎟️ Token: <b>{u[4]} ခု</b>\n"
        f"👥 Add ခဲ့သူ (နောက်ဆုံး ၇ ရက်): <b>{inv_count} ယောက်</b>",
        parse_mode="HTML"
    )

@dp.message(Command("givecoin"))
async def cmd_givecoin(message: types.Message):
    if int(message.from_user.id) != OWNER_ID:
        return
    args = message.text.split()
    target_id, amount = None, 0
    if message.reply_to_message and message.reply_to_message.from_user:
        t = message.reply_to_message.from_user
        target_id = t.id
        await db.get_or_create_user(t.id, t.username, t.first_name)
        amount = next((int(a) for a in args[1:] if a.isdigit()), 0)
    elif len(args) >= 3 and args[2].isdigit():
        amount = int(args[2])
        target_id = int(args[1]) if args[1].isdigit() else await db.get_user_by_username(args[1])
    if target_id and amount > 0:
        new_c = await db.add_coins(target_id, amount)
        await message.reply(f"🪙 +{amount:,} Coins ထည့်ပေးလိုက်ပါပြီ! (လက်ရှိ: <b>{new_c:,} Coins</b>)", parse_mode="HTML")

@dp.message(Command("givetoken"))
async def cmd_givetoken(message: types.Message):
    if int(message.from_user.id) != OWNER_ID:
        return
    args = message.text.split()
    target_id, amount = None, 0
    if message.reply_to_message and message.reply_to_message.from_user:
        t = message.reply_to_message.from_user
        target_id = t.id
        await db.get_or_create_user(t.id, t.username, t.first_name)
        amount = next((int(a) for a in args[1:] if a.isdigit()), 0)
    elif len(args) >= 3 and args[2].isdigit():
        amount = int(args[2])
        target_id = int(args[1]) if args[1].isdigit() else await db.get_user_by_username(args[1])
    if target_id and amount > 0:
        new_t = await db.add_tokens(target_id, amount)
        await message.reply(f"🎟️ +{amount} Token ထည့်ပေးလိုက်ပါပြီ! (လက်ရှိ: <b>{new_t} ခု</b>)", parse_mode="HTML")

@dp.message(Command("deduct"))
async def cmd_deduct(message: types.Message):
    if int(message.from_user.id) != OWNER_ID:
        return

    args = message.text.strip().split()
    target_id, target_name, item_type, amount = None, "", "coin", 0

    if message.reply_to_message and message.reply_to_message.from_user:
        t = message.reply_to_message.from_user
        if t.is_bot:
            await message.reply("❌ Bot များထံမှ နှုတ်ယူ၍ မရပါ။")
            return
        target_id = t.id
        target_name = clean_name(t.first_name)
        await db.get_or_create_user(target_id, t.username, t.first_name)

        if len(args) == 2 and args[1].isdigit():
            amount = int(args[1])
        elif len(args) >= 3:
            item_type = "token" if args[1].lower() in ["token", "tokens"] else "coin"
            amount = next((int(a) for a in args[1:] if a.isdigit()), 0)
        else:
            await message.reply(
                "💡 <b>Reply ဖြင့် နှုတ်နည်း:</b>\n"
                "• Coins နှုတ်ရန်: <code>/deduct 50</code> သို့မဟုတ် <code>/deduct coin 50</code>\n"
                "• Token နှုတ်ရန်: <code>/deduct token 1</code>",
                parse_mode="HTML"
            )
            return
    else:
        if len(args) < 3:
            await message.reply(
                "💡 <b>အသုံးပြုနည်း:</b>\n"
                "• Reply ထောက်၍: <code>/deduct coin 50</code>\n"
                "• ID/@username ဖြင့်: <code>/deduct @username coin 50</code>\n"
                "• Token နှုတ်ရန်: <code>/deduct @username token 1</code>",
                parse_mode="HTML"
            )
            return
        target_str = args[1].strip()
        target_id = int(target_str) if target_str.isdigit() else await db.get_user_by_username(target_str)
        target_name = f"<code>{target_id}</code>" if target_str.isdigit() else html.escape(target_str)
        if not target_id:
            await message.reply(f"❌ User <b>{html.escape(target_str)}</b> အား ရှာမတွေ့ပါ။", parse_mode="HTML")
            return
        item_type = "token" if "token" in " ".join(args[2:]).lower() else "coin"
        amount = next((int(a) for a in args[2:] if a.isdigit()), 0)

    if amount <= 0:
        await message.reply("❌ နှုတ်ယူမည့် ပမာဏသည် 0 ထက်ကြီးသော ဂဏန်း ဖြစ်ရပါမည်။")
        return

    if item_type == "token":
        new_tokens = await db.deduct_tokens(target_id, amount)
        await message.reply(
            f"✅ <b>{target_name}</b> ထံမှ Token <b>{amount} ခု</b> နှုတ်ယူပြီးပါပြီ!\n🎟️ လက်ကျန် Token: <b>{new_tokens} ခု</b>",
            parse_mode="HTML"
        )
    else:
        _, new_balance = await db.deduct_coins(target_id, amount, min_remaining=0)
        await message.reply(
            f"✅ <b>{target_name}</b> ထံမှ <b>{amount:,} Coins</b> နှုတ်ယူပြီးပါပြီ!\n🪙 လက်ကျန် Coins: <b>{new_balance:,}</b>",
            parse_mode="HTML"
        )

@dp.message(Command("backup"))
async def cmd_manual_backup(message: types.Message):
    if int(message.from_user.id) != OWNER_ID:
        return
    if not os.path.exists(db.DB_NAME):
        await message.reply("❌ Database ဖိုင် မရှိသေးပါ။")
        return

    now_str = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    temp_filename = f"backup_manual_{now_str}.db"
    try:
        await asyncio.to_thread(create_safe_backup_file, temp_filename)
        file_size = os.path.getsize(temp_filename) if os.path.exists(temp_filename) else 0
        if file_size == 0:
            await message.reply("❌ Backup ဖိုင် 0 Bytes ဖြစ်နေပါသည် (Data မရှိသေးပါ)။")
            return
        with open(temp_filename, "rb") as f:
            backup_file = BufferedInputFile(f.read(), filename=temp_filename)
        await message.reply_document(
            document=backup_file,
            caption=f"📦 Safe Backup ({now_str})\n📊 Size: {file_size / 1024:.1f} KB"
        )
    except Exception as e:
        await message.reply(f"❌ Backup Error: {e}")
    finally:
        if os.path.exists(temp_filename):
            os.remove(temp_filename)

def restore_sqlite_safely(temp_path: str):
    src = sqlite3.connect(temp_path)
    dst = sqlite3.connect(db.DB_NAME)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()

@dp.message(Command("restore"))
async def cmd_restore(message: types.Message):
    if int(message.from_user.id) != OWNER_ID:
        return
    if not message.reply_to_message or not message.reply_to_message.document:
        await message.reply("💡 <b>အသုံးပြုနည်း:</b> `.db` backup ဖိုင်ကို Reply ထောက်ပြီး <code>/restore</code> ဟု ရိုက်ပေးပါ။", parse_mode="HTML")
        return
    doc = message.reply_to_message.document
    if not doc.file_name.endswith(".db"):
        await message.reply("❌ `.db` ဖိုင်သာ လက်ခံပါသည်။")
        return

    status_msg = await message.reply("⏳ Database ဖိုင်ကို ပြန်လည် ထည့်သွင်းနေပါသည်...")
    temp_restore_file = "temp_restore.db"
    try:
        file_info = await bot.get_file(doc.file_id)
        await bot.download_file(file_info.file_path, destination=temp_restore_file)
        await asyncio.to_thread(restore_sqlite_safely, temp_restore_file)
        if os.path.exists(temp_restore_file):
            os.remove(temp_restore_file)
        await db.init_db()
        await status_msg.edit_text("✅ <b>Database Restore အောင်မြင်ပါပြီ!</b> အရင်စာရင်းများ ပြန်ဝင်သွားပါပြီ။", parse_mode="HTML")
    except Exception as e:
        await status_msg.edit_text(f"❌ Restore Error: {e}")

# ==========================================================
# 💬 Chat Drop စနစ် (General Topic ID = 1)
# ==========================================================
async def expire_drop_code_task(drop_code: str, chat_id: int, message_id: int, delay: int = 180):
    await asyncio.sleep(delay)
    async with claim_lock:
        if chat_stats["active_drop_code"] == drop_code:
            chat_stats["active_drop_code"] = None
            chat_stats["drop_type"] = None
            chat_stats["drop_message_id"] = None
            try:
                await bot.delete_message(chat_id=chat_id, message_id=message_id)
            except Exception:
                pass

@dp.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def handle_chat_activity(message: types.Message):
    if message.chat.id != SPIN_GROUP_ID or not is_general_topic(message):
        return
    user = message.from_user
    if not user or user.is_bot:
        return
    text = message.text or ""

    if message.reply_to_message:
        async with claim_lock:
            if chat_stats["active_drop_code"] and message.reply_to_message.message_id == chat_stats["drop_message_id"]:
                if text.strip().upper() == chat_stats["active_drop_code"]:
                    min_req = max(1, int(MESSAGE_TARGET * CHAT_PARTICIPATION_PERCENT))
                    spoken = chat_stats.get("claim_eligible_counts", {}).get(user.id, 0) + chat_stats["user_counts"].get(user.id, 0)
                    if spoken < min_req:
                        w = await message.reply("သင်သည် ယခုကုတ်ကျလာစေရန် စကားဝင်ရောက် ပြောဆိုထားခြင်းမရှိ၍ ကောက်ယူ၍မရပါ")
                        await asyncio.sleep(5)
                        try:
                            await w.delete()
                            await message.delete()
                        except Exception:
                            pass
                        return
                    d_type = chat_stats["drop_type"]
                    d_mid = chat_stats["drop_message_id"]
                    chat_stats["active_drop_code"] = None
                    chat_stats["drop_type"] = None
                    chat_stats["drop_message_id"] = None
                    await db.get_or_create_user(user.id, user.username, user.first_name)
                    if d_type == "token":
                        await db.add_tokens(user.id, 1)
                        r_text = "🎟️ Free Spin Token ၁ ခု"
                    elif d_type == "coin_50":
                        await db.add_coins(user.id, 50)
                        r_text = "🪙 50 Coins"
                    else:
                        await db.add_coins(user.id, 100)
                        r_text = "💎 100 Coins"
                    m_txt = f"@{html.escape(user.username)}" if user.username else clean_name(user.first_name)
                    await message.reply(f"🎁 <b>Claimed by {m_txt}!</b> ({r_text})", parse_mode="HTML")
                    try:
                        await bot.delete_message(chat_id=message.chat.id, message_id=d_mid)
                    except Exception:
                        pass
                    return

    if not is_valid_chat_message(text):
        return
    trigger = False
    async with claim_lock:
        if chat_stats["last_user_id"] == user.id:
            if chat_stats["user_consecutive_counts"] >= 2:
                return
            chat_stats["user_consecutive_counts"] += 1
        else:
            chat_stats["last_user_id"] = user.id
            chat_stats["user_consecutive_counts"] = 1
        chat_stats["count"] += 1
        chat_stats["user_counts"][user.id] = chat_stats["user_counts"].get(user.id, 0) + 1
        if chat_stats["count"] >= MESSAGE_TARGET and chat_stats["active_drop_code"] is None:
            chat_stats["count"] = 0
            trigger = True

    if trigger:
        code = generate_drop_code()
        d_type, _ = get_random_drop_reward()
        async with claim_lock:
            chat_stats["active_drop_code"] = code
            chat_stats["drop_type"] = d_type
        drop_msg = await bot.send_message(
            chat_id=message.chat.id,
            message_thread_id=message.message_thread_id,
            text=f"🎁 <b>Lucky Code :</b> <code>{code}</code>",
            parse_mode="HTML"
        )
        async with claim_lock:
            chat_stats["drop_message_id"] = drop_msg.message_id
            chat_stats["claim_eligible_counts"] = dict(chat_stats["user_counts"])
            chat_stats["user_counts"].clear()
        asyncio.create_task(expire_drop_code_task(code, message.chat.id, drop_msg.message_id, delay=180))

async def main():
    global BOT_USERNAME
    await db.init_db()
    BOT_USERNAME = (await bot.get_me()).username
    asyncio.create_task(load_telegram_gifts_cache())
    asyncio.create_task(start_web_server())
    asyncio.create_task(auto_backup_task())
    asyncio.create_task(cleanup_finished_duels_task())
    asyncio.create_task(announcement_worker_task())
    print(f"Mini App Bot @{BOT_USERNAME} is running...")
    await dp.start_polling(bot, allowed_updates=["message", "callback_query", "chat_member"])

if __name__ == "__main__":
    asyncio.run(main())
