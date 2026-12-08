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

LEVEL_CHANNEL_ID = int(os.getenv("LEVEL_CHANNEL_ID", "1579400506525089924").strip() or "1579400506525089924")

# Cooldown & interval diperpanjang agar kenaikan level lebih eksklusif
XP_COOLDOWN = 60
_user_cooldowns: dict[int, float] = {}

_channel_track_cache: dict[int, str] = {}
_stats_cache: dict[int, dict] = {}

VOICE_XP_INTERVAL_MINUTES = 5

# 7 Exclusive International Rank Tiers (Low -> High)
RANK_TIERS = [
    (75, "Grand Luminary"),
    (50, "True Celebrity"),
    (35, "Viral Creator"),
    (20, "Virtuoso"),
    (10, "Artisan"),
    (5, "Apprentice"),
    (1, "Novice"),
]
ALL_TIER_NAMES = [title for _, title in RANK_TIERS]

# Luxury Emblems & Titles per Track (Global & Exclusive Aesthetic)
TIER_STYLES = {
    "wibu": {
        "Novice": ("🌸", "✦", "Wibu Novice"),
        "Apprentice": ("⛩️", "✦", "Wibu Apprentice"),
        "Artisan": ("💮", "❖", "Wibu Artisan"),
        "Virtuoso": ("🏮", "❖", "Wibu Virtuoso"),
        "Viral Creator": ("🎐", "❖", "Anime Trendsetter"),
        "True Celebrity": ("🌟", "❖", "Otaku Icon"),
        "Grand Luminary": ("⚜️🌸", "", "Wibu Luminary"),
    },
    "creator": {
        "Novice": ("🎬", "✦", "Creator Novice"),
        "Apprentice": ("🎞️", "✦", "Creator Apprentice"),
        "Artisan": ("✨", "❖", "Creator Artisan"),
        "Virtuoso": ("💎", "❖", "Edit Virtuoso"),
        "Viral Creator": ("🔥", "❖", "Viral Creator"),
        "True Celebrity": ("👑", "❖", "True Celebrity"),
        "Grand Luminary": ("⚜️🎬", "", "Creator Luminary"),
    },
    "gaming": {
        "Novice": ("🎮", "✦", "Gamer Novice"),
        "Apprentice": ("⚔️", "✦", "Gamer Apprentice"),
        "Artisan": ("🛡️", "❖", "Gamer Artisan"),
        "Virtuoso": ("🔥", "❖", "Arena Virtuoso"),
        "Viral Creator": ("⚡", "❖", "Pro Contender"),
        "True Celebrity": ("🏆", "❖", "Esports Icon"),
        "Grand Luminary": ("⚜️🎮", "", "Gamer Luminary"),
    },
    "allrounder": {
        "Novice": ("♠️", "✦", "All-Rounder Novice"),
        "Apprentice": ("♣️", "✦", "All-Rounder Apprentice"),
        "Artisan": ("♦️", "❖", "All-Rounder Artisan"),
        "Virtuoso": ("♥️", "❖", "All-Rounder Virtuoso"),
        "Viral Creator": ("💫", "❖", "Viral All-Rounder"),
        "True Celebrity": ("👑", "❖", "True Celebrity"),
        "Grand Luminary": ("⚜️👑", "", "Grand Luminary"),
    },
}

KARTU_KEYWORDS = ["KING", "QUEEN", "JACK", "SPADE", "DIAMOND", "HEART", "CLUB"]

TRACK_META = {
    "wibu": {
        "label": "Wibu (Anime)",
        "role_prefix": "Wibu",
        "emoji": "🌸",
        "color": discord.Color.from_rgb(216, 168, 90),
    },
    "creator": {
        "label": "Creator (Editing)",
        "role_prefix": "Creator",
        "emoji": "🎬",
        "color": discord.Color.from_rgb(235, 111, 146),
    },
    "gaming": {
        "label": "Gamer (HoK / MLBB)",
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
    for min_lvl, title in RANK_TIERS:
        if level >= min_lvl:
            return min_lvl, title
    return 1, "Novice"


def get_luxury_badge_parts(track: str, level: int) -> tuple[str, str]:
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
    """Kurva XP kuadratik agar gelar tinggi (Viral Creator / True Celebrity) terasa bergengsi."""
    return 120 + (level ** 2) * 40


def make_progress_bar(current_xp: int, needed_xp: int, length: int = 10) -> str:
    ratio = min(max(current_xp / max(needed_xp, 1), 0.0), 1.0)
    filled = int(round(ratio * length))
    return "▰" * filled + "▱" * (length - filled)


def strip_existing_tag(display_name: str) -> str:
    return RANK_TAG_PATTERN.sub("", display_name).strip()


def build_tagged_nickname(member: discord.Member, primary_track: str, primary_lvl: int) -> str:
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
    card_roles = [
        clean_role_for_web(r.name)
        for r in reversed(member.roles)
        if any(k in r.name.upper() for k in KARTU_KEYWORDS)
    ]
    rank_roles = [
        clean_role_for_web(r.name)
        for r in reversed(member.roles)
        if re.search(
            r"(?:Wibu|Kreator|Creator|Gamer|Gaming|All-Rounder|Grand|Viral|True|Edit|Arena|Otaku|Esports|Pro)\s+(?:Novice|Apprentice|Artisan|Virtuoso|Creator|Celebrity|Luminary|Trendsetter|Icon|Contender|All-Rounder|Pemula|Magang|Senior|Suhu|Sepuh|Lv\.\s*\d+)",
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
    if sync_member_profile is None:
        return
    try:
        refreshed = member.guild.get_member(member.id) or member
        await sync_member_profile(refreshed, collect_web_roles(refreshed))
    except Exception:
        pass


def get_all_rank_role_names() -> set[str]:
    names = set()
    old_indo_tiers = ["Pemula", "Magang", "Senior", "Suhu", "Sepuh"]
    for track_key, meta in TRACK_META.items():
        for tier in old_indo_tiers:
            names.add(f"{meta['emoji']} {meta['role_prefix']} {tier}")
        for tier in ALL_TIER_NAMES:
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
        for role in member.roles:
            rname = role.name
            if "All-Rounder" in rname or "Grand Luminary" in rname:
                return "allrounder"
            if "Creator" in rname or "Kreator" in rname or "True Celebrity" in rname or "Edit Virtuoso" in rname:
                return "creator"
            if "Gamer" in rname or "Gaming" in rname or "Arena" in rname or "Esports" in rname or "Contender" in rname:
                return "gaming"
            if "Wibu" in rname or "Otaku" in rname or "Anime" in rname:
                return "wibu"
        return None

    def resolve_primary_track(self, stats: dict, member: discord.Member, fallback_track: str = "wibu") -> tuple[str, int]:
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
        nick_updated = True
        new_nick = build_tagged_nickname(member, primary_track, primary_level)

        if stats.get("show_nick", 1) == 1 and member.display_name != new_nick:
            if member.id == member.guild.owner_id:
                nick_updated = False
            else:
                try:
                    await member.edit(nick=new_nick, reason="Auto-update Luxury Rank Badge")
                except Exception:
                    nick_updated = False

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
                        r"(?:Wibu|Creator|Kreator|Gaming|Gamer|All-Rounder|Grand|Viral|True|Edit|Arena|Otaku|Esports|Pro)\s+(?:Novice|Apprentice|Artisan|Virtuoso|Creator|Celebrity|Luminary|Trendsetter|Icon|Contender|All-Rounder|Pemula|Magang|Senior|Suhu|Sepuh|Lv\.\s*\d+)",
                        r.name,
                        re.IGNORECASE,
                    )
                )
            ]
            try:
                if old_roles:
                    await member.remove_roles(*old_roles, reason="Clean up old rank roles")
                if target_role not in member.roles:
                    await member.add_roles(target_role, reason="Assign luxury rank role")
            except Exception:
                pass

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
            via_en = "hanging out in voice" if source_label == "voice" else "chatting actively"
            via_id = "aktif di voice" if source_label == "voice" else "aktif mengobrol"

            desc = (
                f"{meta['emoji']} **LEVEL UP!** {member.mention} advanced to "
                f"**{meta['label']} Lv. {current_lvl}** (`{track_role_name}`) via {via_en}!\n"
                f"*(Naik level karena {via_id})*"
            )
            if promoted_tier:
                desc += (
                    f"\n🎖️ **RANK PROMOTION / NAIK PANGKAT!** Now holding the title **{track_role_name}**!"
                )
                if current_lvl >= 10 and old_lvl < 10:
                    desc += (
                        "\n🌐 **Perk Unlocked:** You are now eligible for **free feature/promotion on the official AMBANIMESQD website**!\n"
                        "*(Kamu berhak mendapat promosi gratis di website resmi AMBANIMESQD!)*"
                    )
            else:
                desc += "\nKeep engaging in chat & voice to unlock the next prestige tier!"

            if not nick_updated and stats["show_nick"] == 1:
                desc += f"\n\n👑 *Server Owner — copy your updated nickname:* `{new_nick}`"

            embed = discord.Embed(description=desc, color=meta["color"])
            embed.set_footer(text="Check progress via /level • Switch primary badge via /track")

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
                        xp_gain = random.randint(8, 13)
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
        xp_gain = random.randint(8, 13)
        await self.grant_xp_to_member(
            message.author,
            track=track,
            xp_gain=xp_gain,
            fallback_channel=message.channel,
            source_label="chat",
        )

    @app_commands.command(
        name="track",
        description="Choose your primary luxury rank badge & role / Pilih lencana pangkat utama"
    )
    @app_commands.describe(choice="Select primary badge mode / Pilih lencana utama")
    @app_commands.choices(
        choice=[
            app_commands.Choice(name="🔄 Auto (Highest Level / Otomatis)", value="auto"),
            app_commands.Choice(name="🌸 Wibu (Anime)", value="wibu"),
            app_commands.Choice(name="🎬 Creator (Editing)", value="creator"),
            app_commands.Choice(name="🎮 Gamer (HoK / MLBB)", value="gaming"),
            app_commands.Choice(name="👑 All-Rounder (Combined / Gabungan)", value="allrounder"),
        ]
    )
    async def set_main_track(self, interaction: discord.Interaction, choice: str):
        await interaction.response.defer(ephemeral=True)

        stats = self.get_user_stats(interaction.user.id)
        stats["main_track"] = choice
        with self.db:
            self.db.execute(
                "UPDATE user_levels SET main_track = ? WHERE user_id = ?",
                (choice, interaction.user.id),
            )

        primary_track, primary_lvl = self.resolve_primary_track(stats, interaction.user, fallback_track="wibu")
        nick_updated, new_nick = await self.update_member_badge_and_role(
            interaction.user, primary_track, primary_lvl, stats
        )

        meta = TRACK_META[primary_track]
        _, role_name = get_luxury_badge_parts(primary_track, primary_lvl)
        mode_text = "Auto (Highest Level)" if choice == "auto" else f"Locked to **{meta['label']}**"

        msg = (
            f"✅ Primary track updated ({mode_text})! Active badge & role: **{role_name}**.\n"
            f"*(Jalur utama diperbarui! Lencana aktifmu sekarang: **{role_name}**)*"
        )
        if not nick_updated and stats["show_nick"] == 1:
            msg += f"\n👑 *Server Owner — copy your updated nickname:* `{new_nick}`"

        await interaction.followup.send(msg, ephemeral=True)

    @app_commands.command(
        name="level",
        description="Check Wibu, Creator & Gamer levels and rank tiers / Cek level & pangkat"
    )
    @app_commands.describe(member="Select a member (leave blank for yourself) / Pilih member")
    async def check_level(self, interaction: discord.Interaction, member: discord.Member | None = None):
        target = member or interaction.user
        stats = self.get_user_stats(target.id)
        primary_track, primary_lvl = self.resolve_primary_track(stats, target, fallback_track="wibu")
        _, top_role_name = get_luxury_badge_parts(primary_track, primary_lvl)
        mode_label = "Auto / Otomatis" if stats.get("main_track", "auto") == "auto" else "Custom / Pilihan"

        embed = discord.Embed(
            title=f"📊 Activity Dossier — {strip_existing_tag(target.display_name)}",
            description=f"Active Title ({mode_label}): **{top_role_name} (Lv. {primary_lvl})**",
            color=TRACK_META[primary_track]["color"],
        )
        embed.set_thumbnail(url=target.display_avatar.url)

        for key in CORE_TRACKS:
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

        embed.set_footer(text="AMBANIMESQD • Use /track to lock your preferred rank badge")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(
        name="leaderboard",
        description="View top 10 active members by category / Lihat peringkat member teraktif"
    )
    @app_commands.describe(category="Select category / Pilih kategori")
    @app_commands.choices(
        category=[
            app_commands.Choice(name="🌸 Wibu (Anime)", value="wibu"),
            app_commands.Choice(name="🎬 Creator (Editing)", value="creator"),
            app_commands.Choice(name="🎮 Gamer (HoK / MLBB)", value="gaming"),
        ]
    )
    async def leaderboard(self, interaction: discord.Interaction, category: str = "wibu"):
        meta = TRACK_META[category]
        lvl_col = f"{category}_lvl"
        xp_col = f"{category}_xp"

        rows = self.db.execute(
            f"SELECT user_id, {lvl_col}, {xp_col} FROM user_levels ORDER BY {lvl_col} DESC, {xp_col} DESC LIMIT 10"
        ).fetchall()

        if not rows:
            return await interaction.response.send_message(
                "No activity data recorded yet. *(Belum ada data aktivitas tercatat.)*",
                ephemeral=True
            )

        lines = []
        medals = ["🥇", "🥈", "🥉"]
        for idx, (uid, lvl, xp) in enumerate(rows, start=1):
            prefix = medals[idx - 1] if idx <= 3 else f"`#{idx}`"
            member = interaction.guild.get_member(uid)
            name = strip_existing_tag(member.display_name) if member else f"Member ({uid})"
            _, tier_role = get_luxury_badge_parts(category, lvl)
            lines.append(f"{prefix} **{name}** — *{tier_role}* • Lv. **{lvl}** (`{xp} XP`)")

        embed = discord.Embed(
            title=f"{meta['emoji']} Top 10 {meta['label']} — AMBANIMESQD",
            description="\n".join(lines),
            color=meta["color"],
        )
        embed.set_footer(text="AMBANIMESQD • Prestige Ranking")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(
        name="toggle-badge",
        description="Show or hide the rank tag next to your nickname / Tampilkan atau sembunyikan tag pangkat"
    )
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
                    f"🔕 Rank tag disabled. Server Owner — manually set nickname to: `{clean}`",
                    ephemeral=True,
                )
            try:
                await interaction.user.edit(nick=clean, reason="Member disabled rank tag")
                await sync_to_website_directory(interaction.user)
                return await interaction.followup.send(
                    "🔕 Rank tag hidden from your nickname. *(Tag pangkat disembunyikan.)*",
                    ephemeral=True
                )
            except Exception:
                return await interaction.followup.send(
                    f"🔕 Rank tag disabled. Please manually change your nickname to: `{clean}`",
                    ephemeral=True,
                )

        primary_track, primary_lvl = self.resolve_primary_track(stats, interaction.user, fallback_track="wibu")
        nick_updated, new_nick = await self.update_member_badge_and_role(
            interaction.user, primary_track, primary_lvl, stats
        )
        if nick_updated:
            await interaction.followup.send(
                "🔔 Rank tag enabled on your nickname! *(Tag pangkat diaktifkan kembali!)*",
                ephemeral=True
            )
        else:
            await interaction.followup.send(
                f"🔔 Rank tag enabled! Server Owner — copy this nickname: `{new_nick}`",
                ephemeral=True,
            )

    @app_commands.command(
        name="set-channel-xp",
        description="[Admin] Set XP category for a text or voice channel / Atur kategori XP channel"
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(
        category="Select XP category / Pilih jenis XP",
        channel="Select text/voice channel (leave blank for current channel)",
    )
    @app_commands.choices(
        category=[
            app_commands.Choice(name="🌸 Wibu (Anime)", value="wibu"),
            app_commands.Choice(name="🎬 Creator (Editing)", value="creator"),
            app_commands.Choice(name="🎮 Gamer (HoK / MLBB)", value="gaming"),
        ]
    )
    async def set_channel_xp(
        self,
        interaction: discord.Interaction,
        category: str,
        channel: discord.TextChannel | discord.VoiceChannel | None = None,
    ):
        target_ch = channel or interaction.channel
        with self.db:
            self.db.execute(
                "INSERT INTO channel_tracks (target_id, track) VALUES (?, ?) ON CONFLICT(target_id) DO UPDATE SET track = excluded.track",
                (target_ch.id, category),
            )
        _channel_track_cache[target_ch.id] = category
        meta = TRACK_META[category]
        await interaction.response.send_message(
            f"✅ Channel {target_ch.mention} now grants **{meta['emoji']} {meta['label']} XP**!",
            ephemeral=True,
        )

    @app_commands.command(
        name="add-xp",
        description="[Admin] Grant bonus XP to an active member or event winner / Beri bonus XP"
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(member="Recipient member", category="XP category", amount="XP amount (e.g. 100)")
    @app_commands.choices(
        category=[
            app_commands.Choice(name="🌸 Wibu (Anime)", value="wibu"),
            app_commands.Choice(name="🎬 Creator (Editing)", value="creator"),
            app_commands.Choice(name="🎮 Gamer (HoK / MLBB)", value="gaming"),
        ]
    )
    async def add_xp(self, interaction: discord.Interaction, member: discord.Member, category: str, amount: int):
        await interaction.response.defer(ephemeral=True)

        stats = self.get_user_stats(member.id)
        xp_col = f"{category}_xp"
        lvl_col = f"{category}_lvl"

        current_xp = max(0, stats[xp_col] + amount)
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

        primary_track, primary_lvl = self.resolve_primary_track(stats, member, fallback_track=category)
        await self.update_member_badge_and_role(member, primary_track, primary_lvl, stats)
        _, tier_role = get_luxury_badge_parts(category, current_lvl)
        await interaction.followup.send(
            f"✅ Added **{amount} XP** to {member.mention} (Now **{tier_role} • Lv. {current_lvl}**).",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(LevelingCog(bot))