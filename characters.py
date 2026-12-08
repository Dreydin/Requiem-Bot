import asyncio
import discord
import asyncpg
from discord import app_commands
from discord.ext import commands
from database import connect_database

SPECIALIZATIONS = {
    "Warrior": ["Arms", "Fury", "Protection"],
    "Rogue": ["Assassination", "Combat", "Subtlety"],
    "Priest": ["Discipline", "Holy", "Shadow"],
    "Mage": ["Arcane", "Fire", "Frost"],
    "Shaman": ["Elemental", "Enhancement", "Restoration"],
    "Warlock": ["Affliction", "Demonology", "Destruction"],
    "Hunter": ["Beast Mastery", "Marksmanship", "Survival"],
    "Druid": ["Balance", "Feral DPS", "Feral Tank", "Restoration"],
    "Paladin": ["Holy", "Protection", "Retribution"]
}

CLASSES = list(SPECIALIZATIONS.keys())


class Characters(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="register",
        description="Register your main or alt character"
    )
    @app_commands.guild_only()
    @app_commands.describe(
        character_name="Your in-game character name",
        character_class="Select your character's class first",
        specialization="Select your specialization",
        character_type="Main or Alt"
    )
    @app_commands.choices(
        character_class=[
            app_commands.Choice(name=c, value=c)
            for c in CLASSES
        ],
        character_type=[
            app_commands.Choice(name="Main", value="main"),
            app_commands.Choice(name="Alt", value="alt")
        ]
    )
    async def register(
        self,
        interaction: discord.Interaction,
        character_name: str,
        character_class: app_commands.Choice[str],
        specialization: str,
        character_type: app_commands.Choice[str]
    ):
        await interaction.response.defer(ephemeral=True)

        character_name = character_name.strip()
        specialization = specialization.strip()

        if not character_name or len(character_name) > 50:
            await interaction.followup.send(
                "Please enter a valid character name."
            )
            return

        valid_specs = SPECIALIZATIONS.get(
            character_class.value, []
        )

        matched_spec = next(
            (
                spec for spec in valid_specs
                if spec.casefold() == specialization.casefold()
            ),
            None
        )

        if matched_spec is None:
            await interaction.followup.send(
                f"Invalid specialization. Available options: "
                f"{', '.join(valid_specs)}"
            )
            return

        is_main = character_type.value == "main"

        try:
            pool = await asyncio.wait_for(
                connect_database(), timeout=15
            )

            async with pool.acquire() as connection:
                async with connection.transaction():

                    await connection.execute(
                        "SELECT pg_advisory_xact_lock($1)",
                        interaction.user.id
                    )

                    existing = await connection.fetchrow(
                        """
                        SELECT character_id
                        FROM characters
                        WHERE guild_id = $1
                        AND LOWER(character_name) = LOWER($2)
                        """,
                        interaction.guild_id,
                        character_name
                    )

                    if existing:
                        await interaction.followup.send(
                            "That character is already registered."
                        )
                        return

                    if is_main:
                        main = await connection.fetchrow(
                            """
                            SELECT character_name
                            FROM characters
                            WHERE guild_id = $1
                            AND discord_id = $2
                            AND is_main = TRUE
                            """,
                            interaction.guild_id,
                            interaction.user.id
                        )

                        if main:
                            await interaction.followup.send(
                                f"You already have a main: "
                                f"{main['character_name']}. "
                                "Please register this character as an alt."
                            )
                            return

                    await connection.execute(
                        """
                        INSERT INTO characters (
                            guild_id,
                            discord_id,
                            character_name,
                            character_class,
                            specialization,
                            is_main
                        )
                        VALUES ($1, $2, $3, $4, $5, $6)
                        """,
                        interaction.guild_id,
                        interaction.user.id,
                        character_name,
                        character_class.value,
                        matched_spec,
                        is_main
                    )

            embed = discord.Embed(
                title="Character Registered",
                color=0x8B1A1A
            )

            embed.add_field(
                name="Character",
                value=character_name,
                inline=False
            )
            embed.add_field(
                name="Class",
                value=character_class.value
            )
            embed.add_field(
                name="Specialization",
                value=matched_spec
            )
            embed.add_field(
                name="Designation",
                value="Main" if is_main else "Alt"
            )

            embed.set_footer(
                text="Requiem Ultionis | The War Chamber"
            )

            await interaction.followup.send(embed=embed)

        except asyncpg.UniqueViolationError:
            await interaction.followup.send(
                "That character is already registered."
            )

        except Exception as error:
            print(f"REGISTRATION ERROR: {error}")
            await interaction.followup.send(
                "Registration is temporarily unavailable."
            )

    @register.autocomplete("specialization")
    async def specialization_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str
    ):
        selected_class = getattr(
            interaction.namespace,
            "character_class",
            None
        )

        if isinstance(selected_class, app_commands.Choice):
            selected_class = selected_class.value

        return [
            app_commands.Choice(name=spec, value=spec)
            for spec in SPECIALIZATIONS.get(selected_class, [])
            if current.casefold() in spec.casefold()
        ][:25]

    @app_commands.command(
        name="characters",
        description="View your registered characters"
    )
    @app_commands.guild_only()
    async def characters(
        self,
        interaction: discord.Interaction
    ):
        await interaction.response.defer(ephemeral=True)

        pool = await connect_database()

        async with pool.acquire() as connection:
            records = await connection.fetch(
                """
                SELECT character_name,
                       character_class,
                       specialization,
                       is_main
                FROM characters
                WHERE guild_id = $1
                AND discord_id = $2
                ORDER BY is_main DESC, character_name
                """,
                interaction.guild_id,
                interaction.user.id
            )

        if not records:
            await interaction.followup.send(
                "You have no registered characters. Use /register."
            )
            return

        for start in range(0, len(records), 20):
            embed = discord.Embed(
                title="Your Registered Characters",
                color=0x8B1A1A
            )

            for character in records[start:start + 20]:
                designation = (
                    "Main" if character["is_main"] else "Alt"
                )

                embed.add_field(
                    name=character["character_name"],
                    value=(
                        f"{character['character_class']} | "
                        f"{character['specialization']}\n"
                        f"Designation: {designation}"
                    ),
                    inline=False
                )

            embed.set_footer(
                text="Requiem Ultionis | The War Chamber"
            )

            await interaction.followup.send(embed=embed)

    @app_commands.command(
        name="roster",
        description="View all registered guild characters"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def roster(
        self,
        interaction: discord.Interaction
    ):
        await interaction.response.defer(ephemeral=True)

        pool = await connect_database()

        async with pool.acquire() as connection:
            records = await connection.fetch(
                """
                SELECT character_id,
                       discord_id,
                       character_name,
                       character_class,
                       specialization,
                       is_main
                FROM characters
                WHERE guild_id = $1
                ORDER BY character_class,
                         is_main DESC,
                         character_name
                """,
                interaction.guild_id
            )

        if not records:
            await interaction.followup.send(
                "No characters have been registered."
            )
            return

        total_members = len({
            record["discord_id"] for record in records
        })

        total_mains = sum(
            bool(record["is_main"]) for record in records
        )

        for start in range(0, len(records), 20):
            embed = discord.Embed(
                title="⚔️ Requiem Ultionis — Guild Roster",
                description=(
                    f"**Members:** {total_members}\n"
                    f"**Characters:** {len(records)}\n"
                    f"**Mains:** {total_mains}\n"
                    f"**Alts:** {len(records) - total_mains}"
                ),
                color=0x8B1A1A
            )

            for character in records[start:start + 20]:

                emoji = discord.utils.get(
                    interaction.guild.emojis,
                    name=(
                        f"classicon_"
                        f"{character['character_class'].lower()}"
                    )
                )

                icon = str(emoji) if emoji else ""

                designation = (
                    "Main" if character["is_main"] else "Alt"
                )

                embed.add_field(
                    name=(
                        f"{icon} {character['character_name']}"
                    ),
                    value=(
                        f"<@{character['discord_id']}>\n"
                        f"{character['character_class']} | "
                        f"{character['specialization']}\n"
                        f"{designation} | "
                        f"ID: {character['character_id']}"
                    ),
                    inline=False
                )

            embed.set_footer(
                text=(
                    f"The War Chamber | "
                    f"Page {start // 20 + 1} of "
                    f"{(len(records) + 19) // 20}"
                )
            )

            await interaction.followup.send(
                embed=embed,
                allowed_mentions=discord.AllowedMentions.none()
            )

    @app_commands.command(
        name="roster_edit",
        description="Edit a registered character"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.choices(
        new_class=[
            app_commands.Choice(name=c, value=c)
            for c in CLASSES
        ],
        character_type=[
            app_commands.Choice(name="Main", value="main"),
            app_commands.Choice(name="Alt", value="alt")
        ]
    )
    async def roster_edit(
        self,
        interaction: discord.Interaction,
        character_name: str,
        new_name: str = None,
        new_class: app_commands.Choice[str] = None,
        new_specialization: str = None,
        character_type: app_commands.Choice[str] = None
    ):
        await interaction.response.defer(ephemeral=True)

        pool = await connect_database()

        try:
            async with pool.acquire() as connection:
                async with connection.transaction():

                    character = await connection.fetchrow(
                        """
                        SELECT *
                        FROM characters
                        WHERE guild_id = $1
                        AND LOWER(character_name) = LOWER($2)
                        """,
                        interaction.guild_id,
                        character_name.strip()
                    )

                    if not character:
                        await interaction.followup.send(
                            "Character not found."
                        )
                        return

                    await connection.execute(
                        "SELECT pg_advisory_xact_lock($1)",
                        character["discord_id"]
                    )

                    character = await connection.fetchrow(
                        """
                        SELECT *
                        FROM characters
                        WHERE guild_id = $1
                        AND character_id = $2
                        FOR UPDATE
                        """,
                        interaction.guild_id,
                        character["character_id"]
                    )

                    if not character:
                        await interaction.followup.send(
                            "Character no longer exists."
                        )
                        return

                    name = (
                        new_name.strip()
                        if new_name is not None
                        else character["character_name"]
                    )

                    if not name or len(name) > 50:
                        await interaction.followup.send(
                            "Please enter a valid character name."
                        )
                        return

                    class_name = (
                        new_class.value if new_class
                        else character["character_class"]
                    )

                    spec = (
                        new_specialization.strip()
                        if new_specialization is not None
                        else character["specialization"]
                    )

                    matched_spec = next(
                        (
                            s for s in SPECIALIZATIONS.get(
                                class_name, []
                            )
                            if s.casefold() == (spec or "").casefold()
                        ),
                        None
                    )

                    if matched_spec is None:
                        await interaction.followup.send(
                            f"Valid specializations for {class_name}: "
                            f"{', '.join(SPECIALIZATIONS.get(class_name, []))}"
                        )
                        return

                    is_main = (
                        character_type.value == "main"
                        if character_type
                        else character["is_main"]
                    )

                    if is_main:
                        existing_main = await connection.fetchval(
                            """
                            SELECT character_id
                            FROM characters
                            WHERE guild_id = $1
                            AND discord_id = $2
                            AND is_main = TRUE
                            AND character_id <> $3
                            """,
                            interaction.guild_id,
                            character["discord_id"],
                            character["character_id"]
                        )

                        if existing_main:
                            await interaction.followup.send(
                                "This member already has another main. "
                                "Change that character to an alt first."
                            )
                            return

                    await connection.execute(
                        """
                        UPDATE characters
                        SET character_name = $1,
                            character_class = $2,
                            specialization = $3,
                            is_main = $4
                        WHERE guild_id = $5
                        AND character_id = $6
                        """,
                        name,
                        class_name,
                        matched_spec,
                        is_main,
                        interaction.guild_id,
                        character["character_id"]
                    )

            await interaction.followup.send(
                f"**{name}** has been updated successfully.\n"
                "Existing raid signup records have been preserved. "
                "Posted raid cards will reflect the change "
                "the next time their roster refreshes."
            )

        except asyncpg.UniqueViolationError:
            await interaction.followup.send(
                "That character name is already registered."
            )

        except Exception as error:
            print(f"ROSTER EDIT ERROR: {error}")
            await interaction.followup.send(
                "Unable to update the character."
            )

    @app_commands.command(
        name="roster_remove",
        description="Remove a registered character without raid history"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def roster_remove(
        self,
        interaction: discord.Interaction,
        character_name: str,
        confirm: bool = False
    ):
        await interaction.response.defer(ephemeral=True)

        if not confirm:
            await interaction.followup.send(
                "To remove this character, run /roster_remove "
                "again with confirm set to True."
            )
            return

        pool = await connect_database()

        try:
            async with pool.acquire() as connection:
                async with connection.transaction():

                    character = await connection.fetchrow(
                        """
                        SELECT character_id, character_name
                        FROM characters
                        WHERE guild_id = $1
                        AND LOWER(character_name) = LOWER($2)
                        FOR UPDATE
                        """,
                        interaction.guild_id,
                        character_name.strip()
                    )

                    if not character:
                        await interaction.followup.send(
                            "Character not found."
                        )
                        return

                    signup_count = await connection.fetchval(
                        """
                        SELECT COUNT(*)
                        FROM signups
                        WHERE guild_id = $1
                        AND character_id = $2
                        """,
                        interaction.guild_id,
                        character["character_id"]
                    )

                    if signup_count:
                        await interaction.followup.send(
                            "This character has raid signup history "
                            "and cannot be removed. "
                            "Use /roster_edit to correct its information."
                        )
                        return

                    await connection.execute(
                        """
                        DELETE FROM characters
                        WHERE guild_id = $1
                        AND character_id = $2
                        """,
                        interaction.guild_id,
                        character["character_id"]
                    )

            await interaction.followup.send(
                f"**{character['character_name']}** "
                "has been removed from the guild roster."
            )

        except asyncpg.ForeignKeyViolationError:
            await interaction.followup.send(
                "This character has linked records "
                "and cannot safely be removed."
            )

        except Exception as error:
            print(f"ROSTER REMOVE ERROR: {error}")
            await interaction.followup.send(
                "Unable to remove the character."
            )


async def setup(bot):
    await bot.add_cog(Characters(bot))
