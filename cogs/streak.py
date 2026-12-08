import os
from datetime import date, datetime, timedelta, timezone

import asyncpg
import discord
from discord import app_commands
from discord.ext import commands

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

daily_active_cache: dict[int, str] = {}
WIB = timezone(timedelta(hours=7))


def get_wib_dates() -> tuple[date, date, str]:
    now = datetime.now(WIB)
    today_date = now.date()
    yesterday_date = today_date - timedelta(days=1)
    return today_date, yesterday_date, today_date.strftime("%Y-%m-%d")


class StreakCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.pool: asyncpg.Pool | None = None

    async def cog_load(self):
        if DATABASE_URL:
            self.pool = await asyncpg.create_pool(
                dsn=DATABASE_URL,
                min_size=1,
                max_size=3,
                statement_cache_size=0,
            )

    async def cog_unload(self):
        if self.pool:
            await self.pool.close()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild or len(message.content.strip()) < 2:
            return
        if not self.pool:
            return

        user_id = message.author.id
        today_date, yesterday_date, today_str = get_wib_dates()

        if daily_active_cache.get(user_id) == today_str:
            return

        try:
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT current_streak, longest_streak, last_active_date, total_active_days
                    FROM public.members
                    WHERE user_id = $1
                    """,
                    user_id,
                )

                if not row:
                    daily_active_cache[user_id] = today_str
                    return

                last_date = row["last_active_date"]
                current_streak = row["current_streak"] or 0
                longest_streak = row["longest_streak"] or 0
                total_days = row["total_active_days"] or 0

                if last_date == today_date:
                    daily_active_cache[user_id] = today_str
                    return

                if last_date == yesterday_date:
                    new_streak = current_streak + 1
                else:
                    new_streak = 1

                new_longest = max(longest_streak, new_streak)
                new_total = total_days + 1

                await conn.execute(
                    """
                    UPDATE public.members
                    SET current_streak = $1,
                        longest_streak = $2,
                        last_active_date = $3,
                        total_active_days = $4
                    WHERE user_id = $5
                    """,
                    new_streak,
                    new_longest,
                    today_date,
                    new_total,
                    user_id,
                )

            daily_active_cache[user_id] = today_str
            await message.add_reaction("🔥")

        except Exception as e:
            print(f"[Streak Error] Failed updating streak for {user_id}: {e}")

    @app_commands.command(
        name="streak",
        description="Check your daily activity streak / Cek status streak harianmu"
    )
    @app_commands.describe(member="Select a member (leave blank for yourself) / Pilih member")
    async def check_streak(self, interaction: discord.Interaction, member: discord.Member | None = None):
        if not self.pool:
            return await interaction.response.send_message(
                "❌ Database is not connected. *(Database belum terhubung.)*",
                ephemeral=True,
            )

        target = member or interaction.user
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT member_number, current_streak, longest_streak, total_active_days
                FROM public.members
                WHERE user_id = $1
                """,
                target.id,
            )

        if not row:
            await interaction.response.send_message(
                f"❌ **{target.display_name}** is not registered in the Member Pass database yet.\n"
                f"*(Belum terdaftar di database KTP. Silakan isi intro terlebih dahulu!)*",
                ephemeral=True,
            )
            return

        cur = row["current_streak"] or 0
        best = row["longest_streak"] or 0
        total = row["total_active_days"] or 0
        no_anggota = row["member_number"] or "-"

        embed = discord.Embed(
            title=f"🔥 Activity Streak — {target.display_name}",
            description=f"Member Pass No: **#{no_anggota:03d}**" if isinstance(no_anggota, int) else f"Member Pass: **#{no_anggota}**",
            color=discord.Color.from_rgb(212, 175, 55),
        )
        embed.set_thumbnail(url=target.display_avatar.url)
        embed.add_field(
            name="Current Streak / Streak Aktif",
            value=f"**{cur} Days / Hari** 🔥",
            inline=True,
        )
        embed.add_field(
            name="Best Record / Rekor Terpanjang",
            value=f"**{best} Days / Hari** 🏆",
            inline=True,
        )
        embed.add_field(
            name="Total Active / Total Aktif",
            value=f"**{total} Days / Hari** 📅",
            inline=True,
        )
        embed.set_footer(text="AMBANIMESQD • Resets daily at 00:00 WIB (UTC+7)")

        await interaction.response.send_message(embed=embed)

    @app_commands.command(
        name="topstreak",
        description="View top 10 active streak members / Lihat 10 member dengan streak terpanjang"
    )
    async def top_streak(self, interaction: discord.Interaction):
        if not self.pool:
            return await interaction.response.send_message(
                "❌ Database is not connected. *(Database belum terhubung.)*",
                ephemeral=True,
            )

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT display_name, current_streak, longest_streak
                FROM public.members
                WHERE current_streak > 0
                ORDER BY current_streak DESC, longest_streak DESC
                LIMIT 10
                """
            )

        if not rows:
            await interaction.response.send_message(
                "No active streaks recorded yet. Start chatting to ignite your flame! 🔥\n"
                "*(Belum ada data streak aktif. Ayo mulai chat di server!)*"
            )
            return

        lines = []
        for idx, row in enumerate(rows, start=1):
            nama = row["display_name"] or "Member"
            cur = row["current_streak"] or 0
            best = row["longest_streak"] or 0
            medal = "🥇" if idx == 1 else "🥈" if idx == 2 else "🥉" if idx == 3 else f"`#{idx}`"
            lines.append(f"{medal} **{nama}** — `{cur}d` (Best: {best}d)")

        embed = discord.Embed(
            title="🏆 AMBANIMESQD Streak Leaderboard",
            description="\n".join(lines),
            color=discord.Color.from_rgb(212, 175, 55),
        )
        embed.set_footer(text="Chat daily to keep your flame alive! • Kirim pesan setiap hari untuk menjaga streak!")
        await interaction.response.send_message(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(StreakCog(bot))