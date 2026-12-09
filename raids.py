import asyncio
from pathlib import Path
import discord
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from discord import app_commands
from discord.ext import commands
from database import connect_database


MOUNTAIN_TIME = ZoneInfo("America/Denver")
raid_roster_lock = asyncio.Lock()


async def update_raid_roster(interaction, raid_id):
    async with raid_roster_lock:
        pool = await connect_database()

        async with pool.acquire() as conn:
            raid = await conn.fetchrow(
                """
                SELECT channel_id, message_id, max_players, raid_name, start_time, end_time
                FROM raids
                WHERE raid_id = $1
                AND guild_id = $2
                """,
                raid_id,
                interaction.guild_id
            )

            if not raid:
                return

            signups = await conn.fetch(
                """
                SELECT c.character_name,
                       c.character_class,
                       c.specialization,
                       s.status
                FROM signups s
                JOIN characters c
                    ON c.character_id = s.character_id
                    AND c.guild_id = s.guild_id
                WHERE s.raid_id = $1
                AND s.guild_id = $2
                ORDER BY c.character_class,
                         c.character_name
                """,
                raid_id,
                interaction.guild_id
            )

        channel = interaction.client.get_channel(
            raid["channel_id"]
        )

        if channel is None:
            channel = await interaction.client.fetch_channel(
                raid["channel_id"]
            )

        message = await channel.fetch_message(
            raid["message_id"]
        )

        is_layout = not message.embeds and bool(message.components)

        if is_layout:
            embed = discord.Embed(
                title=f'⚔️ {raid["raid_name"]}',
                color=0x8B1A1A
            )
        else:
            if not message.embeds:
                return

            embeds = list(message.embeds)
            embed = embeds[-1].copy()
            embeds[-1] = embed
        groups = {
            "confirmed": {},
            "tentative": {},
            "standby": {},
            "absent": {}
        }

        for signup in signups:
            status = signup["status"]
            class_name = signup["character_class"]

            name = discord.utils.escape_markdown(
                signup["character_name"]
            )

            spec = signup["specialization"] or "Unspecified"

            groups[status].setdefault(
                class_name, []
            ).append(f"{name} — {spec}")

        totals = {
            status: sum(
                len(members)
                for members in classes.values()
            )
            for status, classes in groups.items()
        }

        counts = {
            "Confirmed": (
                f'{totals["confirmed"]}'
                f'/{raid["max_players"]}'
            ),
            "Tentative": str(totals["tentative"]),
            "Standby": str(totals["standby"]),
            "Absent": str(totals["absent"])
        }

        for index in reversed(range(len(embed.fields))):
            field = embed.fields[index]

            if field.name == "Raid Roster":
                embed.remove_field(index)

            elif field.name in counts:
                embed.set_field_at(
                    index,
                    name=field.name,
                    value=counts[field.name],
                    inline=field.inline
                )

            elif field.name.endswith(" Roster"):
                embed.remove_field(index)

        for status, classes in groups.items():
            lines = []

            for class_name, members in sorted(
                classes.items()
            ):
                emoji = discord.utils.get(
                    interaction.guild.emojis,
                    name=f"classicon_{class_name.lower()}"
                )

                icon = str(emoji) if emoji else ""

                lines.append(
                    f"{icon} **{class_name} "
                    f"({len(members)})**"
                )

                for member in members:
                    lines.append(f"• {member}")

                lines.append("")

            roster = "\n".join(lines).strip() or "None"

            if len(roster) > 1000:
                roster = roster[:950].rsplit("\n", 1)[0]
                roster += "\n...additional members"

            embed.add_field(
                name=f"{status.title()} Roster",
                value=roster,
                inline=False
            )
        if is_layout:
            start_stamp = int(raid["start_time"].timestamp())
            end_stamp = int(raid["end_time"].timestamp())

            details = (
                f"# ⚔️ {raid['raid_name']}\n"
                f"**Raid Date:** <t:{start_stamp}:D>\n"
                f"**Raid Time:** <t:{start_stamp}:t> — <t:{end_stamp}:t>\n\n"
                f"**Confirmed:** {counts['Confirmed']}\n"
                f"**Tentative:** {counts['Tentative']}\n"
                f"**Standby:** {counts['Standby']}\n"
                f"**Absent:** {counts['Absent']}"
            )

            roster = "\n\n".join(
                f"**{field.name}**\n{field.value[:800]}"
                for field in embed.fields
            )

            await message.edit(
                view=RaidLayoutView(details, roster),
               attachments=[discord.File(
    Path(__file__).with_name("warchamberbanner.png"),
    filename="warchamberbanner.png"
)]
            )
        else:
            await message.edit(embeds=embeds)
class RaidCharacterSelect(discord.ui.Select):

    def __init__(self, characters, raid_id, status):
        self.raid_id = raid_id
        self.status = status

        options = [
            discord.SelectOption(
                label=character["character_name"][:100],
                description=(
                    f'{character["character_class"]} - '
                    f'{character["specialization"] or "Unspecified"}'
                )[:100],
                value=str(character["character_id"])
            )
            for character in characters
        ]

        super().__init__(
            placeholder="Select your character",
            min_values=1,
            max_values=1,
            options=options
        )

    async def callback(self, interaction):
        character_id = int(self.values[0])

        await interaction.response.defer(ephemeral=True)

        pool = await connect_database()

        async with pool.acquire() as conn:
            async with conn.transaction():

                raid = await conn.fetchrow(
                    """
                    SELECT raid_id, status
                    FROM raids
                    WHERE raid_id = $1
                    AND guild_id = $2
                    FOR UPDATE
                    """,
                    self.raid_id,
                    interaction.guild_id
                )

                if not raid or raid["status"] != "scheduled":
                    await interaction.followup.send(
                        "This raid is no longer available.",
                        ephemeral=True
                    )
                    return

                character = await conn.fetchrow(
                    """
                    SELECT character_name
                    FROM characters
                    WHERE character_id = $1
                    AND guild_id = $2
                    AND discord_id = $3
                    """,
                    character_id,
                    interaction.guild_id,
                    interaction.user.id
                )

                if not character:
                    await interaction.followup.send(
                        "Character not found.",
                        ephemeral=True
                    )
                    return

                await conn.execute(
                    """
                    DELETE FROM signups
                    WHERE raid_id = $1
                    AND guild_id = $2
                    AND character_id IN (
                        SELECT character_id
                        FROM characters
                        WHERE guild_id = $2
                        AND discord_id = $3
                    )
                    """,
                    self.raid_id,
                    interaction.guild_id,
                    interaction.user.id
                )

                await conn.execute(
                    """
                    INSERT INTO signups (
                        guild_id,
                        raid_id,
                        character_id,
                        status
                    )
                    VALUES ($1, $2, $3, $4)
                    """,
                    interaction.guild_id,
                    self.raid_id,
                    character_id,
                    self.status
                )
        try:
            await update_raid_roster(
                interaction, self.raid_id
            )
        except Exception as error:
            print(f"Roster update error: {error}")
        await interaction.edit_original_response(
            content=(
                f'**{character["character_name"]}** '
                f'— {self.status.title()}\n'
                "Your raid signup has been saved."
            ),
            view=None
        )


class RaidSignupView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)

    async def select_character(self, interaction, status):
        await interaction.response.defer(ephemeral=True)

        pool = await connect_database()

        async with pool.acquire() as conn:

            raid = await conn.fetchrow(
                """
                SELECT raid_id
                FROM raids
                WHERE guild_id = $1
                AND message_id = $2
                AND status = 'scheduled'
                """,
                interaction.guild_id,
                interaction.message.id
            )

            if not raid:
                await interaction.followup.send(
                    "This raid is no longer available.",
                    ephemeral=True
                )
                return

            characters = await conn.fetch(
                """
                SELECT character_id,
                       character_name,
                       character_class,
                       specialization
                FROM characters
                WHERE guild_id = $1
                AND discord_id = $2
                ORDER BY is_main DESC, character_name
                LIMIT 26
                """,
                interaction.guild_id,
                interaction.user.id
            )

        if not characters:
            await interaction.followup.send(
                "Register a character using /register first.",
                ephemeral=True
            )
            return

        if len(characters) > 25:
            await interaction.followup.send(
                "You have more than 25 characters. "
                "Character pagination is not available yet.",
                ephemeral=True
            )
            return

        view = discord.ui.View(timeout=180)

        view.add_item(
            RaidCharacterSelect(
                characters,
                raid["raid_id"],
                status
            )
        )

        await interaction.followup.send(
            f"**{status.title()}**\n"
            "Select the character you wish to sign up with.",
            view=view,
            ephemeral=True
        )

    @discord.ui.button(
        label="Confirmed",
        style=discord.ButtonStyle.success,
        custom_id="raid:confirmed"
    )
    async def confirmed(self, interaction, button):
        await self.select_character(
            interaction, "confirmed"
        )

    @discord.ui.button(
        label="Tentative",
        style=discord.ButtonStyle.primary,
        custom_id="raid:tentative"
    )
    async def tentative(self, interaction, button):
        await self.select_character(
            interaction, "tentative"
        )

    @discord.ui.button(
        label="Standby",
        style=discord.ButtonStyle.secondary,
        custom_id="raid:standby"
    )
    async def standby(self, interaction, button):
        await self.select_character(
            interaction, "standby"
        )

    @discord.ui.button(
        label="Absent",
        style=discord.ButtonStyle.danger,
        custom_id="raid:absent"
    )
    async def absent(self, interaction, button):
        await self.select_character(
            interaction, "absent"
        )
class RaidLayoutView(discord.ui.LayoutView):

    def __init__(self, details, roster):
        super().__init__(timeout=None)

        container = discord.ui.Container(
            accent_colour=0x8B1A1A
        )

        container.add_item(
            discord.ui.MediaGallery(
                discord.MediaGalleryItem(
                    "attachment://warchamberbanner.png"
                )
            )
        )

        container.add_item(discord.ui.TextDisplay(details))
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(roster))
        container.add_item(discord.ui.Separator())

        row = discord.ui.ActionRow()

        for status, style in (
            ("confirmed", discord.ButtonStyle.success),
            ("tentative", discord.ButtonStyle.primary),
            ("standby", discord.ButtonStyle.secondary),
            ("absent", discord.ButtonStyle.danger)
        ):
            button = discord.ui.Button(
                label=status.title(),
                style=style,
                custom_id=f"raid:{status}"
            )

            async def callback(interaction, status=status):
                await RaidSignupView().select_character(
                    interaction, status
                )

            button.callback = callback
            row.add_item(button)

        container.add_item(row)
        self.add_item(container)
        
class Raids(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="raid_create",
        description="Create a new War Chamber raid event"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.describe(
        raid_name="Name of the raid",
        raid_date="Raid date: YYYY-MM-DD",
        start_time="Mountain Time: HH:MM (24-hour)",
        end_time="Mountain Time: HH:MM (24-hour)",
        max_players="Maximum number of raiders"
    )
    async def raid_create(
        self,
        interaction: discord.Interaction,
        raid_name: str,
        raid_date: str,
        start_time: str = "18:00",
        end_time: str = "21:00",
        max_players: app_commands.Range[int, 1, 40] = 40
    ):

        await interaction.response.defer(ephemeral=True)

        raid_name = raid_name.strip()

        if not raid_name or len(raid_name) > 100:
            await interaction.followup.send(
                "Raid names must be between 1 and 100 characters."
            )
            return

        try:
            start = datetime.strptime(
                f"{raid_date} {start_time}",
                "%Y-%m-%d %H:%M"
            ).replace(tzinfo=MOUNTAIN_TIME)

            end = datetime.strptime(
                f"{raid_date} {end_time}",
                "%Y-%m-%d %H:%M"
            ).replace(tzinfo=MOUNTAIN_TIME)

        except ValueError:
            await interaction.followup.send(
                "Invalid date or time format.\n"
                "Date: YYYY-MM-DD\n"
                "Time: HH:MM (24-hour)"
            )
            return

        if end <= start:
            await interaction.followup.send(
                "Raid end time must be after the start time."
            )
            return

        if start <= datetime.now(MOUNTAIN_TIME):
            await interaction.followup.send(
                "Raid start time must be in the future."
            )
            return

        raid_id = None
        message = None

        try:
            pool = await asyncio.wait_for(
                connect_database(), timeout=15
            )

            async with pool.acquire() as connection:
                raid_id = await connection.fetchval(
                    """
                    INSERT INTO raids (
                        guild_id,
                        raid_name,
                        start_time,
                        end_time,
                        max_players,
                        channel_id,
                        created_by,
                        status
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                    RETURNING raid_id
                    """,
                    interaction.guild_id,
                    raid_name,
                    start,
                    end,
                    max_players,
                    interaction.channel_id,
                    interaction.user.id,
                    "scheduled"
                )

            start_stamp = int(start.timestamp())
            end_stamp = int(end.timestamp())

            embed = discord.Embed(
                title=f"⚔️ {raid_name}",
                description="**THE WAR CHAMBER**",
                color=0x8B1A1A
            )

            embed.add_field(
                name="Raid Date",
                value=f"<t:{start_stamp}:D>",
                inline=False
            )

            embed.add_field(
                name="Raid Time",
                value=(
                    f"<t:{start_stamp}:t> — "
                    f"<t:{end_stamp}:t>"
                ),
                inline=False
            )

            embed.add_field(
                name="Confirmed",
                value=f"0 / {max_players}",
                inline=True
            )

            embed.add_field(
                name="Tentative",
                value="0",
                inline=True
            )

            embed.add_field(
                name="Standby",
                value="0",
                inline=True
            )

            embed.add_field(
                name="Absent",
                value="0",
                inline=True
            )

            embed.add_field(
                name="Raid Roster",
                value="No signups yet.",
                inline=False
            )

            embed.set_footer(
                text=(
                    f"Requiem Ultionis | "
                    f"The War Chamber | Raid #{raid_id}"
                )
            )
            
            banner_path = Path(__file__).with_name(
                "warchamberbanner.png"
            )

            banner = discord.File(
                banner_path,
                filename="warchamberbanner.png"
            )

            details = (
                f"# ⚔️ {raid_name}\n"
                f"**Raid Date:** <t:{start_stamp}:D>\n"
                f"**Raid Time:** <t:{start_stamp}:t> — <t:{end_stamp}:t>\n\n"
                f"**Confirmed:** 0/{max_players}\n"
                "**Tentative:** 0\n"
                "**Standby:** 0\n"
                "**Absent:** 0"
            )

            roster = "**Raid Roster**\nNo signups yet."

            message = await interaction.channel.send(
                file=banner,
                view=RaidLayoutView(details, roster)
            )
            async with pool.acquire() as connection:
                await connection.execute(
                    """
                    UPDATE raids
                    SET message_id = $1
                    WHERE raid_id = $2
                    AND guild_id = $3
                    """,
                    message.id,
                    raid_id,
                    interaction.guild_id
                )

        except Exception as error:

            print(
                f"RAID CREATION ERROR: "
                f"{type(error).__name__}: {error}"
            )

            if message is not None:
                try:
                    await message.delete()
                except discord.HTTPException:
                    pass

            if raid_id is not None:
                try:
                    async with pool.acquire() as connection:
                        await connection.execute(
                            """
                            DELETE FROM raids
                            WHERE raid_id = $1
                            AND guild_id = $2
                            """,
                            raid_id,
                            interaction.guild_id
                        )
                except Exception as cleanup_error:
                    print(
                        f"RAID CLEANUP ERROR: "
                        f"{type(cleanup_error).__name__}"
                    )

            await interaction.followup.send(
                "Unable to create the raid. "
                "Check the Railway logs."
            )
            return

        await interaction.followup.send(
            f"Raid #{raid_id} created successfully."
        )

    @raid_create.error
    async def raid_create_error(self, interaction, error):

        if isinstance(
            error,
            app_commands.MissingPermissions
        ):
            await interaction.response.send_message(
                "Only authorized leadership can create raids.",
                ephemeral=True
            )

    @raid_create.autocomplete("raid_date")
    async def raid_date_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str
    ):
        today = datetime.now(MOUNTAIN_TIME).date()
        choices = []

        for offset in range(14):
            day = today + timedelta(days=offset)
            label = day.strftime("%A, %B %d")

            if current.lower() in label.lower():
                choices.append(
                    app_commands.Choice(
                        name=label,
                        value=day.isoformat()
                    )
                )

        return choices
    async def raid_delete_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str
    ):
        try:
            pool = await connect_database()

            async with pool.acquire() as conn:
                records = await conn.fetch(
                    """
                    SELECT raid_id, raid_name, start_time
                    FROM raids
                    WHERE guild_id = $1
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

            return [
                app_commands.Choice(
                    name=(
                        f'#{record["raid_id"]} | '
                        f'{record["raid_name"]} | '
                        f'{record["start_time"].astimezone(MOUNTAIN_TIME):%m/%d/%Y %I:%M %p}'
                    )[:100],
                    value=str(record["raid_id"])
                )
                for record in records
            ]

        except Exception as error:
            print(f"RAID DELETE SEARCH ERROR: {error}")
            return []

    @app_commands.command(
        name="raid_delete",
        description="Preview or permanently delete a raid"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.autocomplete(
        raid=raid_delete_autocomplete
    )
    @app_commands.describe(
        raid="Select the raid to delete",
        confirm="True to permanently delete the selected raid"
    )
    async def raid_delete(
        self,
        interaction: discord.Interaction,
        raid: str,
        confirm: bool = False
    ):
        await interaction.response.defer(ephemeral=True)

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

                    record = await conn.fetchrow(
                        """
                        SELECT raid_name, start_time,
                               channel_id, message_id
                        FROM raids
                        WHERE guild_id = $1
                        AND raid_id = $2
                        FOR UPDATE
                        """,
                        guild_id,
                        raid_id
                    )

                    if record is None:
                        await interaction.followup.send(
                            "Raid not found."
                        )
                        return

                    session_status = await conn.fetchval(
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

                    has_transactions = await conn.fetchval(
                        """
                        SELECT EXISTS (
                            SELECT 1
                            FROM dkp_transactions
                            WHERE guild_id = $1
                            AND raid_id = $2
                        )
                        """,
                        guild_id,
                        raid_id
                    )

                    if (
                        has_transactions
                        or session_status == "awarded"
                    ):
                        await interaction.followup.send(
                            "This raid has recorded DKP history "
                            "and cannot be deleted."
                        )
                        return

                    signup_count = await conn.fetchval(
                        """
                        SELECT COUNT(*)
                        FROM signups
                        WHERE guild_id = $1
                        AND raid_id = $2
                        """,
                        guild_id,
                        raid_id
                    )

                    attendance_count = await conn.fetchval(
                        """
                        SELECT COUNT(*)
                        FROM dkp_attendance
                        WHERE guild_id = $1
                        AND raid_id = $2
                        """,
                        guild_id,
                        raid_id
                    )

                    raid_name = record["raid_name"]
                    channel_id = record["channel_id"]
                    message_id = record["message_id"]

                    if not confirm:

                        embed = discord.Embed(
                            title="Raid Deletion Preview",
                            description=(
                                f"**{raid_name}**\n"
                                f"Raid #{raid_id}\n"
                                f"Date: <t:{int(record['start_time'].timestamp())}:f>\n\n"
                                f"Signups: {signup_count}\n"
                                f"Attendance records: {attendance_count}\n\n"
                                "No DKP transactions recorded.\n"
                                "Nothing has been deleted."
                            ),
                            color=0x8B1A1A
                        )

                        embed.add_field(
                            name="Confirmation Required",
                            value=(
                                "Run /raid_delete again with "
                                "the same raid and confirm=True."
                            ),
                            inline=False
                        )

                        embed.set_footer(
                            text="Requiem Ultionis | The War Chamber"
                        )

                        await interaction.followup.send(
                            embed=embed
                        )
                        return

                    for table in (
                        "dkp_attendance",
                        "dkp_raid_sessions",
                        "signups",
                        "raids"
                    ):
                        await conn.execute(
                            f"""
                            DELETE FROM {table}
                            WHERE guild_id = $1
                            AND raid_id = $2
                            """,
                            guild_id,
                            raid_id
                        )

        except Exception as error:
            print(f"RAID DELETE ERROR: {error}")

            await interaction.followup.send(
                "Unable to delete the raid. "
                "Check the Railway logs."
            )
            return

        post_status = "No signup post recorded."

        if channel_id and message_id:
            try:
                channel = interaction.client.get_channel(
                    channel_id
                )

                if channel is None:
                    channel = await interaction.client.fetch_channel(
                        channel_id
                    )

                if getattr(channel, "guild", None) is None:
                    raise ValueError("Invalid raid channel")

                if channel.guild.id != guild_id:
                    raise ValueError("Invalid raid guild")

                message = await channel.fetch_message(
                    message_id
                )

                await message.delete()

                post_status = "Discord signup post deleted."

            except discord.NotFound:
                post_status = "Signup post already removed."

            except Exception as error:
                print(f"RAID POST DELETE ERROR: {error}")

                post_status = (
                    "Database records deleted, but the "
                    "Discord signup post must be removed manually."
                )

        embed = discord.Embed(
            title="Raid Deleted",
            description=(
                f"**{raid_name}**\n"
                f"Raid #{raid_id}\n\n"
                f"Signups removed: {signup_count}\n"
                f"Attendance records removed: {attendance_count}\n\n"
                f"{post_status}\n\n"
                "Registered characters and DKP balances "
                "were not changed."
            ),
            color=0x8B1A1A
        )

        embed.set_footer(
            text="Requiem Ultionis | The War Chamber"
        )

        await interaction.followup.send(embed=embed)

    @raid_delete.error
    async def raid_delete_error(
        self,
        interaction,
        error
    ):
        if isinstance(
            error,
            app_commands.MissingPermissions
        ):
            await interaction.response.send_message(
                "Only authorized leadership can delete raids.",
                ephemeral=True
            )
        else:
            raise error
async def setup(bot):
    await bot.add_cog(Raids(bot))
    bot.add_view(RaidSignupView())
    print("Persistent raid signup buttons registered.")
