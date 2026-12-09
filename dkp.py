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

                balance = await conn.fetchval(
                    """
                    SELECT balance
                    FROM dkp_accounts
                    WHERE guild_id = $1
                    AND discord_id = $2
                    """,
                    interaction.guild_id,
                    player_id
                )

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

                    if new_balance < 0 or (
                        amount < 0 and new_balance < locked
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


async def setup(bot):
    await bot.add_cog(DKP(bot))
