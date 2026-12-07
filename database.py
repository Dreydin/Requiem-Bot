import os
import asyncpg

pool = None


async def connect_database():
    global pool

    if pool is None:
        pool = await asyncpg.create_pool(
            dsn=os.environ["DATABASE_URL"],
            min_size=1,
            max_size=5
        )

        print("PostgreSQL database connected.")

    return pool


async def close_database():
    global pool

    if pool is not None:
        await pool.close()
        pool = None
