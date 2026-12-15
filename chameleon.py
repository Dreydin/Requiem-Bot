import os
import time
import asyncio
import discord

print(f"discord.py version: {discord.__version__}")

from discord.ext import commands
from database import connect_database

intents = discord.Intents.default()
intents.voice_states = True
intents.message_content = True


class RequiemBot(commands.Bot):
    async def setup_hook(self):
        for module in ["characters", "raids", "dkp", "auctions"]:
            try:
                await self.load_extension(module)
                print(f"{module} module loaded successfully.")
            except Exception as error:
                print(
                    f"MODULE ERROR: {module} | "
                    f"{type(error).__name__}: {error}"
                )


bot = RequiemBot(
    command_prefix="!",
    intents=intents
)

CREATE_CHANNEL_NAME = "➕ Create Group"

TEMP_CHANNELS = {}
USER_COOLDOWNS = {}

USER_COOLDOWN = 30
GLOBAL_COOLDOWN = 5
RATE_LIMIT_PAUSE = 1800

last_creation = float("-inf")
blocked_until = 0

channel_lock = asyncio.Lock()
database_lock = asyncio.Lock()

commands_synced = False


def handle_http_error(error, action):
    global blocked_until

    if error.status == 429:
        blocked_until = time.monotonic() + RATE_LIMIT_PAUSE
        print(
            f"RATE LIMIT: {action} blocked. "
            "Channel modifications paused for 30 minutes."
        )
    else:
        print(f"ERROR: {action} | HTTP {error.status}")


@bot.event
async def on_ready():
    global commands_synced

    print(f"Chameleon online as: {bot.user}")
    print("Watching for players joining Create Group...")

    async with database_lock:
        try:
            await asyncio.wait_for(
                connect_database(),
                timeout=15
            )
            print("Requiem database is ready.")

        except Exception as error:
            print(
                f"DATABASE ERROR: {type(error).__name__}. "
                "Create Group will remain operational."
            )

    if not commands_synced:
        try:
            synced = await bot.tree.sync()
            commands_synced = True

            print(
                f"Successfully synchronized "
                f"{len(synced)} slash commands."
            )

        except discord.HTTPException as error:
            handle_http_error(error, "Command sync")


@bot.event
async def on_voice_state_update(member, before, after):
    global last_creation

    if member.bot or before.channel == after.channel:
        return

    print(
        f"VOICE EVENT: {member.display_name} | "
        f"{before.channel} -> {after.channel}"
    )

    async with channel_lock:

        if before.channel is not None:
            channel = before.channel

            if (
                channel.id in TEMP_CHANNELS
                and len(channel.members) == 0
                and time.monotonic() >= blocked_until
            ):
                try:
                    await channel.delete(
                        reason="Temporary group is empty"
                    )

                    TEMP_CHANNELS.pop(channel.id, None)

                    print(
                        f"Deleted empty channel: {channel.name}"
                    )

                except discord.NotFound:
                    TEMP_CHANNELS.pop(channel.id, None)

                except discord.HTTPException as error:
                    handle_http_error(
                        error, "Channel deletion"
                    )

        if after.channel is None:
            return

        if after.channel.name != CREATE_CHANNEL_NAME:
            return

        if member.voice is None:
            return

        if member.voice.channel != after.channel:
            return

        now = time.monotonic()

        if now < blocked_until:
            print("Group creation paused due to rate limit.")
            return

        previous = USER_COOLDOWNS.get(
            member.id, float("-inf")
        )

        if now - previous < USER_COOLDOWN:
            print(f"User cooldown: {member.display_name}")
            return

        if now - last_creation < GLOBAL_COOLDOWN:
            print("Global creation cooldown active.")
            return

        USER_COOLDOWNS[member.id] = now
        last_creation = now

        try:
            channel = await member.guild.create_voice_channel(
                name=f"{member.display_name}'s Group",
                category=after.channel.category,
                reason="Temporary player group"
            )

            TEMP_CHANNELS[channel.id] = member.id

            if (
                member.voice is not None
                and member.voice.channel == after.channel
            ):
                await member.move_to(channel)

                print(
                    f"Created group channel for "
                    f"{member.display_name}"
                )

            elif len(channel.members) == 0:
                await channel.delete()
                TEMP_CHANNELS.pop(channel.id, None)

        except discord.HTTPException as error:
            handle_http_error(
                error, "Group creation or move"
            )


@bot.tree.command(
    name="rename",
    description="Rename your group channel"
)
async def rename(
    interaction: discord.Interaction,
    new_name: str
):

    if interaction.user.voice is None:
        await interaction.response.send_message(
            "You are not in a voice channel.",
            ephemeral=True
        )
        return

    channel = interaction.user.voice.channel

    if channel.id not in TEMP_CHANNELS:
        await interaction.response.send_message(
            "You can only rename temporary group channels.",
            ephemeral=True
        )
        return

    if TEMP_CHANNELS[channel.id] != interaction.user.id:
        await interaction.response.send_message(
            "Only the group creator can rename this channel.",
            ephemeral=True
        )
        return

    if time.monotonic() < blocked_until:
        await interaction.response.send_message(
            "Channel modifications are temporarily paused.",
            ephemeral=True
        )
        return

    new_name = new_name.strip()

    if not new_name or len(new_name) > 100:
        await interaction.response.send_message(
            "Channel names must be between 1 and 100 characters.",
            ephemeral=True
        )
        return

    if new_name == CREATE_CHANNEL_NAME:
        await interaction.response.send_message(
            "That channel name is reserved.",
            ephemeral=True
        )
        return

    await interaction.response.defer(ephemeral=True)

    try:
        await channel.edit(name=new_name)

        await interaction.followup.send(
            f"Channel renamed to {new_name}.",
            ephemeral=True
        )

    except discord.HTTPException as error:
        handle_http_error(error, "Channel rename")

        await interaction.followup.send(
            "Unable to rename the channel right now.",
            ephemeral=True
        )


token = os.getenv("DISCORD_BOT_TOKEN")

if not token:
    raise RuntimeError(
        "DISCORD_BOT_TOKEN has not been set."
    )

bot.run(token)
