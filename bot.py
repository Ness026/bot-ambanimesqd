import io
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

# Official AMBANIMESQD Web Portal URLs
WEB_URL = "https://ambanimesqd.dpdns.org/"
MEMBER_WEB_URL = "https://ambanimesqd.dpdns.org/member.html"
VAULT_WEB_URL = "https://ambanimesqd.dpdns.org/vault.html"

# Server Role Keywords
KARTU_KEYWORDS = ["KING", "QUEEN", "JACK", "SPADE", "DIAMOND", "HEART", "CLUB"]
ANIME_KEYWORDS = [
    "ANIME ENJOYER", "ACTION", "ADVENTURE", "COMEDY", "DRAMA",
    "FANTASY", "ROMANCE", "SCI-FI", "SLICE OF LIFE",
    "SUPRANATURAL", "SUPERNATURAL", "MISTERY", "MYSTERY"
]

# Strip old rank tags [...] or luxury tags 「...」 before rendering ID card / syncing web
RANK_TAG_PATTERN = re.compile(
    r"\s*(?:\[[^\]]*(?:Wibu|Creator|Kreator|Gaming|Gamer|All-Rounder|Lv\.\d+)[^\]]*\]|「[^」]*」)$",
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


# 3. Separate Anime & Hobbies from Bio automatically
def parse_intro_fields(biodata: str):
    anime_hobby_lines = []
    bio_lines = []

    anime_hobby_pattern = re.compile(
        r"^[\-\•\*\s]*(?:anime(?:\s*fav(?:orit|orite)?)?|fav(?:orit|orite)?(?:\s*anime)?|hobi|hobbi|hobby|hobbies|manga)\s*[:\-]?\s*",
        re.IGNORECASE
    )
    bio_prefix_pattern = re.compile(
        r"^[\-\•\*\s]*(?:bio|biodata(?:\s*intro)?|biography)\s*[:\-]\s*",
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


def clean_role_name(name: str) -> str:
    cleaned = re.sub(r"[^\x20-\x7E]+", "", name)
    cleaned = cleaned.replace("•", "").strip(" -•|")
    return cleaned if cleaned else name.strip()


def clean_display_name(name: str, fallback: str) -> str:
    without_tag = RANK_TAG_PATTERN.sub("", name)
    normalized = unicodedata.normalize("NFKD", without_tag)
    cleaned = "".join(ch for ch in normalized if 32 <= ord(ch) <= 126).strip()
    return cleaned[:18] if cleaned else fallback[:18]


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


# 4. Pixel-accurate Text Layout Helpers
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
    line_spacing_ratio: float = 1.28,
    v_center: bool = False,
):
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


def draw_role_pills(draw, roles, start_x, start_y, max_x, font_path, box_height=68):
    if not roles:
        return

    is_crowded = len(roles) >= 4
    font = ImageFont.truetype(font_path, 12 if is_crowded else 14)
    pad_x = 12 if is_crowded else 14
    pill_h = 24 if is_crowded else 28
    gap_x = 8
    gap_y = 6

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


# 5. Draw 3 Profession & Level Badges in English (WIBU, CREATOR, GAMER)
def draw_profession_levels(draw, wibu_lvl: int, creator_lvl: int, gaming_lvl: int, font):
    slots = [
        (896, f"WIBU LV. {wibu_lvl}", (56, 44, 24, 235), (216, 168, 90, 255), (245, 214, 146, 255)),
        (1016, f"CREATOR LV. {creator_lvl}", (56, 26, 36, 235), (235, 111, 146, 255), (250, 214, 224, 255)),
        (1136, f"GAMER LV. {gaming_lvl}", (26, 32, 60, 235), (124, 138, 255, 255), (222, 228, 255, 255)),
    ]

    cy = 363
    half_w = 54
    half_h = 16

    for cx, label, fill_c, border_c, text_c in slots:
        draw.rounded_rectangle(
            [cx - half_w, cy - half_h, cx + half_w, cy + half_h],
            radius=half_h,
            fill=fill_c,
            outline=border_c,
            width=1,
        )
        bbox = draw.textbbox((0, 0), label, font=font)
        text_x = round(cx - ((bbox[0] + bbox[2]) / 2))
        text_y = round(cy - ((bbox[1] + bbox[3]) / 2))
        draw.text((text_x, text_y), label, font=font, fill=text_c)


# 6. Render AMBANIMESQD Member ID Card (1280x720 HD JPEG — English Edition)
async def generate_id_card(member: discord.Member, data: tuple) -> io.BytesIO:
    member_number, asal, gender, umur_zodiak, waifu_husbu, biodata = data
    wibu_lvl, creator_lvl, gaming_lvl = get_member_activity_levels(member.id)

    template_path = next(
        (
            os.path.join("assets", f)
            for f in os.listdir("assets")
            if f.lower() in ("template.jpeg", "template.jpg", "template.png")
        ),
        "assets/template.jpeg",
    )
    base = Image.open(template_path).convert("RGBA").resize((1280, 720), Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(base, "RGBA")

    font_id = ImageFont.truetype("assets/Poppins-Regular.ttf", 17)
    font_val = ImageFont.truetype("assets/Poppins-Bold.ttf", 20)
    font_level = ImageFont.truetype("assets/Poppins-Bold.ttf", 11)

    ivory = (244, 239, 230, 255)
    soft_gray = (195, 188, 178, 255)

    # A. Circular Avatar inside Ornate Frame
    avatar_size = 162
    avatar_x, avatar_y = 147, 213
    avatar_bytes = await member.display_avatar.with_size(256).read()
    avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA").resize(
        (avatar_size, avatar_size), Image.Resampling.LANCZOS
    )

    mask = Image.new("L", (avatar_size, avatar_size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, avatar_size - 1, avatar_size - 1), fill=255)
    base.paste(avatar, (avatar_x, avatar_y), mask)
    draw.ellipse(
        [avatar_x, avatar_y, avatar_x + avatar_size - 1, avatar_y + avatar_size - 1],
        outline=(196, 158, 86, 255),
        width=2,
    )

    # B. Discord User ID (Top Left)
    draw.text((385, 99), str(member.id), font=font_id, fill=soft_gray)

    # C. Left Panel (Display Name, Username, Origin, Member Since, Gender)
    display_name = clean_display_name(member.display_name, member.name)
    draw_single_line_fit(draw, display_name, 228, 417, 280, "assets/Poppins-Bold.ttf", 26, 19, ivory, anchor="mm")
    draw_single_line_fit(draw, f"@{member.name}", 228, 445, 280, "assets/Poppins-Regular.ttf", 17, 13, soft_gray, anchor="mm")

    joined_str = member.joined_at.strftime("%d %b %Y") if member.joined_at else datetime.now().strftime("%d %b %Y")
    gender_norm = detect_gender(gender)
    gender_display = "Male" if gender_norm == "male" else "Female" if gender_norm == "female" else gender.strip()

    draw_single_line_fit(draw, asal.strip(), 90, 500, 280, "assets/Poppins-Bold.ttf", 19, 14, ivory)
    draw.text((90, 553), joined_str, font=ImageFont.truetype("assets/Poppins-Bold.ttf", 19), fill=ivory)
    draw_single_line_fit(draw, gender_display, 90, 608, 280, "assets/Poppins-Bold.ttf", 19, 14, ivory)

    # D. Parse Anime & Hobbies vs Member Biography
    anime_hobby_lines, bio_lines = parse_intro_fields(biodata)

    # E. Row 1: Card Roles & Anime / Hobbies
    role_kartu = [r for r in reversed(member.roles) if any(k in r.name.upper() for k in KARTU_KEYWORDS)]
    role_anime = [r for r in reversed(member.roles) if any(k in r.name.upper() for k in ANIME_KEYWORDS)]

    draw_role_pills(draw, role_kartu, start_x=442, start_y=232, max_x=786, font_path="assets/Poppins-Bold.ttf", box_height=68)

    if anime_hobby_lines:
        combined_ah = " • ".join(anime_hobby_lines)
        draw_fitted_multiline(
            draw,
            combined_ah,
            x=848,
            y=232,
            max_width=346,
            max_height=68,
            font_path="assets/Poppins-Regular.ttf",
            start_size=17,
            min_size=13,
            max_lines=3,
            fill=ivory,
            line_spacing_ratio=1.24,
            v_center=False,
        )
    else:
        draw_role_pills(draw, role_anime, start_x=848, start_y=232, max_x=1194, font_path="assets/Poppins-Bold.ttf", box_height=68)

    # F. Row 2: Profession & Level Badges
    draw_profession_levels(draw, wibu_lvl, creator_lvl, gaming_lvl, font_level)

    # G. Row 3: Member Biography (English fallback)
    bio_text = " ".join(bio_lines) if bio_lines else "Official member of AMBANIMESQD."
    bio_color = ivory if bio_lines else soft_gray
    draw_single_line_fit(
        draw,
        bio_text,
        x=442,
        y=458,
        max_width=750,
        font_path="assets/Poppins-Regular.ttf",
        start_size=16,
        min_size=12,
        fill=bio_color,
    )

    # H. Row 4: Bottom 3 Boxes (Age/Zodiac, Waifu/Husbu, Member No.)
    draw_fitted_multiline(
        draw,
        umur_zodiak.strip(),
        x=442,
        y=580,
        max_width=216,
        max_height=42,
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
        x=713,
        y=580,
        max_width=216,
        max_height=42,
        font_path="assets/Poppins-Bold.ttf",
        start_size=20,
        min_size=13,
        max_lines=2,
        fill=ivory,
        line_spacing_ratio=1.18,
        v_center=False,
    )
    draw.text((983, 580), f"Member #{member_number:03d}", font=font_val, fill=ivory)

    final_rgb = base.convert("RGB")
    output = io.BytesIO()
    final_rgb.save(output, format="JPEG", quality=86, optimize=True, progressive=True)
    output.seek(0)
    return output


# 7. Bilingual Introduction Modal (<= 100 chars placeholder, refined editorial tone)
class IntroModal(discord.ui.Modal, title="AMBANIMESQD • Member Dossier"):
    asal = discord.ui.TextInput(
        label="Origin / Domisili",
        placeholder="e.g. Jakarta, Indonesia / Tokyo",
        max_length=25
    )
    gender = discord.ui.TextInput(
        label="Gender / Jenis Kelamin",
        placeholder="Male / Female (Pria / Wanita)",
        max_length=20
    )
    umur_zodiak = discord.ui.TextInput(
        label="Age & Zodiac / Umur & Zodiak",
        placeholder="e.g. 20 • Scorpio",
        max_length=20
    )
    waifu_husbu = discord.ui.TextInput(
        label="Waifu / Husbu",
        placeholder="e.g. Frieren / Gojo Satoru",
        max_length=20
    )
    biodata = discord.ui.TextInput(
        label="Anime, Hobbies & Bio / Biodata",
        style=discord.TextStyle.paragraph,
        placeholder=(
            "Anime: Attack on Titan\n"
            "Hobbies: Editing, Gaming\n"
            "Bio: Pleased to meet you all."
        ),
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

        web_roles = get_member_web_roles(member)
        member_number = await save_member_data(
            member, self.asal.value, self.gender.value,
            self.umur_zodiak.value, self.waifu_husbu.value, self.biodata.value,
            web_roles
        )

        data = (member_number, self.asal.value, self.gender.value,
                self.umur_zodiak.value, self.waifu_husbu.value, self.biodata.value)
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


# 8. Persistent Bilingual Intro Button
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


# 9. Bot Initialization (Supabase Pool + Leveling & Streak Cogs)
class AmbanimesqdBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True

        activity = discord.CustomActivity(name="•/ktp •/level •/track •/streak •ambanimesqd.dpdns.org")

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
    description="Access the official AMBANIMESQD portal, member registry & Creator Vault / Buka portal resmi"
)
async def web_command(interaction: discord.Interaction):
    embed = discord.Embed(
        title="🌐 AMBANIMESQD OFFICIAL PORTAL",
        description=(
            f"Step into the curated digital archive of **AMBANIMESQD** at {WEB_URL}:\n\n"
            "• **Member Registry:** Browse verified Member Passes and active community ranks.\n"
            "• **Creator Vault:** Access curated color-grading presets (CC), 60FPS anime clips, SFX, and typography.\n"
            "• **Editorial & Archives:** Read editing monographs, community guidelines, and visual showcases.\n\n"
            "*Jelajahi direktori member resmi, gudang aset editing, serta arsip editorial komunitas kami.*"
        ),
        color=0xD4AF37
    )
    embed.set_footer(text="AMBANIMESQD • Est. 08-02-25")
    await interaction.response.send_message(embed=embed, view=WebLinkView())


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