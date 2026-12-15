import asyncio
import gc
import io
import os
import re
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone

import asyncpg
import discord
from discord import app_commands
from discord.ext import commands, tasks
from PIL import Image, ImageDraw, ImageFont

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
FALLBACK_STREAK_CHANNEL_ID = 1582243365129425047
STREAK_CHANNEL_ID = int(
    os.getenv("STREAK_CHANNEL_ID", str(FALLBACK_STREAK_CHANNEL_ID)).strip()
    or str(FALLBACK_STREAK_CHANNEL_ID)
)
WIB = timezone(timedelta(hours=7))
MAX_PARTNERS_PER_USER = 5

# Cache aktivitas terakhir per user di setiap channel: {(channel_id, user_id): timestamp}
_recent_channel_chat: dict[tuple[int, int], float] = {}
# Cache reaksi & pengumuman 1/2 harian agar tidak spam: {(pair_id, actor_id, date_str)}
_half_lit_announced: set[tuple[int, int, str]] = set()
# Cooldown tombol/perintah nudge per pasangan (2 jam)
_nudge_cooldowns: dict[tuple[int, int], float] = {}
# Channel fallback pengingat yang diatur via /streak set-channel
_custom_reminder_channels: dict[int, int] = {}

# Cache pasangan aktif & pasangan yang sudah 2/2 hari ini untuk hemat query DB saat chat ramai
_active_pairs_cache: set[tuple[int, int]] = set()
_pairs_cache_updated_at: float = 0.0
_completed_today_cache: set[tuple[int, int, str]] = set()

# Antrean tunggal render gambar & lock per pasangan agar CPU/RAM Bot-Hosting tetap stabil
_RENDER_SEMAPHORE = asyncio.Semaphore(1)
_pair_locks: dict[tuple[int, int], asyncio.Lock] = {}
_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}

# Milestone otomatis kirim kartu sertifikat HD (Auto-Flex)
AUTO_FLEX_MILESTONE_DAYS = {1, 3, 10, 30, 70, 100, 150, 200, 365}

RANK_TAG_PATTERN = re.compile(
    r"\s*(?:\[[^\]]*(?:Wibu|Creator|Kreator|Gaming|Gamer|All-Rounder|All Role|Lv\.\d+)[^\]]*\]|「[^」]*」|\|\s*.*)$",
    re.IGNORECASE,
)


def get_wib_now() -> datetime:
    return datetime.now(WIB)


def get_wib_dates() -> tuple[date, date, str]:
    now = get_wib_now()
    today_date = now.date()
    yesterday_date = today_date - timedelta(days=1)
    return today_date, yesterday_date, today_date.strftime("%Y-%m-%d")


def get_cached_font(path: str, size: int) -> ImageFont.FreeTypeFont:
    key = (path, size)
    font = _FONT_CACHE.get(key)
    if font is None:
        font = ImageFont.truetype(path, size)
        _FONT_CACHE[key] = font
    return font


def get_pair_lock(u1: int, u2: int) -> asyncio.Lock:
    key = (u1, u2)
    lock = _pair_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _pair_locks[key] = lock
    return lock


def prune_streak_caches():
    """Membersihkan cache in-memory yang kedaluwarsa agar RAM & CPU tetap ringan."""
    now = time.time()
    _, _, today_str = get_wib_dates()

    for key, ts in list(_recent_channel_chat.items()):
        if now - ts > 600:
            _recent_channel_chat.pop(key, None)

    for pair_key, ts in list(_nudge_cooldowns.items()):
        if now - ts >= 7200:
            _nudge_cooldowns.pop(pair_key, None)

    for entry in [e for e in _half_lit_announced if e[2] != today_str]:
        _half_lit_announced.discard(entry)

    for entry in [e for e in _completed_today_cache if e[2] != today_str]:
        _completed_today_cache.discard(entry)

    if len(_pair_locks) > 300:
        for pair_key, lock in list(_pair_locks.items()):
            if not lock.locked() and pair_key not in _active_pairs_cache:
                _pair_locks.pop(pair_key, None)


def clean_card_name(display_name: str, username: str) -> str:
    """Membersihkan tag pangkat/emoji agar tidak muncul kotak karakter di font Poppins."""
    without_tag = RANK_TAG_PATTERN.sub("", display_name)
    normalized = unicodedata.normalize("NFKD", without_tag)
    cleaned = "".join(ch for ch in normalized if 32 <= ord(ch) <= 126).strip()
    return cleaned[:18] if cleaned else username[:18]


def get_flame_stage(days: int) -> dict:
    """Evolusi tingkatan api ala TikTok Streak."""
    if days >= 100:
        return {
            "icon": "💠🔥",
            "title": "CELESTIAL PHOENIX",
            "title_id": "Api Abadi Celestial",
            "next_goal": 365,
            "next_label": "365D ETERNAL LEGEND",
            "outer_rgb": (72, 195, 255),
            "mid_rgb": (150, 230, 255),
            "core_rgb": (245, 252, 255),
            "embed_color": discord.Color.from_rgb(88, 205, 255),
        }
    if days >= 70:
        return {
            "icon": "💜🔥",
            "title": "ROYAL AMETHYST",
            "title_id": "Kobaran Ungu Bangsawan",
            "next_goal": 100,
            "next_label": "100D CELESTIAL PHOENIX",
            "outer_rgb": (186, 92, 255),
            "mid_rgb": (224, 158, 255),
            "core_rgb": (252, 240, 255),
            "embed_color": discord.Color.from_rgb(186, 92, 255),
        }
    if days >= 30:
        return {
            "icon": "❤️‍🔥👑",
            "title": "CRIMSON INFERNO",
            "title_id": "Kobaran Merah Royal",
            "next_goal": 70,
            "next_label": "70D ROYAL AMETHYST",
            "outer_rgb": (235, 72, 108),
            "mid_rgb": (255, 145, 110),
            "core_rgb": (255, 238, 210),
            "embed_color": discord.Color.from_rgb(235, 72, 108),
        }
    if days >= 10:
        return {
            "icon": "🧡🔥",
            "title": "BLAZING BOND",
            "title_id": "Ikatan Api Membara",
            "next_goal": 30,
            "next_label": "30D CRIMSON INFERNO",
            "outer_rgb": (245, 128, 45),
            "mid_rgb": (255, 192, 78),
            "core_rgb": (255, 246, 214),
            "embed_color": discord.Color.from_rgb(245, 128, 45),
        }
    if days >= 3:
        return {
            "icon": "🔥✨",
            "title": "KINDLED FLAME",
            "title_id": "Api Terjaga",
            "next_goal": 10,
            "next_label": "10D BLAZING BOND",
            "outer_rgb": (228, 168, 52),
            "mid_rgb": (252, 212, 104),
            "core_rgb": (255, 248, 224),
            "embed_color": discord.Color.from_rgb(228, 168, 52),
        }
    if days >= 1:
        return {
            "icon": "🔥",
            "title": "FIRST SPARK",
            "title_id": "Percikan Pertama",
            "next_goal": 3,
            "next_label": "3D KINDLED FLAME",
            "outer_rgb": (216, 168, 90),
            "mid_rgb": (246, 206, 124),
            "core_rgb": (255, 246, 222),
            "embed_color": discord.Color.from_rgb(216, 168, 90),
        }
    return {
        "icon": "🕯️",
        "title": "UNLIT WICK",
        "title_id": "Menunggu Api Pertama",
        "next_goal": 1,
        "next_label": "1D FIRST SPARK",
        "outer_rgb": (145, 136, 122),
        "mid_rgb": (185, 176, 162),
        "core_rgb": (235, 228, 218),
        "embed_color": discord.Color.from_rgb(130, 122, 110),
    }


def normalize_pair(id_a: int, id_b: int) -> tuple[int, int]:
    return (id_a, id_b) if id_a < id_b else (id_b, id_a)


def ellipsize_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_w: int) -> str:
    if draw.textlength(text, font=font) <= max_w:
        return text
    t = text.rstrip()
    while t and draw.textlength(t + "…", font=font) > max_w:
        t = t[:-1]
    return (t + "…") if t else "…"


def draw_vector_flame(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    scale: float,
    outer_rgb: tuple[int, int, int],
    mid_rgb: tuple[int, int, int],
    core_rgb: tuple[int, int, int],
):
    """Menggambar ikon api TikTok mewah berlapis 3 (aura luar, lidah api tengah, inti cahaya)."""

    def scaled_pts(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
        return [(cx + dx * scale, cy + dy * scale) for dx, dy in pts]

    outer_pts = scaled_pts([
        (0, -34),
        (11, -20),
        (22, -4),
        (20, 14),
        (10, 26),
        (0, 29),
        (-11, 26),
        (-21, 13),
        (-20, -4),
        (-12, -16),
        (-7, -9),
        (-3, -23),
    ])
    mid_pts = scaled_pts([
        (0, -21),
        (8, -10),
        (14, 2),
        (12, 15),
        (5, 23),
        (0, 25),
        (-6, 23),
        (-13, 14),
        (-12, 2),
        (-6, -11),
    ])
    core_pts = scaled_pts([
        (0, -6),
        (6, 4),
        (6, 15),
        (0, 21),
        (-6, 15),
        (-6, 4),
    ])

    draw.polygon(outer_pts, fill=(*outer_rgb, 245))
    draw.polygon(mid_pts, fill=(*mid_rgb, 250))
    draw.polygon(core_pts, fill=(*core_rgb, 255))


def draw_corner_ornament(draw: ImageDraw.ImageDraw, x: int, y: int, dx: int, dy: int, color: tuple):
    """Ornamen sudut bergaya Dark Academia."""
    length = 26
    draw.line([(x, y), (x + dx * length, y)], fill=color, width=2)
    draw.line([(x, y), (x, y + dy * length)], fill=color, width=2)
    diamond = [
        (x + dx * 7, y + dy * 3),
        (x + dx * 11, y + dy * 7),
        (x + dx * 7, y + dy * 11),
        (x + dx * 3, y + dy * 7),
    ]
    draw.polygon(diamond, fill=color)


def _build_duo_streak_card_sync(
    u1_display: str,
    u1_username: str,
    u1_av_bytes: bytes | None,
    u1_lit: bool,
    u2_display: str,
    u2_username: str,
    u2_av_bytes: bytes | None,
    u2_lit: bool,
    current_streak: int,
    longest_streak: int,
) -> io.BytesIO:
    """Fungsi sinkron untuk merender kartu di worker thread agar event loop & CPU tetap stabil."""
    W, H = 1080, 500
    stage = get_flame_stage(current_streak)
    outer_rgb = stage["outer_rgb"]
    mid_rgb = stage["mid_rgb"]
    core_rgb = stage["core_rgb"]

    img = Image.new("RGBA", (W, H), (18, 14, 12, 255))
    base_draw = ImageDraw.Draw(img, "RGBA")

    for y in range(H):
        ratio = y / H
        r = int(20 + ratio * 12)
        g = int(15 + ratio * 8)
        b = int(13 + ratio * 6)
        base_draw.line([(0, y), (W, y)], fill=(r, g, b, 255))

    cx, cy = W // 2, 212
    glow_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow_layer, "RGBA")

    for radius in range(122, 86, -4):
        alpha = int(34 * (1 - (radius - 86) / 36))
        glow_draw.ellipse(
            [cx - radius, cy - radius, cx + radius, cy + radius],
            fill=(*outer_rgb, alpha),
        )

    for ax_c, is_lit in ((195, u1_lit), (885, u2_lit)):
        halo_rgb = outer_rgb if is_lit else (165, 136, 76)
        for r_glow in range(88, 68, -3):
            a_glow = int(36 * (1 - (r_glow - 68) / 20))
            glow_draw.ellipse(
                [ax_c - r_glow, cy - r_glow, ax_c + r_glow, cy + r_glow],
                fill=(*halo_rgb, a_glow),
            )

    composited = Image.alpha_composite(img, glow_layer)
    img.close()
    glow_layer.close()
    img = composited
    draw = ImageDraw.Draw(img, "RGBA")

    gold = (212, 175, 55, 255)
    gold_dim = (135, 106, 50, 195)
    ivory = (246, 241, 232, 255)
    muted = (182, 174, 162, 255)
    accent_rgba = (*outer_rgb, 255)

    draw.rounded_rectangle([18, 16, W - 18, H - 16], radius=22, outline=gold, width=2)
    draw.rounded_rectangle([28, 26, W - 28, H - 26], radius=16, outline=gold_dim, width=1)
    draw_corner_ornament(draw, 36, 34, 1, 1, gold)
    draw_corner_ornament(draw, W - 36, 34, -1, 1, gold)
    draw_corner_ornament(draw, 36, H - 34, 1, -1, gold)
    draw_corner_ornament(draw, W - 36, H - 34, -1, -1, gold)

    font_header = get_cached_font("assets/Poppins-Bold.ttf", 15)
    font_sub_header = get_cached_font("assets/Poppins-Regular.ttf", 12)
    font_big = get_cached_font("assets/Poppins-Bold.ttf", 50)
    font_tier = get_cached_font("assets/Poppins-Bold.ttf", 17)
    font_name = get_cached_font("assets/Poppins-Bold.ttf", 20)
    font_sub = get_cached_font("assets/Poppins-Regular.ttf", 14)
    font_tiny = get_cached_font("assets/Poppins-Bold.ttf", 11)

    draw.text((W // 2, 46), "AMBANIMESQD  •  OFFICIAL DUO STREAK", font=font_header, fill=gold, anchor="mm")
    draw.text((W // 2, 66), "BILINGUAL COMMUNITY BOND ARCHIVE", font=font_sub_header, fill=muted, anchor="mm")
    draw.line([(290, 80), (790, 80)], fill=gold_dim, width=1)

    draw.line([(272, cy - 3), (808, cy - 3)], fill=(*outer_rgb, 155), width=3)
    draw.line([(272, cy + 3), (808, cy + 3)], fill=gold_dim, width=1)

    draw.ellipse([cx - 92, cy - 92, cx + 92, cy + 92], fill=(28, 22, 18, 255), outline=accent_rgba, width=3)
    draw.ellipse([cx - 83, cy - 83, cx + 83, cy + 83], outline=gold, width=1)

    draw_vector_flame(draw, cx, cy - 39, scale=0.88, outer_rgb=outer_rgb, mid_rgb=mid_rgb, core_rgb=core_rgb)

    draw.text((cx, cy + 16), str(current_streak), font=font_big, fill=ivory, anchor="mm")
    day_label = "DAY STREAK" if current_streak == 1 else "DAYS STREAK"
    draw.text((cx, cy + 54), day_label, font=font_tiny, fill=accent_rgba, anchor="mm")

    avatar_positions = [
        (195, cy, u1_display, u1_username, u1_av_bytes, u1_lit),
        (885, cy, u2_display, u2_username, u2_av_bytes, u2_lit),
    ]
    av_size = 138
    for ax_c, ay_c, disp_name, uname, av_bytes, is_lit in avatar_positions:
        ax = ax_c - av_size // 2
        ay = ay_c - av_size // 2

        pasted_avatar = False
        if av_bytes:
            try:
                with io.BytesIO(av_bytes) as av_buf, Image.open(av_buf) as av_raw:
                    av_rgba = av_raw.convert("RGBA")
                    av_img = av_rgba.resize((av_size, av_size), Image.Resampling.LANCZOS)
                    av_rgba.close()
                    mask = Image.new("L", (av_size, av_size), 0)
                    ImageDraw.Draw(mask).ellipse((0, 0, av_size - 1, av_size - 1), fill=255)
                    img.paste(av_img, (ax, ay), mask)
                    av_img.close()
                    mask.close()
                    pasted_avatar = True
            except Exception:
                pass

        if not pasted_avatar:
            draw.ellipse([ax, ay, ax + av_size, ay + av_size], fill=(48, 40, 34, 255))

        ring_col = accent_rgba if is_lit else gold
        draw.ellipse([ax - 4, ay - 4, ax + av_size + 4, ay + av_size + 4], outline=ring_col, width=3)
        draw.ellipse([ax - 10, ay - 10, ax + av_size + 10, ay + av_size + 10], outline=gold_dim, width=1)

        clean_name = ellipsize_text(draw, clean_card_name(disp_name, uname), font_name, 240)
        draw.text((ax_c, ay + av_size + 26), clean_name, font=font_name, fill=ivory, anchor="mm")
        draw.text((ax_c, ay + av_size + 48), f"@{uname}", font=font_sub, fill=muted, anchor="mm")

        p_w, p_h = 132, 22
        p_y = ay + av_size + 66
        p_fill = (34, 52, 38, 235) if is_lit else (54, 42, 28, 235)
        p_outline = (110, 215, 140, 255) if is_lit else (216, 168, 90, 255)
        p_text_col = (185, 245, 200, 255) if is_lit else (245, 214, 146, 255)
        p_label = "SPARKED TODAY" if is_lit else "WAITING SPARK"
        draw.rounded_rectangle(
            [ax_c - p_w // 2, p_y, ax_c + p_w // 2, p_y + p_h],
            radius=11,
            fill=p_fill,
            outline=p_outline,
            width=1,
        )
        draw.text((ax_c, p_y + p_h // 2), p_label, font=font_tiny, fill=p_text_col, anchor="mm")

    pill_w, pill_h = 310, 36
    pill_y = 328
    draw.rounded_rectangle(
        [cx - pill_w // 2, pill_y, cx + pill_w // 2, pill_y + pill_h],
        radius=18,
        fill=(36, 28, 23, 250),
        outline=accent_rgba,
        width=2,
    )
    draw.text((cx, pill_y + pill_h // 2), stage["title"], font=font_tier, fill=accent_rgba, anchor="mm")

    bar_w, bar_h = 440, 12
    bar_x = cx - bar_w // 2
    bar_y = 382
    goal = stage["next_goal"]
    ratio = min(max(current_streak / max(goal, 1), 0.0), 1.0)
    fill_w = max(int(bar_w * ratio), 14 if current_streak > 0 else 0)

    draw.rounded_rectangle([bar_x, bar_y, bar_x + bar_w, bar_y + bar_h], radius=6, fill=(42, 35, 30, 255), outline=gold_dim, width=1)
    if fill_w > 0:
        draw.rounded_rectangle([bar_x, bar_y, bar_x + fill_w, bar_y + bar_h], radius=6, fill=accent_rgba)

    milestone_txt = f"NEXT MILESTONE: {stage['next_label']} ({current_streak}/{goal}D)"
    draw.text((cx, bar_y + 24), milestone_txt, font=font_tiny, fill=gold, anchor="mm")

    lit_both = u1_lit and u2_lit
    status_txt = "IGNITED TODAY (2/2)" if lit_both else "HALF LIT (1/2) — REPLY NOW" if (u1_lit or u2_lit) else "PENDING TODAY (0/2)"
    best_unit = "DAY" if longest_streak == 1 else "DAYS"
    stats_line = f"BEST RECORD: {longest_streak} {best_unit}   •   {status_txt}"
    draw.text((cx, 444), stats_line, font=font_sub, fill=muted, anchor="mm")

    final_rgb = img.convert("RGB")
    img.close()
    out = io.BytesIO()
    final_rgb.save(out, format="JPEG", quality=90, optimize=True)
    final_rgb.close()
    out.seek(0)
    gc.collect()
    return out


async def render_duo_streak_card(
    user1: discord.abc.User,
    user2: discord.abc.User,
    current_streak: int,
    longest_streak: int,
    u1_lit: bool,
    u2_lit: bool,
) -> io.BytesIO:
    """Mengantrekan render sertifikat HD (1 per 1 di thread terpisah) agar CPU & RAM Bot-Hosting aman."""
    async with _RENDER_SEMAPHORE:
        u1_av_bytes = None
        u2_av_bytes = None
        try:
            u1_av_bytes = await user1.display_avatar.with_size(256).read()
        except Exception:
            pass
        try:
            u2_av_bytes = await user2.display_avatar.with_size(256).read()
        except Exception:
            pass

        result = await asyncio.to_thread(
            _build_duo_streak_card_sync,
            user1.display_name,
            user1.name,
            u1_av_bytes,
            u1_lit,
            user2.display_name,
            user2.name,
            u2_av_bytes,
            u2_lit,
            current_streak,
            longest_streak,
        )
        # Jeda singkat antar antrean gambar agar beban CPU tetap landai
        await asyncio.sleep(0.25)
        return result


# View Tombol Undangan Streak (Accept / Decline)
class StreakInviteView(discord.ui.View):
    def __init__(self, inviter: discord.Member, target: discord.Member, pool: asyncpg.Pool):
        super().__init__(timeout=900)
        self.inviter = inviter
        self.target = target
        self.pool = pool

    @discord.ui.button(label="Accept Streak • Terima", emoji="🔥", style=discord.ButtonStyle.success)
    async def accept_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.target.id:
            return await interaction.response.send_message(
                "Only the invited partner can accept this invitation.\n*(Hanya member yang diundang yang dapat menerima undangan ini.)*",
                ephemeral=True,
            )

        await interaction.response.defer()

        try:
            u1, u2 = normalize_pair(self.inviter.id, self.target.id)
            async with self.pool.acquire() as conn:
                existing = await conn.fetchrow(
                    "SELECT id FROM public.member_streaks WHERE user1_id = $1 AND user2_id = $2",
                    u1, u2,
                )
                if existing:
                    for child in self.children:
                        child.disabled = True
                    self.stop()
                    return await interaction.message.edit(
                        content="🔥 You already have an active Duo Streak together! *(Kalian sudah memiliki Duo Streak aktif!)*",
                        view=self,
                    )

                count_target = await conn.fetchval(
                    "SELECT COUNT(*) FROM public.member_streaks WHERE user1_id = $1 OR user2_id = $1",
                    self.target.id,
                )
                if count_target >= MAX_PARTNERS_PER_USER:
                    return await interaction.followup.send(
                        f"❌ You have reached the maximum of **{MAX_PARTNERS_PER_USER} active streak partners**.\n"
                        f"*(Kamu sudah mencapai batas maksimal **{MAX_PARTNERS_PER_USER} partner streak aktif**.)*",
                        ephemeral=True,
                    )

                await conn.execute(
                    """
                    INSERT INTO public.member_streaks (user1_id, user2_id, current_streak, longest_streak)
                    VALUES ($1, $2, 0, 0)
                    ON CONFLICT (user1_id, user2_id) DO NOTHING
                    """,
                    u1, u2,
                )

            _active_pairs_cache.add((u1, u2))

            for child in self.children:
                child.disabled = True
            self.stop()

            embed = discord.Embed(
                title="🔥 Duo Streak Bond Forged! • Ikatan Streak Terbentuk!",
                description=(
                    f"{self.inviter.mention} & {self.target.mention} are now **Streak Partners** in **AMBANIMESQD**!\n"
                    f"*(Kalian resmi menjadi **Partner Streak** di server **AMBANIMESQD**!)*\n\n"
                    "**How to ignite your daily flame / Cara menyalakan api harian:**\n"
                    "• Chat, reply, or mention each other in **AMBANIMESQD** *(Saling balas chat atau mention di server)*\n"
                    "• Hang out together in any Voice Channel *(Nongkrong bareng di Voice Channel)*\n\n"
                    "⚡ **Start talking now to light Day 1 (1/2 → 2/2 🔥) and unlock your First Spark Auto-Flex card!**\n"
                    "*(Ayo langsung ngobrol sekarang untuk menyalakan api hari pertama dan mendapatkan kartu Auto-Flex pertamamu!)*"
                ),
                color=discord.Color.from_rgb(212, 175, 55),
            )
            embed.set_footer(text="AMBANIMESQD • Auto-Flex cards drop at Day 1, 3, 10, 30, 70 & 100!")
            await interaction.message.edit(content=None, embed=embed, view=self)
        except Exception as e:
            print(f"[Streak Accept Error] {e}")
            await interaction.followup.send(
                "⚠️ Temporary connection delay. Please click **Accept Streak** again.\n"
                "*(Gangguan koneksi sementara, silakan klik tombol sekali lagi.)*",
                ephemeral=True,
            )

    @discord.ui.button(label="Decline • Tolak", emoji="✖️", style=discord.ButtonStyle.secondary)
    async def decline_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.target.id:
            return await interaction.response.send_message(
                "Only the invited partner can decline this request.\n*(Hanya member yang diundang yang bisa menolak.)*",
                ephemeral=True,
            )

        await interaction.response.defer()
        for child in self.children:
            child.disabled = True
        self.stop()
        await interaction.message.edit(
            content=(
                f"🕯️ {self.target.mention} declined the Duo Streak invitation from {self.inviter.mention}.\n"
                f"*(Undangan Duo Streak ditolak.)*"
            ),
            embed=None,
            view=self,
        )


# View Tombol Colek Partner (Nudge) di /streak status
class StreakNudgeView(discord.ui.View):
    def __init__(self, requester: discord.Member, pending_partners: list[tuple[discord.Member, int]]):
        super().__init__(timeout=300)
        self.requester = requester
        self.pending_map = {p.id: (p, days) for p, days in pending_partners}

        for partner, days in pending_partners[:4]:
            btn = discord.ui.Button(
                label=f"Nudge {clean_card_name(partner.display_name, partner.name)} • Colek",
                emoji="🔔",
                style=discord.ButtonStyle.primary,
                custom_id=f"nudge_{requester.id}_{partner.id}",
            )
            btn.callback = self._make_callback(partner, days)
            self.add_item(btn)

    def _make_callback(self, partner: discord.Member, days: int):
        async def callback(interaction: discord.Interaction):
            if interaction.user.id != self.requester.id:
                return await interaction.response.send_message(
                    "Only the card owner can use this nudge button.\n*(Hanya pemilik status yang bisa menekan tombol colek ini.)*",
                    ephemeral=True,
                )

            pair_key = normalize_pair(self.requester.id, partner.id)
            now = time.time()
            last_nudge = _nudge_cooldowns.get(pair_key, 0)
            if now - last_nudge < 7200:
                mins_left = max(1, int((7200 - (now - last_nudge)) // 60))
                return await interaction.response.send_message(
                    f"⏳ You already nudged {partner.mention} recently. Try again in **{mins_left} mins**.\n"
                    f"*(Kamu baru saja mencolek {partner.mention}. Coba lagi dalam **{mins_left} menit**.)*",
                    ephemeral=True,
                )

            _nudge_cooldowns[pair_key] = now
            stage = get_flame_stage(days)
            embed = discord.Embed(
                title=f"🔔 STREAK NUDGE • COLEKAN STREAK ({stage['icon']} {days}D)",
                description=(
                    f"Hey {partner.mention}! {self.requester.mention} is calling you to chat or join voice in **AMBANIMESQD** right now to ignite today's **{days}-Day Streak** (**{stage['title']}**) before **00:00 WIB**!\n\n"
                    f"*(Hai {partner.mention}! {self.requester.mention} mengajakmu ngobrol atau masuk voice di server **AMBANIMESQD** sekarang untuk menyalakan **Streak {days} Hari** kalian sebelum pukul **00:00 WIB**!)*"
                ),
                color=stage["embed_color"],
            )
            embed.set_footer(text="AMBANIMESQD • Reply to keep the flame alive!")
            await interaction.response.send_message(content=partner.mention, embed=embed)

        return callback


class StreakCog(commands.GroupCog, group_name="streak", group_description="TikTok-style Duo Streak commands"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.pool: asyncpg.Pool | None = None
        super().__init__()

    async def cog_load(self):
        if DATABASE_URL:
            self.pool = await asyncpg.create_pool(
                dsn=DATABASE_URL,
                min_size=1,
                max_size=4,
                statement_cache_size=0,
            )
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS public.member_streaks (
                        id BIGSERIAL PRIMARY KEY,
                        user1_id BIGINT NOT NULL,
                        user2_id BIGINT NOT NULL,
                        current_streak INT4 DEFAULT 0,
                        longest_streak INT4 DEFAULT 0,
                        user1_last_date DATE,
                        user2_last_date DATE,
                        last_completed_date DATE,
                        last_reminded_date DATE,
                        last_reminder_stage INT4 DEFAULT 0,
                        created_at TIMESTAMPTZ DEFAULT NOW(),
                        UNIQUE (user1_id, user2_id)
                    );
                    """
                )
                await conn.execute(
                    "ALTER TABLE public.member_streaks ADD COLUMN IF NOT EXISTS last_reminded_date DATE;"
                )
                await conn.execute(
                    "ALTER TABLE public.member_streaks ADD COLUMN IF NOT EXISTS last_reminder_stage INT4 DEFAULT 0;"
                )
            await self.refresh_active_pairs_cache(force=True)
        self.voice_streak_loop.start()
        self.daily_streak_reminder_loop.start()
        self.streak_cache_cleanup_loop.start()

    async def cog_unload(self):
        self.voice_streak_loop.cancel()
        self.daily_streak_reminder_loop.cancel()
        self.streak_cache_cleanup_loop.cancel()
        if self.pool:
            await self.pool.close()

    async def refresh_active_pairs_cache(self, force: bool = False):
        """Menyinkronkan daftar pasangan streak ke memori agar chat ramai tidak membebani DB."""
        global _active_pairs_cache, _pairs_cache_updated_at
        if not self.pool:
            return
        now = time.time()
        if not force and (now - _pairs_cache_updated_at) < 60:
            return
        try:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch("SELECT user1_id, user2_id FROM public.member_streaks")
            _active_pairs_cache = {(r["user1_id"], r["user2_id"]) for r in rows}
            _pairs_cache_updated_at = now
        except Exception as e:
            print(f"[Streak Cache Sync Error] {e}")

    @tasks.loop(minutes=15)
    async def streak_cache_cleanup_loop(self):
        prune_streak_caches()

    @streak_cache_cleanup_loop.before_loop
    async def before_streak_cache_cleanup(self):
        await self.bot.wait_until_ready()

    def get_fallback_reminder_channel(self, guild: discord.Guild) -> discord.TextChannel | None:
        """Channel cadangan (1582243365129425047) HANYA jika DM member dikunci atau untuk notifikasi voice."""
        channel_ids = [
            _custom_reminder_channels.get(guild.id),
            STREAK_CHANNEL_ID,
            FALLBACK_STREAK_CHANNEL_ID,
        ]
        for cid in channel_ids:
            if not cid:
                continue
            ch = guild.get_channel(cid) or self.bot.get_channel(cid)
            if isinstance(ch, discord.TextChannel) and ch.guild.id == guild.id:
                return ch
        return None

    async def _send_milestone_auto_flex(
        self,
        guild: discord.Guild,
        target_channel: discord.abc.Messageable | None,
        m1: discord.Member,
        m2: discord.Member,
        new_streak: int,
        new_best: int,
    ):
        """Merender dan mengirim sertifikat HD Auto-Flex otomatis pada milestone (1, 3, 10, 30, 70, 100, dst.)."""
        if not target_channel:
            return

        stage = get_flame_stage(new_streak)
        if new_streak == 1:
            headline = f"🔥 FIRST SPARK IGNITED • API HARI PERTAMA MENYALA! ({stage['title']})"
            desc = (
                f"{m1.mention} & {m2.mention} just lit their **First Spark (Day 1)** in **AMBANIMESQD**!\n"
                f"Keep chatting or hanging out in voice daily to reach **3 Days** (`Kindled Flame`)!\n"
                f"*(Selamat! Api Duo Streak kalian resmi menyala untuk pertama kalinya. Terus jaga apinya setiap hari!)*"
            )
        else:
            headline = f"{stage['icon']} MILESTONE AUTO-FLEX • {stage['title']} ({new_streak} DAYS)!"
            desc = (
                f"{m1.mention} & {m2.mention} just unlocked a **{new_streak}-Day Duo Streak** in **AMBANIMESQD**!\n"
                f"*(Selamat! Api streak kalian resmi mencapai **{new_streak} Hari** — **{stage['title']}** / {stage['title_id']}!)*"
            )

        embed = discord.Embed(
            title=headline,
            description=desc,
            color=stage["embed_color"],
        )
        embed.set_footer(text=f"AMBANIMESQD • Best Record: {new_best} Days • Auto-Flex Milestone")

        card_buf = await render_duo_streak_card(m1, m2, new_streak, new_best, True, True)
        try:
            filename = f"auto_flex_{m1.id}_{m2.id}_{new_streak}d.jpg"
            file = discord.File(fp=card_buf, filename=filename)
            embed.set_image(url=f"attachment://{filename}")
            await target_channel.send(
                content=f"{stage['icon']} {m1.mention} × {m2.mention}",
                embed=embed,
                file=file,
            )
        except Exception as e:
            print(f"[Auto-Flex Send Error] {e}")
        finally:
            card_buf.close()
            gc.collect()

    async def record_mutual_interaction(
        self,
        guild: discord.Guild,
        actor_id: int,
        partner_id: int,
        message: discord.Message | None = None,
    ):
        """Mencatat interaksi harian; menyalakan api 2/2 (+ Auto-Flex) atau mengirim sinyal 1/2."""
        if not self.pool or actor_id == partner_id:
            return

        u1, u2 = normalize_pair(actor_id, partner_id)
        today_date, yesterday_date, today_str = get_wib_dates()

        if (u1, u2, today_str) in _completed_today_cache:
            return

        async with get_pair_lock(u1, u2):
            if (u1, u2, today_str) in _completed_today_cache:
                return

            async with self.pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT id, current_streak, longest_streak, user1_last_date, user2_last_date, last_completed_date
                    FROM public.member_streaks
                    WHERE user1_id = $1 AND user2_id = $2
                    """,
                    u1, u2,
                )
                if not row:
                    _active_pairs_cache.discard((u1, u2))
                    return

                pair_id = row["id"]
                cur_streak = row["current_streak"] or 0
                best_streak = row["longest_streak"] or 0
                u1_last = row["user1_last_date"]
                u2_last = row["user2_last_date"]
                last_done = row["last_completed_date"]

                if last_done == today_date:
                    _completed_today_cache.add((u1, u2, today_str))
                    return

                if last_done is not None and last_done < yesterday_date and cur_streak > 0:
                    cur_streak = 0

                if actor_id == u1:
                    if u1_last == today_date:
                        return
                    u1_last = today_date
                else:
                    if u2_last == today_date:
                        return
                    u2_last = today_date

                # KONDISI 2/2: Keduanya sudah aktif hari ini -> NYALAKAN API!
                if u1_last == today_date and u2_last == today_date:
                    new_streak = (cur_streak + 1) if last_done == yesterday_date else 1
                    new_best = max(best_streak, new_streak)

                    await conn.execute(
                        """
                        UPDATE public.member_streaks
                        SET current_streak = $1,
                            longest_streak = $2,
                            user1_last_date = $3,
                            user2_last_date = $4,
                            last_completed_date = $5
                        WHERE id = $6
                        """,
                        new_streak,
                        new_best,
                        u1_last,
                        u2_last,
                        today_date,
                        pair_id,
                    )
                    _completed_today_cache.add((u1, u2, today_str))

                    if message is not None:
                        try:
                            await message.add_reaction("🔥")
                        except Exception:
                            pass

                    # Kirim kartu Auto-Flex otomatis jika hari ke-1, 3, 10, 30, 70, 100, dst.
                    if new_streak in AUTO_FLEX_MILESTONE_DAYS:
                        m1 = guild.get_member(u1)
                        m2 = guild.get_member(u2)
                        if m1 and m2:
                            target_ch = (
                                message.channel
                                if message is not None
                                else self.get_fallback_reminder_channel(guild)
                            )
                            await self._send_milestone_auto_flex(
                                guild, target_ch, m1, m2, new_streak, new_best
                            )
                else:
                    # KONDISI 1/2: Baru satu member aktif -> simpan progres & panggil partner membalas
                    await conn.execute(
                        """
                        UPDATE public.member_streaks
                        SET current_streak = $1,
                            user1_last_date = $2,
                            user2_last_date = $3
                        WHERE id = $4
                        """,
                        cur_streak,
                        u1_last,
                        u2_last,
                        pair_id,
                    )

                    announce_key = (pair_id, actor_id, today_str)
                    if message is not None and announce_key not in _half_lit_announced:
                        _half_lit_announced.add(announce_key)
                        try:
                            await message.add_reaction("⏳")
                        except Exception:
                            pass

                        actor_member = guild.get_member(actor_id)
                        partner_member = guild.get_member(partner_id)
                        if actor_member and partner_member:
                            next_day = cur_streak + 1 if last_done == yesterday_date else 1
                            prompt_embed = discord.Embed(
                                description=(
                                    f"⚡ **1/2 SPARK IGNITED • PERCIKAN PERTAMA MENYALA!**\n"
                                    f"{actor_member.mention} sparked today's streak! {partner_member.mention}, reply or chat in **AMBANIMESQD** to ignite **Day {next_day}** 🔥!\n"
                                    f"*(Ayo {partner_member.mention}, balas chat atau voice bareng di server **AMBANIMESQD** untuk menyalakan **Hari ke-{next_day}**!)*"
                                ),
                                color=discord.Color.from_rgb(212, 175, 55),
                            )
                            try:
                                await message.channel.send(
                                    content=partner_member.mention,
                                    embed=prompt_embed,
                                    delete_after=180,
                                )
                            except Exception:
                                pass

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild or not self.pool:
            return
        if message.content.startswith("!"):
            return

        now = time.time()
        actor_id = message.author.id
        ch_id = message.channel.id

        interacted_ids = {m.id for m in message.mentions if not m.bot and m.id != actor_id}

        if message.reference and isinstance(message.reference.resolved, discord.Message):
            ref_author = message.reference.resolved.author
            if not ref_author.bot and ref_author.id != actor_id:
                interacted_ids.add(ref_author.id)

        for (c_id, uid), last_ts in list(_recent_channel_chat.items()):
            if now - last_ts > 600:
                _recent_channel_chat.pop((c_id, uid), None)
            elif c_id == ch_id and uid != actor_id:
                interacted_ids.add(uid)

        _recent_channel_chat[(ch_id, actor_id)] = now

        if not interacted_ids:
            return

        await self.refresh_active_pairs_cache()
        _, _, today_str = get_wib_dates()

        partner_ids = []
        for p_id in interacted_ids:
            pair = normalize_pair(actor_id, p_id)
            if pair in _active_pairs_cache and (pair[0], pair[1], today_str) not in _completed_today_cache:
                partner_ids.append(p_id)

        for p_id in partner_ids:
            try:
                await self.record_mutual_interaction(message.guild, actor_id, p_id, message=message)
            except Exception as e:
                print(f"[DuoStreak Chat Error] {e}")

    @tasks.loop(minutes=3)
    async def voice_streak_loop(self):
        """Menyalakan Duo Streak otomatis jika pasangan berada di Voice Channel yang sama."""
        if not self.pool:
            return

        await self.refresh_active_pairs_cache()
        _, _, today_str = get_wib_dates()

        for guild in self.bot.guilds:
            afk_id = guild.afk_channel.id if guild.afk_channel else None
            for vc in guild.voice_channels:
                if afk_id and vc.id == afk_id:
                    continue

                active_ids = [
                    m.id for m in vc.members
                    if not m.bot and m.voice and not (m.voice.deaf or m.voice.self_deaf)
                ]
                if len(active_ids) < 2:
                    continue

                active_set = set(active_ids)
                matched_pairs = [
                    (u1, u2)
                    for (u1, u2) in _active_pairs_cache
                    if u1 in active_set
                    and u2 in active_set
                    and (u1, u2, today_str) not in _completed_today_cache
                ]

                for u1, u2 in matched_pairs:
                    try:
                        await self.record_mutual_interaction(guild, u1, u2, message=None)
                        await self.record_mutual_interaction(guild, u2, u1, message=None)
                    except Exception:
                        pass

    @voice_streak_loop.before_loop
    async def before_voice_loop(self):
        await self.bot.wait_until_ready()

    @tasks.loop(minutes=15)
    async def daily_streak_reminder_loop(self):
        """Pengingat streak otomatis 2 tahap: Peringatan Awal (19:00 WIB) & Last Call (22:30 WIB)."""
        if not self.pool:
            return

        now_wib = get_wib_now()
        current_minutes = now_wib.hour * 60 + now_wib.minute
        # Stage 1: >= 19:00 WIB (1140 menit), Stage 2: >= 22:30 WIB (1350 menit)
        if current_minutes >= 1350:
            target_stage = 2
        elif current_minutes >= 1140:
            target_stage = 1
        else:
            return

        today_date, yesterday_date, _ = get_wib_dates()

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT id, user1_id, user2_id, current_streak, user1_last_date, user2_last_date,
                       last_completed_date, last_reminded_date, last_reminder_stage
                FROM public.member_streaks
                WHERE current_streak >= 1
                  AND (last_completed_date IS NULL OR last_completed_date < $1)
                  AND (
                      last_reminded_date IS NULL
                      OR last_reminded_date < $1
                      OR COALESCE(last_reminder_stage, 0) < $2
                  )
                """,
                today_date,
                target_stage,
            )

            for r in rows:
                last_done = r["last_completed_date"]
                u1_lit = r["user1_last_date"] == today_date
                u2_lit = r["user2_last_date"] == today_date

                if last_done != yesterday_date and not (u1_lit or u2_lit):
                    continue

                await conn.execute(
                    """
                    UPDATE public.member_streaks
                    SET last_reminded_date = $1,
                        last_reminder_stage = $2
                    WHERE id = $3
                    """,
                    today_date,
                    target_stage,
                    r["id"],
                )

                cur = r["current_streak"] or 1
                stage = get_flame_stage(cur)
                is_last_call = target_stage == 2

                for guild in self.bot.guilds:
                    m1 = guild.get_member(r["user1_id"])
                    m2 = guild.get_member(r["user2_id"])
                    if not m1 or not m2:
                        continue

                    fallback_ch = self.get_fallback_reminder_channel(guild)
                    jump_url = fallback_ch.jump_url if fallback_ch else "https://ambanimesqd.dpdns.org/"
                    dm_failed_members: list[discord.Member] = []

                    # 1. Kirim pengingat langsung ke DM member yang belum spark hari ini
                    for member_obj, already_lit in ((m1, u1_lit), (m2, u2_lit)):
                        if already_lit:
                            continue
                        other = m2 if member_obj.id == m1.id else m1
                        if is_last_call:
                            dm_title = f"🚨 FINAL CALL (90 MINS LEFT) • {cur}-Day Streak with {other.display_name}!"
                            dm_desc = (
                                f"**LAST CHANCE!** Your **{stage['title']}** streak ({stage['icon']} **{cur} Days**) in **AMBANIMESQD** will reset at **00:00 WIB**!\n"
                                f"Reply to **{other.display_name}** or join voice right now before midnight!\n\n"
                                f"*(**KESEMPATAN TERAKHIR!** **Streak {cur} Hari** kalian dengan **{other.display_name}** akan hangus pukul **00:00 WIB**! Segera kirim pesan atau masuk voice sekarang!)*"
                            )
                        else:
                            dm_title = f"⌛ Don't Lose Your {cur}-Day Streak with {other.display_name}!"
                            dm_desc = (
                                f"Your **{stage['title']}** streak ({stage['icon']} **{cur} Days**) in **AMBANIMESQD** expires at **00:00 WIB**!\n"
                                f"Jump back into **AMBANIMESQD** and chat or voice with **{other.display_name}** tonight.\n\n"
                                f"*(Jangan biarkan **Streak {cur} Hari** kalian dengan **{other.display_name}** padam pukul **00:00 WIB**! Masuk ke server **AMBANIMESQD** dan ajak ngobrol malam ini.)*"
                            )

                        dm_embed = discord.Embed(
                            title=dm_title,
                            description=dm_desc,
                            color=discord.Color.from_rgb(235, 64, 52) if is_last_call else stage["embed_color"],
                        )
                        dm_embed.set_footer(text="AMBANIMESQD • Automatic Streak Protection Reminder")
                        view = discord.ui.View()
                        view.add_item(discord.ui.Button(
                            label="Open AMBANIMESQD Server • Buka Server",
                            emoji="🔥",
                            style=discord.ButtonStyle.link,
                            url=jump_url,
                        ))
                        try:
                            await member_obj.send(embed=dm_embed, view=view)
                        except (discord.Forbidden, discord.HTTPException):
                            dm_failed_members.append(member_obj)
                        await asyncio.sleep(0.35)

                    # 2. Fallback HANYA jika DM member dikunci -> kirim ke channel streak
                    if dm_failed_members and fallback_ch:
                        mentions_str = " ".join(m.mention for m in dm_failed_members)
                        ch_title = (
                            f"🚨 LAST CALL STREAK • HAMPIR PADAM ({stage['icon']} {cur}D)"
                            if is_last_call
                            else f"⌛ STREAK EXPIRING TONIGHT • PENGINGAT STREAK ({stage['icon']} {cur}D)"
                        )
                        fallback_embed = discord.Embed(
                            title=ch_title,
                            description=(
                                f"{m1.mention} × {m2.mention} — Your **{cur}-Day Duo Streak** (**{stage['title']}**) will reset at **00:00 WIB**!\n"
                                f"Chat together or hop into voice in **AMBANIMESQD** now to keep your flame alive! 🔥\n\n"
                                f"*(Streak **{cur} Hari** kalian akan padam pukul **00:00 WIB**! Ayo saling balas chat atau masuk voice bareng di server **AMBANIMESQD** sekarang!)*"
                            ),
                            color=discord.Color.from_rgb(235, 64, 52) if is_last_call else stage["embed_color"],
                        )
                        fallback_embed.set_footer(text="AMBANIMESQD • Pengingat otomatis dikirim ke sini karena DM member dikunci")
                        try:
                            await fallback_ch.send(content=mentions_str, embed=fallback_embed)
                        except Exception:
                            pass
                        await asyncio.sleep(0.35)
                    break

    @daily_streak_reminder_loop.before_loop
    async def before_reminder_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(
        name="invite",
        description="Invite a friend to start a TikTok-style Duo Streak / Ajak teman bikin Duo Streak"
    )
    @app_commands.describe(partner="Select the member you want to build a streak with / Pilih partner streak")
    async def invite_streak(self, interaction: discord.Interaction, partner: discord.Member):
        if partner.bot or partner.id == interaction.user.id:
            return await interaction.response.send_message(
                "❌ You can only start a Duo Streak with another member.\n*(Pilih member lain, bukan bot atau diri sendiri.)*",
                ephemeral=True,
            )
        if not self.pool:
            return await interaction.response.send_message("❌ Database is unavailable.", ephemeral=True)

        await interaction.response.defer()

        u1, u2 = normalize_pair(interaction.user.id, partner.id)
        async with self.pool.acquire() as conn:
            existing = await conn.fetchrow(
                "SELECT current_streak FROM public.member_streaks WHERE user1_id = $1 AND user2_id = $2",
                u1, u2,
            )
            if existing:
                await interaction.delete_original_response()
                return await interaction.followup.send(
                    f"🔥 You already have an active Duo Streak (**{existing['current_streak']} days**) with {partner.mention}!\n"
                    f"*(Kamu sudah memiliki Duo Streak aktif selama **{existing['current_streak']} hari** dengan {partner.mention}!)*",
                    ephemeral=True,
                )

            count_me = await conn.fetchval(
                "SELECT COUNT(*) FROM public.member_streaks WHERE user1_id = $1 OR user2_id = $1",
                interaction.user.id,
            )
            if count_me >= MAX_PARTNERS_PER_USER:
                await interaction.delete_original_response()
                return await interaction.followup.send(
                    f"❌ You already have **{MAX_PARTNERS_PER_USER}/{MAX_PARTNERS_PER_USER}** active streak partners. Use `/streak end` first.\n"
                    f"*(Slot partner streak kamu sudah penuh **{MAX_PARTNERS_PER_USER}/{MAX_PARTNERS_PER_USER}**. Gunakan `/streak end` terlebih dahulu.)*",
                    ephemeral=True,
                )

        embed = discord.Embed(
            title="🕯️ Duo Streak Invitation • Undangan Streak Berdua",
            description=(
                f"{interaction.user.mention} invited {partner.mention} to ignite a **Duo Streak** in **AMBANIMESQD**!\n"
                f"*({interaction.user.mention} mengundang {partner.mention} untuk menyalakan **Duo Streak** di server **AMBANIMESQD**!)*\n\n"
                "**TikTok Flame Evolutions / Tingkatan Api:**\n"
                "• **1 Day** → 🔥 *First Spark* *(Percikan Pertama)*\n"
                "• **3 Days** → 🔥✨ *Kindled Flame* *(Api Terjaga)*\n"
                "• **10 Days** → 🧡🔥 *Blazing Bond* *(Ikatan Membara)*\n"
                "• **30 Days** → ❤️‍🔥👑 *Crimson Inferno* *(Kobaran Royal)*\n"
                "• **70 Days** → 💜🔥 *Royal Amethyst* *(Kobaran Ungu Bangsawan)*\n"
                "• **100+ Days** → 💠🔥 *Celestial Phoenix* *(Api Abadi)*\n\n"
                f"👇 **{partner.display_name}**, click below to accept! *(Klik tombol di bawah untuk menerima!)*"
            ),
            color=discord.Color.from_rgb(212, 175, 55),
        )
        embed.set_footer(text="AMBANIMESQD • Auto-Flex cards drop automatically at Day 1, 3, 10, 30, 70 & 100!")
        view = StreakInviteView(interaction.user, partner, self.pool)
        await interaction.followup.send(content=partner.mention, embed=embed, view=view)

    @app_commands.command(
        name="status",
        description="View active Duo Streaks, flame stages & nudge partners / Cek status & colek partner streak"
    )
    @app_commands.describe(member="Select a member (leave blank for yourself) / Pilih member")
    async def status_streak(self, interaction: discord.Interaction, member: discord.Member | None = None):
        if not self.pool:
            return await interaction.response.send_message("❌ Database is unavailable.", ephemeral=True)

        await interaction.response.defer()

        target = member or interaction.user
        today_date, yesterday_date, _ = get_wib_dates()

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT user1_id, user2_id, current_streak, longest_streak, user1_last_date, user2_last_date, last_completed_date
                FROM public.member_streaks
                WHERE user1_id = $1 OR user2_id = $1
                ORDER BY current_streak DESC, longest_streak DESC
                """,
                target.id,
            )

        if not rows:
            return await interaction.followup.send(
                f"🕯️ **{target.display_name}** has no active Duo Streak partners yet.\n"
                f"Use **`/streak invite @friend`** to start your first streak!\n"
                f"*(Belum ada partner Duo Streak. Gunakan **`/streak invite @teman`** untuk memulai!)*"
            )

        embed = discord.Embed(
            title=f"🔥 Duo Streak Dossier — {clean_card_name(target.display_name, target.name)}",
            description=(
                f"Active Bonds / Ikatan Aktif: **{len(rows)}/{MAX_PARTNERS_PER_USER}** • Resets at **00:00 WIB**"
            ),
            color=discord.Color.from_rgb(212, 175, 55),
        )
        embed.set_thumbnail(url=target.display_avatar.url)

        pending_partners: list[tuple[discord.Member, int]] = []

        for r in rows:
            is_u1 = r["user1_id"] == target.id
            partner_id = r["user2_id"] if is_u1 else r["user1_id"]
            partner_obj = interaction.guild.get_member(partner_id)
            partner_name = (
                clean_card_name(partner_obj.display_name, partner_obj.name)
                if partner_obj
                else f"Member ({partner_id})"
            )

            cur = r["current_streak"] or 0
            best = r["longest_streak"] or 0
            last_done = r["last_completed_date"]

            if last_done is not None and last_done < yesterday_date:
                cur = 0

            stage = get_flame_stage(cur)
            my_done = (r["user1_last_date"] if is_u1 else r["user2_last_date"]) == today_date
            partner_done = (r["user2_last_date"] if is_u1 else r["user1_last_date"]) == today_date

            if last_done == today_date:
                daily_badge = "✅ **2/2 Ignited Today** 🔥 *(Api hari ini menyala!)*"
            else:
                if partner_obj and target.id == interaction.user.id:
                    pending_partners.append((partner_obj, cur))

                if my_done and not partner_done:
                    daily_badge = f"⏳ **1/2** — Waiting for **{partner_name}** to reply/voice *(Menunggu balasan partner)*"
                elif not my_done and partner_done:
                    daily_badge = f"⚡ **1/2** — **{partner_name}** already sparked! Reply now *(Partner sudah aktif, ayo balas!)*"
                elif last_done == yesterday_date and cur > 0:
                    daily_badge = "⌛ **0/2 Expiring Tonight!** Chat/voice before 00:00 WIB *(Hampir padam malam ini!)*"
                else:
                    daily_badge = "🕯️ **0/2** — Chat or voice together to ignite *(Ajak ngobrol/voice untuk menyalakan)*"

            embed.add_field(
                name=f"{stage['icon']} {partner_name} — **{cur} Days** ({stage['title']})",
                value=f"{daily_badge}\n🏆 Best Record / Rekor Terpanjang: **{best} Days**",
                inline=False,
            )

        embed.set_footer(text="AMBANIMESQD • Auto-Flex cards drop at milestones | Nudge: /streak nudge @partner")

        if pending_partners and target.id == interaction.user.id:
            view = StreakNudgeView(interaction.user, pending_partners)
            await interaction.followup.send(embed=embed, view=view)
        else:
            await interaction.followup.send(embed=embed)

    @app_commands.command(
        name="nudge",
        description="Send a TikTok-style reminder to your partner to chat in AMBANIMESQD / Colek partner streak"
    )
    @app_commands.describe(partner="Select your streak partner to remind / Pilih partner streak")
    async def nudge_streak(self, interaction: discord.Interaction, partner: discord.Member):
        if not self.pool:
            return await interaction.response.send_message("❌ Database is unavailable.", ephemeral=True)

        if partner.bot or partner.id == interaction.user.id:
            return await interaction.response.send_message(
                "❌ Select a valid streak partner. *(Pilih partner streak yang valid.)*",
                ephemeral=True,
            )

        u1, u2 = normalize_pair(interaction.user.id, partner.id)
        today_date, yesterday_date, _ = get_wib_dates()

        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT current_streak, last_completed_date
                FROM public.member_streaks
                WHERE user1_id = $1 AND user2_id = $2
                """,
                u1, u2,
            )

        if not row:
            return await interaction.response.send_message(
                f"❌ You don't have a Duo Streak with {partner.mention} yet. Invite them via `/streak invite`!\n"
                f"*(Kamu belum memiliki Duo Streak dengan {partner.mention}. Undang lewat `/streak invite`!)*",
                ephemeral=True,
            )

        if row["last_completed_date"] == today_date:
            return await interaction.response.send_message(
                f"🔥 Your Duo Streak with {partner.mention} is already **2/2 Ignited Today**!\n"
                f"*(Duo Streak kalian hari ini sudah menyala **2/2**!)*",
                ephemeral=True,
            )

        now = time.time()
        last_nudge = _nudge_cooldowns.get((u1, u2), 0)
        if now - last_nudge < 7200:
            mins_left = max(1, int((7200 - (now - last_nudge)) // 60))
            return await interaction.response.send_message(
                f"⏳ You already nudged {partner.mention} recently. Try again in **{mins_left} mins**.\n"
                f"*(Kamu baru saja mencolek {partner.mention}. Coba lagi dalam **{mins_left} menit**.)*",
                ephemeral=True,
            )

        _nudge_cooldowns[(u1, u2)] = now
        cur = row["current_streak"] or 0
        if row["last_completed_date"] and row["last_completed_date"] < yesterday_date:
            cur = 0
        stage = get_flame_stage(cur)

        embed = discord.Embed(
            title=f"🔔 STREAK REMINDER • PENGINGAT STREAK ({stage['icon']} {cur}D)",
            description=(
                f"Hey {partner.mention}! {interaction.user.mention} is inviting you to chat or join voice in **AMBANIMESQD** right now to ignite your **{cur}-Day Streak** (**{stage['title']}**) before **00:00 WIB**!\n\n"
                f"*(Hai {partner.mention}! {interaction.user.mention} mengajakmu ngobrol atau masuk voice di server **AMBANIMESQD** sekarang untuk menyalakan **Streak {cur} Hari** kalian sebelum pukul **00:00 WIB**!)*"
            ),
            color=stage["embed_color"],
        )
        embed.set_footer(text="AMBANIMESQD • Reply in chat or join voice together!")
        await interaction.response.send_message(content=partner.mention, embed=embed)

    @app_commands.command(
        name="leaderboard",
        description="View Top 10 longest Duo Streaks in AMBANIMESQD / Lihat Top 10 pasangan streak terlama"
    )
    async def leaderboard_streak(self, interaction: discord.Interaction):
        if not self.pool:
            return await interaction.response.send_message("❌ Database is unavailable.", ephemeral=True)

        await interaction.response.defer()

        _, yesterday_date, _ = get_wib_dates()
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT user1_id, user2_id, current_streak, longest_streak, last_completed_date
                FROM public.member_streaks
                WHERE current_streak > 0
                ORDER BY current_streak DESC, longest_streak DESC
                LIMIT 10
                """
            )

        valid_rows = []
        for r in rows:
            cur = r["current_streak"] or 0
            if r["last_completed_date"] and r["last_completed_date"] < yesterday_date:
                continue
            valid_rows.append((r["user1_id"], r["user2_id"], cur, r["longest_streak"] or 0))

        if not valid_rows:
            return await interaction.followup.send(
                "🕯️ No active Duo Streaks on the board yet. Use `/streak invite @friend` to claim #1!\n"
                "*(Belum ada pasangan streak aktif. Gunakan `/streak invite @teman` untuk merebut posisi #1!)*"
            )

        lines = []
        medals = ["🥇", "🥈", "🥉"]
        for idx, (uid1, uid2, cur, best) in enumerate(valid_rows, start=1):
            m1 = interaction.guild.get_member(uid1)
            m2 = interaction.guild.get_member(uid2)
            n1 = clean_card_name(m1.display_name, m1.name) if m1 else f"User({uid1})"
            n2 = clean_card_name(m2.display_name, m2.name) if m2 else f"User({uid2})"
            stage = get_flame_stage(cur)
            prefix = medals[idx - 1] if idx <= 3 else f"`#{idx}`"
            lines.append(f"{prefix} **{n1}** × **{n2}** — {stage['icon']} `{cur}d` *(Best: {best}d)*")

        embed = discord.Embed(
            title="🏆 AMBANIMESQD • Top Duo Streaks / Peringkat Streak Berdua",
            description="\n".join(lines),
            color=discord.Color.from_rgb(212, 175, 55),
        )
        embed.set_footer(text="Chat or hang out in voice daily in AMBANIMESQD to climb the ranks!")
        await interaction.followup.send(embed=embed)

    @app_commands.command(
        name="set-channel",
        description="[Admin] Set fallback channel when member DMs are closed / Atur channel cadangan pengingat streak"
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(channel="Select fallback channel when DMs are locked / Pilih channel cadangan")
    async def set_streak_channel(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None):
        target_ch = channel or interaction.channel
        if interaction.guild:
            _custom_reminder_channels[interaction.guild.id] = target_ch.id
        await interaction.response.send_message(
            f"✅ Streak reminders will be sent via **DM first**, and only fallback to {target_ch.mention} if a member's DM is locked.\n"
            f"*(Pengingat streak dikirim ke **DM terlebih dahulu**, dan hanya dialihkan ke {target_ch.mention} jika DM member dikunci.)*",
            ephemeral=True,
        )

    @app_commands.command(
        name="end",
        description="End an active Duo Streak with a partner / Akhiri streak dengan partner"
    )
    @app_commands.describe(partner="Select the partner whose streak you want to end / Pilih partner")
    async def end_streak(self, interaction: discord.Interaction, partner: discord.Member):
        if not self.pool:
            return await interaction.response.send_message("❌ Database is unavailable.", ephemeral=True)

        await interaction.response.defer(ephemeral=True)

        u1, u2 = normalize_pair(interaction.user.id, partner.id)
        async with self.pool.acquire() as conn:
            deleted = await conn.execute(
                "DELETE FROM public.member_streaks WHERE user1_id = $1 AND user2_id = $2",
                u1, u2,
            )

        if deleted == "DELETE 0":
            return await interaction.followup.send(
                f"You don't have an active streak with {partner.mention}.\n"
                f"*(Kamu tidak memiliki streak aktif dengan {partner.mention}.)*",
                ephemeral=True,
            )

        _active_pairs_cache.discard((u1, u2))
        await interaction.followup.send(
            f"🕯️ Your Duo Streak with {partner.mention} has been ended.\n"
            f"*(Duo Streak kamu dengan {partner.mention} telah diakhiri.)*",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(StreakCog(bot))