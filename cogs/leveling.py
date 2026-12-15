import asyncio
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

# 8 Tingkatan Pangkat Bahasa Indonesia (Rendah -> Tinggi)
RANK_TIERS = [
    (100, "Legenda"),
    (70, "Maha Guru"),
    (50, "Sepuh"),
    (35, "Suhu"),
    (20, "Ahli"),
    (10, "Senior"),
    (5, "Magang"),
    (1, "Pemula"),
]
ALL_TIER_NAMES = [title for _, title in RANK_TIERS]

# Emoji berbeda di setiap tingkatan & jalur
TIER_EMOJIS = {
    "wibu": {
        "Pemula": "🌱",
        "Magang": "🌸",
        "Senior": "💮",
        "Ahli": "🏮",
        "Suhu": "🔥",
        "Sepuh": "🌟",
        "Maha Guru": "👑",
        "Legenda": "⚜️🌸",
    },
    "creator": {
        "Pemula": "🎬",
        "Magang": "🎞️",
        "Senior": "✨",
        "Ahli": "💎",
        "Suhu": "🔥",
        "Sepuh": "🌟",
        "Maha Guru": "👑",
        "Legenda": "⚜️🎬",
    },
    "gaming": {
        "Pemula": "🎮",
        "Magang": "⚔️",
        "Senior": "🛡️",
        "Ahli": "⚡",
        "Suhu": "🔥",
        "Sepuh": "🌟",
        "Maha Guru": "👑",
        "Legenda": "⚜️🎮",
    },
    "allrounder": {
        "Pemula": "♠️",
        "Magang": "♣️",
        "Senior": "♦️",
        "Ahli": "♥️",
        "Suhu": "🔥",
        "Sepuh": "🌟",
        "Maha Guru": "👑",
        "Legenda": "⚜️👑",
    },
}

# Daftar nama role versi lama/percobaan agar otomatis dibersihkan saat member chat/level up
LEGACY_ROLE_NAMES = {
    "🌸 ✦ Wibu Novice", "⛩️ ✦ Wibu Apprentice", "💮 ❖ Wibu Artisan",
    "🏮 ❖ Wibu Virtuoso", "🎐 ❖ Anime Trendsetter", "🌟 ❖ Otaku Icon", "⚜️🌸 Wibu Luminary",
    "🎬 ✦ Creator Novice", "🎞️ ✦ Creator Apprentice", "✨ ❖ Creator Artisan",
    "💎 ❖ Edit Virtuoso", "🔥 ❖ Viral Creator", "👑 ❖ True Celebrity", "⚜️🎬 Creator Luminary",
    "🎮 ✦ Gamer Novice", "⚔️ ✦ Gamer Apprentice", "🛡️ ❖ Gamer Artisan",
    "🔥 ❖ Arena Virtuoso", "⚡ ❖ Pro Contender", "🏆 ❖ Esports Icon", "⚜️🎮 Gamer Luminary",
    "♠️ ✦ All-Rounder Novice", "♣️ ✦ All-Rounder Apprentice", "♦️ ❖ All-Rounder Artisan",
    "♥️ ❖ All-Rounder Virtuoso", "💫 ❖ Viral All-Rounder", "⚜️👑 Grand Luminary",
    "🌸 ✦ Perintis Anime", "⛩️ ✦ Penjelajah Anime", "💮 ❖ Empu Anime", "🏮 ❖ Maestro Anime",
    "🔥 ❖ Suhu Anime", "🌟 ❖ Sesepuh Anime", "👑 ❖ Mahaguru Anime", "⚜️🌸 ♛ Legenda Anime",
    "🎬 ✦ Perintis Kreator", "🎞️ ✦ Penjelajah Kreator", "✨ ❖ Empu Kreator", "💎 ❖ Maestro Kreator",
    "🔥 ❖ Suhu Kreator", "🌟 ❖ Sesepuh Kreator", "👑 ❖ Mahaguru Kreator", "⚜️🎬 ♛ Legenda Kreator",
    "🎮 ✦ Perintis Arena", "⚔️ ✦ Penjelajah Arena", "🛡️ ❖ Empu Arena", "⚡ ❖ Maestro Arena",
    "🔥 ❖ Suhu Arena", "🌟 ❖ Sesepuh Arena", "👑 ❖ Mahaguru Arena", "⚜️🎮 ♛ Legenda Arena",
    "♠️ ✦ Perintis All Role", "♣️ ✦ Penjelajah All Role", "♦️ ❖ Empu All Role", "♥️ ❖ Maestro All Role",
    "🔥 ❖ Suhu All Role", "🌟 ❖ Sesepuh All Role", "👑 ❖ Mahaguru All Role", "⚜️👑 ♛ Legenda All Role",
    "🌸 ✦ Warga Baru Anime", "⛩️ ✦ Penjelajah Isekai", "💮 ❖ Pengamat Lore", "🏮 ❖ Kolektor Waifu",
    "🔥 ❖ Suhu Wibu", "🌟 ❖ Sesepuh Akihabara", "👑 ❖ Kaisar Otaku", "⚜️🌸 ♛ Dewa Anime",
    "🎬 ✦ Peracik Klip", "🎞️ ✦ Penata Transisi", "✨ ❖ Pemuja Keyframe", "💎 ❖ Maestro Preset",
    "🔥 ❖ Arsitek Visual", "🌟 ❖ Sesepuh Velocity", "👑 ❖ Mahaguru Render", "⚜️🎬 ♛ Legenda Editing",
    "🎮 ✦ Pemula Arena", "⚔️ ✦ Pejuang Ranked", "🛡️ ❖ Ahli Strategi", "⚡ ❖ Eksekutor Mekanik",
    "🔥 ❖ Suhu Mabar", "🌟 ❖ Sesepuh Mythic", "👑 ❖ Panglima Arena", "⚜️🎮 ♛ Dewa Mekanik",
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
        "label": "Kreator (Editing)",
        "role_prefix": "Kreator",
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
        "label": "All Role (Semua Jalur)",
        "role_prefix": "All Role",
        "emoji": "👑",
        "color": discord.Color.from_rgb(212, 175, 55),
    },
}

CORE_TRACKS = ("wibu", "creator", "gaming")

# Mendeteksi gelar format bersih (| Emoji Jalur Tingkat) maupun format lama ([...] / 「...」 / • ...)
RANK_TAG_PATTERN = re.compile(
    r"\s*(?:\[[^\]]*(?:Wibu|Creator|Kreator|Gaming|Gamer|All-Rounder|All Role|Lv\.\d+)[^\]]*\]|「[^」]*」|[•|]\s*[^\w\s]*\s*(?:[✦❖♛]\s*)?(?:Wibu|Creator|Kreator|Gaming|Gamer|All-Rounder|All Role|Warga Baru|Penjelajah|Pengamat|Kolektor|Suhu|Sesepuh|Kaisar|Dewa|Peracik|Penata|Pemuja|Maestro|Arsitek|Mahaguru|Legenda|Pemula|Pejuang|Ahli|Eksekutor|Panglima|Perintis|Empu)\s+[^\n|•]+)$",
    re.IGNORECASE,
)


def get_rank_tier(level: int) -> tuple[int, str]:
    for min_lvl, title in RANK_TIERS:
        if level >= min_lvl:
            return min_lvl, title
    return 1, "Pemula"


def get_indo_badge_parts(track: str, level: int) -> tuple[str, str]:
    """Mengembalikan format gelar bersih tanpa kurung ('| 💮 Wibu Senior') & nama role."""
    _, tier = get_rank_tier(level)
    meta = TRACK_META[track]
    tier_emoji = TIER_EMOJIS[track][tier]
    role_name = f"{tier_emoji} {meta['role_prefix']} {tier}"
    nick_title = f"| {role_name}"
    return nick_title, role_name


def xp_for_next_level(level: int) -> int:
    """Kurva XP kuadratik agar gelar tinggi terasa eksklusif."""
    return 120 + (level ** 2) * 40


def normalize_level_xp(level: int, current_xp: int) -> tuple[int, int, bool]:
    """Memastikan sisa XP tidak pernah melebihi batas level berikutnya."""
    lvl = max(1, int(level or 1))
    xp = max(0, int(current_xp or 0))
    changed = False
    while xp >= xp_for_next_level(lvl):
        xp -= xp_for_next_level(lvl)
        lvl += 1
        changed = True
    return lvl, xp, changed


def get_total_xp(level: int, current_xp: int) -> int:
    """Menghitung total akumulasi XP dari Lv. 1 hingga level dan sisa XP saat ini."""
    lvl, xp, _ = normalize_level_xp(level, current_xp)
    total = xp
    for lv in range(1, lvl):
        total += xp_for_next_level(lv)
    return total


def format_xp_num(value: int) -> str:
    return f"{value:,}".replace(",", ".")


def make_progress_bar(current_xp: int, needed_xp: int, length: int = 10) -> str:
    ratio = min(max(current_xp / max(needed_xp, 1), 0.0), 1.0)
    filled = int(round(ratio * length))
    return "▰" * filled + "▱" * (length - filled)


def strip_existing_tag(display_name: str) -> str:
    cleaned = RANK_TAG_PATTERN.sub("", display_name).strip()
    cleaned = re.sub(r"\s*[|•]+\s*$", "", cleaned).strip()
    return cleaned or display_name.strip()


def build_tagged_nickname(member: discord.Member, primary_track: str, primary_lvl: int) -> str:
    nick_title, _ = get_indo_badge_parts(primary_track, primary_lvl)
    suffix = f" {nick_title}"
    base_name = strip_existing_tag(member.display_name)
    max_base_len = 32 - len(suffix)
    trimmed_base = base_name[:max_base_len].strip() or member.name[:max_base_len]
    return f"{trimmed_base}{suffix}"


def clean_role_for_web(name: str) -> str:
    cleaned = re.sub(r"[^\x20-\x7E]+", "", name)
    cleaned = cleaned.replace("•", "").replace("|", "").strip(" -•|")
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
            r"(?:Wibu|Kreator|Creator|Gamer|Gaming|All-Rounder|All\s+Role)\s+(?:Pemula|Magang|Senior|Ahli|Suhu|Sepuh|Maha\s+Guru|Legenda|Lv\.\s*\d+)",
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
    names = set(LEGACY_ROLE_NAMES)
    for track_key, meta in TRACK_META.items():
        for tier in ALL_TIER_NAMES:
            dyn_emoji = TIER_EMOJIS[track_key][tier]
            names.add(f"{dyn_emoji} {meta['role_prefix']} {tier}")
            names.add(f"{meta['emoji']} {meta['role_prefix']} {tier}")
            if track_key == "creator":
                names.add(f"{meta['emoji']} Creator {tier}")
            elif track_key == "allrounder":
                names.add(f"{meta['emoji']} All-Rounder {tier}")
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

        self._normalize_all_db_records()

        rows = self.db.execute("SELECT target_id, track FROM channel_tracks").fetchall()
        _channel_track_cache.clear()
        for tid, tr in rows:
            _channel_track_cache[int(tid)] = tr

    def _normalize_all_db_records(self):
        """Memastikan seluruh data level & XP di SQLite sinkron tanpa sisa XP melebihi batas level."""
        rows = self.db.execute(
            "SELECT user_id, wibu_xp, wibu_lvl, creator_xp, creator_lvl, gaming_xp, gaming_lvl FROM user_levels"
        ).fetchall()
        updates = []
        for uid, wxp, wlvl, cxp, clvl, gxp, glvl in rows:
            n_wlvl, n_wxp, c1 = normalize_level_xp(wlvl, wxp)
            n_clvl, n_cxp, c2 = normalize_level_xp(clvl, cxp)
            n_glvl, n_gxp, c3 = normalize_level_xp(glvl, gxp)
            if c1 or c2 or c3:
                updates.append((n_wxp, n_wlvl, n_cxp, n_clvl, n_gxp, n_glvl, uid))

        if updates:
            with self.db:
                self.db.executemany(
                    """
                    UPDATE user_levels
                    SET wibu_xp = ?, wibu_lvl = ?, creator_xp = ?, creator_lvl = ?, gaming_xp = ?, gaming_lvl = ?
                    WHERE user_id = ?
                    """,
                    updates,
                )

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
            wlvl, wxp, c1 = normalize_level_xp(row[1], row[0])
            clvl, cxp, c2 = normalize_level_xp(row[3], row[2])
            glvl, gxp, c3 = normalize_level_xp(row[5], row[4])
            if c1 or c2 or c3:
                with self.db:
                    self.db.execute(
                        """
                        UPDATE user_levels
                        SET wibu_xp = ?, wibu_lvl = ?, creator_xp = ?, creator_lvl = ?, gaming_xp = ?, gaming_lvl = ?
                        WHERE user_id = ?
                        """,
                        (wxp, wlvl, cxp, clvl, gxp, glvl, user_id),
                    )
            stats = {
                "wibu_xp": wxp, "wibu_lvl": wlvl,
                "creator_xp": cxp, "creator_lvl": clvl,
                "gaming_xp": gxp, "gaming_lvl": glvl,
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
            if "All Role" in rname or "All-Rounder" in rname:
                return "allrounder"
            if "Kreator" in rname or "Creator" in rname:
                return "creator"
            if "Gamer" in rname or "Gaming" in rname or "Arena" in rname:
                return "gaming"
            if "Wibu" in rname or "Anime" in rname:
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
                    await member.edit(nick=new_nick, reason="Auto-update Rank Title")
                except Exception:
                    nick_updated = False

        meta = TRACK_META[primary_track]
        _, target_role_name = get_indo_badge_parts(primary_track, primary_level)

        target_role = discord.utils.get(member.guild.roles, name=target_role_name)
        if not target_role:
            try:
                target_role = await member.guild.create_role(
                    name=target_role_name,
                    color=meta["color"],
                    reason="Auto-create AMBANIMESQD Rank Role",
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
                        r"(?:Wibu|Creator|Kreator|Gaming|Gamer|All-Rounder|All\s+Role)\s+(?:Pemula|Magang|Senior|Ahli|Suhu|Sepuh|Maha\s+Guru|Legenda|Lv\.\s*\d+)",
                        r.name,
                        re.IGNORECASE,
                    )
                )
            ]
            try:
                if old_roles:
                    await member.remove_roles(*old_roles, reason="Clean up old rank roles")
                if target_role not in member.roles:
                    await member.add_roles(target_role, reason="Assign rank role")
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
        expected_nick_title, expected_role_name = get_indo_badge_parts(primary_track, primary_lvl)

        all_rank_names = get_all_rank_role_names()
        current_rank_roles = [r for r in member.roles if r.name in all_rank_names]
        role_is_clean = len(current_rank_roles) == 1 and current_rank_roles[0].name == expected_role_name

        is_owner = member.id == member.guild.owner_id
        need_nick_sync = (
            not is_owner
            and stats["show_nick"] == 1
            and not member.display_name.endswith(expected_nick_title)
        )

        nick_updated = True
        new_nick = build_tagged_nickname(member, primary_track, primary_lvl)
        if leveled_up or need_nick_sync or not role_is_clean:
            nick_updated, new_nick = await self.update_member_badge_and_role(
                member, primary_track, primary_lvl, stats
            )

        if leveled_up:
            meta = TRACK_META[track]
            _, track_role_name = get_indo_badge_parts(track, current_lvl)
            _, new_tier_title = get_rank_tier(current_lvl)
            tier_emoji = TIER_EMOJIS[track][new_tier_title]
            promoted_tier = new_tier_title != old_tier_title
            via_en = "hanging out in voice" if source_label == "voice" else "chatting actively"
            via_id = "aktif di voice" if source_label == "voice" else "aktif mengobrol"

            desc = (
                f"{tier_emoji} **LEVEL UP!** {member.mention} advanced to "
                f"**{meta['label']} Lv. {current_lvl}** (**{track_role_name}**) via {via_en}!\n"
                f"*(Naik level karena {via_id})*"
            )
            if promoted_tier:
                desc += (
                    f"\n🎖️ **NAIK PANGKAT / RANK PROMOTION!** Sekarang menyandang gelar **{track_role_name}**!"
                )
                if current_lvl >= 10 and old_lvl < 10:
                    desc += (
                        "\n🌐 **Reward Terbuka:** Kamu berhak mendapat **promosi/feature gratis di website resmi AMBANIMESQD**!\n"
                        "*(You unlocked a free feature/promotion on the official AMBANIMESQD website!)*"
                    )
            else:
                desc += "\nTerus aktif mengobrol & voice untuk naik ke tingkatan berikutnya!"

            if not nick_updated and stats["show_nick"] == 1:
                desc += f"\n\n👑 *Server Owner — salin nickname barumu:* `{new_nick}`"

            embed = discord.Embed(description=desc, color=meta["color"])
            embed.set_footer(text="Cek progres via /level • Ubah gelar utama via /track")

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
        # Bersihkan cooldown kedaluwarsa agar penggunaan RAM tetap hemat
        now = time.time()
        for uid, ts in list(_user_cooldowns.items()):
            if now - ts > XP_COOLDOWN * 5:
                _user_cooldowns.pop(uid, None)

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
                    await asyncio.sleep(0.15)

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
        description="Pilih gelar pangkat utama / Choose your primary rank title"
    )
    @app_commands.describe(choice="Pilih mode gelar utama / Select primary title mode")
    @app_commands.choices(
        choice=[
            app_commands.Choice(name="🔄 Otomatis (Level Tertinggi / Auto)", value="auto"),
            app_commands.Choice(name="🌸 Wibu (Anime)", value="wibu"),
            app_commands.Choice(name="🎬 Kreator (Editing)", value="creator"),
            app_commands.Choice(name="🎮 Gamer (HoK / MLBB)", value="gaming"),
            app_commands.Choice(name="👑 All Role (Gabungan)", value="allrounder"),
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
        _, role_name = get_indo_badge_parts(primary_track, primary_lvl)
        mode_text = "Otomatis (Level Tertinggi)" if choice == "auto" else f"Dikunci ke **{meta['label']}**"

        msg = (
            f"✅ Jalur utama diperbarui ({mode_text})! Gelar & role aktifmu sekarang: **{role_name}**.\n"
            f"*(Primary track updated! Active title & role: **{role_name}**)*"
        )
        if not nick_updated and stats["show_nick"] == 1:
            msg += f"\n👑 *Server Owner — salin nickname barumu:* `{new_nick}`"

        await interaction.followup.send(msg, ephemeral=True)

    @app_commands.command(
        name="level",
        description="Cek level & gelar Wibu, Kreator, Gamer / Check levels and rank titles"
    )
    @app_commands.describe(member="Pilih member (kosongkan untuk diri sendiri) / Select a member")
    async def check_level(self, interaction: discord.Interaction, member: discord.Member | None = None):
        target = member or interaction.user
        stats = self.get_user_stats(target.id)
        primary_track, primary_lvl = self.resolve_primary_track(stats, target, fallback_track="wibu")
        _, top_role_name = get_indo_badge_parts(primary_track, primary_lvl)
        mode_label = "Otomatis / Auto" if stats.get("main_track", "auto") == "auto" else "Pilihan / Custom"

        grand_total_xp = sum(
            get_total_xp(stats[f"{k}_lvl"], stats[f"{k}_xp"]) for k in CORE_TRACKS
        )

        embed = discord.Embed(
            title=f"📊 Profil Aktivitas — {strip_existing_tag(target.display_name)}",
            description=(
                f"Gelar Aktif ({mode_label}): **{top_role_name} (Lv. {primary_lvl})**\n"
                f"Total XP Keseluruhan: **`{format_xp_num(grand_total_xp)} XP`**"
            ),
            color=TRACK_META[primary_track]["color"],
        )
        embed.set_thumbnail(url=target.display_avatar.url)

        for key in CORE_TRACKS:
            lvl = stats[f"{key}_lvl"]
            xp = stats[f"{key}_xp"]
            needed = xp_for_next_level(lvl)
            total_track_xp = get_total_xp(lvl, xp)
            bar = make_progress_bar(xp, needed)
            _, tier_role = get_indo_badge_parts(key, lvl)
            embed.add_field(
                name=f"{tier_role} — Lv. {lvl}",
                value=(
                    f"`{bar}` **{format_xp_num(xp)}/{format_xp_num(needed)} XP** "
                    f"*(Total: `{format_xp_num(total_track_xp)} XP`)*"
                ),
                inline=False,
            )

        embed.set_footer(text="AMBANIMESQD • Gunakan /track untuk memilih gelar utama")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(
        name="leaderboard",
        description="Lihat peringkat 10 member teraktif per kategori / View top 10 active members"
    )
    @app_commands.describe(category="Pilih kategori / Select category")
    @app_commands.choices(
        category=[
            app_commands.Choice(name="🌸 Wibu (Anime)", value="wibu"),
            app_commands.Choice(name="🎬 Kreator (Editing)", value="creator"),
            app_commands.Choice(name="🎮 Gamer (HoK / MLBB)", value="gaming"),
            app_commands.Choice(name="👑 Overall (Semua Jalur)", value="allrounder"),
        ]
    )
    async def leaderboard(self, interaction: discord.Interaction, category: str = "wibu"):
        meta = TRACK_META[category]

        raw_rows = self.db.execute(
            "SELECT user_id, wibu_xp, wibu_lvl, creator_xp, creator_lvl, gaming_xp, gaming_lvl FROM user_levels"
        ).fetchall()

        if not raw_rows:
            return await interaction.response.send_message(
                "Belum ada data aktivitas tercatat. *(No activity data recorded yet.)*",
                ephemeral=True,
            )

        ranked_entries = []
        for uid, wxp, wlvl, cxp, clvl, gxp, glvl in raw_rows:
            if category == "allrounder":
                total_xp = (
                    get_total_xp(wlvl, wxp)
                    + get_total_xp(clvl, cxp)
                    + get_total_xp(glvl, gxp)
                )
                avg_lvl = max(1, (wlvl + clvl + glvl) // 3)
                _, tier_role = get_indo_badge_parts("allrounder", avg_lvl)
                detail_str = f"{tier_role} • Avg Lv. **{avg_lvl}**"
            else:
                if category == "wibu":
                    lvl, xp = wlvl, wxp
                elif category == "creator":
                    lvl, xp = clvl, cxp
                else:
                    lvl, xp = glvl, gxp

                lvl, xp, _ = normalize_level_xp(lvl, xp)
                total_xp = get_total_xp(lvl, xp)
                needed = xp_for_next_level(lvl)
                _, tier_role = get_indo_badge_parts(category, lvl)
                detail_str = f"{tier_role} • Lv. **{lvl}** (`{format_xp_num(xp)}/{format_xp_num(needed)} XP`)"

            ranked_entries.append({
                "user_id": uid,
                "total_xp": total_xp,
                "detail": detail_str,
            })

        ranked_entries.sort(key=lambda item: item["total_xp"], reverse=True)

        caller_rank_idx = None
        caller_entry = None
        for idx, entry in enumerate(ranked_entries, start=1):
            if entry["user_id"] == interaction.user.id:
                caller_rank_idx = idx
                caller_entry = entry
                break

        top_10 = ranked_entries[:10]
        medals = ["🥇", "🥈", "🥉"]
        podium_lines = []
        contender_lines = []

        for idx, entry in enumerate(top_10, start=1):
            member = interaction.guild.get_member(entry["user_id"]) if interaction.guild else None
            name = strip_existing_tag(member.display_name) if member else f"Member ({entry['user_id']})"
            total_fmt = format_xp_num(entry["total_xp"])

            if idx <= 3:
                podium_lines.append(
                    f"{medals[idx - 1]} **#{idx} {name}** — Total **`{total_fmt} XP`**\n"
                    f"┗ {entry['detail']}"
                )
            else:
                contender_lines.append(
                    f"`#{idx:02d}` **{name}** — Total **`{total_fmt} XP`**\n"
                    f"┗ {entry['detail']}"
                )

        embed = discord.Embed(
            title=f"{meta['emoji']} Top 10 {meta['label']} — AMBANIMESQD",
            description=(
                "Diurutkan berdasarkan **Total Akumulasi XP** tertinggi.\n"
                "*(Ranked by highest cumulative Total XP.)*"
            ),
            color=meta["color"],
        )

        if podium_lines:
            embed.add_field(
                name="🏆 Podium Teratas (Top 3)",
                value="\n".join(podium_lines),
                inline=False,
            )

        if contender_lines:
            embed.add_field(
                name="📜 Peringkat #4 – #10",
                value="\n".join(contender_lines),
                inline=False,
            )

        if caller_rank_idx and caller_entry:
            caller_total = format_xp_num(caller_entry["total_xp"])
            embed.set_footer(
                text=f"Peringkat Kamu: #{caller_rank_idx} dari {len(ranked_entries)} member • Total: {caller_total} XP"
            )
        else:
            embed.set_footer(text=f"AMBANIMESQD • Total {len(ranked_entries)} member aktif tercatat")

        await interaction.response.send_message(embed=embed)

    @app_commands.command(
        name="toggle-badge",
        description="Tampilkan atau sembunyikan gelar pangkat di nickname / Show or hide rank title"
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
                    f"🔕 Gelar pangkat dinonaktifkan. Server Owner — ubah nickname manual ke: `{clean}`",
                    ephemeral=True,
                )
            try:
                await interaction.user.edit(nick=clean, reason="Member disabled rank title")
                await sync_to_website_directory(interaction.user)
                return await interaction.followup.send(
                    "🔕 Gelar pangkat disembunyikan dari nickname. *(Rank title hidden.)*",
                    ephemeral=True,
                )
            except Exception:
                return await interaction.followup.send(
                    f"🔕 Gelar pangkat dinonaktifkan. Silakan ubah nickname manual ke: `{clean}`",
                    ephemeral=True,
                )

        primary_track, primary_lvl = self.resolve_primary_track(stats, interaction.user, fallback_track="wibu")
        nick_updated, new_nick = await self.update_member_badge_and_role(
            interaction.user, primary_track, primary_lvl, stats
        )
        if nick_updated:
            await interaction.followup.send(
                "🔔 Gelar pangkat diaktifkan kembali di nickname! *(Rank title enabled!)*",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                f"🔔 Gelar pangkat aktif! Server Owner — salin nickname ini: `{new_nick}`",
                ephemeral=True,
            )

    @app_commands.command(
        name="set-channel-xp",
        description="[Admin] Atur kategori XP untuk channel teks/voice / Set XP category for a channel"
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(
        category="Pilih jenis XP / Select XP category",
        channel="Pilih channel (kosongkan untuk channel saat ini)",
    )
    @app_commands.choices(
        category=[
            app_commands.Choice(name="🌸 Wibu (Anime)", value="wibu"),
            app_commands.Choice(name="🎬 Kreator (Editing)", value="creator"),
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
            f"✅ Channel {target_ch.mention} sekarang memberikan **{meta['emoji']} {meta['label']} XP**!",
            ephemeral=True,
        )

    @app_commands.command(
        name="add-xp",
        description="[Admin] Beri bonus XP ke member aktif atau pemenang event / Grant bonus XP"
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(member="Member penerima", category="Kategori XP", amount="Jumlah XP (contoh: 100)")
    @app_commands.choices(
        category=[
            app_commands.Choice(name="🌸 Wibu (Anime)", value="wibu"),
            app_commands.Choice(name="🎬 Kreator (Editing)", value="creator"),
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
        _, tier_role = get_indo_badge_parts(category, current_lvl)
        await interaction.followup.send(
            f"✅ Berhasil menambahkan **{amount} XP** ke {member.mention} (Sekarang **{tier_role} • Lv. {current_lvl}**).",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(LevelingCog(bot))