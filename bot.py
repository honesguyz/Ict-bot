import asyncio, os, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import yfinance as yf, pandas as pd
from datetime import datetime
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes
import pytz
TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID", "6212111847")
PAIRS = {"XAUUSD":"GC=F","EURUSD":"EURUSD=X","GBPUSD":"GBPUSD=X","BTCUSD":"BTC-USD","NASDAQ":"NQ=F"}
SMT_MAP = {"EURUSD":"GBPUSD","GBPUSD":"EURUSD","XAUUSD":"DX-Y.NYB","BTCUSD":"NASDAQ","NASDAQ":"BTCUSD"}
sent_today = set()
sent_watchlist = set()
active_trades = {}
def get_data(ticker, tf):
    interval = "60m" if tf=="H4" else "15m"
    df = yf.download(ticker, period="10d", interval=interval, progress=False, auto_adjust=True)
    if df.empty: return None
    if isinstance(df.columns, pd.MultiIndex): df.columns = df.columns.get_level_values(0)
    df = df.reset_index()
    if tf == "H4":
        df = df.set_index('Datetime').resample('4h').agg({'Open':'first','High':'max','Low':'min','Close':'last'}).dropna().reset_index()
    return df
def analyze(pair):
    ticker = PAIRS[pair]
    h4 = get_data(ticker, "H4")
    m15 = get_data(ticker, "M15")
    if h4 is None or m15 is None: return None
    score = 0; reasons = []; direction = None
    fvg_found = False
    for i in range(len(h4)-5, len(h4)-2):
        if h4['Low'].iloc[i+2] > h4['High'].iloc[i] or h4['High'].iloc[i+2] < h4['Low'].iloc[i]:
            fvg_found = True
    if fvg_found:
        score+=1; reasons.append("1. ✅ H4 Key Level: Order Block / FVG Found")
    else:
        reasons.append("1. ❌ No Clear H4 OB/FVG")
    swing_high = h4['High'].iloc[-20:-1].max()
    swing_low = h4['Low'].iloc[-20:-1].min()
    last_h4 = h4.iloc[-1]
    if last_h4['High'] > swing_high and last_h4['Close'] < swing_high:
        direction="BEARISH"; score+=2; reasons.append(f"2. ✅ Bias BEARISH - Swept High {swing_high:.2f} & Closed Inside")
    elif last_h4['Low'] < swing_low and last_h4['Close'] > swing_low:
        direction="BULLISH"; score+=2; reasons.append(f"2. ✅ Bias BULLISH - Swept Low {swing_low:.2f} & Closed Inside")
    else:
        return {"pair":pair,"dir":None,"score":score,"reasons":reasons,"entry":m15['Close'].iloc[-1]}
    ny = datetime.now(pytz.timezone("America/New_York"))
    if 8 <= ny.hour <= 11:
        score+=1; reasons.append(f"3. ✅ 9AM NY Purge - NY: {ny.strftime('%H:%M')}")
    else:
        reasons.append(f"3. ❌ Outside 9AM NY - NY: {ny.strftime('%H:%M')}")
    cisd = False
    if direction=="BULLISH":
        cisd = m15['Close'].iloc[-1] > m15['High'].iloc[-4:-1].max()
    else:
        cisd = m15['Close'].iloc[-1] < m15['Low'].iloc[-4:-1].min()
    if cisd:
        score+=1; reasons.append("4. ✅ M15 CISD Confirmed")
    else:
        reasons.append("4. ❌ No M15 CISD Yet")
    try:
        corr_ticker = PAIRS[SMT_MAP[pair]]
        main = yf.download(ticker, period="2d", interval="15m", progress=False, auto_adjust=True)
        corr = yf.download(corr_ticker, period="2d", interval="15m", progress=False, auto_adjust=True)
        smt=False
        if direction=="BEARISH" and main['High'].iloc[-5:].max() > main['High'].iloc[-20:-5].max() and corr['High'].iloc[-5:].max() < corr['High'].iloc[-20:-5].max(): smt=True
        if direction=="BULLISH" and main['Low'].iloc[-5:].min() < main['Low'].iloc[-20:-5].min() and corr['Low'].iloc[-5:].min() > corr['Low'].iloc[-20:-5].min(): smt=True
        if smt:
            score+=1; reasons.append(f"5. ✅ SMT Divergence vs {SMT_MAP[pair]}")
        else:
            reasons.append(f"5. ❌ No SMT vs {SMT_MAP[pair]}")
    except: reasons.append("5. ❌ SMT Check Failed")
    entry = float(m15['Close'].iloc[-1])
    sl = float(swing_high if direction=="BEARISH" else swing_low)
    tp2 = float(swing_low if direction=="BEARISH" else swing_high)
    risk = abs(entry-sl)
    tp1 = entry - risk if direction=="BEARISH" else entry + risk
    rr = abs(tp2-entry)/risk if risk!=0 else 0
    if rr>=2:
        score+=1; reasons.append(f"6. ✅ DOL Clear - TP2 {tp2:.2f} | RR 1:{rr:.1f}")
    else:
        reasons.append(f"6. ❌ DOL Not Clear - RR 1:{rr:.1f}")
    if score>=6: prob="🔴 HIGH PROBABILITY"
    elif score>=4: prob="🟡 MEDIUM PROBABILITY"
    elif score==3: prob="👀 LOW - WATCHLIST ONLY"
    else: prob="NO TRADE"
    return {"pair":pair,"dir":direction,"prob":prob,"score":score,"entry":entry,"sl":sl,"tp1":tp1,"tp2":tp2,"reasons":reasons,"rr":rr}
def format_msg(res, is_watchlist=False):
    if not res['dir']:
        return f"❌ {res['pair']} - NO SETUP\nNo H4 Sweep yet.\n{chr(10).join(res['reasons'])}"
    emoji = "📉 SELL" if res['dir']=="BEARISH" else "📈 BUY"
    if is_watchlist:
        return f"""👀 WATCHLIST | {res['pair']} {emoji}
Score: {res['score']}/7 - LOW
DO NOT ENTER YET
Price Now: {res['entry']:.2f}
Potential SL: {res['sl']:.2f}
Potential TP1: {res['tp1']:.2f}
Potential TP2 (DOL): {res['tp2']:.2f}
{chr(10).join(res['reasons'])}
"""
    return f"""{res['prob']} | {res['pair']} {emoji}
Model: ICT 9AM NY Reversal
Bias: {res['dir']}
Score: {res['score']}/7
Entry: {res['entry']:.2f}
SL: {res['sl']:.2f}
TP1 (1R - Take 50%): {res['tp1']:.2f}
TP2 (DOL - Take Rest): {res['tp2']:.2f}
RR to TP2: 1:{res['rr']:.1f}
PLAN:
✅ At TP1 -> Close 50% + Move SL to Breakeven (Entry)
✅ Let rest run to TP2 / Opposing Liquidity
WHY THIS TRADE:
{chr(10).join(res['reasons'])}
Risk 1% max.
"""
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global CHAT_ID
    CHAT_ID = str(update.effective_chat.id)
    await update.message.reply_text(f"✅ ICT Bot LIVE on Render\nYour Chat ID is: {CHAT_ID}\nSaved! You will now get auto signals here.\n\n/check XAUUSD\n/check ALL\n/status")
async def check_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global CHAT_ID
    CHAT_ID = str(update.effective_chat.id)
    if not context.args:
        await update.message.reply_text("Use: /check XAUUSD or /check ALL"); return
    arg = context.args[0].upper()
    await update.message.reply_text(f"🔍 Scanning {arg}...")
    if arg=="ALL":
        for pair in PAIRS:
            res=analyze(pair)
            if res: await update.message.reply_text(format_msg(res, is_watchlist=(res['score']==3)))
        return
    if arg not in PAIRS:
        await update.message.reply_text("Pairs: XAUUSD, EURUSD, GBPUSD, BTCUSD, NASDAQ"); return
    res=analyze(arg)
    if res: await update.message.reply_text(format_msg(res, is_watchlist=(res['score']==3)))
async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ny=datetime.now(pytz.timezone("America/New_York"))
    active = "\n".join([f"{k}: {v['dir']} @ {v['entry']:.2f}" for k,v in active_trades.items()]) or "No active trades"
    await update.message.reply_text(f"🟢 Bot Running on Render\nNY Time: {ny.strftime('%H:%M')}\nYour Chat ID: {CHAT_ID}\nActive:\n{active}")
async def check_be_and_tp1(app):
    for pair, trade in list(active_trades.items()):
        try:
            df = yf.download(PAIRS[pair], period="1d", interval="5m", progress=False, auto_adjust=True)
            if df.empty: continue
            price = float(df['Close'].iloc[-1])
            is_buy = trade['dir']=="BULLISH"
            hit_tp1 = (price >= trade['tp1']) if is_buy else (price <= trade['tp1'])
            hit_tp2 = (price >= trade['tp2']) if is_buy else (price <= trade['tp2'])
            hit_sl = (price <= trade['sl']) if is_buy else (price >= trade['sl'])
            if hit_tp2:
                await app.bot.send_message(chat_id=CHAT_ID, text=f"🎯 TP2 HIT | {pair} {trade['dir']}\nPrice {price:.2f} reached DOL Target {trade['tp2']:.2f}\nClose remaining position. ✅")
                del active_trades[pair]
            elif hit_tp1 and not trade.get('tp1_sent'):
                await app.bot.send_message(chat_id=CHAT_ID, text=f"🔒 TP1 HIT + BREAKEVEN ALERT | {pair} {trade['dir']}\nPrice {price:.2f} hit TP1 {trade['tp1']:.2f}\n👉 ACTION NOW:\n1. Close 50% profit\n2. Move SL to Entry ({trade['entry']:.2f}) = BREAKEVEN\n3. Let rest run to TP2 {trade['tp2']:.2f}\nYou are now RISK FREE.")
                trade['tp1_sent']=True
            elif hit_sl:
                await app.bot.send_message(chat_id=CHAT_ID, text=f"❌ SL HIT | {pair} {trade['dir']}\nPrice {price:.2f} hit SL. Trade closed.")
                del active_trades[pair]
        except Exception as e: print(e)
async def auto_scan(app):
    while True:
        await check_be_and_tp1(app)
        today=datetime.now().strftime("%Y-%m-%d")
        for pair in PAIRS:
            try:
                res=analyze(pair)
                if not res or not res['dir']: continue
                if res['score']>=4:
                    key=f"{today}-{pair}-{res['dir']}"
                    if key not in sent_today:
                        try:
                            await app.bot.send_message(chat_id=CHAT_ID, text=format_msg(res))
                        except Exception as e:
                            print(f"Skip auto send to {CHAT_ID}: {e} - waiting for user to send /start first")
                            continue
                        active_trades[pair]={"entry":res['entry'],"sl":res['sl'],"tp1":res['tp1'],"tp2":res['tp2'],"dir":res['dir'],"tp1_sent":False}
                        sent_today.add(key)
                elif res['score']==3:
                    key=f"watch-{today}-{pair}-{res['dir']}"
                    if key not in sent_watchlist:
                        try:
                            await app.bot.send_message(chat_id=CHAT_ID, text=format_msg(res, is_watchlist=True))
                        except Exception as e:
                            print(f"Skip watchlist send: {e}")
                            continue
                        sent_watchlist.add(key)
            except Exception as e: print(f"Error {pair}: {e}")
        await asyncio.sleep(300)
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"Bot is alive")
    def log_message(self, *args): pass
def run_health_server():
    port = int(os.environ.get("PORT", 8000))
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()
async def post_init(app):
    try:
        await app.bot.delete_webhook(drop_pending_updates=True)
        print("Webhook deleted, polling started")
    except Exception as e:
        print(f"Webhook delete: {e}")
    asyncio.create_task(auto_scan(app))
def main():
    threading.Thread(target=run_health_server, daemon=True).start()
    app = ApplicationBuilder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("check", check_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    print("Bot Live on Render...")
    app.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)
if __name__=="__main__":
    main()
