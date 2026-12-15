import asyncio
import gc
import io
import math
import os
import re
import sqlite3
import time
import traceback
import unicodedata
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands, tasks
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
STAY_VOICE_CHANNEL_ID = int(
    os.getenv("STAY_VOICE_CHANNEL_ID", "1582246472911552512").strip()
    or "1582246472911552512"
)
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

# Real-time web sync cooldown (seconds per user)
MEMBER_SYNC_COOLDOWN = 60
_member_sync_cooldowns: dict[int, float] = {}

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


class KtpActionView(discord.ui.View):
    def __init__(self, target_user_id: int):
        super().__init__(timeout=600)
        self.target_user_id = target_user_id
        self.add_item(discord.ui.Button(
            label="View in Registry • Lihat di Direktori",
            emoji="🌐",
            style=discord.ButtonStyle.link,
            url=MEMBER_WEB_URL
        ))

    @discord.ui.button(
        label="Edit Dossier • Ubah Data",
        emoji="✏️",
        style=discord.ButtonStyle.secondary,
    )
    async def edit_dossier_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.target_user_id:
            await interaction.response.send_message(
                "Only the card owner can edit their dossier.\n"
                "*(Hanya pemilik kartu identitas ini yang dapat mengubah data profilnya.)*",
                ephemeral=True,
            )
            return

        data = await get_member_data(interaction.user.id)
        if not data:
            await interaction.response.send_message(
                "Your dossier was not found in the registry. Please submit a new introduction first.\n"
                "*(Data profilmu tidak ditemukan di arsip. Silakan isi formulir intro terlebih dahulu.)*",
                ephemeral=True,
            )
            return

        _, asal, gender, umur_raw, hobi_raw, biodata_raw = data
        hobi_clean, bio_clean = extract_hobby_and_bio(hobi_raw or "", biodata_raw or "")
        await interaction.response.send_modal(
            EditIntroModal(
                asal_default=asal or "",
                umur_default=umur_raw or "",
                gender_default=gender or "",
                hobi_default="" if hobi_clean == "-" else hobi_clean,
                bio_default=bio_clean,
            )
        )


class JadwalLinkView(discord.ui.View):
    def __init__(self):
        super().__init__()
        self.add_item(discord.ui.Button(
            label="Open Anime Schedule • Buka Jadwal Anime",
            emoji="📅",
            style=discord.ButtonStyle.link,
            url=JADWAL_WEB_URL
        ))


class VaultLinkView(discord.ui.View):
    def __init__(self):
        super().__init__()
        self.add_item(discord.ui.Button(
            label="Open Creator Vault • Buka Gudang Aset",
            emoji="📁",
            style=discord.ButtonStyle.link,
            url=VAULT_WEB_URL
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


def find_asset_path(filenames: list[str]) -> str | None:
    for name in filenames:
        for base_dir in ("assets", "."):
            candidate = os.path.join(base_dir, name) if base_dir != "." else name
            if os.path.exists(candidate):
                return candidate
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

    cropped.close()
    resized_ss.close()
    mask_ss.close()
    mask.close()
    circle_img.close()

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


# 5. Classic Victorian Ornaments
def draw_victorian_corner(draw: ImageDraw.ImageDraw, x: int, y: int, dx: int, dy: int, gold: tuple, gold_dim: tuple):
    """Fallback ornamen sudut klasik jika file bg_victorian_library.jpg belum dipasang."""
    outer_len = 44
    inner_len = 26
    draw.line([(x, y), (x + dx * outer_len, y)], fill=gold, width=2)
    draw.line([(x, y), (x, y + dy * outer_len)], fill=gold, width=2)
    draw.line([(x + dx * 6, y + dy * 6), (x + dx * inner_len, y + dy * 6)], fill=gold_dim, width=1)
    draw.line([(x + dx * 6, y + dy * 6), (x + dx * 6, y + dy * inner_len)], fill=gold_dim, width=1)
    cx, cy = x + dx * 12, y + dy * 12
    draw.polygon([(cx, cy - 5), (cx + 5, cy), (cx, cy + 5), (cx - 5, cy)], fill=gold)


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
        draw.text((start_x, start_y + 24), "No card roles assigned yet • Belum ada role kartu", font=f_empty, fill=(175, 166, 154, 255))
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
                fill=(*fill_color, 236),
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
    """3 Kapsul Profession & Level sejajar rapi di sisi kanan kotak tanpa menabrak judul."""
    slots = [
        (772, f"WIBU LV. {wibu_lvl}", (56, 44, 24, 242), (216, 168, 90, 255), (248, 222, 164, 255)),
        (944, f"CREATOR LV. {creator_lvl}", (58, 26, 36, 242), (235, 111, 146, 255), (252, 218, 228, 255)),
        (1116, f"GAMER LV. {gaming_lvl}", (26, 32, 62, 242), (124, 138, 255, 255), (226, 232, 255, 255)),
    ]

    cy = 312
    half_w = 78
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


# 7. Render AMBANIMESQD Classic Victorian Gothic Library ID Card (1280x720 HD)
async def generate_id_card(member: discord.Member, data: tuple) -> io.BytesIO:
    member_number, asal, gender, umur_raw, hobi_raw, biodata_raw = data
    wibu_lvl, creator_lvl, gaming_lvl = get_member_activity_levels(member.id)

    W, H = 1280, 720
    gold = (212, 175, 55, 255)
    gold_bright = (234, 200, 112, 255)
    gold_dim = (162, 128, 62, 220)
    crimson = (168, 38, 46, 255)
    ivory = (248, 243, 234, 255)
    soft_gray = (198, 190, 178, 255)
    # Panel semi-transparan espresso gelap agar latar perpustakaan Victorian tetap terasa di belakang
    panel_fill = (22, 16, 13, 214)

    font_bold = "assets/Poppins-Bold.ttf"
    font_reg = "assets/Poppins-Regular.ttf"

    # Muat latar belakang perpustakaan klasik Victorian (bg_victorian_library.jpg)
    bg_path = find_asset_path([
        "bg_victorian_library.jpg",
        "bg_victorian_library.jpeg",
        "bg_victorian_library.png",
        "victorian_bg.jpg",
    ])
    has_custom_bg = False
    if bg_path:
        try:
            with Image.open(bg_path) as raw_bg:
                base = raw_bg.convert("RGBA").resize((W, H), Image.Resampling.LANCZOS)
                has_custom_bg = True
        except Exception as e:
            print(f"[ID Card BG Warning] {e}")

    if not has_custom_bg:
        base = Image.new("RGBA", (W, H), (22, 17, 14, 255))
        bg_draw = ImageDraw.Draw(base, "RGBA")
        for y in range(H):
            ratio = y / H
            bg_draw.line(
                [(0, y), (W, y)],
                fill=(int(24 + ratio * 10), int(18 + ratio * 7), int(15 + ratio * 5), 255),
            )
        bg_draw.rounded_rectangle([18, 18, W - 18, H - 18], radius=20, outline=gold, width=2)
        bg_draw.rounded_rectangle([28, 28, W - 28, H - 28], radius=14, outline=gold_dim, width=1)
        draw_victorian_corner(bg_draw, 34, 34, 1, 1, gold, gold_dim)
        draw_victorian_corner(bg_draw, W - 34, 34, -1, 1, gold, gold_dim)
        draw_victorian_corner(bg_draw, 34, H - 34, 1, -1, gold, gold_dim)
        draw_victorian_corner(bg_draw, W - 34, H - 34, -1, -1, gold, gold_dim)

    # Layer Overlay Semi-Transparan untuk Semua Panel & Header
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ov_draw = ImageDraw.Draw(overlay, "RGBA")

    # Header Pill Kanan Atas (aman dari ukiran sudut kanan atas)
    ov_draw.rounded_rectangle([886, 52, 1184, 88], radius=18, fill=(26, 19, 15, 224), outline=gold_dim, width=1)

    # Panel Kiri (Avatar & Identitas Dasar)
    ov_draw.rounded_rectangle([68, 124, 408, 646], radius=16, fill=panel_fill, outline=gold_dim, width=1)

    # Panel Kanan Baris 1: Card Roles
    ov_draw.rounded_rectangle([426, 124, 1212, 262], radius=16, fill=panel_fill, outline=gold_dim, width=1)

    # Panel Kanan Baris 2: Profession & Level
    ov_draw.rounded_rectangle([426, 276, 1212, 348], radius=16, fill=panel_fill, outline=gold_dim, width=1)

    # Panel Kanan Baris 3: Member Biography
    ov_draw.rounded_rectangle([426, 362, 1212, 510], radius=16, fill=panel_fill, outline=gold_dim, width=1)

    # Panel Kanan Baris 4: 3 Kotak Bawah (Age / Umur, Hobbies / Hobi, Member No.)
    ov_draw.rounded_rectangle([426, 524, 636, 646], radius=16, fill=panel_fill, outline=gold_dim, width=1)
    ov_draw.rounded_rectangle([650, 524, 988, 646], radius=16, fill=panel_fill, outline=gold_dim, width=1)
    ov_draw.rounded_rectangle([1002, 524, 1212, 646], radius=16, fill=panel_fill, outline=gold_dim, width=1)

    # Bar Footer Transparan di Tengah Bawah (aman dari ukiran sudut kiri & kanan bawah)
    ov_draw.rounded_rectangle([104, 654, 1176, 682], radius=14, fill=(20, 15, 12, 210), outline=(138, 108, 52, 150), width=1)

    base = Image.alpha_composite(base, overlay)
    overlay.close()

    # Logo Bulat Berborder Emas di Header Kiri Atas (aman dari ukiran sudut kiri atas)
    logo_path = find_asset_path(["logo.jpg", "logo.jpeg", "logo.png"])
    logo_img = None
    if logo_path:
        try:
            logo_img = Image.open(logo_path).convert("RGBA")
            paste_circular_image(
                base,
                logo_img,
                cx=116,
                cy=72,
                diameter=58,
                outer_ring_color=gold_bright,
                inner_ring_color=gold_dim,
                ring_width=2,
                outer_gap=5,
                jewel_dots=4,
            )
        except Exception as e:
            print(f"[ID Card Logo Warning] {e}")

    draw = ImageDraw.Draw(base, "RGBA")

    # Header Utama
    title_x = 164 if logo_img else 88
    draw.text((title_x, 45), "AMBANIMESQD MEMBER PASS", font=load_font(font_bold, 26), fill=gold_bright)
    draw.text(
        (title_x, 79),
        f"KARTU IDENTITAS RESMI  •  DISCORD ID: {member.id}",
        font=load_font(font_reg, 14),
        fill=soft_gray,
    )
    draw.text((1035, 70), "OFFICIAL DOSSIER • ARSIP RESMI", font=load_font(font_bold, 11), fill=gold_bright, anchor="mm")
    draw_scroll_divider(draw, 88, 1184, 112, gold, gold_dim)

    # =========================================================================
    # PANEL KIRI: AVATAR BULAT, NAMA BERSIH & 3 IDENTITAS (x: 68..408)
    # =========================================================================
    avatar_bytes = await member.display_avatar.with_size(256).read()
    with Image.open(io.BytesIO(avatar_bytes)) as avatar_raw:
        paste_circular_image(
            base,
            avatar_raw,
            cx=238,
            cy=216,
            diameter=138,
            outer_ring_color=gold_bright,
            inner_ring_color=gold_dim,
            ring_width=2,
            outer_gap=7,
            jewel_dots=8,
        )

    draw = ImageDraw.Draw(base, "RGBA")

    # Nama Member (Normalisasi NFKC + Pembersih Tag + Auto-Fit Anti-Terpotong)
    display_name = clean_display_name(member.display_name, member.name)
    draw_single_line_fit(draw, display_name, 238, 320, 296, font_bold, 23, 15, ivory, anchor="mm")
    draw_single_line_fit(draw, f"@{member.name}", 238, 348, 296, font_reg, 14, 12, soft_gray, anchor="mm")
    draw_scroll_divider(draw, 94, 382, 372, gold, gold_dim)

    joined_str = member.joined_at.strftime("%d %b %Y") if member.joined_at else datetime.now().strftime("%d %b %Y")
    gender_norm = detect_gender(gender)
    gender_display = (
        "Male • Pria" if gender_norm == "male"
        else "Female • Wanita" if gender_norm == "female"
        else sanitize_unicode_text(gender) or gender.strip()
    )

    left_fields = [
        ("ORIGIN / DOMISILI", sanitize_unicode_text(asal) or asal.strip() or "-", 388),
        ("MEMBER SINCE / BERGABUNG", joined_str, 456),
        ("GENDER / JENIS KELAMIN", gender_display or "-", 524),
    ]
    for idx_f, (lbl, val, fy) in enumerate(left_fields):
        draw.text((92, fy), lbl, font=load_font(font_bold, 11), fill=gold)
        draw_single_line_fit(draw, val, 92, fy + 19, 292, font_bold, 18, 13, ivory)
        if idx_f < 2:
            draw.line([(92, fy + 52), (384, fy + 52)], fill=(162, 128, 62, 130), width=1)

    # Badge Verifikasi di Dasar Panel Kiri
    draw.rounded_rectangle([92, 594, 384, 624], radius=15, fill=(36, 27, 21, 235), outline=(162, 128, 62, 175), width=1)
    draw.text((238, 609), "VERIFIED CREDENTIAL • KARTU RESMI", font=load_font(font_bold, 10), fill=gold_bright, anchor="mm")

    # =========================================================================
    # PANEL KANAN: 4 BARIS KOTAK TERSTRUKTUR (x: 426..1212)
    # =========================================================================

    # --- BARIS 1: CARD ROLES / ROLE KARTU (x: 426..1212, y: 124..262) ---
    draw.text((446, 138), "CARD ROLES / ROLE KARTU", font=load_font(font_bold, 12), fill=gold)
    draw_card_suits_vector(draw, start_x=646, cy=145, gold=gold_bright, crimson=crimson)
    draw.text((1192, 139), "COMMUNITY HOUSE & RANK", font=load_font(font_reg, 11), fill=soft_gray, anchor="ra")
    draw_scroll_divider(draw, 446, 1192, 164, gold, gold_dim)

    role_kartu = [r for r in reversed(member.roles) if any(k in r.name.upper() for k in KARTU_KEYWORDS)]
    draw_role_pills(draw, role_kartu, start_x=446, start_y=174, max_x=1192, font_path=font_bold, box_height=76)

    # --- BARIS 2: PROFESSION & LEVEL (x: 426..1212, y: 276..348) ---
    draw.text((446, 290), "PROFESSION & LEVEL", font=load_font(font_bold, 12), fill=gold)
    draw.text((446, 311), "DIVISI & TINGKAT AKTIVITAS", font=load_font(font_reg, 11), fill=soft_gray)
    draw_profession_levels(draw, wibu_lvl, creator_lvl, gaming_lvl, font_bold)

    # --- BARIS 3: MEMBER BIOGRAPHY / BIODATA (x: 426..1212, y: 362..510) ---
    draw.text((446, 376), "MEMBER BIOGRAPHY / BIODATA", font=load_font(font_bold, 12), fill=gold)
    draw_scroll_divider(draw, 446, 1192, 400, gold, gold_dim)

    hobi_clean, bio_clean = extract_hobby_and_bio(hobi_raw, biodata_raw)
    bio_text = bio_clean if bio_clean else "Official member of AMBANIMESQD • Anggota resmi komunitas AMBANIMESQD."
    bio_color = ivory if bio_clean else soft_gray
    draw_fitted_multiline(
        draw,
        bio_text,
        x=446,
        y=410,
        max_width=746,
        max_height=88,
        font_path=font_reg,
        start_size=17,
        min_size=13,
        max_lines=3,
        fill=bio_color,
        line_spacing_ratio=1.26,
        v_center=True,
    )

    # --- BARIS 4: 3 KOTAK BAWAH SEJAJAR (AGE/UMUR, HOBBIES/HOBI, MEMBER NO.) (y: 524..646) ---
    age_display = format_age_display(umur_raw)
    bottom_boxes = [
        (426, 636, "AGE / UMUR", age_display),
        (650, 988, "HOBBIES / HOBI", hobi_clean),
        (1002, 1212, "MEMBER NO. / NOMOR", f"Member #{member_number:03d}"),
    ]
    for bx1, bx2, b_title, b_val in bottom_boxes:
        draw.text((bx1 + 18, 538), b_title, font=load_font(font_bold, 11), fill=gold)
        draw_scroll_divider(draw, bx1 + 18, bx2 - 18, 561, gold, gold_dim)
        draw_fitted_multiline(
            draw,
            b_val,
            x=bx1 + 18,
            y=570,
            max_width=(bx2 - bx1) - 36,
            max_height=64,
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
        (120, 668),
        "AMBANIMESQD.DPDNS.ORG  •  OFFICIAL MEMBER REGISTRY",
        font=load_font(font_reg, 11),
        fill=(192, 166, 108, 255),
        anchor="lm",
    )
    if logo_img:
        try:
            paste_circular_image(
                base,
                logo_img,
                cx=932,
                cy=668,
                diameter=18,
                outer_ring_color=gold_bright,
                ring_width=1,
            )
            draw = ImageDraw.Draw(base, "RGBA")
        except Exception:
            pass
        finally:
            logo_img.close()

    draw.text(
        (1160, 668),
        "AMBANIMESQD  •  EST. 08/02/25",
        font=load_font(font_bold, 12),
        fill=gold_bright,
        anchor="rm",
    )

    final_rgb = base.convert("RGB")
    base.close()
    output = io.BytesIO()
    final_rgb.save(output, format="JPEG", quality=92, optimize=True, progressive=True)
    final_rgb.close()
    output.seek(0)
    gc.collect()
    return output


async def _apply_dossier_roles_and_save(
    interaction: discord.Interaction,
    asal_raw: str,
    umur_raw: str,
    gender_raw: str,
    hobi_raw: str,
    bio_raw: str,
    assign_member_role: bool = True,
) -> tuple[discord.Member, tuple, list[str]]:
    """Apply member/gender roles, save dossier to Supabase, and return (member, card_data, role_info)."""
    member = interaction.user
    roles_to_add = []
    roles_to_remove = []
    role_info = []

    if interaction.guild:
        if assign_member_role:
            member_role = interaction.guild.get_role(MEMBER_ROLE_ID)
            if member_role:
                role_info.append(member_role.name)
                if member_role not in member.roles:
                    roles_to_add.append(member_role)

        gender_type = detect_gender(gender_raw)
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
                await member.add_roles(*roles_to_add, reason="Updated member dossier")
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

    asal_clean = asal_raw.strip()
    umur_clean = umur_raw.strip()
    gender_clean = gender_raw.strip()
    hobi_clean = hobi_raw.strip()
    bio_clean = bio_raw.strip()

    web_roles = get_member_web_roles(member) if isinstance(member, discord.Member) else []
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
    return member, data, role_info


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
        member, data, role_info = await _apply_dossier_roles_and_save(
            interaction,
            self.asal.value,
            self.umur.value,
            self.gender.value,
            self.hobi.value,
            self.biodata.value,
            assign_member_role=True,
        )

        card_buffer = await generate_id_card(member, data)
        try:
            file = discord.File(fp=card_buffer, filename=f"member_pass_{member.id}.jpg")
            role_text = ", ".join(f"**{r}**" for r in role_info) if role_info else "member"

            ktp_channel = interaction.guild.get_channel(KTP_CHANNEL_ID) if interaction.guild else None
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
        finally:
            card_buffer.close()
            gc.collect()


class EditIntroModal(discord.ui.Modal, title="AMBANIMESQD • Edit Dossier"):
    def __init__(
        self,
        asal_default: str = "",
        umur_default: str = "",
        gender_default: str = "",
        hobi_default: str = "",
        bio_default: str = "",
    ):
        super().__init__()
        self.asal = discord.ui.TextInput(
            label="Origin / Domisili",
            placeholder="e.g. Bandung, Indonesia / Tokyo",
            default=asal_default[:28],
            max_length=28,
        )
        self.umur = discord.ui.TextInput(
            label="Age / Umur",
            placeholder="e.g. 20",
            default=umur_default[:15],
            max_length=15,
        )
        self.gender = discord.ui.TextInput(
            label="Gender / Jenis Kelamin",
            placeholder="Male / Female (Pria / Wanita)",
            default=gender_default[:20],
            max_length=20,
        )
        self.hobi = discord.ui.TextInput(
            label="Hobbies / Hobi",
            placeholder="e.g. Editing, Gaming, Music",
            default=hobi_default[:45],
            max_length=45,
        )
        self.biodata = discord.ui.TextInput(
            label="Biography / Biodata",
            style=discord.TextStyle.paragraph,
            placeholder="Write a short intro about yourself / Tulis perkenalan singkat tentang dirimu...",
            default=bio_default[:220],
            max_length=220,
        )
        self.add_item(self.asal)
        self.add_item(self.umur)
        self.add_item(self.gender)
        self.add_item(self.hobi)
        self.add_item(self.biodata)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        member, data, _ = await _apply_dossier_roles_and_save(
            interaction,
            self.asal.value,
            self.umur.value,
            self.gender.value,
            self.hobi.value,
            self.biodata.value,
            assign_member_role=False,
        )

        card_buffer = await generate_id_card(member, data)
        try:
            file = discord.File(fp=card_buffer, filename=f"member_pass_{member.id}.jpg")
            await interaction.followup.send(
                content=(
                    "✅ Your dossier has been updated and synchronized with the web registry.\n"
                    "*(Data profilmu berhasil diperbarui dan disinkronkan ke direktori web.)*"
                ),
                file=file,
                view=MemberDirectoryView(),
                ephemeral=True,
            )
        finally:
            card_buffer.close()
            gc.collect()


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


# 10. Bot Initialization (Supabase Pool + Leveling & Streak Cogs + 24/7 Voice Presence)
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
        self._voice_lock = asyncio.Lock()

    async def ensure_stay_voice(self):
        """Menjaga bot tetap stand-by 24/7 di voice channel target dalam mode hemat CPU (self_deaf)."""
        if not STAY_VOICE_CHANNEL_ID:
            return
        async with self._voice_lock:
            try:
                channel = self.get_channel(STAY_VOICE_CHANNEL_ID)
                if channel is None:
                    channel = await self.fetch_channel(STAY_VOICE_CHANNEL_ID)
                if not isinstance(channel, discord.VoiceChannel):
                    print(f"[Voice 24/7] Channel {STAY_VOICE_CHANNEL_ID} bukan Voice Channel.")
                    return

                vc = channel.guild.voice_client
                if vc and vc.is_connected():
                    if vc.channel and vc.channel.id != channel.id:
                        await vc.move_to(channel)
                    return

                if vc is not None:
                    try:
                        await vc.disconnect(force=True)
                    except Exception:
                        pass

                await channel.connect(
                    timeout=30.0,
                    reconnect=True,
                    self_deaf=True,
                    self_mute=True,
                )
                print(f"[Voice 24/7] Bot stand-by di #{channel.name} ({channel.id})")
            except discord.ClientException as e:
                print(f"[Voice 24/7 Warning] {e} (Pastikan PyNaCl terpasang di requirements.txt)")
            except Exception as e:
                print(f"[Voice 24/7 Error] {e}")

    @tasks.loop(minutes=5)
    async def voice_keepalive_loop(self):
        await self.ensure_stay_voice()

    @voice_keepalive_loop.before_loop
    async def before_voice_keepalive(self):
        await self.wait_until_ready()

    async def setup_hook(self):
        await init_db_pool()
        print("Supabase connection pool initialized!")
        self.add_view(IntroButtonView())
        await self.load_extension("cogs.leveling")
        await self.load_extension("cogs.streak")
        print("Cogs (leveling & streak) loaded successfully!")
        await self.tree.sync()
        if not self.voice_keepalive_loop.is_running():
            self.voice_keepalive_loop.start()

    async def close(self):
        if self.voice_keepalive_loop.is_running():
            self.voice_keepalive_loop.cancel()
        for vc in list(self.voice_clients):
            try:
                await vc.disconnect(force=True)
            except Exception:
                pass
        await close_db_pool()
        await super().close()

    async def on_ready(self):
        print(f"Bot is online as {self.user}!")
        await self.ensure_stay_voice()

    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        if self.user and member.id == self.user.id:
            if after.channel is None or after.channel.id != STAY_VOICE_CHANNEL_ID:
                await asyncio.sleep(3)
                await self.ensure_stay_voice()


bot = AmbanimesqdBot()


async def _send_ephemeral_error(interaction: discord.Interaction, message: str):
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except Exception:
        pass


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CommandOnCooldown):
        retry_after = max(1, int(round(error.retry_after)))
        await _send_ephemeral_error(
            interaction,
            f"⏳ Please wait **{retry_after}s** before using this command again.\n"
            f"*(Mohon tunggu **{retry_after} detik** sebelum menggunakan perintah ini lagi.)*",
        )
        return

    if isinstance(error, app_commands.MissingPermissions):
        await _send_ephemeral_error(
            interaction,
            "🚫 You don't have permission to use this command.\n"
            "*(Kamu tidak memiliki izin untuk menggunakan perintah ini.)*",
        )
        return

    original = error.original if isinstance(error, app_commands.CommandInvokeError) else error
    print(f"[Slash Command Error] {type(original).__name__}: {original}")
    traceback.print_exception(type(original), original, original.__traceback__)
    await _send_ephemeral_error(
        interaction,
        "⚠️ Something went wrong while processing your command. Please try again in a moment.\n"
        "*(Terjadi kendala saat memproses perintah. Silakan coba lagi beberapa saat lagi.)*",
    )


@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    if after.bot:
        return
    if (
        before.roles == after.roles
        and before.display_name == after.display_name
        and before.display_avatar == after.display_avatar
    ):
        return

    now = time.monotonic()
    last_sync = _member_sync_cooldowns.get(after.id, 0.0)
    if now - last_sync < MEMBER_SYNC_COOLDOWN:
        return
    _member_sync_cooldowns[after.id] = now

    try:
        existing = await get_member_data(after.id)
        if existing is not None:
            await sync_member_profile(after, get_member_web_roles(after))
    except Exception as e:
        print(f"[Member Update Sync Error] {e}")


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
    name="jadwal",
    description="Check anime schedules, Seiyuu casts & episode ratings / Jadwal anime & rating"
)
async def jadwal_command(interaction: discord.Interaction):
    embed = discord.Embed(
        title="📅 AMBANIMESQD • ANIME SCHEDULE & EPISODE RATINGS",
        description=(
            f"Explore seasonal and classic anime data directly at **{JADWAL_WEB_URL}**:\n"
            f"*(Pantau jadwal tayang anime, daftar Seiyuu, serta grafik rating episode di **{JADWAL_WEB_URL}**)*\n\n"
            "🗓️ **Anime Release Schedule / Jadwal Tayang Anime**\n"
            "Track weekly broadcast times, studio credits, genres, and overall series scores.\n"
            "*(Cek jadwal rilis mingguan, detail studio, genre, dan skor lengkap setiap judul.)*\n\n"
            "🎙️ **Japanese Voice Actors / Daftar Seiyuu & Karakter**\n"
            "Browse official Japanese *Seiyuu* casts paired with their featured characters.\n"
            "*(Lihat jajaran pengisi suara Jepang/Seiyuu beserta karakter yang diperankan.)*\n\n"
            "📊 **AMBANIMESQD Graph / Heatmap Rating Per Episode**\n"
            "Inspect episode-by-episode rating heatmaps to spot peak episodes and copy 60FPS clip keywords.\n"
            "*(Pantau heatmap rating per episode untuk menemukan episode terbaik dan kata kunci klip 60FPS.)*"
        ),
        color=0xD4AF37,
    )
    embed.set_footer(text="AMBANIMESQD • Curated Anime Schedule & Rating Archive")
    await interaction.response.send_message(embed=embed, view=JadwalLinkView())


@bot.tree.command(
    name="vault",
    description="Access free editing CC presets, 60FPS clips & SFX / Gudang aset editing gratis"
)
async def vault_command(interaction: discord.Interaction):
    embed = discord.Embed(
        title="📁 AMBANIMESQD • CREATOR VAULT & EDITING RESOURCES",
        description=(
            f"Level up your edits with free curated resources at **{VAULT_WEB_URL}**:\n"
            f"*(Tingkatkan kualitas editanmu dengan koleksi aset gratis di **{VAULT_WEB_URL}**)*\n\n"
            "🎨 **Color-Grading CC Presets / Preset Color Grading**\n"
            "Download ready-to-use Dark Academia, cinematic, and anime-tailored CC presets.\n"
            "*(Unduh preset color grading siap pakai untuk nuansa sinematik maupun edit anime.)*\n\n"
            "🎞️ **60FPS Twixtor Clips / Klip Mentahan 60FPS**\n"
            "Grab smooth 60FPS Twixtor anime clips ready for velocity, AMV, and JJ timelines.\n"
            "*(Dapatkan klip anime 60FPS halus yang siap masuk timeline velocity, AMV, dan JJ.)*\n\n"
            "🔊 **SFX & Typography Assets / Efek Suara & Tipografi**\n"
            "Access crisp risers, impacts, whooshes, and clean typography packs for your edits.\n"
            "*(Akses paket efek suara dan aset tipografi rapi untuk menyempurnakan karya editingmu.)*"
        ),
        color=0xD4AF37,
    )
    embed.set_footer(text="AMBANIMESQD • Free Creator Vault for Editors")
    await interaction.response.send_message(embed=embed, view=VaultLinkView())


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
    try:
        file = discord.File(fp=card_buffer, filename=f"member_pass_{target.id}.jpg")
        await interaction.followup.send(
            content=f"🪪 **AMBANIMESQD MEMBER PASS — {clean_display_name(target.display_name, target.name)}**",
            file=file,
            view=KtpActionView(target.id)
        )
    finally:
        card_buffer.close()
        gc.collect()


if __name__ == "__main__":
    if not TOKEN or TOKEN == "TEMPEL_TOKEN_BARU_KAMU_DI_SINI":
        print("ERROR: DISCORD_TOKEN is missing in .env!")
    else:
        bot.run(TOKEN)