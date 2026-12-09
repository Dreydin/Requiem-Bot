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

                CREATE TABLE IF NOT EXISTS dkp_accounts (
                    guild_id BIGINT NOT NULL,
                    discord_id BIGINT NOT NULL,
                    balance BIGINT NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (guild_id, discord_id),
                    CHECK (balance >= 0)
                );

                CREATE TABLE IF NOT EXISTS dkp_transactions (
                    transaction_id BIGSERIAL PRIMARY KEY,
                    guild_id BIGINT NOT NULL,
                    discord_id BIGINT NOT NULL,
                    raid_id BIGINT,
                    amount BIGINT NOT NULL,
                    transaction_type TEXT NOT NULL CHECK (
                        transaction_type IN (
                            'earned',
                            'spent',
                            'adjustment',
                            'refund'
                        )
                    ),
                    reason TEXT NOT NULL,
                    item_name TEXT,
                    balance_after BIGINT NOT NULL,
                    performed_by BIGINT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    available_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    FOREIGN KEY (guild_id, discord_id)
                        REFERENCES dkp_accounts(guild_id, discord_id),
                    FOREIGN KEY (guild_id, raid_id)
                        REFERENCES raids(guild_id, raid_id),
                    CHECK (amount <> 0),
                    CHECK (balance_after >= 0),
                    CHECK (
                        (transaction_type = 'earned' AND amount > 0)
                        OR (transaction_type = 'spent' AND amount < 0)
                        OR (transaction_type = 'refund' AND amount > 0)
                        OR transaction_type = 'adjustment'
                    )
                );

                CREATE INDEX IF NOT EXISTS
                    dkp_transactions_player_idx
                ON dkp_transactions (
                    guild_id, discord_id, created_at
                );

                CREATE UNIQUE INDEX IF NOT EXISTS
                    dkp_unique_raid_award
                ON dkp_transactions (
                    guild_id, discord_id, raid_id
                )
                WHERE transaction_type = 'earned'
                    AND raid_id IS NOT NULL;

                CREATE TABLE IF NOT EXISTS dkp_raid_sessions (
                    guild_id BIGINT NOT NULL,
                    raid_id BIGINT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open'
                        CHECK (status IN ('open', 'awarded')),
                    created_by BIGINT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    awarded_by BIGINT,
                    awarded_at TIMESTAMPTZ,
                    PRIMARY KEY (guild_id, raid_id),
                    FOREIGN KEY (guild_id, raid_id)
                        REFERENCES raids(guild_id, raid_id),
                    CHECK (
                        (
                            status = 'open'
                            AND awarded_by IS NULL
                            AND awarded_at IS NULL
                        )
                        OR (
                            status = 'awarded'
                            AND awarded_by IS NOT NULL
                            AND awarded_at IS NOT NULL
                        )
                    )
                );

                CREATE TABLE IF NOT EXISTS dkp_attendance (
                    guild_id BIGINT NOT NULL,
                    raid_id BIGINT NOT NULL,
                    discord_id BIGINT NOT NULL,
                    character_name TEXT NOT NULL,
                    added_by BIGINT NOT NULL,
                    added_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    awarded_dkp INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (
                        guild_id, raid_id, discord_id
                    ),
                    FOREIGN KEY (guild_id, raid_id)
                        REFERENCES dkp_raid_sessions(
                            guild_id, raid_id
                        ),
                    CHECK (
                        awarded_dkp BETWEEN 0 AND 30
                    )
                );

                CREATE INDEX IF NOT EXISTS
                    dkp_attendance_player_idx
                ON dkp_attendance (
                    guild_id, discord_id
                );
            """)


async def close_database():
    global pool

    if pool is not None:
        await pool.close()
        pool = None
