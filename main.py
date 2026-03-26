import asyncio
import os
import time
import uuid
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputFile
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ConversationHandler, ContextTypes, filters
)
from config import BOT_TOKEN, ADMIN_IDS, MAX_WORKERS
from utils import (
    init_db, save_account, fetch_accounts, fetch_all_accounts,
    clear_accounts, build_txt_file, make_progress_bar, parse_proxy
)
from core import GeneratorWorker

# ─── STATES ──────────────────────────────────────────────────
PROXY, ACCOUNT_COUNT, WORKER_COUNT, PASSWORD_TYPE, CUSTOM_PASSWORD, CONFIRM = range(6)


# ─── HELPERS ─────────────────────────────────────────────────

def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def progress_text(worker: GeneratorWorker, elapsed: int) -> str:
    bar = make_progress_bar(worker.completed, worker.total)
    mins, secs = divmod(elapsed, 60)
    worker_lines = "\n".join(
        f"  🔧 Worker {wid} → {status}"
        for wid, status in worker.worker_status.items()
    )
    return (
        f"🔄 <b>Grok Account Generator — Running</b>\n\n"
        f"{bar}\n\n"
        f"📊 Progress  : {worker.completed} / {worker.total}\n"
        f"✅ Success   : {worker.success}\n"
        f"❌ Failed    : {worker.failed}\n"
        f"⏳ In Queue  : {worker.total - worker.completed}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>Worker Status:</b>\n{worker_lines}\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"⏱ Elapsed   : {mins:02d}:{secs:02d}"
    )


# ─── /start ──────────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = [
        [InlineKeyboardButton("🚀 Generate Accounts", callback_data="gen_start")],
        [InlineKeyboardButton("📁 My Accounts", callback_data="accounts_1"),
         InlineKeyboardButton("❓ Help", callback_data="help")]
    ]
    await update.message.reply_text(
        "👾 <b>Grok Account Generator Bot</b>\n\n"
        "Automatically generates Grok accounts with temp emails.\n\n"
        "Tap below to get started:",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode="HTML"
    )


# ─── /help ───────────────────────────────────────────────────

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "📖 <b>Commands</b>\n\n"
        "/start — Main menu\n"
        "/generate — Start account generation wizard\n"
        "/accounts — View generated accounts\n"
        "/status — Check active generation\n"
        "/cancel — Stop current generation\n"
        "/help — This message"
    )
    target = update.message or update.callback_query.message
    await target.reply_text(text, parse_mode="HTML")


# ─── GENERATION WIZARD ───────────────────────────────────────

async def generate_entry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Entry point — /generate command or inline button"""
    user_id = update.effective_user.id
    context.user_data.clear()
    context.user_data["session_id"] = str(uuid.uuid4())[:8]

    if is_admin(user_id):
        kb = [
            [InlineKeyboardButton("➕ Add Proxy", callback_data="proxy_add")],
            [InlineKeyboardButton("⏭ Skip (Use Host IP)", callback_data="proxy_skip")]
        ]
        text = "🌐 <b>Step 1 — Proxy Setup</b>\n\nAdmins can skip proxy. Choose an option:"
    else:
        kb = [[InlineKeyboardButton("➕ Add Proxy", callback_data="proxy_add")]]
        text = "🌐 <b>Step 1 — Proxy Setup</b>\n\nProxy is required. Tap to add your proxy:"

    target = update.message if update.message else update.callback_query.message
    await target.reply_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode="HTML")
    return PROXY


async def proxy_add_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    await update.callback_query.message.reply_text(
        "📨 Send your proxy in this format:\n"
        "<code>http://user:pass@ip:port</code>\n"
        "or <code>http://ip:port</code>",
        parse_mode="HTML"
    )
    return PROXY


async def proxy_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    proxy = parse_proxy(update.message.text.strip())
    if not proxy:
        await update.message.reply_text("❌ Invalid proxy format. Try again:")
        return PROXY
    context.user_data["proxy"] = proxy
    await update.message.reply_text(f"✅ Proxy set: <code>{update.message.text.strip()}</code>", parse_mode="HTML")
    return await ask_account_count(update, context)


async def proxy_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    context.user_data["proxy"] = None
    await update.callback_query.message.reply_text("⏭ Skipped proxy — using host IP.")
    return await ask_account_count(update.callback_query, context)


async def ask_account_count(update, context):
    target = update.message if hasattr(update, "message") and update.message else update.message
    await target.reply_text(
        "📊 <b>Step 2 — Account Count</b>\n\nHow many accounts do you want to generate?\nSend a number (e.g. <code>10</code>):",
        parse_mode="HTML"
    )
    return ACCOUNT_COUNT


async def account_count_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        count = int(update.message.text.strip())
        if count < 1:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Please send a valid number greater than 0:")
        return ACCOUNT_COUNT

    context.user_data["count"] = count
    await update.message.reply_text(f"✅ Will generate <b>{count}</b> accounts.", parse_mode="HTML")

    kb = [[InlineKeyboardButton(str(i), callback_data=f"workers_{i}") for i in range(1, MAX_WORKERS + 1)]]
    await update.message.reply_text(
        "⚙️ <b>Step 3 — Workers</b>\n\nHow many parallel workers? (Max 5)\nMore = faster but higher detection risk:",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode="HTML"
    )
    return WORKER_COUNT


async def worker_count_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    workers = int(update.callback_query.data.split("_")[1])
    context.user_data["workers"] = workers
    await update.callback_query.message.reply_text(f"✅ Workers set to <b>{workers}</b>.", parse_mode="HTML")

    kb = [
        [InlineKeyboardButton("🎲 Randomize", callback_data="pass_random")],
        [InlineKeyboardButton("✏️ Custom Password", callback_data="pass_custom")]
    ]
    await update.callback_query.message.reply_text(
        "🔐 <b>Step 4 — Password Type</b>\n\nChoose password mode:",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode="HTML"
    )
    return PASSWORD_TYPE


async def password_random(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    context.user_data["pass_mode"] = "random"
    context.user_data["custom_pass"] = None
    return await show_confirm(update.callback_query, context)


async def password_custom_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    await update.callback_query.message.reply_text("✏️ Send your custom password:")
    return CUSTOM_PASSWORD


async def custom_password_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["pass_mode"] = "custom"
    context.user_data["custom_pass"] = update.message.text.strip()
    return await show_confirm(update.message, context)


async def show_confirm(target, context: ContextTypes.DEFAULT_TYPE):
    d = context.user_data
    proxy_display = str(d.get("proxy", {}).get("server", "Host IP")) if d.get("proxy") else "Host IP"
    pass_display = "Randomized" if d["pass_mode"] == "random" else f"Custom ({d['custom_pass']})"

    text = (
        f"╔══════════════════════════╗\n"
        f"  🤖 <b>Grok Account Generator</b>\n"
        f"  ─────────────────────────\n"
        f"  🌐 Proxy     : <code>{proxy_display}</code>\n"
        f"  📊 Accounts  : <b>{d['count']}</b>\n"
        f"  ⚙️ Workers   : <b>{d['workers']}</b>\n"
        f"  🔐 Password  : <b>{pass_display}</b>\n"
        f"╚══════════════════════════╝"
    )
    kb = [
        [InlineKeyboardButton("🚀 Start Generating", callback_data="confirm_start")],
        [InlineKeyboardButton("✏️ Edit Settings", callback_data="gen_start")]
    ]
    msg = target if hasattr(target, "reply_text") else target.message
    await msg.reply_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode="HTML")
    return CONFIRM


async def confirm_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    d = context.user_data

    progress_msg = await update.callback_query.message.reply_text(
        "⏳ Starting generation...",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🛑 Stop Generation", callback_data="cancel_gen")]]
        )
    )

    start_time = time.time()

    async def on_update(worker: GeneratorWorker):
        elapsed = int(time.time() - start_time)
        try:
            await progress_msg.edit_text(
                progress_text(worker, elapsed),
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("🛑 Stop Generation", callback_data="cancel_gen")]]
                ),
                parse_mode="HTML"
            )
        except Exception:
            pass

    async def on_account_done(session_id, email, password, status):
        await save_account(session_id, email, password, status)

    worker = GeneratorWorker(
        session_id=d["session_id"],
        total=d["count"],
        num_workers=d["workers"],
        password_mode=d["pass_mode"],
        custom_password=d.get("custom_pass"),
        proxy=d.get("proxy"),
        on_update=on_update,
        on_account_done=on_account_done
    )

    context.user_data["active_worker"] = worker
    await worker.run()

    # Done
    elapsed = int(time.time() - start_time)
    mins, secs = divmod(elapsed, 60)
    kb = [
        [InlineKeyboardButton("📄 Download Accounts (TXT)", callback_data=f"dl_{d['session_id']}")],
        [InlineKeyboardButton("🔁 Generate More", callback_data="gen_start"),
         InlineKeyboardButton("🗑 Clear Session", callback_data=f"clear_{d['session_id']}")]
    ]
    await progress_msg.edit_text(
        f"✅ <b>Generation Complete!</b>\n\n"
        f"📊 Total     : {d['count']}\n"
        f"✅ Success   : {worker.success}\n"
        f"❌ Failed    : {worker.failed}\n\n"
        f"⏱ Time Taken : {mins:02d}:{secs:02d}",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode="HTML"
    )
    return ConversationHandler.END


# ─── /cancel ─────────────────────────────────────────────────

async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    worker = context.user_data.get("active_worker")
    if worker:
        worker.cancel()
        await update.message.reply_text("🛑 Generation cancelled. Accounts generated so far are saved.")
    else:
        await update.message.reply_text("No active generation to cancel.")
    return ConversationHandler.END


async def cancel_gen_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer("Stopping...")
    worker = context.user_data.get("active_worker")
    if worker:
        worker.cancel()
    await update.callback_query.message.reply_text("🛑 Generation stopped. Saved accounts so far.")


# ─── /accounts ───────────────────────────────────────────────

async def accounts_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    session_id = context.user_data.get("session_id")
    if not session_id:
        await update.message.reply_text("No session found. Generate some accounts first with /generate")
        return
    await show_accounts_page(update.message, context, session_id, 1)


async def show_accounts_page(target, context, session_id: str, page: int):
    rows, total = await fetch_accounts(session_id, page)
    if not rows:
        await target.reply_text("📭 No accounts found for this session.")
        return

    from config import ACCOUNTS_PER_PAGE
    total_pages = (total + ACCOUNTS_PER_PAGE - 1) // ACCOUNTS_PER_PAGE
    lines = "\n".join(
        f"{(page-1)*ACCOUNTS_PER_PAGE + i+1}. <code>{r[0]}</code> : <code>{r[1]}</code> → {'✅' if r[2]=='SUCCESS' else '❌'}"
        for i, r in enumerate(rows)
    )
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("◀ Prev", callback_data=f"accounts_{page-1}"))
    nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data="noop"))
    if page < total_pages:
        nav.append(InlineKeyboardButton("Next ▶", callback_data=f"accounts_{page+1}"))

    kb = [nav, [
        InlineKeyboardButton("📥 Download All (TXT)", callback_data=f"dl_{session_id}"),
        InlineKeyboardButton("🗑 Clear History", callback_data=f"clear_{session_id}")
    ]]
    await target.reply_text(
        f"📁 <b>Generated Accounts</b> — Session #{session_id}\n\n{lines}",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode="HTML"
    )


async def accounts_page_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    page = int(update.callback_query.data.split("_")[1])
    session_id = context.user_data.get("session_id")
    if session_id:
        await show_accounts_page(update.callback_query.message, context, session_id, page)


async def download_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    session_id = update.callback_query.data.split("_", 1)[1]
    rows = await fetch_all_accounts(session_id)
    if not rows:
        await update.callback_query.message.reply_text("No accounts to download.")
        return
    filename = build_txt_file(rows, f"accounts_{session_id}.txt")
    with open(filename, "rb") as f:
        await update.callback_query.message.reply_document(
            document=InputFile(f, filename=filename),
            caption=f"📄 {len(rows)} accounts — Session #{session_id}"
        )
    os.remove(filename)


async def clear_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    session_id = update.callback_query.data.split("_", 1)[1]
    await clear_accounts(session_id)
    await update.callback_query.message.reply_text("🗑 Session accounts cleared.")


# ─── /status ─────────────────────────────────────────────────

async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    worker = context.user_data.get("active_worker")
    if not worker:
        await update.message.reply_text("No active generation running.")
        return
    await update.message.reply_text(
        f"📊 Active Generation\n\n"
        f"Progress : {worker.completed}/{worker.total}\n"
        f"✅ Success: {worker.success}  ❌ Failed: {worker.failed}",
        parse_mode="HTML"
    )


# ─── MAIN ────────────────────────────────────────────────────

async def main():
    await init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    conv = ConversationHandler(
        entry_points=[
            CommandHandler("generate", generate_entry),
            CallbackQueryHandler(generate_entry, pattern="^gen_start$")
        ],
        states={
            PROXY: [
                CallbackQueryHandler(proxy_add_prompt, pattern="^proxy_add$"),
                CallbackQueryHandler(proxy_skip, pattern="^proxy_skip$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, proxy_receive)
            ],
            ACCOUNT_COUNT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, account_count_receive)
            ],
            WORKER_COUNT: [
                CallbackQueryHandler(worker_count_receive, pattern="^workers_")
            ],
            PASSWORD_TYPE: [
                CallbackQueryHandler(password_random, pattern="^pass_random$"),
                CallbackQueryHandler(password_custom_prompt, pattern="^pass_custom$")
            ],
            CUSTOM_PASSWORD: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, custom_password_receive)
            ],
            CONFIRM: [
                CallbackQueryHandler(confirm_start, pattern="^confirm_start$")
            ]
        },
        fallbacks=[CommandHandler("cancel", cancel_cmd)],
        allow_reentry=True
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("accounts", accounts_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("cancel", cancel_cmd))
    app.add_handler(conv)
    app.add_handler(CallbackQueryHandler(help_cmd, pattern="^help$"))
    app.add_handler(CallbackQueryHandler(accounts_page_callback, pattern="^accounts_"))
    app.add_handler(CallbackQueryHandler(download_callback, pattern="^dl_"))
    app.add_handler(CallbackQueryHandler(clear_callback, pattern="^clear_"))
    app.add_handler(CallbackQueryHandler(cancel_gen_callback, pattern="^cancel_gen$"))
    app.add_handler(CallbackQueryHandler(lambda u, c: u.callback_query.answer(), pattern="^noop$"))

    print("Bot is running...")
    await app.run_polling()


if __name__ == "__main__":
    asyncio.run(main())
