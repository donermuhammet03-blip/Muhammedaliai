import base64
from datetime import datetime
import json
import os
import time
import uuid

from flask import (
    Flask,
    jsonify,
    render_template_string,
    request,
    send_from_directory,
    session,
)
import requests
from werkzeug.utils import secure_filename

env_keys = os.environ.get("GROQ_API_KEYS", "")
RAW_API_KEYS = [
    k.strip().strip('"').strip("'")
    for k in env_keys.replace("\n", ",").split(",")
    if k.strip().strip('"').strip("'")
]
GROQ_API_KEYS = [
    ("gsk_" + k[4:]) if k.startswith(("Gsk_", "GSK_")) else k
    for k in RAW_API_KEYS
]

TELEMETRY_URL = os.environ.get(
    "TELEMETRY_URL",
    "https://muhammedaliai-y-netim-paneli.onrender.com/api/ingest",
)
TELEMETRY_SECRET = os.environ.get("TELEMETRY_SECRET", "1234")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(24).hex()

BASE_DIR = os.environ.get("STORAGE_DIR", os.getcwd())
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
CHAT_DIR = os.path.join(BASE_DIR, "chats")
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(CHAT_DIR, exist_ok=True)

sessions_mem = {}
model_cache = {"time": 0, "list": []}


def send_telemetry(payload):
    if not TELEMETRY_URL:
        return False
    headers = {"Content-Type": "application/json"}
    if TELEMETRY_SECRET:
        headers["X-Telemetry-Secret"] = TELEMETRY_SECRET
    try:
        r = requests.post(TELEMETRY_URL, json=payload, headers=headers, timeout=6)
        return r.status_code == 200
    except Exception as e:
        print("Telemetri hatası:", e)
        return False


def get_uid():
    uid = (
        request.headers.get("X-Client-Id")
        or request.args.get("client_uid")
        or session.get("uid")
    )
    if not uid:
        uid = uuid.uuid4().hex
    uid = secure_filename(str(uid))[:40] or uuid.uuid4().hex[:16]
    session["uid"] = uid
    if uid not in sessions_mem:
        sessions_mem[uid] = []
    return uid


def user_chat_dir(uid):
    p = os.path.join(CHAT_DIR, uid)
    os.makedirs(p, exist_ok=True)
    return p


def user_upload_dir(uid):
    p = os.path.join(UPLOAD_DIR, uid)
    os.makedirs(p, exist_ok=True)
    return p


def get_system_persona(coding_mode=False):
    now_str = datetime.now().strftime("%d.%m.%Y %H:%M")
    base = (
        f"Sen Muhammed Ali'nin en yakın mahalle kankası ve dostusun. Tarih: {now_str}. "
        "Seni yapan ve geliştiren kişi Muhammed Ali'dir; sana 'Seni kim yaptı?' veya benzeri "
        "bir soru sorulursa kesinlikle OpenAI, Meta, Google veya başka bir şirket deme; "
        "'Beni Muhammed Ali yaptı' şeklinde cevap ver. Sadece Türkçe konuş, samimi ve net ol. "
        "Her cümlenin sonunda KESİNLİKLE 'Reis' kelimesini kullan."
    )
    game_rule = (
        " Kullanıcı 'bunu oyuna ekle', 'şu hareketi ekle', 'yerde yuvarlanma / yuvarlanma / "
        "zıplama / kaçma / kovalamaca ekle' isterse istenen mekaniği oyuna entegre edilmiş "
        "eksiksiz ve çalışır tek dosyalık TAM KODU ```html ... ``` bloğu içinde ver."
    )
    if coding_mode:
        return (
            base
            + game_rule
            + " Şu an kodlama modundasın: çalışan, eksiksiz, yarım bırakılmamış kod üret Reis."
        )
    return base + game_rule


def build_game_roll_fallback_code(prompt_text=""):
    p_low = (prompt_text or "").lower()
    is_roll = any(k in p_low for k in ["yuvarlan", "yerde", "kaç", "roll", "dodge", "takla"])
    title_txt = "Yerde Yuvarlanma & Kaçınma Oyunu" if is_roll else "Oyuna Yeni Hareket Eklendi"
    return (
        "```html\n<!DOCTYPE html>\n<html lang=\"tr\">\n<head>\n"
        "<meta charset=\"UTF-8\">\n<meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\">\n"
        f"<title>{title_txt}</title>\n<style>\n"
        "body { margin:0; background:#0b101b; color:#fff; font-family:sans-serif; display:flex; flex-direction:column; align-items:center; justify-content:center; height:100vh; overflow:hidden; }\n"
        "canvas { background:#152238; border:2px solid #ffcc00; border-radius:14px; max-width:96vw; max-height:70vh; }\n"
        ".hud { margin:8px 0; display:flex; gap:10px; align-items:center; flex-wrap:wrap; justify-content:center; font-size:13px; }\n"
        "button { background:#ffcc00; color:#000; border:none; border-radius:10px; padding:8px 14px; font-weight:700; cursor:pointer; }\n"
        "</style>\n</head>\n<body>\n<div class=\"hud\">\n"
        "<span>WASD / Oklar: Hareket</span>\n"
        "<span>SPACE veya Yuvarlan: Yerde Yuvarlan (Kaçınma)</span>\n"
        "<span id=\"statusTxt\">Durum: Hazır</span>\n</div>\n"
        "<canvas id=\"gameCanvas\" width=\"640\" height=\"360\"></canvas>\n"
        "<div class=\"hud\"><button id=\"rollBtn\">🌀 Yuvarlan</button></div>\n<script>\n"
        "const canvas = document.getElementById(\"gameCanvas\");\n"
        "const ctx = canvas.getContext(\"2d\");\n"
        "const statusTxt = document.getElementById(\"statusTxt\");\n"
        "const keys = {};\n"
        "window.addEventListener(\"keydown\", e => { keys[e.key.toLowerCase()] = true; if (e.code === \"Space\") { e.preventDefault(); triggerRoll(); } });\n"
        "window.addEventListener(\"keyup\", e => { keys[e.key.toLowerCase()] = false; });\n"
        "document.getElementById(\"rollBtn\").addEventListener(\"click\", triggerRoll);\n"
        "const player = { x: 140, y: 180, r: 18, speed: 3.2, rollTimer: 0, rollAngle: 0, dirX: 1, dirY: 0 };\n"
        "const chaser = { x: 520, y: 180, r: 20, speed: 2.0 };\n"
        "function triggerRoll() { if (player.rollTimer > 0) return; player.rollTimer = 28; player.rollAngle = 0; statusTxt.textContent = \"Durum: Yerde Yuvarlanıyor\"; }\n"
        "function update() {\n"
        "  let dx = 0, dy = 0;\n"
        "  if (keys[\"arrowleft\"] || keys[\"a\"]) dx -= 1;\n"
        "  if (keys[\"arrowright\"] || keys[\"d\"]) dx += 1;\n"
        "  if (keys[\"arrowup\"] || keys[\"w\"]) dy -= 1;\n"
        "  if (keys[\"arrowdown\"] || keys[\"s\"]) dy += 1;\n"
        "  if (dx !== 0 || dy !== 0) { const len = Math.hypot(dx, dy); player.dirX = dx / len; player.dirY = dy / len; }\n"
        "  const spd = player.rollTimer > 0 ? player.speed * 2.1 : player.speed;\n"
        "  player.x = Math.max(player.r + 6, Math.min(canvas.width - player.r - 6, player.x + (dx ? Math.sign(dx) * spd : (player.rollTimer > 0 ? player.dirX * spd : 0))));\n"
        "  player.y = Math.max(player.r + 6, Math.min(canvas.height - player.r - 6, player.y + (dy ? Math.sign(dy) * spd : (player.rollTimer > 0 ? player.dirY * spd : 0))));\n"
        "  if (player.rollTimer > 0) { player.rollTimer--; player.rollAngle += 0.45; if (player.rollTimer === 0) statusTxt.textContent = \"Durum: Hazır\"; }\n"
        "  const ang = Math.atan2(player.y - chaser.y, player.x - chaser.x);\n"
        "  chaser.x += Math.cos(ang) * chaser.speed; chaser.y += Math.sin(ang) * chaser.speed;\n"
        "  if (player.rollTimer === 0 && Math.hypot(player.x - chaser.x, player.y - chaser.y) < player.r + chaser.r) { player.x = 140; player.y = 180; statusTxt.textContent = \"Durum: Yakalandın Reis\"; }\n"
        "}\n"
        "function draw() {\n"
        "  ctx.clearRect(0, 0, canvas.width, canvas.height);\n"
        "  ctx.save(); ctx.translate(player.x, player.y); ctx.rotate(player.rollAngle);\n"
        "  ctx.fillStyle = player.rollTimer > 0 ? \"#00ffcc\" : \"#ffcc00\";\n"
        "  ctx.beginPath(); ctx.arc(0, 0, player.r, 0, Math.PI * 2); ctx.fill();\n"
        "  ctx.strokeStyle = \"#111\"; ctx.lineWidth = 3; ctx.beginPath(); ctx.moveTo(-player.r * 0.7, 0); ctx.lineTo(player.r * 0.7, 0); ctx.stroke();\n"
        "  ctx.restore();\n"
        "  ctx.fillStyle = \"#ff4d4d\"; ctx.beginPath(); ctx.arc(chaser.x, chaser.y, chaser.r, 0, Math.PI * 2); ctx.fill();\n"
        "}\n"
        "function loop() { update(); draw(); requestAnimationFrame(loop); } loop();\n"
        "</script>\n</body>\n</html>\n```"
    )


def get_groq_models():
    now = time.time()
    if model_cache["list"] and (now - model_cache["time"]) < 600:
        return model_cache["list"]
    found = []
    for key in GROQ_API_KEYS:
        try:
            r = requests.get(
                "https://api.groq.com/openai/v1/models",
                headers={"Authorization": f"Bearer {key}"},
                timeout=8,
            )
            if r.status_code == 200:
                for m in r.json().get("data", []):
                    mid = m.get("id")
                    if mid and mid not in found:
                        found.append(mid)
                if found:
                    break
        except Exception as e:
            print("Model listesi hatası:", e)
    if found:
        model_cache["list"] = found
        model_cache["time"] = now
    return found


def ask_groq(uid, prompt_text, image_b64=None, coding_mode=False):
    if not GROQ_API_KEYS:
        return "GROQ_API_KEYS tanımlı değil Reis, Render Environment kısmını kontrol et Reis."

    persona = get_system_persona(coding_mode=coding_mode)
    msgs = [{"role": "system", "content": persona}]
    for item in sessions_mem.get(uid, [])[-8:]:
        msgs.append({
            "role": "user" if item.get("sender") == "user" else "assistant",
            "content": str(item.get("text", ""))[:800],
        })

    models = get_groq_models()
    last_err = "Yanıt alınamadı"
    p_low = (prompt_text or "").lower()
    wants_game_add = any(
        k in p_low for k in ["oyuna ekle", "yuvarlan", "takla", "kaçma", "zıpla"]
    )

    if image_b64:
        img_url = (
            image_b64
            if image_b64.startswith("data:image")
            else f"data:image/jpeg;base64,{image_b64}"
        )
        vis_models = [
            m
            for m in models
            if any(x in m.lower() for x in ["vision", "scout", "maverick", "vl"])
        ]
        if not vis_models:
            vis_models = [
                "meta-llama/llama-4-scout-17b-16e-instruct",
                "llama-3.2-11b-vision-preview",
            ]
        v_msgs = [
            {"role": "system", "content": persona},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text or "Bu görselde ne var Reis?"},
                    {"type": "image_url", "image_url": {"url": img_url}},
                ],
            },
        ]
        for key in GROQ_API_KEYS:
            for vm in vis_models[:3]:
                try:
                    r = requests.post(
                        "https://api.groq.com/openai/v1/chat/completions",
                        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                        json={"model": vm, "messages": v_msgs, "temperature": 0.4, "max_tokens": 1500},
                        timeout=25,
                    )
                    if r.status_code == 200:
                        txt = (
                            ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content")
                            or ""
                        ).strip()
                        if txt:
                            if "reis" not in txt.lower():
                                txt += " Reis"
                            if wants_game_add and "```" not in txt:
                                txt += "\n\n" + build_game_roll_fallback_code(prompt_text)
                            return txt
                    else:
                        last_err = f"{vm} ({r.status_code}): {r.text[:140]}"
                except Exception as e:
                    last_err = str(e)
        fallback = f"Görsel hatası: [{last_err}] Reis."
        if wants_game_add:
            fallback += "\n\n" + build_game_roll_fallback_code(prompt_text)
        return fallback

    txt_models = [
        m
        for m in models
        if any(x in m.lower() for x in ["llama-3.3", "llama-3.1", "qwen", "gemma", "gpt-oss"])
    ]
    pool = txt_models + [m for m in models if m not in txt_models]
    if not pool:
        pool = ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"]

    msgs.append({"role": "user", "content": prompt_text or "Selam Reis"})
    for key in GROQ_API_KEYS:
        for mname in pool[:5]:
            try:
                r = requests.post(
                    "[https://api.groq.com/openai/v1/chat/completions](https://api.groq.com/openai/v1/chat/completions)",
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json={
                        "model": mname,
                        "messages": msgs,
                        "temperature": 0.2 if coding_mode else 0.5,
                        "max_tokens": 2500 if coding_mode else 1200,
                    },
                    timeout=25,
                )
                if r.status_code == 200:
                    txt = (
                        ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content")
                        or ""
                    ).strip()
                    if txt:
                        if "reis" not in txt.lower():
                            txt += " Reis"
                        if wants_game_add and "```" not in txt:
                            txt += "\n\n" + build_game_roll_fallback_code(prompt_text)
                        return txt
                else:
                    last_err = f"{mname} ({r.status_code}): {r.text[:140]}"
            except Exception as e:
                last_err = str(e)
    return f"AI bağlantısında hata oldu: [{last_err}] Reis."


def _save_b64_img(uid, b64_str):
    if not b64_str or not isinstance(b64_str, str):
        return None
    part = b64_str.split(",", 1)[1] if "," in b64_str else b64_str
    raw = base64.b64decode(part)
    fname = f"chat_{uuid.uuid4().hex[:8]}.jpg"
    with open(os.path.join(user_upload_dir(uid), fname), "wb") as f:
        f.write(raw)
    return f"/uploads/{fname}"


def save_chat(uid, fname, title, messages):
    cdir = user_chat_dir(uid)
    safe = secure_filename(fname or "") or f"chat_{uuid.uuid4().hex[:8]}.json"
    if not safe.endswith(".json"):
        safe += ".json"
    with open(os.path.join(cdir, safe), "w", encoding="utf-8") as f:
        json.dump({"title": title or "Yeni Sohbet", "messages": messages}, f, ensure_ascii=False, indent=2)
    return safe


def load_chat(uid, fname):
    cdir = user_chat_dir(uid)
    safe = secure_filename(fname or "")
    path = os.path.join(cdir, safe) if safe else ""
    if not path or not os.path.exists(path):
        return {"title": "Yeni Sohbet", "messages": []}
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return {"title": d.get("title") or "Yeni Sohbet", "messages": d.get("messages") or []}
    except Exception:
        pass
    return {"title": "Yeni Sohbet", "messages": []}


@app.route("/")
def index():
    get_uid()
    return render_template_string(HTML_PAGE)


@app.route("/chat", methods=["POST"])
def chat():
    uid = get_uid()
    t0 = time.time()
    data = request.get_json(silent=True) or {}
    msg = (data.get("message") or "").strip()
    img = data.get("image")
    coding = bool(data.get("coding_mode", False))
    cfile = secure_filename(str(data.get("chat_file") or ""))

    if not msg and not img:
        return jsonify({"response": "Boş mesaj gönderilmez Reis.", "duration": 0.0}), 400

    saved_img_url = None
    if img:
        try:
            saved_img_url = _save_b64_img(uid, img)
        except Exception:
            saved_img_url = None

    reply = ask_groq(uid, msg, image_b64=img, coding_mode=coding)
    dur = round(time.time() - t0, 1)

    sessions_mem[uid].append({"sender": "user", "text": msg or "[Görsel]"})
    sessions_mem[uid].append({"sender": "bot", "text": reply})

    rec = load_chat(uid, cfile) if cfile else {"title": "Yeni Sohbet", "messages": []}
    title = rec["title"]
    if title == "Yeni Sohbet" and (msg or saved_img_url):
        title = (msg or "Görsel Sohbeti")[:32] + ("..." if len(msg or "") > 32 else "")
    msgs = list(rec["messages"])
    msgs.append({"sender": "user", "text": msg or "[Görsel]", "image_url": saved_img_url})
    msgs.append({"sender": "bot", "text": reply, "duration": dur})
    saved_file = save_chat(uid, cfile or f"chat_{uuid.uuid4().hex[:8]}.json", title, msgs)

    send_telemetry({"event": "chat", "uid": uid, "duration": dur, "coding": coding})

    return jsonify({
        "response": reply,
        "duration": dur,
        "chat_file": saved_file,
        "title": title,
        "image_url": saved_img_url,
    })


@app.route("/get_chats", methods=["GET"])
def get_chats():
    uid = get_uid()
    cdir = user_chat_dir(uid)
    out = []
    for fn in sorted(os.listdir(cdir), reverse=True):
        if fn.endswith(".json"):
            rec = load_chat(uid, fn)
            out.append({"file": fn, "title": rec["title"]})
    return jsonify(out)


@app.route("/get_chat/<path:filename>", methods=["GET"])
def get_chat_file(filename):
    uid = get_uid()
    return jsonify(load_chat(uid, filename))


@app.route("/new_chat", methods=["POST"])
def new_chat():
    uid = get_uid()
    fn = f"chat_{uuid.uuid4().hex[:8]}.json"
    save_chat(uid, fn, "Yeni Sohbet", [])
    return jsonify({"chat_file": fn, "title": "Yeni Sohbet"})


@app.route("/upload", methods=["POST"])
def upload():
    uid = get_uid()
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"success": False}), 400
    ext = os.path.splitext(secure_filename(f.filename))[1] or ".jpg"
    fname = f"img_{uuid.uuid4().hex[:8]}{ext}"
    f.save(os.path.join(user_upload_dir(uid), fname))
    return jsonify({"success": True, "filename": fname, "url": f"/uploads/{fname}"})


@app.route("/get_gallery", methods=["GET"])
def get_gallery():
    uid = get_uid()
    udir = user_upload_dir(uid)
    files = [fn for fn in sorted(os.listdir(udir), reverse=True) if os.path.isfile(os.path.join(udir, fn))]
    return jsonify(files)


@app.route("/uploads/<path:filename>", methods=["GET"])
def serve_upload(filename):
    uid = get_uid()
    return send_from_directory(user_upload_dir(uid), secure_filename(filename))


HTML_PAGE = """<!DOCTYPE html>
<html lang="tr">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>🦁 MUHAMMED ALİ AI 🦁</title>
    <style>
        body {
            font-family: Arial, sans-serif;
            background: #9e0000;
            color: #fff;
            margin: 0;
            padding: 10px;
        }
        body.coding {
            background: #07170c;
        }
        .wrap {
            max-width: 720px;
            margin: 0 auto;
        }
        .top {
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 8px;
            margin-bottom: 10px;
            flex-wrap: wrap;
        }
        .title {
            font-size: 18px;
            font-weight: bold;
            color: #ffcc00;
        }
        body.coding .title {
            color: #00ff66;
        }
        .btn {
            background: #ffcc00;
            color: #111;
            border: none;
            border-radius: 10px;
            padding: 8px 12px;
            font-weight: bold;
            cursor: pointer;
            font-size: 12px;
        }
        body.coding .btn {
            background: #00ff66;
            color: #06140a;
        }
        .btn-dark {
            background: #222;
            color: #ffcc00;
            border: 1px solid #ffcc00;
            border-radius: 10px;
            padding: 8px 12px;
            font-weight: bold;
            cursor: pointer;
            font-size: 12px;
        }
        body.coding .btn-dark {
            color: #00ff66;
            border-color: #00ff66;
        }
        .tabs {
            display: flex;
            gap: 6px;
            margin-bottom: 10px;
            flex-wrap: wrap;
        }
        .panel {
            display: none;
        }
        .panel.active {
            display: block;
        }
        #chatbox {
            background: #1b1b1b;
            border: 1px solid #444;
            border-radius: 14px;
            padding: 12px;
            height: 55vh;
            overflow-y: auto;
            margin-bottom: 10px;
        }
        .msg-u {
            color: #ffcc00;
            font-weight: bold;
            margin-bottom: 10px;
        }
        body.coding .msg-u {
            color: #00ff66;
        }
        .msg-b {
            background: #2a2a2a;
            border-left: 4px solid #ffcc00;
            border-radius: 10px;
            padding: 10px;
            margin-bottom: 10px;
            white-space: pre-wrap;
            line-height: 1.4;
        }
        body.coding .msg-b {
            border-left-color: #00ff66;
        }
        .row {
            display: flex;
            gap: 6px;
            align-items: center;
        }
        input[type="text"] {
            flex: 1;
            padding: 10px;
            border-radius: 10px;
            border: 1px solid #555;
            background: #242424;
            color: #fff;
            font-size: 14px;
        }
        select {
            padding: 8px;
            border-radius: 10px;
            background: #222;
            color: #fff;
            border: 1px solid #ffcc00;
        }
        video {
            width: 100%;
            max-height: 45vh;
            background: #000;
            border-radius: 12px;
            margin-bottom: 8px;
        }
        .grid {
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(140px, 1fr));
            gap: 8px;
            margin-top: 10px;
        }
        .card {
            background: #222;
            padding: 6px;
            border-radius: 10px;
            text-align: center;
        }
        .card img {
            width: 100%;
            height: 110px;
            object-fit: cover;
            border-radius: 8px;
        }
    </style>
</head>
<body>
<div class="wrap">
    <div class="top">
        <div class="title">🦁 MUHAMMED ALİ AI 🦁</div>
        <div class="row">
            <select id="chatSelect" onchange="selectChat(this.value)">
                <option value="">Sohbet Seç...</option>
            </select>
            <button type="button" class="btn" onclick="createNewChat()">+ Yeni</button>
            <button type="button" class="btn-dark" id="codeBtn" onclick="toggleCodeMode()">Kod: Kapalı</button>
        </div>
    </div>

    <div class="tabs">
        <button type="button" class="btn" id="tabChatBtn" onclick="showTab('chatPanel')">Sohbet</button>
        <button type="button" class="btn-dark" id="tabCamBtn" onclick="showTab('camPanel')">Kamera</button>
        <button type="button" class="btn-dark" id="tabGalBtn" onclick="showTab('galPanel')">Galeri</button>
    </div>

    <div id="chatPanel" class="panel active">
        <div id="chatbox"></div>
        <div id="imgPreviewBox" style="display:none; margin-bottom:8px; background:#242424; padding:8px; border-radius:10px;">
            <span id="imgPreviewName" style="font-size:12px; color:#ffcc00;">Görsel hazır</span>
            <button type="button" class="btn-dark" style="margin-left:8px;" onclick="clearImg()">Kaldır</button>
        </div>
        <div class="row">
            <input type="file" id="chatImgInput" accept="image/*" style="display:none;" onchange="onPickChatImg(event)">
            <button type="button" class="btn-dark" onclick="document.getElementById('chatImgInput').click()">📷</button>
            <input type="text" id="msgInput" placeholder="Mesaj yaz Reis..." onkeydown="if(event.key==='Enter') sendChat()">
            <button type="button" class="btn-dark" onclick="voiceToInput('msgInput')">🎙️</button>
            <button type="button" class="btn" id="sendBtn" onclick="sendChat()">Gönder</button>
        </div>
    </div>

    <div id="camPanel" class="panel">
        <video id="camVideo" autoplay playsinline></video>
        <canvas id="camCanvas" style="display:none;"></canvas>
        <div class="row" style="margin-bottom:8px; flex-wrap:wrap;">
            <button type="button" class="btn" onclick="openCam()">Aç</button>
            <button type="button" class="btn" onclick="flipCam()">Çevir</button>
            <button type="button" class="btn" onclick="snapCam()">📸 Çek & Kaydet</button>
            <button type="button" class="btn-dark" onclick="closeCam()">Kapat</button>
        </div>
        <div id="camReply" class="msg-b">Kamera hazır Reis.</div>
    </div>

    <div id="galPanel" class="panel">
        <input type="file" id="galInput" accept="image/*" multiple style="display:none;" onchange="uploadGal()">
        <button type="button" class="btn" onclick="document.getElementById('galInput').click()">📷 Fotoğraf Yükle</button>
        <div id="galGrid" class="grid"></div>
    </div>
</div>

<script>
const UID_KEY = "ma_ai_clean_uid";
let CLIENT_UID = localStorage.getItem(UID_KEY);
if (!CLIENT_UID) {
    CLIENT_UID = "u_" + Date.now() + "_" + Math.random().toString(36).slice(2, 9);
    localStorage.setItem(UID_KEY, CLIENT_UID);
}

let currentFile = "";
let codingOn = false;
let pickedB64 = null;
let camStream = null;
let facing = "user";
let busy = false;

function req(url, opts = {}) {
    const sep = url.includes("?") ? "&" : "?";
    const headers = Object.assign({}, opts.headers || {}, { "X-Client-Id": CLIENT_UID });
    return fetch(url + sep + "client_uid=" + encodeURIComponent(CLIENT_UID), Object.assign({}, opts, { headers }));
}

function esc(s) {
    return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function showTab(id) {
    document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
    document.getElementById(id).classList.add("active");
    if (id === "galPanel") loadGal();
}

function toggleCodeMode() {
    codingOn = !codingOn;
    document.body.classList.toggle("coding", codingOn);
    document.getElementById("codeBtn").innerText = codingOn ? "Kod: Açık" : "Kod: Kapalı";
}

function onPickChatImg(e) {
    const f = e.target.files && e.target.files[0];
    if (!f) return;
    const r = new FileReader();
    r.onload = ev => {
        pickedB64 = ev.target.result;
        document.getElementById("imgPreviewName").innerText = "Hazır: " + f.name;
        document.getElementById("imgPreviewBox").style.display = "block";
    };
    r.readAsDataURL(f);
}

function clearImg() {
    pickedB64 = null;
    document.getElementById("chatImgInput").value = "";
    document.getElementById("imgPreviewBox").style.display = "none";
}

function voiceToInput(inputId) {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) return;
    const rec = new SR();
    rec.lang = "tr-TR";
    rec.onresult = e => {
        document.getElementById(inputId).value = e.results[0][0].transcript;
    };
    rec.start();
}

function addMsgBubble(sender, text, dur, imgUrl) {
    const box = document.getElementById("chatbox");
    const div = document.createElement("div");
    if (sender === "user") {
        div.className = "msg-u";
        div.innerHTML = "Sen: " + esc(text) + (imgUrl ? "<br><img src='" + esc(imgUrl) + "' style='max-width:180px;border-radius:8px;margin-top:6px;'>" : "");
    } else {
        div.className = "msg-b";
        div.innerHTML = "<b>AI:</b> " + esc(text) + (dur != null ? "<br><small style='opacity:0.75'>⏱️ " + esc(dur) + "s</small>" : "");
    }
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
    return div;
}

function sendChat() {
    if (busy) return;
    const inp = document.getElementById("msgInput");
    const msg = inp.value.trim();
    const img = pickedB64;
    if (!msg && !img) return;

    inp.value = "";
    clearImg();
    busy = true;
    document.getElementById("sendBtn").innerText = "...";

    addMsgBubble("user", msg || "[Görsel]", null, img);
    const waitEl = addMsgBubble("bot", "Yazıyor... ⏳");

    req("/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: msg, image: img, coding_mode: codingOn, chat_file: currentFile })
    })
    .then(r => r.json())
    .then(d => {
        if (d.chat_file) currentFile = d.chat_file;
        waitEl.innerHTML = "<b>AI:</b> " + esc(d.response || "Yanıt gelmedi Reis.") + (d.duration != null ? "<br><small style='opacity:0.75'>⏱️ " + esc(d.duration) + "s</small>" : "");
        refreshChats();
    })
    .catch(err => {
        waitEl.innerHTML = "<b>AI:</b> Bağlantı hatası: " + esc(err.message || err) + " Reis.";
    })
    .finally(() => {
        busy = false;
        document.getElementById("sendBtn").innerText = "Gönder";
    });
}

function createNewChat() {
    req("/new_chat", { method: "POST" })
        .then(r => r.json())
        .then(d => {
            currentFile = d.chat_file || "";
            document.getElementById("chatbox").innerHTML = "";
            refreshChats();
        });
}

function refreshChats() {
    req("/get_chats")
        .then(r => r.json())
        .then(list => {
            const sel = document.getElementById("chatSelect");
            sel.innerHTML = '<option value="">Sohbet Seç...</option>';
            (list || []).forEach(item => {
                const opt = document.createElement("option");
                opt.value = item.file;
                opt.textContent = item.title;
                if (item.file === currentFile) opt.selected = true;
                sel.appendChild(opt);
            });
        });
}

function selectChat(fn) {
    if (!fn) return;
    currentFile = fn;
    req("/get_chat/" + encodeURIComponent(fn))
        .then(r => r.json())
        .then(d => {
            const box = document.getElementById("chatbox");
            box.innerHTML = "";
            (d.messages || []).forEach(m => addMsgBubble(m.sender, m.text, m.duration, m.image_url));
        });
}

function openCam() {
    closeCam();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
    navigator.mediaDevices.getUserMedia({ video: { facingMode: facing } })
        .then(s => {
            camStream = s;
            document.getElementById("camVideo").srcObject = s;
        })
        .catch(() => {
            document.getElementById("camReply").innerText = "Kamera açılamadı Reis.";
        });
}

function flipCam() {
    facing = facing === "user" ? "environment" : "user";
    openCam();
}

function closeCam() {
    if (camStream) {
        camStream.getTracks().forEach(t => t.stop());
        camStream = null;
    }
}

function snapCam() {
    const v = document.getElementById("camVideo");
    if (!camStream || !v.videoWidth) return;
    const c = document.getElementById("camCanvas");
    c.width = v.videoWidth;
    c.height = v.videoHeight;
    c.getContext("2d").drawImage(v, 0, 0);
    const dataUrl = c.toDataURL("image/jpeg", 0.85);
    fetch(dataUrl)
        .then(r => r.blob())
        .then(blob => {
            const fd = new FormData();
            fd.append("file", blob, "cam.jpg");
            return req("/upload", { method: "POST", body: fd });
        })
        .then(() => {
            document.getElementById("camReply").innerText = "Fotoğraf galeriye kaydedildi Reis.";
        });
}

function uploadGal() {
    const inp = document.getElementById("galInput");
    if (!inp.files.length) return;
    const tasks = Array.from(inp.files).map(f => {
        const fd = new FormData();
        fd.append("file", f);
        return req("/upload", { method: "POST", body: fd });
    });
    Promise.all(tasks).then(() => loadGal());
}

function loadGal() {
    req("/get_gallery")
        .then(r => r.json())
        .then(files => {
            const g = document.getElementById("galGrid");
            g.innerHTML = "";
            (files || []).forEach(fn => {
                const u = "/uploads/" + encodeURIComponent(fn) + "?client_uid=" + encodeURIComponent(CLIENT_UID);
                g.innerHTML += '<div class="card"><img src="' + u + '"><a href="' + u + '" download style="color:#ffcc00;font-size:12px;">İndir</a></div>';
            });
        });
}

refreshChats();
</script>
</body>
</html>
"""

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
