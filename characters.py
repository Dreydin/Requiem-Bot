import asyncio
import discord
import asyncpg
from discord import app_commands
from discord.ext import commands
from database import connect_database


SPECIALIZATIONS = {
    "Warrior": [
        "Arms", "Fury", "Protection"
    ],
    "Rogue": [
        "Assassination", "Combat", "Subtlety"
    ],
    "Priest": [
        "Discipline", "Holy", "Shadow"
    ],
    "Mage": [
        "Arcane", "Fire", "Frost"
    ],
    "Shaman": [
        "Elemental", "Enhancement", "Restoration"
    ],
    "Warlock": [
        "Affliction", "Demonology", "Destruction"
    ],
    "Hunter": [
        "Beast Mastery", "Marksmanship", "Survival"
    ],
    "Druid": [
        "Balance", "Feral DPS",
        "Feral Tank", "Restoration"
    ]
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
        specialization="Select your character's specialization",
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
                f"Invalid specialization for "
                f"{character_class.value}.\n"
                f"Available options: {', '.join(valid_specs)}"
            )
            return

        specialization = matched_spec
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
                                "Please register this character "
                                "as an alt."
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
                        specialization,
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
                value=specialization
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
            print(
                f"REGISTRATION ERROR: "
                f"{type(error).__name__}"
            )
            await interaction.followup.send(
                "Registration is temporarily unavailable. "
                "Please try again later."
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

        if selected_class not in SPECIALIZATIONS:
            return []

        return [
            app_commands.Choice(name=spec, value=spec)
            for spec in SPECIALIZATIONS[selected_class]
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

        try:
            pool = await asyncio.wait_for(
                connect_database(), timeout=15
            )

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
                    "You have no registered characters. "
                    "Use /register to add one."
                )
                return

            for start in range(0, len(records), 20):
                embed = discord.Embed(
                    title="Your Registered Characters",
                    color=0x8B1A1A
                )

                for character in records[start:start + 20]:
                    designation = (
                        "Main" if character["is_main"]
                        else "Alt"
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

        except Exception as error:
            print(
                f"CHARACTER LIST ERROR: "
                f"{type(error).__name__}"
            )
            await interaction.followup.send(
                "Unable to retrieve your characters right now."
            )


async def setup(bot):
    await bot.add_cog(Characters(bot))
