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

# 1. Muat konfigurasi dari file .env
load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
INTRO_CHANNEL_ID = int(os.getenv("INTRO_CHANNEL_ID", "0").strip() or "0")
KTP_CHANNEL_ID = int(os.getenv("KTP_CHANNEL_ID", "0").strip() or "0")
LEVEL_CHANNEL_ID = int(os.getenv("LEVEL_CHANNEL_ID", "1579400506525089924").strip() or "1579400506525089924")
MUSIC_PLAYLIST_CHANNEL_ID = int(os.getenv("MUSIC_PLAYLIST_CHANNEL_ID", "1574412189379338402").strip() or "1574412189379338402")
MEMBER_ROLE_ID = int(os.getenv("MEMBER_ROLE_ID", "0").strip() or "0")
MALE_ROLE_ID = int(os.getenv("MALE_ROLE_ID", "0").strip() or "0")
FEMALE_ROLE_ID = int(os.getenv("FEMALE_ROLE_ID", "0").strip() or "0")
LEVEL_DB_PATH = "database.db"

# Tautan resmi portal website AMBANIMESQD
WEB_URL = "https://ambanimesqd.dpdns.org/"
MEMBER_WEB_URL = "https://ambanimesqd.dpdns.org/member.html"
VAULT_WEB_URL = "https://ambanimesqd.dpdns.org/vault.html"

# Kata kunci pencocokan role server AMBANIMESQD
KARTU_KEYWORDS = ["KING", "QUEEN", "JACK", "SPADE", "DIAMOND", "HEART", "CLUB"]
ANIME_KEYWORDS = [
    "ANIME ENJOYER", "ACTION", "ADVENTURE", "COMEDY", "DRAMA",
    "FANTASY", "ROMANCE", "SCI-FI", "SLICE OF LIFE",
    "SUPRANATURAL", "SUPERNATURAL", "MISTERY", "MYSTERY"
]

# Hapus tag pangkat lama [...] maupun tag mewah 「...」 saat cetak KTP / sinkron web
RANK_TAG_PATTERN = re.compile(
    r"\s*(?:\[[^\]]*(?:Wibu|Creator|Kreator|Gaming|Gamer|All-Rounder|Lv\.\d+)[^\]]*\]|「[^」]*」)$",
    re.IGNORECASE,
)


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


# Menu Dropdown Interaktif untuk /help (Ramah Member Baru Discord & Ringan)
class HelpCategorySelect(discord.ui.Select):
    def __init__(self, intro_mention: str, ktp_mention: str, level_mention: str, playlist_mention: str):
        self.intro_mention = intro_mention
        self.ktp_mention = ktp_mention
        self.level_mention = level_mention
        self.playlist_mention = playlist_mention

        options = [
            discord.SelectOption(
                label="1. Cara Munculkan Semua Channel (HP & PC)",
                value="unlock_channels",
                emoji="🔓",
                description="Panduan tombol Show All Channels biar semua ruang obrolan terbuka",
            ),
            discord.SelectOption(
                label="2. Cara Putar Lagu & Share Playlist",
                value="music_voice",
                emoji="🎵",
                description="Pakai bot Jockie Music (m!play) & berbagi playlist favorit",
            ),
            discord.SelectOption(
                label="3. Cara Bikin ID Card (KTP) & Web",
                value="id_card",
                emoji="🪪",
                description="Langkah buat Kartu Identitas resmi & tampil di website",
            ),
            discord.SelectOption(
                label="4. Jadi Wibu, Kreator & Gamer Sepuh",
                value="rank_sepuh",
                emoji="⚜️",
                description="Cara naik level otomatis & pasang lencana mewah di samping nama",
            ),
            discord.SelectOption(
                label="5. Daftar Singkat Perintah Bot",
                value="commands",
                emoji="📜",
                description="Rangkuman perintah penting biar nggak bingung saat pakai Discord",
            ),
        ]
        super().__init__(
            placeholder="Ketuk di sini untuk pilih panduan yang mau dibaca...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        choice = self.values[0]

        if choice == "unlock_channels":
            embed = discord.Embed(
                title="🔓 Cara Memunculkan Semua Channel Server",
                description=(
                    "Baru pertama kali pakai Discord dan ruang obrolannya terlihat sedikit? "
                    "Aktifkan pengaturan **Show All Channels** supaya semua ruang chat & voice langsung muncul:\n\n"
                    "**📱 Kalau Pakai Discord di HP (Android / iPhone):**\n"
                    "1. Ketuk nama server **AMBANIMESQD** di bagian paling atas daftar channel.\n"
                    "2. Geser layar sedikit ke bawah sampai ketemu tulisan **Show All Channels**.\n"
                    "3. Geser tombol di sebelahnya ke kanan sampai berwarna **biru**.\n\n"
                    "**💻 Kalau Pakai Discord di PC / Laptop:**\n"
                    "1. Klik nama server **AMBANIMESQD ^** di pojok kiri atas.\n"
                    "2. Pada menu yang muncul, centang kotak **Show All Channels** sampai berwarna **biru (☑️)**.\n\n"
                    "**✨ Langkah Tambahan (Biar Profil Makin Lengkap):**\n"
                    "• Buka menu **Channels & Roles** di bagian atas server untuk memilih minat kamu (*Anime, Editing, Gaming*, dll.).\n"
                    f"• Isi perkenalan singkat di {self.intro_mention} agar mendapat role resmi member & akses penuh."
                ),
                color=0xD4AF37,
            )

        elif choice == "music_voice":
            embed = discord.Embed(
                title="🎵 Cara Putar Lagu (Jockie Music) & Share Playlist",
                description=(
                    "Mau dengerin lagu bareng teman atau cari referensi playlist? Ikuti langkah mudah ini:\n\n"
                    "**1️⃣ Masuk ke Ruang Suara (Voice Channel) Dulu**\n"
                    "• Ketuk salah satu ruang voice seperti **🎵｜Music**, **🍿｜Nobar**, atau masuk ke **➕｜Create Voice** untuk membuat ruang voice sendiri.\n\n"
                    "**2️⃣ Putar Lagu Pakai Bot Jockie Music**\n"
                    "• Buka ruang chat khusus musik (atau ikon chat di pojok ruang voice), lalu ketik:\n"
                    "  • `m!play <judul lagu atau link>` → Memutar lagu / playlist\n"
                    "  • `m!skip` → Ganti ke lagu berikutnya\n"
                    "  • `m!pause` / `m!resume` → Jeda atau lanjutkan lagu\n"
                    "  • `m!queue` → Lihat daftar antrean lagu\n"
                    "  • `m!dc` → Mengeluarkan bot musik dari voice\n\n"
                    f"**3️⃣ Cari & Bagikan Playlist di {self.playlist_mention}**\n"
                    f"• **Bingung mau putar lagu apa?** Cek channel {self.playlist_mention} untuk melihat koleksi playlist milik member lain, lalu salin link-nya dan putar pakai `m!play <link playlist>`.\n"
                    f"• **Punya playlist favorit di Spotify / YouTube?** Bagikan link playlist kamu ke {self.playlist_mention} biar member lain bisa ikut dengerin! "
                    "⚠️ **Pastikan pengaturan playlist kamu Public (tidak di-Private)** supaya bisa dibuka dan diputar bersama."
                ),
                color=0x5865F2,
            )

        elif choice == "id_card":
            embed = discord.Embed(
                title="🪪 Cara Membuat ID Card (KTP AMBANIMESQD)",
                description=(
                    "Setiap member resmi punya Kartu Identitas digital yang tercetak otomatis dan tampil di website komunitas:\n\n"
                    f"1. Masuk ke channel {self.intro_mention}.\n"
                    "2. Ketuk tombol hijau bertuliskan **Isi Intro & Buat ID Card**.\n"
                    "3. Isi formulir singkat yang muncul di layar:\n"
                    "   • **Asal / Domisili** *(contoh: Karawang / Jakarta)*\n"
                    "   • **Gender** *(Pria / Wanita — otomatis memasang role gender)*\n"
                    "   • **Umur / Zodiak** *(contoh: 20 • Gemini)*\n"
                    "   • **Waifu / Husbu** *(contoh: Frieren / Gojo)*\n"
                    "   • **Anime Favorit, Hobi & Biodata**\n"
                    f"4. Tekan **Submit / Kirim**. Kartumu langsung terbit di {self.ktp_mention} dan tayang di **[Direktori Member Web]({MEMBER_WEB_URL})**!\n\n"
                    "💡 *Tips:* Ketik **`/ktp`** kapan saja untuk melihat kartumu lagi."
                ),
                color=0xD4AF37,
            )

        elif choice == "rank_sepuh":
            embed = discord.Embed(
                title="⚜️ Panduan Menjadi Wibu, Kreator, & Gamer Sepuh",
                description=(
                    "Semakin sering kamu ngobrol di chat atau nongkrong di voice, levelmu akan naik otomatis dan memunculkan **lencana gelar di sebelah namamu**:\n\n"
                    "**1️⃣ 3 Jalur Keaktifan**\n"
                    "• **🌸 Wibu:** Ngobrol di channel anime, obrolan umum, atau voice nobar.\n"
                    "• **🎬 Kreator:** Berbagi preset, mentahan, atau diskusi editing di kategori *Creator Studio*.\n"
                    "• **🎮 Gamer:** Mabar & bahas *Honor of Kings (HoK)* atau *MLBB* di kategori *Gaming*.\n"
                    "*(XP chat dihitung tiap 40 detik; XP voice masuk otomatis tiap 3 menit)*\n\n"
                    "**2️⃣ Urutan Pangkat dari Awal Sampai Sepuh**\n"
                    "• **Lv. 1 — Pemula** (`「🌸✦ Wibu Pemula」`)\n"
                    "• **Lv. 5 — Magang** (`「⛩️✦ Wibu Magang」`)\n"
                    "• **Lv. 10 — Senior** (`「💮❖ Wibu Senior」`) → 🎁 *Gratis promosi akun/karya di web!*\n"
                    "• **Lv. 20 — Suhu** (`「🏮❖ Wibu Suhu」`)\n"
                    "• **Lv. 35 — Sepuh** (`「⚜️🌸 Wibu Sepuh」`)\n\n"
                    "**3️⃣ Cara Mengatur Lencana di Samping Nama**\n"
                    "• Ketik **`/jalur`** untuk memilih lencana utama (*Wibu / Kreator / Gamer / All-Rounder*) supaya tidak berubah saat kamu mampir ke channel lain.\n"
                    f"• Info kenaikan level dicatat rapi di {self.level_mention}."
                ),
                color=0xD4AF37,
            )

        else:
            embed = discord.Embed(
                title="📜 Daftar Singkat Perintah Penting",
                description=(
                    "Cukup ketik tanda garis miring **`/`** di kolom chat untuk memakai perintah bot utama:\n\n"
                    "**🪪 Profil & Website**\n"
                    "• **`/ktp`** — Lihat Kartu Identitas (KTP) milikmu atau member lain.\n"
                    "• **`/web`** — Buka website resmi AMBANIMESQD & gudang bahan edit.\n\n"
                    "**⚜️ Level & Gelar Pangkat**\n"
                    "• **`/level`** — Cek progress XP Wibu, Kreator, dan Gamer milikmu.\n"
                    "• **`/jalur`** — Kunci gelar utama di samping namamu.\n"
                    "• **`/leaderboard`** — Lihat Top 10 member paling aktif di server.\n"
                    "• **`/toggle-badge`** — Sembunyikan atau munculkan tag gelar di namamu.\n\n"
                    "**🎵 Bot Musik (Jockie Music)**\n"
                    "• **`m!play <judul / link>`** — Putar lagu atau playlist di voice channel.\n\n"
                    "**📖 Bantuan**\n"
                    "• **`/help`** — Buka menu panduan ini kapan saja."
                ),
                color=0xD4AF37,
            )

        embed.set_footer(text="AMBANIMESQD • Ketuk menu dropdown di bawah untuk pindah panduan")
        await interaction.response.edit_message(embed=embed, view=self.view)


class HelpView(discord.ui.View):
    def __init__(self, intro_mention: str, ktp_mention: str, level_mention: str, playlist_mention: str):
        super().__init__(timeout=180)
        self.add_item(HelpCategorySelect(intro_mention, ktp_mention, level_mention, playlist_mention))
        self.add_item(discord.ui.Button(
            label="Website Resmi",
            emoji="🌐",
            style=discord.ButtonStyle.link,
            url=WEB_URL
        ))
        self.add_item(discord.ui.Button(
            label="Creator Vault",
            emoji="📁",
            style=discord.ButtonStyle.link,
            url=VAULT_WEB_URL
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
        r"^[\-\•\*\s]*(?:anime(?:\s*fav(?:orit|orite)?)?|fav(?:orit|orite)?(?:\s*anime)?|hobi|hobbi|hobby|hobbies|manga)\s*[:\-]?\s*",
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


# 4. Bersihkan emoji dari nama role & hapus tag pangkat/level sebelum cetak KTP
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
    """Ambil role kartu + role pangkat aktif untuk disimpan ke Supabase (Direktori Member Web)."""
    card_roles = [
        clean_role_name(r.name)
        for r in reversed(member.roles)
        if any(k in r.name.upper() for k in KARTU_KEYWORDS)
    ]
    level_roles = [
        clean_role_name(r.name)
        for r in reversed(member.roles)
        if re.search(
            r"(?:Wibu|Kreator|Creator|Gamer|Gaming|All-Rounder|Grand)\s+(?:Pemula|Magang|Senior|Suhu|Sepuh|Lv\.\s*\d+)",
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
    line_spacing_ratio: float = 1.28,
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


# 6. Gambar kapsul (pill badge) role di ruang luas bawah judul kotak Baris 1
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


# 7. Gambar 3 lencana Profesi & Level tepat mengisi 3 kapsul Baris 2
def draw_profession_levels(draw, wibu_lvl: int, creator_lvl: int, gaming_lvl: int, font):
    slots = [
        (896, f"WIBU LV. {wibu_lvl}", (56, 44, 24, 235), (216, 168, 90, 255), (245, 214, 146, 255)),
        (1016, f"KREATOR LV. {creator_lvl}", (56, 26, 36, 235), (235, 111, 146, 255), (250, 214, 224, 255)),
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


# 8. Render gambar ID Card AMBANIMESQD (1280x720 HD JPEG Ringan & Tajam)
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
    font_level = ImageFont.truetype("assets/Poppins-Bold.ttf", 12)

    ivory = (244, 239, 230, 255)
    soft_gray = (195, 188, 178, 255)

    # --- A. Foto Profil (Avatar) Bulat Presisi Penuh di Dalam Bingkai Cermin ---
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

    # --- B. ID Discord di Kiri Atas ---
    draw.text((344, 102), str(member.id), font=font_id, fill=soft_gray)

    # --- C. Panel Kiri (Nama, Username, Asal, Member Sejak, Gender) ---
    display_name = clean_display_name(member.display_name, member.name)
    draw_single_line_fit(draw, display_name, 228, 417, 280, "assets/Poppins-Bold.ttf", 26, 19, ivory, anchor="mm")
    draw_single_line_fit(draw, f"@{member.name}", 228, 445, 280, "assets/Poppins-Regular.ttf", 17, 13, soft_gray, anchor="mm")

    joined_str = member.joined_at.strftime("%d %b %Y") if member.joined_at else datetime.now().strftime("%d %b %Y")
    draw_single_line_fit(draw, asal.strip(), 90, 500, 280, "assets/Poppins-Bold.ttf", 19, 14, ivory)
    draw.text((90, 553), joined_str, font=ImageFont.truetype("assets/Poppins-Bold.ttf", 19), fill=ivory)
    draw_single_line_fit(draw, gender.strip(), 90, 608, 280, "assets/Poppins-Bold.ttf", 19, 14, ivory)

    # --- D. Pisahkan teks Anime & Hobi vs Biodata Intro ---
    anime_hobby_lines, bio_lines = parse_intro_fields(biodata)

    # --- E. Baris 1: Kotak Role Kartu (kiri) & Kotak Anime & Hobby (kanan) ---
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

    # --- F. Baris 2: Kotak Profesi & Level (Wibu, Kreator, Gamer) ---
    draw_profession_levels(draw, wibu_lvl, creator_lvl, gaming_lvl, font_level)

    # --- G. Baris 3: Kotak Biodata Intro (Rapi di antara garis judul & ukiran bawah) ---
    bio_text = " ".join(bio_lines) if bio_lines else "Member resmi AMBANIMESQD."
    bio_color = ivory if bio_lines else soft_gray
    draw_single_line_fit(
        draw,
        bio_text,
        x=442,
        y=454,
        max_width=750,
        font_path="assets/Poppins-Regular.ttf",
        start_size=16,
        min_size=12,
        fill=bio_color,
    )

    # --- H. Baris 4: 3 Kotak Bawah (Sejajar rata kiri dengan judul masing-masing) ---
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

        activity = discord.CustomActivity(name="•/help •/ktp •/level •/jalur •ambanimesqd.dpdns.org")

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


@bot.tree.command(name="help", description="Panduan lengkap untuk member baru (Buka Channel, Musik, ID Card, & Pangkat)")
async def help_command(interaction: discord.Interaction):
    intro_ch = interaction.guild.get_channel(INTRO_CHANNEL_ID) if interaction.guild else None
    ktp_ch = interaction.guild.get_channel(KTP_CHANNEL_ID) if interaction.guild else None
    level_ch = interaction.guild.get_channel(LEVEL_CHANNEL_ID) if interaction.guild else None
    playlist_ch = interaction.guild.get_channel(MUSIC_PLAYLIST_CHANNEL_ID) if interaction.guild else None

    intro_mention = intro_ch.mention if intro_ch else "#intro"
    ktp_mention = ktp_ch.mention if ktp_ch else "#id-card"
    level_mention = level_ch.mention if level_ch else "#level"
    playlist_mention = playlist_ch.mention if playlist_ch else f"<#{MUSIC_PLAYLIST_CHANNEL_ID}>"

    embed = discord.Embed(
        title="📖 Pusat Panduan Member — AMBANIMESQD",
        description=(
            "Selamat datang di **AMBANIMESQD**! Baru pertama kali pegang Discord? Tenang, "
            "cukup ketuk kotak pilihan di bawah ini untuk membaca panduan singkat langkah demi langkah:\n\n"
            "• 🔓 **1. Cara Munculkan Semua Channel (HP & PC)**\n"
            "• 🎵 **2. Cara Putar Lagu (`m!play`) & Share Playlist**\n"
            "• 🪪 **3. Cara Bikin ID Card (KTP) & Web**\n"
            "• ⚜️ **4. Panduan Jadi Wibu, Kreator & Gamer Sepuh**\n"
            "• 📜 **5. Daftar Singkat Perintah Bot**"
        ),
        color=0xD4AF37,
    )
    embed.set_footer(text="AMBANIMESQD • Est. 08-02-25 • Ketuk menu di bawah untuk mulai")

    view = HelpView(intro_mention, ktp_mention, level_mention, playlist_mention)
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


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