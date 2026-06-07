#!/usr/bin/env python3
"""
Family Expense Tracker Bot
Telegram bot for tracking family expenses with budget management
"""

import calendar
import logging
import re
import os
from datetime import datetime, date, time
from zoneinfo import ZoneInfo

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from database import Database
from config import Config

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

db = Database()
config = Config()
ATHENS_TZ = ZoneInfo("Europe/Athens")

CATEGORY_EMOJIS = {
    "φαγητό":       "🍽️",
    "καύσιμα":      "⛽",
    "supermarket":  "🛒",
    "ψώνια":        "🛍️",
    "υγεία":        "💊",
    "ψυχαγωγία":    "🎬",
    "λογαριασμοί":  "📄",
    "παιδιά":       "👶",
    "κατοικίδιο":   "🐾",
    "άλλο":         "📌",
}

CATEGORIES = list(CATEGORY_EMOJIS.keys())


def is_authorized(user_id: int) -> bool:
    return user_id in config.ALLOWED_USER_IDS


# ─────────────────────────────────────────────
# Budget helpers
# ─────────────────────────────────────────────

def compute_budget_progress(category: str, b_full: dict) -> dict | None:
    """
    Returns dict with keys: spent, total, pct, remaining, days_remaining, daily_remaining,
    is_period, end_date, is_daily, daily_amount
    """
    if not b_full:
        return None

    amount = b_full['amount']
    is_daily = bool(b_full.get('is_daily', 0))
    start_str = b_full.get('start_date')
    end_str = b_full.get('end_date')

    now = datetime.now(ATHENS_TZ)
    today = now.date()

    if end_str:
        end = date.fromisoformat(end_str)
        start = date.fromisoformat(start_str) if start_str else today
        days_total = max(1, (end - start).days + 1)
        budget_total = amount * days_total if is_daily else amount
        end_for_query = min(today, end).isoformat()
        if category == 'total':
            spent = db.get_period_total(start.isoformat(), end_for_query)
        else:
            spent = db.get_period_category_total(category, start.isoformat(), end_for_query)
        days_remaining = max(1, (end - today).days + 1)
    else:
        days_in_month = calendar.monthrange(now.year, now.month)[1]
        budget_total = amount * days_in_month if is_daily else amount
        if category == 'total':
            spent = db.get_month_total()
        else:
            spent = db.get_month_category_total(category)
        days_remaining = max(1, days_in_month - today.day + 1)

    if budget_total <= 0:
        return None

    pct = (spent / budget_total) * 100
    remaining = budget_total - spent
    daily_remaining = remaining / days_remaining if remaining > 0 else 0

    return {
        'spent': spent,
        'total': budget_total,
        'pct': pct,
        'remaining': remaining,
        'days_remaining': days_remaining,
        'daily_remaining': daily_remaining,
        'is_period': bool(end_str),
        'end_date': date.fromisoformat(end_str) if end_str else None,
        'is_daily': is_daily,
        'daily_amount': amount if is_daily else None,
    }


def budget_bar(pct: float) -> str:
    filled = int(min(pct, 100) / 10)
    bar = "█" * filled + "░" * (10 - filled)
    color = "🟢" if pct < 70 else ("🟡" if pct < 90 else "🔴")
    return f"{color} [{bar}] {pct:.0f}%"


def budget_label(b_full: dict) -> str:
    """Short label like '30€/ημέρα μέχρι 15/6' or '2000€/μήνα'."""
    amount = b_full['amount']
    is_daily = bool(b_full.get('is_daily', 0))
    end_str = b_full.get('end_date')
    if end_str:
        end_fmt = date.fromisoformat(end_str).strftime('%d/%m')
        suffix = f"/ημ μέχρι {end_fmt}" if is_daily else f" μέχρι {end_fmt}"
    else:
        suffix = "/ημέρα" if is_daily else "/μήνα"
    return f"{amount:.0f}€{suffix}"


# ─────────────────────────────────────────────
# /start
# ─────────────────────────────────────────────
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        await update.message.reply_text("⛔ Δεν έχεις πρόσβαση.")
        return

    name = update.effective_user.first_name
    text = (
        f"👋 Γεια σου {name}!\n\n"
        "💰 *Family Expense Tracker*\n\n"
        "📝 *Καταχώρηση εξόδου:*\n"
        "• Γράψε: `45.50 σούπερ μάρκετ`\n"
        "• Ή: `/add 45 φαγητό γεύμα έξω`\n\n"
        "📋 *Εντολές:*\n"
        "/today — Σημερινά έξοδα\n"
        "/week — Εβδομαδιαία ανάλυση\n"
        "/month — Μηνιαία ανάλυση\n"
        "/budget — Budget\n"
        "/edit — Επεξεργασία/διαγραφή εξόδου\n"
        "/undo — Αναίρεση τελευταίου\n"
        "/report — Αναφορά τώρα\n"
        "/help — Βοήθεια"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


# ─────────────────────────────────────────────
# Natural language parsing
# ─────────────────────────────────────────────
def parse_natural_expense(text: str):
    text = text.strip()
    m = re.match(r'^(\d+(?:[.,]\d{1,2})?)\s+(.+)$', text)
    if m:
        amount_str = m.group(1).replace(',', '.')
        description = m.group(2).strip()
        try:
            return float(amount_str), description
        except ValueError:
            pass
    return None


def guess_category(description: str) -> str:
    desc_lower = description.lower()
    keyword_map = {
        "φαγητό":      ["εστιατόριο", "καφέ", "café", "cafe", "ταβέρνα", "γεύμα", "πιτσαρία", "φαγητό", "delivery", "wolt", "efood"],
        "καύσιμα":     ["βενζίνη", "καύσιμα", "πρατήριο", "bp", "shell", "ελίν", "avin"],
        "supermarket": ["σούπερ", "super", "μάρκετ", "market", "αβ", "σκλαβενίτης", "lidl", "aldi", "masoutis", "μασούτης", "παντοπωλείο"],
        "ψώνια":       ["ρούχα", "παπούτσια", "zara", "h&m", "hm", "ψώνια", "αγορά"],
        "υγεία":       ["φαρμακείο", "γιατρός", "κλινική", "φάρμακα", "οδοντίατρος"],
        "ψυχαγωγία":   ["σινεμά", "θέατρο", "netflix", "spotify", "disney", "gaming"],
        "λογαριασμοί": ["δεη", "ευδαπ", "εταιρεία", "τηλέφωνο", "cosmote", "vodafone", "wind", "nova"],
        "παιδιά":      ["σχολείο", "φροντιστήριο", "βιβλία", "παιδιά", "παιδί"],
        "κατοικίδιο":  ["κτηνίατρος", "τροφή γάτας", "τροφή σκύλου", "pet", "ζωοτροφές"],
    }
    for cat, keywords in keyword_map.items():
        if any(kw in desc_lower for kw in keywords):
            return cat
    return "άλλο"


# ─────────────────────────────────────────────
# handle_message — plain text
# ─────────────────────────────────────────────
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return

    # Handle pending edit input
    edit_state = context.user_data.get('edit_state')
    if edit_state:
        await _handle_edit_input(update, context, edit_state)
        return

    text = update.message.text
    result = parse_natural_expense(text)
    if result:
        amount, description = result
        category = guess_category(description)
        context.user_data['pending'] = {
            'amount': amount,
            'description': description,
            'category': category,
        }
        await show_category_selector(update, context, amount, description, category)
    else:
        await update.message.reply_text(
            "❓ Δεν κατάλαβα. Δοκίμασε:\n"
            "• `45.50 σούπερ μάρκετ`\n"
            "• `/add 45 φαγητό γεύμα έξω`",
            parse_mode="Markdown"
        )


async def show_category_selector(update, context, amount, description, suggested_category):
    emoji = CATEGORY_EMOJIS.get(suggested_category, "📌")
    text = (
        f"💶 *{amount:.2f}€* — {description}\n\n"
        f"📂 Προτεινόμενη: {emoji} *{suggested_category}*\n"
        "Επίλεξε κατηγορία:"
    )
    buttons = []
    row = []
    for i, cat in enumerate(CATEGORIES):
        em = CATEGORY_EMOJIS.get(cat, "📌")
        marker = "✅ " if cat == suggested_category else ""
        row.append(InlineKeyboardButton(f"{marker}{em} {cat}", callback_data=f"cat:{cat}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton("❌ Ακύρωση", callback_data="cat:cancel")])
    await update.message.reply_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(buttons))


# ─────────────────────────────────────────────
# Callback: category selection
# ─────────────────────────────────────────────
async def callback_category(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == "cat:cancel":
        await query.edit_message_text("❌ Ακυρώθηκε.")
        context.user_data.pop('pending', None)
        return

    category = query.data.replace("cat:", "")
    pending = context.user_data.get('pending')
    if not pending:
        await query.edit_message_text("⚠️ Κάτι πήγε στραβά. Ξαναπροσπάθησε.")
        return

    user = query.from_user
    db.add_expense(
        user_id=user.id,
        username=user.first_name,
        amount=pending['amount'],
        description=pending['description'],
        category=category,
    )
    context.user_data.pop('pending', None)

    emoji = CATEGORY_EMOJIS.get(category, "📌")
    today_total = db.get_today_total()
    text = (
        f"✅ Καταχωρήθηκε!\n\n"
        f"{emoji} *{pending['description']}* — *{pending['amount']:.2f}€*\n"
        f"Κατηγορία: {category}\n\n"
        f"📅 Σήμερα: *{today_total:.2f}€*\n"
    )

    b_total = db.get_budget_full('total')
    prog = compute_budget_progress('total', b_total)
    if prog:
        bar = budget_bar(prog['pct'])
        text += f"📆 Σύνολο: *{prog['spent']:.2f}€* / {prog['total']:.0f}€\n{bar}\n"
        if prog['remaining'] < 0:
            text += f"🔴 *Υπέρβαση {abs(prog['remaining']):.2f}€!*\n"
        elif prog['pct'] > 80:
            text += f"🟡 Απομένουν *{prog['remaining']:.2f}€* ({prog['daily_remaining']:.2f}€/ημ)\n"

    b_cat = db.get_budget_full(category)
    prog_cat = compute_budget_progress(category, b_cat)
    if prog_cat and prog_cat['pct'] > 80:
        text += f"\n⚠️ {emoji} {category}: {prog_cat['spent']:.2f}€/{prog_cat['total']:.0f}€ ({prog_cat['pct']:.0f}%)"

    await query.edit_message_text(text, parse_mode="Markdown")


# ─────────────────────────────────────────────
# /add
# ─────────────────────────────────────────────
async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return

    args = context.args
    if not args or len(args) < 2:
        await update.message.reply_text(
            "📝 Χρήση: `/add <ποσό> <κατηγορία> [περιγραφή]`\n\n"
            "Παράδειγμα: `/add 45 φαγητό γεύμα έξω`\n\n"
            f"Κατηγορίες: {', '.join(CATEGORIES)}",
            parse_mode="Markdown"
        )
        return

    try:
        amount = float(args[0].replace(',', '.'))
    except ValueError:
        await update.message.reply_text("❌ Μη έγκυρο ποσό.")
        return

    category_input = args[1].lower()
    matched_cat = next((c for c in CATEGORIES if c.startswith(category_input)), None) or "άλλο"
    description = " ".join(args[2:]) if len(args) > 2 else matched_cat
    context.user_data['pending'] = {
        'amount': amount,
        'description': description,
        'category': matched_cat,
    }
    await show_category_selector(update, context, amount, description, matched_cat)


# ─────────────────────────────────────────────
# /today
# ─────────────────────────────────────────────
async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return

    expenses = db.get_today_expenses()
    total = sum(e['amount'] for e in expenses)
    now = datetime.now(ATHENS_TZ)
    text = f"📅 *Σήμερα, {now.strftime('%d/%m/%Y')}*\n\n"

    if not expenses:
        text += "Δεν έχεις καταχωρίσει έξοδα σήμερα 🎉\n"
    else:
        by_cat = {}
        for e in expenses:
            by_cat.setdefault(e['category'], []).append(e)
        for cat, items in by_cat.items():
            em = CATEGORY_EMOJIS.get(cat, "📌")
            cat_total = sum(i['amount'] for i in items)
            text += f"\n{em} *{cat}* — {cat_total:.2f}€\n"
            for item in items:
                text += f"  • {item['description']} ({item['username']}) — {item['amount']:.2f}€\n"
        text += f"\n━━━━━━━━━━━━━━\n💶 *Σύνολο σήμερα: {total:.2f}€*\n"

    b_total = db.get_budget_full('total')
    prog = compute_budget_progress('total', b_total)
    if prog:
        bar = budget_bar(prog['pct'])
        label = budget_label(b_total)
        text += f"\n📆 Budget ({label}): {prog['spent']:.2f}€/{prog['total']:.0f}€\n{bar}"
        if prog['remaining'] < 0:
            text += f"\n🔴 Υπέρβαση *{abs(prog['remaining']):.2f}€*"
        else:
            text += f"\n💡 Απομένουν: *{prog['remaining']:.2f}€* ({prog['daily_remaining']:.2f}€/ημ για {prog['days_remaining']} μέρες)"

    await update.message.reply_text(text, parse_mode="Markdown")


# ─────────────────────────────────────────────
# /week
# ─────────────────────────────────────────────
async def cmd_week(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return

    data = db.get_week_summary()
    total = sum(d['total'] for d in data)
    text = "📊 *Εβδομαδιαία Ανάλυση*\n\n"

    if data:
        max_total = max(d['total'] for d in data)
        for row in data:
            bar_len = int((row['total'] / max_total) * 10) if max_total else 0
            bar = "▓" * bar_len + "░" * (10 - bar_len)
            text += f"`{row['day']}` {bar} *{row['total']:.2f}€*\n"

    text += f"\n💶 *Σύνολο εβδομάδας: {total:.2f}€*"

    cat_data = db.get_week_by_category()
    if cat_data:
        text += "\n\n📂 *Ανά κατηγορία:*\n"
        for row in cat_data:
            em = CATEGORY_EMOJIS.get(row['category'], "📌")
            text += f"{em} {row['category']}: *{row['total']:.2f}€*\n"

    await update.message.reply_text(text, parse_mode="Markdown")


# ─────────────────────────────────────────────
# /month
# ─────────────────────────────────────────────
async def cmd_month(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return

    now = datetime.now(ATHENS_TZ)
    cat_data = db.get_month_by_category()
    monthly_total = db.get_month_total()

    text = f"📆 *{now.strftime('%B %Y')} — Μηνιαία Ανάλυση*\n\n"

    for row in cat_data:
        em = CATEGORY_EMOJIS.get(row['category'], "📌")
        b_full = db.get_budget_full(row['category'])
        prog = compute_budget_progress(row['category'], b_full)
        line = f"{em} *{row['category']}*: {row['total']:.2f}€"
        if prog:
            bar = budget_bar(prog['pct'])
            line += f" / {prog['total']:.0f}€\n   {bar}"
        text += line + "\n"

    text += f"\n━━━━━━━━━━━━━━\n💶 *Σύνολο: {monthly_total:.2f}€*"

    b_total = db.get_budget_full('total')
    prog_total = compute_budget_progress('total', b_total)
    if prog_total:
        bar = budget_bar(prog_total['pct'])
        text += f" / {prog_total['total']:.0f}€\n{bar}"
        if prog_total['remaining'] >= 0:
            text += f"\n💡 Απομένουν: *{prog_total['remaining']:.2f}€* ({prog_total['daily_remaining']:.2f}€/ημ)"
        else:
            text += f"\n🔴 Υπέρβαση: *{abs(prog_total['remaining']):.2f}€*"

    person_data = db.get_month_by_person()
    if person_data:
        text += "\n\n👤 *Ανά άτομο:*\n"
        for row in person_data:
            text += f"• {row['username']}: *{row['total']:.2f}€*\n"

    await update.message.reply_text(text, parse_mode="Markdown")


# ─────────────────────────────────────────────
# /budget
# ─────────────────────────────────────────────

def _parse_date(s: str) -> date | None:
    m = re.match(r'^(\d{1,2})/(\d{1,2})(?:/(\d{4}))?$', s)
    if not m:
        return None
    try:
        day, month = int(m.group(1)), int(m.group(2))
        year = int(m.group(3)) if m.group(3) else datetime.now(ATHENS_TZ).year
        return date(year, month, day)
    except ValueError:
        return None


def _resolve_category(raw: str) -> str | None:
    if raw == 'total':
        return 'total'
    if raw in CATEGORIES:
        return raw
    matched = next((c for c in CATEGORIES if c.startswith(raw)), None)
    return matched


async def cmd_budget(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return

    args = context.args
    if not args:
        await _show_budgets(update)
        return

    if len(args) < 2:
        await update.message.reply_text(
            "📝 *Χρήση budget:*\n\n"
            "*Ορισμός ποσού:*\n"
            "`/budget total 2000` — μηνιαίο\n"
            "`/budget total 500 15/6` — 500€ μέχρι 15/6\n"
            "`/budget total 30/day 15/6` — 30€/ημέρα μέχρι 15/6\n\n"
            "*Πρόσθεση ποσού:*\n"
            "`/budget total +500` — +500€ στο υπάρχον budget\n\n"
            "*Ορισμός ημερομηνίας λήξης:*\n"
            "`/budget total mexri 30/6` — λήξη 30/6\n"
            "`/budget φαγητό mexri 15/7` — κατηγορία",
            parse_mode="Markdown"
        )
        return

    category = _resolve_category(args[0].lower())
    if not category:
        await update.message.reply_text(f"❌ Άγνωστη κατηγορία.\nΕπιλογές: {', '.join(CATEGORIES)}")
        return

    em = "📦" if category == 'total' else CATEGORY_EMOJIS.get(category, "📌")
    keyword = args[1].lower()

    # ── /budget <cat> mexri DD/MM — set end date only ──
    if keyword in ('mexri', 'until', 'μέχρι'):
        if len(args) < 3:
            await update.message.reply_text("Χρήση: `/budget total mexri 30/6`", parse_mode="Markdown")
            return
        end_date = _parse_date(args[2])
        if not end_date:
            await update.message.reply_text("❌ Μη έγκυρη ημερομηνία. Μορφή: ΗΗ/ΜΜ")
            return
        if end_date < datetime.now(ATHENS_TZ).date():
            await update.message.reply_text("❌ Η ημερομηνία είναι στο παρελθόν.")
            return
        b_full = db.get_budget_full(category)
        if not b_full:
            await update.message.reply_text("❌ Δεν υπάρχει budget για αυτή την κατηγορία.\nΌρισε πρώτα ποσό με `/budget`.", parse_mode="Markdown")
            return
        db.set_budget(category, b_full['amount'],
                      start_date=datetime.now(ATHENS_TZ).date().isoformat(),
                      end_date=end_date.isoformat(),
                      is_daily=bool(b_full.get('is_daily', 0)))
        days = (end_date - datetime.now(ATHENS_TZ).date()).days + 1
        await update.message.reply_text(
            f"✅ {em} Budget *{category}*: λήξη {end_date.strftime('%d/%m')} ({days} μέρες)",
            parse_mode="Markdown"
        )
        return

    # ── /budget <cat> +<amount> — add to existing ──
    amount_str = args[1]
    add_mode = amount_str.startswith('+')
    if add_mode:
        amount_str = amount_str[1:]

    # Check for /day suffix
    is_daily = False
    daily_match = re.match(r'^(\d+(?:[.,]\d{1,2})?)(?:/day|/ημ(?:έρα)?)$', amount_str, re.IGNORECASE)
    if daily_match:
        is_daily = True
        amount_str = daily_match.group(1)

    try:
        amount = float(amount_str.replace(',', '.'))
    except ValueError:
        await update.message.reply_text("❌ Μη έγκυρο ποσό.")
        return

    if add_mode:
        b_full = db.get_budget_full(category)
        if not b_full:
            await update.message.reply_text("❌ Δεν υπάρχει budget. Όρισε πρώτα ποσό.")
            return
        new_amount = b_full['amount'] + amount
        db.set_budget(category, new_amount,
                      start_date=b_full.get('start_date'),
                      end_date=b_full.get('end_date'),
                      is_daily=bool(b_full.get('is_daily', 0)))
        await update.message.reply_text(
            f"✅ {em} Budget *{category}*: +{amount:.2f}€ → *{new_amount:.2f}€*",
            parse_mode="Markdown"
        )
        return

    # ── /budget <cat> <amount> [DD/MM] — set budget ──
    end_date = None
    start_date = None
    if len(args) >= 3:
        end_date = _parse_date(args[2])
        if end_date:
            if end_date < datetime.now(ATHENS_TZ).date():
                await update.message.reply_text("❌ Η ημερομηνία λήξης είναι στο παρελθόν.")
                return
            start_date = datetime.now(ATHENS_TZ).date()
        else:
            await update.message.reply_text("❌ Μη έγκυρη ημερομηνία. Μορφή: ΗΗ/ΜΜ")
            return

    db.set_budget(
        category, amount,
        start_date=start_date.isoformat() if start_date else None,
        end_date=end_date.isoformat() if end_date else None,
        is_daily=is_daily,
    )

    if end_date:
        days = (end_date - datetime.now(ATHENS_TZ).date()).days + 1
        if is_daily:
            msg = (f"✅ {em} Budget *{category}*: *{amount:.2f}€/ημέρα* μέχρι "
                   f"{end_date.strftime('%d/%m')} ({days} μέρες = *{amount*days:.2f}€* σύνολο)")
        else:
            msg = (f"✅ {em} Budget *{category}*: *{amount:.2f}€* μέχρι "
                   f"{end_date.strftime('%d/%m')} ({days} μέρες)")
    else:
        suffix = "/ημέρα" if is_daily else "/μήνα"
        msg = f"✅ {em} Budget *{category}*: *{amount:.2f}€{suffix}*"

    await update.message.reply_text(msg, parse_mode="Markdown")


async def _show_budgets(update: Update):
    text = "💼 *Budgets*\n\n"

    b_total = db.get_budget_full('total')
    if b_total:
        prog = compute_budget_progress('total', b_total)
        text += f"📦 Συνολικό: *{budget_label(b_total)}*\n"
        if prog:
            bar = budget_bar(prog['pct'])
            text += f"   {bar} {prog['spent']:.2f}€/{prog['total']:.0f}€\n"
            if prog['remaining'] > 0:
                text += f"   💡 *{prog['daily_remaining']:.2f}€/ημέρα* για {prog['days_remaining']} μέρες\n"
            else:
                text += f"   🔴 Υπέρβαση *{abs(prog['remaining']):.2f}€*\n"
    else:
        text += "📦 Συνολικό: _δεν έχει οριστεί_\n"

    text += "\n📂 Ανά κατηγορία:\n"
    for cat in CATEGORIES:
        b = db.get_budget_full(cat)
        em = CATEGORY_EMOJIS.get(cat, "📌")
        if b:
            prog = compute_budget_progress(cat, b)
            text += f"{em} {cat}: *{budget_label(b)}*"
            if prog:
                text += f" — {prog['spent']:.2f}€/{prog['total']:.0f}€ ({prog['pct']:.0f}%)"
            text += "\n"
        else:
            text += f"{em} {cat}: —\n"

    text += (
        "\n📝 *Αλλαγή:*\n"
        "`/budget total 2000` — μηνιαίο\n"
        "`/budget total 500 15/6` — μέχρι 15/6\n"
        "`/budget total 30/day 15/6` — ανά ημέρα\n"
        "`/budget φαγητό 300` — κατηγορία"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


# ─────────────────────────────────────────────
# /edit — edit or delete today's expenses
# ─────────────────────────────────────────────
async def cmd_edit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return

    expenses = db.get_today_expenses()
    if not expenses:
        await update.message.reply_text("📭 Δεν υπάρχουν έξοδα σήμερα για επεξεργασία.")
        return

    text = "✏️ *Επεξεργασία εξόδων σήμερα*\nΕπίλεξε ποιο να αλλάξεις:\n"
    buttons = []
    for e in expenses:
        em = CATEGORY_EMOJIS.get(e['category'], "📌")
        desc_short = e['description'][:22] + ("…" if len(e['description']) > 22 else "")
        label = f"{em} {desc_short} — {e['amount']:.2f}€"
        buttons.append([InlineKeyboardButton(label, callback_data=f"exp_sel:{e['id']}")])
    buttons.append([InlineKeyboardButton("❌ Κλείσιμο", callback_data="exp_sel:cancel")])

    await update.message.reply_text(
        text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(buttons)
    )


async def callback_expense(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == "exp_sel:cancel":
        await query.edit_message_text("👍 Εντάξει.")
        return

    if data.startswith("exp_sel:"):
        expense_id = int(data.split(":")[1])
        expense = db.get_expense_by_id(expense_id)
        if not expense:
            await query.edit_message_text("❌ Το έξοδο δεν βρέθηκε.")
            return
        em = CATEGORY_EMOJIS.get(expense['category'], "📌")
        text = (
            f"✏️ *Επεξεργασία:*\n\n"
            f"{em} *{expense['description']}*\n"
            f"Ποσό: *{expense['amount']:.2f}€*\n"
            f"Κατηγορία: {expense['category']}\n\n"
            "Τι θέλεις να κάνεις;"
        )
        buttons = [
            [
                InlineKeyboardButton("✏️ Αλλαγή ποσού", callback_data=f"exp_edit_amt:{expense_id}"),
                InlineKeyboardButton("📝 Αλλαγή περιγραφής", callback_data=f"exp_edit_desc:{expense_id}"),
            ],
            [
                InlineKeyboardButton("🗑️ Διαγραφή", callback_data=f"exp_del:{expense_id}"),
                InlineKeyboardButton("❌ Πίσω", callback_data="exp_sel:cancel"),
            ],
        ]
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(buttons))

    elif data.startswith("exp_del:"):
        expense_id = int(data.split(":")[1])
        expense = db.get_expense_by_id(expense_id)
        if not expense:
            await query.edit_message_text("❌ Το έξοδο δεν βρέθηκε.")
            return
        em = CATEGORY_EMOJIS.get(expense['category'], "📌")
        text = (
            f"🗑️ *Διαγραφή:*\n"
            f"{em} *{expense['description']}* — *{expense['amount']:.2f}€*\n\n"
            "Είσαι σίγουρος;"
        )
        buttons = [[
            InlineKeyboardButton("✅ Ναι, διάγραψε", callback_data=f"exp_del_ok:{expense_id}"),
            InlineKeyboardButton("❌ Όχι", callback_data=f"exp_sel:{expense_id}"),
        ]]
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(buttons))

    elif data.startswith("exp_del_ok:"):
        expense_id = int(data.split(":")[1])
        db.delete_expense(expense_id)
        await query.edit_message_text("✅ Διαγράφηκε!")

    elif data.startswith("exp_edit_amt:"):
        expense_id = int(data.split(":")[1])
        context.user_data['edit_state'] = {'expense_id': expense_id, 'field': 'amount'}
        await query.edit_message_text("✏️ Γράψε το νέο ποσό (π.χ. `45.50`):", parse_mode="Markdown")

    elif data.startswith("exp_edit_desc:"):
        expense_id = int(data.split(":")[1])
        context.user_data['edit_state'] = {'expense_id': expense_id, 'field': 'description'}
        await query.edit_message_text("📝 Γράψε τη νέα περιγραφή:", parse_mode="Markdown")


async def _handle_edit_input(update: Update, context: ContextTypes.DEFAULT_TYPE, edit_state: dict):
    expense_id = edit_state['expense_id']
    field = edit_state['field']

    if field == 'amount':
        try:
            new_val = float(update.message.text.strip().replace(',', '.'))
        except ValueError:
            await update.message.reply_text("❌ Μη έγκυρο ποσό. Δοκίμασε πάλι (π.χ. `45.50`):", parse_mode="Markdown")
            return
        db.update_expense(expense_id, amount=new_val)
        context.user_data.pop('edit_state')
        await update.message.reply_text(f"✅ Ποσό ενημερώθηκε σε *{new_val:.2f}€*", parse_mode="Markdown")

    elif field == 'description':
        new_val = update.message.text.strip()
        db.update_expense(expense_id, description=new_val)
        context.user_data.pop('edit_state')
        await update.message.reply_text(f"✅ Περιγραφή ενημερώθηκε: *{new_val}*", parse_mode="Markdown")


# ─────────────────────────────────────────────
# /undo
# ─────────────────────────────────────────────
async def cmd_undo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return

    last = db.get_last_expense(update.effective_user.id)
    if not last:
        await update.message.reply_text("❌ Δεν βρέθηκε τελευταίο έξοδο.")
        return

    em = CATEGORY_EMOJIS.get(last['category'], "📌")
    text = (
        f"🗑️ Θες να διαγράψεις:\n\n"
        f"{em} *{last['description']}* — *{last['amount']:.2f}€*\n"
        f"Κατηγορία: {last['category']}\n"
        f"Ώρα: {last['created_at']}"
    )
    buttons = [[
        InlineKeyboardButton("✅ Ναι, διαγραφή", callback_data=f"undo:{last['id']}"),
        InlineKeyboardButton("❌ Όχι", callback_data="undo:cancel")
    ]]
    await update.message.reply_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(buttons))


async def callback_undo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data == "undo:cancel":
        await query.edit_message_text("👍 Ακυρώθηκε.")
        return
    expense_id = int(query.data.replace("undo:", ""))
    db.delete_expense(expense_id)
    await query.edit_message_text("✅ Διαγράφηκε!")


# ─────────────────────────────────────────────
# /report — ad hoc
# ─────────────────────────────────────────────
async def cmd_report(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    await send_evening_report(context.application)


# ─────────────────────────────────────────────
# Evening report (scheduled + ad hoc)
# ─────────────────────────────────────────────
async def send_evening_report(app):
    now = datetime.now(ATHENS_TZ)
    today_expenses = db.get_today_expenses()
    today_total = sum(e['amount'] for e in today_expenses)
    cat_data = db.get_month_by_category()

    text = f"🌙 *Βραδινή Αναφορά — {now.strftime('%d/%m/%Y')}*\n\n"
    text += f"📅 *Σήμερα:* {today_total:.2f}€\n"

    if today_expenses:
        for e in today_expenses:
            em = CATEGORY_EMOJIS.get(e['category'], "📌")
            text += f"  {em} {e['description']} ({e['username']}): {e['amount']:.2f}€\n"
    else:
        text += "  _Κανένα έξοδο σήμερα_ 🎉\n"

    b_total = db.get_budget_full('total')
    prog = compute_budget_progress('total', b_total)
    if prog:
        bar = budget_bar(prog['pct'])
        label = budget_label(b_total)
        text += f"\n📆 *Budget ({label}):* {prog['spent']:.2f}€/{prog['total']:.0f}€\n{bar}\n"
        if prog['remaining'] > 0:
            text += f"💡 Μπορείς να ξοδεύεις *{prog['daily_remaining']:.2f}€/ημέρα* για τις επόμενες {prog['days_remaining']} μέρες\n"
        elif prog['remaining'] < 0:
            text += f"🔴 *Υπέρβαση budget κατά {abs(prog['remaining']):.2f}€!*\n"
    else:
        monthly_total = db.get_month_total()
        text += f"\n📆 *Μήνας μέχρι τώρα:* {monthly_total:.2f}€\n"

    # Category alerts
    alerts = []
    for row in cat_data:
        b_cat = db.get_budget_full(row['category'])
        prog_cat = compute_budget_progress(row['category'], b_cat)
        if prog_cat:
            em = CATEGORY_EMOJIS.get(row['category'], "📌")
            if prog_cat['pct'] > 90:
                alerts.append(f"🔴 {em} {row['category']}: {prog_cat['spent']:.2f}€/{prog_cat['total']:.0f}€ ({prog_cat['pct']:.0f}%)")
            elif prog_cat['pct'] > 75:
                alerts.append(f"🟡 {em} {row['category']}: {prog_cat['spent']:.2f}€/{prog_cat['total']:.0f}€ ({prog_cat['pct']:.0f}%)")

    if alerts:
        text += "\n⚠️ *Ειδοποιήσεις Budget:*\n" + "\n".join(alerts)

    text += "\n\n_Καληνύχτα! 🌟_"

    for user_id in config.ALLOWED_USER_IDS:
        try:
            await app.bot.send_message(chat_id=user_id, text=text, parse_mode="Markdown")
        except Exception as e:
            logger.error(f"Failed to send report to {user_id}: {e}")


# ─────────────────────────────────────────────
# /help
# ─────────────────────────────────────────────
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return
    text = (
        "📖 *Βοήθεια — Family Expense Bot*\n\n"
        "💬 *Φυσική γλώσσα:*\n"
        "`45 σούπερ μάρκετ`\n"
        "`12.50 καφές`\n"
        "`200 ρεύμα ΔΕΗ`\n\n"
        "🔧 *Εντολές:*\n"
        "`/add <ποσό> <κατηγορία> [περιγραφή]`\n"
        "`/today` — Σημερινά\n"
        "`/week` — Εβδομαδιαία\n"
        "`/month` — Μηνιαία\n"
        "`/report` — Αναφορά τώρα (ad hoc)\n"
        "`/edit` — Επεξεργασία/διαγραφή σημερινού εξόδου\n"
        "`/undo` — Αναίρεση τελευταίου εξόδου σου\n\n"
        "💼 *Budget:*\n"
        "`/budget` — Προβολή\n"
        "`/budget total 2000` — Μηνιαίο\n"
        "`/budget total 500 15/6` — Μέχρι 15/6\n"
        "`/budget total 30/day 15/6` — 30€/ημέρα μέχρι 15/6\n"
        "`/budget total +500` — Πρόσθεση 500€\n"
        "`/budget total mexri 30/6` — Αλλαγή ημ. λήξης\n"
        "`/budget φαγητό 400` — Κατηγορία\n\n"
        "📂 *Κατηγορίες:*\n"
        + "  ".join([f"{v}{k}" for k, v in CATEGORY_EMOJIS.items()])
    )
    await update.message.reply_text(text, parse_mode="Markdown")


# ─────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────
def main():
    token = config.BOT_TOKEN
    if not token:
        raise ValueError("BOT_TOKEN not set in .env")

    app = Application.builder().token(token).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("add", cmd_add))
    app.add_handler(CommandHandler("today", cmd_today))
    app.add_handler(CommandHandler("week", cmd_week))
    app.add_handler(CommandHandler("month", cmd_month))
    app.add_handler(CommandHandler("budget", cmd_budget))
    app.add_handler(CommandHandler("edit", cmd_edit))
    app.add_handler(CommandHandler("undo", cmd_undo))
    app.add_handler(CommandHandler("report", cmd_report))
    app.add_handler(CallbackQueryHandler(callback_category, pattern="^cat:"))
    app.add_handler(CallbackQueryHandler(callback_undo, pattern="^undo:"))
    app.add_handler(CallbackQueryHandler(callback_expense, pattern="^exp_"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    scheduler = AsyncIOScheduler(timezone=ATHENS_TZ)
    scheduler.add_job(
        send_evening_report,
        'cron',
        hour=config.REPORT_HOUR,
        minute=config.REPORT_MINUTE,
        args=[app]
    )
    scheduler.start()

    logger.info("🚀 Bot started!")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
