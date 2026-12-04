import os
import sqlite3
import asyncpg
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
SQLITE_PATH = "database.db"

_pool: asyncpg.Pool | None = None


async def init_db_pool():
    """Membuka koneksi pool ringan ke Supabase & otomatis memigrasikan data lama dari SQLite."""
    global _pool
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL belum diisi di file .env!")

    use_ssl = "require" if ("localhost" not in DATABASE_URL and "127.0.0.1" not in DATABASE_URL) else None

    _pool = await asyncpg.create_pool(
        dsn=DATABASE_URL,
        min_size=1,
        max_size=3,
        statement_cache_size=0,
        ssl=use_ssl
    )
    await migrate_sqlite_to_supabase()


async def close_db_pool():
    """Menutup koneksi pool saat bot dimatikan."""
    global _pool
    if _pool:
        await _pool.close()
        _pool = None


async def migrate_sqlite_to_supabase():
    """Memindahkan data member lama dari database.db lokal ke Supabase agar nomor urut tetap lanjut."""
    if not _pool or not os.path.exists(SQLITE_PATH):
        return

    try:
        conn_sq = sqlite3.connect(SQLITE_PATH)
        cur = conn_sq.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='members'")
        if not cur.fetchone():
            conn_sq.close()
            return

        cur.execute("""
            SELECT user_id, member_number, asal, gender, umur_zodiak, waifu_husbu, biodata
            FROM members
        """)
        rows = cur.fetchall()
        conn_sq.close()
    except Exception as e:
        print(f"Lewati migrasi SQLite: {e}")
        return

    if not rows:
        return

    async with _pool.acquire() as conn:
        for user_id, member_number, asal, gender, umur_zodiak, waifu_husbu, biodata in rows:
            await conn.execute("""
                INSERT INTO members (user_id, member_number, asal, gender, umur_zodiak, waifu_husbu, biodata)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                ON CONFLICT (user_id) DO NOTHING
            """, user_id, member_number, asal, gender, umur_zodiak, waifu_husbu, biodata)

    print(f"Sinkronisasi selesai: {len(rows)} data member lama dicek/dimigrasikan ke Supabase.")


async def save_member_data(
    member,
    asal: str,
    gender: str,
    umur_zodiak: str,
    waifu_husbu: str,
    biodata: str,
    roles_list: list[str]
) -> int:
    """Simpan atau perbarui data KTP + profil member di Supabase, lalu kembalikan member_number."""
    if not _pool:
        raise RuntimeError("Koneksi Supabase belum aktif.")

    avatar_url = member.display_avatar.with_format("png").with_size(256).url
    roles_str = ", ".join(roles_list)

    async with _pool.acquire() as conn:
        async with conn.transaction():
            existing_num = await conn.fetchval(
                "SELECT member_number FROM members WHERE user_id = $1",
                member.id
            )

            if existing_num is not None:
                await conn.execute("""
                    UPDATE members
                    SET username = $1,
                        display_name = $2,
                        avatar_url = $3,
                        asal = $4,
                        gender = $5,
                        umur_zodiak = $6,
                        waifu_husbu = $7,
                        biodata = $8,
                        roles = $9,
                        joined_at = COALESCE($10, joined_at),
                        updated_at = NOW()
                    WHERE user_id = $11
                """,
                    member.name, member.display_name, avatar_url,
                    asal, gender, umur_zodiak, waifu_husbu, biodata,
                    roles_str, member.joined_at, member.id
                )
                return existing_num

            next_number = await conn.fetchval(
                "SELECT COALESCE(MAX(member_number), 0) + 1 FROM members"
            )
            await conn.execute("""
                INSERT INTO members (
                    user_id, member_number, username, display_name, avatar_url,
                    asal, gender, umur_zodiak, waifu_husbu, biodata, roles, joined_at
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
            """,
                member.id, next_number, member.name, member.display_name, avatar_url,
                asal, gender, umur_zodiak, waifu_husbu, biodata, roles_str, member.joined_at
            )
            return next_number


async def get_member_data(user_id: int):
    """Ambil data KTP member dari Supabase dalam format tuple yang sama dengan versi lama."""
    if not _pool:
        raise RuntimeError("Koneksi Supabase belum aktif.")

    async with _pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT member_number, asal, gender, umur_zodiak, waifu_husbu, biodata
            FROM members WHERE user_id = $1
        """, user_id)

    if not row:
        return None
    return (
        row["member_number"],
        row["asal"],
        row["gender"],
        row["umur_zodiak"],
        row["waifu_husbu"],
        row["biodata"]
    )


async def sync_member_profile(member, roles_list: list[str]):
    """Perbarui avatar, nama, dan role member di Supabase saat mereka menjalankan /ktp atau !sync_web."""
    if not _pool:
        return

    avatar_url = member.display_avatar.with_format("png").with_size(256).url
    roles_str = ", ".join(roles_list)

    async with _pool.acquire() as conn:
        await conn.execute("""
            UPDATE members
            SET username = $1,
                display_name = $2,
                avatar_url = $3,
                roles = $4,
                joined_at = COALESCE($5, joined_at),
                updated_at = NOW()
            WHERE user_id = $6
        """, member.name, member.display_name, avatar_url, roles_str, member.joined_at, member.id)


async def get_all_member_ids() -> list[int]:
    """Mengambil seluruh user_id yang terdaftar di Supabase untuk sinkronisasi massal ke web."""
    if not _pool:
        return []
    async with _pool.acquire() as conn:
        rows = await conn.fetch("SELECT user_id FROM members ORDER BY member_number ASC")
    return [r["user_id"] for r in rows]