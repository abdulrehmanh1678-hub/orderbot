# orderbot

[![CI](https://github.com/abdulrehmanh1678-hub/orderbot/actions/workflows/ci.yml/badge.svg)](https://github.com/abdulrehmanh1678-hub/orderbot/actions/workflows/ci.yml)

A Telegram bot that takes pickup and delivery orders for a small food business. Customers order by
pressing buttons in a chat. The owner answers each order, runs the menu and sees the day's totals in
the same app. Nobody pays online: customers pay when they collect or when the food arrives.

![A customer has placed an order, and the owner's chat shows it with buttons to accept it or turn it down](docs/order.png)

*Simulated chats from `orderbot demo`. The bot is the real program, but these are not Telegram
screenshots. Copper Ladle Kitchen and everyone in the pictures are invented.*

## Try it in a minute, without Telegram

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which also fetches Python.

```sh
git clone https://github.com/abdulrehmanh1678-hub/orderbot
cd orderbot
uv run orderbot demo
```

Open http://127.0.0.1:8090 and play both sides: order as a customer on the left, and answer as the
owner on the right.

## What it does

**For customers**

- Browse the menu, fill a cart, and see at once what has sold out or is running low.
- Pick a size, answer other questions about a dish and add extras, with the price on the button.
- Choose pickup or delivery, then as soon as possible or a time within opening hours.
- Check the whole order with tax and delivery before confirming, and change any part of it.
- Get a message at each stage, cancel until the kitchen answers, and repeat an old order.
- Have the bot forget their saved phone number and address.

**For the owner**

- Each new order arrives as one message that stays up to date, with a button for the next step:
  accept with a ready time, start preparing, ready, out for delivery, paid.
- Turn an order down with a reason, which the customer sees.
- Change the time when the kitchen runs late, and the customer hears about it.
- Get a reminder of an order that waits for an answer. After an hour without one, the bot turns the
  order down itself, so no customer waits for food that isn't coming.
- Change prices, names, descriptions, sections, sizes and extras, mark things as sold out, or set how
  many portions are left.
- Set opening hours for each day, including split shifts and closing after midnight, add days off,
  and pause orders with one button.
- See the day's totals and best sellers, and export orders to CSV.
- Several people can be owners. Everyone sees the same state, whoever pressed the button.

| A delivery on its way | Editing the menu | The day's totals |
| --- | --- | --- |
| ![The customer's chat has a message for each stage, and the owner's shows the order as on the way](docs/on-the-way.png) | ![The owner's chat shows a dish with buttons for its price, portions and description](docs/menu.png) | ![The owner's chat shows completed orders, food, delivery fees, tax and best sellers](docs/totals.png) |

## Run it on Telegram

1. In Telegram, open a chat with [@BotFather](https://t.me/BotFather), send `/newbot` and answer its
   questions. It gives you a token. Anyone who has the token controls the bot, so keep it private.
2. Copy `.env.example` to `.env` and put the token after `BOT_TOKEN=`.
3. Put your own Telegram id after `OWNER_IDS=`. If you don't know it, write any number for now,
   start the bot, send it `/id`, then put the number it answers in the file and restart.
4. Edit [`config/business.toml`](config/business.toml): name, address, timezone, tax, delivery fee,
   hours and menu.
5. Start it:

   ```sh
   docker compose up --build --detach
   ```

   Or without Docker: `uv run --env-file .env orderbot run`
6. Every owner sends the bot `/start` once. Telegram doesn't let a bot write to someone first.

The menu and hours in the file are only the starting point. After the first start they live in the
database and the owner changes them in the chat. The other settings are read from the file at each
start.

| Command | What it does |
| --- | --- |
| `orderbot run` | Runs the bot |
| `orderbot demo` | Runs the bot against a simulated Telegram in the browser |
| `orderbot check` | Checks `business.toml` and explains any mistake |
| `orderbot export orders.csv --from 2026-06-01 --to 2026-06-30` | Writes orders to a CSV file |
| `orderbot backup copy.db` | Copies the database safely, also while the bot is running |

With Docker, put `docker compose exec bot` in front and write files to `/data`, for example
`docker compose exec bot orderbot backup /data/copy.db`.

## The parts that are easy to get wrong

**Pressing a button twice.** People double-tap, and Telegram sends an update again if the bot stops
before confirming it. Buttons here carry the result they lead to ("make it 2", "accepted") and not a
step ("one more", "next"), so a repeat changes nothing. Each checkout has its own number that the
database accepts once, so five taps on *Place order* make one order.

**A restart in the middle.** Everything one update changes is saved in one transaction together with
the update's id. The messages it causes are saved there too, in an outbox, and sent afterwards. If
the process dies at any point, the update is either fully done or handled again from the start, and
no message is forgotten. The tests kill the process with `kill -9` at three different moments to
check this.

**The price on the screen.** The confirm button carries a fingerprint of what the customer saw. If
the owner changes a price in the meantime, the customer sees the new total and confirms again.

**The last portion.** Stock is checked and reduced in the same transaction that places the order, so
two customers can't both get it. A rejected or cancelled order puts its portions back.

**Money.** Amounts are whole cents, never floats. Tax is worked out once on the food subtotal, with
halves rounded up, and the database itself refuses an order whose parts don't add up to its total.

**Time.** Opening hours follow the shop's own timezone, including nights when the clocks change and
shifts that end after midnight. A day's totals end at midnight in the shop's city.

**Who may do what.** Every owner command and button sits behind one check of the sender's id. A
customer who forges an owner's button, or asks for somebody else's order, gets nothing.

## How it is built

```
src/orderbot/
  shop/         The business: menu, carts, hours, checkout, orders, reports. Knows nothing of Telegram.
  bot/          Handlers, screens and buttons, plus the outbox and the update loop.
  simulator/    A local stand-in for Telegram's Bot API, for the tests and the demo.
  db.py         SQLite: the schema, migrations and transactions.
```

It uses Python 3.11 or newer, [aiogram](https://docs.aiogram.dev/) 3 for the Bot API, and SQLite, so
there is no database server to run. Updates are handled one at a time, in order. For one shop that
is fast enough, and it removes a whole class of race conditions.

## Tests

```sh
uv run pytest
uv run ruff check . && uv run mypy
```

There are 341 tests. Most hold whole conversations: the real bot runs, talks HTTP to the stand-in,
and simulated people press the buttons they can see. The stand-in refuses what Telegram documents as
errors, such as broken markup, button data over 64 bytes, or an edit that changes nothing. Other
tests drop connections, return errors, block the bot, and let four people press random buttons with
restarts in between while the stock and totals have to stay right.

**This bot has not been run against the real Telegram service yet.** The stand-in is written from the
public documentation, and the real service can differ. Place a few orders with yourself before giving
the bot to customers.

## Limits

- One shop and one language for each bot. The texts are in English, in `bot/*_views.py`.
- No online payment, delivery zones or photos. An owner turns down an address that is too far.
- An item takes up to three questions, extras included, and up to six answers go with one portion. All
  sizes of an item share its number of portions left.
- Run one copy of the bot. It fetches updates itself (long polling), so it needs no domain or open
  port, but two copies with the same token would compete.
- If the connection drops after Telegram accepts a message and before the bot hears so, that one
  message can arrive twice. The order itself can't.
- Names, phone numbers and addresses are stored unencrypted in the database, as the shop's order
  records. Protect the server and the backups accordingly.

## Licence

[MIT](LICENSE)
