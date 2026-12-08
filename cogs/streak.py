import io
import os
import time
from datetime import date, datetime, timedelta, timezone

import asyncpg
import discord
from discord import app_commands
from discord.ext import commands, tasks
from PIL import Image, ImageDraw, ImageFont

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
WIB = timezone(timedelta(hours=7))
MAX_PARTNERS_PER_USER = 5

# Cache aktivitas terakhir per user di setiap channel: {(channel_id, user_id): timestamp}
_recent_channel_chat: dict[tuple[int, int], float] = {}
# Cache reaksi ⏳ harian agar tidak spam reaksi: {(pair_id, user_id, date_str)}
_half_lit_reacted: set[tuple[int, int, str]] = set()

MILESTONE_DAYS = {3, 10, 30, 50, 100, 150, 200, 365}


def get_wib_dates() -> tuple[date, date, str]:
    now = datetime.now(WIB)
    today_date = now.date()
    yesterday_date = today_date - timedelta(days=1)
    return today_date, yesterday_date, today_date.strftime("%Y-%m-%d")


def get_flame_stage(days: int) -> dict:
    """Evolusi ikon & gelar visual ala TikTok Streak."""
    if days >= 100:
        return {
            "icon": "💠🔥",
            "title": "CELESTIAL PHOENIX",
            "sub": "100+ Days Eternal Bond",
            "accent": (110, 215, 255),
            "embed_color": discord.Color.from_rgb(110, 215, 255),
        }
    if days >= 30:
        return {
            "icon": "❤️‍🔥👑",
            "title": "CRIMSON INFERNO",
            "sub": "30+ Days Royal Flame",
            "accent": (235, 87, 118),
            "embed_color": discord.Color.from_rgb(235, 87, 118),
        }
    if days >= 10:
        return {
            "icon": "🧡🔥",
            "title": "BLAZING BOND",
            "sub": "10+ Days High Momentum",
            "accent": (242, 140, 56),
            "embed_color": discord.Color.from_rgb(242, 140, 56),
        }
    if days >= 3:
        return {
            "icon": "🔥✨",
            "title": "KINDLED FLAME",
            "sub": "3+ Days Ignited Streak",
            "accent": (212, 175, 55),
            "embed_color": discord.Color.from_rgb(212, 175, 55),
        }
    if days >= 1:
        return {
            "icon": "🔥",
            "title": "FIRST SPARK",
            "sub": "Active Daily Streak",
            "accent": (216, 168, 90),
            "embed_color": discord.Color.from_rgb(216, 168, 90),
        }
    return {
        "icon": "🕯️",
        "title": "UNLIT WICK",
        "sub": "Awaiting First Mutual Spark",
        "accent": (160, 152, 140),
        "embed_color": discord.Color.from_rgb(120, 112, 102),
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


async def render_duo_streak_card(
    user1: discord.abc.User,
    user2: discord.abc.User,
    current_streak: int,
    longest_streak: int,
    lit_today: bool,
) -> io.BytesIO:
    """Membuat kartu pamer Duo Streak 1000x420 HD bertema Dark Academia Mahogany & Gold."""
    W, H = 1000, 420
    stage = get_flame_stage(current_streak)
    accent = stage["accent"]

    img = Image.new("RGBA", (W, H), (22, 18, 15, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    # Background gradien mahoni gelap
    for y in range(H):
        r = int(22 + (y / H) * 10)
        g = int(17 + (y / H) * 7)
        b = int(15 + (y / H) * 5)
        draw.line([(0, y), (W, y)], fill=(r, g, b, 255))

    gold = (212, 175, 55, 255)
    gold_dim = (130, 104, 52, 200)
    ivory = (245, 240, 232, 255)
    muted = (182, 174, 162, 255)
    accent_rgba = (*accent, 255)

    # Bingkai ganda eksklusif
    draw.rounded_rectangle([18, 16, W - 18, H - 16], radius=20, outline=gold, width=2)
    draw.rounded_rectangle([26, 24, W - 26, H - 24], radius=16, outline=gold_dim, width=1)

    font_header = ImageFont.truetype("assets/Poppins-Bold.ttf", 15)
    font_big = ImageFont.truetype("assets/Poppins-Bold.ttf", 54)
    font_tier = ImageFont.truetype("assets/Poppins-Bold.ttf", 18)
    font_name = ImageFont.truetype("assets/Poppins-Bold.ttf", 19)
    font_sub = ImageFont.truetype("assets/Poppins-Regular.ttf", 14)

    # Header atas
    draw.text((W // 2, 46), "AMBANIMESQD • DUO STREAK CERTIFICATE", font=font_header, fill=gold, anchor="mm")
    draw.line([(290, 64), (710, 64)], fill=gold_dim, width=1)

    # Garis penghubung antar dua avatar
    draw.line([(255, 185), (745, 185)], fill=(*accent, 140), width=3)

    # Lingkaran pusat (Streak Counter)
    cx, cy = W // 2, 185
    draw.ellipse([cx - 88, cy - 88, cx + 88, cy + 88], fill=(32, 26, 22, 255), outline=accent_rgba, width=3)
    draw.ellipse([cx - 80, cy - 80, cx + 80, cy + 80], outline=gold_dim, width=1)

    draw.text((cx, cy - 12), str(current_streak), font=font_big, fill=ivory, anchor="mm")
    day_label = "DAY STREAK" if current_streak == 1 else "DAYS STREAK"
    draw.text((cx, cy + 32), day_label, font=ImageFont.truetype("assets/Poppins-Bold.ttf", 13), fill=accent_rgba, anchor="mm")

    # Render Avatar Kiri & Kanan
    avatar_positions = [(185, 185, user1), (815, 185, user2)]
    av_size = 136
    for ax_c, ay_c, usr in avatar_positions:
        ax = ax_c - av_size // 2
        ay = ay_c - av_size // 2
        try:
            av_bytes = await usr.display_avatar.with_size(256).read()
            av_img = Image.open(io.BytesIO(av_bytes)).convert("RGBA").resize((av_size, av_size), Image.Resampling.LANCZOS)
            mask = Image.new("L", (av_size, av_size), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, av_size - 1, av_size - 1), fill=255)
            img.paste(av_img, (ax, ay), mask)
        except Exception:
            draw.ellipse([ax, ay, ax + av_size, ay + av_size], fill=(50, 42, 36, 255))

        draw.ellipse([ax - 4, ay - 4, ax + av_size + 4, ay + av_size + 4], outline=gold, width=2)
        draw.ellipse([ax - 9, ay - 9, ax + av_size + 9, ay + av_size + 9], outline=accent_rgba, width=1)

        clean_name = ellipsize_text(draw, usr.display_name, font_name, 220)
        draw.text((ax_c, ay + av_size + 26), clean_name, font=font_name, fill=ivory, anchor="mm")
        draw.text((ax_c, ay + av_size + 48), f"@{usr.name}", font=font_sub, fill=muted, anchor="mm")

    # Badge Tier & Rekor di bagian bawah tengah
    pill_w, pill_h = 330, 34
    draw.rounded_rectangle(
        [cx - pill_w // 2, 294, cx + pill_w // 2, 294 + pill_h],
        radius=17,
        fill=(38, 30, 25, 245),
        outline=accent_rgba,
        width=1,
    )
    draw.text((cx, 311), stage["title"], font=font_tier, fill=accent_rgba, anchor="mm")

    status_txt = "IGNITED TODAY (2/2)" if lit_today else "PENDING TODAY (1/2 OR IDLE)"
    stats_line = f"Best Record: {longest_streak} Days  •  {status_txt}"
    draw.text((cx, 356), stats_line, font=font_sub, fill=muted, anchor="mm")

    out = io.BytesIO()
    img.convert("RGB").save(out, format="JPEG", quality=90, optimize=True)
    out.seek(0)
    return out


# View Tombol Undangan Streak (Accept / Decline)
class StreakInviteView(discord.ui.View):
    def __init__(self, inviter: discord.Member, target: discord.Member, pool: asyncpg.Pool):
        super().__init__(timeout=300)
        self.inviter = inviter
        self.target = target
        self.pool = pool

    @discord.ui.button(label="Accept Streak • Terima", emoji="🔥", style=discord.ButtonStyle.success)
    async def accept_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.target.id:
            return await interaction.response.send_message(
                "Only the invited partner can respond to this request. *(Hanya member yang diundang yang bisa merespons.)*",
                ephemeral=True,
            )

        u1, u2 = normalize_pair(self.inviter.id, self.target.id)
        async with self.pool.acquire() as conn:
            existing = await conn.fetchrow(
                "SELECT id FROM public.member_streaks WHERE user1_id = $1 AND user2_id = $2",
                u1, u2,
            )
            if existing:
                for child in self.children:
                    child.disabled = True
                return await interaction.response.edit_message(
                    content="🔥 You already have an active Duo Streak together!",
                    view=self,
                )

            count_target = await conn.fetchval(
                "SELECT COUNT(*) FROM public.member_streaks WHERE user1_id = $1 OR user2_id = $1",
                self.target.id,
            )
            if count_target >= MAX_PARTNERS_PER_USER:
                return await interaction.response.send_message(
                    f"❌ You have reached the maximum of **{MAX_PARTNERS_PER_USER} active streak partners**.",
                    ephemeral=True,
                )

            await conn.execute(
                """
                INSERT INTO public.member_streaks (user1_id, user2_id, current_streak, longest_streak)
                VALUES ($1, $2, 0, 0)
                """,
                u1, u2,
            )

        for child in self.children:
            child.disabled = True

        embed = discord.Embed(
            title="🔥 Duo Streak Bond Forged!",
            description=(
                f"{self.inviter.mention} & {self.target.mention} are now **Streak Partners**!\n\n"
                "**How to ignite your daily flame / Cara menyalakan api harian:**\n"
                "• Reply to or mention each other in chat, or chat in the same channel\n"
                "• Hang out together in the same Voice Channel\n\n"
                "*Saling balas chat atau nongkrong bareng di voice hari ini untuk menyalakan api pertama (1/2 → 2/2 🔥)!*"
            ),
            color=discord.Color.from_rgb(212, 175, 55),
        )
        await interaction.response.edit_message(content=None, embed=embed, view=self)

    @discord.ui.button(label="Decline • Tolak", emoji="✖️", style=discord.ButtonStyle.secondary)
    async def decline_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.target.id:
            return await interaction.response.send_message(
                "Only the invited partner can decline this request.",
                ephemeral=True,
            )
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content=f"🕯️ {self.target.mention} declined the Duo Streak invitation from {self.inviter.mention}.",
            embed=None,
            view=self,
        )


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
        self.voice_streak_loop.start()

    async def cog_unload(self):
        self.voice_streak_loop.cancel()
        if self.pool:
            await self.pool.close()

    async def record_mutual_interaction(
        self,
        guild: discord.Guild,
        actor_id: int,
        partner_id: int,
        message: discord.Message | None = None,
    ):
        """Mencatat interaksi harian antara actor_id dan partner_id; menyalakan api jika keduanya aktif (2/2)."""
        if not self.pool or actor_id == partner_id:
            return

        u1, u2 = normalize_pair(actor_id, partner_id)
        today_date, yesterday_date, today_str = get_wib_dates()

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
                return

            pair_id = row["id"]
            cur_streak = row["current_streak"] or 0
            best_streak = row["longest_streak"] or 0
            u1_last = row["user1_last_date"]
            u2_last = row["user2_last_date"]
            last_done = row["last_completed_date"]

            # Jika hari ini sudah 2/2 menyala, tidak perlu update lagi
            if last_done == today_date:
                return

            # Cek apakah streak sebelumnya sudah hangus (bolong >= 1 hari)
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

            # Cek apakah KEDUANYA sudah aktif hari ini (2/2)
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

                stage = get_flame_stage(new_streak)
                if message is not None:
                    try:
                        await message.add_reaction("🔥")
                    except Exception:
                        pass

                    # Pengumuman spesial saat menembus milestone TikTok (3, 10, 30, 50, 100+ hari)
                    if new_streak in MILESTONE_DAYS:
                        m1 = guild.get_member(u1)
                        m2 = guild.get_member(u2)
                        if m1 and m2:
                            embed = discord.Embed(
                                title=f"{stage['icon']} MILESTONE UNLOCKED — {stage['title']}!",
                                description=(
                                    f"{m1.mention} & {m2.mention} just reached a **{new_streak}-Day Duo Streak**!\n"
                                    f"*(Selamat! Api streak kalian berevolusi menjadi **{stage['title']}**)*"
                                ),
                                color=stage["embed_color"],
                            )
                            embed.set_footer(text="Flex your card anytime with /streak flex")
                            try:
                                await message.channel.send(embed=embed)
                            except Exception:
                                pass
            else:
                # Baru 1/2 yang aktif hari ini -> simpan progres & beri reaksi ⏳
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

                react_key = (pair_id, actor_id, today_str)
                if message is not None and react_key not in _half_lit_reacted:
                    _half_lit_reacted.add(react_key)
                    try:
                        await message.add_reaction("⏳")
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

        # Kumpulkan kandidat partner yang diajak interaksi di pesan ini:
        # 1. Mention langsung (@partner)
        interacted_ids = {m.id for m in message.mentions if not m.bot and m.id != actor_id}

        # 2. Reply langsung ke pesan partner
        if message.reference and isinstance(message.reference.resolved, discord.Message):
            ref_author = message.reference.resolved.author
            if not ref_author.bot and ref_author.id != actor_id:
                interacted_ids.add(ref_author.id)

        # 3. Chat dalam channel yang sama dalam rentang 10 menit terakhir
        for (c_id, uid), last_ts in list(_recent_channel_chat.items()):
            if now - last_ts > 600:
                _recent_channel_chat.pop((c_id, uid), None)
            elif c_id == ch_id and uid != actor_id:
                interacted_ids.add(uid)

        _recent_channel_chat[(ch_id, actor_id)] = now

        if not interacted_ids:
            return

        # Cek apakah ada dari interacted_ids yang merupakan partner streak actor_id
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT user1_id, user2_id
                FROM public.member_streaks
                WHERE user1_id = $1 OR user2_id = $1
                """,
                actor_id,
            )

        partner_ids = set()
        for r in rows:
            p_id = r["user2_id"] if r["user1_id"] == actor_id else r["user1_id"]
            if p_id in interacted_ids:
                partner_ids.add(p_id)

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

                async with self.pool.acquire() as conn:
                    rows = await conn.fetch(
                        """
                        SELECT user1_id, user2_id
                        FROM public.member_streaks
                        WHERE user1_id = ANY($1::bigint[]) AND user2_id = ANY($1::bigint[])
                        """,
                        active_ids,
                    )

                for r in rows:
                    try:
                        await self.record_mutual_interaction(guild, r["user1_id"], r["user2_id"], message=None)
                        await self.record_mutual_interaction(guild, r["user2_id"], r["user1_id"], message=None)
                    except Exception:
                        pass

    @voice_streak_loop.before_loop
    async def before_voice_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(
        name="invite",
        description="Invite a friend to start a TikTok-style Duo Streak / Ajak teman bikin Duo Streak"
    )
    @app_commands.describe(partner="Select the member you want to build a streak with / Pilih partner streak")
    async def invite_streak(self, interaction: discord.Interaction, partner: discord.Member):
        if partner.bot or partner.id == interaction.user.id:
            return await interaction.response.send_message(
                "❌ You can only start a Duo Streak with another human member. *(Pilih member lain, bukan bot atau diri sendiri.)*",
                ephemeral=True,
            )
        if not self.pool:
            return await interaction.response.send_message("❌ Database is unavailable.", ephemeral=True)

        u1, u2 = normalize_pair(interaction.user.id, partner.id)
        async with self.pool.acquire() as conn:
            existing = await conn.fetchrow(
                "SELECT current_streak FROM public.member_streaks WHERE user1_id = $1 AND user2_id = $2",
                u1, u2,
            )
            if existing:
                return await interaction.response.send_message(
                    f"🔥 You already have an active Duo Streak (**{existing['current_streak']} days**) with {partner.mention}!",
                    ephemeral=True,
                )

            count_me = await conn.fetchval(
                "SELECT COUNT(*) FROM public.member_streaks WHERE user1_id = $1 OR user2_id = $1",
                interaction.user.id,
            )
            if count_me >= MAX_PARTNERS_PER_USER:
                return await interaction.response.send_message(
                    f"❌ You already have **{MAX_PARTNERS_PER_USER}/{MAX_PARTNERS_PER_USER}** active streak partners. Use `/streak end` first to free up a slot.",
                    ephemeral=True,
                )

        embed = discord.Embed(
            title="🕯️ Duo Streak Invitation • Undangan Streak",
            description=(
                f"{interaction.user.mention} invited {partner.mention} to ignite a **Duo Streak**!\n\n"
                "• **3 Days** → 🔥✨ *Kindled Flame*\n"
                "• **10 Days** → 🧡🔥 *Blazing Bond*\n"
                "• **30 Days** → ❤️‍🔥👑 *Crimson Inferno*\n"
                "• **100+ Days** → 💠🔥 *Celestial Phoenix*\n\n"
                f"*{partner.display_name}, klik tombol di bawah untuk menerima undangan streak!*"
            ),
            color=discord.Color.from_rgb(212, 175, 55),
        )
        view = StreakInviteView(interaction.user, partner, self.pool)
        await interaction.response.send_message(content=partner.mention, embed=embed, view=view)

    @app_commands.command(
        name="status",
        description="View your active Duo Streaks, flame stages & daily progress / Cek status streak berpasangan"
    )
    @app_commands.describe(member="Select a member (leave blank for yourself) / Pilih member")
    async def status_streak(self, interaction: discord.Interaction, member: discord.Member | None = None):
        if not self.pool:
            return await interaction.response.send_message("❌ Database is unavailable.", ephemeral=True)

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
            return await interaction.response.send_message(
                f"🕯️ **{target.display_name}** doesn't have any Duo Streak partners yet.\n"
                f"Use **`/streak invite @friend`** to start your first streak! *(Gunakan `/streak invite @teman` untuk mulai!)*",
                ephemeral=True,
            )

        embed = discord.Embed(
            title=f"🔥 Duo Streaks — {target.display_name}",
            description=f"Active Bonds: **{len(rows)}/{MAX_PARTNERS_PER_USER}** • Resets at **00:00 WIB**",
            color=discord.Color.from_rgb(212, 175, 55),
        )
        embed.set_thumbnail(url=target.display_avatar.url)

        for r in rows:
            is_u1 = r["user1_id"] == target.id
            partner_id = r["user2_id"] if is_u1 else r["user1_id"]
            partner_obj = interaction.guild.get_member(partner_id)
            partner_name = partner_obj.display_name if partner_obj else f"Member ({partner_id})"

            cur = r["current_streak"] or 0
            best = r["longest_streak"] or 0
            last_done = r["last_completed_date"]

            # Cek apakah hangus
            if last_done is not None and last_done < yesterday_date:
                cur = 0

            stage = get_flame_stage(cur)
            my_done = (r["user1_last_date"] if is_u1 else r["user2_last_date"]) == today_date
            partner_done = (r["user2_last_date"] if is_u1 else r["user1_last_date"]) == today_date

            if last_done == today_date:
                daily_badge = "✅ **2/2 Ignited Today** 🔥"
            elif my_done and not partner_done:
                daily_badge = f"⏳ **1/2** — Waiting for **{partner_name}** to reply/voice!"
            elif not my_done and partner_done:
                daily_badge = f"⚡ **1/2** — **{partner_name}** is waiting for you!"
            elif last_done == yesterday_date and cur > 0:
                daily_badge = "⌛ **0/2 Expiring Tonight!** Chat or voice together before 00:00 WIB!"
            else:
                daily_badge = "🕯️ **0/2** — Chat or voice together to light the spark!"

            embed.add_field(
                name=f"{stage['icon']} {partner_name} — **{cur} Days** ({stage['title']})",
                value=f"{daily_badge}\n🏆 Best Record: **{best} Days**",
                inline=False,
            )

        embed.set_footer(text="Show off your bond with /streak flex @partner")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(
        name="flex",
        description="Generate an HD Duo Streak Certificate to show off in chat / Pamerkan kartu streak berdua"
    )
    @app_commands.describe(partner="Select your streak partner / Pilih partner streak kamu")
    async def flex_streak(self, interaction: discord.Interaction, partner: discord.Member):
        if not self.pool:
            return await interaction.response.send_message("❌ Database is unavailable.", ephemeral=True)

        u1, u2 = normalize_pair(interaction.user.id, partner.id)
        today_date, yesterday_date, _ = get_wib_dates()

        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT current_streak, longest_streak, last_completed_date
                FROM public.member_streaks
                WHERE user1_id = $1 AND user2_id = $2
                """,
                u1, u2,
            )

        if not row:
            return await interaction.response.send_message(
                f"❌ You don't have a Duo Streak with {partner.mention} yet. Invite them via `/streak invite`!",
                ephemeral=True,
            )

        await interaction.response.defer()
        cur = row["current_streak"] or 0
        best = row["longest_streak"] or 0
        last_done = row["last_completed_date"]

        if last_done is not None and last_done < yesterday_date:
            cur = 0

        lit_today = last_done == today_date
        stage = get_flame_stage(cur)

        card_buf = await render_duo_streak_card(interaction.user, partner, cur, best, lit_today)
        file = discord.File(fp=card_buf, filename=f"duo_streak_{interaction.user.id}_{partner.id}.jpg")

        await interaction.followup.send(
            content=(
                f"{stage['icon']} **AMBANIMESQD DUO STREAK — {interaction.user.mention} × {partner.mention}**\n"
                f"Stage: **{stage['title']}** • **{cur} Days** (Best: {best}d)"
            ),
            file=file,
        )

    @app_commands.command(
        name="leaderboard",
        description="View Top 10 longest Duo Streaks in the server / Lihat Top 10 pasangan streak terlama"
    )
    async def leaderboard_streak(self, interaction: discord.Interaction):
        if not self.pool:
            return await interaction.response.send_message("❌ Database is unavailable.", ephemeral=True)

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
            return await interaction.response.send_message(
                "🕯️ No active Duo Streaks on the board yet. Use `/streak invite @friend` to claim the #1 spot!"
            )

        lines = []
        medals = ["🥇", "🥈", "🥉"]
        for idx, (uid1, uid2, cur, best) in enumerate(valid_rows, start=1):
            m1 = interaction.guild.get_member(uid1)
            m2 = interaction.guild.get_member(uid2)
            n1 = m1.display_name if m1 else f"User({uid1})"
            n2 = m2.display_name if m2 else f"User({uid2})"
            stage = get_flame_stage(cur)
            prefix = medals[idx - 1] if idx <= 3 else f"`#{idx}`"
            lines.append(f"{prefix} **{n1}** × **{n2}** — {stage['icon']} `{cur}d` *(Best: {best}d)*")

        embed = discord.Embed(
            title="🏆 AMBANIMESQD • Top Duo Streaks",
            description="\n".join(lines),
            color=discord.Color.from_rgb(212, 175, 55),
        )
        embed.set_footer(text="Chat or hang out in voice daily with your partner to climb the ranks!")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(
        name="end",
        description="End an active Duo Streak with a partner / Akhiri streak dengan partner"
    )
    @app_commands.describe(partner="Select the partner whose streak you want to end / Pilih partner")
    async def end_streak(self, interaction: discord.Interaction, partner: discord.Member):
        if not self.pool:
            return await interaction.response.send_message("❌ Database is unavailable.", ephemeral=True)

        u1, u2 = normalize_pair(interaction.user.id, partner.id)
        async with self.pool.acquire() as conn:
            deleted = await conn.execute(
                "DELETE FROM public.member_streaks WHERE user1_id = $1 AND user2_id = $2",
                u1, u2,
            )

        if deleted == "DELETE 0":
            return await interaction.response.send_message(
                f"You don't have an active streak with {partner.mention}.",
                ephemeral=True,
            )

        await interaction.response.send_message(
            f"🕯️ Your Duo Streak with {partner.mention} has been ended.",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(StreakCog(bot))