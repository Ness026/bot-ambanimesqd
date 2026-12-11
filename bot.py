import io
import math
import os
import re
import sqlite3
import unicodedata
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageFont

from utils.database import (
    close_db_pool,
    get_all_member_ids,
    get_member_data,
    init_db_pool,
    save_member_data,
    sync_member_profile,
)

# 1. Load configuration from .env
load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
INTRO_CHANNEL_ID = int(os.getenv("INTRO_CHANNEL_ID", "0").strip() or "0")
KTP_CHANNEL_ID = int(os.getenv("KTP_CHANNEL_ID", "0").strip() or "0")
LEVEL_CHANNEL_ID = int(os.getenv("LEVEL_CHANNEL_ID", "1579400506525089924").strip() or "1579400506525089924")
MEMBER_ROLE_ID = int(os.getenv("MEMBER_ROLE_ID", "0").strip() or "0")
MALE_ROLE_ID = int(os.getenv("MALE_ROLE_ID", "0").strip() or "0")
FEMALE_ROLE_ID = int(os.getenv("FEMALE_ROLE_ID", "0").strip() or "0")
LEVEL_DB_PATH = "database.db"

# Support & Guide Channels
GUIDE_CHANNEL_ID = 1580138030671601767
TICKET_CHANNEL_ID = 1579745699434729493

# Official AMBANIMESQD & Owner Portal URLs
WEB_URL = "https://ambanimesqd.dpdns.org/"
JADWAL_WEB_URL = "https://ambanimesqd.dpdns.org/jadwal.html"
MEMBER_WEB_URL = "https://ambanimesqd.dpdns.org/member.html"
VAULT_WEB_URL = "https://ambanimesqd.dpdns.org/vault.html"
OWNER_WEB_URL = "https://lythness.devs.surf/"

# Server Role Keywords
KARTU_KEYWORDS = ["KING", "QUEEN", "JACK", "SPADE", "DIAMOND", "HEART", "CLUB"]

# Strip rank tags [...], luxury tags 「...」, or pipe rank suffixes like "| Kreator Magang"
RANK_TAG_PATTERN = re.compile(
    r"\s*(?:\[[^\]]*(?:Wibu|Creator|Kreator|Gaming|Gamer|All-Rounder|All Role|Lv\.\d+)[^\]]*\]|「[^」]*」|\|\s*(?:Wibu|Creator|Kreator|Gaming|Gamer|All-Rounder|All Role|Grand|Viral|True|Edit|Arena|Otaku|Esports|Pro).*)$",
    re.IGNORECASE,
)


class WebLinkView(discord.ui.View):
    def __init__(self):
        super().__init__()
        self.add_item(discord.ui.Button(
            label="Official Portal",
            emoji="🌐",
            style=discord.ButtonStyle.link,
            url=WEB_URL
        ))
        self.add_item(discord.ui.Button(
            label="Anime Schedule",
            emoji="📅",
            style=discord.ButtonStyle.link,
            url=JADWAL_WEB_URL
        ))
        self.add_item(discord.ui.Button(
            label="Member Registry",
            emoji="🪪",
            style=discord.ButtonStyle.link,
            url=MEMBER_WEB_URL
        ))
        self.add_item(discord.ui.Button(
            label="Creator Vault",
            emoji="📁",
            style=discord.ButtonStyle.link,
            url=VAULT_WEB_URL
        ))


class MemberDirectoryView(discord.ui.View):
    def __init__(self):
        super().__init__()
        self.add_item(discord.ui.Button(
            label="View in Registry • Lihat di Direktori",
            emoji="🌐",
            style=discord.ButtonStyle.link,
            url=MEMBER_WEB_URL
        ))


class HelpLinkView(discord.ui.View):
    def __init__(self, guild_id: int | None = None):
        super().__init__()
        if guild_id:
            self.add_item(discord.ui.Button(
                label="Bot & Server Guide",
                emoji="📘",
                style=discord.ButtonStyle.link,
                url=f"https://discord.com/channels/{guild_id}/{GUIDE_CHANNEL_ID}"
            ))
            self.add_item(discord.ui.Button(
                label="Open Support Ticket",
                emoji="🎫",
                style=discord.ButtonStyle.link,
                url=f"https://discord.com/channels/{guild_id}/{TICKET_CHANNEL_ID}"
            ))
        self.add_item(discord.ui.Button(
            label="Owner Portal (Lythness)",
            emoji="👑",
            style=discord.ButtonStyle.link,
            url=OWNER_WEB_URL
        ))


# 2. Automatic Gender Detection (English & Indonesian variations)
def detect_gender(text: str):
    clean = text.strip().lower()
    words = set(re.findall(r"[a-z]+", clean))

    female_exact = {
        "w", "p", "f", "pr", "wanita", "perempuan", "cewek", "cewe", "cwe",
        "female", "woman", "girl", "wedok", "awewe", "akhwat", "betina",
        "she", "her", "sis", "mbak", "teh", "neng", "putri", "ratu"
    }
    male_exact = {
        "l", "m", "lk", "pria", "laki", "lakilaki", "lelaki", "cowok", "cowo", "cwo",
        "male", "man", "boy", "lanang", "lalaki", "ikhwan", "jantan",
        "he", "him", "bro", "mas", "bang", "kang", "pangeran", "raja"
    }

    if words & female_exact:
        return "female"
    if words & male_exact:
        return "male"

    female_sub = ["wanita", "perempuan", "cewek", "cewe", "female", "woman", "girl", "wedok", "awewe", "akhwat"]
    male_sub = ["pria", "laki", "cowok", "cowo", "lanang", "lalaki", "ikhwan", "jantan"]

    if any(k in clean for k in female_sub):
        return "female"
    if any(k in clean for k in male_sub):
        return "male"

    return None


# 3. Clean & Normalize Stored Fields (Supports Both New 5-Field Form & Legacy Entries)
def sanitize_unicode_text(text: str) -> str:
    """Mengonversi font hias Unicode (NFKC) menjadi huruf Latin bersih tanpa kotak rusak."""
    nfkc = unicodedata.normalize("NFKC", text)
    nfkd = unicodedata.normalize("NFKD", nfkc)
    ascii_chars = "".join(ch for ch in nfkd if 32 <= ord(ch) <= 126)
    return re.sub(r"\s+", " ", ascii_chars).strip()


def clean_role_name(name: str) -> str:
    cleaned = sanitize_unicode_text(name)
    cleaned = cleaned.replace("•", "").strip(" -•|")
    return cleaned if cleaned else name.strip()


def clean_display_name(name: str, fallback: str) -> str:
    """Membersihkan tag pangkat & font Unicode hias agar nama member bersih dan rapi."""
    without_tag = RANK_TAG_PATTERN.sub("", name).strip()
    cleaned = sanitize_unicode_text(without_tag)
    cleaned = cleaned.strip(" |•-_~*")
    if len(cleaned) < 2:
        cleaned = sanitize_unicode_text(fallback)
    return cleaned[:28] if cleaned else fallback[:24]


def format_age_display(umur_raw: str) -> str:
    """Memformat kolom Umur agar bersih (termasuk jika data lama masih menyimpan umur/zodiak)."""
    clean = sanitize_unicode_text(umur_raw)
    if not clean:
        return "-"
    if re.fullmatch(r"\d{1,3}", clean):
        return f"{clean} Years • Tahun"
    m_unit = re.match(r"^(\d{1,3})\s*(?:th|thn|tahun|yo|yrs?|years?)$", clean, re.IGNORECASE)
    if m_unit:
        return f"{m_unit.group(1)} Years • Tahun"
    m_legacy = re.match(r"^(\d{1,3})\s*[/•\-]", clean)
    if m_legacy:
        return f"{m_legacy.group(1)} Years • Tahun"
    return clean


def extract_hobby_and_bio(hobi_raw: str, biodata_raw: str) -> tuple[str, str]:
    """Mengambil Hobi dan Biodata bersih (mendukung input baru maupun format lama)."""
    legacy_hobbies = []
    bio_lines = []

    hobby_pattern = re.compile(r"^[\-\•\*\s]*(?:hobi|hobbi|hobby|hobbies)\s*[:\-]\s*", re.IGNORECASE)
    anime_pattern = re.compile(r"^[\-\•\*\s]*(?:anime(?:\s*fav(?:orit|orite)?)?|fav(?:orit|orite)?(?:\s*anime)?|manga)\s*[:\-]\s*", re.IGNORECASE)
    bio_prefix_pattern = re.compile(r"^[\-\•\*\s]*(?:bio|biodata(?:\s*intro)?|biography)\s*[:\-]\s*", re.IGNORECASE)

    has_legacy_tags = False
    for raw_line in biodata_raw.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if hobby_pattern.match(line):
            has_legacy_tags = True
            val = sanitize_unicode_text(hobby_pattern.sub("", line))
            if val:
                legacy_hobbies.append(val)
        elif anime_pattern.match(line):
            has_legacy_tags = True
        else:
            if bio_prefix_pattern.match(line):
                has_legacy_tags = True
            cleaned_bio = sanitize_unicode_text(bio_prefix_pattern.sub("", line))
            if cleaned_bio:
                bio_lines.append(cleaned_bio)

    if has_legacy_tags and legacy_hobbies:
        final_hobby = " • ".join(legacy_hobbies)
    else:
        final_hobby = sanitize_unicode_text(hobi_raw) or "-"

    final_bio = " ".join(bio_lines) if bio_lines else ""
    return final_hobby, final_bio


def get_member_web_roles(member: discord.Member) -> list[str]:
    """Collect card roles + active luxury rank role for Supabase Web Directory sync."""
    card_roles = [
        clean_role_name(r.name)
        for r in reversed(member.roles)
        if any(k in r.name.upper() for k in KARTU_KEYWORDS)
    ]
    level_roles = [
        clean_role_name(r.name)
        for r in reversed(member.roles)
        if re.search(
            r"(?:Wibu|Kreator|Creator|Gamer|Gaming|All-Rounder|Grand|Viral|True|Edit|Arena|Otaku|Esports|Pro)\s+(?:Novice|Apprentice|Artisan|Virtuoso|Creator|Celebrity|Luminary|Trendsetter|Icon|Contender|All-Rounder|Pemula|Magang|Senior|Suhu|Sepuh|Lv\.\s*\d+)",
            r.name,
            re.IGNORECASE,
        )
    ]
    combined = []
    for item in card_roles + level_roles:
        if item and item not in combined:
            combined.append(item)
    return combined


def get_member_activity_levels(user_id: int) -> tuple[int, int, int]:
    """Fetch Wibu, Creator, and Gamer levels from database.db."""
    try:
        with sqlite3.connect(LEVEL_DB_PATH) as conn:
            cur = conn.execute(
                "SELECT wibu_lvl, creator_lvl, gaming_lvl FROM user_levels WHERE user_id = ?",
                (user_id,),
            )
            row = cur.fetchone()
            if row:
                return int(row[0] or 1), int(row[1] or 1), int(row[2] or 1)
    except Exception:
        pass
    return 1, 1, 1


# 4. Pixel-accurate Text & Circular Image Helpers
def load_font(path: str, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def find_logo_path() -> str | None:
    candidates = [
        os.path.join("assets", "logo.jpg"),
        os.path.join("assets", "logo.jpeg"),
        os.path.join("assets", "logo.png"),
        "logo.jpg",
        "logo.jpeg",
        "logo.png",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


def paste_circular_image(
    base: Image.Image,
    source: Image.Image,
    cx: int,
    cy: int,
    diameter: int,
    outer_ring_color: tuple,
    inner_ring_color: tuple | None = None,
    ring_width: int = 2,
    outer_gap: int = 6,
    jewel_dots: int = 0,
):
    """Menempelkan gambar berbentuk lingkaran tajam (4x supersampling) dengan bingkai emas mewah."""
    ss_size = diameter * 4
    w, h = source.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    cropped = source.crop((left, top, left + side, top + side)).convert("RGBA")
    resized_ss = cropped.resize((ss_size, ss_size), Image.Resampling.LANCZOS)

    mask_ss = Image.new("L", (ss_size, ss_size), 0)
    ImageDraw.Draw(mask_ss).ellipse((0, 0, ss_size - 1, ss_size - 1), fill=255)
    mask = mask_ss.resize((diameter, diameter), Image.Resampling.LANCZOS)
    circle_img = resized_ss.resize((diameter, diameter), Image.Resampling.LANCZOS)

    x = cx - diameter // 2
    y = cy - diameter // 2
    base.paste(circle_img, (x, y), mask)

    draw = ImageDraw.Draw(base, "RGBA")
    r_main = diameter // 2 + 2
    draw.ellipse(
        [cx - r_main, cy - r_main, cx + r_main, cy + r_main],
        outline=outer_ring_color,
        width=ring_width,
    )

    if inner_ring_color is not None:
        r_outer = r_main + outer_gap
        draw.ellipse(
            [cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer],
            outline=inner_ring_color,
            width=1,
        )
        if jewel_dots > 0:
            step = 360 // jewel_dots
            for deg in range(0, 360, step):
                rad = math.radians(deg)
                jx = cx + int(math.cos(rad) * r_outer)
                jy = cy + int(math.sin(rad) * r_outer)
                draw.ellipse([jx - 2, jy - 2, jx + 2, jy + 2], fill=outer_ring_color)


def wrap_text_by_pixel(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    lines = []
    for paragraph in text.splitlines():
        if not paragraph.strip():
            continue
        words = paragraph.split(" ")
        current = ""
        for word in words:
            test = f"{current} {word}".strip()
            if draw.textlength(test, font=font) <= max_width:
                current = test
            else:
                if current:
                    lines.append(current)
                if draw.textlength(word, font=font) > max_width:
                    chunk = ""
                    for ch in word:
                        if draw.textlength(chunk + ch, font=font) <= max_width:
                            chunk += ch
                        else:
                            lines.append(chunk)
                            chunk = ch
                    current = chunk
                else:
                    current = word
        if current:
            lines.append(current)
    return lines


def ellipsize_line(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> str:
    if draw.textlength(text, font=font) <= max_width:
        return text
    trimmed = text.rstrip()
    while trimmed and draw.textlength(trimmed + "…", font=font) > max_width:
        trimmed = trimmed[:-1]
    return (trimmed + "…") if trimmed else "…"


def draw_single_line_fit(
    draw: ImageDraw.ImageDraw,
    text: str,
    x: int,
    y: int,
    max_width: int,
    font_path: str,
    start_size: int,
    min_size: int,
    fill: tuple,
    anchor: str | None = None,
):
    chosen_font = load_font(font_path, min_size)
    for size in range(start_size, min_size - 1, -1):
        f = load_font(font_path, size)
        if draw.textlength(text, font=f) <= max_width:
            chosen_font = f
            break
    final_text = ellipsize_line(draw, text, chosen_font, max_width)
    draw.text((x, y), final_text, font=chosen_font, fill=fill, anchor=anchor)


def draw_fitted_multiline(
    draw: ImageDraw.ImageDraw,
    text: str,
    x: int,
    y: int,
    max_width: int,
    max_height: int,
    font_path: str,
    start_size: int,
    min_size: int,
    max_lines: int,
    fill: tuple,
    line_spacing_ratio: float = 1.28,
    v_center: bool = False,
):
    chosen_font = None
    chosen_lines = []
    chosen_lh = int(min_size * line_spacing_ratio)

    for size in range(start_size, min_size - 1, -1):
        f = load_font(font_path, size)
        lines = wrap_text_by_pixel(draw, text, f, max_width)
        lh = max(int(size * line_spacing_ratio), size + 4)
        if len(lines) <= max_lines and (len(lines) * lh) <= max_height:
            chosen_font = f
            chosen_lines = lines
            chosen_lh = lh
            break

    if chosen_font is None:
        chosen_font = load_font(font_path, min_size)
        chosen_lh = max(int(min_size * line_spacing_ratio), min_size + 4)
        allowed_lines = max(1, min(max_lines, max_height // chosen_lh))
        all_lines = wrap_text_by_pixel(draw, text, chosen_font, max_width)
        chosen_lines = all_lines[:allowed_lines]
        if len(all_lines) > allowed_lines and chosen_lines:
            chosen_lines[-1] = ellipsize_line(draw, chosen_lines[-1], chosen_font, max_width)

    total_h = len(chosen_lines) * chosen_lh
    draw_y = y + max(0, (max_height - total_h) // 2) if v_center else y

    for line in chosen_lines:
        draw.text((x, draw_y), line, font=chosen_font, fill=fill)
        draw_y += chosen_lh


# 5. Classic Victorian / Dark Academia Vector Ornaments
def draw_victorian_corner(draw: ImageDraw.ImageDraw, x: int, y: int, dx: int, dy: int, gold: tuple, gold_dim: tuple):
    """Ornamen sudut klasik bergaya Victorian Dark Academia."""
    outer_len = 44
    inner_len = 26
    draw.line([(x, y), (x + dx * outer_len, y)], fill=gold, width=2)
    draw.line([(x, y), (x, y + dy * outer_len)], fill=gold, width=2)
    draw.line([(x + dx * 6, y + dy * 6), (x + dx * inner_len, y + dy * 6)], fill=gold_dim, width=1)
    draw.line([(x + dx * 6, y + dy * 6), (x + dx * 6, y + dy * inner_len)], fill=gold_dim, width=1)

    cx, cy = x + dx * 12, y + dy * 12
    diamond = [(cx, cy - 5), (cx + 5, cy), (cx, cy + 5), (cx - 5, cy)]
    draw.polygon(diamond, fill=gold)
    draw.ellipse([x + dx * outer_len - 2, y - 2, x + dx * outer_len + 2, y + 2], fill=gold)
    draw.ellipse([x - 2, y + dy * outer_len - 2, x + 2, y + dy * outer_len + 2], fill=gold)


def draw_scroll_divider(draw: ImageDraw.ImageDraw, x1: int, x2: int, y: int, gold: tuple, gold_dim: tuple):
    """Garis pemisah horizontal dengan aksen permata tengah ala manuskrip klasik."""
    mid = (x1 + x2) // 2
    draw.line([(x1, y), (mid - 10, y)], fill=gold_dim, width=1)
    draw.line([(mid + 10, y), (x2, y)], fill=gold_dim, width=1)
    draw.polygon([(mid, y - 3), (mid + 5, y), (mid, y + 3), (mid - 5, y)], fill=gold)


def draw_card_suits_vector(draw: ImageDraw.ImageDraw, start_x: int, cy: int, gold: tuple, crimson: tuple):
    """Menggambar 4 simbol remi (Spade, Heart, Diamond, Club) secara vektor agar tidak pernah jadi kotak."""
    sx = start_x
    draw.polygon([(sx, cy - 6), (sx + 5, cy), (sx, cy + 3), (sx - 5, cy)], fill=gold)
    draw.polygon([(sx, cy + 1), (sx + 3, cy + 6), (sx - 3, cy + 6)], fill=gold)

    hx = start_x + 17
    draw.ellipse([hx - 5, cy - 5, hx, cy], fill=crimson)
    draw.ellipse([hx, cy - 5, hx + 5, cy], fill=crimson)
    draw.polygon([(hx - 5, cy - 2), (hx + 5, cy - 2), (hx, cy + 6)], fill=crimson)

    dx = start_x + 34
    draw.polygon([(dx, cy - 6), (dx + 5, cy), (dx, cy + 6), (dx - 5, cy)], fill=gold)

    cx = start_x + 51
    draw.ellipse([cx - 2.5, cy - 6, cx + 2.5, cy - 1], fill=crimson)
    draw.ellipse([cx - 5, cy - 2, cx, cy + 3], fill=crimson)
    draw.ellipse([cx, cy - 2, cx + 5, cy + 3], fill=crimson)
    draw.polygon([(cx, cy + 1), (cx + 2.5, cy + 6), (cx - 2.5, cy + 6)], fill=crimson)


# 6. Role Pills & Profession Level Badges
def draw_role_pills(draw, roles, start_x, start_y, max_x, font_path, box_height=74):
    if not roles:
        f_empty = load_font("assets/Poppins-Regular.ttf", 14)
        draw.text((start_x, start_y + 24), "No card roles assigned yet • Belum ada role kartu", font=f_empty, fill=(165, 156, 144, 255))
        return

    font = load_font(font_path, 13)
    pad_x = 16
    pill_h = 30
    gap_x = 10
    gap_y = 8

    rows = []
    current_row = []
    current_x = start_x

    for idx, role in enumerate(roles[:8]):
        label = clean_role_name(role.name)
        bbox = draw.textbbox((0, 0), label, font=font)
        text_w = bbox[2] - bbox[0]
        pill_w = min(text_w + (pad_x * 2), max_x - start_x)

        if current_row and (current_x + pill_w > max_x):
            if len(rows) == 1:
                rem = len(roles) - idx
                if rem > 0:
                    plus_label = f"+{rem}"
                    pb = draw.textbbox((0, 0), plus_label, font=font)
                    pw = (pb[2] - pb[0]) + (pad_x * 2)
                    if current_x + pw <= max_x:
                        current_row.append((None, plus_label, pb, pw))
                break
            rows.append(current_row)
            current_row = []
            current_x = start_x

        current_row.append((role, label, bbox, pill_w))
        current_x += pill_w + gap_x

    if current_row:
        rows.append(current_row)

    rows = rows[:2]
    total_h = (len(rows) * pill_h) + ((len(rows) - 1) * gap_y)
    y = start_y + max(0, (box_height - total_h) // 2)

    for row in rows:
        x = start_x
        for role, label, bbox, pill_w in row:
            if role is not None:
                rgb = role.color.to_rgb()
                fill_color = rgb if rgb != (0, 0, 0) else (130, 32, 32)
            else:
                fill_color = (76, 60, 34)

            draw.rounded_rectangle(
                [x, y, x + pill_w, y + pill_h],
                radius=pill_h // 2,
                fill=(*fill_color, 232),
                outline=(212, 175, 55, 255),
                width=1,
            )

            cx = x + (pill_w / 2)
            cy = y + (pill_h / 2)
            text_x = round(cx - ((bbox[0] + bbox[2]) / 2))
            text_y = round(cy - ((bbox[1] + bbox[3]) / 2))
            draw.text((text_x, text_y), label, font=font, fill=(250, 246, 238, 255))
            x += pill_w + gap_x
        y += pill_h + gap_y


def draw_profession_levels(draw, wibu_lvl: int, creator_lvl: int, gaming_lvl: int, font_path: str):
    """3 Kapsul Profession & Level sejajar presisi di dalam kotak Profession & Level."""
    slots = [
        (824, f"WIBU LV. {wibu_lvl}", (56, 44, 24, 240), (216, 168, 90, 255), (248, 222, 164, 255)),
        (978, f"CREATOR LV. {creator_lvl}", (58, 26, 36, 240), (235, 111, 146, 255), (252, 218, 228, 255)),
        (1132, f"GAMER LV. {gaming_lvl}", (26, 32, 62, 240), (124, 138, 255, 255), (226, 232, 255, 255)),
    ]

    cy = 318
    half_w = 70
    half_h = 17

    for cx, label, fill_c, border_c, text_c in slots:
        draw.rounded_rectangle(
            [cx - half_w, cy - half_h, cx + half_w, cy + half_h],
            radius=half_h,
            fill=fill_c,
            outline=border_c,
            width=1,
        )
        chosen_font = load_font(font_path, 11)
        for sz in (12, 11, 10):
            f_try = load_font(font_path, sz)
            if draw.textlength(label, font=f_try) <= (half_w * 2 - 16):
                chosen_font = f_try
                break
        bbox = draw.textbbox((0, 0), label, font=chosen_font)
        text_x = round(cx - ((bbox[0] + bbox[2]) / 2))
        text_y = round(cy - ((bbox[1] + bbox[3]) / 2))
        draw.text((text_x, text_y), label, font=chosen_font, fill=text_c)


# 7. Render AMBANIMESQD Luxury Victorian Dark Academia ID Card (1280x720 HD — 5-Field Dossier + Circular Logo)
async def generate_id_card(member: discord.Member, data: tuple) -> io.BytesIO:
    member_number, asal, gender, umur_raw, hobi_raw, biodata_raw = data
    wibu_lvl, creator_lvl, gaming_lvl = get_member_activity_levels(member.id)

    W, H = 1280, 720
    base = Image.new("RGBA", (W, H), (22, 17, 14, 255))
    bg_draw = ImageDraw.Draw(base, "RGBA")

    # Background gradien mahoni klasik
    for y in range(H):
        ratio = y / H
        r = int(24 + ratio * 10)
        g = int(18 + ratio * 7)
        b = int(15 + ratio * 5)
        bg_draw.line([(0, y), (W, y)], fill=(r, g, b, 255))

    # Nuansa siluet lengkungan perpustakaan Victorian & pendar cahaya lilin hangat
    atmo = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    atmo_draw = ImageDraw.Draw(atmo, "RGBA")
    for arch_x in (485, 705, 925, 1145):
        atmo_draw.rounded_rectangle(
            [arch_x - 75, 134, arch_x + 75, 650],
            radius=75,
            outline=(212, 175, 55, 14),
            width=2,
        )
    for radius in range(185, 40, -10):
        alpha = int(18 * (1 - (radius - 40) / 145))
        atmo_draw.ellipse([230 - radius, 224 - radius, 230 + radius, 224 + radius], fill=(212, 175, 55, alpha))
    for radius in range(74, 20, -6):
        alpha = int(24 * (1 - (radius - 20) / 54))
        atmo_draw.ellipse([90 - radius, 72 - radius, 90 + radius, 72 + radius], fill=(232, 198, 108, alpha))
    base = Image.alpha_composite(base, atmo)

    gold = (212, 175, 55, 255)
    gold_bright = (232, 198, 108, 255)
    gold_dim = (138, 108, 52, 210)
    crimson = (168, 38, 46, 255)
    ivory = (247, 242, 233, 255)
    soft_gray = (188, 180, 168, 255)
    panel_fill = (29, 23, 19, 238)

    font_bold = "assets/Poppins-Bold.ttf"
    font_reg = "assets/Poppins-Regular.ttf"

    # Logo Bulat Berborder Emas di Header Kiri Atas & Footer
    logo_path = find_logo_path()
    logo_img = None
    if logo_path:
        try:
            logo_img = Image.open(logo_path).convert("RGBA")
            paste_circular_image(
                base,
                logo_img,
                cx=90,
                cy=72,
                diameter=62,
                outer_ring_color=gold_bright,
                inner_ring_color=gold_dim,
                ring_width=2,
                outer_gap=5,
                jewel_dots=4,
            )
        except Exception as e:
            print(f"[ID Card Logo Warning] {e}")

    draw = ImageDraw.Draw(base, "RGBA")

    # Bingkai ganda & 4 ornamen sudut Victorian
    draw.rounded_rectangle([18, 18, W - 18, H - 18], radius=20, outline=gold, width=2)
    draw.rounded_rectangle([28, 28, W - 28, H - 28], radius=14, outline=gold_dim, width=1)
    draw_victorian_corner(draw, 34, 34, 1, 1, gold, gold_dim)
    draw_victorian_corner(draw, W - 34, 34, -1, 1, gold, gold_dim)
    draw_victorian_corner(draw, 34, H - 34, 1, -1, gold, gold_dim)
    draw_victorian_corner(draw, W - 34, H - 34, -1, -1, gold, gold_dim)

    # Header Utama
    title_x = 142 if logo_img else 58
    draw.text((title_x, 45), "AMBANIMESQD MEMBER PASS", font=load_font(font_bold, 27), fill=gold_bright)
    draw.text(
        (title_x, 80),
        f"KARTU IDENTITAS RESMI  •  DISCORD ID: {member.id}",
        font=load_font(font_reg, 14),
        fill=soft_gray,
    )

    # Pill Badge Kanan Atas
    draw.rounded_rectangle([920, 50, 1224, 86], radius=18, fill=(40, 31, 24, 240), outline=gold_dim, width=1)
    draw.text((1072, 68), "OFFICIAL DOSSIER • ARSIP RESMI", font=load_font(font_bold, 11), fill=gold_bright, anchor="mm")
    draw_scroll_divider(draw, 56, 1224, 114, gold, gold_dim)

    # =========================================================================
    # PANEL KIRI: AVATAR BULAT, NAMA BERSIH & 3 IDENTITAS (x: 56..404)
    # =========================================================================
    draw.rounded_rectangle([56, 130, 404, 654], radius=16, fill=panel_fill, outline=gold_dim, width=1)

    avatar_bytes = await member.display_avatar.with_size(256).read()
    avatar_src = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
    paste_circular_image(
        base,
        avatar_src,
        cx=230,
        cy=224,
        diameter=144,
        outer_ring_color=gold_bright,
        inner_ring_color=gold_dim,
        ring_width=2,
        outer_gap=7,
        jewel_dots=8,
    )

    draw = ImageDraw.Draw(base, "RGBA")

    # Nama Member (Normalisasi NFKC + Pembersih Tag + Auto-Fit Anti-Terpotong)
    display_name = clean_display_name(member.display_name, member.name)
    draw_single_line_fit(draw, display_name, 230, 330, 308, font_bold, 24, 16, ivory, anchor="mm")
    draw_single_line_fit(draw, f"@{member.name}", 230, 358, 308, font_reg, 15, 12, soft_gray, anchor="mm")
    draw_scroll_divider(draw, 84, 376, 382, gold, gold_dim)

    joined_str = member.joined_at.strftime("%d %b %Y") if member.joined_at else datetime.now().strftime("%d %b %Y")
    gender_norm = detect_gender(gender)
    gender_display = (
        "Male • Pria" if gender_norm == "male"
        else "Female • Wanita" if gender_norm == "female"
        else sanitize_unicode_text(gender) or gender.strip()
    )

    left_fields = [
        ("ORIGIN / DOMISILI", sanitize_unicode_text(asal) or asal.strip() or "-", 398),
        ("MEMBER SINCE / BERGABUNG", joined_str, 468),
        ("GENDER / JENIS KELAMIN", gender_display or "-", 538),
    ]
    for idx_f, (lbl, val, fy) in enumerate(left_fields):
        draw.text((84, fy), lbl, font=load_font(font_bold, 11), fill=gold)
        draw_single_line_fit(draw, val, 84, fy + 19, 292, font_bold, 18, 13, ivory)
        if idx_f < 2:
            draw.line([(84, fy + 52), (376, fy + 52)], fill=(138, 108, 52, 120), width=1)

    # Badge Verifikasi di Dasar Panel Kiri
    draw.rounded_rectangle([84, 606, 376, 636], radius=15, fill=(38, 29, 23, 240), outline=(138, 108, 52, 160), width=1)
    draw.text((230, 621), "VERIFIED CREDENTIAL • KARTU RESMI", font=load_font(font_bold, 10), fill=gold_bright, anchor="mm")

    # =========================================================================
    # PANEL KANAN: 4 BARIS KOTAK TERSTRUKTUR (x: 422..1224)
    # =========================================================================

    # --- BARIS 1: CARD ROLES / ROLE KARTU (Full Width x: 422..1224, y: 130..268) ---
    draw.rounded_rectangle([422, 130, 1224, 268], radius=16, fill=panel_fill, outline=gold_dim, width=1)
    draw.text((444, 144), "CARD ROLES / ROLE KARTU", font=load_font(font_bold, 12), fill=gold)
    draw_card_suits_vector(draw, start_x=644, cy=151, gold=gold_bright, crimson=crimson)
    draw.text((1202, 145), "COMMUNITY HOUSE & RANK", font=load_font(font_reg, 11), fill=soft_gray, anchor="ra")
    draw_scroll_divider(draw, 444, 1202, 170, gold, gold_dim)

    role_kartu = [r for r in reversed(member.roles) if any(k in r.name.upper() for k in KARTU_KEYWORDS)]
    draw_role_pills(draw, role_kartu, start_x=444, start_y=180, max_x=1202, font_path=font_bold, box_height=76)

    # --- BARIS 2: PROFESSION & LEVEL (x: 422..1224, y: 282..354) ---
    draw.rounded_rectangle([422, 282, 1224, 354], radius=16, fill=panel_fill, outline=gold_dim, width=1)
    draw.text((444, 297), "PROFESSION & LEVEL", font=load_font(font_bold, 12), fill=gold)
    draw.text((444, 318), "DIVISI & TINGKAT AKTIVITAS", font=load_font(font_reg, 11), fill=soft_gray)
    draw_profession_levels(draw, wibu_lvl, creator_lvl, gaming_lvl, font_bold)

    # --- BARIS 3: MEMBER BIOGRAPHY / BIODATA (x: 422..1224, y: 368..516) ---
    draw.rounded_rectangle([422, 368, 1224, 516], radius=16, fill=panel_fill, outline=gold_dim, width=1)
    draw.text((444, 382), "MEMBER BIOGRAPHY / BIODATA", font=load_font(font_bold, 12), fill=gold)
    draw_scroll_divider(draw, 444, 1202, 406, gold, gold_dim)

    hobi_clean, bio_clean = extract_hobby_and_bio(hobi_raw, biodata_raw)
    bio_text = bio_clean if bio_clean else "Official member of AMBANIMESQD • Anggota resmi komunitas AMBANIMESQD."
    bio_color = ivory if bio_clean else soft_gray
    draw_fitted_multiline(
        draw,
        bio_text,
        x=444,
        y=416,
        max_width=758,
        max_height=88,
        font_path=font_reg,
        start_size=17,
        min_size=13,
        max_lines=3,
        fill=bio_color,
        line_spacing_ratio=1.26,
        v_center=True,
    )

    # --- BARIS 4: 3 KOTAK BAWAH SEJAJAR (AGE/UMUR, HOBBIES/HOBI, MEMBER NO.) (y: 530..654) ---
    age_display = format_age_display(umur_raw)
    bottom_boxes = [
        (422, 648, "AGE / UMUR", age_display),
        (664, 982, "HOBBIES / HOBI", hobi_clean),
        (998, 1224, "MEMBER NO. / NOMOR", f"Member #{member_number:03d}"),
    ]
    for bx1, bx2, b_title, b_val in bottom_boxes:
        draw.rounded_rectangle([bx1, 530, bx2, 654], radius=16, fill=panel_fill, outline=gold_dim, width=1)
        draw.text((bx1 + 18, 544), b_title, font=load_font(font_bold, 11), fill=gold)
        draw_scroll_divider(draw, bx1 + 18, bx2 - 18, 567, gold, gold_dim)
        draw_fitted_multiline(
            draw,
            b_val,
            x=bx1 + 18,
            y=576,
            max_width=(bx2 - bx1) - 36,
            max_height=66,
            font_path=font_bold,
            start_size=19,
            min_size=13,
            max_lines=2,
            fill=ivory,
            line_spacing_ratio=1.18,
            v_center=True,
        )

    # =========================================================================
    # FOOTER RESMI DENGAN SEGEL LOGO BULAT
    # =========================================================================
    draw.text(
        (56, 675),
        "AMBANIMESQD.DPDNS.ORG  •  OFFICIAL MEMBER REGISTRY",
        font=load_font(font_reg, 11),
        fill=(165, 142, 92, 255),
    )
    if logo_img:
        try:
            paste_circular_image(
                base,
                logo_img,
                cx=992,
                cy=680,
                diameter=20,
                outer_ring_color=gold_bright,
                ring_width=1,
            )
            draw = ImageDraw.Draw(base, "RGBA")
        except Exception:
            pass

    draw.text(
        (1224, 680),
        "AMBANIMESQD  •  EST. 08/02/25",
        font=load_font(font_bold, 13),
        fill=gold_bright,
        anchor="rm",
    )

    final_rgb = base.convert("RGB")
    output = io.BytesIO()
    final_rgb.save(output, format="JPEG", quality=92, optimize=True, progressive=True)
    output.seek(0)
    return output


# 8. Bilingual Introduction Modal (5 Clean Fields: Domisili, Umur, Gender, Hobi, Biodata)
class IntroModal(discord.ui.Modal, title="AMBANIMESQD • Member Dossier"):
    asal = discord.ui.TextInput(
        label="Origin / Domisili",
        placeholder="e.g. Bandung, Indonesia / Tokyo",
        max_length=28
    )
    umur = discord.ui.TextInput(
        label="Age / Umur",
        placeholder="e.g. 20",
        max_length=15
    )
    gender = discord.ui.TextInput(
        label="Gender / Jenis Kelamin",
        placeholder="Male / Female (Pria / Wanita)",
        max_length=20
    )
    hobi = discord.ui.TextInput(
        label="Hobbies / Hobi",
        placeholder="e.g. Editing, Gaming, Music",
        max_length=45
    )
    biodata = discord.ui.TextInput(
        label="Biography / Biodata",
        style=discord.TextStyle.paragraph,
        placeholder="Write a short intro about yourself / Tulis perkenalan singkat tentang dirimu...",
        max_length=220
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        member = interaction.user

        roles_to_add = []
        roles_to_remove = []
        role_info = []

        member_role = interaction.guild.get_role(MEMBER_ROLE_ID)
        if member_role:
            role_info.append(member_role.name)
            if member_role not in member.roles:
                roles_to_add.append(member_role)

        gender_type = detect_gender(self.gender.value)
        male_role = interaction.guild.get_role(MALE_ROLE_ID)
        female_role = interaction.guild.get_role(FEMALE_ROLE_ID)

        if gender_type == "male" and male_role:
            role_info.append(male_role.name)
            if male_role not in member.roles:
                roles_to_add.append(male_role)
            if female_role and female_role in member.roles:
                roles_to_remove.append(female_role)
        elif gender_type == "female" and female_role:
            role_info.append(female_role.name)
            if female_role not in member.roles:
                roles_to_add.append(female_role)
            if male_role and male_role in member.roles:
                roles_to_remove.append(male_role)

        try:
            if roles_to_add:
                await member.add_roles(*roles_to_add, reason="Completed member dossier")
            if roles_to_remove:
                await member.remove_roles(*roles_to_remove, reason="Updated gender role")
        except discord.Forbidden:
            print(
                f"WARNING: Missing role hierarchy permissions for {member.display_name}. "
                f"Ensure bot role sits above CLUB and Gender roles."
            )
        except Exception as e:
            print(f"Role assignment error: {e}")

        try:
            member = await interaction.guild.fetch_member(member.id)
        except Exception:
            pass

        asal_clean = self.asal.value.strip()
        umur_clean = self.umur.value.strip()
        gender_clean = self.gender.value.strip()
        hobi_clean = self.hobi.value.strip()
        bio_clean = self.biodata.value.strip()

        web_roles = get_member_web_roles(member)
        member_number = await save_member_data(
            member,
            asal_clean,
            gender_clean,
            umur_clean,
            hobi_clean,
            bio_clean,
            web_roles,
        )

        data = (member_number, asal_clean, gender_clean, umur_clean, hobi_clean, bio_clean)
        card_buffer = await generate_id_card(member, data)
        file = discord.File(fp=card_buffer, filename=f"member_pass_{member.id}.jpg")

        role_text = ", ".join(f"**{r}**" for r in role_info) if role_info else "member"

        ktp_channel = interaction.guild.get_channel(KTP_CHANNEL_ID)
        if ktp_channel:
            await ktp_channel.send(
                content=(
                    f"🪪 **AMBANIMESQD MEMBER PASS** — Welcome to the circle, {member.mention}.\n"
                    f"*(Kartu Identitas resmi telah diterbitkan)*"
                ),
                file=file
            )
            await interaction.followup.send(
                f"Your dossier is registered. Roles {role_text} are now active, your Member Pass has been posted in {ktp_channel.mention}, "
                f"and your profile is live in our web registry.\n"
                f"*(Data dirimu tercatat. Kartu identitas resmi telah terbit dan tayang di direktori web.)*",
                view=MemberDirectoryView(),
                ephemeral=True
            )
        else:
            await interaction.followup.send(
                "Your Member Pass has been issued and published to our web registry.\n"
                "*(Kartu identitas resmi telah diterbitkan dan tayang di portal web.)*",
                file=file,
                view=MemberDirectoryView(),
                ephemeral=True
            )


# 9. Persistent Bilingual Intro Button
class IntroButtonView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Complete Dossier • Isi Intro",
        emoji="🪪",
        style=discord.ButtonStyle.success,
        custom_id="ambanimesqd_intro_button"
    )
    async def open_intro_modal(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(IntroModal())


# 10. Bot Initialization (Supabase Pool + Leveling & Streak Cogs)
class AmbanimesqdBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True

        activity = discord.CustomActivity(name="•/ktp •/level •/streak •/web •/help")

        super().__init__(
            command_prefix="!",
            intents=intents,
            status=discord.Status.online,
            activity=activity
        )

    async def setup_hook(self):
        await init_db_pool()
        print("Supabase connection pool initialized!")
        self.add_view(IntroButtonView())
        await self.load_extension("cogs.leveling")
        await self.load_extension("cogs.streak")
        print("Cogs (leveling & streak) loaded successfully!")
        await self.tree.sync()

    async def close(self):
        await close_db_pool()
        await super().close()

    async def on_ready(self):
        print(f"Bot is online as {self.user}!")


bot = AmbanimesqdBot()


@bot.command()
@commands.has_permissions(administrator=True)
async def setup_intro(ctx: commands.Context):
    embed = discord.Embed(
        title="🪪 AMBANIMESQD • Member Registry & Dossier",
        description=(
            "Welcome to **AMBANIMESQD**. Complete your official member dossier below to claim your credentials:\n"
            "• Instant assignment of your **♧ CLUB** & **Gender** roles\n"
            "• Issuance of your personalized **AMBANIMESQD Member Pass** & listing in our web directory\n\n"
            "*Lengkapi profil singkatmu melalui tombol di bawah untuk mengaktifkan akses penuh serta menerbitkan Kartu Identitas resmimu.*"
        ),
        color=0xD4AF37
    )
    await ctx.send(embed=embed, view=IntroButtonView())


@bot.command(name="sync_web")
@commands.has_permissions(administrator=True)
async def sync_web_command(ctx: commands.Context):
    if not ctx.guild:
        return

    msg = await ctx.send("⏳ Synchronizing member profiles, avatars, and rank badges with the web registry...")
    user_ids = await get_all_member_ids()
    updated = 0

    for uid in user_ids:
        member = ctx.guild.get_member(uid)
        if not member:
            try:
                member = await ctx.guild.fetch_member(uid)
            except Exception:
                continue
        await sync_member_profile(member, get_member_web_roles(member))
        updated += 1

    await msg.edit(content=f"✅ Registry synchronized. **{updated}/{len(user_ids)}** member profiles are now up to date.")


@bot.tree.command(
    name="web",
    description="Explore the official AMBANIMESQD portal, anime database, episode ratings & editing guides"
)
async def web_command(interaction: discord.Interaction):
    embed = discord.Embed(
        title="🌐 AMBANIMESQD OFFICIAL DIGITAL ARCHIVE",
        description=(
            f"Discover the all-in-one digital hub for anime enthusiasts & video editors at **{WEB_URL}**:\n"
            f"*(Jelajahi portal digital serba lengkap untuk pecinta anime & kreator editing di **{WEB_URL}**)*\n\n"
            "📅 **Anime Release Schedule / Jadwal Tayang Anime**\n"
            "Stay updated with seasonal broadcast schedules, studio details, and scores for both classic & newly airing anime.\n"
            "*(Cek jadwal rilis anime musim ini, detail studio, dan skor lengkap untuk anime lawas maupun terbaru.)*\n\n"
            "🎙️ **Seiyuu & Character Directory / Info Seiyuu & Karakter**\n"
            "Browse complete Japanese voice actor (*Seiyuu*) casts and character rosters for every featured series.\n"
            "*(Lihat daftar lengkap pengisi suara Jepang/Seiyuu beserta karakter di setiap judul anime.)*\n\n"
            "📊 **Episode-by-Episode Rating Graph / Rating Per Episode Lengkap**\n"
            "Inspect visual rating heatmaps per episode (`AMBANIMESQD Graph`) to find peak scenes and copy 60FPS clip keywords.\n"
            "*(Pantau grafik rating setiap episode untuk menemukan adegan terbaik dan menyalin kata kunci bahan edit 60FPS.)*\n\n"
            "🎬 **Editing Guides & Creator Vault / Panduan Editing & Gudang Aset**\n"
            "Read step-by-step editing tutorials and download curated color-grading presets (CC), 60FPS clips, and SFX.\n"
            "*(Pelajari panduan editing lengkap serta akses preset color grading, klip 60FPS, dan SFX gratis.)*\n\n"
            "🪪 **Official Member Registry / Direktori KTP Member**\n"
            "View verified AMBANIMESQD Member Passes, active levels, and community ranks live on the web.\n"
            "*(Lihat kartu identitas member resmi, tingkatan level, dan lencana rank komunitas secara langsung.)*"
        ),
        color=0xD4AF37
    )
    embed.set_footer(text="AMBANIMESQD • Est. 08/02/25 • Curated Anime & Editing Ecosystem")
    await interaction.response.send_message(embed=embed, view=WebLinkView())


@bot.tree.command(
    name="help",
    description="Need help with the server & AMBANIMESQD BOT? / Perlu bantuan seputar server & bot?"
)
async def help_command(interaction: discord.Interaction):
    guild_id = interaction.guild.id if interaction.guild else None
    embed = discord.Embed(
        title="👑 AMBANIMESQD • Help Center & Community Concierge",
        description=(
            "Need assistance navigating the server or using **AMBANIMESQD BOT**? Everything you need to get started is right here.\n"
            "*(Perlu bantuan seputar server & **AMBANIMESQD BOT**? Semua panduan fitur, command, dan layanan bantuan tersedia di sini.)*\n\n"
            f"📘 **Server & Bot Guide / Panduan Lengkap Server & Bot**\n"
            f"Visit <#{GUIDE_CHANNEL_ID}> for complete tutorials on roles, leveling, member passes, and server rules.\n"
            f"*(Kunjungi <#{GUIDE_CHANNEL_ID}> untuk membaca panduan lengkap seputar role, sistem level, KTP member, dan aturan server.)*\n\n"
            "⚡ **Essential Bot Commands / Perintah Utama Bot**\n"
            "• `/ktp` — Present your or another member's official **AMBANIMESQD Member Pass**\n"
            "• `/level` & `/leaderboard` — Check your **Wibu**, **Creator**, and **Gamer** XP ranks\n"
            "• `/streak` — Build daily TikTok-style **Duo Streaks** with friends via chat or voice\n"
            "• `/web` — Explore the official portal (Anime Schedule, Seiyuu, Episode Ratings & Editing Guides)\n\n"
            f"🎫 **Have Questions or Need Support? / Ada Pertanyaan atau Kendala?**\n"
            f"• Open a private support ticket anytime in <#{TICKET_CHANNEL_ID}> for direct staff assistance.\n"
            f"• Visit the Founder & Owner's official portal at **{OWNER_WEB_URL}** for inquiries & showcases.\n"
            f"*(Silakan buka tiket bantuan di <#{TICKET_CHANNEL_ID}> atau kunjungi website owner di **{OWNER_WEB_URL}** jika ada pertanyaan.)*"
        ),
        color=0xD4AF37
    )
    embed.set_footer(text="AMBANIMESQD • Bilingual Community Support (EN / ID)")
    await interaction.response.send_message(embed=embed, view=HelpLinkView(guild_id))


@bot.tree.command(
    name="ktp",
    description="Present your or another member's official AMBANIMESQD Member Pass / Lihat Kartu Identitas"
)
@app_commands.describe(member="Select a member (leave blank for your own) / Pilih member")
async def ktp_command(interaction: discord.Interaction, member: discord.Member = None):
    target = member or interaction.user
    data = await get_member_data(target.id)
    if not data:
        await interaction.response.send_message(
            f"{target.mention} has not registered a member dossier yet. Please complete the introduction form in the registry channel first.\n"
            f"*(Belum terdaftar di arsip member. Silakan lengkapi formulir intro terlebih dahulu.)*",
            ephemeral=True
        )
        return

    await interaction.response.defer()
    await sync_member_profile(target, get_member_web_roles(target))
    card_buffer = await generate_id_card(target, data)
    file = discord.File(fp=card_buffer, filename=f"member_pass_{target.id}.jpg")
    await interaction.followup.send(
        content=f"🪪 **AMBANIMESQD MEMBER PASS — {clean_display_name(target.display_name, target.name)}**",
        file=file,
        view=MemberDirectoryView()
    )


if __name__ == "__main__":
    if not TOKEN or TOKEN == "TEMPEL_TOKEN_BARU_KAMU_DI_SINI":
        print("ERROR: DISCORD_TOKEN is missing in .env!")
    else:
        bot.run(TOKEN)