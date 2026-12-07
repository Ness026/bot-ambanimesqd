import io
import os
import random
import re
import sqlite3
import time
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

# 1. Muat konfigurasi dari file .env
load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
INTRO_CHANNEL_ID = int(os.getenv("INTRO_CHANNEL_ID", "0").strip() or "0")
KTP_CHANNEL_ID = int(os.getenv("KTP_CHANNEL_ID", "0").strip() or "0")
MEMBER_ROLE_ID = int(os.getenv("MEMBER_ROLE_ID", "0").strip() or "0")
MALE_ROLE_ID = int(os.getenv("MALE_ROLE_ID", "0").strip() or "0")
FEMALE_ROLE_ID = int(os.getenv("FEMALE_ROLE_ID", "0").strip() or "0")
LEVEL_DB_PATH = "database.db"

# Tautan resmi portal website AMBANIMESQD
WEB_URL = "https://ambanimesqd.dpdns.org/"
MEMBER_WEB_URL = "https://ambanimesqd.dpdns.org/member.html"
VAULT_WEB_URL = "https://ambanimesqd.dpdns.org/vault.html"

# Channel yang dilewati oleh auto-reply sapaan santai agar tetap bersih
CASUAL_IGNORED_CHANNELS = {
    ch_id for ch_id in (INTRO_CHANNEL_ID, KTP_CHANNEL_ID) if ch_id
}

# Kata kunci pencocokan role server AMBANIMESQD
KARTU_KEYWORDS = ["KING", "QUEEN", "JACK", "SPADE", "DIAMOND", "HEART", "CLUB"]
ANIME_KEYWORDS = [
    "ANIME ENJOYER", "ACTION", "ADVENTURE", "COMEDY", "DRAMA",
    "FANTASY", "ROMANCE", "SCI-FI", "SLICE OF LIFE",
    "SUPRANATURAL", "SUPERNATURAL", "MISTERY", "MYSTERY"
]

# Pencatat indeks terakhir agar balasan otomatis tidak berulang berturut-turut
last_reply_index = {
    "card": -1,
    "intro": -1,
    "web": -1,
    "salam": -1,
    "sapa": -1,
    "pagi": -1,
    "siang": -1,
    "sore": -1,
    "malam": -1,
    "libur": -1
}

# Jeda ringan auto-reply per (user_id, kategori) agar tidak spam
CHAT_REPLY_COOLDOWN = 60  # detik
chat_reply_cooldowns: dict[tuple[int, str], float] = {}


def pick_reply(category: str, options: list[str]) -> str:
    available = [i for i in range(len(options)) if i != last_reply_index.get(category, -1)]
    idx = random.choice(available) if available else 0
    last_reply_index[category] = idx
    return options[idx]


# Tombol Tautan Website Resmi AMBANIMESQD
class WebLinkView(discord.ui.View):
    def __init__(self):
        super().__init__()
        self.add_item(discord.ui.Button(
            label="Buka Website",
            emoji="🌐",
            style=discord.ButtonStyle.link,
            url=WEB_URL
        ))
        self.add_item(discord.ui.Button(
            label="Direktori Member",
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
            label="Lihat Kartu di Direktori Web",
            emoji="🌐",
            style=discord.ButtonStyle.link,
            url=MEMBER_WEB_URL
        ))


# 2. Deteksi otomatis berbagai variasi penulisan gender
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


# 3. Pisahkan baris Anime & Hobi dari Biodata Intro secara otomatis
def parse_intro_fields(biodata: str):
    anime_hobby_lines = []
    bio_lines = []

    anime_hobby_pattern = re.compile(
        r"^[\-\•\*\s]*(?:anime|fav(?:orit|orite)?\s*anime|hobi|hobby|hobbies|manga)\s*[:\-]?\s*",
        re.IGNORECASE
    )
    bio_prefix_pattern = re.compile(
        r"^[\-\•\*\s]*(?:bio|biodata(?:\s*intro)?)\s*[:\-]\s*",
        re.IGNORECASE
    )

    for raw_line in biodata.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if anime_hobby_pattern.match(line):
            cleaned_ah = anime_hobby_pattern.sub("", line).strip()
            if cleaned_ah:
                anime_hobby_lines.append(cleaned_ah)
        else:
            cleaned_bio = bio_prefix_pattern.sub("", line).strip()
            if cleaned_bio:
                bio_lines.append(cleaned_bio)

    return anime_hobby_lines, bio_lines


# 4. Bersihkan emoji dari nama role & hapus tag [Level] sebelum cetak KTP
def clean_role_name(name: str) -> str:
    cleaned = re.sub(r"[^\x20-\x7E]+", "", name)
    cleaned = cleaned.replace("•", "").strip(" -•|")
    return cleaned if cleaned else name.strip()


def clean_display_name(name: str, fallback: str) -> str:
    without_tag = re.sub(
        r"\s*\[(?:Wibu|Creator|Gaming|🌸|🎬|🎮)\s+Lv\.\d+\]$",
        "",
        name,
        flags=re.IGNORECASE,
    )
    normalized = unicodedata.normalize("NFKD", without_tag)
    cleaned = "".join(ch for ch in normalized if 32 <= ord(ch) <= 126).strip()
    return cleaned[:18] if cleaned else fallback[:18]


def get_member_web_roles(member: discord.Member) -> list[str]:
    """Ambil role kartu + role level aktif untuk disimpan ke Supabase (Direktori Member Web)."""
    card_roles = [
        clean_role_name(r.name)
        for r in reversed(member.roles)
        if any(k in r.name.upper() for k in KARTU_KEYWORDS)
    ]
    level_roles = [
        clean_role_name(r.name)
        for r in reversed(member.roles)
        if re.search(r"(?:Wibu|Creator|Gaming)\s+Lv\.\s*\d+", r.name, re.IGNORECASE)
    ]
    combined = []
    for item in card_roles + level_roles:
        if item and item not in combined:
            combined.append(item)
    return combined


def get_member_activity_levels(user_id: int) -> tuple[int, int, int]:
    """Ambil level Wibu, Kreator, dan Gamer member dari database.db."""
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


# 5. Helper Tata Letak Teks Anti-Kepotong Berbasis Piksel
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
    """Mengecilkan ukuran font otomatis agar teks 1 baris muat utuh tanpa terpotong."""
    chosen_font = ImageFont.truetype(font_path, min_size)
    for size in range(start_size, min_size - 1, -1):
        f = ImageFont.truetype(font_path, size)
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
    line_spacing_ratio: float = 1.32,
    v_center: bool = False,
):
    """Membungkus teks panjang berdasarkan piksel & menyesuaikan ukuran font agar tidak pernah keluar kotak."""
    chosen_font = None
    chosen_lines = []
    chosen_lh = int(min_size * line_spacing_ratio)

    for size in range(start_size, min_size - 1, -1):
        f = ImageFont.truetype(font_path, size)
        lines = wrap_text_by_pixel(draw, text, f, max_width)
        lh = max(int(size * line_spacing_ratio), size + 3)
        if len(lines) <= max_lines and (len(lines) * lh) <= max_height:
            chosen_font = f
            chosen_lines = lines
            chosen_lh = lh
            break

    if chosen_font is None:
        chosen_font = ImageFont.truetype(font_path, min_size)
        chosen_lh = max(int(min_size * line_spacing_ratio), min_size + 3)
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


# 6. Gambar kapsul (pill badge) role yang presisi di dalam kotak header
def draw_role_pills(draw, roles, start_x, start_y, max_x, font_path, box_height=48):
    if not roles:
        return

    # Gunakan ukuran lebih ringkas jika role kartu banyak (misal 4-6 role sekaligus)
    is_crowded = len(roles) >= 3
    font = ImageFont.truetype(font_path, 10 if is_crowded else 12)
    pad_x = 7 if is_crowded else 10
    pill_h = 18 if is_crowded else 21
    gap_x = 4 if is_crowded else 6
    gap_y = 4

    rows = []
    current_row = []
    current_x = start_x

    for idx, role in enumerate(roles[:6]):
        label = clean_role_name(role.name)
        bbox = draw.textbbox((0, 0), label, font=font)
        text_w = bbox[2] - bbox[0]
        pill_w = min(text_w + (pad_x * 2), max_x - start_x)

        if current_row and (current_x + pill_w > max_x):
            if len(rows) == 1:
                # Baris kedua sudah penuh, tampilkan indikator +N agar tidak meluber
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
                fill_color = rgb if rgb != (0, 0, 0) else (120, 28, 28)
            else:
                fill_color = (70, 56, 32)

            draw.rounded_rectangle(
                [x, y, x + pill_w, y + pill_h],
                radius=pill_h // 2,
                fill=(*fill_color, 225),
                outline=(212, 175, 55, 255),
                width=1
            )

            cx = x + (pill_w / 2)
            cy = y + (pill_h / 2)
            text_x = round(cx - ((bbox[0] + bbox[2]) / 2))
            text_y = round(cy - ((bbox[1] + bbox[3]) / 2))

            draw.text((text_x, text_y), label, font=font, fill=(248, 244, 236, 255))
            x += pill_w + gap_x
        y += pill_h + gap_y


# 7. Gambar 3 lencana Profesi & Level (Wibu, Kreator, Gamer) di bar kedua
def draw_profession_levels(draw, wibu_lvl: int, creator_lvl: int, gaming_lvl: int, font):
    badges = [
        (f"WIBU LV. {wibu_lvl}", (56, 44, 24, 235), (216, 168, 90, 255), (245, 214, 146, 255)),
        (f"KREATOR LV. {creator_lvl}", (56, 26, 36, 235), (235, 111, 146, 255), (250, 214, 224, 255)),
        (f"GAMER LV. {gaming_lvl}", (26, 32, 60, 235), (124, 138, 255, 255), (222, 228, 255, 255)),
    ]

    start_x = 644
    y = 268
    pill_w = 178
    pill_h = 32
    gap_x = 10

    for idx, (label, fill_c, border_c, text_c) in enumerate(badges):
        x = start_x + idx * (pill_w + gap_x)
        draw.rounded_rectangle(
            [x, y, x + pill_w, y + pill_h],
            radius=16,
            fill=fill_c,
            outline=border_c,
            width=1,
        )
        bbox = draw.textbbox((0, 0), label, font=font)
        cx = x + (pill_w / 2)
        cy = y + (pill_h / 2)
        text_x = round(cx - ((bbox[0] + bbox[2]) / 2))
        text_y = round(cy - ((bbox[1] + bbox[3]) / 2))
        draw.text((text_x, text_y), label, font=font, fill=text_c)


# 8. Render gambar ID Card AMBANIMESQD (1280x720 HD JPEG Ringan & Tajam)
async def generate_id_card(member: discord.Member, data: tuple) -> io.BytesIO:
    member_number, asal, gender, umur_zodiak, waifu_husbu, biodata = data
    wibu_lvl, creator_lvl, gaming_lvl = get_member_activity_levels(member.id)

    base = Image.open("assets/template.jpeg").convert("RGBA").resize((1280, 720), Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(base, "RGBA")

    font_id = ImageFont.truetype("assets/Poppins-Regular.ttf", 17)
    font_val = ImageFont.truetype("assets/Poppins-Bold.ttf", 20)
    font_level = ImageFont.truetype("assets/Poppins-Bold.ttf", 14)

    ivory = (244, 239, 230, 255)
    soft_gray = (195, 188, 178, 255)

    # --- A. Foto Profil (Avatar) Bulat di Dalam Bingkai Cermin ---
    avatar_bytes = await member.display_avatar.with_size(256).read()
    avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA").resize((152, 152), Image.Resampling.LANCZOS)

    mask = Image.new("L", (152, 152), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, 152, 152), fill=255)
    base.paste(avatar, (152, 222), mask)

    # --- B. ID Discord di Kiri Atas ---
    draw.text((352, 102), str(member.id), font=font_id, fill=soft_gray)

    # --- C. Panel Kiri (Nama, Username, Asal, Member Sejak, Gender) ---
    display_name = clean_display_name(member.display_name, member.name)
    draw_single_line_fit(draw, display_name, 228, 428, 280, "assets/Poppins-Bold.ttf", 28, 20, ivory, anchor="mm")
    draw_single_line_fit(draw, f"@{member.name}", 228, 458, 280, "assets/Poppins-Regular.ttf", 18, 13, soft_gray, anchor="mm")

    joined_str = member.joined_at.strftime("%d %b %Y") if member.joined_at else datetime.now().strftime("%d %b %Y")
    draw_single_line_fit(draw, asal.strip(), 90, 510, 280, "assets/Poppins-Bold.ttf", 20, 14, ivory)
    draw.text((90, 565), joined_str, font=font_val, fill=ivory)
    draw_single_line_fit(draw, gender.strip(), 90, 620, 280, "assets/Poppins-Bold.ttf", 20, 14, ivory)

    # --- D. Pisahkan teks Anime & Hobi vs Biodata Intro ---
    anime_hobby_lines, bio_lines = parse_intro_fields(biodata)

    # --- E. Baris 1: Kotak Role Kartu (kiri) & Kotak Anime & Hobby (kanan) ---
    role_kartu = [r for r in reversed(member.roles) if any(k in r.name.upper() for k in KARTU_KEYWORDS)]
    role_anime = [r for r in reversed(member.roles) if any(k in r.name.upper() for k in ANIME_KEYWORDS)]

    draw_role_pills(draw, role_kartu, start_x=638, start_y=180, max_x=798, font_path="assets/Poppins-Bold.ttf", box_height=48)

    if anime_hobby_lines:
        combined_ah = " • ".join(anime_hobby_lines)
        draw_fitted_multiline(
            draw,
            combined_ah,
            x=1034,
            y=179,
            max_width=168,
            max_height=50,
            font_path="assets/Poppins-Regular.ttf",
            start_size=14,
            min_size=10,
            max_lines=3,
            fill=ivory,
            line_spacing_ratio=1.22,
            v_center=True,
        )
    else:
        draw_role_pills(draw, role_anime, start_x=1034, start_y=180, max_x=1202, font_path="assets/Poppins-Bold.ttf", box_height=48)

    # --- F. Baris 2: Kotak Profesi & Level (Wibu, Kreator, Gamer) ---
    draw_profession_levels(draw, wibu_lvl, creator_lvl, gaming_lvl, font_level)

    # --- G. Baris 3: Kotak Biodata Intro (Auto-fit multi-baris agar tidak pernah kepotong) ---
    bio_text = " ".join(bio_lines) if bio_lines else "Member resmi AMBANIMESQD."
    bio_color = ivory if bio_lines else soft_gray
    draw_fitted_multiline(
        draw,
        bio_text,
        x=444,
        y=388,
        max_width=748,
        max_height=82,
        font_path="assets/Poppins-Regular.ttf",
        start_size=19,
        min_size=14,
        max_lines=4,
        fill=bio_color,
        line_spacing_ratio=1.32,
        v_center=False,
    )

    # --- H. Baris 4: 3 Kotak Bawah (Umur/Zodiak, Waifu/Husbu, Nomor Member) ---
    draw_fitted_multiline(
        draw,
        umur_zodiak.strip(),
        x=444,
        y=576,
        max_width=212,
        max_height=44,
        font_path="assets/Poppins-Bold.ttf",
        start_size=20,
        min_size=13,
        max_lines=2,
        fill=ivory,
        line_spacing_ratio=1.18,
        v_center=False,
    )
    draw_fitted_multiline(
        draw,
        waifu_husbu.strip(),
        x=716,
        y=576,
        max_width=212,
        max_height=44,
        font_path="assets/Poppins-Bold.ttf",
        start_size=20,
        min_size=13,
        max_lines=2,
        fill=ivory,
        line_spacing_ratio=1.18,
        v_center=False,
    )
    draw.text((988, 578), f"Member #{member_number:03d}", font=font_val, fill=ivory)

    # Simpan sebagai JPEG HD teroptimasi (~120-160 KB: jernih & super ringan)
    final_rgb = base.convert("RGB")
    output = io.BytesIO()
    final_rgb.save(output, format="JPEG", quality=86, optimize=True, progressive=True)
    output.seek(0)
    return output


# 9. Formulir Pop-up (Modal) Intro
class IntroModal(discord.ui.Modal, title="Formulir Intro AMBANIMESQD"):
    asal = discord.ui.TextInput(label="Asal / Domisili", placeholder="Contoh: Jawa Tengah / Jakarta", max_length=25)
    gender = discord.ui.TextInput(label="Gender", placeholder="Contoh: Pria / Wanita / Cowok / Cewek", max_length=20)
    umur_zodiak = discord.ui.TextInput(label="Umur / Zodiak", placeholder="Contoh: 20 • Scorpio", max_length=20)
    waifu_husbu = discord.ui.TextInput(label="Waifu / Husbu", placeholder="Contoh: Frieren / Gojo", max_length=20)
    biodata = discord.ui.TextInput(
        label="Anime Favorit, Hobi & Biodata",
        style=discord.TextStyle.paragraph,
        placeholder=(
            "Anime Favorit: Attack on Titan\n"
            "Hobi: Gaming, Editing Anime\n"
            "Bio: Salam kenal semuanya!"
        ),
        max_length=220
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        member = interaction.user

        roles_to_add = []
        roles_to_remove = []
        role_info = []

        # 1) Siapkan role ♧ CLUB
        member_role = interaction.guild.get_role(MEMBER_ROLE_ID)
        if member_role:
            role_info.append(member_role.name)
            if member_role not in member.roles:
                roles_to_add.append(member_role)

        # 2) Deteksi & siapkan role Gender (Pria / Wanita)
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
                await member.add_roles(*roles_to_add, reason="Selesai mengisi intro")
            if roles_to_remove:
                await member.remove_roles(*roles_to_remove, reason="Update gender intro")
        except discord.Forbidden:
            print(
                f"PERINGATAN: Bot gagal mengatur role untuk {member.display_name}. "
                f"Pastikan posisi role bot berada di atas role CLUB dan role Gender."
            )
        except Exception as e:
            print(f"Error saat mengatur role: {e}")

        try:
            member = await interaction.guild.fetch_member(member.id)
        except Exception:
            pass

        web_roles = get_member_web_roles(member)
        member_number = await save_member_data(
            member, self.asal.value, self.gender.value,
            self.umur_zodiak.value, self.waifu_husbu.value, self.biodata.value,
            web_roles
        )

        data = (member_number, self.asal.value, self.gender.value,
                self.umur_zodiak.value, self.waifu_husbu.value, self.biodata.value)
        card_buffer = await generate_id_card(member, data)
        file = discord.File(fp=card_buffer, filename=f"ktp_{member.id}.jpg")

        role_text = ", ".join(f"**{r}**" for r in role_info) if role_info else "member"

        ktp_channel = interaction.guild.get_channel(KTP_CHANNEL_ID)
        if ktp_channel:
            await ktp_channel.send(
                content=f"🪪 **KARTU IDENTITAS AMBANIMESQD** — Selamat bergabung {member.mention}!",
                file=file
            )
            await interaction.followup.send(
                f"Intro berhasil disimpan! Role {role_text} sudah aktif, ID Card dikirim ke {ktp_channel.mention}, "
                f"dan profilmu sudah tayang di portal web resmi.",
                view=MemberDirectoryView(),
                ephemeral=True
            )
        else:
            await interaction.followup.send(
                "ID Card berhasil dibuat dan profilmu sudah tayang di portal web resmi!",
                file=file,
                view=MemberDirectoryView(),
                ephemeral=True
            )


# 10. Tombol Permanen (tetap aktif meski bot restart)
class IntroButtonView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Isi Intro & Buat ID Card",
        emoji="🪪",
        style=discord.ButtonStyle.success,
        custom_id="ambanimesqd_intro_button"
    )
    async def open_intro_modal(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(IntroModal())


# 11. Inisialisasi Bot (Supabase Pool + Cog Leveling Aktivitas)
class AmbanimesqdBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True

        activity = discord.CustomActivity(name="•/ktp •/level •/web •ambanimesqd.dpdns.org")

        super().__init__(
            command_prefix="!",
            intents=intents,
            status=discord.Status.online,
            activity=activity
        )

    async def setup_hook(self):
        await init_db_pool()
        print("Koneksi Supabase berhasil diinisialisasi!")
        self.add_view(IntroButtonView())
        await self.load_extension("cogs.leveling")
        print("Cog cogs.leveling berhasil dimuat!")
        await self.tree.sync()

    async def close(self):
        await close_db_pool()
        await super().close()

    async def on_ready(self):
        print(f"Bot berhasil online sebagai {self.user}!")


bot = AmbanimesqdBot()


# Event: Auto-reply fitur intro/kartu/website (Embed) + sapaan lengkap & waktu/libur
@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    await bot.process_commands(message)

    if message.content.startswith("!"):
        return

    content = message.content

    # --- A. Auto-reply Embed untuk "kartu", "card", atau "intro" ---
    has_card_kw = bool(re.search(r"\b(kartu|card)\b", content, re.IGNORECASE))
    has_intro_kw = bool(re.search(r"\bintro\b", content, re.IGNORECASE))

    if has_card_kw or has_intro_kw:
        intro_ch = message.guild.get_channel(INTRO_CHANNEL_ID)
        ktp_ch = message.guild.get_channel(KTP_CHANNEL_ID)

        intro_mention = intro_ch.mention if intro_ch else "#intro"
        ktp_mention = ktp_ch.mention if ktp_ch else "#id-card"

        if has_card_kw:
            card_replies = [
                f"Ingin memiliki Kartu Identitas resmi **AMBANIMESQD**? Lengkapi formulir perkenalanmu di {intro_mention}, dan kartumu akan langsung terbit di {ktp_mention} serta tampil di direktori web.",
                f"Kartu Identitas dicetak secara otomatis setelah registrasi selesai. Silakan menuju {intro_mention} untuk mengisi data diri, lalu cek hasil kartumu di {ktp_mention}.",
                f"Untuk mendapatkan Kartu Identitas beserta role resmimu, cukup isi formulir singkat di {intro_mention}. Setelahnya, kartumu dapat langsung dilihat di {ktp_mention}."
            ]
            reply_text = pick_reply("card", card_replies)
        else:
            intro_replies = [
                f"Bagi anggota yang belum memperkenalkan diri, silakan lengkapi formulir registrasi di {intro_mention}. Kartu Identitas pribadimu akan otomatis diterbitkan di {ktp_mention}.",
                f"Proses perkenalan resmi **AMBANIMESQD** tersedia di {intro_mention}. Begitu selesai, Kartu Identitas dan role milikmu akan langsung aktif serta tampil di {ktp_mention}.",
                f"Silakan luangkan waktu sejenak untuk mengisi formulir perkenalan di {intro_mention} agar akses penuh dan Kartu Identitasmu segera terbit di {ktp_mention}."
            ]
            reply_text = pick_reply("intro", intro_replies)

        embed = discord.Embed(description=reply_text, color=0xD4AF37)
        await message.reply(embed=embed, view=MemberDirectoryView(), mention_author=False)
        return

    # --- B. Auto-reply Embed untuk Website, Preset CC, & Gudang Bahan Edit ---
    if re.search(
        r"\b(web|website|portal|bahan\s+edit|mentahan|preset|colour\s+grading|color\s+grading|vault)\b",
        content,
        re.IGNORECASE
    ):
        is_admin = isinstance(message.author, discord.Member) and message.author.guild_permissions.administrator
        now = time.time()
        cd_key = (message.author.id, "web")
        if not is_admin and (now - chat_reply_cooldowns.get(cd_key, 0) < CHAT_REPLY_COOLDOWN):
            return
        chat_reply_cooldowns[cd_key] = now

        web_replies = [
            f"Kunjungi portal resmi **AMBANIMESQD** di {WEB_URL} untuk melihat direktori KTP member, mengunduh preset *colour grading* & mentahan 60FPS gratis, serta membaca panduan editing.",
            f"Seluruh aset editing (preset CC, raw scene 60FPS, SFX, font) dan kartu identitas member resmi tersedia di website **AMBANIMESQD**: {WEB_URL}",
            f"Ingin cek direktori member atau mencari bahan edit anime gratis? Langsung kunjungi website resmi **AMBANIMESQD** melalui tombol di bawah atau buka {WEB_URL}."
        ]
        embed = discord.Embed(
            title="🌐 Portal Resmi AMBANIMESQD",
            description=pick_reply("web", web_replies),
            color=0xD4AF37
        )
        await message.reply(embed=embed, view=WebLinkView(), mention_author=False)
        return

    # --- C. Auto-reply Teks Biasa (Berlaku untuk semua role) ---
    if message.channel.id in CASUAL_IGNORED_CHANNELS:
        return

    mention = message.author.mention
    category = None
    options = []

    if re.search(r"\b(libur+|liburan+|weekend|akhir\s+pekan)\b", content, re.IGNORECASE):
        category = "libur"
        options = [
            f"Wah, lagi libur nih, {mention}? Kalau sedang punya waktu luang, jangan lupa mampir mengobrol atau gabung di voice channel **AMBANIMESQD** ya—suasananya selalu lebih seru kalau santai bareng.",
            f"Asyik nih yang sedang libur, {mention}. Setelah puas rehat dari rutinitas, jangan lupa sempatkan mampir ke chat atau nongkrong di voice **AMBANIMESQD**—siapa tahu bisa sekalian ngobrol santai bareng teman-teman di sini.",
            f"Selamat menikmati hari liburnya, {mention}! Kalau lagi santai dan bingung mau melakukan apa, ruang obrolan dan voice **AMBANIMESQD** selalu terbuka buat menemani waktu luangmu.",
            f"Wah, nikmatnya waktu libur ya, {mention}. Nanti kalau sedang senggang, jangan lupa singgah buat ngobrol atau ikut meramaikan voice di **AMBANIMESQD**—pasti makin seru kalau ada kamu di sana."
        ]
    elif re.search(r"\b(assalamu'?alaikum|asalamualaikum|samlekum|mikum)\b", content, re.IGNORECASE):
        category = "salam"
        options = [
            f"Waalaikumsalam, halo {mention}. Selamat datang kembali di ruang obrolan **AMBANIMESQD**—semoga harimu penuh berkah dan kelancaran.",
            f"Waalaikumsalam {mention}, senang melihatmu hadir hari ini. Silakan duduk santai dan ikut meramaikan obrolan bersama teman-teman di sini.",
            f"Waalaikumsalam, halo {mention}. Semoga kabarmu selalu sehat dan baik—ada cerita menarik yang ingin dibagikan hari ini?"
        ]
    elif re.search(r"\b(pagi+|morning+|ohayou?)\b", content, re.IGNORECASE):
        category = "pagi"
        options = [
            f"Selamat pagi, {mention}. Semoga harimu dimulai dengan tenang dan penuh energi baik—jangan lupa sarapan sebelum mulai beraktivitas ya.",
            f"Pagi, {mention}. Semoga semua urusan dan rencanamu hari ini dimudahkan dari awal hingga selesai. Semangat menjalani hari!",
            f"Selamat pagi, {mention}. Pagi yang tenang selalu cocok untuk memulai hari dengan baik—kalau ada waktu luang, mampir mengobrol santai di sini ya."
        ]
    elif re.search(r"\b(siang+)\b", content, re.IGNORECASE):
        category = "siang"
        options = [
            f"Selamat siang, {mention}. Di tengah padatnya aktivitas, jangan lupa menyempatkan waktu sejenak untuk istirahat dan makan siang ya.",
            f"Siang, {mention}. Bagaimana harimu sejauh ini? Kalau butuh jeda sebentar biar pikiran kembali segar, ruang obrolan **AMBANIMESQD** selalu siap menemani.",
            f"Selamat siang, {mention}. Tetap jaga stamina dan jangan lupa minum air yang cukup supaya tetap fokus sampai sore nanti."
        ]
    elif re.search(r"\b(sore+)\b", content, re.IGNORECASE):
        category = "sore"
        options = [
            f"Selamat sore, {mention}. Semoga semua kesibukan hari ini berjalan lancar dan lelahmu perlahan terbayar menjelang senja.",
            f"Sore, {mention}. Waktunya mulai melambat sejenak dari rutinitas—kalau sedang santai, yuk ikut mengobrol ringan bareng warga **AMBANIMESQD**.",
            f"Selamat sore, {mention}. Semoga sisa harimu terasa lebih ringan dan menyenangkan. Jangan lupa istirahat setelah selesai beraktivitas ya."
        ]
    elif re.search(r"\b(malam+|malem+|konbanwa)\b", content, re.IGNORECASE):
        category = "malam"
        options = [
            f"Selamat malam, {mention}. Terima kasih sudah menjalani hari ini dengan baik. Kalau belum mengantuk, mari mengobrol santai dulu di sini sebelum beristirahat.",
            f"Malam, {mention}. Suasana malam memang paling pas untuk melepas penat—kalau sedang luang, silakan mampir ke chat atau sekadar bersantai di **AMBANIMESQD**.",
            f"Selamat malam, {mention}. Semoga malammu tenang dan nyaman. Jangan terlalu larut begadang, dan jaga kesehatan ya."
        ]
    elif re.search(
        r"\b(h+a+l+o+|h+e+l+o+|h+e+l+l+o+|a+l+o+|h+l+o+|h+o+l+a+|a+l+o+h+a+|"
        r"h+i+|h+y+|h+a+i+|h+a+y+|h+e+i+|h+e+y+|"
        r"w+o+i+|w+o+y+|w+e+i+|w+e+y+|o+i+|o+y+|u+y+|p+|permisi|punten|konnichiwa|yahallo)\b",
        content,
        re.IGNORECASE
    ):
        category = "sapa"
        options = [
            f"Halo {mention}, senang melihatmu hadir hari ini. Semoga harimu berjalan lancar—kalau sedang santai, silakan ikut meramaikan obrolan di sini ya.",
            f"Halo {mention}, selamat datang kembali di ruang obrolan. Ada cerita menarik atau topik ringan yang ingin dibagikan hari ini?",
            f"Halo {mention}, semoga kabarmu selalu baik. Silakan duduk santai dan nikmati suasana hangat di **AMBANIMESQD** hari ini.",
            f"Halo {mention}, terima kasih sudah menyapa. Semoga harimu menyenangkan—jangan ragu untuk ikut mengobrol bersama teman-teman di sini."
        ]

    if not category:
        return

    is_admin = isinstance(message.author, discord.Member) and message.author.guild_permissions.administrator
    now = time.time()
    cd_key = (message.author.id, category)

    if not is_admin:
        last_time = chat_reply_cooldowns.get(cd_key, 0)
        if now - last_time < CHAT_REPLY_COOLDOWN:
            return
    chat_reply_cooldowns[cd_key] = now

    reply_text = pick_reply(category, options)
    await message.reply(reply_text, mention_author=False)


# Perintah Admin: Memasang panel tombol intro (ketik !setup_intro di channel intro)
@bot.command()
@commands.has_permissions(administrator=True)
async def setup_intro(ctx: commands.Context):
    embed = discord.Embed(
        title="🪪 Pendaftaran Member AMBANIMESQD",
        description=(
            "Klik tombol di bawah ini untuk mengisi formulir intro.\n"
            "Setelah selesai, bot akan otomatis:\n"
            "• Memberikan role **♧ CLUB** & role **Gender**\n"
            "• Mencetak **Kartu Identitas AMBANIMESQD** & menayangkannya di website"
        ),
        color=0xD4AF37
    )
    await ctx.send(embed=embed, view=IntroButtonView())


# Perintah Admin: Sinkronisasi massal avatar, nama, & role seluruh member lama ke Supabase
@bot.command(name="sync_web")
@commands.has_permissions(administrator=True)
async def sync_web_command(ctx: commands.Context):
    if not ctx.guild:
        return

    msg = await ctx.send("⏳ Sedang menyinkronkan avatar, nama, dan role member ke Supabase...")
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

    await msg.edit(content=f"✅ Sinkronisasi selesai! **{updated}/{len(user_ids)}** profil member siap tampil di web.")


# Perintah Slash: /web untuk mengarahkan member ke portal website resmi AMBANIMESQD
@bot.tree.command(name="web", description="Buka portal website resmi AMBANIMESQD, direktori KTP, dan gudang bahan edit")
async def web_command(interaction: discord.Interaction):
    embed = discord.Embed(
        title="🌐 AMBANIMESQD OFFICIAL PORTAL",
        description=(
            f"Jelajahi markas digital resmi **AMBANIMESQD Community** di {WEB_URL}:\n\n"
            "• **Direktori Member:** Lihat profil & Kartu Identitas seluruh member resmi.\n"
            "• **Creator Vault:** Unduh preset *colour grading* (CC), mentahan anime 60FPS, SFX, dan font.\n"
            "• **Panduan & Galeri:** Baca tutorial editing TikTok, peraturan komunitas, dan arsip poster."
        ),
        color=0xD4AF37
    )
    embed.set_footer(text="AMBANIMESQD • Est. 08-02-25")
    await interaction.response.send_message(embed=embed, view=WebLinkView())


# Perintah Slash: /ktp untuk melihat atau memperbarui tampilan role & avatar di ID Card
@bot.tree.command(name="ktp", description="Tampilkan Kartu Identitas AMBANIMESQD milikmu atau member lain")
@app_commands.describe(member="Pilih member (kosongkan untuk melihat KTP sendiri)")
async def ktp_command(interaction: discord.Interaction, member: discord.Member = None):
    target = member or interaction.user
    data = await get_member_data(target.id)
    if not data:
        await interaction.response.send_message(
            f"{target.mention} belum mengisi intro. Silakan isi lewat tombol di channel intro dulu!",
            ephemeral=True
        )
        return

    await interaction.response.defer()
    await sync_member_profile(target, get_member_web_roles(target))
    card_buffer = await generate_id_card(target, data)
    file = discord.File(fp=card_buffer, filename=f"ktp_{target.id}.jpg")
    await interaction.followup.send(
        content=f"🪪 **KARTU IDENTITAS AMBANIMESQD — {clean_display_name(target.display_name, target.name)}**",
        file=file,
        view=MemberDirectoryView()
    )


if __name__ == "__main__":
    if not TOKEN or TOKEN == "TEMPEL_TOKEN_BARU_KAMU_DI_SINI":
        print("ERROR: Token belum diisi di file .env!")
    else:
        bot.run(TOKEN)