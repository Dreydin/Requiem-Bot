import os
import asyncpg

pool = None


async def connect_database():
    global pool

    if pool is None:
        new_pool = await asyncpg.create_pool(
            dsn=os.environ["DATABASE_URL"],
            min_size=1,
            max_size=5
        )

        try:
            await create_tables(new_pool)
        except Exception:
            await new_pool.close()
            raise

        pool = new_pool
        print("PostgreSQL database connected.")
        print("Database tables are ready.")

    return pool


async def create_tables(db_pool):
    async with db_pool.acquire() as connection:
        async with connection.transaction():

            await connection.execute("""
                CREATE TABLE IF NOT EXISTS characters (
                    character_id BIGSERIAL PRIMARY KEY,
                    guild_id BIGINT NOT NULL,
                    discord_id BIGINT NOT NULL,
                    character_name TEXT NOT NULL,
                    character_class TEXT NOT NULL,
                    specialization TEXT,
                    is_main BOOLEAN DEFAULT TRUE,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    UNIQUE (guild_id, character_id)
                );

                CREATE UNIQUE INDEX IF NOT EXISTS
                    unique_character_name
                ON characters (
                    guild_id, LOWER(character_name)
                );

                CREATE TABLE IF NOT EXISTS raids (
                    raid_id BIGSERIAL PRIMARY KEY,
                    guild_id BIGINT NOT NULL,
                    raid_name TEXT NOT NULL,
                    start_time TIMESTAMPTZ NOT NULL,
                    end_time TIMESTAMPTZ NOT NULL,
                    max_players INTEGER DEFAULT 40,
                    channel_id BIGINT,
                    message_id BIGINT,
                    created_by BIGINT NOT NULL,
                    status TEXT DEFAULT 'scheduled',
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    UNIQUE (guild_id, raid_id),
                    CHECK (end_time > start_time),
                    CHECK (max_players > 0)
                );

                CREATE TABLE IF NOT EXISTS signups (
                    guild_id BIGINT NOT NULL,
                    raid_id BIGINT NOT NULL,
                    character_id BIGINT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN (
                            'confirmed',
                            'tentative',
                            'standby',
                            'absent'
                        )
                    ),
                    notes TEXT,
                    signed_up_at TIMESTAMPTZ DEFAULT NOW(),
                    PRIMARY KEY (raid_id, character_id),
                    FOREIGN KEY (guild_id, raid_id)
                        REFERENCES raids(guild_id, raid_id),
                    FOREIGN KEY (guild_id, character_id)
                        REFERENCES characters(guild_id, character_id)
                );
            """)


async def close_database():
    global pool

    if pool is not None:
        await pool.close()
        pool = None
