import asyncio
import json
import re
from html.parser import HTMLParser

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from database import connect_database

COLOR = 0x8B1A1A
MENTIONS = discord.AllowedMentions.none()


class Tooltip(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "tr", "div", "table"):
            self.parts.append("\n")
        elif tag == "td":
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("tr", "div", "table"):
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)

    def plain(self):
        return "\n".join(
            line.strip() for line in "".join(self.parts).splitlines()
            if line.strip()
        )


class CustomBid(discord.ui.Modal, title="Enter your DKP bid"):
    amount = discord.ui.TextInput(
        label="Total DKP bid", max_length=19
    )

    def __init__(self, cog, auction_id):
        super().__init__()
        self.cog = cog
        self.auction_id = auction_id

    async def on_submit(self, interaction):
        try:
            amount = int(str(self.amount).strip())
            if not 0 < amount < 2**63:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "Enter a positive whole number.", ephemeral=True
            )
            return
        await self.cog.bid(interaction, self.auction_id, amount, False)


class Auctions(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.refresh_lock = asyncio.Lock()
        self.item_lock = asyncio.Lock()
        self.pending = set()
        self.catalog = []
        self.catalog_task = None

    async def cog_load(self):
        self.worker.start()
        self.catalog_task = asyncio.create_task(self.load_catalog())

    def cog_unload(self):
        self.worker.cancel()
        if self.catalog_task:
            self.catalog_task.cancel()

    async def load_catalog(self):
        while True:
            try:
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=90)
                ) as session:
                    async with session.get(
                        "https://gblaku.github.io/wow-forever-kb/api/items.json"
                    ) as response:
                        response.raise_for_status()
                        data = await response.json(content_type=None)
                if isinstance(data, dict):
                    data = data.get("items", data.get("data", []))
                entries = []
                for item in data:
                    name = item.get("name")
                    item_id = str(item.get("id", ""))
                    if isinstance(name, str) and name.strip() and item_id.isdigit():
                        entries.append((name.strip(), item_id))
                if not entries:
                    raise ValueError("Empty item catalog")
                self.catalog = sorted(set(entries))
                print(f"Forever item catalog loaded: {len(self.catalog)} items")
                await asyncio.sleep(86400)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                print(f"Forever catalog unavailable: {error}")
                await asyncio.sleep(300)

    async def manual_item(self, name):
        name = name.strip()
        if not name or len(name) > 200:
            raise ValueError("Enter an item name of 1 to 200 characters.")
        pool = await connect_database()
        async with pool.acquire() as conn:
            return await conn.fetchrow(
                """INSERT INTO dkp_items
                   (source, external_item_id, item_name, metadata)
                   VALUES ('manual', $1, $2, '{}'::jsonb)
                   ON CONFLICT (source, external_item_id) DO UPDATE
                   SET updated_at=NOW()
                   RETURNING *""", name.casefold(), name
            )

    async def item_lookup(self, item):
        item = item.strip()
        if item.startswith("manual:"):
            return await self.manual_item(item[7:])
        if item.startswith("catalog:"):
            _, item_id, name = item.split(":", 2)
            try:
                return await self.item_lookup(item_id)
            except (ValueError, aiohttp.ClientError, asyncio.TimeoutError):
                return await self.manual_item(name)
        match = re.fullmatch(
            r"https://(?:www\.)?wowhead\.com/forever/item=(\d+)(?:[/?#&].*)?",
            item
        )
        external_id = match.group(1) if match else item
        pool = await connect_database()
        if not re.fullmatch(r"[0-9]{1,10}", external_id):
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    """SELECT * FROM dkp_items
                       WHERE source='wowhead-forever'
                       AND LOWER(item_name)=LOWER($1)
                       ORDER BY updated_at DESC LIMIT 1""", item
                )
            if row:
                return row
            matches = [(name, iid) for name, iid in self.catalog
                       if name.casefold() == item.casefold()]
            if len(matches) == 1:
                try:
                    return await self.item_lookup(matches[0][1])
                except (ValueError, aiohttp.ClientError, asyncio.TimeoutError):
                    pass
            return await self.manual_item(item)
        external_id = str(int(external_id))
        if external_id == "0":
            raise ValueError("Invalid item ID.")
        async with self.item_lock:
            async with pool.acquire() as conn:
                cached = await conn.fetchrow(
                    """SELECT * FROM dkp_items
                       WHERE source='wowhead-forever'
                       AND external_item_id=$1""", external_id
                )
            if cached:
                return cached
            endpoint = (
                "https://nether.wowhead.com/forever/tooltip/item/"
                + external_id
            )
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=10)
            ) as session:
                async with session.get(endpoint, allow_redirects=False) as response:
                    if response.status != 200:
                        raise ValueError(
                            f"Wowhead lookup failed (HTTP {response.status}). "
                            "No auction was created."
                        )
                    data = await response.json(content_type=None)
            name = data.get("name")
            if not isinstance(name, str) or not name.strip():
                raise ValueError("Wowhead did not return a valid item.")
            parser = Tooltip()
            parser.feed(str(data.get("tooltip", "")))
            icon = str(data.get("icon", ""))
            icon_url = None
            if re.fullmatch(r"[a-zA-Z0-9_]+", icon):
                icon_url = (
                    "https://wow.zamimg.com/images/wow/icons/large/"
                    + icon + ".jpg"
                )
            metadata = json.dumps({
                "tooltip": parser.plain()[:3500],
                "quality": data.get("quality")
            })
            async with pool.acquire() as conn:
                return await conn.fetchrow(
                    """INSERT INTO dkp_items
                       (source,external_item_id,item_name,item_url,icon_url,metadata)
                       VALUES ('wowhead-forever',$1,$2,$3,$4,$5::jsonb)
                       ON CONFLICT (source,external_item_id) DO UPDATE
                       SET item_name=EXCLUDED.item_name,
                           item_url=EXCLUDED.item_url,
                           icon_url=EXCLUDED.icon_url,
                           metadata=EXCLUDED.metadata,updated_at=NOW()
                       RETURNING *""",
                    external_id, name[:200],
                    "https://www.wowhead.com/forever/item=" + external_id,
                    icon_url, metadata
                )

    async def item_autocomplete(self, interaction, current):
        query = current.strip().casefold()
        choices = []
        seen = set()
        if query and len(current) <= 93:
            choices.append(app_commands.Choice(
                name=("Use typed name: " + current)[:100],
                value="manual:" + current
            ))
        matches = [(name, iid) for name, iid in self.catalog
                   if query in name.casefold()]
        matches.sort(key=lambda x: (
            not x[0].casefold().startswith(query), x[0].casefold()
        ))
        for name, iid in matches[:24]:
            value = f"catalog:{iid}:{name}"
            if len(value) > 100:
                value = iid
            choices.append(app_commands.Choice(name=name[:100], value=value))
            seen.add(iid)
        if len(choices) < 25:
            try:
                pool = await asyncio.wait_for(connect_database(), timeout=0.8)
                async with pool.acquire(timeout=0.5) as conn:
                    rows = await conn.fetch(
                        """SELECT item_name,external_item_id,source FROM dkp_items
                           WHERE strpos(LOWER(item_name),LOWER($1))>0
                           ORDER BY item_name LIMIT 25""", current, timeout=0.6
                    )
                for row in rows:
                    iid = row["external_item_id"]
                    value = iid if row["source"] == "wowhead-forever" else (
                        "manual:" + row["item_name"]
                    )
                    if value in seen or len(value) > 100:
                        continue
                    seen.add(value)
                    choices.append(app_commands.Choice(
                        name=row["item_name"][:100], value=value
                    ))
                    if len(choices) == 25:
                        break
            except Exception:
                pass
        return choices[:25]

    def render(self, row):
        metadata = row["metadata"] or {}
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        colors = {"2": 0x1EFF00, "3": 0x0070DD,
                  "4": 0xA335EE, "5": 0xFF8000}
        embed = discord.Embed(
            title=row["item_name"],
            url=row["item_url"],
            description=discord.utils.escape_markdown(
                metadata.get("tooltip") or ("See Wowhead for item stats." if row["item_url"] else "Manual item — stats unavailable.")
            )[:3500],
            color=colors.get(str(metadata.get("quality")), COLOR)
        )
        if row["icon_url"]:
            embed.set_thumbnail(url=row["icon_url"])
        aid = row["auction_id"]
        price = row["highest_bid"]
        bidder = row["highest_bidder"]
        status = row["status"]
        view = discord.ui.View(timeout=None)
        if status == "open":
            minimum = row["opening_bid"] if price is None else price + row["bid_increment"]
            embed.add_field(name="Current bid", value=str(price or 0) + " DKP")
            embed.add_field(name="Next minimum", value=f"{minimum} DKP")
            embed.add_field(name="Highest bidder",
                            value=f"<@{bidder}>" if bidder else "None")
            embed.add_field(name="Closes",
                            value=f'<t:{int(row["ends_at"].timestamp())}:R>')
            for action, label in (
                ("5", "Bid +5"), ("10", "Bid +10"),
                ("custom", "Custom bid"), ("balance", "My DKP")
            ):
                if price is None and action == "5":
                    label = "Bid 10"
                elif price is None and action == "10":
                    label = "Bid 15"
                view.add_item(discord.ui.Button(
                    label=label, custom_id=f"ruauction:{aid}:{action}",
                    style=discord.ButtonStyle.secondary if action == "balance"
                    else discord.ButtonStyle.success
                ))
        elif status == "closed":
            embed.add_field(
                name="Auction complete",
                value=f"Winner: <@{bidder}>\nPaid: {price} DKP"
                if bidder else "No bids received."
            )
        else:
            embed.add_field(name="Auction cancelled",
                            value="No DKP deducted.")
        if row["item_url"]:
            view.add_item(discord.ui.Button(
                label="View on Wowhead", url=row["item_url"], row=1
            ))
        embed.set_footer(text=f"Requiem Ultionis | The Ledger | Auction #{aid}")
        return embed, view

    async def get_row(self, conn, aid):
        return await conn.fetchrow(
            """SELECT a.*,i.item_url,i.icon_url,i.metadata
               FROM dkp_auctions a LEFT JOIN dkp_items i
               ON i.item_id=a.item_id WHERE a.auction_id=$1""", aid
        )

    async def refresh(self, aid):
        async with self.refresh_lock:
            pool = await connect_database()
            async with pool.acquire() as conn:
                row = await self.get_row(conn, aid)
            if not row or not row["message_id"]:
                return
            channel = self.bot.get_channel(row["channel_id"])
            if channel is None:
                channel = await self.bot.fetch_channel(row["channel_id"])
            message = await channel.fetch_message(row["message_id"])
            embed, view = self.render(row)
            await message.edit(embed=embed, view=view, allowed_mentions=MENTIONS)

    async def funds(self, conn, guild, player, exclude=0):
        balance = await conn.fetchval(
            """SELECT balance FROM dkp_accounts
               WHERE guild_id=$1 AND discord_id=$2 FOR UPDATE""", guild, player
        )
        locked = await conn.fetchval(
            """SELECT COALESCE(SUM(amount),0) FROM dkp_transactions
               WHERE guild_id=$1 AND discord_id=$2
               AND transaction_type='earned' AND available_at>NOW()""",
            guild, player
        )
        reserved = await conn.fetchval(
            """SELECT COALESCE(SUM(highest_bid),0) FROM dkp_auctions
               WHERE guild_id=$1 AND highest_bidder=$2
               AND status='open' AND auction_id<>$3""", guild, player, exclude
        )
        return int(balance or 0), int(locked), int(reserved)

    @app_commands.command(name="dkp_auction", description="Start a DKP loot auction")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.autocomplete(item=item_autocomplete)
    async def start_auction(self, interaction: discord.Interaction, item: str):
        await interaction.response.defer(ephemeral=True)
        aid = None
        message = None
        try:
            info = await self.item_lookup(item)
            pool = await connect_database()
            async with pool.acquire() as conn:
                aid = await conn.fetchval(
                    """INSERT INTO dkp_auctions
                       (guild_id,item_id,item_name,channel_id,created_by,ends_at)
                       VALUES ($1,$2,$3,$4,$5,NOW()+INTERVAL '5 minutes')
                       RETURNING auction_id""",
                    interaction.guild_id, info["item_id"], info["item_name"],
                    interaction.channel_id, interaction.user.id
                )
            message = await interaction.channel.send(
                f"Preparing auction #{aid}...", allowed_mentions=MENTIONS
            )
            async with pool.acquire() as conn:
                await conn.execute(
                    """UPDATE dkp_auctions SET message_id=$2,
                       ends_at=clock_timestamp()+INTERVAL '30 seconds'
                       WHERE auction_id=$1 AND status='open'""", aid, message.id
                )
            await self.refresh(aid)
        except Exception as error:
            print(f"AUCTION START ERROR: {error}")
            if aid is not None:
                try:
                    async with pool.acquire() as conn:
                        await conn.execute(
                            """UPDATE dkp_auctions SET status='cancelled',
                               closed_at=NOW() WHERE auction_id=$1
                               AND status='open'""", aid
                        )
                    if message:
                        self.pending.add(aid)
                except Exception as cleanup_error:
                    print(f"AUCTION CLEANUP ERROR: {cleanup_error}")
            await interaction.followup.send(
                str(error)[:500] if isinstance(error, ValueError)
                else "Unable to start auction. Check auction history before retrying."
            )
            return
        await interaction.followup.send(f"Auction #{aid} started.")

    @commands.Cog.listener()
    async def on_interaction(self, interaction):
        if interaction.type != discord.InteractionType.component:
            return
        custom_id = (interaction.data or {}).get("custom_id", "")
        match = re.fullmatch(r"ruauction:(\d+):(5|10|custom|balance)", custom_id)
        if not match or not interaction.guild_id:
            return
        aid, action = int(match.group(1)), match.group(2)
        if action == "custom":
            await interaction.response.send_modal(CustomBid(self, aid))
        elif action == "balance":
            await interaction.response.defer(ephemeral=True)
            try:
                pool = await connect_database()
                async with pool.acquire() as conn:
                    async with conn.transaction():
                        total, locked, reserved = await self.funds(
                            conn, interaction.guild_id, interaction.user.id
                        )
                await interaction.followup.send(
                    f"Total: {total} DKP\nLocked: {locked} DKP\n"
                    f"Reserved: {reserved} DKP\n"
                    f"Available: {max(0,total-locked-reserved)} DKP"
                )
            except Exception as error:
                print(f"AUCTION BALANCE ERROR: {error}")
                await interaction.followup.send("Unable to check balance.")
        else:
            await self.bid(interaction, aid, int(action), True)

    async def bid(self, interaction, aid, amount, quick):
        await interaction.response.defer(ephemeral=True)
        guild, player = interaction.guild_id, interaction.user.id
        try:
            pool = await connect_database()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    row = await conn.fetchrow(
                        """SELECT * FROM dkp_auctions
                           WHERE auction_id=$1 AND guild_id=$2 FOR UPDATE""",
                        aid, guild
                    )
                    if not row or row["status"] != "open" or not row["message_id"]:
                        raise ValueError("This auction is no longer open.")
                    if row["highest_bidder"] == player:
                        raise ValueError("You are already the highest bidder.")
                    price = row["highest_bid"]
                    minimum = row["opening_bid"] if price is None else price + row["bid_increment"]
                    if quick:
                        amount = minimum + (5 if amount == 10 else 0)
                    if amount < minimum or amount >= 2**63:
                        raise ValueError(f"Minimum bid: {minimum} DKP.")
                    total, locked, reserved = await self.funds(conn, guild, player, aid)
                    if amount > total - locked - reserved:
                        raise ValueError(
                            f"Insufficient available DKP: {max(0,total-locked-reserved)}."
                        )
                    now = await conn.fetchval("SELECT clock_timestamp()")
                    if now >= row["ends_at"]:
                        raise ValueError("Bidding has ended.")
                    await conn.execute(
                        """UPDATE dkp_auctions SET highest_bid=$2,
                           highest_bidder=$3,
                           ends_at=GREATEST(ends_at,$4::timestamptz+INTERVAL '10 seconds')
                           WHERE auction_id=$1""", aid, amount, player, now
                    )
                    await conn.execute(
                        """INSERT INTO dkp_bids
                           (guild_id,auction_id,discord_id,amount)
                           VALUES ($1,$2,$3,$4)""", guild, aid, player, amount
                    )
            self.pending.add(aid)
            await interaction.followup.send(f"Bid accepted: {amount} DKP.")
        except ValueError as error:
            await interaction.followup.send(str(error))
        except Exception as error:
            print(f"AUCTION BID ERROR: {error}")
            await interaction.followup.send("Unable to confirm bid. Check the auction.")

    async def settle(self, aid):
        pool = await connect_database()
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """SELECT * FROM dkp_auctions
                       WHERE auction_id=$1 AND status='open'
                       AND ends_at<=clock_timestamp() FOR UPDATE""", aid
                )
                if not row:
                    return
                guild, player, price = (
                    row["guild_id"], row["highest_bidder"], row["highest_bid"]
                )
                transaction_id = None
                status = "closed" if row["message_id"] else "cancelled"
                if player is not None and status == "closed":
                    total, locked, reserved = await self.funds(conn, guild, player, aid)
                    if price > total - locked - reserved:
                        status = "cancelled"
                        print(f"AUCTION {aid}: insufficient funds at settlement")
                    else:
                        new_balance = total - price
                        await conn.execute(
                            """UPDATE dkp_accounts SET balance=$3,updated_at=NOW()
                               WHERE guild_id=$1 AND discord_id=$2""",
                            guild, player, new_balance
                        )
                        transaction_id = await conn.fetchval(
                            """INSERT INTO dkp_transactions
                               (guild_id,discord_id,raid_id,amount,transaction_type,
                                reason,item_name,balance_after,performed_by)
                               VALUES ($1,$2,$3,$4,'spent',$5,$6,$7,$8)
                               RETURNING transaction_id""",
                            guild, player, row["raid_id"], -price,
                            f"Auction #{aid}: {row['item_name']}", row["item_name"],
                            new_balance, row["created_by"]
                        )
                await conn.execute(
                    """UPDATE dkp_auctions SET status=$2,closed_at=NOW(),
                       settlement_transaction_id=$3 WHERE auction_id=$1""",
                    aid, status, transaction_id
                )
        self.pending.add(aid)

    @app_commands.command(name="dkp_auction_cancel", description="Cancel an open auction")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def cancel(self, interaction: discord.Interaction, auction_id: str):
        await interaction.response.defer(ephemeral=True)
        try:
            aid = int(auction_id)
            if not 0 < aid < 2**63:
                raise ValueError
            pool = await connect_database()
            async with pool.acquire() as conn:
                result = await conn.fetchval(
                    """UPDATE dkp_auctions SET status='cancelled',closed_at=NOW()
                       WHERE auction_id=$1 AND guild_id=$2 AND status='open'
                       RETURNING auction_id""", aid, interaction.guild_id
                )
            if result:
                self.pending.add(aid)
            await interaction.followup.send(
                "Auction cancelled." if result else "No open auction found."
            )
        except Exception as error:
            print(f"AUCTION CANCEL ERROR: {error}")
            await interaction.followup.send("Unable to cancel auction.")

    @tasks.loop(seconds=2)
    async def worker(self):
        try:
            pool = await connect_database()
            async with pool.acquire() as conn:
                due = await conn.fetch(
                    """SELECT auction_id FROM dkp_auctions
                       WHERE status='open' AND ends_at<=clock_timestamp()
                       ORDER BY ends_at LIMIT 50"""
                )
            for row in due:
                try:
                    await self.settle(row["auction_id"])
                except Exception as error:
                    print(f"AUCTION SETTLEMENT ERROR: {error}")
            for aid in list(self.pending):
                self.pending.discard(aid)
                try:
                    await self.refresh(aid)
                except (discord.NotFound, discord.Forbidden) as error:
                    print(f"AUCTION MESSAGE ERROR: {error}")
                except Exception as error:
                    self.pending.add(aid)
                    print(f"AUCTION REFRESH ERROR: {error}")
        except Exception as error:
            print(f"AUCTION WORKER ERROR: {error}")

    @worker.before_loop
    async def recover(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                pool = await connect_database()
                async with pool.acquire() as conn:
                    rows = await conn.fetch(
                        """SELECT auction_id FROM dkp_auctions
                           WHERE status='open' OR closed_at>NOW()-INTERVAL '1 day'"""
                    )
                self.pending.update(row["auction_id"] for row in rows)
                return
            except Exception as error:
                print(f"AUCTION RECOVERY ERROR: {error}")
                await asyncio.sleep(10)


async def setup(bot):
    await bot.add_cog(Auctions(bot))
