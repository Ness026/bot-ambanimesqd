import os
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

# Channel khusus log & notifikasi Level Up / Naik Pangkat
LEVEL_CHANNEL_ID = int(os.getenv("LEVEL_CHANNEL_ID", "1579400506525089924").strip() or "1579400506525089924")

# Cooldown XP chat per user (detik) di RAM agar SQLite super ringan di 1 vCPU
XP_COOLDOWN = 40
_user_cooldowns: dict[int, float] = {}

# Cache RAM untuk mengurangi pembacaan disk SQLite di Bot-Hosting
_channel_track_cache: dict[int, str] = {}
_stats_cache: dict[int, dict] = {}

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

# Emote & ornamen mewah yang berevolusi sesuai tingkatan pangkat (100% ringan di Bot-Hosting)
TIER_STYLES = {
    "wibu": {
        "Pemula": ("🌸", "✦", "Wibu Pemula"),
        "Magang": ("⛩️", "✦", "Wibu Magang"),
        "Senior": ("💮", "❖", "Wibu Senior"),
        "Suhu": ("🏮", "❖", "Wibu Suhu"),
        "Sepuh": ("⚜️🌸", "", "Wibu Sepuh"),
    },
    "creator": {
        "Pemula": ("🎬", "✦", "Kreator Pemula"),
        "Magang": ("🎞️", "✦", "Kreator Magang"),
        "Senior": ("✨", "❖", "Kreator Senior"),
        "Suhu": ("💎", "❖", "Kreator Suhu"),
        "Sepuh": ("⚜️🎬", "", "Kreator Sepuh"),
    },
    "gaming": {
        "Pemula": ("🎮", "✦", "Gamer Pemula"),
        "Magang": ("⚔️", "✦", "Gamer Magang"),
        "Senior": ("🛡️", "❖", "Gamer Senior"),
        "Suhu": ("🔥", "❖", "Gamer Suhu"),
        "Sepuh": ("⚜️🎮", "", "Gamer Sepuh"),
    },
    "allrounder": {
        "Pemula": ("👑", "✦", "All-Rounder"),
        "Magang": ("♠️", "✦", "All-Rounder"),
        "Senior": ("💎", "❖", "All-Rounder"),
        "Suhu": ("🏆", "❖", "All-Rounder"),
        "Sepuh": ("⚜️👑", "", "Grand Sepuh"),
    },
}

# Kata kunci role kartu untuk sinkronisasi ke direktori website
KARTU_KEYWORDS = ["KING", "QUEEN", "JACK", "SPADE", "DIAMOND", "HEART", "CLUB"]

TRACK_META = {
    "wibu": {
        "label": "Wibu",
        "role_prefix": "Wibu",
        "emoji": "🌸",
        "color": discord.Color.from_rgb(216, 168, 90),
    },
    "creator": {
        "label": "Kreator",
        "role_prefix": "Kreator",
        "emoji": "🎬",
        "color": discord.Color.from_rgb(235, 111, 146),
    },
    "gaming": {
        "label": "Gamer",
        "role_prefix": "Gamer",
        "emoji": "🎮",
        "color": discord.Color.from_rgb(88, 101, 242),
    },
    "allrounder": {
        "label": "All-Rounder",
        "role_prefix": "All-Rounder",
        "emoji": "👑",
        "color": discord.Color.from_rgb(212, 175, 55),
    },
}

CORE_TRACKS = ("wibu", "creator", "gaming")

RANK_TAG_PATTERN = re.compile(
    r"\s*(?:\[[^\]]*(?:Wibu|Creator|Kreator|Gaming|Gamer|All-Rounder|Lv\.\d+)[^\]]*\]|「[^」]*」)$",
    re.IGNORECASE,
)


def get_rank_tier(level: int) -> tuple[int, str]:
    """Mengembalikan (level_minimal_tier, nama_pangkat) berdasarkan level saat ini."""
    for min_lvl, title in RANK_TIERS:
        if level >= min_lvl:
            return min_lvl, title
    return 1, "Pemula"


def get_full_rank_name(track: str, level: int) -> str:
    """Contoh: 'Wibu Pemula', 'Kreator Magang', 'Gamer Sepuh', 'All-Rounder Senior'."""
    _, title = get_rank_tier(level)
    return f"{TRACK_META[track]['role_prefix']} {title}"


def get_luxury_badge_parts(track: str, level: int) -> tuple[str, str]:
    """
    Mengembalikan (tag_nickname_mewah, nama_role_mewah):
    - Tag nickname: '「🌸✦ Wibu Pemula」' / '「⚜️🎬 Kreator Sepuh」'
    - Nama role:    '🌸 ✦ Wibu Pemula' / '⚜️ 🎬 Kreator Sepuh'
    """
    _, title = get_rank_tier(level)
    emblem, ornament, label = TIER_STYLES[track][title]
    if ornament:
        nick_tag = f"「{emblem}{ornament} {label}」"
        role_name = f"{emblem} {ornament} {label}"
    else:
        nick_tag = f"「{emblem} {label}」"
        role_name = f"{emblem} {label}"
    return nick_tag, role_name


def xp_for_next_level(level: int) -> int:
    """Rumus XP per level (Lv 1 = 80 XP, Lv 2 = 160 XP, dst. agar awal terasa cepat naik)."""
    return level * 80


def make_progress_bar(current_xp: int, needed_xp: int, length: int = 10) -> str:
    ratio = min(max(current_xp / max(needed_xp, 1), 0.0), 1.0)
    filled = int(round(ratio * length))
    return "▰" * filled + "▱" * (length - filled)


def strip_existing_tag(display_name: str) -> str:
    """Menghapus tag lama '[🌸 Lv.1]' maupun tag mewah '「🎬✦ Kreator Pemula」' sebelum memasang tag baru."""
    return RANK_TAG_PATTERN.sub("", display_name).strip()


def build_tagged_nickname(member: discord.Member, primary_track: str, primary_lvl: int) -> str:
    """Menyusun format nama tampilan 'Nama 「🎬✦ Kreator Pemula」' (maksimal 32 karakter)."""
    nick_tag, _ = get_luxury_badge_parts(primary_track, primary_lvl)
    tag = f" {nick_tag}"
    base_name = strip_existing_tag(member.display_name)
    max_base_len = 32 - len(tag)
    trimmed_base = base_name[:max_base_len].strip() or member.name[:max_base_len]
    return f"{trimmed_base}{tag}"


def clean_role_for_web(name: str) -> str:
    cleaned = re.sub(r"[^\x20-\x7E]+", "", name)
    cleaned = cleaned.replace("•", "").strip(" -•|")
    return cleaned if cleaned else name.strip()


def collect_web_roles(member: discord.Member) -> list[str]:
    """Ambil role kartu + 1 role pangkat aktif untuk disinkronkan ke direktori member website."""
    card_roles = [
        clean_role_for_web(r.name)
        for r in reversed(member.roles)
        if any(k in r.name.upper() for k in KARTU_KEYWORDS)
    ]
    rank_roles = [
        clean_role_for_web(r.name)
        for r in reversed(member.roles)
        if re.search(
            r"(?:Wibu|Kreator|Creator|Gamer|Gaming|All-Rounder|Grand)\s+(?:Pemula|Magang|Senior|Suhu|Sepuh|Lv\.\s*\d+)",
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


def get_all_rank_role_names() -> set[str]:
    """Semua variasi nama role pangkat (format baru mewah maupun format lama) untuk pembersihan otomatis."""
    names = set()
    for track_key, meta in TRACK_META.items():
        for tier in ALL_TIER_NAMES:
            names.add(f"{meta['emoji']} {meta['role_prefix']} {tier}")
            emblem, ornament, label = TIER_STYLES[track_key][tier]
            if ornament:
                names.add(f"{emblem} {ornament} {label}")
            else:
                names.add(f"{emblem} {label}")
    return names


class LevelingCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = sqlite3.connect(DB_PATH, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL;")
        self.db.execute("PRAGMA synchronous=NORMAL;")
        self.db.execute("PRAGMA temp_store=MEMORY;")
        self._init_db()

    def _init_db(self):
        with self.db:
            self.db.execute("DROP TABLE IF EXISTS pending_letters")
            self.db.execute("DROP TABLE IF EXISTS letter_cooldowns")
            self.db.execute(
                """
                CREATE TABLE IF NOT EXISTS user_levels (
                    user_id INTEGER PRIMARY KEY,
                    wibu_xp INTEGER DEFAULT 0,
                    wibu_lvl INTEGER DEFAULT 1,
                    creator_xp INTEGER DEFAULT 0,
                    creator_lvl INTEGER DEFAULT 1,
                    gaming_xp INTEGER DEFAULT 0,
                    gaming_lvl INTEGER DEFAULT 1,
                    show_nick INTEGER DEFAULT 1,
                    main_track TEXT DEFAULT 'auto'
                )
                """
            )
            cols = [row[1] for row in self.db.execute("PRAGMA table_info(user_levels)").fetchall()]
            if "main_track" not in cols:
                self.db.execute("ALTER TABLE user_levels ADD COLUMN main_track TEXT DEFAULT 'auto'")

            self.db.execute(
                """
                CREATE TABLE IF NOT EXISTS channel_tracks (
                    target_id INTEGER PRIMARY KEY,
                    track TEXT NOT NULL
                )
                """
            )

        rows = self.db.execute("SELECT target_id, track FROM channel_tracks").fetchall()
        _channel_track_cache.clear()
        for tid, tr in rows:
            _channel_track_cache[int(tid)] = tr

    async def cog_load(self):
        self.voice_xp_loop.start()

    async def cog_unload(self):
        self.voice_xp_loop.cancel()
        try:
            self.db.close()
        except Exception:
            pass

    def get_user_stats(self, user_id: int) -> dict:
        cached = _stats_cache.get(user_id)
        if cached is not None:
            return cached

        row = self.db.execute(
            """
            SELECT wibu_xp, wibu_lvl, creator_xp, creator_lvl, gaming_xp, gaming_lvl, show_nick, main_track
            FROM user_levels WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

        if not row:
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO user_levels (user_id) VALUES (?)", (user_id,))
            stats = {
                "wibu_xp": 0, "wibu_lvl": 1,
                "creator_xp": 0, "creator_lvl": 1,
                "gaming_xp": 0, "gaming_lvl": 1,
                "show_nick": 1,
                "main_track": "auto",
            }
        else:
            stats = {
                "wibu_xp": row[0], "wibu_lvl": row[1],
                "creator_xp": row[2], "creator_lvl": row[3],
                "gaming_xp": row[4], "gaming_lvl": row[5],
                "show_nick": row[6],
                "main_track": row[7] or "auto",
            }

        _stats_cache[user_id] = stats
        return stats

    def detect_channel_track(self, channel: discord.abc.GuildChannel) -> str:
        """Menentukan kategori XP menggunakan RAM cache & nama text/voice channel."""
        if channel.id in _channel_track_cache:
            return _channel_track_cache[channel.id]

        cat_id = getattr(channel, "category_id", None)
        if cat_id and cat_id in _channel_track_cache:
            _channel_track_cache[channel.id] = _channel_track_cache[cat_id]
            return _channel_track_cache[cat_id]

        name = channel.name.lower()
        if any(k in name for k in ("game", "gaming", "hok", "mlbb", "mabar", "rank", "ff", "push")):
            detected = "gaming"
        elif any(k in name for k in ("edit", "creator", "kreator", "preset", "vault", "karya", "amv", "jj", "showcase", "mentahan", "twixtor")):
            detected = "creator"
        elif isinstance(channel, discord.VoiceChannel) and any(k in name for k in ("music", "musik", "create", "santai", "chill")):
            detected = "follow_main"
        else:
            detected = "wibu"

        _channel_track_cache[channel.id] = detected
        return detected

    def get_member_current_rank_track(self, member: discord.Member) -> str | None:
        """Mendeteksi jalur pangkat yang sedang terpasang di role member saat ini."""
        for role in member.roles:
            rname = role.name
            if "All-Rounder" in rname or "Grand Sepuh" in rname:
                return "allrounder"
            if "Kreator" in rname or "Creator" in rname:
                return "creator"
            if "Gamer" in rname or "Gaming" in rname:
                return "gaming"
            if "Wibu" in rname:
                return "wibu"
        return None

    def resolve_primary_track(self, stats: dict, member: discord.Member, fallback_track: str = "wibu") -> tuple[str, int]:
        """
        Menentukan 1 jalur utama yang tampil di Role & Nickname:
        - Jika member memilih jalur lewat /jalur (wibu/creator/gaming/allrounder), kunci ke jalur itu.
        - Jika mode 'auto', pilih level tertinggi; jika seri (misal sama-sama Lv. 1), pertahankan
          jalur aktif sekarang agar lencana tidak gonta-ganti saat mampir ke channel lain.
        """
        chosen = stats.get("main_track") or "auto"
        if chosen == "allrounder":
            avg_lvl = max(1, (stats["wibu_lvl"] + stats["creator_lvl"] + stats["gaming_lvl"]) // 3)
            return "allrounder", avg_lvl
        if chosen in CORE_TRACKS:
            return chosen, stats[f"{chosen}_lvl"]

        levels = {
            "wibu": stats["wibu_lvl"],
            "creator": stats["creator_lvl"],
            "gaming": stats["gaming_lvl"],
        }
        max_lvl = max(levels.values())
        tied_tracks = [t for t, lv in levels.items() if lv == max_lvl]

        if len(tied_tracks) == 1:
            return tied_tracks[0], max_lvl

        current_track = self.get_member_current_rank_track(member)
        if current_track in tied_tracks:
            return current_track, max_lvl

        if fallback_track in tied_tracks:
            return fallback_track, max_lvl

        return tied_tracks[0], max_lvl

    async def update_member_badge_and_role(
        self,
        member: discord.Member,
        primary_track: str,
        primary_level: int,
        stats: dict,
    ) -> tuple[bool, str]:
        """Memasang 1 role pangkat mewah, membersihkan role lama agar rapi, update nickname, & sinkron web."""
        nick_updated = True
        new_nick = build_tagged_nickname(member, primary_track, primary_level)

        # 1. Update Nickname untuk member selain Server Owner
        if stats.get("show_nick", 1) == 1 and member.display_name != new_nick:
            if member.id == member.guild.owner_id:
                nick_updated = False
            else:
                try:
                    await member.edit(nick=new_nick, reason="Auto-update Luxury Rank Badge")
                except Exception:
                    nick_updated = False

        # 2. Pasang hanya 1 Role Pangkat Mewah & bersihkan role pangkat lama agar profil tetap rapi
        meta = TRACK_META[primary_track]
        _, target_role_name = get_luxury_badge_parts(primary_track, primary_level)

        target_role = discord.utils.get(member.guild.roles, name=target_role_name)
        if not target_role:
            try:
                target_role = await member.guild.create_role(
                    name=target_role_name,
                    color=meta["color"],
                    reason="Auto-create AMBANIMESQD Luxury Rank Role",
                )
            except Exception:
                target_role = None

        if target_role:
            all_rank_names = get_all_rank_role_names()
            old_roles = [
                r for r in member.roles
                if r.id != target_role.id and (
                    r.name in all_rank_names
                    or re.search(
                        r"(?:Wibu|Creator|Kreator|Gaming|Gamer|All-Rounder|Grand)\s+(?:Pemula|Magang|Senior|Suhu|Sepuh|Lv\.\s*\d+)",
                        r.name,
                        re.IGNORECASE,
                    )
                )
            ]
            try:
                if old_roles:
                    await member.remove_roles(*old_roles, reason="Rapikan ke 1 role pangkat mewah")
                if target_role not in member.roles:
                    await member.add_roles(target_role, reason="Pasang role pangkat mewah")
            except Exception:
                pass

        # 3. Sinkronkan ke Supabase (Direktori Member Web)
        await sync_to_website_directory(member)
        return nick_updated, new_nick

    async def grant_xp_to_member(
        self,
        member: discord.Member,
        track: str,
        xp_gain: int,
        fallback_channel: discord.abc.Messageable | None = None,
        source_label: str = "chat",
    ):
        """Menambahkan XP ke member & mengirim notifikasi Level Up ke channel level (1579400506525089924)."""
        stats = self.get_user_stats(member.id)

        if track == "follow_main":
            resolved, _ = self.resolve_primary_track(stats, member, fallback_track="wibu")
            track = resolved if resolved in CORE_TRACKS else "wibu"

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

        with self.db:
            self.db.execute(
                f"UPDATE user_levels SET {xp_col} = ?, {lvl_col} = ? WHERE user_id = ?",
                (current_xp, current_lvl, member.id),
            )

        primary_track, primary_lvl = self.resolve_primary_track(stats, member, fallback_track=track)
        expected_nick_tag, expected_role_name = get_luxury_badge_parts(primary_track, primary_lvl)

        all_rank_names = get_all_rank_role_names()
        current_rank_roles = [r for r in member.roles if r.name in all_rank_names]
        role_is_clean = len(current_rank_roles) == 1 and current_rank_roles[0].name == expected_role_name

        is_owner = member.id == member.guild.owner_id
        need_nick_sync = (
            not is_owner
            and stats["show_nick"] == 1
            and not member.display_name.endswith(expected_nick_tag)
        )

        nick_updated = True
        new_nick = build_tagged_nickname(member, primary_track, primary_lvl)
        if leveled_up or need_nick_sync or not role_is_clean:
            nick_updated, new_nick = await self.update_member_badge_and_role(
                member, primary_track, primary_lvl, stats
            )

        if leveled_up:
            meta = TRACK_META[track]
            _, track_role_name = get_luxury_badge_parts(track, current_lvl)
            _, new_tier_title = get_rank_tier(current_lvl)
            promoted_tier = new_tier_title != old_tier_title
            via_text = "aktif di voice channel" if source_label == "voice" else "aktif mengobrol"

            desc = (
                f"{meta['emoji']} **LEVEL UP!** {member.mention} naik ke "
                f"**{meta['label']} Lv. {current_lvl}** (`{track_role_name}`) karena {via_text}!"
            )
            if promoted_tier:
                desc += f"\n🎖️ **NAIK PANGKAT!** Selamat menyandang gelar baru **{track_role_name}**!"
                if current_lvl >= 10 and old_lvl < 10:
                    desc += "\n🌐 **Benefit Terbuka:** Kamu sekarang berhak **promosi gratis di website resmi AMBANIMESQD**!"
            else:
                desc += "\nTerus aktif di chat & voice untuk naik pangkat berikutnya!"

            if not nick_updated and stats["show_nick"] == 1:
                desc += f"\n\n👑 *Khusus Server Owner, salin nickname barumu:* `{new_nick}`"

            embed = discord.Embed(description=desc, color=meta["color"])
            embed.set_footer(text="Cek progres di /level • Ganti lencana utama di /jalur")

            target_channel = (
                member.guild.get_channel(LEVEL_CHANNEL_ID)
                or self.bot.get_channel(LEVEL_CHANNEL_ID)
                or fallback_channel
            )
            if target_channel is not None:
                try:
                    await target_channel.send(embed=embed)
                except Exception:
                    pass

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

                track = self.detect_channel_track(vc)
                for member in active_listeners:
                    try:
                        xp_gain = random.randint(15, 25)
                        await self.grant_xp_to_member(
                            member,
                            track=track,
                            xp_gain=xp_gain,
                            fallback_channel=vc,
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

        track = self.detect_channel_track(message.channel)
        xp_gain = random.randint(15, 25)
        await self.grant_xp_to_member(
            message.author,
            track=track,
            xp_gain=xp_gain,
            fallback_channel=message.channel,
            source_label="chat",
        )

    @app_commands.command(name="jalur", description="Pilih role & lencana pangkat mewah utama yang tampil di sebelah namamu")
    @app_commands.describe(pilihan="Pilih lencana pangkat utama atau mode otomatis")
    @app_commands.choices(
        pilihan=[
            app_commands.Choice(name="🔄 Otomatis (Ikuti Level Tertinggi)", value="auto"),
            app_commands.Choice(name="🌸 Wibu (Anime)", value="wibu"),
            app_commands.Choice(name="🎬 Kreator (Editing)", value="creator"),
            app_commands.Choice(name="🎮 Gamer (HoK / MLBB)", value="gaming"),
            app_commands.Choice(name="👑 All-Rounder (Gabungan 3 Jalur)", value="allrounder"),
        ]
    )
    async def set_main_track(self, interaction: discord.Interaction, pilihan: str):
        await interaction.response.defer(ephemeral=True)

        stats = self.get_user_stats(interaction.user.id)
        stats["main_track"] = pilihan
        with self.db:
            self.db.execute(
                "UPDATE user_levels SET main_track = ? WHERE user_id = ?",
                (pilihan, interaction.user.id),
            )

        primary_track, primary_lvl = self.resolve_primary_track(stats, interaction.user, fallback_track="wibu")
        nick_updated, new_nick = await self.update_member_badge_and_role(
            interaction.user, primary_track, primary_lvl, stats
        )

        meta = TRACK_META[primary_track]
        _, role_name = get_luxury_badge_parts(primary_track, primary_lvl)
        mode_text = "Otomatis (Level Tertinggi)" if pilihan == "auto" else f"Dikunci ke **{meta['label']}**"

        msg = f"✅ Jalur utama diperbarui ({mode_text})! Lencana & role aktifmu sekarang: **{role_name}**."
        if not nick_updated and stats["show_nick"] == 1:
            msg += f"\n👑 *Khusus Server Owner, salin nickname barumu:* `{new_nick}`"

        await interaction.followup.send(msg, ephemeral=True)

    @app_commands.command(name="level", description="Cek level & pangkat Wibu, Kreator, dan Gamer kamu atau member lain")
    @app_commands.describe(member="Pilih member yang ingin dicek (kosongkan untuk cek diri sendiri)")
    async def check_level(self, interaction: discord.Interaction, member: discord.Member | None = None):
        target = member or interaction.user
        stats = self.get_user_stats(target.id)
        primary_track, primary_lvl = self.resolve_primary_track(stats, target, fallback_track="wibu")
        _, top_role_name = get_luxury_badge_parts(primary_track, primary_lvl)
        mode_label = "Otomatis" if stats.get("main_track", "auto") == "auto" else "Pilihan /jalur"

        embed = discord.Embed(
            title=f"📊 Kartu Aktivitas — {strip_existing_tag(target.display_name)}",
            description=f"Lencana Aktif ({mode_label}): **{top_role_name} (Lv. {primary_lvl})**",
            color=TRACK_META[primary_track]["color"],
        )
        embed.set_thumbnail(url=target.display_avatar.url)

        for key in CORE_TRACKS:
            meta = TRACK_META[key]
            lvl = stats[f"{key}_lvl"]
            xp = stats[f"{key}_xp"]
            needed = xp_for_next_level(lvl)
            bar = make_progress_bar(xp, needed)
            _, tier_role = get_luxury_badge_parts(key, lvl)
            embed.add_field(
                name=f"{tier_role} — Lv. {lvl}",
                value=f"`{bar}` **{xp}/{needed} XP**",
                inline=False,
            )

        embed.set_footer(text="Gunakan /jalur untuk memilih lencana pangkat utama (Wibu / Kreator / Gamer / All-Rounder)")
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

        rows = self.db.execute(
            f"SELECT user_id, {lvl_col}, {xp_col} FROM user_levels ORDER BY {lvl_col} DESC, {xp_col} DESC LIMIT 10"
        ).fetchall()

        if not rows:
            return await interaction.response.send_message("Belum ada data aktivitas tercatat.", ephemeral=True)

        lines = []
        medals = ["🥇", "🥈", "🥉"]
        for idx, (uid, lvl, xp) in enumerate(rows, start=1):
            prefix = medals[idx - 1] if idx <= 3 else f"`#{idx}`"
            member = interaction.guild.get_member(uid)
            name = strip_existing_tag(member.display_name) if member else f"User ({uid})"
            _, tier_role = get_luxury_badge_parts(kategori, lvl)
            lines.append(f"{prefix} **{name}** — *{tier_role}* • Lv. **{lvl}** (`{xp} XP`)")

        embed = discord.Embed(
            title=f"{meta['emoji']} Top 10 {meta['label']} — AMBANIMESQD",
            description="\n".join(lines),
            color=meta["color"],
        )
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="toggle-badge", description="Tampilkan atau sembunyikan tag pangkat di sebelah namamu")
    async def toggle_badge(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        stats = self.get_user_stats(interaction.user.id)
        new_val = 0 if stats["show_nick"] == 1 else 1
        stats["show_nick"] = new_val
        with self.db:
            self.db.execute("UPDATE user_levels SET show_nick = ? WHERE user_id = ?", (new_val, interaction.user.id))

        is_owner = interaction.guild is not None and interaction.user.id == interaction.guild.owner_id

        if new_val == 0:
            clean = strip_existing_tag(interaction.user.display_name)
            if is_owner:
                return await interaction.followup.send(
                    f"🔕 Tag pangkat dinonaktifkan. Khusus Server Owner, hapus tag secara manual menjadi: `{clean}`",
                    ephemeral=True,
                )
            try:
                await interaction.user.edit(nick=clean, reason="Member menonaktifkan tag pangkat")
                await sync_to_website_directory(interaction.user)
                return await interaction.followup.send("🔕 Tag pangkat di sebelah namamu disembunyikan.", ephemeral=True)
            except Exception:
                return await interaction.followup.send(
                    f"🔕 Tag pangkat dinonaktifkan. Ubah nickname secara manual menjadi: `{clean}`",
                    ephemeral=True,
                )

        primary_track, primary_lvl = self.resolve_primary_track(stats, interaction.user, fallback_track="wibu")
        nick_updated, new_nick = await self.update_member_badge_and_role(
            interaction.user, primary_track, primary_lvl, stats
        )
        if nick_updated:
            await interaction.followup.send("🔔 Tag pangkat di sebelah namamu diaktifkan kembali!", ephemeral=True)
        else:
            await interaction.followup.send(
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
        with self.db:
            self.db.execute(
                "INSERT INTO channel_tracks (target_id, track) VALUES (?, ?) ON CONFLICT(target_id) DO UPDATE SET track = excluded.track",
                (target_ch.id, kategori),
            )
        _channel_track_cache[target_ch.id] = kategori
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
        await interaction.response.defer(ephemeral=True)

        stats = self.get_user_stats(member.id)
        xp_col = f"{kategori}_xp"
        lvl_col = f"{kategori}_lvl"

        current_xp = max(0, stats[xp_col] + jumlah)
        current_lvl = stats[lvl_col]

        while current_xp >= xp_for_next_level(current_lvl):
            current_xp -= xp_for_next_level(current_lvl)
            current_lvl += 1

        stats[xp_col] = current_xp
        stats[lvl_col] = current_lvl

        with self.db:
            self.db.execute(
                f"UPDATE user_levels SET {xp_col} = ?, {lvl_col} = ? WHERE user_id = ?",
                (current_xp, current_lvl, member.id),
            )

        primary_track, primary_lvl = self.resolve_primary_track(stats, member, fallback_track=kategori)
        await self.update_member_badge_and_role(member, primary_track, primary_lvl, stats)
        _, tier_role = get_luxury_badge_parts(kategori, current_lvl)
        await interaction.followup.send(
            f"✅ Berhasil menambahkan **{jumlah} XP** ke {member.mention} (Sekarang **{tier_role} • Lv. {current_lvl}**).",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(LevelingCog(bot))