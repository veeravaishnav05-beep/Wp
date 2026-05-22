import os
import sys
import json
import asyncio
import threading
import time
import subprocess
import shutil
import socket
import random
from pathlib import Path

import requests
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, KeyboardButton, InputFile
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters, ContextTypes

BOT_TOKEN = "8987016929:AAFw4pFSYH8C6Bntak1cBVOe6IyNsxFdukA"
ADMIN_ID = 8769651906

BASE_DIR = Path(__file__).parent
USER_DATA_DIR = BASE_DIR / "user_data"
USER_DATA_DIR.mkdir(exist_ok=True)
PERMITTED_USERS_FILE = BASE_DIR / "permitted_users.json"
BRIDGE_JS = BASE_DIR / "bridge.js"
BRIDGE_BASE_PORT = 8000

user_accounts = {}      
used_ports = {}         
app = None              
loop = None

BRIDGE_JS_CODE = '''// WhatsApp Bridge – QR as Image (Stable)
const { default: makeWASocket, useMultiFileAuthState, DisconnectReason } = require('@whiskeysockets/baileys');
const express = require('express');
const fs = require('fs');
const QRCode = require('qrcode');

const phone = process.argv[2];
const port = parseInt(process.argv[3]);
const sessionDir = process.argv[4];
const qrDir = process.argv[5];

const app = express();
app.use(express.json());

let sock = null;
let isReady = false;
let qrSent = false;

async function startSock() {
    const { state, saveCreds } = await useMultiFileAuthState(sessionDir);
    sock = makeWASocket({
        auth: state,
        printQRInTerminal: false,
        browser: ['Firefox (Linux)', 'Chrome', '120.0.6099.216']
    });

    sock.ev.on('connection.update', async (update) => {
        const { connection, lastDisconnect, qr } = update;
        if (qr && !qrSent) {
            qrSent = true;
            const qrPath = `${qrDir}/${phone}_qr.png`;
            await QRCode.toFile(qrPath, qr);
            console.log(`QR_IMAGE:${qrPath}`);
        }
        if (connection === 'close') {
            qrSent = false;
            const code = lastDisconnect?.error?.output?.statusCode;
            if (code !== DisconnectReason.loggedOut) {
                console.log(`RECONNECT:${phone}`);
                setTimeout(startSock, 5000);
            } else {
                console.log(`LOGOUT:${phone}`);
                isReady = false;
            }
        } else if (connection === 'open') {
            isReady = true;
            console.log(`READY:${phone}`);
        }
    });
    sock.ev.on('creds.update', saveCreds);
}
startSock();

// Helper to send media
async function sendMedia(jid, filePath, caption) {
    const ext = filePath.split('.').pop().toLowerCase();
    const buffer = fs.readFileSync(filePath);
    const imageExts = ['jpg', 'jpeg', 'png', 'gif', 'webp'];
    const videoExts = ['mp4', 'mkv', 'avi', 'mov', '3gp'];
    if (imageExts.includes(ext)) {
        let mime = 'image/jpeg';
        if (ext === 'png') mime = 'image/png';
        if (ext === 'gif') mime = 'image/gif';
        await sock.sendMessage(jid, { image: buffer, mimetype: mime, caption: caption });
    } else if (videoExts.includes(ext)) {
        await sock.sendMessage(jid, { video: buffer, caption: caption });
    } else {
        let mime = 'application/octet-stream';
        if (ext === 'pdf') mime = 'application/pdf';
        if (ext === 'apk') mime = 'application/vnd.android.package-archive';
        await sock.sendMessage(jid, { document: buffer, mimetype: mime, fileName: `file.${ext}`, caption: caption });
    }
}

app.post('/send', async (req, res) => {
    const { to, text, app: appPath, demo: demoPath } = req.body;
    if (!isReady) return res.status(503).json({ error: 'Not ready' });
    try {
        const jid = to.includes('@s.whatsapp.net') ? to : `${to}@s.whatsapp.net`;
        await sock.sendMessage(jid, { text: text });
        if (appPath && fs.existsSync(appPath)) {
            await new Promise(r => setTimeout(r, 1000));
            await sendMedia(jid, appPath, "");
        }
        if (demoPath && fs.existsSync(demoPath)) {
            await new Promise(r => setTimeout(r, 1000));
            await sendMedia(jid, demoPath, "");
        }
        res.json({ success: true });
    } catch (err) {
        console.error(`SEND_ERR:${err.message}`);
        res.status(500).json({ error: err.message });
    }
});

app.listen(port, () => console.log(`BRIDGE_READY:${phone}:${port}`));
'''

def ensure_bridge_js():
    if not BRIDGE_JS.exists():
        BRIDGE_JS.write_text(BRIDGE_JS_CODE)
        print("✅ bridge.js created")

def get_user_folder(user_id):
    folder = USER_DATA_DIR / str(user_id)
    folder.mkdir(exist_ok=True)
    return folder

def load_user_data(user_id):
    folder = get_user_folder(user_id)
    accounts_file = folder / "accounts.json"
    numbers_file = folder / "numbers.txt"
    message_file = folder / "message.json"
    status_file = folder / "status.json"
    group_file = folder / "notification_group.txt"

    if not accounts_file.exists():
        with open(accounts_file, 'w') as f: json.dump([], f)
    with open(accounts_file) as f: accounts = json.load(f)

    numbers = []
    if numbers_file.exists():
        with open(numbers_file) as f: numbers = [line.strip() for line in f if line.strip()]

    message = {}
    if message_file.exists():
        with open(message_file) as f: message = json.load(f)

    if not status_file.exists():
        with open(status_file, 'w') as f: json.dump({"running": False, "time_limit": 20}, f)
    with open(status_file) as f: status = json.load(f)

    group_id = None
    if group_file.exists():
        with open(group_file) as f:
            g = f.read().strip()
            if g and (g.lstrip('-').isdigit()):
                group_id = int(g)

    return {
        "accounts": accounts,
        "numbers": numbers,
        "message": message,
        "status": status,
        "notification_group": group_id,
        "folder": folder
    }

def save_user_accounts(user_id, accounts):
    folder = get_user_folder(user_id)
    with open(folder / "accounts.json", 'w') as f: json.dump(accounts, f, indent=2)

def save_user_numbers(user_id, numbers):
    folder = get_user_folder(user_id)
    with open(folder / "numbers.txt", 'w') as f:
        for num in numbers: f.write(f"{num}\n")

def save_user_message(user_id, msg):
    folder = get_user_folder(user_id)
    with open(folder / "message.json", 'w') as f: json.dump(msg, f, indent=2)

def save_user_status(user_id, status):
    folder = get_user_folder(user_id)
    with open(folder / "status.json", 'w') as f: json.dump(status, f, indent=2)

def save_user_notification_group(user_id, gid):
    folder = get_user_folder(user_id)
    with open(folder / "notification_group.txt", 'w') as f: f.write(str(gid))

def load_target_numbers(user_id):
    return load_user_data(user_id)["numbers"]

def load_user_message(user_id):
    return load_user_data(user_id)["message"]

def load_user_status(user_id):
    return load_user_data(user_id)["status"]

def get_notification_group(user_id):
    return load_user_data(user_id).get("notification_group")

def get_free_port():
    port = BRIDGE_BASE_PORT
    while port in used_ports:
        port += 1
    return port

class WhatsAppAccount:
    def __init__(self, user_id, phone, port, session_dir):
        self.user_id = user_id
        self.phone = phone
        self.port = port
        self.session_dir = session_dir
        self.process = None
        self.ready = False
        self.last_sent = 0

    def start(self):
        if self.process and self.process.poll() is None:
            return self
        qr_dir = get_user_folder(self.user_id) / "qr"
        qr_dir.mkdir(exist_ok=True)
        self.process = subprocess.Popen(
            ["node", str(BRIDGE_JS), self.phone, str(self.port), str(self.session_dir), str(qr_dir)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1
        )
        def reader():
            for line in self.process.stdout:
                line = line.strip()
                if "QR_IMAGE:" in line:
                    img_path = line.split("QR_IMAGE:")[1]
                    asyncio.run_coroutine_threadsafe(send_qr_image(self.user_id, self.phone, img_path), loop)
                elif "𝙍𝙀𝘼𝘿𝙔✅" in line:
                    self.ready = True
                    asyncio.run_coroutine_threadsafe(
                        _notify(self.user_id, f"𝗟𝗢𝗚𝗜𝗡 𝗦𝗨𝗖𝗖𝗘𝗦𝗦𝗙𝗨𝗟𝗟𝗬💕\n𝙰𝚌𝚌𝚘𝚞𝚗𝚝 - {self.phone}"),
                        loop
                    )
                elif "𝙇𝙊𝙂𝙊𝙐𝙏" in line:
                    self.ready = False
                    asyncio.run_coroutine_threadsafe(_notify(self.user_id, f"𝙰𝚌𝚌𝚘𝚞𝚗𝚝 - {self.phone} \n𝐋𝐎𝐆𝐎𝐔𝐓 𝐒𝐔𝐂𝐂𝐄𝐒𝐒𝐅𝐔𝐋𝐋𝐘"), loop)
                elif "RECONNECT:" in line:
                    asyncio.run_coroutine_threadsafe(_notify(self.user_id, f"🔄 Account {self.phone} reconnecting..."), loop)
        threading.Thread(target=reader, daemon=True).start()
        time.sleep(4)
        return self

    def stop(self):
        if self.process:
            self.process.terminate()
            self.process.wait(timeout=5)
            self.process = None
        self.ready = False

    def send_broadcast(self, to, text, app_path, demo_path):
        if not self.ready:
            return False
        url = f"http://localhost:{self.port}/send"
        payload = {"to": to, "text": text, "app": app_path, "demo": demo_path}
        try:
            resp = requests.post(url, json=payload, timeout=60)
            return resp.ok
        except:
            return False

def get_user_accounts(user_id):
    return user_accounts.get(user_id, {})

def load_accounts_from_storage(user_id):
    data = load_user_data(user_id)
    acc_list = data["accounts"]
    instances = {}
    for acc in acc_list:
        phone = acc["phone"]
        port = acc["port"]
        sess_dir = Path(acc["session_dir"])
        if not sess_dir.exists():
            sess_dir.mkdir(parents=True)
        wa = WhatsAppAccount(user_id, phone, port, sess_dir).start()
        instances[phone] = wa
    user_accounts[user_id] = instances

def save_account_to_storage(user_id, phone, port, session_dir):
    data = load_user_data(user_id)
    acc_list = data["accounts"]
    if phone not in [a["phone"] for a in acc_list]:
        acc_list.append({"phone": phone, "port": port, "session_dir": str(session_dir)})
        save_user_accounts(user_id, acc_list)
        wa = WhatsAppAccount(user_id, phone, port, session_dir).start()
        if user_id not in user_accounts:
            user_accounts[user_id] = {}
        user_accounts[user_id][phone] = wa
        return True
    return False

def remove_account(user_id, phone):
    if user_id in user_accounts and phone in user_accounts[user_id]:
        user_accounts[user_id][phone].stop()
        del user_accounts[user_id][phone]
    data = load_user_data(user_id)
    new_list = [a for a in data["accounts"] if a["phone"] != phone]
    save_user_accounts(user_id, new_list)
    sess_dir = get_user_folder(user_id) / f"sessions_{phone}"
    shutil.rmtree(sess_dir, ignore_errors=True)
    
    qr_dir = get_user_folder(user_id) / "qr"
    if qr_dir.exists():
        for f in qr_dir.glob(f"{phone}_qr.png"):
            f.unlink()

def sender_worker(user_id):
    while True:
        status = load_user_status(user_id)
        if not status.get("running", False):
            time.sleep(5)
            continue
        numbers = load_target_numbers(user_id)
        if not numbers:
            status["running"] = False
            save_user_status(user_id, status)
            asyncio.run_coroutine_threadsafe(_notify(user_id, "𝗦𝗣𝗥𝗗𝗡𝗚 𝗦𝗧𝗢𝗣𝗣𝗘𝗗\n\n𝐞𝐫𝐫𝐨𝐫 - 𝐏𝐋𝐄𝐀𝐒𝐄 𝐔𝐩𝐝𝐚𝐭𝐞 𝐍𝐮𝐦𝐛𝐞𝐫 𝐭𝐱𝐭 𝐟𝐢𝐥𝐞\n𝚄𝚙𝚕𝚘𝚊𝚍 𝙽𝚎𝚠 𝚃𝚊𝚛𝚐𝚎𝚝 𝙽𝚞𝚖𝚋𝚎𝚛𝚜\n\n𝙉𝙊 𝙈𝙊𝙍𝙀 𝙇𝙀𝙁𝙏\n𝙉𝙐𝙈𝘽𝙀𝙍𝙎 𝙄𝙉 𝙔𝙊𝙐 𝙁𝙄𝙇𝙀"), loop)
            time.sleep(30)
            continue
        accounts = get_user_accounts(user_id)
        if not accounts:
            time.sleep(30)
            continue
        msg = load_user_message(user_id)
        text = msg.get("text", "")
        app_path = msg.get("app", None)
        demo_path = msg.get("demo", None)
        if not text:
            time.sleep(30)
            continue
        limit = status.get("time_limit", 20)
        for phone, wa in list(accounts.items()):
            if not numbers:
                break
            if not wa.ready:
                continue
            if time.time() - wa.last_sent < limit * 60:
                continue
            idx = random.randint(0, len(numbers)-1)
            target = numbers.pop(idx)
            ok = wa.send_broadcast(target, text, app_path, demo_path)
            if ok:
                wa.last_sent = time.time()
                save_user_numbers(user_id, numbers)
                asyncio.run_coroutine_threadsafe(_notify(user_id, f"💕𝙉𝙚𝙬 𝙈𝙖𝙨𝙨𝙖𝙜𝙚 𝙎𝙚𝙣𝙙\n\n𝐓𝐚𝐫𝐠𝐞𝐭 𝐍𝐨. - {target}\n🅅🄰🄸 - {phone}\n\n𝓒𝓸𝓷𝓰𝓻𝓪𝓽𝓾𝓵𝓪𝓽𝓲𝓸𝓷𝓼 𝓑𝓻𝓸🩵"), loop)
            else:
                asyncio.run_coroutine_threadsafe(_notify(user_id, f"𝐒𝐞𝐧𝐝𝐢𝐧𝐠 𝐞𝐫𝐫𝐨𝐫 \n𝐓𝐚𝐫𝐠𝐞𝐭 𝐍𝐨. - {target}\n🅅🄰🄸 - {phone}"), loop)
            time.sleep(2)
        time.sleep(10)

def load_permitted():
    if not PERMITTED_USERS_FILE.exists():
        with open(PERMITTED_USERS_FILE, 'w') as f: json.dump([], f)
        return []
    with open(PERMITTED_USERS_FILE) as f: return json.load(f)

def save_permitted(users):
    with open(PERMITTED_USERS_FILE, 'w') as f: json.dump(users, f, indent=2)

def is_permitted(uid):
    return uid == ADMIN_ID or uid in load_permitted()

def add_permitted(uid):
    users = load_permitted()
    if uid in users: return False
    users.append(uid)
    save_permitted(users)
    get_user_folder(uid)               
    load_accounts_from_storage(uid)    
    t = threading.Thread(target=sender_worker, args=(uid,), daemon=True)
    t.start()
    return True

def remove_permitted(uid):
    users = load_permitted()
    if uid in users:
        users.remove(uid)
        save_permitted(users)
        if uid in user_accounts:
            for wa in user_accounts[uid].values():
                wa.stop()
            del user_accounts[uid]
        return True
    return False

async def send_qr_image(user_id, phone, path):
    try:
        with open(path, 'rb') as f:
            await app.bot.send_photo(chat_id=user_id, photo=InputFile(f),
                caption=f"𝐐𝐑 𝐢𝐬 𝐑𝐞𝐚𝐝𝐲 \n𝐏𝐥𝐞𝐚𝐬𝐞 𝐒𝐜𝐚𝐧 𝐓𝐡𝐢𝐬 𝐪𝐫 \n𝐢𝐧 𝐘𝐨𝐮𝐫 𝐖𝐡𝐚𝐭𝐬𝐀𝐩𝐩 𝐚𝐩𝐩 \n𝐀𝐧𝐝 𝐖𝐚𝐢𝐭 \n𝐂𝐨𝐧𝐟𝐢𝐫𝐦𝐚𝐭𝐢𝐨𝐧 𝐌𝐞𝐬𝐬𝐚𝐠𝐞")
        os.remove(path)
    except Exception as e:
        print(f"QR error: {e}")

async def _notify(user_id, msg):
    gid = get_notification_group(user_id)
    if gid:
        try:
            await app.bot.send_message(chat_id=gid, text=msg)
        except:
            await app.bot.send_message(chat_id=user_id, text=msg)
    else:
        await app.bot.send_message(chat_id=user_id, text=msg)

def main_kb():
    return ReplyKeyboardMarkup([
        [KeyboardButton("𝗔𝗰𝗰𝗼𝘂𝗻𝘁𝘀"), KeyboardButton("𝗠𝗮𝗻𝗮𝗴𝗲𝗿")],
        [KeyboardButton("𝗕𝗢𝗧 𝗠𝗢𝗗𝗘")]
    ], resize_keyboard=True)

def manager_kb():
    return ReplyKeyboardMarkup([
        [KeyboardButton("𝐀𝐝𝐝 𝐖𝐩 𝐀𝐜"), KeyboardButton("𝐌𝐚𝐬𝐬𝐚𝐠𝐞")],
        [KeyboardButton("𝐀𝐝𝐝 𝐍𝐮𝐦 𝐭𝐱𝐭"), KeyboardButton("𝐑𝐞𝐦 𝐍𝐮𝐦 𝐭𝐱𝐭")],
        [KeyboardButton("𝐓𝐢𝐦𝐞 𝐋𝐢𝐦𝐢𝐭𝐬"), KeyboardButton("𝐌𝐨𝐫𝐞 𝐒𝐭𝐦")],
        [KeyboardButton("𝐂𝐡𝐚𝐧𝐧𝐞𝐥"), KeyboardButton("𝐌𝐚𝐢𝐧 𝐌𝐞𝐧𝐮")]
    ], resize_keyboard=True)

def admin_kb():
    return ReplyKeyboardMarkup([
        [KeyboardButton("👤 𝐀𝐝𝐝 𝐍𝐞𝐰 𝐔𝐬𝐞𝐫"), KeyboardButton("👥 𝐑𝐞𝐦𝐨𝐯𝐞 𝐔𝐬𝐞𝐫")],
        [KeyboardButton("🐼𝐁𝐚𝐜𝐤 𝐭𝐨 𝐁𝐨𝐭🐼")]
    ], resize_keyboard=True)

async def start_cmd(update, context):
    uid = update.effective_user.id
    name = update.effective_user.first_name
    if uid == ADMIN_ID:
        await update.message.reply_text(f"𝗛𝗹𝗼 𝗔𝗱𝗺𝗶𝗻 𝗕𝗮𝗯𝘂", reply_markup=admin_kb())
        return
    if not is_permitted(uid):
        await update.message.reply_text("𝐘𝐨𝐮𝐫 𝐀𝐫𝐞 𝐍𝐨𝐭 𝐀𝐩𝐩𝐫𝐨𝐯𝐞𝐝 𝐅𝐨𝐫 𝐓𝐡𝐢𝐬 𝐁𝐨𝐭 𝐏𝐥𝐞𝐚𝐬𝐞 𝐂𝐨𝐧𝐭𝐚𝐜𝐭 𝐀𝐝𝐦𝐢𝐧 \n𝐀𝐃𝐌𝐈𝐍 𝐔𝐬𝐞𝐫𝐧𝐚𝐦𝐞 𝐈𝐍 𝐁𝐨𝐭 𝐁𝐢𝐨")
        return
    await update.message.reply_text(f"山𝓔ℓＣσⓜε 𝔹𝐮𝕕Ⓓу 💝\n🩵 {name}\n\n𝐇𝐨𝐰 𝐀𝐫𝐞 𝐘𝐨𝐮 𝐓𝐨𝐝𝐚𝐲❣️\n\n𝐓𝐇𝐈𝐒 𝐁𝐎𝐓 𝐅𝐎𝐑 𝐒𝐏𝐑𝐄𝐀𝐃𝐈𝐍𝐆", reply_markup=main_kb())

async def handle_msg(update, context):
    uid = update.effective_user.id
    if uid != ADMIN_ID and not is_permitted(uid):
        await update.message.reply_text("Unauthorized.")
        return
    txt = update.message.text

    if uid == ADMIN_ID:
        if txt == "👤 𝐀𝐝𝐝 𝐍𝐞𝐰 𝐔𝐬𝐞𝐫":
            context.user_data["admin_state"] = "add_user"
            await update.message.reply_text("𝗣𝗟𝗘𝗔𝗦𝗘 𝗦𝗘𝗡𝗗 𝗨𝗦𝗘𝗥 𝗜𝗗")
            return
        elif txt == "👥 𝐑𝐞𝐦𝐨𝐯𝐞 𝐔𝐬𝐞𝐫":
            users = load_permitted()
            if not users:
                await update.message.reply_text("𝐍𝐨 𝐅𝐨𝐮𝐧𝐝 𝐀𝐩𝐩𝐫𝐨𝐯𝐞𝐝 𝐔𝐬𝐞𝐫𝐬")
                return
            kb = [[InlineKeyboardButton(f"❌ {u}", callback_data=f"admin_del_{u}")] for u in users]
            kb.append([InlineKeyboardButton("Ｂａｃｋ", callback_data="admin_back")])
            await update.message.reply_text("𝗦𝗲𝗹𝗲𝗰𝘁 𝘂𝘀𝗲𝗿 𝘁𝗼 𝗿𝗲𝗺𝗼𝘃𝗲", reply_markup=InlineKeyboardMarkup(kb))
            return
        elif txt == "🐼𝐁𝐚𝐜𝐤 𝐭𝐨 𝐁𝐨𝐭🐼":
            await update.message.reply_text("𝗕𝗼𝘁 𝗺𝗼𝗱𝗲 𝗮𝗰𝘁𝗶𝘃𝗲", reply_markup=main_kb())
            return
        if context.user_data.get("admin_state") == "add_user":
            try:
                nuid = int(txt.strip())
                if add_permitted(nuid):
                    await update.message.reply_text(f"💕 NEW USERS PERMITTED 💕\nUser ID: {nuid}")
                else:
                    await update.message.reply_text("Already permitted.")
            except:
                await update.message.reply_text("Invalid ID.")
            context.user_data.pop("admin_state", None)
            return

    main_btns = ["𝗔𝗰𝗰𝗼𝘂𝗻𝘁𝘀","𝗠𝗮𝗻𝗮𝗴𝗲𝗿","𝗕𝗢𝗧 𝗠𝗢𝗗𝗘","𝐀𝐝𝐝 𝐖𝐩 𝐀𝐜","𝐌𝐚𝐬𝐬𝐚𝐠𝐞","𝐀𝐝𝐝 𝐍𝐮𝐦 𝐭𝐱𝐭","𝐑𝐞𝐦 𝐍𝐮𝐦 𝐭𝐱𝐭","𝐓𝐢𝐦𝐞 𝐋𝐢𝐦𝐢𝐭𝐬","𝐌𝐨𝐫𝐞 𝐒𝐭𝐦","𝐂𝐡𝐚𝐧𝐧𝐞𝐥","𝐌𝐚𝐢𝐧 𝐌𝐞𝐧𝐮"]
    if txt in main_btns:
        context.user_data.clear()
        if txt == "𝗔𝗰𝗰𝗼𝘂𝗻𝘁𝘀":
            accs = get_user_accounts(uid)
            if not accs:
                await update.message.reply_text("𝙉𝙤 𝙒𝙝𝙖𝙩𝙨𝘼𝙥𝙥 𝙖𝙘𝙘𝙤𝙪𝙣𝙩𝙨 𝙡𝙤𝙜𝙜𝙚𝙙 𝙞𝙣")
                return
            msg = f"📱 𝙏𝙤𝙩𝙖𝙡 𝙖𝙘𝙘𝙤𝙪𝙣𝙩𝙨 {len(accs)}\n\n" + "\n".join([f"🔹 {p}" for p in accs]) + "\n\n𝐂𝐥𝐢𝐜𝐤 𝐛𝐞𝐥𝐨𝐰 𝐭𝐨 𝐫𝐞𝐦𝐨𝐯𝐞"
            kb = [[InlineKeyboardButton("❌ℝ𝕖𝕞𝕠𝕧𝕖 𝔸𝕔𝕔𝕠𝕦𝕟𝕥❌", callback_data=f"show_remove_{uid}")]]
            await update.message.reply_text(msg, reply_markup=InlineKeyboardMarkup(kb))
            return
        elif txt == "𝗠𝗮𝗻𝗮𝗴𝗲𝗿":
            await update.message.reply_text("🄼🄰🄽🄰🄶🄴🅁 🄼🄴🄽🅄", reply_markup=manager_kb())
            return
        elif txt == "𝗕𝗢𝗧 𝗠𝗢𝗗𝗘":
            st = load_user_status(uid)
            if st.get("running"):
                await update.message.reply_text("🅂🅃🄾🄿 𝗦𝗣𝗥𝗘𝗔𝗗𝗜𝗡𝗚 ?",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Yes 🧡", callback_data=f"stop_{uid}"), InlineKeyboardButton("No 🖤", callback_data=f"cancel_{uid}")]]))
            else:
                await update.message.reply_text("𝗦𝗧𝗔𝗥𝗧 𝗦𝗣𝗥𝗘𝗔𝗗𝗜𝗡𝗚 ?",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Yes 💝", callback_data=f"start_{uid}"), InlineKeyboardButton("No 🙂‍↔️", callback_data=f"cancel_{uid}")]]))
            return
        elif txt == "𝐀𝐝𝐝 𝐖𝐩 𝐀𝐜":
            context.user_data["state"] = "add_wp"
            await update.message.reply_text("𝐏𝐋𝐄𝐀𝐒𝐄 𝐒𝐄𝐍𝐃 𝐍𝐄𝐖 𝐍𝐔𝐌𝐁𝐄𝐑 𝐓𝐎 𝐀𝐃𝐃 (𝐞.𝐠., 𝟗𝟏𝟗𝟖𝟕𝟔𝟓𝟒𝟑𝟐𝟏𝟎)")
            return
        elif txt == "𝐌𝐚𝐬𝐬𝐚𝐠𝐞":
            context.user_data["state"] = "wait_app"
            await update.message.reply_text("𝗣𝗟𝗘𝗔𝗦𝗘 𝗦𝗘𝗡𝗗 𝗔𝗣𝗣 𝗙𝗢𝗥 𝗦𝗣𝗥𝗘𝗔𝗗𝗜𝗡𝗚 ‼️")
            return
        elif txt == "𝐀𝐝𝐝 𝐍𝐮𝐦 𝐭𝐱𝐭":
            context.user_data["state"] = "wait_numbers_file"
            await update.message.reply_text("𝐏𝐋𝐄𝐀𝐒𝐄 𝐒𝐄𝐍𝐃 𝐍𝐔𝐌𝐁𝐄𝐑 𝐓𝐗𝐓 𝐅𝐈𝐋𝐄")
            return
        elif txt == "𝐑𝐞𝐦 𝐍𝐮𝐦 𝐭𝐱𝐭":
            await update.message.reply_text("𝐏𝐋𝐄𝐀𝐒𝐄 𝐂𝐎𝐍𝐅𝐈𝐑𝐌 𝐓𝐎 𝐑𝐄𝐌𝐎𝐕𝐄 𝐍𝐔𝐌𝐁𝐄𝐑 𝐓𝐗𝐓 𝐅𝐈𝐋𝐄 ⁉️",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Yes ✅", callback_data=f"rmnum_{uid}"), InlineKeyboardButton("No ❌", callback_data=f"cancel_{uid}")]]))
            return
        elif txt == "𝐓𝐢𝐦𝐞 𝐋𝐢𝐦𝐢𝐭𝐬":
            st = load_user_status(uid)
            lim = st.get("time_limit",20)
            await update.message.reply_text(f"𝐂𝐮𝐫𝐫𝐞𝐧𝐭 𝐥𝐢𝐦𝐢𝐭 - {lim} \n𝐌𝐢𝐧𝐭 𝐩𝐞𝐫 𝐚𝐜𝐜𝐨𝐮𝐧𝐭\n\n𝐒𝐞𝐥𝐞𝐜𝐭 𝐭𝐨 𝐍𝐞𝐰 𝐋𝐢𝐦𝐢𝐭",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("5𝖒𝖎𝖓𝖙", callback_data=f"setlim_{uid}_5")],
                    [InlineKeyboardButton("10𝖒𝖎𝖓𝖙", callback_data=f"setlim_{uid}_10")],
                    [InlineKeyboardButton("20𝖒𝖎𝖓𝖙", callback_data=f"setlim_{uid}_20")],
                    [InlineKeyboardButton("1 𝖍𝖔𝖚𝖗", callback_data=f"setlim_{uid}_60")],
                    [InlineKeyboardButton("🔙𝕭𝖆𝖈𝖐", callback_data="back_main")]
                ]))
            return
        elif txt == "𝐌𝐨𝐫𝐞 𝐒𝐭𝐦":
            await update.message.reply_text("𝘾𝙊𝙈𝙄𝙉𝙂 𝙎𝙊𝙊𝙉 𝙏𝙃𝙄𝙎 𝙁𝙀𝘼𝙏𝙐𝙍𝙀")
            return
        elif txt == "𝐂𝐡𝐚𝐧𝐧𝐞𝐥":
            context.user_data["state"] = "set_group"
            await update.message.reply_text("𝐏𝐋𝐄𝐀𝐒𝐄 𝐒𝐄𝐍𝐃 𝐂𝐇𝐀𝐍𝐍𝐄𝐋 𝐈𝐃 𝐅𝐎𝐑 𝐍𝐎𝐓𝐈𝐅𝐈𝐂𝐀𝐓𝐈𝐎𝐍")
            return
        elif txt == "𝐌𝐚𝐢𝐧 𝐌𝐞𝐧𝐮":
            await update.message.reply_text("𝖄𝖔𝖚𝖗 𝖒𝖆𝖎𝖓 𝖒𝖊𝖓𝖚", reply_markup=main_kb())
            return

    state = context.user_data.get("state")
    if state == "add_wp":
        phone = txt.strip()
        if phone.isdigit() and len(phone) >= 10:
            if phone in get_user_accounts(uid):
                await update.message.reply_text("𝐓𝐡𝐢𝐬 𝐀𝐜𝐜𝐨𝐮𝐧𝐭 𝐚𝐥𝐫𝐞𝐚𝐝𝐲 𝐚𝐝𝐝𝐞𝐝 𝐓𝐫𝐲 𝐖𝐢𝐭𝐡 𝐍𝐞𝐰 𝐀𝐜𝐜𝐨𝐮𝐧𝐭")
            else:
                sess_dir = get_user_folder(uid) / f"sessions_{phone}"
                sess_dir.mkdir(exist_ok=True)
                port = get_free_port()
                used_ports[port] = uid
                if save_account_to_storage(uid, phone, port, sess_dir):
                    await update.message.reply_text("𝗣𝗟𝗘𝗔𝗦𝗘 𝗪𝗔𝗜𝗧... \n\n𝗚𝗲𝗻𝗲𝗿𝗮𝘁𝗶𝗻𝗴 𝗤𝗥 𝗖𝗼𝗱𝗲 \n\n(𝗺𝗮𝘆 𝘁𝗮𝗸𝗲 𝟱-𝟭𝟬 𝘀𝗲𝗰𝗼𝗻𝗱𝘀)")
                else:
                    await update.message.reply_text("𝙁𝙖𝙞𝙡𝙚𝙙 𝙩𝙤 𝙖𝙙𝙙 𝙖𝙘𝙘𝙤𝙪𝙣𝙩")
        else:
            await update.message.reply_text("𝐈𝐍𝐕𝐀𝐋𝐈𝐃 𝐍𝐔𝐌𝐁𝐄𝐑\n\n𝐏𝐥𝐞𝐚𝐬𝐞 𝐂𝐡𝐚𝐜𝐤𝐞𝐝 𝐁𝐞𝐟𝐨𝐫𝐞 𝐓𝐫𝐲 𝐋𝐢𝐤𝐞 𝐓𝐡𝐚𝐭 \n(e.g., 919876543210)")
        context.user_data.pop("state", None)
        return

    elif state == "wait_numbers_file":
        
        pass

    elif state == "set_group":
        try:
            gid = int(txt.strip())
            save_user_notification_group(uid, gid)
            await update.message.reply_text(f"𝐂𝐇𝐀𝐍𝐍𝐄𝐋 𝐒𝐀𝐕𝐄𝐃 \n\n𝐛𝐨𝐭 𝐬𝐞𝐧𝐝  𝐍𝐨𝐭𝐢𝐟𝐢𝐜𝐚𝐭𝐢𝐨𝐧 𝐢𝐧 𝐲𝐨𝐮𝐫 𝐜𝐡𝐚𝐧𝐧𝐞𝐥 𝐦𝐚𝐤𝐞 𝐬𝐮𝐫𝐞 𝐛𝐨𝐭 𝐢𝐬 𝐀𝐃𝐌𝐈𝐍 𝐢𝐧 𝐂𝐡𝐚𝐧𝐧𝐞𝐥\n {gid}\n\n𝐂𝐡𝐚𝐧𝐧𝐞𝐥 𝐒𝐞𝐭 𝐟𝐨𝐫 𝐍𝐨𝐭𝐢𝐟𝐢𝐜𝐚𝐭𝐢𝐨𝐧𝐬")
        except:
            await update.message.reply_text("𝙸𝚗𝚟𝚊𝚕𝚒𝚍 𝙲𝚑𝚊𝚗𝚗𝚎𝚕 𝙸𝙳 \n𝚙𝚕𝚎𝚊𝚜𝚎 𝚛𝚎 𝚜𝚎𝚗𝚍 𝚊𝚗𝚍 𝚌𝚑𝚊𝚌𝚔 𝚙𝚛𝚘𝚙𝚎𝚛𝚕𝚢 𝚒𝚍\n❌❌❌❌❌")
        context.user_data.pop("state", None)
        return

    else:
        await update.message.reply_text("Use the buttons.", reply_markup=main_kb())

async def handle_doc(update, context):
    uid = update.effective_user.id
    if not is_permitted(uid):
        await update.message.reply_text("Unauthorized.")
        return
    state = context.user_data.get("state")
    if state == "wait_numbers_file":
        doc = update.message.document
        if not doc.file_name.endswith('.txt'):
            await update.message.reply_text("𝐏𝐥𝐞𝐚𝐬𝐞 𝐬𝐞𝐧𝐝 𝐚 .𝐭𝐱𝐭 𝐟𝐢𝐥𝐞")
            return
        file = await doc.get_file()
        tmp = get_user_folder(uid) / f"temp_{doc.file_name}"
        await file.download_to_drive(tmp)
        with open(tmp) as f:
            lines = [l.strip() for l in f if l.strip()]
        clean = []
        for num in lines:
            c = num.replace('+','').replace(' ','').replace('-','')
            if c.isdigit():
                clean.append(c)
        if clean:
            save_user_numbers(uid, clean)
            await update.message.reply_text(f"𝗡𝗨𝗠𝗕𝗘𝗥 𝗖𝗢𝗟𝗟𝗘𝗖𝗧𝗘𝗗\n\n𝗪𝗲 𝗙𝗼𝘂𝗻𝗱 𝗡𝗨𝗠𝗕𝗘𝗥 𝗜𝗡 𝗻𝘂𝗺𝗯𝗲𝗿.𝘁𝘅𝘁 𝗙𝗶𝗹𝗲 \n𝗧𝗼𝘁𝗮𝗹 𝗻𝘂𝗺𝗯𝗲𝗿 {len(clean)} \n𝘀𝗲𝘁 𝗳𝗼𝗿 𝗦𝗽𝗿𝗲𝗮𝗱𝗶𝗻𝗴 \n\n𝗘𝗻𝗷𝗼𝘆 𝗯𝗿𝗼𝘁𝗵𝗲𝗿 🎊", reply_markup=manager_kb())
        else:
            await update.message.reply_text("No valid numbers found.")
        tmp.unlink()
        context.user_data.pop("state", None)
    elif state == "wait_app":
        
        doc = update.message.document
        media_dir = get_user_folder(uid) / "media"
        media_dir.mkdir(exist_ok=True)
        ext = doc.file_name.split('.')[-1]
        path = media_dir / f"app_{int(time.time())}.{ext}"
        file = await doc.get_file()
        await file.download_to_drive(path)
        context.user_data["app_path"] = str(path)
        context.user_data["state"] = "ask_demo"
        await update.message.reply_text("𝐃𝐎 𝐘𝐎𝐔 𝐖𝐀𝐍𝐓 𝐃𝐄𝐌𝐎? \n𝐅𝐨𝐫 𝐒𝐩𝐫𝐞𝐚𝐝𝐢𝐧𝐠 \n𝐂𝐡𝐨𝐬𝐞 𝐎𝐧𝐞 𝐨𝐩𝐭𝐢𝐨𝐧",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Ｙｅｓ 💕", callback_data=f"demo_yes_{uid}"), InlineKeyboardButton("Ｎｏ 🖤", callback_data=f"demo_no_{uid}")]]))
    elif state == "demo_media":
        doc = update.message.document
        media_dir = get_user_folder(uid) / "media"
        media_dir.mkdir(exist_ok=True)
        ext = doc.file_name.split('.')[-1]
        path = media_dir / f"demo_{int(time.time())}.{ext}"
        file = await doc.get_file()
        await file.download_to_drive(path)
        context.user_data["demo_path"] = str(path)
        context.user_data["state"] = "wait_text"
        await update.message.reply_text("𝗣𝗟𝗘𝗔𝗦𝗘 𝗦𝗘𝗡𝗗 𝗠𝗔𝗦𝗦𝗔𝗚𝗘")
    else:
        await update.message.reply_text("Not expecting file now.")

async def handle_photo(update, context):
    uid = update.effective_user.id
    if not is_permitted(uid):
        await update.message.reply_text("Unauthorized.")
        return
    state = context.user_data.get("state")
    if state == "wait_app":
        photo = update.message.photo[-1]
        file = await photo.get_file()
        media_dir = get_user_folder(uid) / "media"
        media_dir.mkdir(exist_ok=True)
        path = media_dir / f"app_{int(time.time())}.jpg"
        await file.download_to_drive(path)
        context.user_data["app_path"] = str(path)
        context.user_data["state"] = "ask_demo"
        await update.message.reply_text("𝐃𝐎 𝐘𝐎𝐔 𝐖𝐀𝐍𝐓 𝐃𝐄𝐌𝐎? \n𝐅𝐨𝐫 𝐒𝐩𝐫𝐞𝐚𝐝𝐢𝐧𝐠 \n𝐂𝐡𝐨𝐬𝐞 𝐎𝐧𝐞 𝐨𝐩𝐭𝐢𝐨𝐧",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Ｙｅｓ 💕", callback_data=f"demo_yes_{uid}"), InlineKeyboardButton("Ｎｏ 🖤", callback_data=f"demo_no_{uid}")]]))
    elif state == "demo_media":
        photo = update.message.photo[-1]
        file = await photo.get_file()
        media_dir = get_user_folder(uid) / "media"
        media_dir.mkdir(exist_ok=True)
        path = media_dir / f"demo_{int(time.time())}.jpg"
        await file.download_to_drive(path)
        context.user_data["demo_path"] = str(path)
        context.user_data["state"] = "wait_text"
        await update.message.reply_text("𝗣𝗟𝗘𝗔𝗦𝗘 𝗦𝗘𝗡𝗗 𝗠𝗔𝗦𝗦𝗔𝗚𝗘")
    else:
        await update.message.reply_text("Not expecting photo now.")

async def handle_video(update, context):
    uid = update.effective_user.id
    if not is_permitted(uid):
        await update.message.reply_text("Unauthorized.")
        return
    state = context.user_data.get("state")
    if state == "wait_app":
        video = update.message.video
        file = await video.get_file()
        media_dir = get_user_folder(uid) / "media"
        media_dir.mkdir(exist_ok=True)
        path = media_dir / f"app_{int(time.time())}.mp4"
        await file.download_to_drive(path)
        context.user_data["app_path"] = str(path)
        context.user_data["state"] = "ask_demo"
        await update.message.reply_text("𝐃𝐎 𝐘𝐎𝐔 𝐖𝐀𝐍𝐓 𝐃𝐄𝐌𝐎? \n𝐅𝐨𝐫 𝐒𝐩𝐫𝐞𝐚𝐝𝐢𝐧𝐠 \n𝐂𝐡𝐨𝐬𝐞 𝐎𝐧𝐞 𝐨𝐩𝐭𝐢𝐨𝐧",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Ｙｅｓ💕", callback_data=f"demo_yes_{uid}"), InlineKeyboardButton("Ｎｏ 🖤", callback_data=f"demo_no_{uid}")]]))
    elif state == "demo_media":
        video = update.message.video
        file = await video.get_file()
        media_dir = get_user_folder(uid) / "media"
        media_dir.mkdir(exist_ok=True)
        path = media_dir / f"demo_{int(time.time())}.mp4"
        await file.download_to_drive(path)
        context.user_data["demo_path"] = str(path)
        context.user_data["state"] = "wait_text"
        await update.message.reply_text("𝗣𝗟𝗘𝗔𝗦𝗘 𝗦𝗘𝗡𝗗 𝗠𝗔𝗦𝗦𝗔𝗚𝗘")
    else:
        await update.message.reply_text("Not expecting video now.")

async def handle_callback(update, context):
    query = update.callback_query
    await query.answer()
    data = query.data
    uid = update.effective_user.id

    
    if data.startswith("admin_del_"):
        target = int(data.split("_")[2])
        if uid == ADMIN_ID:
            remove_permitted(target)
            await query.message.reply_text(f"𝐔𝐒𝐄𝐑 {target}\n𝐀𝐂𝐂𝐄𝐒𝐒 𝐑𝐄𝐌𝐎𝐕𝐄")
            await query.message.delete()
        return
    elif data == "admin_back":
        await query.message.delete()
        await query.message.reply_text("🄰🄳 🄳🄰🅂🄷🄱🄾🅁🄳\n🅆🄴🄻🄲🄾🄼🄴 \n🄱🄰🄲🄺 🄰🄳🄼🄸🄽", reply_markup=admin_kb())
        return

    if not is_permitted(uid):
        await query.message.reply_text("Not permitted.")
        return

    if data.startswith("show_remove_"):
        u = int(data.split("_")[2])
        if u != uid:
            await query.message.reply_text("Unauthorized.")
            return
        accs = get_user_accounts(uid)
        if not accs:
            await query.message.reply_text("𝐀𝐧𝐲 𝐀𝐜𝐨𝐮𝐧𝐭 𝐍𝐨𝐭 𝐚𝐯𝐚𝐢𝐥𝐚𝐛𝐥𝐞🐼")
            return
        kb = [[InlineKeyboardButton(f"𝐓𝐡𝐢𝐬 ? {ph}", callback_data=f"rem_acc_{uid}_{ph}")] for ph in accs]
        kb.append([InlineKeyboardButton("🔙 Back", callback_data="back_main")])
        await query.message.edit_text("𝗦𝗘𝗟𝗘𝗖𝗧 𝗔𝗖𝗖𝗢𝗨𝗡𝗧 \n𝗧𝗢 𝗥𝗘𝗠𝗢𝗩𝗘 𝗟𝗢𝗚𝗜𝗡\n\nʙᴇ ᴄᴀʀᴇꜰᴜʟ ᴀᴄᴄᴏᴜɴᴛ ʟᴏɢɪɴ ʀᴇᴍᴏᴠᴇ ꜰᴏʀ ꜱᴘʀᴇᴀᴅɪɴɢ🩸", reply_markup=InlineKeyboardMarkup(kb))
        return

    if data.startswith("rem_acc_"):
        parts = data.split("_")
        u = int(parts[2])
        ph = parts[3]
        if u != uid:
            await query.message.reply_text("Unauthorized.")
            return
        remove_account(uid, ph)
        await query.message.reply_text(f"𝗟𝗢𝗚𝗢𝗨𝗧 - {ph}\n🖤𝗦𝗨𝗖𝗖𝗘𝗦𝗦𝗙𝗨𝗟𝗟𝗬🖤")
        await query.message.delete()
        return

    if data.startswith("rmnum_"):
        u = int(data.split("_")[1])
        if u != uid:
            await query.message.reply_text("Unauthorized.")
            return
        fnum = get_user_folder(uid) / "numbers.txt"
        if fnum.exists():
            fnum.unlink()
            await query.message.reply_text("🄽🅄🄼🄱🄴🅁 🅃🅇🅃\n\n🫟ＤＥＬＥＴＥＤ🫟\n𝐈 𝐇𝐨𝐩𝐞 𝐲𝐨𝐮 𝐑𝐞-𝐮𝐩𝐥𝐨𝐚𝐝")
        else:
            await query.message.reply_text("ɴᴏᴛ ꜰᴏᴜɴᴅ ɴᴜᴍʙᴇʀ ᴛxᴛ ꜰɪʟᴇ ꜰᴏʀ ʀᴇᴍᴏᴠɪɴɢ")
        await query.message.delete()
        return

    if data.startswith("setlim_"):
        parts = data.split("_")
        u = int(parts[1])
        val = parts[2]
        if u != uid:
            await query.message.reply_text("Unauthorized.")
            return
        new_lim = int(val) if val in ['5','10','20','60'] else 20
        st = load_user_status(uid)
        st["time_limit"] = new_lim
        save_user_status(uid, st)
        await query.message.reply_text(f"🧭 𝗧𝗜𝗠𝗜𝗡𝗚 𝗦𝗔𝗩𝗘𝗗 🧭\n𝐌𝐚𝐬𝐬𝐚𝐠𝐢𝐧𝐠 𝐈𝐧 - {new_lim}м𝐢ᑎⓣร\n\n🄴🄽🄹🄾🅈 🄱🅁🄾🅃🄷🄴🅁")
        await query.message.delete()
        return

    if data.startswith("demo_yes_"):
        u = int(data.split("_")[2])
        if u != uid:
            await query.message.reply_text("Unauthorized.")
            return
        context.user_data["state"] = "demo_media"
        await query.message.reply_text("𝚂𝙴𝙽𝙳 𝙳𝙴𝙼𝙾 𝙵𝙾𝚁 𝚃𝙰𝚁𝙶𝙴𝚃 🎯\n\n🅸🅼🅰🅶🅴 \n🆅🅸🅳🅴🅾 \n🅵🅸🅻🅴🆂\n\n𝙳𝚎𝚖𝚘 𝚂𝚎𝚗𝚍 𝚊𝚞𝚝𝚘𝚖𝚊𝚝𝚒𝚌 𝚠𝚒𝚝𝚑 𝚢𝚘𝚞𝚛 𝚝𝚊𝚛𝚐𝚎𝚝 𝚖𝚊𝚜𝚜𝚊𝚐𝚎 𝚂𝚘 𝚙𝚕𝚎𝚊𝚜𝚎 𝚂𝚎𝚗𝚍 𝙳𝚎𝚖𝚘")
        await query.message.delete()
        return
    if data.startswith("demo_no_"):
        u = int(data.split("_")[2])
        if u != uid:
            await query.message.reply_text("Unauthorized.")
            return
        context.user_data["state"] = "wait_text"
        await query.message.reply_text("𝙿𝙻𝙴𝙰𝚂𝙴 𝚂𝙴𝙽𝙳 𝚈𝙾𝚄𝚁 𝙼𝙰𝚂𝚂𝙰𝙶𝙴 𝙵𝙾𝚁 𝚃𝙰𝚁𝙶𝙴𝚃\n\n𝐈'𝐦 𝐖𝐚𝐢𝐭𝐢𝐧𝐠.......💌")
        await query.message.delete()
        return

    if data.startswith("start_"):
        u = int(data.split("_")[1])
        if u != uid:
            await query.message.reply_text("Unauthorized.")
            return
        if not get_user_accounts(uid):
            await query.message.reply_text("𝙿𝙻𝙴𝙰𝚂𝙴 𝙻𝙾𝙶𝙸𝙽 𝚆𝙷𝙰𝚃𝚂𝙰𝙿𝙿 𝙰𝙲𝙲𝙾𝚄𝙽𝚃 𝙱𝙴𝙵𝙾𝚁𝙴 𝚁𝚄𝙽 𝚂𝙿𝚁𝙴𝙰𝙳𝙸𝙽𝙶")
            await query.message.delete()
            return
        if not load_target_numbers(uid):
            await query.message.reply_text("ᴘʟᴇᴀꜱᴇ ᴜᴘʟᴏᴀᴅ ɴᴜᴍʙᴇʀ.ᴛxᴛ ꜰɪʟᴇ ʙᴇꜰᴏʀᴇ ꜱᴛᴀʀᴛ ʜᴏ ᴛᴏ ᴛʜᴇ ᴍᴀɴᴀɢᴇʀ ʙᴜᴛᴛᴏɴ ᴀɴᴅ \nᴜᴘʟᴏᴀᴅ ʏᴏᴜʀ ɴᴜᴍʙᴇʀ.ᴛxᴛ")
            await query.message.delete()
            return
        msg = load_user_message(uid)
        if not msg.get("text"):
            await query.message.reply_text("𝙿𝙻𝙴𝙰𝚂𝙴 𝚂𝙴𝚃 𝙼𝙰𝚂𝚂𝙰𝙶𝙴 \n𝙱𝙴𝙵𝙾𝚁𝙴 𝚂𝚃𝙰𝚁𝚃𝙸𝙽𝙶 \n𝚂𝙿𝚁𝙴𝙰𝙳𝙸𝙽𝙶 😂")
            await query.message.delete()
            return
        st = load_user_status(uid)
        st["running"] = True
        save_user_status(uid, st)
        await query.message.reply_text("𝐒𝐚𝐩𝐫𝐞𝐝𝐢𝐧𝐠 𝐒𝐭𝐚𝐫𝐭𝐞𝐝 - 𝐁𝐨𝐭 𝐒𝐞𝐧𝐝 𝐌𝐚𝐬𝐬𝐚𝐠𝐞 𝐮𝐬𝐞𝐫𝐬 𝐄𝐧𝐣𝐨𝐲 💕🩵")
        await query.message.delete()
        return
    if data.startswith("stop_"):
        u = int(data.split("_")[1])
        if u != uid:
            await query.message.reply_text("Unauthorized.")
            return
        st = load_user_status(uid)
        st["running"] = False
        save_user_status(uid, st)
        await query.message.reply_text("𝗛𝗲𝘆 𝗕𝗿𝗼𝘁𝗵𝗲𝗿 \n\n𝗜'𝗺 𝘀𝘁𝗼𝗽𝗲𝗱 𝗦𝗮𝗽𝗿𝗲𝗱𝗶𝗻𝗴\n𝗜 𝗵𝗼𝗽𝗲 𝗿𝗲𝘀𝗽𝗼𝗻𝘀𝗲 𝗶𝘀 𝗴𝗼𝗼𝗱 𝗳𝗼𝗿 𝘆𝗼𝘂𝗿 𝗔𝗽𝗽")
        await query.message.delete()
        return

    if data.startswith("cancel_"):
        u = int(data.split("_")[1])
        if u != uid:
            await query.message.reply_text("Unauthorized.")
            return
        await query.message.reply_text("🩸𝗣𝗥𝗢𝗚𝗥𝗘𝗦𝗦 𝗖𝗔𝗡𝗖𝗘𝗟🩸")
        await query.message.delete()
        return

    if data == "back_main":
        await query.message.delete()
        await start_cmd(update, context)
        return

async def handle_text_input(update, context):
    uid = update.effective_user.id
    if not is_permitted(uid):
        await update.message.reply_text("Unauthorized.")
        return
    state = context.user_data.get("state")
    if state == "wait_text":
        text_msg = update.message.text
        app_path = context.user_data.get("app_path")
        demo_path = context.user_data.get("demo_path")
        save_user_message(uid, {"text": text_msg, "app": app_path, "demo": demo_path})
        await update.message.reply_text("𝗦𝗮𝗽𝗿𝗲𝗱𝗶𝗻𝗴 𝗺𝗮𝘀𝘀𝗮𝗴𝗲 \n\n𝘀𝗲𝘁𝘂𝗽 𝗖𝗢𝗠𝗣𝗟𝗘𝗧𝗘\n𝗻𝗼𝘄 𝘀𝗲𝘁𝘂𝗽 𝘂𝗽 \n𝗔𝗻𝗼𝘁𝗵𝗲𝗿 𝗙𝘂𝘁𝘂𝗿𝗲𝘀 𝗔𝗻𝗱 \n\n𝗦𝘁𝗮𝗿𝘁 𝗦𝗽𝗿𝗲𝗱𝗶𝗻𝗴 𝗘𝗻𝗷𝗼𝘆 ☝️", reply_markup=manager_kb())
        context.user_data.clear()
    else:
        
        pass

def main():
    global app, loop
    ensure_bridge_js()
    if not (BASE_DIR / "node_modules").exists():
        print("❌ Node modules missing. Run: npm install @whiskeysockets/baileys qrcode express")
        sys.exit(1)

    
    for uid in load_permitted():
        if uid != ADMIN_ID:
            load_accounts_from_storage(uid)
            t = threading.Thread(target=sender_worker, args=(uid,), daemon=True)
            t.start()
    load_accounts_from_storage(ADMIN_ID)
    threading.Thread(target=sender_worker, args=(ADMIN_ID,), daemon=True).start()

    app = Application.builder().token(BOT_TOKEN).build()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_msg))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_doc))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.VIDEO, handle_video))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_input), group=1)

    print("𝐇𝐄𝐘 𝐒𝟒 𝐘𝐎𝐔𝐑 𝐁𝐎𝐓 𝐒𝐓𝐀𝐑𝐓 𝐂𝐇𝐀𝐂𝐊 𝐁𝐎𝐓 𝐍𝐎𝐖")
    app.run_polling()

if __name__ == "__main__":
    main()