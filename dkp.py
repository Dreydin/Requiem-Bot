import asyncio
import discord
from discord import app_commands
from discord.ext import commands
from database import connect_database


class DKP(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    async def character_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str
    ):
        async def search():
            pool = await connect_database()

            async with pool.acquire() as conn:
                return await conn.fetch(
                    """
                    SELECT character_name, is_main
                    FROM characters
                    WHERE guild_id = $1
                    AND strpos(
                        LOWER(character_name),
                        LOWER($2)
                    ) > 0
                    ORDER BY character_name
                    LIMIT 25
                    """,
                    interaction.guild_id,
                    current.strip()
                )

        try:
            records = await asyncio.wait_for(
                search(), timeout=2
            )

            return [
                app_commands.Choice(
                    name=(
                        f'{record["character_name"]} '
                        f'({"Main" if record["is_main"] else "Alt"})'
                    )[:100],
                    value=record["character_name"]
                )
                for record in records
            ]

        except Exception as error:
            print(f"DKP AUTOCOMPLETE ERROR: {error}")
            return []

    async def resolve_player(
        self,
        interaction,
        conn,
        character
    ):
        if character is None:
            return (
                interaction.user.id,
                interaction.user.display_name
            )

        record = await conn.fetchrow(
            """
            SELECT discord_id, character_name
            FROM characters
            WHERE guild_id = $1
            AND LOWER(character_name) = LOWER($2)
            """,
            interaction.guild_id,
            character.strip()
        )

        if record is None:
            return None

        return (
            record["discord_id"],
            record["character_name"]
        )

    @app_commands.command(
        name="dkp_balance",
        description="View a player's DKP balance"
    )
    @app_commands.guild_only()
    @app_commands.describe(
        character="Search by registered character name"
    )
    @app_commands.autocomplete(
        character=character_autocomplete
    )
    async def dkp_balance(
        self,
        interaction: discord.Interaction,
        character: str = None
    ):
        await interaction.response.defer(ephemeral=True)

        try:
            pool = await connect_database()

            async with pool.acquire() as conn:

                target = await self.resolve_player(
                    interaction, conn, character
                )

                if target is None:
                    await interaction.followup.send(
                        "Registered character not found."
                    )
                    return

                player_id, player_name = target

                funds = await conn.fetchrow(
                    """
                    SELECT COALESCE((SELECT balance FROM dkp_accounts
                        WHERE guild_id=$1 AND discord_id=$2),0) AS balance,
                    COALESCE((SELECT SUM(amount) FROM dkp_transactions
                        WHERE guild_id=$1 AND discord_id=$2
                        AND transaction_type='earned' AND available_at>NOW()),0) AS locked,
                    COALESCE((SELECT SUM(highest_bid) FROM dkp_auctions
                        WHERE guild_id=$1 AND highest_bidder=$2
                        AND status='open'),0) AS reserved
                    """, interaction.guild_id, player_id
                )
                balance, locked, reserved = (int(funds[k]) for k in ('balance','locked','reserved'))

            embed = discord.Embed(
                title="The Ledger | DKP Balance",
                color=0x8B1A1A
            )

            embed.add_field(
                name="Player",
                value=player_name,
                inline=False
            )

            embed.add_field(
                name="Total DKP",
                value=str(balance or 0),
                inline=False
            )

            for label, value in (
                ("Locked DKP", locked),
                ("Reserved DKP", reserved),
                ("Available DKP", max(0, balance - locked - reserved))
            ):
                embed.add_field(name=label, value=str(value), inline=False)

            embed.set_footer(
                text="Requiem Ultionis | The Ledger"
            )

            await interaction.followup.send(embed=embed)

        except Exception as error:
            print(f"DKP BALANCE ERROR: {error}")
            await interaction.followup.send(
                "Unable to retrieve DKP balance."
            )

    @app_commands.command(
        name="dkp_adjust",
        description="Leadership DKP adjustment"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.describe(
        character="Registered character receiving the adjustment",
        amount="Positive to add, negative to remove",
        reason="Reason for the adjustment"
    )
    @app_commands.autocomplete(
        character=character_autocomplete
    )
    async def dkp_adjust(
        self,
        interaction: discord.Interaction,
        character: str,
        amount: app_commands.Range[int, -1000000, 1000000],
        reason: str
    ):
        await interaction.response.defer(ephemeral=True)

        reason = reason.strip()

        if amount == 0:
            await interaction.followup.send(
                "Adjustment cannot be zero."
            )
            return

        if not reason or len(reason) > 300:
            await interaction.followup.send(
                "Provide a reason of 1 to 300 characters."
            )
            return

        try:
            pool = await connect_database()

            async with pool.acquire() as conn:

                target = await self.resolve_player(
                    interaction, conn, character
                )

                if target is None:
                    await interaction.followup.send(
                        "Registered character not found."
                    )
                    return

                player_id, player_name = target

                member = interaction.guild.get_member(
                    player_id
                )

                if member is None:
                    try:
                        member = await interaction.guild.fetch_member(
                            player_id
                        )
                    except discord.NotFound:
                        await interaction.followup.send(
                            "Player is no longer in the server."
                        )
                        return

                if member.bot:
                    await interaction.followup.send(
                        "Bots cannot receive DKP."
                    )
                    return

                async with conn.transaction():

                    await conn.execute(
                        """
                        INSERT INTO dkp_accounts (
                            guild_id, discord_id
                        )
                        VALUES ($1, $2)
                        ON CONFLICT DO NOTHING
                        """,
                        interaction.guild_id,
                        player_id
                    )

                    balance = await conn.fetchval(
                        """
                        SELECT balance
                        FROM dkp_accounts
                        WHERE guild_id = $1
                        AND discord_id = $2
                        FOR UPDATE
                        """,
                        interaction.guild_id,
                        player_id
                    )

                    new_balance = balance + amount

                    locked = await conn.fetchval(
                        """
                        SELECT COALESCE(SUM(amount), 0)
                        FROM dkp_transactions
                        WHERE guild_id = $1
                        AND discord_id = $2
                        AND transaction_type = 'earned'
                        AND available_at > NOW()
                        """,
                        interaction.guild_id,
                        player_id
                    )

                    reserved = await conn.fetchval(
                        """
                        SELECT COALESCE(SUM(highest_bid), 0)
                        FROM dkp_auctions
                        WHERE guild_id=$1 AND highest_bidder=$2
                        AND status='open'
                        """, interaction.guild_id, player_id
                    )
                    if new_balance < 0 or (
                        amount < 0 and new_balance < locked + reserved
                    ):
                        await interaction.followup.send(
                            "Insufficient available DKP."
                        )
                        return

                    await conn.execute(
                        """
                        UPDATE dkp_accounts
                        SET balance = $3,
                            updated_at = NOW()
                        WHERE guild_id = $1
                        AND discord_id = $2
                        """,
                        interaction.guild_id,
                        player_id,
                        new_balance
                    )

                    await conn.execute(
                        """
                        INSERT INTO dkp_transactions (
                            guild_id,
                            discord_id,
                            amount,
                            transaction_type,
                            reason,
                            balance_after,
                            performed_by
                        )
                        VALUES (
                            $1, $2, $3, 'adjustment',
                            $4, $5, $6
                        )
                        """,
                        interaction.guild_id,
                        player_id,
                        amount,
                        reason,
                        new_balance,
                        interaction.user.id
                    )

            embed = discord.Embed(
                title="The Ledger | DKP Adjustment",
                color=0x8B1A1A
            )

            embed.add_field(
                name="Player",
                value=player_name,
                inline=False
            )

            embed.add_field(
                name="Adjustment",
                value=f"{amount:+d} DKP"
            )

            embed.add_field(
                name="New Balance",
                value=f"{new_balance} DKP"
            )

            embed.add_field(
                name="Reason",
                value=reason,
                inline=False
            )

            embed.add_field(
                name="Authorized By",
                value=interaction.user.display_name,
                inline=False
            )

            embed.set_footer(
                text="Requiem Ultionis | The Ledger"
            )

            await interaction.followup.send(embed=embed)

        except Exception as error:
            print(f"DKP ADJUSTMENT ERROR: {error}")
            await interaction.followup.send(
                "Unable to complete DKP adjustment. "
                "Check the balance and history before retrying."
            )

    @dkp_adjust.error
    async def dkp_adjust_error(
        self,
        interaction,
        error
    ):
        if isinstance(
            error,
            app_commands.MissingPermissions
        ):
            await interaction.response.send_message(
                "Only authorized leadership can adjust DKP.",
                ephemeral=True
            )
        else:
            raise error

    @app_commands.command(
        name="dkp_history",
        description="View recent DKP transactions"
    )
    @app_commands.guild_only()
    @app_commands.describe(
        character="Search by registered character name"
    )
    @app_commands.autocomplete(
        character=character_autocomplete
    )
    async def dkp_history(
        self,
        interaction: discord.Interaction,
        character: str = None
    ):
        await interaction.response.defer(ephemeral=True)

        try:
            pool = await connect_database()

            async with pool.acquire() as conn:

                target = await self.resolve_player(
                    interaction, conn, character
                )

                if target is None:
                    await interaction.followup.send(
                        "Registered character not found."
                    )
                    return

                player_id, player_name = target

                records = await conn.fetch(
                    """
                    SELECT amount,
                           transaction_type,
                           reason,
                           balance_after,
                           created_at
                    FROM dkp_transactions
                    WHERE guild_id = $1
                    AND discord_id = $2
                    ORDER BY transaction_id DESC
                    LIMIT 10
                    """,
                    interaction.guild_id,
                    player_id
                )

            embed = discord.Embed(
                title="The Ledger | Transaction History",
                description=player_name,
                color=0x8B1A1A
            )

            if not records:
                embed.add_field(
                    name="History",
                    value="No DKP transactions recorded."
                )

            for record in records:

                timestamp = int(
                    record["created_at"].timestamp()
                )

                embed.add_field(
                    name=(
                        f'{record["amount"]:+d} DKP | '
                        f'{record["transaction_type"].title()}'
                    ),
                    value=(
                        f'{record["reason"][:300]}\n'
                        f'Balance: {record["balance_after"]} DKP\n'
                        f'<t:{timestamp}:f>'
                    ),
                    inline=False
                )

            embed.set_footer(
                text="Requiem Ultionis | The Ledger"
            )

            await interaction.followup.send(embed=embed)

        except Exception as error:
            print(f"DKP HISTORY ERROR: {error}")
            await interaction.followup.send(
                "Unable to retrieve DKP history."
            )

    async def raid_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str
    ):
        from zoneinfo import ZoneInfo

        async def search():
            pool = await connect_database()

            async with pool.acquire() as conn:
                return await conn.fetch(
                    """
                    SELECT raid_id, raid_name, start_time
                    FROM raids
                    WHERE guild_id = $1
                    AND status = 'scheduled'
                    AND (
                        strpos(LOWER(raid_name), LOWER($2)) > 0
                        OR strpos(raid_id::text, $2) > 0
                    )
                    ORDER BY start_time DESC
                    LIMIT 25
                    """,
                    interaction.guild_id,
                    current.strip()
                )

        try:
            records = await asyncio.wait_for(
                search(), timeout=2
            )

            choices = []

            for record in records:
                date = record["start_time"].astimezone(
                    ZoneInfo("America/Denver")
                ).strftime("%m/%d/%Y %I:%M %p")

                choices.append(
                    app_commands.Choice(
                        name=(
                            f'#{record["raid_id"]} | '
                            f'{record["raid_name"]} | {date}'
                        )[:100],
                        value=str(record["raid_id"])
                    )
                )

            return choices

        except Exception as error:
            print(f"DKP RAID SEARCH ERROR: {error}")
            return []

    @app_commands.command(
        name="dkp_attendance",
        description="Load or review raid attendance"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.autocomplete(raid=raid_autocomplete)
    async def dkp_attendance(
        self,
        interaction: discord.Interaction,
        raid: str
    ):
        await interaction.response.defer(ephemeral=True)

        try:
            raid_id = int(raid)

            if not 0 < raid_id < 2**63:
                raise ValueError

        except ValueError:
            await interaction.followup.send(
                "Select a valid raid."
            )
            return

        guild_id = interaction.guild_id

        try:
            pool = await connect_database()

            async with pool.acquire() as conn:
                async with conn.transaction():

                    raid_record = await conn.fetchrow(
                        """
                        SELECT raid_name, status
                        FROM raids
                        WHERE guild_id = $1
                        AND raid_id = $2
                        FOR UPDATE
                        """,
                        guild_id,
                        raid_id
                    )

                    if not raid_record:
                        await interaction.followup.send(
                            "Raid not found."
                        )
                        return

                    if raid_record["status"] != "scheduled":
                        await interaction.followup.send(
                            "This raid is unavailable."
                        )
                        return

                    created = await conn.fetchval(
                        """
                        INSERT INTO dkp_raid_sessions (
                            guild_id, raid_id, created_by
                        )
                        VALUES ($1, $2, $3)
                        ON CONFLICT DO NOTHING
                        RETURNING raid_id
                        """,
                        guild_id,
                        raid_id,
                        interaction.user.id
                    )

                    session = await conn.fetchrow(
                        """
                        SELECT status
                        FROM dkp_raid_sessions
                        WHERE guild_id = $1
                        AND raid_id = $2
                        FOR UPDATE
                        """,
                        guild_id,
                        raid_id
                    )

                    if created is not None:
                        await conn.execute(
                            """
                            INSERT INTO dkp_attendance (
                                guild_id,
                                raid_id,
                                discord_id,
                                character_name,
                                added_by
                            )
                            SELECT DISTINCT ON (c.discord_id)
                                s.guild_id,
                                s.raid_id,
                                c.discord_id,
                                c.character_name,
                                $3
                            FROM signups s
                            JOIN characters c
                                ON c.character_id = s.character_id
                                AND c.guild_id = s.guild_id
                            WHERE s.guild_id = $1
                            AND s.raid_id = $2
                            AND s.status = 'confirmed'
                            ORDER BY c.discord_id,
                                     s.signed_up_at DESC,
                                     c.character_id
                            ON CONFLICT DO NOTHING
                            """,
                            guild_id,
                            raid_id,
                            interaction.user.id
                        )

                    records = await conn.fetch(
                        """
                        SELECT character_name, awarded_dkp
                        FROM dkp_attendance
                        WHERE guild_id = $1
                        AND raid_id = $2
                        ORDER BY LOWER(character_name)
                        """,
                        guild_id,
                        raid_id
                    )

            awarded = session["status"] == "awarded"

            embed = discord.Embed(
                title="The Ledger | Raid Attendance",
                description=(
                    f'**{raid_record["raid_name"]}**\n'
                    f'Raid #{raid_id}\n'
                    f'Players: {len(records)}\n'
                    f'Status: {session["status"].title()}'
                ),
                color=0x8B1A1A
            )

            if not records:
                embed.add_field(
                    name="Attendance",
                    value="No players recorded.",
                    inline=False
                )

            for start in range(0, len(records), 10):
                group = records[start:start + 10]
                lines = []

                for index, record in enumerate(
                    group, start=start + 1
                ):
                    name = discord.utils.escape_markdown(
                        record["character_name"]
                    )

                    line = f"{index}. {name}"

                    if awarded:
                        line += (
                            f' — {record["awarded_dkp"]} DKP'
                        )

                    lines.append(line)

                if len(embed.fields) >= 5:
                    break

                embed.add_field(
                    name="Attendance Roster",
                    value="\n".join(lines),
                    inline=False
                )

            if len(records) > 50:
                embed.add_field(
                    name="Notice",
                    value="Only the first 50 players are displayed.",
                    inline=False
                )

            if not awarded:
                embed.add_field(
                    name="Leadership Controls",
                    value=(
                        "/dkp_attendance_add\n"
                        "/dkp_attendance_remove\n\n"
                        "No DKP has been awarded."
                    ),
                    inline=False
                )

            embed.set_footer(
                text="Requiem Ultionis | The Ledger"
            )

            await interaction.followup.send(embed=embed)

        except Exception as error:
            print(f"DKP ATTENDANCE ERROR: {error}")
            await interaction.followup.send(
                "Unable to retrieve raid attendance."
            )

    async def change_attendance(
        self,
        interaction,
        raid,
        character,
        add
    ):
        await interaction.response.defer(ephemeral=True)

        try:
            raid_id = int(raid)

            if not 0 < raid_id < 2**63:
                raise ValueError

        except ValueError:
            await interaction.followup.send(
                "Select a valid raid."
            )
            return

        guild_id = interaction.guild_id

        try:
            pool = await connect_database()

            async with pool.acquire() as conn:
                async with conn.transaction():

                    session = await conn.fetchrow(
                        """
                        SELECT status
                        FROM dkp_raid_sessions
                        WHERE guild_id = $1
                        AND raid_id = $2
                        FOR UPDATE
                        """,
                        guild_id,
                        raid_id
                    )

                    if session is None:
                        await interaction.followup.send(
                            "Load attendance using "
                            "/dkp_attendance first."
                        )
                        return

                    if session["status"] != "open":
                        await interaction.followup.send(
                            "Attendance is locked because "
                            "DKP has already been awarded."
                        )
                        return

                    target = await self.resolve_player(
                        interaction,
                        conn,
                        character
                    )

                    if target is None and not add:
                        record = await conn.fetchrow(
                            """
                            SELECT discord_id, character_name
                            FROM dkp_attendance
                            WHERE guild_id = $1
                            AND raid_id = $2
                            AND LOWER(character_name) = LOWER($3)
                            """,
                            guild_id,
                            raid_id,
                            character.strip()
                        )

                        if record:
                            target = (
                                record["discord_id"],
                                record["character_name"]
                            )

                    if target is None:
                        await interaction.followup.send(
                            "Character not found."
                        )
                        return

                    player_id, player_name = target

                    if add:
                        existing = await conn.fetchval(
                            """
                            SELECT character_name
                            FROM dkp_attendance
                            WHERE guild_id = $1
                            AND raid_id = $2
                            AND discord_id = $3
                            """,
                            guild_id,
                            raid_id,
                            player_id
                        )

                        if existing is not None:
                            await interaction.followup.send(
                                f"{existing} is already recorded. "
                                "Each player can only appear once."
                            )
                            return

                        await conn.execute(
                            """
                            INSERT INTO dkp_attendance (
                                guild_id,
                                raid_id,
                                discord_id,
                                character_name,
                                added_by
                            )
                            VALUES ($1, $2, $3, $4, $5)
                            """,
                            guild_id,
                            raid_id,
                            player_id,
                            player_name,
                            interaction.user.id
                        )

                        message = (
                            f"**{player_name}** added to attendance."
                        )

                    else:
                        removed = await conn.fetchval(
                            """
                            DELETE FROM dkp_attendance
                            WHERE guild_id = $1
                            AND raid_id = $2
                            AND discord_id = $3
                            RETURNING character_name
                            """,
                            guild_id,
                            raid_id,
                            player_id
                        )

                        if removed is None:
                            await interaction.followup.send(
                                "Player is not on the attendance roster."
                            )
                            return

                        message = (
                            f"**{removed}** removed from attendance."
                        )

                    total = await conn.fetchval(
                        """
                        SELECT COUNT(*)
                        FROM dkp_attendance
                        WHERE guild_id = $1
                        AND raid_id = $2
                        """,
                        guild_id,
                        raid_id
                    )

            await interaction.followup.send(
                f"{message}\n"
                f"Total attendance: {total}\n"
                "No DKP balances have been changed."
            )

        except Exception as error:
            print(f"DKP ATTENDANCE CHANGE ERROR: {error}")
            await interaction.followup.send(
                "Unable to update attendance. "
                "Review the roster before retrying."
            )

    @app_commands.command(
        name="dkp_attendance_add",
        description="Add a player to raid attendance"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.autocomplete(
        raid=raid_autocomplete,
        character=character_autocomplete
    )
    async def dkp_attendance_add(
        self,
        interaction: discord.Interaction,
        raid: str,
        character: str
    ):
        await self.change_attendance(
            interaction,
            raid,
            character,
            True
        )

    @app_commands.command(
        name="dkp_attendance_remove",
        description="Remove a player from raid attendance"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.autocomplete(
        raid=raid_autocomplete,
        character=character_autocomplete
    )
    async def dkp_attendance_remove(
        self,
        interaction: discord.Interaction,
        raid: str,
        character: str
    ):
        await self.change_attendance(
            interaction,
            raid,
            character,
            False
        )

    @dkp_attendance.error
    @dkp_attendance_add.error
    @dkp_attendance_remove.error
    async def attendance_error(
        self,
        interaction,
        error
    ):
        if isinstance(
            error,
            app_commands.MissingPermissions
        ):
            await interaction.response.send_message(
                "Only authorized leadership can manage attendance.",
                ephemeral=True
            )
        else:
            raise error
    @app_commands.command(
        name="dkp_award",
        description="Preview or award raid attendance DKP"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.autocomplete(raid=raid_autocomplete)
    @app_commands.describe(
        raid="Select the raid",
        confirm="True to award DKP; False to preview"
    )
    async def dkp_award(
        self,
        interaction: discord.Interaction,
        raid: str,
        confirm: bool = False
    ):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo

        await interaction.response.defer(ephemeral=True)

        mountain = ZoneInfo("America/Denver")
        guild_id = interaction.guild_id

        try:
            raid_id = int(raid)

            if not 0 < raid_id < 2**63:
                raise ValueError

        except ValueError:
            await interaction.followup.send(
                "Select a valid raid."
            )
            return

        try:
            pool = await connect_database()

            async with pool.acquire() as conn:
                async with conn.transaction():

                    raid_record = await conn.fetchrow(
                        """
                        SELECT raid_name, start_time,
                               end_time, status
                        FROM raids
                        WHERE guild_id = $1
                        AND raid_id = $2
                        FOR UPDATE
                        """,
                        guild_id,
                        raid_id
                    )

                    if raid_record is None:
                        await interaction.followup.send(
                            "Raid not found."
                        )
                        return

                    if raid_record["status"] != "scheduled":
                        await interaction.followup.send(
                            "This raid is unavailable."
                        )
                        return

                    session = await conn.fetchrow(
                        """
                        SELECT status
                        FROM dkp_raid_sessions
                        WHERE guild_id = $1
                        AND raid_id = $2
                        FOR UPDATE
                        """,
                        guild_id,
                        raid_id
                    )

                    if session is None:
                        await interaction.followup.send(
                            "Load attendance using "
                            "/dkp_attendance first."
                        )
                        return

                    if session["status"] == "awarded":
                        await interaction.followup.send(
                            "DKP has already been awarded "
                            "for this raid."
                        )
                        return

                    raid_name = raid_record["raid_name"]

                    is_test = "test" in raid_name.casefold()

                    if confirm and is_test:
                        await interaction.followup.send(
                            "Test raids cannot distribute "
                            "real DKP. Use preview mode."
                        )
                        return

                    if (
                        confirm
                        and datetime.now(mountain)
                        < raid_record["end_time"]
                    ):
                        await interaction.followup.send(
                            "DKP cannot be awarded before "
                            "the scheduled raid ends."
                        )
                        return

                    attendance = await conn.fetch(
                        """
                        SELECT discord_id, character_name
                        FROM dkp_attendance
                        WHERE guild_id = $1
                        AND raid_id = $2
                        ORDER BY discord_id
                        """,
                        guild_id,
                        raid_id
                    )

                    if not attendance:
                        await interaction.followup.send(
                            "No players are recorded "
                            "for this raid."
                        )
                        return

                    raid_start = raid_record[
                        "start_time"
                    ].astimezone(mountain)

                    raid_end = raid_record[
                        "end_time"
                    ].astimezone(mountain)

                    days_since_tuesday = (
                        raid_start.weekday() - 1
                    ) % 7

                    week_start = (
                        raid_start - timedelta(
                            days=days_since_tuesday
                        )
                    ).replace(
                        hour=7,
                        minute=0,
                        second=0,
                        microsecond=0
                    )

                    if raid_start < week_start:
                        week_start -= timedelta(days=7)

                    week_end = week_start + timedelta(
                        days=7
                    )

                    midnight = (
                        raid_start + timedelta(days=1)
                    ).replace(
                        hour=0,
                        minute=0,
                        second=0,
                        microsecond=0
                    )

                    available_at = max(
                        midnight,
                        raid_end
                    )

                    results = []
                    total_awarded = 0

                    for player in attendance:

                        player_id = player["discord_id"]
                        player_name = player["character_name"]

                        if confirm:
                            await conn.execute(
                                """
                                INSERT INTO dkp_accounts (
                                    guild_id, discord_id
                                )
                                VALUES ($1, $2)
                                ON CONFLICT DO NOTHING
                                """,
                                guild_id,
                                player_id
                            )

                            balance = await conn.fetchval(
                                """
                                SELECT balance
                                FROM dkp_accounts
                                WHERE guild_id = $1
                                AND discord_id = $2
                                FOR UPDATE
                                """,
                                guild_id,
                                player_id
                            )

                        else:
                            balance = await conn.fetchval(
                                """
                                SELECT balance
                                FROM dkp_accounts
                                WHERE guild_id = $1
                                AND discord_id = $2
                                """,
                                guild_id,
                                player_id
                            )

                        balance = balance or 0

                        already_earned = await conn.fetchval(
                            """
                            SELECT COALESCE(
                                SUM(t.amount), 0
                            )
                            FROM dkp_transactions t
                            JOIN raids r
                                ON r.guild_id = t.guild_id
                                AND r.raid_id = t.raid_id
                            WHERE t.guild_id = $1
                            AND t.discord_id = $2
                            AND t.transaction_type = 'earned'
                            AND r.start_time >= $3
                            AND r.start_time < $4
                            """,
                            guild_id,
                            player_id,
                            week_start,
                            week_end
                        )

                        already_earned = int(
                            already_earned or 0
                        )

                        remaining = max(
                            0, 60 - already_earned
                        )

                        award = min(30, remaining)

                        new_balance = balance + award

                        if confirm:

                            if award > 0:

                                await conn.execute(
                                    """
                                    UPDATE dkp_accounts
                                    SET balance = $3,
                                        updated_at = NOW()
                                    WHERE guild_id = $1
                                    AND discord_id = $2
                                    """,
                                    guild_id,
                                    player_id,
                                    new_balance
                                )

                                await conn.execute(
                                    """
                                    INSERT INTO
                                        dkp_transactions (
                                        guild_id,
                                        discord_id,
                                        raid_id,
                                        amount,
                                        transaction_type,
                                        reason,
                                        balance_after,
                                        performed_by,
                                        available_at
                                    )
                                    VALUES (
                                        $1, $2, $3, $4,
                                        'earned',
                                        $5, $6, $7, $8
                                    )
                                    """,
                                    guild_id,
                                    player_id,
                                    raid_id,
                                    award,
                                    f"Raid attendance: {raid_name}",
                                    new_balance,
                                    interaction.user.id,
                                    available_at
                                )

                            await conn.execute(
                                """
                                UPDATE dkp_attendance
                                SET awarded_dkp = $4
                                WHERE guild_id = $1
                                AND raid_id = $2
                                AND discord_id = $3
                                """,
                                guild_id,
                                raid_id,
                                player_id,
                                award
                            )

                        total_awarded += award

                        results.append({
                            "name": player_name,
                            "award": award,
                            "weekly": already_earned + award,
                            "balance": new_balance
                        })

                    if confirm:
                        await conn.execute(
                            """
                            UPDATE dkp_raid_sessions
                            SET status = 'awarded',
                                awarded_by = $3,
                                awarded_at = NOW()
                            WHERE guild_id = $1
                            AND raid_id = $2
                            """,
                            guild_id,
                            raid_id,
                            interaction.user.id
                        )

            title = (
                "The Ledger | DKP Awarded"
                if confirm
                else "The Ledger | DKP Award Preview"
            )

            unlock_stamp = int(
                available_at.timestamp()
            )

            reset_stamp = int(
                week_end.timestamp()
            )

            for start in range(0, len(results), 10):

                embed = discord.Embed(
                    title=title,
                    description=(
                        f"**{raid_name}**\n"
                        f"Raid #{raid_id}\n"
                        f"Total attendance: {len(results)}\n"
                        f"Total DKP: {total_awarded}\n\n"
                        f"Spendable: <t:{unlock_stamp}:f>\n"
                        f"Weekly reset: <t:{reset_stamp}:f>"
                    ),
                    color=0x8B1A1A
                )

                for result in results[start:start + 10]:

                    name = discord.utils.escape_markdown(
                        result["name"]
                    )

                    embed.add_field(
                        name=name,
                        value=(
                            f'Award: +{result["award"]} DKP\n'
                            f'Weekly earned: '
                            f'{result["weekly"]}/60\n'
                            f'New balance: '
                            f'{result["balance"]} DKP'
                        ),
                        inline=False
                    )

                if not confirm:

                    instructions = (
                        "No DKP balances have been changed.\n"
                    )

                    if is_test:
                        instructions += (
                            "Test raid: real awards disabled."
                        )
                    else:
                        instructions += (
                            "Review attendance and run "
                            "/dkp_award again with "
                            "confirm set to True."
                        )

                    embed.add_field(
                        name="Preview Only",
                        value=instructions,
                        inline=False
                    )

                else:
                    embed.add_field(
                        name="Award Complete",
                        value=(
                            "Attendance is now locked. "
                            "Duplicate awards are prevented."
                        ),
                        inline=False
                    )

                embed.set_footer(
                    text="Requiem Ultionis | The Ledger"
                )

                await interaction.followup.send(
                    embed=embed,
                    ephemeral=True
                )

        except Exception as error:
            print(f"DKP AWARD ERROR: {error}")

            await interaction.followup.send(
                "Unable to complete the DKP award. "
                "Check attendance and transaction "
                "history before retrying."
            )

    @dkp_award.error
    async def dkp_award_error(
        self,
        interaction,
        error
    ):
        if isinstance(
            error,
            app_commands.MissingPermissions
        ):
            await interaction.response.send_message(
                "Only authorized leadership can award DKP.",
                ephemeral=True
            )
        else:
            raise error
async def setup(bot):
    await bot.add_cog(DKP(bot))
