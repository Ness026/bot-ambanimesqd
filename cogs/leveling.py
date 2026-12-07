import random
import re
import sqlite3
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

try:
    from utils.database import sync_member_profile
except ImportError:
    sync_member_profile = None

DB_PATH = "database.db"

# Cooldown XP chat per user (detik) di RAM agar SQLite sangat ringan di 1 vCPU
XP_COOLDOWN = 40
_user_cooldowns: dict[int, float] = {}

# Interval pemberian XP saat nongkrong di Voice Channel (menit)
VOICE_XP_INTERVAL_MINUTES = 3

# Tingkatan level & nama gelar pangkat (dari rendah ke tinggi)
RANK_TIERS = [
    (35, "Sepuh"),
    (20, "Suhu"),
    (10, "Senior"),
    (5, "Magang"),
    (1, "Pemula"),
]
ALL_TIER_NAMES = [title for _, title in RANK_TIERS]

# Kata kunci role kartu untuk sinkronisasi ke direktori website
KARTU_KEYWORDS = ["KING", "QUEEN", "JACK", "SPADE", "DIAMOND", "HEART", "CLUB"]

TRACK_META = {
    "wibu": {
        "label": "Wibu",
        "role_prefix": "Wibu",
        "legacy_label": "Wibu",
        "emoji": "🌸",
        "color": discord.Color.from_rgb(216, 168, 90),
    },
    "creator": {
        "label": "Kreator",
        "role_prefix": "Kreator",
        "legacy_label": "Creator",
        "emoji": "🎬",
        "color": discord.Color.from_rgb(235, 111, 146),
    },
    "gaming": {
        "label": "Gamer",
        "role_prefix": "Gamer",
        "legacy_label": "Gaming",
        "emoji": "🎮",
        "color": discord.Color.from_rgb(88, 101, 242),
    },
}


def get_rank_tier(level: int) -> tuple[int, str]:
    """Mengembalikan (level_minimal_tier, nama_pangkat) berdasarkan level saat ini."""
    for min_lvl, title in RANK_TIERS:
        if level >= min_lvl:
            return min_lvl, title
    return 1, "Pemula"


def get_full_rank_name(track: str, level: int) -> str:
    """Contoh: 'Wibu Pemula', 'Kreator Magang', 'Gamer Sepuh'."""
    _, title = get_rank_tier(level)
    return f"{TRACK_META[track]['role_prefix']} {title}"


def init_leveling_db():
    """Hapus tabel bekas fitur surat & buat tabel level 3 kategori di database.db."""
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DROP TABLE IF EXISTS pending_letters")
        conn.execute("DROP TABLE IF EXISTS letter_cooldowns")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_levels (
                user_id INTEGER PRIMARY KEY,
                wibu_xp INTEGER DEFAULT 0,
                wibu_lvl INTEGER DEFAULT 1,
                creator_xp INTEGER DEFAULT 0,
                creator_lvl INTEGER DEFAULT 1,
                gaming_xp INTEGER DEFAULT 0,
                gaming_lvl INTEGER DEFAULT 1,
                show_nick INTEGER DEFAULT 1
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS channel_tracks (
                target_id INTEGER PRIMARY KEY,
                track TEXT NOT NULL
            )
            """
        )


def xp_for_next_level(level: int) -> int:
    """Rumus XP per level (Lv 1 = 80 XP, Lv 2 = 160 XP, dst. agar awal terasa cepat naik)."""
    return level * 80


def make_progress_bar(current_xp: int, needed_xp: int, length: int = 10) -> str:
    ratio = min(max(current_xp / max(needed_xp, 1), 0.0), 1.0)
    filled = int(round(ratio * length))
    return "▰" * filled + "▱" * (length - filled)


def get_user_stats(user_id: int) -> dict:
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.execute(
            """
            SELECT wibu_xp, wibu_lvl, creator_xp, creator_lvl, gaming_xp, gaming_lvl, show_nick
            FROM user_levels WHERE user_id = ?
            """,
            (user_id,),
        )
        row = cur.fetchone()
        if not row:
            conn.execute("INSERT OR IGNORE INTO user_levels (user_id) VALUES (?)", (user_id,))
            return {
                "wibu_xp": 0, "wibu_lvl": 1,
                "creator_xp": 0, "creator_lvl": 1,
                "gaming_xp": 0, "gaming_lvl": 1,
                "show_nick": 1,
            }
        return {
            "wibu_xp": row[0], "wibu_lvl": row[1],
            "creator_xp": row[2], "creator_lvl": row[3],
            "gaming_xp": row[4], "gaming_lvl": row[5],
            "show_nick": row[6],
        }


def detect_channel_track(channel: discord.abc.GuildChannel) -> str:
    """Menentukan kategori XP berdasarkan setting admin atau nama text/voice channel otomatis."""
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.execute("SELECT track FROM channel_tracks WHERE target_id = ?", (channel.id,))
        row = cur.fetchone()
        if row:
            return row[0]

        if getattr(channel, "category_id", None):
            cur = conn.execute("SELECT track FROM channel_tracks WHERE target_id = ?", (channel.category_id,))
            row = cur.fetchone()
            if row:
                return row[0]

    name = channel.name.lower()
    if any(k in name for k in ("game", "gaming", "hok", "mlbb", "mabar", "rank", "ff", "push")):
        return "gaming"
    if any(k in name for k in ("edit", "creator", "kreator", "preset", "vault", "karya", "amv", "jj", "showcase", "mentahan", "twixtor")):
        return "creator"
    return "wibu"


def get_highest_track(stats: dict) -> tuple[str, int]:
    """Mencari kategori dengan level tertinggi untuk dipajang di sebelah username."""
    candidates = [
        ("creator", stats["creator_lvl"], stats["creator_xp"]),
        ("gaming", stats["gaming_lvl"], stats["gaming_xp"]),
        ("wibu", stats["wibu_lvl"], stats["wibu_xp"]),
    ]
    candidates.sort(key=lambda x: (x[1], x[2]), reverse=True)
    return candidates[0][0], candidates[0][1]


def strip_existing_tag(display_name: str) -> str:
    """Menghapus tag lama '[🌸 Lv.1]' maupun '[🌸 Wibu Pemula]' sebelum memasang tag baru."""
    return re.sub(
        r"\s*\[(?:Wibu|Creator|Kreator|Gaming|Gamer|🌸|🎬|🎮)\s+(?:Lv\.\d+|(?:Wibu|Kreator|Creator|Gamer|Gaming)\s+(?:Pemula|Magang|Senior|Suhu|Sepuh))\]$",
        "",
        display_name,
        flags=re.IGNORECASE,
    ).strip()


def build_tagged_nickname(member: discord.Member, stats: dict) -> str:
    """Menyusun format nama tampilan 'Nama [🌸 Wibu Pemula]' (maksimal 32 karakter)."""
    top_track, top_lvl = get_highest_track(stats)
    top_emoji = TRACK_META[top_track]["emoji"]
    rank_name = get_full_rank_name(top_track, top_lvl)
    tag = f" [{top_emoji} {rank_name}]"
    base_name = strip_existing_tag(member.display_name)
    max_base_len = 32 - len(tag)
    trimmed_base = base_name[:max_base_len].strip() or member.name[:max_base_len]
    return f"{trimmed_base}{tag}"


def clean_role_for_web(name: str) -> str:
    cleaned = re.sub(r"[^\x20-\x7E]+", "", name)
    cleaned = cleaned.replace("•", "").strip(" -•|")
    return cleaned if cleaned else name.strip()


def collect_web_roles(member: discord.Member) -> list[str]:
    """Ambil role kartu + role pangkat aktif untuk disinkronkan ke direktori member website."""
    card_roles = [
        clean_role_for_web(r.name)
        for r in reversed(member.roles)
        if any(k in r.name.upper() for k in KARTU_KEYWORDS)
    ]
    rank_roles = [
        clean_role_for_web(r.name)
        for r in reversed(member.roles)
        if re.search(
            r"(?:Wibu|Kreator|Creator|Gamer|Gaming)\s+(?:Pemula|Magang|Senior|Suhu|Sepuh|Lv\.\s*\d+)",
            r.name,
            re.IGNORECASE,
        )
    ]
    combined = []
    for item in card_roles + rank_roles:
        if item and item not in combined:
            combined.append(item)
    return combined


async def sync_to_website_directory(member: discord.Member):
    """Perbarui profil & role member di Supabase agar direktori website selalu sinkron."""
    if sync_member_profile is None:
        return
    try:
        refreshed = member.guild.get_member(member.id) or member
        await sync_member_profile(refreshed, collect_web_roles(refreshed))
    except Exception:
        pass


async def update_member_badge_and_role(member: discord.Member, track: str, new_level: int, stats: dict) -> tuple[bool, str]:
    """Memperbarui tag pangkat di sebelah nickname, memasang role pangkat (Pemula -> Sepuh), & sinkron ke web."""
    nick_updated = True
    new_nick = build_tagged_nickname(member, stats)

    # 1. Update Nickname untuk member selain Server Owner (Discord melarang bot mengubah nick Owner)
    if stats.get("show_nick", 1) == 1 and member.display_name != new_nick:
        if member.id == member.guild.owner_id:
            nick_updated = False
        else:
            try:
                await member.edit(nick=new_nick, reason="Auto-update Rank Badge")
            except Exception:
                nick_updated = False

    # 2. Pasang Role Pangkat sesuai level: contoh "🌸 Wibu Pemula", "🎬 Kreator Magang", "🎮 Gamer Sepuh"
    meta = TRACK_META[track]
    role_prefix = meta["role_prefix"]
    legacy_label = meta["legacy_label"]
    track_emoji = meta["emoji"]
    full_rank = get_full_rank_name(track, new_level)
    target_role_name = f"{track_emoji} {full_rank}"

    target_role = discord.utils.get(member.guild.roles, name=target_role_name)
    if not target_role:
        try:
            target_role = await member.guild.create_role(
                name=target_role_name,
                color=meta["color"],
                reason="Auto-create AMBANIMESQD Rank Tier Role",
            )
        except Exception:
            target_role = None

    if target_role:
        valid_tier_names = {f"{track_emoji} {role_prefix} {t}" for t in ALL_TIER_NAMES}
        old_roles = [
            r for r in member.roles
            if r.id != target_role.id and (
                r.name in valid_tier_names
                or f"{legacy_label} Lv. " in r.name
                or f"{role_prefix} Lv. " in r.name
            )
        ]
        try:
            if old_roles:
                await member.remove_roles(*old_roles, reason="Naik tingkat pangkat role")
            if target_role not in member.roles:
                await member.add_roles(target_role, reason="Mencapai pangkat level baru")
        except Exception:
            pass

    # 3. Sinkronkan perubahan nickname & role ke Supabase (Direktori Member Web)
    await sync_to_website_directory(member)
    return nick_updated, new_nick


async def grant_xp_to_member(
    member: discord.Member,
    track: str,
    xp_gain: int,
    notify_channel: discord.abc.Messageable | None = None,
    source_label: str = "chat",
):
    """Menambahkan XP ke member (dari chat maupun voice), cek naik level/pangkat, & kirim notifikasi."""
    stats = get_user_stats(member.id)
    xp_col = f"{track}_xp"
    lvl_col = f"{track}_lvl"

    old_lvl = stats[lvl_col]
    _, old_tier_title = get_rank_tier(old_lvl)

    current_xp = stats[xp_col] + xp_gain
    current_lvl = old_lvl
    leveled_up = False

    while current_xp >= xp_for_next_level(current_lvl):
        current_xp -= xp_for_next_level(current_lvl)
        current_lvl += 1
        leveled_up = True

    stats[xp_col] = current_xp
    stats[lvl_col] = current_lvl

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            f"UPDATE user_levels SET {xp_col} = ?, {lvl_col} = ? WHERE user_id = ?",
            (current_xp, current_lvl, member.id),
        )

    meta = TRACK_META[track]
    expected_role_name = f"{meta['emoji']} {get_full_rank_name(track, current_lvl)}"
    has_expected_role = any(r.name == expected_role_name for r in member.roles)

    top_track, top_lvl = get_highest_track(stats)
    expected_tag = f"[{TRACK_META[top_track]['emoji']} {get_full_rank_name(top_track, top_lvl)}]"
    is_owner = member.id == member.guild.owner_id
    need_nick_sync = (
        not is_owner
        and stats["show_nick"] == 1
        and not member.display_name.endswith(expected_tag)
    )

    nick_updated = True
    new_nick = build_tagged_nickname(member, stats)
    if leveled_up or need_nick_sync or not has_expected_role:
        nick_updated, new_nick = await update_member_badge_and_role(member, track, current_lvl, stats)

    if leveled_up and notify_channel is not None:
        _, new_tier_title = get_rank_tier(current_lvl)
        promoted_tier = new_tier_title != old_tier_title
        via_text = "aktif di voice channel" if source_label == "voice" else "aktif mengobrol"

        desc = (
            f"{meta['emoji']} **LEVEL UP!** {member.mention} naik ke "
            f"**{meta['label']} Lv. {current_lvl}** (`{expected_role_name}`) karena {via_text}!"
        )
        if promoted_tier:
            desc += f"\n🎖️ **NAIK PANGKAT!** Selamat menyandang gelar baru **{expected_role_name}**!"
            if current_lvl >= 10 and old_lvl < 10:
                desc += "\n🌐 **Benefit Terbuka:** Kamu sekarang berhak **promosi gratis di website resmi AMBANIMESQD**!"
        else:
            desc += "\nTerus aktif di chat & voice untuk naik pangkat berikutnya!"

        if not nick_updated and stats["show_nick"] == 1:
            desc += f"\n\n👑 *Khusus Server Owner, salin nickname barumu:* `{new_nick}`"

        embed = discord.Embed(description=desc, color=meta["color"])
        try:
            await notify_channel.send(embed=embed, delete_after=22)
        except Exception:
            pass


class LevelingCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        init_leveling_db()

    async def cog_load(self):
        self.voice_xp_loop.start()

    async def cog_unload(self):
        self.voice_xp_loop.cancel()

    @tasks.loop(minutes=VOICE_XP_INTERVAL_MINUTES)
    async def voice_xp_loop(self):
        """Memberikan XP otomatis setiap 3 menit bagi member yang aktif nongkrong di Voice Channel."""
        for guild in self.bot.guilds:
            afk_channel_id = guild.afk_channel.id if guild.afk_channel else None

            for vc in guild.voice_channels:
                if afk_channel_id and vc.id == afk_channel_id:
                    continue

                human_members = [m for m in vc.members if not m.bot]
                if len(human_members) < 2:
                    continue

                active_listeners = [
                    m for m in human_members
                    if m.voice and not (m.voice.deaf or m.voice.self_deaf)
                ]
                if len(active_listeners) < 2:
                    continue

                track = detect_channel_track(vc)
                for member in active_listeners:
                    try:
                        xp_gain = random.randint(15, 25)
                        await grant_xp_to_member(
                            member,
                            track=track,
                            xp_gain=xp_gain,
                            notify_channel=vc,
                            source_label="voice",
                        )
                    except Exception:
                        pass

    @voice_xp_loop.before_loop
    async def before_voice_xp_loop(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild:
            return
        if message.content.startswith("!"):
            return

        now = time.time()
        last_time = _user_cooldowns.get(message.author.id, 0)
        if now - last_time < XP_COOLDOWN:
            return
        _user_cooldowns[message.author.id] = now

        track = detect_channel_track(message.channel)
        xp_gain = random.randint(15, 25)
        await grant_xp_to_member(
            message.author,
            track=track,
            xp_gain=xp_gain,
            notify_channel=message.channel,
            source_label="chat",
        )

    @app_commands.command(name="level", description="Cek level & pangkat Wibu, Kreator, dan Gamer kamu atau member lain")
    @app_commands.describe(member="Pilih member yang ingin dicek (kosongkan untuk cek diri sendiri)")
    async def check_level(self, interaction: discord.Interaction, member: discord.Member | None = None):
        target = member or interaction.user
        stats = get_user_stats(target.id)
        top_track, top_lvl = get_highest_track(stats)
        top_rank = get_full_rank_name(top_track, top_lvl)

        embed = discord.Embed(
            title=f"📊 Kartu Aktivitas — {strip_existing_tag(target.display_name)}",
            description=f"Gelar Utama: **{TRACK_META[top_track]['emoji']} {top_rank} (Lv. {top_lvl})**",
            color=TRACK_META[top_track]["color"],
        )
        embed.set_thumbnail(url=target.display_avatar.url)

        for key in ("wibu", "creator", "gaming"):
            meta = TRACK_META[key]
            lvl = stats[f"{key}_lvl"]
            xp = stats[f"{key}_xp"]
            needed = xp_for_next_level(lvl)
            bar = make_progress_bar(xp, needed)
            rank_name = get_full_rank_name(key, lvl)
            embed.add_field(
                name=f"{meta['emoji']} {rank_name} — Lv. {lvl}",
                value=f"`{bar}` **{xp}/{needed} XP**",
                inline=False,
            )

        embed.set_footer(text="Pemula (Lv.1) • Magang (Lv.5) • Senior (Lv.10) • Suhu (Lv.20) • Sepuh (Lv.35)")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="leaderboard", description="Lihat peringkat member paling aktif di AMBANIMESQD")
    @app_commands.describe(kategori="Pilih kategori peringkat")
    @app_commands.choices(
        kategori=[
            app_commands.Choice(name="🌸 Wibu (Anime)", value="wibu"),
            app_commands.Choice(name="🎬 Kreator (Editing)", value="creator"),
            app_commands.Choice(name="🎮 Gamer (HoK / MLBB)", value="gaming"),
        ]
    )
    async def leaderboard(self, interaction: discord.Interaction, kategori: str = "wibu"):
        meta = TRACK_META[kategori]
        lvl_col = f"{kategori}_lvl"
        xp_col = f"{kategori}_xp"

        with sqlite3.connect(DB_PATH) as conn:
            cur = conn.execute(
                f"SELECT user_id, {lvl_col}, {xp_col} FROM user_levels ORDER BY {lvl_col} DESC, {xp_col} DESC LIMIT 10"
            )
            rows = cur.fetchall()

        if not rows:
            return await interaction.response.send_message("Belum ada data aktivitas tercatat.", ephemeral=True)

        lines = []
        medals = ["🥇", "🥈", "🥉"]
        for idx, (uid, lvl, xp) in enumerate(rows, start=1):
            prefix = medals[idx - 1] if idx <= 3 else f"`#{idx}`"
            member = interaction.guild.get_member(uid)
            name = strip_existing_tag(member.display_name) if member else f"User ({uid})"
            rank_name = get_full_rank_name(kategori, lvl)
            lines.append(f"{prefix} **{name}** — *{rank_name}* • Lv. **{lvl}** (`{xp} XP`)")

        embed = discord.Embed(
            title=f"{meta['emoji']} Top 10 {meta['label']} — AMBANIMESQD",
            description="\n".join(lines),
            color=meta["color"],
        )
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="toggle-badge", description="Tampilkan atau sembunyikan tag pangkat di sebelah namamu")
    async def toggle_badge(self, interaction: discord.Interaction):
        stats = get_user_stats(interaction.user.id)
        new_val = 0 if stats["show_nick"] == 1 else 1
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("UPDATE user_levels SET show_nick = ? WHERE user_id = ?", (new_val, interaction.user.id))

        is_owner = interaction.guild is not None and interaction.user.id == interaction.guild.owner_id

        if new_val == 0:
            clean = strip_existing_tag(interaction.user.display_name)
            if is_owner:
                return await interaction.response.send_message(
                    f"🔕 Tag pangkat dinonaktifkan. Khusus Server Owner, hapus tag secara manual menjadi: `{clean}`",
                    ephemeral=True,
                )
            try:
                await interaction.user.edit(nick=clean, reason="Member menonaktifkan tag pangkat")
                await sync_to_website_directory(interaction.user)
                return await interaction.response.send_message("🔕 Tag pangkat di sebelah namamu disembunyikan.", ephemeral=True)
            except Exception:
                return await interaction.response.send_message(
                    f"🔕 Tag pangkat dinonaktifkan. Ubah nickname secara manual menjadi: `{clean}`",
                    ephemeral=True,
                )

        stats["show_nick"] = 1
        top_track, top_lvl = get_highest_track(stats)
        nick_updated, new_nick = await update_member_badge_and_role(interaction.user, top_track, top_lvl, stats)
        if nick_updated:
            await interaction.response.send_message("🔔 Tag pangkat di sebelah namamu diaktifkan kembali!", ephemeral=True)
        else:
            await interaction.response.send_message(
                f"🔔 Tag pangkat diaktifkan! Khusus Server Owner, salin nickname ini ke profil servermu: `{new_nick}`",
                ephemeral=True,
            )

    @app_commands.command(name="set-channel-xp", description="[Admin] Atur kategori XP untuk text atau voice channel")
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(
        kategori="Pilih jenis XP yang didapat saat aktif di channel tersebut",
        channel="Pilih text/voice channel (kosongkan untuk channel tempat kamu mengetik perintah)",
    )
    @app_commands.choices(
        kategori=[
            app_commands.Choice(name="🌸 Wibu (Anime)", value="wibu"),
            app_commands.Choice(name="🎬 Kreator (Editing)", value="creator"),
            app_commands.Choice(name="🎮 Gamer (HoK / MLBB)", value="gaming"),
        ]
    )
    async def set_channel_xp(
        self,
        interaction: discord.Interaction,
        kategori: str,
        channel: discord.TextChannel | discord.VoiceChannel | None = None,
    ):
        target_ch = channel or interaction.channel
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute(
                "INSERT INTO channel_tracks (target_id, track) VALUES (?, ?) ON CONFLICT(target_id) DO UPDATE SET track = excluded.track",
                (target_ch.id, kategori),
            )
        meta = TRACK_META[kategori]
        await interaction.response.send_message(
            f"✅ Channel {target_ch.mention} sekarang memberikan **{meta['emoji']} {meta['label']} XP**!",
            ephemeral=True,
        )

    @app_commands.command(name="tambah-xp", description="[Admin] Beri bonus XP ke member aktif atau pemenang event")
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(member="Member penerima XP", kategori="Kategori XP", jumlah="Jumlah XP (contoh: 100)")
    @app_commands.choices(
        kategori=[
            app_commands.Choice(name="🌸 Wibu (Anime)", value="wibu"),
            app_commands.Choice(name="🎬 Kreator (Editing)", value="creator"),
            app_commands.Choice(name="🎮 Gamer (HoK / MLBB)", value="gaming"),
        ]
    )
    async def tambah_xp(self, interaction: discord.Interaction, member: discord.Member, kategori: str, jumlah: int):
        stats = get_user_stats(member.id)
        xp_col = f"{kategori}_xp"
        lvl_col = f"{kategori}_lvl"

        current_xp = max(0, stats[xp_col] + jumlah)
        current_lvl = stats[lvl_col]

        while current_xp >= xp_for_next_level(current_lvl):
            current_xp -= xp_for_next_level(current_lvl)
            current_lvl += 1

        stats[xp_col] = current_xp
        stats[lvl_col] = current_lvl

        with sqlite3.connect(DB_PATH) as conn:
            conn.execute(
                f"UPDATE user_levels SET {xp_col} = ?, {lvl_col} = ? WHERE user_id = ?",
                (current_xp, current_lvl, member.id),
            )

        await update_member_badge_and_role(member, kategori, current_lvl, stats)
        meta = TRACK_META[kategori]
        rank_name = get_full_rank_name(kategori, current_lvl)
        await interaction.response.send_message(
            f"✅ Berhasil menambahkan **{jumlah} XP** ke {member.mention} (Sekarang **{meta['emoji']} {rank_name} • Lv. {current_lvl}**).",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(LevelingCog(bot))