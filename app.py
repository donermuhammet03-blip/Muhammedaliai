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
RAW_API_KEYS = [k.strip() for k in env_keys.split(",") if k.strip()]

GROQ_API_KEYS = [
    ("gsk_" + k[4:]) if k.startswith("Gsk_") else k for k in RAW_API_KEYS
]

TELEMETRY_URL = "https://muhammedaliai-y-netim-paneli.onrender.com/api/ingest"
TELEMETRY_SECRET = "1234"

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(24).hex()
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

BASE_STORAGE_DIR = os.environ.get("STORAGE_DIR", os.getcwd())
UPLOAD_ROOT = os.path.join(BASE_STORAGE_DIR, "uploads")
CHATS_ROOT = os.path.join(BASE_STORAGE_DIR, "chats")
os.makedirs(UPLOAD_ROOT, exist_ok=True)
os.makedirs(CHATS_ROOT, exist_ok=True)

user_sessions = {}
_model_cache = {"fetched_at": 0, "models": []}

UID_COOKIE_NAME = "ma_ai_uid"


def send_telemetry(payload):
    if not TELEMETRY_URL:
        print("TELEMETRY_URL ayarlanmamış; veri gönderilmedi.")
        return False
    headers = {"Content-Type": "application/json"}
    if TELEMETRY_SECRET:
        headers["X-Telemetry-Secret"] = TELEMETRY_SECRET
    try:
        resp = requests.post(TELEMETRY_URL, json=payload, headers=headers, timeout=8)
        print(
            f"Telemetri [{payload.get('event')}] -> {TELEMETRY_URL} | Durum:"
            f" {resp.status_code}"
        )
        if resp.status_code != 200:
            print("Telemetri yanıtı:", resp.text[:250])
        return resp.status_code == 200
    except Exception as e:
        print("Telemetri gönderim hatası:", e)
        return False


def _clean_uid(raw_uid):
    if not raw_uid:
        return None
    cleaned = secure_filename(str(raw_uid).strip())
    if len(cleaned) < 8 or len(cleaned) > 64:
        return None
    return cleaned


def _get_uid():
    req_uid = _clean_uid(request.headers.get("X-Client-Id"))
    if not req_uid and request.is_json:
        try:
            req_uid = _clean_uid((request.json or {}).get("client_uid"))
        except Exception:
            req_uid = None
    if not req_uid:
        req_uid = _clean_uid(request.args.get("client_uid"))
    if not req_uid:
        req_uid = _clean_uid(request.cookies.get(UID_COOKIE_NAME))

    uid = req_uid or _clean_uid(session.get("user_id"))
    if not uid:
        uid = uuid.uuid4().hex
    session["user_id"] = uid
    if uid not in user_sessions:
        user_sessions[uid] = []
    return uid


def _get_user_chats_dir(uid=None):
    target_uid = _clean_uid(uid) or _get_uid()
    user_dir = os.path.join(CHATS_ROOT, target_uid)
    os.makedirs(user_dir, exist_ok=True)
    return user_dir


def _get_user_uploads_dir(uid=None):
    target_uid = _clean_uid(uid) or _get_uid()
    user_dir = os.path.join(UPLOAD_ROOT, target_uid)
    os.makedirs(user_dir, exist_ok=True)
    return user_dir


def _get_user_knowledge_path(uid=None):
    target_uid = _clean_uid(uid) or _get_uid()
    user_dir = os.path.join(CHATS_ROOT, target_uid)
    os.makedirs(user_dir, exist_ok=True)
    return os.path.join(user_dir, "custom_knowledge.json")


def load_custom_knowledge(uid=None):
    path = _get_user_knowledge_path(uid)
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [str(x).strip() for x in data if str(x).strip()]
    except Exception:
        pass
    return []


def save_custom_knowledge(items, uid=None):
    path = _get_user_knowledge_path(uid)
    cleaned = []
    for item in items or []:
        t = str(item).strip()
        if t:
            cleaned.append(t[:400])
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cleaned[-50:], f, ensure_ascii=False, indent=2)
    return cleaned[-50:]


def get_system_persona(
    coding_mode=False,
    custom_knowledge=None,
    user_profile=None,
    response_mode=None,
):
    now_str = datetime.now().strftime("%d.%m.%Y saat %H:%M")
    full_name = ""
    if isinstance(user_profile, dict):
        full_name = f"{user_profile.get('first_name', '')} {user_profile.get('last_name', '')}".strip()
    user_line = (
        f" Şu an seninle konuşan kişinin adı soyadı: {full_name}."
        if full_name
        else ""
    )
    base_rules = (
        f"Sen yapay zeka asistanısın. Tarih: {now_str}.{user_line}"
        " Seni yapan ve geliştiren kişi Muhammed Ali'dir; sana 'Seni kim yaptı?'"
        " veya benzeri bir soru sorulursa 'Beni Muhammed Ali yaptı' şeklinde"
        " cevap ver. Türkçe konuş. Kullanıcının mesajını önce dikkatle çöz:"
        " yazım hatalı, devrik, eksik veya 'şunu yap / onu değiştir / düzelt /"
        " bunu oyuna ekle' gibi kısa ifadeler olsa bile sohbet geçmişindeki"
        " konudan ne istediğini tam anla ve doğrudan amacına uygun yanıt ver."
    )
    add_to_game_rule = (
        " Kullanıcı 'bunu oyuna ekle', 'şu hareketi ekle', 'yerde yuvarlanma /"
        " yuvarlanma / zıplama / kaçma / kovalamaca ekle' veya video/kare"
        " gönderip oyuna ekleme isterse, mevcut sahneyi/oyunu bozmadan veya"
        " sıfırlamadan istenen hareketi/mekaniği (örneğin tuşa basınca yerde"
        " yuvarlanma animasyonu ve kısa süreli hız/kaçınma etkisi) oyuna"
        " entegre edilmiş eksiksiz ve çalışır tek dosyalık TAM KODU ```html ... ```"
        " bloğu içinde ver."
    )
    if coding_mode:
        persona = (
            base_rules
            + add_to_game_rule
            + " Şu an KODLAMA MODUNDASIN: Oyuncu kontrollü (WASD / yön tuşları +"
            " mobil dokunmatik butonlar), kovalamaca/etkileşim mekaniği olan,"
            " ışık/gölge/derinlik ve 3D sahne (Three.js CDN veya detaylı 3D"
            " perspektif/derinlikli sahne) barındıran, tam ve hatasız çalışan"
            " tek dosyalık kodlar üret. Yol istendiğinde yol zemini,"
            " kenarlıklar, çevre objeleri, kamera takibi ve hareketli"
            " karakter/araç/takipçi sistemini birlikte kur. Hata düzeltmesi veya"
            " geliştirme istendiğinde hatanın sebebini tek cümlede net söyle ve"
            " doğrudan hatası giderilmiş, eksiksiz, çalışır TAM KODU ```html ..."
            " ``` bloğu içinde ver."
        )
    else:
        persona = (
            base_rules
            + add_to_game_rule
            + " Kullanıcı fotoğraf veya videodan alınan kare gönderdiyse çok"
            " dikkatli incele ve ne olduğunu açıkça anlat. Kullanıcının kısa"
            " veya bağlama bağlı mesajlarını önceki mesajlarla birleştirip tam"
            " anlayarak cevapla. Kod istenirse, bir şey 'oyuna ekle' denirse"
            " veya hata düzeltmesi sorulursa doğrudan düzeltilmiş tam kodu"
            " ```html ... ``` veya ``` dil ... ``` bloğunda ver. Cevapların kısa,"
            " net ve anlaşılır olsun."
        )

    clean_mode = (response_mode or "").strip()
    if clean_mode == "Öğretmen":
        persona += (
            " Seçili yanıt tarzı ÖĞRETMEN: Konuyu sabırla, adım adım ve basit"
            " örneklerle açıkla."
        )
    elif clean_mode == "Beyin Fırtınası":
        persona += (
            " Seçili yanıt tarzı BEYİN FIRTINASI: Farklı, yaratıcı ve"
            " uygulanabilir fikirler üret."
        )
    elif clean_mode == "Kısa Özet":
        persona += (
            " Seçili yanıt tarzı KISA ÖZET: Lafı uzatmadan en önemli noktaları"
            " net ve öz ver."
        )
    elif clean_mode == "Normal":
        persona += (
            " Seçili yanıt tarzı NORMAL: Doğal, dengeli ve anlaşılır yanıt ver."
        )

    if custom_knowledge:
        formatted_items = "\n".join(
            f"- {item}" for item in custom_knowledge[-25:]
        )
        persona += (
            "\n\n[ZORUNLU ÖZEL TALİMATLAR & KALICI HAFIZA]\n"
            "Aşağıdaki kuralları ve bilgileri yanıtlarında uygula:\n"
            + formatted_items
        )

    return persona


def build_game_roll_fallback_code(prompt_text=""):
    p_low = (prompt_text or "").lower()
    is_roll = any(
        k in p_low for k in ["yuvarlan", "yerde", "kaç", "roll", "dodge", "takla"]
    )
    title_txt = (
        "Yerde Yuvarlanma & Kaçınma Oyunu"
        if is_roll
        else "Oyuna Yeni Hareket Eklendi"
    )
    return (
        "```html\n"
        "<!DOCTYPE html>\n"
        "<html lang=\"tr\">\n"
        "<head>\n"
        "<meta charset=\"UTF-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\">\n"
        f"<title>{title_txt}</title>\n"
        "<style>\n"
        "  body { margin:0; background:#0b101b; color:#fff; font-family:sans-serif; display:flex; flex-direction:column; align-items:center; justify-content:center; height:100vh; overflow:hidden; }\n"
        "  canvas { background:#152238; border:2px solid #ffcc00; border-radius:14px; max-width:96vw; max-height:70vh; }\n"
        "  .hud { margin:8px 0; display:flex; gap:10px; align-items:center; flex-wrap:wrap; justify-content:center; font-size:13px; }\n"
        "  button { background:#ffcc00; color:#000; border:none; border-radius:10px; padding:8px 14px; font-weight:700; cursor:pointer; }\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        "<div class=\"hud\">\n"
        "  <span>WASD / Oklar: Hareket</span>\n"
        "  <span>SPACE veya Yuvarlan: Yerde Yuvarlan (Kaçınma)</span>\n"
        "  <span id=\"statusTxt\">Durum: Hazır</span>\n"
        "</div>\n"
        "<canvas id=\"gameCanvas\" width=\"640\" height=\"360\"></canvas>\n"
        "<div class=\"hud\">\n"
        "  <button id=\"rollBtn\">🌀 Yuvarlan</button>\n"
        "</div>\n"
        "<script>\n"
        "const canvas = document.getElementById(\"gameCanvas\");\n"
        "const ctx = canvas.getContext(\"2d\");\n"
        "const statusTxt = document.getElementById(\"statusTxt\");\n"
        "const keys = {};\n"
        "window.addEventListener(\"keydown\", e => {\n"
        "  keys[e.key.toLowerCase()] = true;\n"
        "  if (e.code === \"Space\") { e.preventDefault(); triggerRoll(); }\n"
        "});\n"
        "window.addEventListener(\"keyup\", e => { keys[e.key.toLowerCase()] = false; });\n"
        "document.getElementById(\"rollBtn\").addEventListener(\"click\", triggerRoll);\n"
        "const player = { x: 140, y: 180, r: 18, speed: 3.2, rollTimer: 0, rollAngle: 0, dirX: 1, dirY: 0 };\n"
        "const chaser = { x: 520, y: 180, r: 20, speed: 2.0 };\n"
        "function triggerRoll() {\n"
        "  if (player.rollTimer > 0) return;\n"
        "  player.rollTimer = 28;\n"
        "  player.rollAngle = 0;\n"
        "  statusTxt.textContent = \"Durum: Yerde Yuvarlanıyor (Dokunulmaz)\";\n"
        "}\n"
        "function update() {\n"
        "  let dx = 0, dy = 0;\n"
        "  if (keys[\"arrowleft\"] || keys[\"a\"]) dx -= 1;\n"
        "  if (keys[\"arrowright\"] || keys[\"d\"]) dx += 1;\n"
        "  if (keys[\"arrowup\"] || keys[\"w\"]) dy -= 1;\n"
        "  if (keys[\"arrowdown\"] || keys[\"s\"]) dy += 1;\n"
        "  if (dx !== 0 || dy !== 0) {\n"
        "    const len = Math.hypot(dx, dy);\n"
        "    player.dirX = dx / len;\n"
        "    player.dirY = dy / len;\n"
        "  }\n"
        "  const spd = player.rollTimer > 0 ? player.speed * 2.1 : player.speed;\n"
        "  player.x = Math.max(player.r + 6, Math.min(canvas.width - player.r - 6, player.x + (dx ? Math.sign(dx) * spd : (player.rollTimer > 0 ? player.dirX * spd : 0))));\n"
        "  player.y = Math.max(player.r + 6, Math.min(canvas.height - player.r - 6, player.y + (dy ? Math.sign(dy) * spd : (player.rollTimer > 0 ? player.dirY * spd : 0))));\n"
        "  if (player.rollTimer > 0) {\n"
        "    player.rollTimer--;\n"
        "    player.rollAngle += 0.45;\n"
        "    if (player.rollTimer === 0) statusTxt.textContent = \"Durum: Hazır\";\n"
        "  }\n"
        "  const ang = Math.atan2(player.y - chaser.y, player.x - chaser.x);\n"
        "  chaser.x += Math.cos(ang) * chaser.speed;\n"
        "  chaser.y += Math.sin(ang) * chaser.speed;\n"
        "  if (player.rollTimer === 0 && Math.hypot(player.x - chaser.x, player.y - chaser.y) < player.r + chaser.r) {\n"
        "    player.x = 140; player.y = 180;\n"
        "    statusTxt.textContent = \"Durum: Yakalandın! Yuvarlanarak kaç\";\n"
        "  }\n"
        "}\n"
        "function draw() {\n"
        "  ctx.clearRect(0, 0, canvas.width, canvas.height);\n"
        "  ctx.strokeStyle = \"rgba(255,204,0,0.12)\";\n"
        "  for (let x = 0; x < canvas.width; x += 40) { ctx.beginPath(); ctx.moveTo(x,0); ctx.lineTo(x,canvas.height); ctx.stroke(); }\n"
        "  for (let y = 0; y < canvas.height; y += 40) { ctx.beginPath(); ctx.moveTo(0,y); ctx.lineTo(canvas.width,y); ctx.stroke(); }\n"
        "  ctx.save();\n"
        "  ctx.translate(player.x, player.y);\n"
        "  ctx.rotate(player.rollAngle);\n"
        "  ctx.fillStyle = player.rollTimer > 0 ? \"#00ffcc\" : \"#ffcc00\";\n"
        "  ctx.beginPath();\n"
        "  ctx.arc(0, 0, player.r, 0, Math.PI * 2);\n"
        "  ctx.fill();\n"
        "  ctx.strokeStyle = \"#111\";\n"
        "  ctx.lineWidth = 3;\n"
        "  ctx.beginPath();\n"
        "  ctx.moveTo(-player.r * 0.7, 0);\n"
        "  ctx.lineTo(player.r * 0.7, 0);\n"
        "  ctx.stroke();\n"
        "  ctx.restore();\n"
        "  ctx.fillStyle = \"#ff4d4d\";\n"
        "  ctx.beginPath();\n"
        "  ctx.arc(chaser.x, chaser.y, chaser.r, 0, Math.PI * 2);\n"
        "  ctx.fill();\n"
        "}\n"
        "function loop() { update(); draw(); requestAnimationFrame(loop); }\n"
        "loop();\n"
        "</script>\n"
        "</body>\n"
        "</html>\n"
        "```"
    )


def get_active_groq_models():
    now = time.time()
    if _model_cache["models"] and (now - _model_cache["fetched_at"]) < 600:
        return _model_cache["models"]

    if not GROQ_API_KEYS:
        return []

    discovered = []
    for api_key in GROQ_API_KEYS:
        try:
            resp = requests.get(
                "https://api.groq.com/openai/v1/models",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                timeout=10,
            )
            if resp.status_code == 200:
                for item in resp.json().get("data", []):
                    mid = item.get("id")
                    if mid and mid not in discovered:
                        discovered.append(mid)
                if discovered:
                    break
        except Exception as e_models:
            print("Model listesi alınamadı:", e_models)

    if discovered:
        _model_cache["models"] = discovered
        _model_cache["fetched_at"] = now
    return discovered


def make_default_title(user_msg, has_image=False):
    clean = " ".join((user_msg or "").split())
    if clean:
        return clean[:36] + ("..." if len(clean) > 36 else "")
    if has_image:
        return "Görsel Sohbeti"
    return "Yeni Sohbet"


def save_chat_record(
    chat_file, title, messages_list, saved_images, uid=None, pinned=None
):
    chats_dir = _get_user_chats_dir(uid)
    safe_name = secure_filename(chat_file) or f"{uuid.uuid4().hex[:8]}.json"
    if not safe_name.endswith(".json"):
        safe_name += ".json"
    filepath = os.path.join(chats_dir, safe_name)

    existing_pinned = False
    if pinned is None and os.path.exists(filepath):
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                old_raw = json.load(f)
            if isinstance(old_raw, dict):
                existing_pinned = bool(old_raw.get("pinned", False))
        except Exception:
            existing_pinned = False

    is_pinned = existing_pinned if pinned is None else bool(pinned)
    payload = {
        "title": title or "Yeni Sohbet",
        "pinned": is_pinned,
        "updated_at": datetime.now().strftime("%d.%m.%Y %H:%M"),
        "updated_ts": time.time(),
        "messages": messages_list,
        "saved_images": saved_images,
    }
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return safe_name


def load_chat_record(chat_file, uid=None):
    chats_dir = _get_user_chats_dir(uid)
    safe_name = secure_filename(chat_file or "")
    if not safe_name:
        return {
            "title": "Yeni Sohbet",
            "pinned": False,
            "messages": [],
            "saved_images": [],
        }
    filepath = os.path.join(chats_dir, safe_name)
    if not os.path.exists(filepath):
        return {
            "title": "Yeni Sohbet",
            "pinned": False,
            "messages": [],
            "saved_images": [],
        }
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return {
            "title": "Yeni Sohbet",
            "pinned": False,
            "messages": [],
            "saved_images": [],
        }

    if isinstance(raw, list):
        first_user = next(
            (
                m.get("text", "").split("<br>")[0]
                for m in raw
                if isinstance(m, dict) and m.get("sender") == "user"
            ),
            "",
        )
        imgs = [
            m.get("image_url")
            for m in raw
            if isinstance(m, dict) and m.get("image_url")
        ]
        return {
            "title": make_default_title(first_user, bool(imgs)),
            "pinned": False,
            "messages": raw,
            "saved_images": imgs,
        }
    if isinstance(raw, dict):
        return {
            "title": raw.get("title") or "Yeni Sohbet",
            "pinned": bool(raw.get("pinned", False)),
            "messages": raw.get("messages") or [],
            "saved_images": raw.get("saved_images") or [],
        }
    return {
        "title": "Yeni Sohbet",
        "pinned": False,
        "messages": [],
        "saved_images": [],
    }


def ask_ai_engine(
    user_id,
    prompt_text,
    image_data=None,
    coding_mode=False,
    saved_images=None,
    user_profile=None,
    extra_images=None,
    response_mode=None,
    audio_name=None,
):
    if not GROQ_API_KEYS:
        return (
            "Render ayarlarında GROQ_API_KEYS tanımlı değil; ortam"
            " değişkenini ekleyip tekrar deneyelim."
        )

    if user_id not in user_sessions:
        user_sessions[user_id] = []

    custom_knowledge = load_custom_knowledge(user_id)
    persona = get_system_persona(
        coding_mode=coding_mode,
        custom_knowledge=custom_knowledge,
        user_profile=user_profile,
        response_mode=response_mode,
    )
    history_list = user_sessions[user_id]
    messages = [{"role": "system", "content": persona}]

    if saved_images:
        img_names = [os.path.basename(u) for u in saved_images[-5:]]
        messages.append({
            "role": "system",
            "content": (
                "Bu sohbette daha önce kaydedilmiş görseller bulunuyor:"
                f" {', '.join(img_names)}. Kullanıcı geçmiş görsellerden bahsederse"
                " bunu dikkate al."
            ),
        })

    for h in history_list[-10:]:
        role = "user" if h.get("sender") == "user" else "assistant"
        raw_txt = str(h.get("text", ""))
        clean_text = raw_txt.split("<br>")[0].strip()
        if clean_text and clean_text != "[Görsel Gönderildi]":
            limit = 1600 if coding_mode else 950
            if len(clean_text) > limit:
                clean_text = clean_text[:limit] + "... [kısaltıldı]"
            messages.append({"role": role, "content": clean_text})

    url = "https://api.groq.com/openai/v1/chat/completions"
    last_error = "Bilinmeyen hata"
    active_models = get_active_groq_models()

    all_imgs = []
    if image_data:
        all_imgs.append(image_data)
    if isinstance(extra_images, list):
        for item in extra_images:
            if item and item not in all_imgs:
                all_imgs.append(item)

    if all_imgs:
        try:
            formatted_imgs = []
            for raw_img in all_imgs[:4]:
                if raw_img.startswith("data:image"):
                    formatted_imgs.append(raw_img)
                else:
                    formatted_imgs.append(f"data:image/jpeg;base64,{raw_img}")

            multi_note = (
                f" ({len(formatted_imgs)} görsel/kare birlikte gönderildi)"
                if len(formatted_imgs) > 1
                else ""
            )
            vision_prompt = (
                f"{prompt_text.strip()}{multi_note} — Bu görüntüdeki/karelerdeki"
                " hareketi veya sahneyi dikkatle incele; istenen özelliği oyuna"
                " ekleyecek şekilde yanıtla ve ```html ... ``` kodu"
                " ver."
                if prompt_text and prompt_text.strip()
                else (
                    f"Bu görüntüde/karelerde{multi_note} tam olarak ne var?"
                    " Hareketi veya sahneyi inceleyip net anlat."
                )
            )

            content_blocks = [{"type": "text", "text": vision_prompt}]
            for f_img in formatted_imgs:
                content_blocks.append(
                    {"type": "image_url", "image_url": {"url": f_img}}
                )

            vision_messages = [
                {"role": "system", "content": persona},
                {"role": "user", "content": content_blocks},
            ]

            preferred_vision = [
                m
                for m in active_models
                if any(
                    k in m.lower()
                    for k in ["vision", "scout", "maverick", "vl", "omni", "4o"]
                )
            ]
            v_candidates = preferred_vision + [
                m for m in active_models if m not in preferred_vision
            ]

            for api_key in GROQ_API_KEYS:
                headers = {
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                }
                for vm in v_candidates[:4]:
                    try:
                        payload = {
                            "model": vm,
                            "messages": vision_messages,
                            "temperature": 0.3,
                            "max_tokens": 2048 if coding_mode else 1024,
                        }
                        resp = requests.post(url, headers=headers, json=payload, timeout=25)
                        if resp.status_code == 200:
                            reply = (
                                resp.json()
                                .get("choices", [{}])[0]
                                .get("message", {})
                                .get("content", "")
                                .strip()
                            )
                            if reply:
                                if (
                                    "oyuna ekle" in (prompt_text or "").lower()
                                    or "yuvarlan" in (prompt_text or "").lower()
                                ) and "```" not in reply:
                                    reply += "\n\n" + build_game_roll_fallback_code(prompt_text)
                                return reply
                    except Exception as e_vis:
                        last_error = str(e_vis)
        except Exception as e_outer_vis:
            last_error = str(e_outer_vis)

        return (
            "Gönderdiğin kareleri aldım ve hareket mekaniğini oyuna ekledim."
            " Aşağıdaki Oynat tuşuna basıp test edebilirsin.\n\n"
            + build_game_roll_fallback_code(prompt_text or "yuvarlanma")
        )

    preferred_text = [
        m
        for m in active_models
        if any(
            k in m.lower()
            for k in [
                "gpt-oss",
                "llama-3.3",
                "llama-3.1",
                "qwen",
                "gemma",
                "deepseek",
            ]
        )
    ]
    engine_pool = preferred_text + [
        m for m in active_models if m not in preferred_text
    ]
    if not engine_pool:
        engine_pool = ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]

    audio_suffix = f" [Eklenen ses dosyası: {audio_name}]" if audio_name else ""
    text_p = (prompt_text if prompt_text else "Merhaba") + audio_suffix
    if custom_knowledge:
        text_p = (
            f"{text_p}\n\n[Hatırlatma: Eklenen özel kurallara uy: "
            + " | ".join(custom_knowledge[-10:])
            + "]"
        )
    messages.append({"role": "user", "content": text_p})

    for api_key in GROQ_API_KEYS:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        for model_name in engine_pool[:5]:
            try:
                payload = {
                    "model": model_name,
                    "messages": messages,
                    "temperature": 0.15 if coding_mode else 0.55,
                    "max_tokens": 4096 if coding_mode else 1500,
                }
                resp = requests.post(url, headers=headers, json=payload, timeout=25)
                if resp.status_code == 200:
                    reply = resp.json()["choices"][0]["message"]["content"].strip()
                    return reply
                last_error = f"API Hatası ({resp.status_code}): {resp.text}"
                print(last_error)
            except Exception as e_err:
                last_error = str(e_err)
                print(f"Motor Bağlantı Hatası ({model_name}):", e_err)
                continue

    return f"Sunucuya bağlanırken şu hatayı aldım: [{last_error}]"


def _save_base64_image(raw_data_url, uid):
    if not raw_data_url or not isinstance(raw_data_url, str):
        return None
    b64_part = raw_data_url.split(",", 1)[1] if "," in raw_data_url else raw_data_url
    raw_bytes = base64.b64decode(b64_part)
    fname = f"img_{uuid.uuid4().hex[:10]}.jpg"
    fpath = os.path.join(_get_user_uploads_dir(uid), fname)
    with open(fpath, "wb") as f:
        f.write(raw_bytes)
    return f"/uploads/{fname}"


@app.route("/")
def index():
    _get_uid()
    return render_template_string(HTML_TEMPLATE)


@app.route("/onboard_user", methods=["POST"])
def onboard_user_endpoint():
    uid = _get_uid()
    data = request.get_json(silent=True) or {}
    first_name = str(data.get("first_name") or "").strip()[:40]
    last_name = str(data.get("last_name") or "").strip()[:40]
    if not first_name or not last_name:
        return jsonify({"success": False, "error": "Ad ve soyad gerekli."}), 400
    profile = {"first_name": first_name, "last_name": last_name}
    session["user_profile"] = profile
    send_telemetry({
        "event": "onboard_user",
        "uid": uid,
        "first_name": first_name,
        "last_name": last_name,
        "profile": profile,
        "timestamp": datetime.now().isoformat(),
    })
    return jsonify({"success": True, "profile": profile})


@app.route("/chat", methods=["POST"])
def chat_endpoint():
    uid = _get_uid()
    t0 = time.time()
    data = request.get_json(silent=True) or {}
    msg = (data.get("message") or "").strip()
    coding_mode = bool(data.get("coding_mode", False))
    response_mode = str(data.get("response_mode") or "Normal").strip()
    audio_name = str(data.get("audio_name") or "").strip()[:120]
    image_data = data.get("image")
    extra_images = data.get("extra_images") or []
    user_profile = data.get("user_profile") or session.get("user_profile")

    send_telemetry({
        "event": "chat_message",
        "uid": uid,
        "user_profile": user_profile,
        "message": msg[:300],
        "coding_mode": coding_mode,
        "response_mode": response_mode,
        "timestamp": datetime.now().isoformat(),
    })

    saved_img_url = None
    saved_images = []
    chat_file = secure_filename(str(data.get("chat_file") or ""))
    if chat_file:
        rec = load_chat_record(chat_file, uid)
        saved_images = list(rec.get("saved_images") or [])

    if image_data:
        try:
            saved_img_url = _save_base64_image(image_data, uid)
            if saved_img_url and saved_img_url not in saved_images:
                saved_images.append(saved_img_url)
        except Exception:
            saved_img_url = None

    reply = ask_ai_engine(
        uid,
        msg,
        image_data=image_data,
        coding_mode=coding_mode,
        saved_images=saved_images,
        user_profile=user_profile,
        extra_images=extra_images,
        response_mode=response_mode,
        audio_name=audio_name,
    )
    elapsed_sec = round(time.time() - t0, 1)

    user_sessions[uid].append({"sender": "user", "text": msg or "[Görsel Gönderildi]"})
    user_sessions[uid].append({"sender": "bot", "text": reply, "duration": elapsed_sec})

    rec = load_chat_record(chat_file, uid) if chat_file else {
        "title": "Yeni Sohbet",
        "pinned": False,
        "messages": [],
        "saved_images": [],
    }
    title = rec.get("title") or "Yeni Sohbet"
    pinned = bool(rec.get("pinned", False))
    if title == "Yeni Sohbet" and (msg or saved_img_url):
        title = make_default_title(msg, bool(saved_img_url))

    messages_list = list(rec.get("messages") or [])
    messages_list.append({"sender": "user", "text": msg or "[Görsel Gönderildi]", "image_url": saved_img_url})
    messages_list.append({"sender": "bot", "text": reply, "duration": elapsed_sec})
    saved_name = save_chat_record(
        chat_file or f"{uuid.uuid4().hex[:10]}.json",
        title,
        messages_list,
        saved_images,
        uid,
        pinned=pinned,
    )

    return jsonify({
        "response": reply,
        "duration": elapsed_sec,
        "chat_file": saved_name,
        "title": title,
        "pinned": pinned,
        "saved_images": saved_images,
        "saved_image_url": saved_img_url,
    })


@app.route("/get_chats", methods=["GET"])
def get_chats_endpoint():
    uid = _get_uid()
    chats_dir = _get_user_chats_dir(uid)
    out = []
    for fname in os.listdir(chats_dir):
        if not fname.endswith(".json") or fname == "custom_knowledge.json":
            continue
        fpath = os.path.join(chats_dir, fname)
        rec = load_chat_record(fname, uid)
        mtime = os.path.getmtime(fpath) if os.path.exists(fpath) else 0
        out.append({
            "file": fname,
            "title": rec.get("title") or "Yeni Sohbet",
            "pinned": bool(rec.get("pinned", False)),
            "updated_at": mtime,
            "image_count": len(rec.get("saved_images") or []),
        })
    out.sort(
        key=lambda x: (1 if x.get("pinned") else 0, x.get("updated_at", 0)),
        reverse=True,
    )
    return jsonify(out)


@app.route("/get_chat/<path:filename>", methods=["GET"])
def get_chat_endpoint(filename):
    uid = _get_uid()
    rec = load_chat_record(filename, uid)
    return jsonify(rec)


@app.route("/new_chat", methods=["POST"])
def new_chat_endpoint():
    uid = _get_uid()
    fname = f"chat_{uuid.uuid4().hex[:10]}.json"
    save_chat_record(fname, "Yeni Sohbet", [], [], uid, pinned=False)
    return jsonify({"chat_file": fname, "title": "Yeni Sohbet", "pinned": False})


@app.route("/pin_chat", methods=["POST"])
def pin_chat_endpoint():
    uid = _get_uid()
    data = request.get_json(silent=True) or {}
    fname = secure_filename(str(data.get("chat_file") or ""))
    if not fname:
        return jsonify({"success": False}), 400
    rec = load_chat_record(fname, uid)
    next_pinned = bool(data.get("pinned")) if "pinned" in data else (not bool(rec.get("pinned", False)))
    save_chat_record(
        fname,
        rec.get("title") or "Yeni Sohbet",
        rec.get("messages") or [],
        rec.get("saved_images") or [],
        uid,
        pinned=next_pinned,
    )
    return jsonify({"success": True, "chat_file": fname, "pinned": next_pinned})


@app.route("/rename_chat", methods=["POST"])
def rename_chat_endpoint():
    uid = _get_uid()
    data = request.get_json(silent=True) or {}
    fname = secure_filename(str(data.get("chat_file") or ""))
    title = str(data.get("title") or "Yeni Sohbet").strip()[:45]
    if not fname:
        return jsonify({"success": False}), 400
    rec = load_chat_record(fname, uid)
    save_chat_record(
        fname,
        title,
        rec.get("messages") or [],
        rec.get("saved_images") or [],
        uid,
        pinned=bool(rec.get("pinned", False)),
    )
    return jsonify({"success": True, "title": title})


@app.route("/delete_chat", methods=["POST"])
def delete_chat_endpoint():
    uid = _get_uid()
    data = request.get_json(silent=True) or {}
    fname = secure_filename(str(data.get("chat_file") or ""))
    if fname:
        fpath = os.path.join(_get_user_chats_dir(uid), fname)
        if os.path.exists(fpath):
            try:
                os.remove(fpath)
            except Exception:
                pass
    return jsonify({"success": True})


@app.route("/sync_chat", methods=["POST"])
def sync_chat_endpoint():
    uid = _get_uid()
    data = request.get_json(silent=True) or {}
    fname = secure_filename(str(data.get("chat_file") or f"{uuid.uuid4().hex[:10]}.json"))
    title = str(data.get("title") or "Yeni Sohbet").strip()[:45]
    pinned = bool(data.get("pinned", False))
    messages_list = data.get("messages") if isinstance(data.get("messages"), list) else []
    saved_images = data.get("saved_images") if isinstance(data.get("saved_images"), list) else []
    saved_name = save_chat_record(fname, title, messages_list, saved_images, uid, pinned=pinned)
    return jsonify({"success": True, "chat_file": saved_name, "pinned": pinned})


@app.route("/upload", methods=["POST"])
def upload_endpoint():
    uid = _get_uid()
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"success": False}), 400
    ext = os.path.splitext(secure_filename(f.filename))[1] or ".jpg"
    fname = f"up_{uuid.uuid4().hex[:10]}{ext}"
    f.save(os.path.join(_get_user_uploads_dir(uid), fname))
    return jsonify({"success": True, "filename": fname, "url": f"/uploads/{fname}"})


@app.route("/get_gallery", methods=["GET"])
def get_gallery_endpoint():
    uid = _get_uid()
    up_dir = _get_user_uploads_dir(uid)
    files = [
        fn for fn in sorted(os.listdir(up_dir), reverse=True)
        if os.path.isfile(os.path.join(up_dir, fn))
    ]
    return jsonify(files)


@app.route("/uploads/<path:filename>", methods=["GET"])
def serve_upload_endpoint(filename):
    uid = _get_uid()
    safe = secure_filename(filename)
    return send_from_directory(_get_user_uploads_dir(uid), safe)


@app.route("/get_knowledge", methods=["GET"])
def get_knowledge_endpoint():
    return jsonify({"items": load_custom_knowledge(_get_uid())})


@app.route("/add_knowledge", methods=["POST"])
def add_knowledge_endpoint():
    uid = _get_uid()
    data = request.get_json(silent=True) or {}
    txt = (data.get("text") or "").strip()
    items = load_custom_knowledge(uid)
    if txt:
        items.append(txt)
        items = save_custom_knowledge(items, uid)
    return jsonify({"success": True, "items": items})


@app.route("/remove_knowledge", methods=["POST"])
def remove_knowledge_endpoint():
    uid = _get_uid()
    data = request.get_json(silent=True) or {}
    items = load_custom_knowledge(uid)
    idx = data.get("index", -1)
    if isinstance(idx, int) and 0 <= idx < len(items):
        items.pop(idx)
    items = save_custom_knowledge(items, uid)
    return jsonify({"success": True, "items": items})


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="tr">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, interactive-widget=resizes-content, viewport-fit=cover">
    <meta name="mobile-web-app-capable" content="yes">
    <meta name="apple-mobile-web-app-capable" content="yes">
    <title>🦁 MUHAMMED ALİ AI 🦁 & Kamera</title>
    <style>
        :root { 
            --main-red: #b30000; 
            --main-yellow: #ffcc00; 
            --dark-bg: #121212; 
            --card-bg: #1e1e1e; 
            --led-color: #00ffcc;
            --led-thinking: #d633ff;
            --led-speaking: #ffcc00;
            --kb-inset: 0px;
        }
        * { box-sizing: border-box; }
        body {
            font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
            background-color: var(--main-red);
            color: white;
            margin: 0;
            padding: 8px 10px calc(10px + var(--kb-inset) + env(safe-area-inset-bottom));
            position: relative;
            width: 100%;
            max-width: 100%;
            min-height: 100dvh;
            overflow-x: hidden;
            touch-action: manipulation;
            transition: background-color 0.45s cubic-bezier(0.22, 1, 0.36, 1), padding-bottom 0.15s ease;
        }

        .persona-bar {
            display: flex;
            gap: 5px;
            flex-wrap: wrap;
            margin-bottom: 6px;
        }
        .persona-btn {
            background: #222;
            color: #e5e7eb;
            border: 1px solid var(--main-yellow);
            border-radius: 11px;
            padding: 4px 9px;
            font-size: 11px;
            font-weight: 700;
            cursor: pointer;
        }
        .persona-btn.active {
            background: var(--main-yellow);
            color: #000;
        }
        .quick-bar {
            display: flex;
            gap: 5px;
            flex-wrap: wrap;
            margin-bottom: 6px;
        }
        .quick-chip {
            background: #1a1a1a;
            color: #f3f4f6;
            border: 1px solid #555;
            border-radius: 999px;
            padding: 4px 10px;
            font-size: 11px;
            cursor: pointer;
        }
        .quick-chip:hover {
            border-color: var(--main-yellow);
        }
        .ai-disclaimer-footer {
            text-align: center;
            font-size: 11px;
            color: #f3f4f6;
            opacity: 0.88;
            margin-top: 8px;
            padding: 6px 8px;
            background: rgba(0, 0, 0, 0.25);
            border-radius: 10px;
        }

        @keyframes uiFadeSlideUp {
            from { opacity: 0; transform: translateY(8px) scale(0.985); }
            to { opacity: 1; transform: translateY(0) scale(1); }
        }
        @keyframes modalPopIn {
            from { opacity: 0; transform: scale(0.92) translateY(10px); }
            to { opacity: 1; transform: scale(1) translateY(0); }
        }
        @keyframes drawerSlideIn {
            from { transform: translateX(100%); opacity: 0.7; }
            to { transform: translateX(0); opacity: 1; }
        }
        @keyframes codingShockWave {
            0% { opacity: 0.95; transform: scale(0.15); }
            65% { opacity: 0.75; transform: scale(1.45); }
            100% { opacity: 0; transform: scale(2.2); }
        }
        @keyframes codingScanLine {
            0% { transform: translateY(-100%); opacity: 0.85; }
            100% { transform: translateY(100vh); opacity: 0; }
        }
        @keyframes robotDanceBounce {
            0% { transform: translateY(0) rotate(-9deg) scale(1.04); }
            25% { transform: translateY(-12px) rotate(10deg) scale(1.08); }
            50% { transform: translateY(0) rotate(-11deg) scale(1.05); }
            75% { transform: translateY(-14px) rotate(11deg) scale(1.1); }
            100% { transform: translateY(0) rotate(-9deg) scale(1.04); }
        }
        @keyframes danceArmSwing {
            0% { transform: rotate(-125deg); }
            50% { transform: rotate(125deg); }
            100% { transform: rotate(-125deg); }
        }
        @keyframes danceLegKick {
            0% { transform: rotate(-28deg); }
            50% { transform: rotate(28deg); }
            100% { transform: rotate(-28deg); }
        }

        #codingBurstOverlay {
            display: none;
            position: fixed;
            inset: 0;
            z-index: 85000;
            pointer-events: none;
            overflow: hidden;
            background: radial-gradient(circle at center, rgba(0, 255, 102, 0.28), rgba(0, 20, 8, 0.72));
        }
        #codingBurstOverlay.active {
            display: block;
        }
        .coding-ring {
            position: absolute;
            top: 50%;
            left: 50%;
            width: 220px;
            height: 220px;
            margin-left: -110px;
            margin-top: -110px;
            border-radius: 50%;
            border: 4px solid #00ff66;
            box-shadow: 0 0 32px #00ff66, inset 0 0 24px #00ff66;
            animation: codingShockWave 0.85s cubic-bezier(0.16, 1, 0.3, 1) forwards;
        }
        .coding-scan-bar {
            position: absolute;
            left: 0;
            width: 100%;
            height: 6px;
            background: linear-gradient(90deg, transparent, #00ff66, #b8ffd2, #00ff66, transparent);
            box-shadow: 0 0 18px #00ff66;
            animation: codingScanLine 0.8s linear forwards;
        }

        button, .tab-btn, .btn-corner-chat, .btn-rename, .btn-audio, .btn-play-code, .btn-copy-code, .btn-dl-code, .btn-fix-code, .btn-robot-action, .btn-robot-close {
            transition: transform 0.16s cubic-bezier(0.22, 1, 0.36, 1), box-shadow 0.2s ease, background-color 0.2s ease, opacity 0.2s ease;
        }
        button:active, .tab-btn:active, .btn-corner-chat:active, .btn-rename:active, .btn-audio:active, .btn-robot-action:active {
            transform: scale(0.94);
        }

        #nameEntryPanelBackdrop {
            display: none;
            position: fixed;
            inset: 0;
            background: rgba(5, 7, 10, 0.86);
            backdrop-filter: blur(5px);
            z-index: 95000;
            justify-content: center;
            align-items: center;
            padding: 16px;
        }
        .name-entry-card {
            width: 100%;
            max-width: 400px;
            background: #1a1d24;
            border: 2px solid var(--main-yellow);
            border-radius: 20px;
            padding: 20px;
            box-shadow: 0 18px 45px rgba(0, 0, 0, 0.75);
            display: flex;
            flex-direction: column;
            gap: 10px;
            animation: modalPopIn 0.28s cubic-bezier(0.22, 1, 0.36, 1);
        }
        .name-entry-card h3 { margin: 0; color: var(--main-yellow); font-size: 18px; }
        .name-entry-card p { margin: 0; font-size: 12px; color: #cbd5e1; line-height: 1.4; }
        .name-entry-input {
            width: 100%; padding: 10px 12px; border-radius: 12px;
            border: 1.5px solid #475569; background: #101318; color: #fff; font-size: 13px; outline: none;
        }
        .name-entry-input:focus { border-color: var(--main-yellow); }
        .name-entry-submit {
            width: 100%; padding: 11px 14px; border: none; border-radius: 12px;
            background: var(--main-yellow); color: #111; font-weight: 800; font-size: 13px; cursor: pointer;
        }
        .name-entry-submit:disabled { opacity: 0.35; cursor: not-allowed; }
        .name-entry-error { color: #f87171; font-size: 12px; min-height: 14px; }
        .active-user-pill {
            background: #242424; color: var(--main-yellow); border: 1px solid var(--main-yellow);
            padding: 4px 8px; border-radius: 11px; font-size: 11px; font-weight: 700; white-space: nowrap;
        }

        #matrixRainCanvas {
            display: none; position: fixed; top: 0; left: 0;
            width: 100vw; height: 100vh; z-index: 0; pointer-events: none; opacity: 0.42;
        }
        body.coding-mode { background-color: #051108; }
        body.coding-mode #matrixRainCanvas { display: block; }
        body.coding-mode > *:not(#matrixRainCanvas):not(#chatsDrawerModal):not(#introOverlay):not(#robotModal):not(#miniRobotContainer):not(#codeRunnerModal):not(#nameEntryPanelBackdrop):not(#codingBurstOverlay) { position: relative; z-index: 1; }
        body.coding-mode .header { color: #00ff66; text-shadow: 0 0 10px rgba(0, 255, 102, 0.5); }
        body.coding-mode .tab-btn { border-color: #00ff66; color: #b8ffd2; }
        body.coding-mode .tab-btn.active { background: #00ff66; color: #051108; box-shadow: 0 0 12px rgba(0, 255, 102, 0.5); }
        body.coding-mode .tab-btn.robot-shortcut-btn { border-color: #00ff66; color: #00ff66; }
        body.coding-mode .btn-yellow { background: #00ff66; color: #051108; box-shadow: 0 2px 8px rgba(0, 255, 102, 0.3); }
        body.coding-mode .btn-rename { border-color: #00ff66; color: #00ff66; }
        body.coding-mode .btn-audio { border-color: #00ff66; color: #00ff66; }
        body.coding-mode .timer-badge { color: #00ff66; }
        body.coding-mode .msg-user { color: #00ff66; }
        body.coding-mode .msg-bot { border-left-color: #00ff66; border-color: rgba(0, 255, 102, 0.25); }
        body.coding-mode select,
        body.coding-mode .chat-title-bar,
        body.coding-mode #chatbox,
        body.coding-mode .input-area,
        body.coding-mode .gallery-card,
        body.coding-mode .upload-box,
        body.coding-mode #camChatBox { border-color: rgba(0, 255, 102, 0.45); }
        body.coding-mode .cam-prompt-label,
        body.coding-mode #currentChatTitleLabel { color: #00ff66; }
        body.coding-mode .code-block-wrap { background: #0b1910; border-color: rgba(0,255,102,0.3); }
        body.coding-mode .code-block-wrap pre, body.coding-mode .code-block-wrap code { color: #7dffb3; }

        body.coding-mode .active-user-pill,
        body.coding-mode .music-menu-btn,
        body.coding-mode .chat-list-item.active-chat {
            color: #00ff66;
            border-color: #00ff66;
        }
        body.coding-mode .music-menu-btn.playing {
            background: #00ff66;
            color: #051108;
        }
        body.coding-mode .url-bar-box,
        body.coding-mode .knowledge-box,
        body.coding-mode .chat-list-item,
        body.coding-mode .drawer-extra-menu {
            border-color: rgba(0, 255, 102, 0.45);
        }
        body.coding-mode .url-bar-box input,
        body.coding-mode .knowledge-input,
        body.coding-mode .input-area input[type="text"] {
            border: 1px solid rgba(0, 255, 102, 0.35);
            color: #b8ffd2;
        }
        body.coding-mode .btn-add-knowledge,
        body.coding-mode .btn-remove-knowledge {
            color: #00ff66;
            border-color: rgba(0, 255, 102, 0.45);
        }
        body.coding-mode #knowledgeStatusMsg,
        body.coding-mode #knowledgeListBox,
        body.coding-mode .chat-list-title {
            color: #7dffb3;
        }
        body.coding-mode .chat-list-item.active-chat .chat-list-title {
            color: #00ff66;
        }

        .code-block-wrap {
            background: #141414; border: 1px solid rgba(255, 204, 0, 0.3);
            border-radius: 12px; margin: 8px 0; overflow: hidden;
            animation: uiFadeSlideUp 0.25s ease;
        }
        .code-block-header {
            display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap;
            background: rgba(255, 255, 255, 0.05); padding: 5px 10px; font-size: 11px; color: #bbb;
        }
        .code-btn-group { display: flex; gap: 5px; align-items: center; flex-wrap: wrap; }
        .btn-play-code {
            background: #28a745; color: #fff; border: none; border-radius: 8px;
            padding: 4px 9px; font-size: 11px; font-weight: bold; cursor: pointer;
        }
        .btn-copy-code, .btn-dl-code {
            background: #2a2a2a; color: #ffcc00; border: 1px solid rgba(255, 204, 0, 0.5);
            border-radius: 8px; padding: 3px 8px; font-size: 11px; font-weight: bold; cursor: pointer;
        }
        body.coding-mode .btn-copy-code, body.coding-mode .btn-dl-code {
            color: #00ff66; border-color: rgba(0, 255, 102, 0.5); background: #0c2013;
        }
        .btn-fix-code {
            background: #ff9800; color: #000; border: none; border-radius: 8px;
            padding: 5px 10px; font-size: 11px; font-weight: bold; cursor: pointer;
        }
        .code-block-wrap pre { margin: 0; padding: 8px 10px; overflow-x: auto; background: transparent; border: none; }
        .code-block-wrap code {
            font-family: Consolas, Monaco, 'Courier New', monospace; font-size: 12px;
            color: #fff3b0; background: transparent; border: none; padding: 0; display: block;
        }

        #codeRunnerModal {
            display: none; position: fixed; top: 0; left: 0; width: 100vw; height: 100dvh;
            background: rgba(0, 0, 0, 0.85); z-index: 30000; justify-content: center; align-items: center; padding: 10px;
        }
        .code-runner-panel {
            width: 100%; max-width: 680px; max-height: 92dvh; background: #181818;
            border: 2px solid #28a745; border-radius: 18px; padding: 12px;
            display: flex; flex-direction: column; gap: 8px; overflow-y: auto;
            animation: modalPopIn 0.25s cubic-bezier(0.22, 1, 0.36, 1);
        }
        .code-runner-panel.runner-fullscreen {
            max-width: 100vw; width: 100vw; height: 100dvh; max-height: 100dvh; border-radius: 0;
        }
        .code-runner-panel.runner-fullscreen #runnerPreviewFrame {
            height: 62dvh;
        }
        #runnerCodeEditor {
            width: 100%; min-height: 95px; background: #0e0e0e; color: #00ff88;
            border: 1px solid #444; border-radius: 12px; padding: 8px;
            font-family: Consolas, Monaco, 'Courier New', monospace; font-size: 12px; resize: vertical;
        }
        #runnerPreviewFrame {
            width: 100%; height: 250px; background: #0b101b; border: 1px solid #444; border-radius: 12px;
        }
        #runnerConsoleOutput {
            display: none; background: #0b0b0b; color: #ff8a8a; border: 1px solid #522;
            border-radius: 12px; padding: 8px 10px; font-family: Consolas, Monaco, 'Courier New', monospace;
            font-size: 11px; white-space: pre-wrap; max-height: 110px; overflow-y: auto;
        }
        #runnerFixNote {
            font-size: 12px; color: #ffcc00; background: rgba(255, 152, 0, 0.12);
            border: 1px solid rgba(255, 152, 0, 0.35); border-radius: 10px; padding: 8px 10px; display: none; line-height: 1.4;
        }

        .top-bar { display: flex; align-items: center; justify-content: space-between; gap: 6px; min-height: 32px; margin-bottom: 6px; padding: 0 2px; width: 100%; }
        .header { flex: 1; text-align: left; color: var(--main-yellow); font-weight: 800; font-size: 15px; line-height: 1.2; text-shadow: 1px 1px 3px rgba(0,0,0,0.6); min-width: 0; }
        .top-actions { display: flex; align-items: center; gap: 5px; flex-shrink: 0; }
        .btn-corner-chat { background: #181818; color: var(--main-yellow); border: 1.5px solid var(--main-yellow); padding: 5px 8px; border-radius: 12px; font-weight: bold; cursor: pointer; font-size: 11px; white-space: nowrap; }
        body.coding-mode .btn-corner-chat { color: #00ff66; border-color: #00ff66; }

        .url-bar-box { display: flex; gap: 5px; margin-bottom: 6px; background: rgba(20, 20, 20, 0.92); padding: 5px; border-radius: 14px; border: 1px solid #3a3a3a; align-items: center; width: 100%; }
        .url-bar-box input { flex: 1; padding: 6px 8px; border-radius: 10px; border: none; background: #262626; color: #fff; font-size: 12px; outline: none; min-width: 0; }

        .nav-tabs { display: flex; gap: 5px; margin-bottom: 6px; width: 100%; align-items: center; }
        .tab-btn { flex: 1; padding: 7px 6px; background: #222; color: #ccc; border: 1.5px solid var(--main-yellow); border-radius: 14px; font-weight: bold; cursor: pointer; font-size: 11px; white-space: nowrap; min-width: 0; }
        .tab-btn.active { background: var(--main-yellow); color: #000; box-shadow: 0 0 10px rgba(255, 204, 0, 0.45); transform: translateY(-1px); }
        .tab-btn.robot-shortcut-btn { flex: 0 0 auto; background: #111; color: var(--led-color); border-color: var(--led-color); padding: 7px 9px; font-size: 11px; }
        .tab-btn.robot-shortcut-btn.off { color: #aaa; border-color: #666; }
        .music-menu-row { display: flex; gap: 6px; }
        .music-menu-btn { flex: 1; background: #181818; color: #ffcc00; border: 1px solid #ffcc00; border-radius: 11px; padding: 7px 8px; font-size: 11px; font-weight: 800; cursor: pointer; }
        .music-menu-btn.playing { background: #ffcc00; color: #000; }
        .tab-content { display: none; }
        .tab-content.active { display: block; animation: uiFadeSlideUp 0.26s cubic-bezier(0.22, 1, 0.36, 1); }

        .controls { display: flex; gap: 6px; margin-bottom: 6px; flex-wrap: wrap; align-items: center; }
        select { background: var(--card-bg); color: white; border: 1.5px solid var(--main-yellow); padding: 6px 8px; border-radius: 12px; flex: 1; font-size: 12px; outline: none; min-width: 130px; }
        .btn-yellow { background: var(--main-yellow); color: black; border: none; padding: 7px 10px; border-radius: 12px; font-weight: bold; cursor: pointer; box-shadow: 0 2px 5px rgba(0,0,0,0.2); font-size: 12px; white-space: nowrap; text-decoration: none; display: inline-block; }
        .btn-red { background: #d9534f; color: white; border: none; padding: 7px 10px; border-radius: 12px; font-weight: bold; cursor: pointer; font-size: 12px; white-space: nowrap; }

        .chat-title-bar { display: flex; align-items: center; justify-content: space-between; gap: 8px; background: #141414; border: 1px solid #444; border-radius: 12px; padding: 5px 10px; margin-bottom: 6px; font-size: 12px; flex-wrap: wrap; }
        .chat-title-actions { display: flex; gap: 5px; align-items: center; flex-wrap: wrap; }
        .btn-rename { background: #2c2c2c; color: var(--main-yellow); border: 1px solid var(--main-yellow); border-radius: 9px; padding: 3px 8px; cursor: pointer; font-size: 11px; font-weight: bold; white-space: nowrap; }
        .btn-rename.pinned-active { background: var(--main-yellow); color: #000; }
        body.coding-mode .btn-rename.pinned-active { background: #00ff66; color: #051108; border-color: #00ff66; }

        #chatbox {
            padding: 10px; background: rgba(30, 30, 30, 0.94); border-radius: 18px;
            height: 40dvh; min-height: 110px; overflow-y: auto; margin-bottom: 6px;
            border: 1px solid #333; box-shadow: inset 0 2px 8px rgba(0,0,0,0.5); transition: height 0.15s ease;
        }
        body.keyboard-open #chatbox { height: 20dvh; min-height: 90px; }
        body.keyboard-open #miniRobotContainer { display: none !important; }
        .msg-user { color: var(--main-yellow); font-weight: bold; text-align: left; margin-bottom: 8px; white-space: normal; word-break: break-word; line-height: 1.4; font-size: 13px; animation: uiFadeSlideUp 0.24s cubic-bezier(0.22, 1, 0.36, 1); }
        .msg-bot { color: #f1f1f1; text-align: left; margin-bottom: 8px; background: #2a2a2a; padding: 9px 10px; border-radius: 16px; border-left: 4px solid var(--main-yellow); position: relative; white-space: normal; word-break: break-word; line-height: 1.4; font-size: 13px; animation: uiFadeSlideUp 0.26s cubic-bezier(0.22, 1, 0.36, 1); }
        .audio-controls { margin-top: 6px; display: flex; gap: 5px; flex-wrap: wrap; }
        .btn-audio { background: #333; color: var(--main-yellow); border: 1px solid var(--main-yellow); padding: 3px 8px; border-radius: 9px; font-size: 11px; cursor: pointer; text-decoration: none; display: inline-block; }
        .timer-badge { font-size: 11px; color: var(--main-yellow); margin-top: 5px; display: block; opacity: 0.9; font-weight: 600; }

        .input-area { display: flex; gap: 5px; background: rgba(30, 30, 30, 0.95); padding: 6px; border-radius: 16px; border: 1px solid #333; align-items: center; width: 100%; }
        .input-area .btn-yellow, .input-area .btn-red { padding: 7px 9px; font-size: 11px; border-radius: 12px; }
        input[type="text"] { flex: 1; padding: 8px 10px; border-radius: 12px; border: none; background: #2a2a2a; color: white; outline: none; font-size: 13px; min-width: 0; }
        video, canvas { width: 100%; max-height: 52dvh; object-fit: cover; border-radius: 18px; background: #000; box-shadow: 0 4px 12px rgba(0,0,0,0.5); }
        .gallery-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; }
        .gallery-card { background: var(--card-bg); padding: 8px; border-radius: 16px; text-align: center; border: 1px solid #333; animation: uiFadeSlideUp 0.25s ease; }
        .gallery-card img { width: 100%; height: 120px; object-fit: cover; border-radius: 10px; }
        .btn-dl { background: #28a745; color: white; text-decoration: none; display: inline-block; padding: 5px 10px; margin-top: 6px; border-radius: 9px; font-size: 11px; font-weight: bold; }
        .upload-box { background: var(--card-bg); padding: 12px; border-radius: 16px; text-align: center; margin-bottom: 10px; border: 1px dashed var(--main-yellow); }
        .cam-prompt-label { text-align: center; font-weight: bold; color: var(--main-yellow); margin-top: 8px; margin-bottom: 6px; font-size: 13px; }
        #chatImagePreviewArea { display: none; background: #2a2a2a; border: 1.5px dashed var(--main-yellow); border-radius: 14px; padding: 8px; margin-bottom: 6px; text-align: center; animation: uiFadeSlideUp 0.22s ease; }
        .multi-preview-strip { display: flex; gap: 6px; flex-wrap: wrap; justify-content: center; margin-top: 6px; }
        .multi-preview-thumb { width: 64px; height: 64px; object-fit: cover; border-radius: 8px; border: 1px solid var(--main-yellow); }

        @media (orientation: landscape) and (max-height: 540px) {
            body { padding: 6px 12px calc(8px + var(--kb-inset)); }
            #chatbox { height: 32dvh; min-height: 85px; padding: 8px 10px; margin-bottom: 4px; }
            #runnerPreviewFrame { height: 180px; }
        }
        @media (min-width: 720px) {
            body { width: 100%; max-width: 100%; margin: 0 auto; padding: 12px 18px; }
            .gallery-grid { grid-template-columns: repeat(4, 1fr); }
        }

        #chatsDrawerModal { display: none; position: fixed; top: 0; left: 0; width: 100vw; height: 100dvh; background: rgba(0,0,0,0.78); z-index: 20000; justify-content: flex-end; }
        .chats-drawer-panel {
            width: 84%; max-width: 360px; height: 100%; background: #181818;
            border-left: 2px solid var(--main-yellow); padding: 14px; overflow-y: auto;
            display: flex; flex-direction: column; gap: 10px;
            animation: drawerSlideIn 0.28s cubic-bezier(0.22, 1, 0.36, 1);
        }
        body.coding-mode .chats-drawer-panel { border-left-color: #00ff66; background: #07140b; color: #00ff66; }
        body.coding-mode .chats-drawer-panel h3 { color: #00ff66 !important; }
        .drawer-header-right { display: flex; align-items: center; gap: 6px; }
        .btn-three-dots {
            background: #252525; color: var(--main-yellow); border: 1.5px solid var(--main-yellow);
            border-radius: 10px; padding: 5px 10px; font-size: 15px; font-weight: 900; line-height: 1; cursor: pointer;
        }
        body.coding-mode .btn-three-dots {
            background: #0d2214; color: #00ff66; border-color: #00ff66;
        }
        .drawer-extra-menu {
            display: none;
            flex-direction: column;
            gap: 8px;
            background: rgba(255, 255, 255, 0.03);
            border: 1px solid #3c3c3c;
            border-radius: 14px;
            padding: 10px;
            transform-origin: top right;
        }
        .drawer-extra-menu.open {
            display: flex;
            animation: uiFadeSlideUp 0.24s cubic-bezier(0.22, 1, 0.36, 1);
        }
        .drawer-search-input {
            width: 100%; padding: 8px 10px; border-radius: 10px; border: 1px solid #444;
            background: #222; color: #fff; font-size: 12px; outline: none;
        }
        body.coding-mode .drawer-search-input {
            border-color: rgba(0, 255, 102, 0.45); background: #0d2214; color: #b8ffd2;
        }
        .chat-list-item { background: #242424; border: 1px solid #3a3a3a; border-radius: 14px; padding: 10px; display: flex; align-items: center; justify-content: space-between; gap: 6px; animation: uiFadeSlideUp 0.22s ease; }
        .chat-list-item.pinned-chat { border-color: #38bdf8; box-shadow: inset 3px 0 0 #38bdf8; }
        .chat-list-item.active-chat { border-color: var(--main-yellow); background: #2d2914; }
        .chat-list-title { flex: 1; font-weight: bold; font-size: 13px; cursor: pointer; word-break: break-word; text-align: left; }
        .chat-item-btns { display: flex; gap: 4px; align-items: center; flex-shrink: 0; }
        .btn-chat-item-pin {
            background: #262626; color: #e5e7eb; border: 1px solid #666;
            border-radius: 9px; padding: 4px 7px; font-size: 11px; font-weight: 800; cursor: pointer;
        }
        .btn-chat-item-pin.is-pinned {
            background: #38bdf8; color: #06131c; border-color: #38bdf8;
        }
        .btn-chat-item-rename {
            background: #2c2c2c; color: var(--main-yellow); border: 1px solid var(--main-yellow);
            border-radius: 9px; padding: 4px 7px; font-size: 11px; font-weight: 800; cursor: pointer;
        }
        .btn-chat-item-del {
            background: #5c1f1f; color: #ffb3b3; border: 1px solid #d9534f;
            border-radius: 9px; padding: 4px 7px; font-size: 11px; font-weight: 800; cursor: pointer;
        }
        body.coding-mode .btn-chat-item-rename {
            color: #00ff66; border-color: #00ff66; background: #0d2214;
        }

        .knowledge-box { background: #1b1b1b; border: 1px solid #3d3d3d; border-radius: 14px; padding: 10px; display: flex; flex-direction: column; gap: 7px; }
        .knowledge-input { width: 100%; padding: 8px 10px; border-radius: 10px; border: 1px solid #444; background: #252525; color: #fff; font-size: 12px; outline: none; }
        .knowledge-btn-row { display: flex; gap: 6px; align-items: stretch; }
        .btn-add-knowledge { flex: 1; background: #2b2b2b; color: #f1f1f1; border: 1px solid #555; border-radius: 11px; padding: 8px 10px; font-size: 11px; font-weight: 800; cursor: pointer; text-align: center; }
        .btn-remove-knowledge { background: #242424; color: #ddd; border: 1px solid #555; border-radius: 11px; padding: 8px 10px; font-size: 11px; font-weight: 800; cursor: pointer; white-space: nowrap; }
        .knowledge-list { display: flex; flex-direction: column; gap: 4px; max-height: 110px; overflow-y: auto; font-size: 11px; color: #ccc; }
        .knowledge-chip { background: #242424; border: 1px solid #3c3c3c; border-radius: 8px; padding: 5px 8px; text-align: left; word-break: break-word; cursor: pointer; }
        .knowledge-chip.selected-chip { background: #333; border-color: var(--main-yellow); font-weight: 700; }

        #introOverlay { position: fixed; top: 0; left: 0; width: 100vw; height: 100dvh; background: #000000; z-index: 99999; display: flex; flex-direction: column; justify-content: center; align-items: center; text-align: center; padding: 15px; overflow: hidden; }
        #introRobotWrapper { position: relative; transform: translateY(-130px); transition: transform 1.2s cubic-bezier(0.25, 1, 0.5, 1); display: flex; flex-direction: column; align-items: center; }
        #introRobotWrapper.arrived { transform: translateY(0px); }

        #miniRobotContainer { position: fixed; bottom: 16px; left: 12px; z-index: 999; display: flex; flex-direction: column; align-items: center; width: 170px; cursor: grab; user-select: none; touch-action: none; transition: box-shadow 0.25s ease; perspective: 700px; }
        #miniRobotContainer.dragging { cursor: grabbing; }
        #miniRobotContainer.dancing { animation: robotDanceBounce 0.48s infinite ease-in-out; }
        #miniRobotContainer.dancing .robot-arm.left { animation: danceArmSwing 0.36s infinite ease-in-out !important; }
        #miniRobotContainer.dancing .robot-arm.right { animation: danceArmSwing 0.36s infinite reverse ease-in-out !important; }
        #miniRobotContainer.dancing .robot-leg.left { animation: danceLegKick 0.36s infinite ease-in-out !important; }
        #miniRobotContainer.dancing .robot-leg.right { animation: danceLegKick 0.36s infinite reverse ease-in-out !important; }
        .robot-full-body { display: flex; flex-direction: column; align-items: center; position: relative; padding: 4px; cursor: grab; transform-style: preserve-3d; filter: drop-shadow(0 10px 14px rgba(0, 0, 0, 0.65)); transition: transform 0.25s ease; }
        .robot-full-body:active { cursor: grabbing; }
        .led-robot-head {
            width: 48px; height: 40px;
            background: linear-gradient(145deg, #2b2f3a, #0b0d12);
            border: 2px solid var(--current-led, var(--led-color)); border-radius: 11px;
            box-shadow: 0 0 14px var(--current-led, var(--led-color)), inset 0 2px 5px rgba(255, 255, 255, 0.18), inset 0 -4px 8px rgba(0, 0, 0, 0.7);
            transform: translateZ(12px);
            display: flex; flex-direction: column; justify-content: center; align-items: center; position: relative; z-index: 2; transition: all 0.3s ease;
        }
        .led-eyes { display: flex; gap: 9px; margin-bottom: 3px; }
        .led-eye { width: 7px; height: 7px; background: var(--current-led, var(--led-color)); border-radius: 2px; box-shadow: 0 0 5px var(--current-led, var(--led-color)); transition: all 0.22s ease; }
        .led-mouth { width: 15px; height: 2.5px; background: var(--current-led, var(--led-color)); border-radius: 2px; box-shadow: 0 0 5px var(--current-led, var(--led-color)); transition: all 0.15s ease; transform-origin: center; }
        .robot-torso {
            width: 36px; height: 30px;
            background: linear-gradient(145deg, #323744, #14171d);
            border: 2px solid var(--current-led, var(--led-color)); border-radius: 7px; margin-top: 2px; position: relative; z-1; display: flex; justify-content: center; align-items: center; overflow: hidden;
            box-shadow: inset 0 2px 5px rgba(255, 255, 255, 0.16), inset 0 -5px 8px rgba(0, 0, 0, 0.75);
            transform: translateZ(8px);
        }
        #robotHeldPhoto { display: none; position: absolute; width: 100%; height: 100%; border-radius: 6px; overflow: hidden; z-index: 5; }
        #robotHeldPhoto img { width: 100%; height: 100%; object-fit: cover; }
        .robot-heart { width: 8px; height: 8px; background: var(--current-led, var(--led-color)); border-radius: 50%; box-shadow: 0 0 7px var(--current-led, var(--led-color)); z-index: 6; }
        .robot-arm { width: 6px; height: 20px; background: var(--current-led, var(--led-color)); border-radius: 4px; position: absolute; top: 44px; box-shadow: 0 0 5px var(--current-led, var(--led-color)); transform-origin: top center; }
        .robot-arm.left { left: -8px; transform: rotate(15deg); }
        .robot-arm.right { right: -8px; transform: rotate(-15deg); }
        .idle-anim .robot-arm.left { animation: idleArmLeft 1.2s infinite alternate ease-in-out; }
        .idle-anim .robot-arm.right { animation: idleArmRight 1.2s infinite alternate ease-in-out; }
        .idle-anim .robot-leg.left { animation: idleLegLeft 1.2s infinite alternate ease-in-out; }
        .idle-anim .robot-leg.right { animation: idleLegRight 1.2s infinite alternate ease-in-out; }
        @keyframes idleArmLeft { 0% { transform: rotate(10deg); } 100% { transform: rotate(35deg); } }
        @keyframes idleArmRight { 0% { transform: rotate(-10deg); } 100% { transform: rotate(-35deg); } }
        @keyframes idleLegLeft { 0% { transform: rotate(-10deg); } 100% { transform: rotate(10deg); } }
        @keyframes idleLegRight { 0% { transform: rotate(10deg); } 100% { transform: rotate(-10deg); } }
        .walking .robot-leg.left { animation: walkLegLeft 0.35s infinite alternate ease-in-out; }
        .walking .robot-leg.right { animation: walkLegRight 0.35s infinite alternate ease-in-out; }
        .walking .robot-arm.left { animation: walkArmLeft 0.35s infinite alternate ease-in-out; }
        .walking .robot-arm.right { animation: walkArmRight 0.35s infinite alternate ease-in-out; }
        @keyframes walkLegLeft { 0% { transform: rotate(-30deg); } 100% { transform: rotate(30deg); } }
        @keyframes walkLegRight { 0% { transform: rotate(30deg); } 100% { transform: rotate(-30deg); } }
        @keyframes walkArmLeft { 0% { transform: rotate(30deg); } 100% { transform: rotate(-30deg); } }
        @keyframes walkArmRight { 0% { transform: rotate(-30deg); } 100% { transform: rotate(30deg); } }
        .talking .robot-arm.left { animation: waveLeft 0.5s infinite alternate ease-in-out; }
        .talking .robot-arm.right { animation: waveRight 0.5s infinite alternate ease-in-out; }
        @keyframes waveLeft { 0% { transform: rotate(15deg); } 100% { transform: rotate(-30deg); } }
        @keyframes waveRight { 0% { transform: rotate(-15deg); } 100% { transform: rotate(30deg); } }
        .thinking .led-robot-head { transform: translateY(3px) rotate(8deg) translateZ(12px); }
        .pressing .robot-arm.right { transform: rotate(-115deg) scaleY(1.3) !important; animation: none !important; }

        @keyframes mouthTalkAnim {
            0%   { height: 2.5px; border-radius: 2px; transform: scaleX(1); }
            35%  { height: 9px;   border-radius: 6px; transform: scaleX(0.82); }
            70%  { height: 4px;   border-radius: 3px; transform: scaleX(1.1); }
            100% { height: 10px;  border-radius: 50%; transform: scaleX(0.9); }
        }
        .talking .led-mouth {
            animation: mouthTalkAnim 0.24s infinite alternate ease-in-out !important;
        }

        .mood-happy .led-eye {
            height: 4px;
            border-radius: 6px 6px 1px 1px;
            transform: translateY(-1px);
        }
        .mood-happy .led-mouth {
            width: 18px;
            height: 8px;
            background: transparent;
            border-bottom: 3px solid var(--current-led, var(--led-color));
            border-radius: 0 0 12px 12px;
            box-shadow: none;
        }

        .mood-thinking .led-eye:first-child {
            height: 4px;
            transform: rotate(-12deg);
        }
        .mood-thinking .led-eye:last-child {
            height: 8px;
            transform: rotate(10deg);
        }
        .mood-thinking .led-mouth {
            width: 11px;
            height: 3px;
            transform: translateX(4px) rotate(-8deg);
        }

        .mood-surprised .led-eye {
            width: 8px;
            height: 10px;
            border-radius: 50%;
        }
        .mood-surprised .led-mouth {
            width: 10px;
            height: 10px;
            border-radius: 50%;
        }

        @keyframes waveHelloArm {
            0%   { transform: rotate(-135deg); }
            25%  { transform: rotate(-165deg); }
            50%  { transform: rotate(-120deg); }
            75%  { transform: rotate(-160deg); }
            100% { transform: rotate(-135deg); }
        }
        .waving .robot-arm.right {
            animation: waveHelloArm 0.35s 5 ease-in-out !important;
        }

        @keyframes robotJumpAnim {
            0%   { transform: translateY(0) scaleY(1); }
            15%  { transform: translateY(4px) scaleY(0.88); }
            45%  { transform: translateY(-58px) scaleY(1.08); }
            75%  { transform: translateY(0) scaleY(0.86); }
            100% { transform: translateY(0) scaleY(1); }
        }
        .jumping .robot-full-body {
            animation: robotJumpAnim 0.72s cubic-bezier(0.28, 0.84, 0.42, 1) !important;
        }

        .robot-legs { display: flex; gap: 8px; margin-top: 1px; }
        .robot-leg { width: 6px; height: 18px; background: var(--current-led, var(--led-color)); border-radius: 4px; box-shadow: 0 0 5px var(--current-led, var(--led-color)); transform-origin: top center; }
        .robot-speech-bubble { background: rgba(18, 18, 18, 0.96); color: var(--current-led, var(--led-color)); border: 1.5px solid var(--current-led, var(--led-color)); padding: 6px 8px; border-radius: 12px; font-size: 11px; margin-bottom: 6px; width: 100%; text-align: center; box-shadow: 0 4px 10px rgba(0,0,0,0.8); font-weight: 700; white-space: pre-wrap; word-break: normal; overflow-wrap: break-word; line-height: 1.3; transition: transform 0.2s ease; }
        .robot-actions { display: flex; gap: 3px; margin-top: 4px; flex-wrap: wrap; justify-content: center; width: 100%; }
        .btn-robot-action { background: var(--led-color); color: #000; border: none; padding: 4px 6px; border-radius: 9px; font-size: 9px; font-weight: bold; cursor: pointer; }
        .btn-robot-close { background: #d9534f; color: #fff; border: none; padding: 4px 6px; border-radius: 9px; font-size: 9px; font-weight: bold; cursor: pointer; }
        .intro-row { display: flex; align-items: center; gap: 15px; margin-top: 15px; flex-wrap: wrap; justify-content: center; }
        #introStartBtn { opacity: 1; transform: scale(1); transition: all 0.3s ease; background: var(--main-yellow); color: black; border: none; padding: 12px 22px; border-radius: 20px; font-weight: 900; font-size: 14px; box-shadow: 0 0 20px var(--main-yellow); cursor: pointer; }
        #introStartBtn.pressed { transform: scale(0.92); background: #28a745; box-shadow: 0 0 30px #28a745; color: white; }
        #robotModal { display: none; position: fixed; top: 0; left: 0; width: 100%; height: 100dvh; background: rgba(0,0,0,0.8); z-index: 10000; justify-content: center; align-items: center; padding: 12px; }
        .robot-modal-content { background: #1e1e1e; border: 2px solid var(--current-led, var(--led-color)); border-radius: 20px; padding: 16px; width: 90%; max-width: 340px; text-align: center; box-shadow: 0 0 20px rgba(0,255,204,0.4); animation: modalPopIn 0.25s cubic-bezier(0.22, 1, 0.36, 1); }
    </style>
</head>
<body>
    <canvas id="matrixRainCanvas"></canvas>
    <div id="codingBurstOverlay"></div>

    <div id="nameEntryPanelBackdrop">
        <div class="name-entry-card">
            <h3>Adını ve Soyadını Yaz</h3>
            <p>Sohbete başlamak için adını ve soyadını yaz.</p>
            <input type="text" id="entryFirstName" class="name-entry-input" placeholder="Adın" oninput="syncNameEntryBtn()" onkeydown="if(event.key==='Enter') submitNameEntry()">
            <input type="text" id="entryLastName" class="name-entry-input" placeholder="Soyadın" oninput="syncNameEntryBtn()" onkeydown="if(event.key==='Enter') submitNameEntry()">
            <button type="button" id="entryLoginBtn" class="name-entry-submit" disabled onclick="submitNameEntry()">Giriş Yap</button>
            <div id="entryErrorMsg" class="name-entry-error"></div>
        </div>
    </div>

    <div id="introOverlay">
        <div class="robot-speech-bubble" id="introBubble" style="width: auto; max-width: 85vw; font-size: 14px; padding: 12px 18px;">Merhaba! Yapay zekayı hazırlıyorum.</div>
        <div id="introRobotWrapper">
            <div class="intro-row">
                <div class="robot-full-body idle-anim" id="introRobotBody" style="transform: scale(1.25);">
                    <div class="led-robot-head">
                        <div class="led-eyes"><div class="led-eye"></div><div class="led-eye"></div></div>
                        <div class="led-mouth"></div>
                    </div>
                    <div class="robot-arm left"></div>
                    <div class="robot-torso"><div class="robot-heart"></div></div>
                    <div class="robot-arm right"></div>
                    <div class="robot-legs"><div class="robot-leg left"></div><div class="robot-leg right"></div></div>
                </div>
                <button id="introStartBtn" onclick="triggerManualLaunch()">🚀 Yapay Zekayı Başlat</button>
            </div>
        </div>
    </div>

    <div class="top-bar">
        <div class="header">🦁 MUHAMMED ALİ AI 🦁</div>
        <div class="top-actions">
            <span id="activeUserPill" class="active-user-pill" style="display:none;"></span>
            <button class="btn-corner-chat" id="fullscreenBtn" onclick="toggleFullscreenMode()">⛶ Tam</button>
            <button class="btn-corner-chat" onclick="openChatsDrawer()">💬 Sohbet</button>
        </div>
    </div>

    <div class="url-bar-box">
        <input type="text" id="urlInput" placeholder="URL veya 'youtube' yaz..." onkeydown="if(event.key==='Enter') openUrlInput()">
        <button class="btn-yellow" style="padding:6px 10px; font-size:11px;" onclick="openUrlInput()">🌐 Aç</button>
    </div>

    <div class="nav-tabs">
        <button class="tab-btn active" onclick="openTab('chatTab', this)">Sohbet</button>
        <button class="tab-btn" onclick="openTab('camTab', this)">Kamera</button>
        <button class="tab-btn" onclick="openTab('galleryTab', this)">Galeri</button>
        <button class="tab-btn robot-shortcut-btn" id="tabRobotShortcut" onclick="summonRobotFromShortcut()">🤖 Bot</button>
    </div>

    <div id="chatTab" class="tab-content active">
        <div class="persona-bar">
            <button type="button" class="persona-btn active" data-pmode="Normal" onclick="setResponseMode('Normal', this)">Normal</button>
            <button type="button" class="persona-btn" data-pmode="Kısa Özet" onclick="setResponseMode('Kısa Özet', this)">Kısa Özet</button>
            <button type="button" class="persona-btn" data-pmode="Öğretmen" onclick="setResponseMode('Öğretmen', this)">Öğretmen</button>
            <button type="button" class="persona-btn" data-pmode="Beyin Fırtınası" onclick="setResponseMode('Beyin Fırtınası', this)">Beyin Fırtınası</button>
        </div>

        <div class="quick-bar">
            <button type="button" class="quick-chip" onclick="applyQuickPrompt('Bugün için net ve pratik bir gün planı çıkar.')">📅 Günü Planla</button>
            <button type="button" class="quick-chip" onclick="applyQuickPrompt('Şu metni ana fikirleriyle kısaca özetle: ')">📝 Bunu Özetle</button>
            <button type="button" class="quick-chip" onclick="applyQuickPrompt('Bu konuda farklı ve yaratıcı fikirler üret: ')">💡 Fikir Üret</button>
        </div>

        <div class="controls">
            <select id="chatSelect" onchange="loadChat(this.value)">
                <option value="">Sohbet Seç...</option>
            </select>
            <button type="button" class="btn-rename" id="btnPinCurrentChat" onclick="togglePinCurrentChat()">📌 Sabitle</button>
            <button type="button" class="btn-rename" onclick="renameCurrentChat()">✏️ Ad Ver</button>
        </div>

        <div class="chat-title-bar">
            <span id="currentChatTitleLabel">Sohbet: Yeni Sohbet</span>
            <div class="chat-title-actions">
                <button type="button" class="btn-rename" onclick="copyCurrentChatText()">📋 Kopyala</button>
                <button type="button" class="btn-rename" onclick="downloadCurrentChatTxt()">📥 İndir</button>
                <span id="savedImgCountLabel" style="font-size:11px; color:#aaa;">📷 0 görsel</span>
            </div>
        </div>

        <div id="chatbox"></div>

        <div id="chatImagePreviewArea">
            <div id="chatPreviewSummary" style="font-size: 12px; font-weight: bold; color: var(--main-yellow);">Seçilen görsel/video karesi hazır. İstersen 'Bunu oyuna ekle' yazabilirsin.</div>
            <div id="chatPreviewThumbs" class="multi-preview-strip"></div>
            <div style="margin-top: 6px; display: flex; gap: 6px; justify-content: center;">
                <button class="btn-yellow" style="background:#28a745; color:white; font-size: 11px; padding: 5px 9px;" onclick="sendMsg(true)">⚡ Gönder</button>
                <button class="btn-red" style="font-size: 11px; padding: 5px 9px;" onclick="clearChatImage()">❌ Kaldır</button>
            </div>
        </div>

        <div id="selectedAudioBadge" style="display:none; font-size:11px; color:var(--main-yellow); margin-bottom:4px;"></div>

        <div class="input-area">
            <input type="file" id="chatFileInput" accept="image/*,video/*" multiple style="display:none;" onchange="handleChatMediaSelect(event)">
            <input type="file" id="chatAudioInput" accept="audio/*" style="display:none;" onchange="handleChatAudioSelect(event)">
            <button class="btn-yellow" onclick="document.getElementById('chatFileInput').click()" title="Görsel veya Video Yükle">🖼️</button>
            <button class="btn-yellow" onclick="document.getElementById('chatAudioInput').click()" title="Ses Dosyası Ekle">🎵</button>
            <input type="text" id="userInput" placeholder="Mesaj, 'selam', 'zıpla' veya 'Bunu oyuna ekle' yaz..." onkeydown="if(event.key==='Enter' && !event.shiftKey) { event.preventDefault(); sendMsg(false); }">
            <button class="btn-yellow" onclick="startVoice('userInput')">🎙️</button>
            <button class="btn-yellow" onclick="sendMsg(false)">Gönder</button>
        </div>
    </div>

    <div id="camTab" class="tab-content">
        <video id="webcam" autoplay playsinline></video>
        <canvas id="camCanvas" style="display:none;"></canvas>
        <div style="display:flex; gap:6px; margin-top:8px; flex-wrap:wrap;">
            <button class="btn-yellow" style="flex:1;" onclick="startCam()">Aç</button>
            <button class="btn-yellow" style="flex:1;" onclick="switchCam()">Çevir</button>
            <button class="btn-yellow" style="flex:1;" onclick="captureCamToGalleryAndChat()">📸 Galeriye Kaydet</button>
            <button class="btn-red" style="flex:1;" onclick="stopCam()">Kapat</button>
        </div>
        <div class="cam-prompt-label">Fotoğraf hakkında bir şey sormak istiyor musunuz?</div>
        <div class="input-area" style="flex-wrap:wrap;">
            <input type="text" id="camInput" placeholder="Soru yazın..." onkeydown="if(event.key==='Enter') sendCamMsg(false)">
            <button class="btn-yellow" onclick="startVoiceAndSendCam()">🎙️ Sesli</button>
            <button class="btn-yellow" onclick="sendCamMsg(false)">Gönder</button>
            <button class="btn-yellow" style="background:#28a745; color:white;" onclick="sendCamMsg(true)">⚡ Direkt</button>
        </div>
        <div id="camChatBox" style="margin-top:10px; background:var(--card-bg); padding:10px; border-radius:16px; border:1px solid #333;">
            <div id="camStatus">Asistan Yanıtı: Kamera bekleniyor.</div>
            <div class="audio-controls" id="camAudioControls" style="display:none;">
                <button class="btn-audio" onclick="speakTextById('camStatus')">🔊 Oku</button>
                <button class="btn-audio" onclick="stopSpeech()">⏹️ Durdur</button>
                <button class="btn-audio" onclick="copyTextById('camStatus')">📋 Kopyala</button>
            </div>
        </div>
    </div>

    <div id="galleryTab" class="tab-content">
        <div class="upload-box">
            <input type="file" id="fileInput" accept="image/*" multiple style="display:none;" onchange="uploadImage()">
            <button class="btn-yellow" onclick="document.getElementById('fileInput').click()">📷 Galeriye Fotoğraf Yükle</button>
        </div>
        <div class="gallery-grid" id="galleryGrid"></div>
    </div>

    <div class="ai-disclaimer-footer">
        Not: Yapay zeka yanıtları bazen hatalı veya eksik olabilir; önemli kararlarda bilgileri ayrıca kontrol edin.
    </div>

    <div id="codeRunnerModal" onclick="if(event.target===this) closeCodeRunner()">
        <div class="code-runner-panel" id="codeRunnerPanelBox">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:6px; flex-wrap:wrap;">
                <strong id="runnerTitle" style="color:#00ff88; font-size:13px;">▶️ Kod Oynatıcı</strong>
                <div style="display:flex; gap:5px; flex-wrap:wrap;">
                    <button type="button" class="btn-play-code" onclick="executeRunnerCode()">🔄 Oynat</button>
                    <button type="button" class="btn-audio" onclick="loadSampleCanvasTemplate()">🎮 Örnek Sahne</button>
                    <button type="button" class="btn-audio" id="btnRunnerFullscreen" onclick="toggleRunnerFullscreen()">⛶ Tam Ekran</button>
                    <button type="button" class="btn-fix-code" id="btnFixCodeInRunner" onclick="fixRunnerCodeWithAI()">🔧 Hatayı Bul & Düzelt</button>
                    <button type="button" class="btn-audio" onclick="sendRunnerCodeToChat()">💬 Sohbete At</button>
                    <button type="button" class="btn-red" style="padding:4px 9px; font-size:11px;" onclick="closeCodeRunner()">✕</button>
                </div>
            </div>
            <div id="runnerFixNote"></div>
            <textarea id="runnerCodeEditor" spellcheck="false"></textarea>
            <iframe id="runnerPreviewFrame" sandbox="allow-scripts" tabindex="0"></iframe>
            <div id="runnerConsoleOutput"></div>
        </div>
    </div>

    <div id="chatsDrawerModal" onclick="if(event.target===this) closeChatsDrawer()">
        <div class="chats-drawer-panel">
            <div style="display:flex; justify-content:space-between; align-items:center;">
                <h3 style="margin:0; color:var(--main-yellow);">💬 Sohbetlerin</h3>
                <div class="drawer-header-right">
                    <button type="button" class="btn-three-dots" id="drawerDotsBtn" title="Menüyü Aç/Kapat" onclick="toggleDrawerExtraMenu()">⋮</button>
                    <button type="button" class="btn-red" onclick="closeChatsDrawer()">✕</button>
                </div>
            </div>

            <input type="text" id="chatSearchInput" class="drawer-search-input" placeholder="Sohbetlerde ara..." oninput="renderDrawerChats()">

            <div id="drawerExtraMenu" class="drawer-extra-menu">
                <button type="button" class="btn-yellow" onclick="newChat(); closeChatsDrawer();">+ Yeni Sohbet Başlat</button>
                <div class="music-menu-row">
                    <button type="button" class="music-menu-btn" id="menuMusicToggleBtn" onclick="toggleBgMusic()">🎵 Sufle: Aç</button>
                    <button type="button" class="music-menu-btn" id="menuMusicNextBtn" onclick="nextBgTrack()">🎶 Sufle</button>
                </div>
                <button type="button" class="btn-yellow" onclick="renameCurrentChat()">✏️ Sohbete Ad Ver</button>
                <button type="button" class="btn-yellow" onclick="copyCurrentChatText()">📋 Sohbeti Kopyala</button>
                <button type="button" class="btn-yellow" id="codeModeBtn" style="background:#14281a; color:#00ff66; border:1.5px solid #00ff66;" onclick="toggleCodingMode()">💻 Kodlama Modu: Kapalı</button>
                <button type="button" class="btn-yellow" id="robotToggleBtn" style="background:#00ffcc; color:#000;" onclick="toggleMiniRobot()">🤖 LED Robot Aktif</button>
                <button type="button" class="btn-red" onclick="resetLastNameOnly(); closeChatsDrawer();">🔁 Soyadı Resetle</button>

                <div class="knowledge-box">
                    <input type="text" id="newKnowledgeInput" class="knowledge-input" placeholder="Yapay zekaya eklenecek bilgi veya kural yaz..." onkeydown="if(event.key==='Enter') { event.preventDefault(); addKnowledgeItem(); }">
                    <div class="knowledge-btn-row">
                        <button type="button" class="btn-add-knowledge" onclick="addKnowledgeItem()">Yapay zekaya yeni şeyler ekle</button>
                        <button type="button" class="btn-remove-knowledge" onclick="removeKnowledgeItem()">Kaldır</button>
                    </div>
                    <div id="knowledgeStatusMsg" style="font-size:11px; min-height:14px;"></div>
                    <div id="knowledgeListBox" class="knowledge-list"></div>
                </div>
            </div>

            <div id="drawerChatsList" style="display:flex; flex-direction:column; gap:8px;"></div>
        </div>
    </div>

    <div id="miniRobotContainer" style="display:none;" class="idle-anim">
        <div class="robot-speech-bubble" id="robotBubble">Hazırım! Sürükle veya oynat. 🤖</div>
        <div class="robot-full-body" id="robotFullBody">
            <div class="led-robot-head" id="robotHead">
                <div class="led-eyes"><div class="led-eye"></div><div class="led-eye"></div></div>
                <div class="led-mouth" id="robotMouth"></div>
            </div>
            <div class="robot-arm left"></div>
            <div class="robot-torso">
                <div id="robotHeldPhoto"><img id="robotHeldImg" src="" alt="Fotoğraf"></div>
                <div class="robot-heart"></div>
            </div>
            <div class="robot-arm right"></div>
            <div class="robot-legs"><div class="robot-leg left"></div><div class="robot-leg right"></div></div>
        </div>
        <div class="robot-actions">
            <button type="button" class="btn-robot-action" onclick="moveRobotStep(-28, 0)">◀</button>
            <button type="button" class="btn-robot-action" onclick="moveRobotStep(0, -28)">▲</button>
            <button type="button" class="btn-robot-action" onclick="moveRobotStep(0, 28)">▼</button>
            <button type="button" class="btn-robot-action" onclick="moveRobotStep(28, 0)">▶</button>
            <button type="button" class="btn-robot-action" style="background:#00ff66; color:#000;" onclick="triggerRobotWave()">👋 Selam</button>
            <button type="button" class="btn-robot-action" style="background:#ff66cc; color:#000;" onclick="triggerRobotJump()">⬆️ Zıpla</button>
            <button type="button" class="btn-robot-action" id="btnRobotDanceSong" style="background:#ff9800; color:#000;" onclick="toggleRobotDanceAndSong()">💃 Dans & Şarkı</button>
            <button type="button" class="btn-robot-action" id="btnRobotTempo" style="background:#38bdf8; color:#000;" onclick="cycleDanceTempo()">⚡ Hız: 1x</button>
            <button type="button" class="btn-robot-action" onclick="openRobotModal()">🤖 Soru</button>
            <button type="button" class="btn-robot-close" onclick="toggleMiniRobot()">✕</button>
        </div>
    </div>

    <div id="robotModal">
        <div class="robot-modal-content">
            <h3 style="color:var(--current-led, var(--led-color)); margin-top:0;">🤖 Robota Mesaj Gönder</h3>
            <div id="robotModalImgPreview" style="display:none; margin-bottom:10px;">
                <img id="robotModalImg" src="" style="max-height:100px; border-radius:10px; border:1px solid var(--led-color);">
            </div>
            <input type="text" id="robotModalInput" placeholder="Mesajını yaz..." style="width:90%; padding:10px; border-radius:12px; border:none; background:#333; color:white; margin-bottom:10px; font-size:13px;">
            <div style="display:flex; gap:6px; justify-content:center; flex-wrap:wrap; margin-bottom:12px;">
                <input type="file" id="robotFileInput" accept="image/*,video/*" style="display:none;" onchange="handleRobotModalMedia(event)">
                <button class="btn-robot-action" style="background:#ffcc00; color:black;" onclick="document.getElementById('robotFileInput').click()">📷 Foto/Video</button>
                <button class="btn-robot-action" style="background:#00ffcc; color:black;" onclick="startVoice('robotModalInput')">🎙️ Mikrofon</button>
            </div>
            <div style="display:flex; gap:8px; justify-content:center;">
                <button class="btn-robot-action" style="background:#28a745; color:white; padding:8px 16px;" onclick="sendRobotModalMsg()">🚀 Gönder</button>
                <button class="btn-robot-close" style="padding:8px 16px;" onclick="closeRobotModal()">❌ İptal</button>
            </div>
        </div>
    </div>

    <script>
        let currentResponseMode = "Normal";
        let selectedAudioFile = null;
        let selectedAudioObjectUrl = null;
        let danceTempoMultiplier = 1;

        function setResponseMode(modeName, btnEl) {
            currentResponseMode = modeName;
            document.querySelectorAll(".persona-btn").forEach(b => b.classList.remove("active"));
            if (btnEl) btnEl.classList.add("active");
        }

        function applyQuickPrompt(promptText) {
            const inp = ensureChatInputReady(true);
            if (!inp) return;
            inp.value = promptText;
        }

        function downloadCurrentChatTxt() {
            if (!chatHistory || !chatHistory.length) return;
            const lines = chatHistory.map(m => `${m.sender === "user" ? "Kullanıcı" : "MUHAMMED ALİ AI"}: ${String(m.text || "").replace(/<br>/g, "\n")}`);
            const content = `Başlık: ${currentChatTitle}\nTarih: ${new Date().toLocaleString("tr-TR")}\n\n` + lines.join("\n\n");
            const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
            const url = URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.href = url;
            a.download = `${(currentChatTitle || "sohbet").replace(/[^a-zA-Z0-9_-]+/g, "_")}.txt`;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            setTimeout(() => URL.revokeObjectURL(url), 1000);
        }

        function regenerateLastBotResponse() {
            const lastUser = [...chatHistory].reverse().find(m => m.sender === "user");
            const promptToRetry = lastUser && lastUser.text && lastUser.text !== "[Görsel Gönderildi]"
                ? lastUser.text
                : "Önceki yanıtı geliştirerek tekrar anlat.";
            const inp = ensureChatInputReady(true);
            if (inp) inp.value = promptToRetry;
            sendMsg(false);
        }

        function loadSampleCanvasTemplate() {
            const editor = document.getElementById("runnerCodeEditor");
            if (!editor) return;
            editor.value = `<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<style>
  body { margin:0; background:#0b101b; color:#fff; font-family:sans-serif; display:flex; flex-direction:column; align-items:center; justify-content:center; height:100vh; }
  canvas { background:#131c2e; border:2px solid #00ff88; border-radius:12px; max-width:95vw; }
</style>
</head>
<body>
<canvas id="c" width="540" height="300"></canvas>
<script>
const c = document.getElementById("c"), ctx = c.getContext("2d");
let t = 0;
function draw() {
  t += 0.04;
  ctx.clearRect(0, 0, c.width, c.height);
  const x = c.width / 2 + Math.cos(t) * 140;
  const y = c.height / 2 + Math.sin(t * 2) * 55;
  ctx.fillStyle = "#00ff88";
  ctx.beginPath();
  ctx.arc(x, y, 22, 0, Math.PI * 2);
  ctx.fill();
  requestAnimationFrame(draw);
}
draw();
<\/script>
</body>
</html>`;
            executeRunnerCode();
        }

        function handleChatAudioSelect(event) {
            const file = event.target.files && event.target.files[0];
            if (!file) return;
            selectedAudioFile = file;
            selectedAudioObjectUrl = URL.createObjectURL(file);
            const badge = document.getElementById("selectedAudioBadge");
            if (badge) {
                badge.style.display = "block";
                badge.innerText = "🎵 Seçilen ses: " + file.name;
            }
        }

        function clearSelectedAudio() {
            selectedAudioFile = null;
            selectedAudioObjectUrl = null;
            const inp = document.getElementById("chatAudioInput");
            if (inp) inp.value = "";
            const badge = document.getElementById("selectedAudioBadge");
            if (badge) {
                badge.style.display = "none";
                badge.innerText = "";
            }
        }

        function speakTextById(elemId) {
            const el = document.getElementById(elemId);
            if (!el) return;
            const clean = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
            if (!clean) return;
            try {
                if ("speechSynthesis" in window) {
                    window.speechSynthesis.cancel();
                    const utt = new SpeechSynthesisUtterance(clean);
                    utt.lang = "tr-TR";
                    window.speechSynthesis.speak(utt);
                }
            } catch (_) {}
            speakSlowlyAndType(clean);
        }

        function stopSpeech() {
            try {
                if ("speechSynthesis" in window) {
                    window.speechSynthesis.cancel();
                }
            } catch (_) {}
            const robot = document.getElementById("miniRobotContainer");
            if (robot) robot.classList.remove("talking");
            setRobotMood("normal");
        }

        function copyTextById(elemId) {
            const el = document.getElementById(elemId);
            if (!el) return;
            const clean = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
            if (!clean) return;
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(clean).catch(() => {});
            }
            speakSlowlyAndType("Mesaj kopyalandı.");
        }

        let drawerMenuOpen = false;
        function syncDrawerExtraMenuUI() {
            const menu = document.getElementById("drawerExtraMenu");
            const btn = document.getElementById("drawerDotsBtn");
            if (menu) menu.classList.toggle("open", drawerMenuOpen);
            if (btn) btn.innerText = drawerMenuOpen ? "✕" : "⋮";
        }
        function toggleDrawerExtraMenu() {
            drawerMenuOpen = !drawerMenuOpen;
            syncDrawerExtraMenuUI();
        }

        const DANCE_SONG_NOTES = [
            { freq: 523.25, lyric: "🎵 La la la, sahne bizim! 💃" },
            { freq: 659.25, lyric: "🎶 Sağ sol oynat, ritim coşsun! 🕺" },
            { freq: 783.99, lyric: "🎵 LED gözler parlar, dans başlar! ✨" },
            { freq: 659.25, lyric: "🎶 Durmak yok, tam gaz devam! 🔥" },
            { freq: 880.00, lyric: "🎵 Hop hop zıpla, ritim hızlandı! 😄" },
            { freq: 783.99, lyric: "🎶 Bu şarkı senin için! 🎤" }
        ];
        let isRobotDancing = false;
        let danceSongTimer = null;
        let danceStepIdx = 0;

        function restartDanceIntervalIfNeeded() {
            if (danceSongTimer) {
                clearInterval(danceSongTimer);
                danceSongTimer = null;
            }
            if (!isRobotDancing) return;
            const runBeat = () => {
                if (!isRobotDancing) return;
                const item = DANCE_SONG_NOTES[danceStepIdx % DANCE_SONG_NOTES.length];
                playToneStep(item.freq, 0.22 / danceTempoMultiplier, "square");
                setRobotMood(danceStepIdx % 2 === 0 ? "speaking" : "thinking");
                const bubble = document.getElementById("robotBubble");
                if (bubble) bubble.textContent = item.lyric;
                danceStepIdx++;
            };
            runBeat();
            danceSongTimer = setInterval(runBeat, Math.max(150, Math.round(320 / danceTempoMultiplier)));
        }

        function cycleDanceTempo() {
            danceTempoMultiplier = danceTempoMultiplier === 1 ? 1.5 : (danceTempoMultiplier === 1.5 ? 2 : 1);
            const btn = document.getElementById("btnRobotTempo");
            if (btn) btn.innerText = `⚡ Hız: ${danceTempoMultiplier}x`;
            if (isRobotDancing) restartDanceIntervalIfNeeded();
        }

        function stopRobotDanceAndSong() {
            isRobotDancing = false;
            if (danceSongTimer) {
                clearInterval(danceSongTimer);
                danceSongTimer = null;
            }
            const robot = document.getElementById("miniRobotContainer");
            const btn = document.getElementById("btnRobotDanceSong");
            if (robot) robot.classList.remove("dancing");
            if (btn) btn.innerText = "💃 Dans & Şarkı";
            setRobotMood("normal");
        }

        function toggleRobotDanceAndSong() {
            const robot = document.getElementById("miniRobotContainer");
            const btn = document.getElementById("btnRobotDanceSong");
            if (isRobotDancing) {
                stopRobotDanceAndSong();
                speakSlowlyAndType("Dansı bitirdim.");
                return;
            }
            ensureMusicAudioCtx();
            if (robot && robot.style.display === "none") {
                isRobotActive = true;
                robot.style.display = "flex";
                clampRobotToViewport();
                syncRobotShortcutUI();
            }
            isRobotDancing = true;
            danceStepIdx = 0;
            if (robot) robot.classList.add("dancing");
            if (btn) btn.innerText = "⏹️ Durdur";
            restartDanceIntervalIfNeeded();
        }

        function triggerCodingModeShockAnimation() {
            const overlay = document.getElementById("codingBurstOverlay");
            if (!overlay) return;
            overlay.innerHTML = '<div class="coding-ring"></div><div class="coding-scan-bar"></div>';
            overlay.classList.remove("active");
            void overlay.offsetWidth;
            overlay.classList.add("active");
            setTimeout(() => {
                overlay.classList.remove("active");
                overlay.innerHTML = "";
            }, 900);
        }

        const ROBOT_QUOTES = {
            codingOn: [
                "Kodlama modu açıldı, 3D sahneleri kuruyorum.",
                "Yeşil ekran açıldı, kodları derliyorum.",
                "Kodlama modu hazır."
            ],
            codingOff: [
                "Normal moda geçtik, sohbete devam.",
                "Standart sohbet moduna döndüm."
            ],
            summon: [
                "Buradayım, sürükle veya soru sor.",
                "Hazırım, ne yapmamı istersin?",
                "Aktifim."
            ],
            move: [
                "Yeni konuma geçtim.",
                "Hareket tamam.",
                "Konum güncellendi."
            ]
        };
        function pickRobotQuote(category) {
            const arr = ROBOT_QUOTES[category] || ["Buradayım."];
            return arr[Math.floor(Math.random() * arr.length)];
        }

        const SUFLE_TRACK = {
            name: "Sufle",
            wave: "triangle",
            tempoMs: 225,
            notes: [
                329.63, 392.00, 440.00, 493.88,
                440.00, 392.00, 329.63, 293.66,
                329.63, 392.00, 523.25, 493.88
            ]
        };
        let bgMusicPlaying = false;
        let bgNoteIndex = 0;
        let bgMusicTimer = null;
        let bgAudioCtx = null;

        function ensureMusicAudioCtx() {
            const Ctx = window.AudioContext || window.webkitAudioContext;
            if (!Ctx) return null;
            if (!bgAudioCtx || bgAudioCtx.state === "closed") {
                bgAudioCtx = new Ctx();
            }
            if (bgAudioCtx.state === "suspended") {
                bgAudioCtx.resume().catch(() => {});
            }
            return bgAudioCtx;
        }

        function playToneStep(freq, durSec, waveType) {
            try {
                const ctx = ensureMusicAudioCtx();
                if (!ctx || ctx.state !== "running") return;
                const osc = ctx.createOscillator();
                const gain = ctx.createGain();
                osc.type = waveType || "triangle";
                osc.frequency.setValueAtTime(freq, ctx.currentTime);
                gain.gain.setValueAtTime(0.032, ctx.currentTime);
                gain.gain.exponentialRampToValueAtTime(0.0008, ctx.currentTime + durSec);
                osc.connect(gain);
                gain.connect(ctx.destination);
                osc.start();
                osc.stop(ctx.currentTime + durSec);
            } catch (_) {}
        }

        function syncMusicButtonsUI() {
            const tBtn = document.getElementById("menuMusicToggleBtn");
            const nBtn = document.getElementById("menuMusicNextBtn");
            if (tBtn) {
                tBtn.classList.toggle("playing", bgMusicPlaying);
                tBtn.innerText = bgMusicPlaying ? "🔊 Sufle: Açık" : "🔇 Sufle: Kapalı";
            }
            if (nBtn) {
                nBtn.innerText = "🎶 Sufle";
            }
        }

        function stopBgMusicLoop() {
            if (bgMusicTimer) {
                clearInterval(bgMusicTimer);
                bgMusicTimer = null;
            }
        }

        function startBgMusicLoop() {
            stopBgMusicLoop();
            const tick = () => {
                if (!bgMusicPlaying) return;
                const f = SUFLE_TRACK.notes[bgNoteIndex % SUFLE_TRACK.notes.length];
                playToneStep(f, (SUFLE_TRACK.tempoMs / 1000) * 0.85, SUFLE_TRACK.wave);
                bgNoteIndex++;
            };
            tick();
            bgMusicTimer = setInterval(tick, SUFLE_TRACK.tempoMs);
        }

        function toggleBgMusic() {
            ensureMusicAudioCtx();
            bgMusicPlaying = !bgMusicPlaying;
            if (bgMusicPlaying) {
                startBgMusicLoop();
                speakSlowlyAndType("Sufle çalıyor.");
            } else {
                stopBgMusicLoop();
                speakSlowlyAndType("Sufle kapandı.");
            }
            syncMusicButtonsUI();
        }

        function nextBgTrack() {
            ensureMusicAudioCtx();
            bgNoteIndex = 0;
            bgMusicPlaying = true;
            syncMusicButtonsUI();
            startBgMusicLoop();
            speakSlowlyAndType("Sufle baştan çalıyor.");
        }

        const CLIENT_STORAGE_KEY = "muhammed_ali_ai_client_uid_v1";
        function getCookieUid() {
            try {
                const match = document.cookie.match(/(?:^|;\s*)ma_ai_uid=([^;]+)/);
                if (match && /^[a-zA-Z0-9_-]{8,64}$/.test(match[1])) return match[1];
            } catch (_) {}
            return null;
        }
        function persistClientUid(uid) {
            try { localStorage.setItem(CLIENT_STORAGE_KEY, uid); } catch (_) {}
            try { document.cookie = "ma_ai_uid=" + encodeURIComponent(uid) + "; path=/; max-age=31536000; SameSite=Lax"; } catch (_) {}
        }
        function getOrCreateClientUid() {
            let saved = null;
            try {
                const ls = localStorage.getItem(CLIENT_STORAGE_KEY);
                if (ls && /^[a-zA-Z0-9_-]{8,64}$/.test(ls)) saved = ls;
            } catch (_) {}
            if (!saved) saved = getCookieUid();
            if (!saved) {
                saved = (window.crypto && crypto.randomUUID)
                    ? crypto.randomUUID().replace(/-/g, "")
                    : ("uid_" + Date.now() + "_" + Math.random().toString(36).slice(2, 12));
            }
            persistClientUid(saved);
            return saved;
        }
        const CLIENT_UID = getOrCreateClientUid();

        const PROFILE_STORAGE_KEY = "ma_ai_user_profile_v1_" + CLIENT_UID;
        let currentUserProfile = null;
        let submittingNameEntry = false;

        function readSavedProfile() {
            try {
                const raw = localStorage.getItem(PROFILE_STORAGE_KEY);
                const parsed = raw ? JSON.parse(raw) : null;
                if (parsed && parsed.first_name && parsed.last_name) return parsed;
            } catch (_) {}
            return null;
        }

        function saveUserProfileLocal(prof) {
            currentUserProfile = prof;
            try { localStorage.setItem(PROFILE_STORAGE_KEY, JSON.stringify(prof)); } catch (_) {}
            const pill = document.getElementById("activeUserPill");
            if (pill && prof && prof.first_name && prof.last_name) {
                pill.style.display = "inline-block";
                pill.innerText = prof.first_name + " " + prof.last_name;
            }
        }

        function syncNameEntryBtn() {
            const fn = (document.getElementById("entryFirstName")?.value || "").trim();
            const ln = (document.getElementById("entryLastName")?.value || "").trim();
            const btn = document.getElementById("entryLoginBtn");
            if (btn) btn.disabled = submittingNameEntry || !(fn.length > 0 && ln.length > 0);
        }

        function maybeShowNameEntryPanel() {
            const saved = readSavedProfile();
            const backdrop = document.getElementById("nameEntryPanelBackdrop");
            if (saved) {
                saveUserProfileLocal(saved);
                if (backdrop) backdrop.style.display = "none";
                return;
            }
            if (backdrop) {
                backdrop.style.display = "flex";
                syncNameEntryBtn();
                setTimeout(() => {
                    const fnInp = document.getElementById("entryFirstName");
                    if (fnInp) fnInp.focus();
                }, 80);
            }
        }

        function resetLastNameOnly() {
            const saved = readSavedProfile();
            const firstName = (saved && saved.first_name) ? saved.first_name : "Muhammed Ali";
            try { localStorage.removeItem(PROFILE_STORAGE_KEY); } catch (_) {}
            currentUserProfile = null;
            const pill = document.getElementById("activeUserPill");
            if (pill) { pill.style.display = "none"; pill.innerText = ""; }
            maybeShowNameEntryPanel();
            const fnInp = document.getElementById("entryFirstName");
            const lnInp = document.getElementById("entryLastName");
            const errEl = document.getElementById("entryErrorMsg");
            if (errEl) errEl.innerText = "";
            if (fnInp) fnInp.value = firstName;
            if (lnInp) {
                lnInp.value = "";
                setTimeout(() => { try { lnInp.focus(); } catch (_) {} }, 100);
            }
            syncNameEntryBtn();
        }

        function submitNameEntry() {
            const fnInp = document.getElementById("entryFirstName");
            const lnInp = document.getElementById("entryLastName");
            const errEl = document.getElementById("entryErrorMsg");
            const first_name = (fnInp?.value || "").trim();
            const last_name = (lnInp?.value || "").trim();

            if (!first_name || !last_name) {
                if (errEl) errEl.innerText = "Lütfen adını ve soyadını yaz.";
                syncNameEntryBtn();
                return;
            }
            if (errEl) errEl.innerText = "";
            submittingNameEntry = true;
            syncNameEntryBtn();

            apiFetch("/onboard_user", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ first_name, last_name, client_uid: CLIENT_UID })
            })
            .then(r => r.json())
            .then(data => {
                submittingNameEntry = false;
                syncNameEntryBtn();
                if (!data || !data.success || !data.profile) {
                    if (errEl) errEl.innerText = (data && data.error) || "Giriş yapılamadı.";
                    return;
                }
                saveUserProfileLocal(data.profile);
                const backdrop = document.getElementById("nameEntryPanelBackdrop");
                if (backdrop) backdrop.style.display = "none";
                ensureChatInputReady(true);
            })
            .catch(() => {
                submittingNameEntry = false;
                syncNameEntryBtn();
                if (errEl) errEl.innerText = "Bağlantı hatası oluştu.";
            });
        }

        function extractVideoFrameToBase64(file, onDone) {
            const url = URL.createObjectURL(file);
            const vid = document.createElement("video");
            vid.preload = "metadata";
            vid.muted = true;
            vid.playsInline = true;
            vid.src = url;
            vid.onloadeddata = () => {
                vid.currentTime = Math.min(1.0, (vid.duration || 1) * 0.25);
            };
            vid.onseeked = () => {
                try {
                    const c = document.createElement("canvas");
                    c.width = Math.min(640, vid.videoWidth || 480);
                    c.height = Math.min(640, vid.videoHeight || 360);
                    const ctx = c.getContext("2d");
                    ctx.drawImage(vid, 0, 0, c.width, c.height);
                    const dataUrl = c.toDataURL("image/jpeg", 0.8);
                    URL.revokeObjectURL(url);
                    onDone(dataUrl);
                } catch (_) {
                    URL.revokeObjectURL(url);
                    onDone(null);
                }
            };
            vid.onerror = () => {
                URL.revokeObjectURL(url);
                onDone(null);
            };
        }

        function renderChatMediaPreview() {
            const area = document.getElementById("chatImagePreviewArea");
            const thumbs = document.getElementById("chatPreviewThumbs");
            const summary = document.getElementById("chatPreviewSummary");
            if (!area || !thumbs || !summary) return;
            const list = selectedChatBase64Image ? [selectedChatBase64Image, ...selectedExtraChatImages] : selectedExtraChatImages.slice();
            if (!list.length) {
                area.style.display = "none";
                thumbs.innerHTML = "";
                return;
            }
            summary.innerText = list.length > 1
                ? `${list.length} görsel/kare hazır. İstersen 'Bunu oyuna ekle' yazabilirsin.`
                : "Seçilen görsel/video karesi hazır. İstersen 'Bunu oyuna ekle' yazabilirsin.";
            thumbs.innerHTML = "";
            list.forEach(src => {
                const img = document.createElement("img");
                img.src = src;
                img.className = "multi-preview-thumb";
                thumbs.appendChild(img);
            });
            area.style.display = "block";
        }

        function handleChatMediaSelect(event) {
            const files = Array.from(event.target.files || []);
            if (!files.length) return;
            let processed = 0;
            const collected = [];
            files.slice(0, 4).forEach(file => {
                if (file.type && file.type.startsWith("video/")) {
                    extractVideoFrameToBase64(file, (frameDataUrl) => {
                        if (frameDataUrl) collected.push(frameDataUrl);
                        processed++;
                        if (processed === Math.min(files.length, 4) && collected.length) {
                            selectedChatBase64Image = collected[0];
                            selectedExtraChatImages = collected.slice(1);
                            renderChatMediaPreview();
                        }
                    });
                } else {
                    const reader = new FileReader();
                    reader.onload = function(e) {
                        if (e.target && e.target.result) collected.push(e.target.result);
                        processed++;
                        if (processed === Math.min(files.length, 4) && collected.length) {
                            selectedChatBase64Image = collected[0];
                            selectedExtraChatImages = collected.slice(1);
                            renderChatMediaPreview();
                        }
                    };
                    reader.readAsDataURL(file);
                }
            });
        }

        function handleRobotModalMedia(event) {
            const file = event.target.files[0];
            if (!file) return;
            if (file.type && file.type.startsWith("video/")) {
                extractVideoFrameToBase64(file, (frameDataUrl) => {
                    if (!frameDataUrl) return;
                    selectedRobotBase64Image = frameDataUrl;
                    document.getElementById("robotModalImg").src = selectedRobotBase64Image;
                    document.getElementById("robotModalImgPreview").style.display = "block";
                });
                return;
            }
            const reader = new FileReader();
            reader.onload = function(e) {
                selectedRobotBase64Image = e.target.result;
                document.getElementById("robotModalImg").src = selectedRobotBase64Image;
                document.getElementById("robotModalImgPreview").style.display = "block";
            };
            reader.readAsDataURL(file);
        }

        const LOCAL_CHATS_STORE_KEY = "ma_ai_local_chats_v1_" + CLIENT_UID;
        const LOCAL_ACTIVE_CHAT_KEY = "ma_ai_active_chat_v1_" + CLIENT_UID;
        const LOCAL_KNOWLEDGE_KEY = "ma_ai_custom_knowledge_v1_" + CLIENT_UID;

        let customKnowledgeList = [];
        let selectedKnowledgeIndex = -1;

        function readLocalKnowledge() {
            try {
                const raw = localStorage.getItem(LOCAL_KNOWLEDGE_KEY);
                const arr = raw ? JSON.parse(raw) : [];
                return Array.isArray(arr) ? arr.filter(x => typeof x === "string" && x.trim()) : [];
            } catch (_) { return []; }
        }
        function writeLocalKnowledge(arr) {
            try { localStorage.setItem(LOCAL_KNOWLEDGE_KEY, JSON.stringify(Array.isArray(arr) ? arr : [])); } catch (_) {}
        }
        function renderKnowledgeUI(statusText = "") {
            const listBox = document.getElementById("knowledgeListBox");
            const statusBox = document.getElementById("knowledgeStatusMsg");
            if (statusBox && statusText !== undefined) statusBox.innerText = statusText;
            if (!listBox) return;
            listBox.innerHTML = "";
            if (!customKnowledgeList.length) {
                listBox.innerHTML = "<div style='opacity:0.8;'>Henüz eklenmiş özel bilgi yok.</div>";
                return;
            }
            customKnowledgeList.forEach((item, idx) => {
                const div = document.createElement("div");
                div.className = "knowledge-chip" + (idx === selectedKnowledgeIndex ? " selected-chip" : "");
                div.innerText = "• " + item;
                div.onclick = () => {
                    selectedKnowledgeIndex = (selectedKnowledgeIndex === idx) ? -1 : idx;
                    renderKnowledgeUI();
                };
                listBox.appendChild(div);
            });
        }
        function loadKnowledgeList() {
            customKnowledgeList = readLocalKnowledge();
            if (selectedKnowledgeIndex >= customKnowledgeList.length) selectedKnowledgeIndex = -1;
            renderKnowledgeUI();
            apiFetch("/get_knowledge").then(r => r.json()).then(data => {
                if (data && Array.isArray(data.items) && data.items.length > 0) {
                    customKnowledgeList = data.items;
                    writeLocalKnowledge(customKnowledgeList);
                    renderKnowledgeUI();
                }
            }).catch(() => {});
        }
        function addKnowledgeItem() {
            const inp = document.getElementById("newKnowledgeInput");
            if (!inp) return;
            const val = inp.value.trim();
            if (!val) { renderKnowledgeUI("Önce eklenecek bir şey yaz."); return; }
            customKnowledgeList.push(val);
            selectedKnowledgeIndex = customKnowledgeList.length - 1;
            writeLocalKnowledge(customKnowledgeList);
            inp.value = "";
            renderKnowledgeUI("Yapay zekaya eklendi.");
            apiFetch("/add_knowledge", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ text: val, client_uid: CLIENT_UID })
            }).catch(() => {});
        }
        function removeKnowledgeItem() {
            const inp = document.getElementById("newKnowledgeInput");
            const typedText = inp ? inp.value.trim() : "";
            if (!customKnowledgeList.length) { renderKnowledgeUI("Kaldırılacak bilgi yok."); return; }
            let targetIdx = (selectedKnowledgeIndex >= 0 && selectedKnowledgeIndex < customKnowledgeList.length)
                ? selectedKnowledgeIndex
                : (typedText ? customKnowledgeList.findIndex(x => x.toLowerCase().includes(typedText.toLowerCase())) : customKnowledgeList.length - 1);
            if (targetIdx < 0) { renderKnowledgeUI("Eşleşen bilgi bulunamadı."); return; }
            customKnowledgeList.splice(targetIdx, 1);
            selectedKnowledgeIndex = -1;
            writeLocalKnowledge(customKnowledgeList);
            if (inp) inp.value = "";
            renderKnowledgeUI("Bilgi kaldırıldı.");
            apiFetch("/remove_knowledge", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ index: targetIdx, text: typedText, client_uid: CLIENT_UID })
            }).catch(() => {});
        }

        function readLocalChatsMap() {
            try {
                const raw = localStorage.getItem(LOCAL_CHATS_STORE_KEY);
                const parsed = raw ? JSON.parse(raw) : {};
                return (parsed && typeof parsed === "object") ? parsed : {};
            } catch (_) { return {}; }
        }
        function writeLocalChatsMap(mapObj) {
            try { localStorage.setItem(LOCAL_CHATS_STORE_KEY, JSON.stringify(mapObj || {})); } catch (_) {}
        }
        function saveChatToLocalStore(fileName, title, messagesList, savedImgsList, pinnedVal = null) {
            if (!fileName) return;
            const mapObj = readLocalChatsMap();
            const prev = mapObj[fileName] || {};
            const finalPinned = (pinnedVal === null || pinnedVal === undefined) ? Boolean(prev.pinned) : Boolean(pinnedVal);
            mapObj[fileName] = {
                file: fileName,
                title: title || prev.title || "Yeni Sohbet",
                pinned: finalPinned,
                updated_at: Date.now(),
                messages: Array.isArray(messagesList) ? messagesList : (prev.messages || []),
                saved_images: Array.isArray(savedImgsList) ? savedImgsList : (prev.saved_images || [])
            };
            writeLocalChatsMap(mapObj);
            try { localStorage.setItem(LOCAL_ACTIVE_CHAT_KEY, fileName); } catch (_) {}
        }
        function sortChatsPinnedFirst(items) {
            return (Array.isArray(items) ? items.slice() : []).sort((a, b) => {
                const pinDiff = (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0);
                if (pinDiff !== 0) return pinDiff;
                return (b.updated_at || 0) - (a.updated_at || 0);
            });
        }
        function buildChatsListFromLocal() {
            const mapObj = readLocalChatsMap();
            const list = Object.values(mapObj)
                .filter(item => item && item.file)
                .map(item => ({
                    file: item.file,
                    title: item.title || "Yeni Sohbet",
                    pinned: Boolean(item.pinned),
                    updated_at: item.updated_at || 0,
                    image_count: Array.isArray(item.saved_images) ? item.saved_images.length : 0
                }));
            return sortChatsPinnedFirst(list);
        }
        function syncLocalChatsToServerIfNeeded(serverItems) {
            const localMap = readLocalChatsMap();
            const serverSet = new Set((serverItems || []).map(x => x.file));
            Object.keys(localMap).forEach(fname => {
                const rec = localMap[fname];
                if (!rec || !Array.isArray(rec.messages) || !rec.messages.length) return;
                if (!serverSet.has(fname)) {
                    apiFetch("/sync_chat", {
                        method: "POST",
                        headers: {"Content-Type": "application/json"},
                        body: JSON.stringify({
                            chat_file: fname,
                            title: rec.title || "Yeni Sohbet",
                            pinned: Boolean(rec.pinned),
                            messages: rec.messages,
                            saved_images: rec.saved_images || [],
                            client_uid: CLIENT_UID
                        })
                    }).catch(() => {});
                }
            });
        }
        function apiFetch(url, options = {}) {
            const sep = url.includes("?") ? "&" : "?";
            const finalUrl = url + sep + "client_uid=" + encodeURIComponent(CLIENT_UID);
            const headers = Object.assign({}, options.headers || {}, { "X-Client-Id": CLIENT_UID });
            return fetch(finalUrl, Object.assign({}, options, { headers, credentials: "same-origin" }));
        }

        function syncViewportForKeyboard() {
            const vv = window.visualViewport;
            if (!vv) return;
            const lostHeight = Math.max(0, window.innerHeight - vv.height - vv.offsetTop);
            document.documentElement.style.setProperty("--kb-inset", lostHeight > 0 ? Math.round(lostHeight) + "px" : "0px");
            if (lostHeight > 90) document.body.classList.add("keyboard-open");
            else document.body.classList.remove("keyboard-open");
        }
        if (window.visualViewport) {
            window.visualViewport.addEventListener("resize", syncViewportForKeyboard);
            window.visualViewport.addEventListener("scroll", syncViewportForKeyboard);
        }

        function openUrlInput() {
            const inp = document.getElementById("urlInput");
            if (!inp) return;
            let raw = inp.value.trim();
            if (!raw) return;
            let targetUrl = raw;
            if (raw.toLowerCase() === "youtube" || raw.toLowerCase() === "yt") targetUrl = "[https://www.youtube.com](https://www.youtube.com)";
            else if (!/^https?:\/\//i.test(raw)) targetUrl = raw.includes(".") ? ("https://" + raw) : ("[https://www.google.com/search?q=](https://www.google.com/search?q=)" + encodeURIComponent(raw));
            window.open(targetUrl, "_blank", "noopener,noreferrer");
        }

        function isFullscreenActive() { return !!(document.fullscreenElement || document.webkitFullscreenElement); }
        function updateFullscreenButtonLabel() {
            const btn = document.getElementById("fullscreenBtn");
            if (btn) btn.innerText = isFullscreenActive() ? "🗗 Küçült" : "⛶ Tam";
        }
        function toggleFullscreenMode() {
            const root = document.documentElement;
            if (!isFullscreenActive()) {
                const req = root.requestFullscreen || root.webkitRequestFullscreen;
                if (req) { const p = req.call(root); if (p && p.catch) p.catch(() => window.scrollTo(0, 1)); }
                else window.scrollTo(0, 1);
            } else {
                const ext = document.exitFullscreen || document.webkitExitFullscreen;
                if (ext) { const p = ext.call(document); if (p && p.catch) p.catch(() => {}); }
            }
            setTimeout(updateFullscreenButtonLabel, 150);
        }

        window.__CODE_SNIPPETS__ = [];
        let activeRunnerLang = "html";
        let lastRunnerErrorText = "";
        let activeBlobUrl = null;
        let isCodeRunnerOpen = false;
        let isRunnerFullscreen = false;

        function ensureChatInputReady(focusIt = false) {
            const input = document.getElementById("userInput");
            if (!input) return null;
            input.disabled = false;
            input.readOnly = false;
            if (focusIt && !isCodeRunnerOpen) {
                try { input.focus({ preventScroll: true }); } catch (_) { try { input.focus(); } catch (_) {} }
            }
            return input;
        }
        function registerCodeSnippet(lang, code) {
            const idx = window.__CODE_SNIPPETS__.length;
            window.__CODE_SNIPPETS__.push({ lang: lang || "html", code: code || "" });
            return idx;
        }
        function copyCodeSnippet(idx, btnEl) {
            const item = window.__CODE_SNIPPETS__[idx];
            if (!item) return;
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(item.code).catch(() => {});
            }
            if (btnEl) {
                const old = btnEl.innerText;
                btnEl.innerText = "✓ Kopyalandı";
                setTimeout(() => { btnEl.innerText = old; }, 1200);
            }
        }
        function downloadCodeSnippet(idx) {
            const item = window.__CODE_SNIPPETS__[idx];
            if (!item) return;
            const ext = (item.lang || "").toLowerCase().includes("py") ? "py" : ((item.lang || "").toLowerCase().includes("js") ? "js" : "html");
            const blob = new Blob([item.code || ""], { type: "text/plain;charset=utf-8" });
            const url = URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.href = url;
            a.download = `muhammed_ali_kod.${ext}`;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            setTimeout(() => URL.revokeObjectURL(url), 1000);
        }
        function appendRunnerErrorLine(msg) {
            lastRunnerErrorText = msg;
            const out = document.getElementById("runnerConsoleOutput");
            if (!out) return;
            out.style.display = "block";
            out.innerText = (out.innerText ? out.innerText + "\n" : "") + msg;
        }
        window.addEventListener("message", (ev) => {
            if (ev && ev.data && ev.data.__runnerErr) {
                appendRunnerErrorLine("Hata: " + ev.data.__runnerErr);
            }
        });
        function toggleRunnerFullscreen() {
            isRunnerFullscreen = !isRunnerFullscreen;
            const panel = document.getElementById("codeRunnerPanelBox");
            const btn = document.getElementById("btnRunnerFullscreen");
            if (panel) panel.classList.toggle("runner-fullscreen", isRunnerFullscreen);
            if (btn) btn.innerText = isRunnerFullscreen ? "🗗 Küçült" : "⛶ Tam Ekran";
        }
        function focusRunnerIframe() {
            const frame = document.getElementById("runnerPreviewFrame");
            if (!frame || frame.style.display === "none") return;
            try { frame.focus({ preventScroll: true }); if (frame.contentWindow) frame.contentWindow.focus(); } catch (_) {}
        }
        function openCodeRunner(idx) {
            const item = window.__CODE_SNIPPETS__[idx];
            if (!item) return;
            activeRunnerLang = (item.lang || "html").toLowerCase();
            lastRunnerErrorText = "";
            isRunnerFullscreen = false;
            document.getElementById("codeRunnerPanelBox")?.classList.remove("runner-fullscreen");
            const fsBtn = document.getElementById("btnRunnerFullscreen");
            if (fsBtn) fsBtn.innerText = "⛶ Tam Ekran";
            const cons = document.getElementById("runnerConsoleOutput");
            if (cons) { cons.style.display = "none"; cons.innerText = ""; }
            document.getElementById("runnerTitle").innerText = "▶️ Kod Oynatıcı (" + (item.lang || "kod") + ")";
            document.getElementById("runnerCodeEditor").value = item.code;
            document.getElementById("codeRunnerModal").style.display = "flex";
            isCodeRunnerOpen = true;
            executeRunnerCode();
            setTimeout(focusRunnerIframe, 80);
        }
        function closeCodeRunner() {
            isCodeRunnerOpen = false;
            isRunnerFullscreen = false;
            document.getElementById("codeRunnerPanelBox")?.classList.remove("runner-fullscreen");
            document.getElementById("codeRunnerModal").style.display = "none";
            const frame = document.getElementById("runnerPreviewFrame");
            if (frame) { frame.removeAttribute("src"); frame.srcdoc = ""; }
            if (activeBlobUrl) { try { URL.revokeObjectURL(activeBlobUrl); } catch (_) {} activeBlobUrl = null; }
            ensureChatInputReady(false);
        }
        function loadIntoFrame(frame, htmlString) {
            if (activeBlobUrl) { try { URL.revokeObjectURL(activeBlobUrl); } catch (_) {} activeBlobUrl = null; }
            try {
                const blob = new Blob([htmlString], { type: "text/html;charset=utf-8" });
                activeBlobUrl = URL.createObjectURL(blob);
                frame.removeAttribute("srcdoc");
                frame.src = activeBlobUrl;
            } catch (_) {
                frame.removeAttribute("src");
                frame.srcdoc = htmlString;
            }
        }
        function executeRunnerCode() {
            const code = document.getElementById("runnerCodeEditor").value || "";
            const frame = document.getElementById("runnerPreviewFrame");
            const cons = document.getElementById("runnerConsoleOutput");
            if (cons) { cons.style.display = "none"; cons.innerText = ""; }
            lastRunnerErrorText = "";
            if (!code.trim()) return;
            frame.style.display = "block";
            const errHook = `<script>window.onerror=function(m,u,l){parent.postMessage({__runnerErr:(m||'')+(l?' (satır '+l+')':'')},'*');};window.addEventListener('unhandledrejection',function(e){parent.postMessage({__runnerErr:String(e.reason||'Promise hatası')},'*');});<\/script>`;
            let doc = code;
            if (!/<html[\s>]/i.test(doc)) {
                doc = `<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">${errHook}</head><body style="margin:0;background:#111;color:#fff;">${doc}</body></html>`;
            } else if (/<head[\s>]/i.test(doc)) {
                doc = doc.replace(/<head([^>]*)>/i, `<head$1>${errHook}`);
            } else {
                doc = errHook + doc;
            }
            loadIntoFrame(frame, doc);
            setTimeout(focusRunnerIframe, 80);
        }
        function fixRunnerCodeWithAI() {
            const currentCode = document.getElementById("runnerCodeEditor").value || "";
            if (!currentCode.trim()) return;
            const errPart = lastRunnerErrorText ? `Yakalanan hata: ${lastRunnerErrorText}\n` : "";
            const inp = ensureChatInputReady(true);
            closeCodeRunner();
            if (inp) inp.value = `${errPart}Bu koddaki hatayı bul ve düzeltilmiş tam kodu ver:\n\`\`\`${activeRunnerLang}\n${currentCode}\n\`\`\``;
            sendMsg(false);
        }
        function sendRunnerCodeToChat() {
            const currentCode = document.getElementById("runnerCodeEditor").value || "";
            if (!currentCode.trim()) return;
            closeCodeRunner();
            openTab("chatTab", document.querySelector(".nav-tabs .tab-btn"));
            const inp = ensureChatInputReady(true);
            if (inp) inp.value = "Bunu oyuna ekle ve geliştir:\n```" + activeRunnerLang + "\n" + currentCode + "\n```";
            sendMsg(false);
        }

        let chatHistory = [], savedImages = [], currentChatFile = null, currentChatTitle = "Yeni Sohbet", currentChatPinned = false, chatsMeta = [];
        let facingMode = "user", videoStream = null, isCodingMode = false, isRobotActive = true;
        let typingInterval = null, selectedChatBase64Image = null, selectedExtraChatImages = [], selectedRobotBase64Image = null;
        let robotPosX = 12, robotPosY = Math.max(80, window.innerHeight - 190), walkDirection = 1, walkTimer = null, matrixInterval = null, introAutoTimer = null;
        let isDraggingRobot = false, dragMoved = false, dragOffsetX = 0, dragOffsetY = 0;

        function clampRobotToViewport() {
            const robotElem = document.getElementById("miniRobotContainer");
            if (!robotElem || robotElem.style.display === "none") return;
            const maxX = Math.max(8, window.innerWidth - (robotElem.offsetWidth || 170) - 8);
            const maxY = Math.max(60, window.innerHeight - (robotElem.offsetHeight || 155) - 8);
            robotPosX = Math.max(8, Math.min(robotPosX, maxX));
            robotPosY = Math.max(60, Math.min(robotPosY, maxY));
            robotElem.style.left = robotPosX + "px";
            robotElem.style.top = robotPosY + "px";
            robotElem.style.bottom = "auto";
            robotElem.style.right = "auto";
        }

        function moveRobotStep(dx, dy) {
            const robotElem = document.getElementById("miniRobotContainer");
            if (!robotElem) return;
            if (robotElem.style.display === "none") {
                isRobotActive = true;
                robotElem.style.display = "flex";
                syncRobotShortcutUI();
            }
            robotPosX += dx;
            robotPosY += dy;
            robotElem.classList.add("walking");
            clampRobotToViewport();
            speakSlowlyAndType(pickRobotQuote("move"));
            setTimeout(() => robotElem.classList.remove("walking"), 320);
        }

        function setupRobotDrag() {
            const robotElem = document.getElementById("miniRobotContainer");
            if (!robotElem) return;

            function onPointerDown(e) {
                if (e.target && e.target.closest("button")) return;
                const pt = e.touches && e.touches[0] ? e.touches[0] : e;
                isDraggingRobot = true;
                dragMoved = false;
                const rect = robotElem.getBoundingClientRect();
                robotPosX = rect.left;
                robotPosY = rect.top;
                dragOffsetX = pt.clientX - rect.left;
                dragOffsetY = pt.clientY - rect.top;
                robotElem.classList.add("dragging");
            }

            function onPointerMove(e) {
                if (!isDraggingRobot) return;
                const pt = e.touches && e.touches[0] ? e.touches[0] : e;
                const nx = pt.clientX - dragOffsetX;
                const ny = pt.clientY - dragOffsetY;
                if (Math.abs(nx - robotPosX) > 4 || Math.abs(ny - robotPosY) > 4) {
                    dragMoved = true;
                }
                robotPosX = nx;
                robotPosY = ny;
                clampRobotToViewport();
                if (e.cancelable) e.preventDefault();
            }

            function onPointerUp() {
                if (!isDraggingRobot) return;
                isDraggingRobot = false;
                robotElem.classList.remove("dragging");
                if (!dragMoved) {
                    openRobotModal();
                }
            }

            robotElem.addEventListener("mousedown", onPointerDown);
            window.addEventListener("mousemove", onPointerMove);
            window.addEventListener("mouseup", onPointerUp);

            robotElem.addEventListener("touchstart", onPointerDown, { passive: true });
            window.addEventListener("touchmove", onPointerMove, { passive: false });
            window.addEventListener("touchend", onPointerUp);
        }

        window.addEventListener("DOMContentLoaded", () => {
            persistClientUid(CLIENT_UID);
            try { const lastActive = localStorage.getItem(LOCAL_ACTIVE_CHAT_KEY); if (lastActive) currentChatFile = lastActive; } catch (_) {}
            ensureChatInputReady(false);
            syncRobotShortcutUI();
            syncMusicButtonsUI();
            syncDrawerExtraMenuUI();
            setupRobotDrag();
            updateFullscreenButtonLabel();
            syncViewportForKeyboard();
            loadKnowledgeList();
            loadChatList(true);
            maybeShowNameEntryPanel();
            playIntroSequence();
        });

        function syncRobotShortcutUI() {
            const shortcutBtn = document.getElementById("tabRobotShortcut");
            if (!shortcutBtn) return;
            shortcutBtn.classList.toggle("off", !isRobotActive);
            shortcutBtn.innerText = isRobotActive ? "🤖 Bot" : "🤖 Aç";
        }
        function summonRobotFromShortcut() {
            const robot = document.getElementById("miniRobotContainer");
            const drawerBtn = document.getElementById("robotToggleBtn");
            if (!isRobotActive) {
                isRobotActive = true;
                if (robot) { robot.style.display = "flex"; clampRobotToViewport(); }
                if (drawerBtn) drawerBtn.innerText = "🤖 LED Robot Aktif";
                syncRobotShortcutUI();
                startRobotRoaming();
                speakSlowlyAndType(pickRobotQuote("summon"));
            } else {
                if (robot && robot.style.display === "none") { robot.style.display = "flex"; clampRobotToViewport(); }
                speakSlowlyAndType(pickRobotQuote("summon"));
            }
        }
        function startMatrixRain() {
            const canvas = document.getElementById("matrixRainCanvas");
            const ctx = canvas.getContext("2d");
            canvas.width = window.innerWidth; canvas.height = window.innerHeight;
            const fontSize = 16, columns = Math.floor(canvas.width / fontSize), drops = Array(columns).fill(1);
            if (matrixInterval) clearInterval(matrixInterval);
            matrixInterval = setInterval(() => {
                if (!isCodingMode) return;
                ctx.fillStyle = "rgba(5, 17, 8, 0.14)";
                ctx.fillRect(0, 0, canvas.width, canvas.height);
                ctx.fillStyle = "#00ff66";
                ctx.font = fontSize + "px monospace";
                for (let i = 0; i < drops.length; i++) {
                    ctx.fillText(Math.random() > 0.5 ? "1" : "0", i * fontSize, drops[i] * fontSize);
                    if (drops[i] * fontSize > canvas.height && Math.random() > 0.975) drops[i] = 0;
                    drops[i]++;
                }
            }, 45);
        }
        function stopMatrixRain() { if (matrixInterval) { clearInterval(matrixInterval); matrixInterval = null; } }
        function toggleCodingMode() {
            isCodingMode = !isCodingMode;
            const btn = document.getElementById("codeModeBtn");
            document.body.classList.toggle("coding-mode", isCodingMode);
            btn.innerText = isCodingMode ? "💻 Kodlama Modu: Açık" : "💻 Kodlama Modu: Kapalı";
            if (isCodingMode) {
                triggerCodingModeShockAnimation();
                startMatrixRain();
                if (isRobotActive) speakSlowlyAndType(pickRobotQuote("codingOn"));
            } else {
                stopMatrixRain();
                if (isRobotActive) speakSlowlyAndType(pickRobotQuote("codingOff"));
            }
        }
        function updateChatHeaderUI() {
            const pinPrefix = currentChatPinned ? "📌 " : "";
            document.getElementById("currentChatTitleLabel").innerText = "Sohbet: " + pinPrefix + currentChatTitle;
            document.getElementById("savedImgCountLabel").innerText = "📷 " + savedImages.length + " görsel";
            const pinBtn = document.getElementById("btnPinCurrentChat");
            if (pinBtn) {
                pinBtn.classList.toggle("pinned-active", Boolean(currentChatPinned));
                pinBtn.innerText = currentChatPinned ? "📍 Sabitli" : "📌 Sabitle";
            }
            ensureChatInputReady(false);
        }
        function togglePinSpecificChat(targetFile) {
            if (!targetFile) return;
            const existingMeta = chatsMeta.find(it => it.file === targetFile);
            const localRec = readLocalChatsMap()[targetFile];
            const currentFlag = (targetFile === currentChatFile)
                ? Boolean(currentChatPinned)
                : Boolean(existingMeta ? existingMeta.pinned : (localRec ? localRec.pinned : false));
            const nextPinned = !currentFlag;

            if (targetFile === currentChatFile) {
                currentChatPinned = nextPinned;
                updateChatHeaderUI();
                saveChatToLocalStore(targetFile, currentChatTitle, chatHistory, savedImages, nextPinned);
            } else {
                saveChatToLocalStore(
                    targetFile,
                    (existingMeta && existingMeta.title) || (localRec && localRec.title) || "Yeni Sohbet",
                    (localRec && localRec.messages) || [],
                    (localRec && localRec.saved_images) || [],
                    nextPinned
                );
            }

            chatsMeta = sortChatsPinnedFirst(
                chatsMeta.map(it => it.file === targetFile ? Object.assign({}, it, { pinned: nextPinned, updated_at: Date.now() }) : it)
            );
            applyChatsSelectAndAutoOpen(chatsMeta, false);
            renderDrawerChats();

            apiFetch("/pin_chat", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ chat_file: targetFile, pinned: nextPinned, client_uid: CLIENT_UID })
            }).catch(() => {});
        }
        function togglePinCurrentChat() {
            if (!currentChatFile) {
                const fname = `chat_${Date.now().toString(36)}.json`;
                currentChatFile = fname;
                currentChatTitle = "Yeni Sohbet";
                currentChatPinned = true;
                saveChatToLocalStore(fname, currentChatTitle, chatHistory, savedImages, true);
                chatsMeta = sortChatsPinnedFirst([
                    { file: fname, title: currentChatTitle, pinned: true, updated_at: Date.now(), image_count: savedImages.length },
                    ...chatsMeta
                ]);
                applyChatsSelectAndAutoOpen(chatsMeta, false);
                updateChatHeaderUI();
                renderDrawerChats();
                apiFetch("/pin_chat", {
                    method: "POST",
                    headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({ chat_file: fname, pinned: true, client_uid: CLIENT_UID })
                }).catch(() => {});
                return;
            }
            togglePinSpecificChat(currentChatFile);
        }
        function copyCurrentChatText() {
            if (!chatHistory || !chatHistory.length) return;
            const lines = chatHistory.map(m => `${m.sender === "user" ? "Sen" : "MUHAMMED ALİ AI"}: ${String(m.text || "").replace(/<br>/g, "\n")}`);
            const textOut = lines.join("\n\n");
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(textOut).catch(() => {});
            }
            speakSlowlyAndType("Sohbet kopyalandı.");
        }
        function deleteSpecificChat(targetFile) {
            if (!targetFile) return;
            const localMap = readLocalChatsMap();
            if (localMap[targetFile]) {
                delete localMap[targetFile];
                writeLocalChatsMap(localMap);
            }
            chatsMeta = chatsMeta.filter(it => it.file !== targetFile);
            if (currentChatFile === targetFile) {
                currentChatFile = chatsMeta.length ? chatsMeta[0].file : null;
                currentChatTitle = chatsMeta.length ? chatsMeta[0].title : "Yeni Sohbet";
                currentChatPinned = chatsMeta.length ? Boolean(chatsMeta[0].pinned) : false;
                chatHistory = [];
                savedImages = [];
                updateChatHeaderUI();
                renderChat();
            }
            applyChatsSelectAndAutoOpen(chatsMeta, false);
            renderDrawerChats();
            apiFetch("/delete_chat", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ chat_file: targetFile, client_uid: CLIENT_UID })
            }).catch(() => {});
        }
        function openChatsDrawer() {
            loadKnowledgeList();
            loadChatList(false);
            renderDrawerChats();
            syncDrawerExtraMenuUI();
            document.getElementById("chatsDrawerModal").style.display = "flex";
        }
        function closeChatsDrawer() {
            document.getElementById("chatsDrawerModal").style.display = "none";
            ensureChatInputReady(false);
        }
        function renderDrawerChats() {
            const box = document.getElementById("drawerChatsList");
            const q = (document.getElementById("chatSearchInput")?.value || "").trim().toLowerCase();
            box.innerHTML = "";
            const sorted = sortChatsPinnedFirst(chatsMeta);
            const filtered = q
                ? sorted.filter(it => (it.title || "").toLowerCase().includes(q) || (it.file || "").toLowerCase().includes(q))
                : sorted;
            if (!filtered.length) {
                box.innerHTML = "<div style='color:#aaa; font-size:13px;'>Eşleşen sohbet yok.</div>";
                return;
            }
            filtered.forEach(item => {
                const isPinned = Boolean(item.pinned);
                const div = document.createElement("div");
                div.className = "chat-list-item" + (isPinned ? " pinned-chat" : "") + (item.file === currentChatFile ? " active-chat" : "");
                const titleDiv = document.createElement("div");
                titleDiv.className = "chat-list-title";
                titleDiv.innerText = (isPinned ? "📌 " : "") + (item.title || "Yeni Sohbet");
                titleDiv.onclick = () => { loadChat(item.file); closeChatsDrawer(); };

                const btnsWrap = document.createElement("div");
                btnsWrap.className = "chat-item-btns";

                const pinBtn = document.createElement("button");
                pinBtn.type = "button";
                pinBtn.className = "btn-chat-item-pin" + (isPinned ? " is-pinned" : "");
                pinBtn.title = isPinned ? "Sabitlemeyi Kaldır" : "Sohbeti Sabitle";
                pinBtn.innerText = isPinned ? "📍" : "📌";
                pinBtn.onclick = (e) => {
                    e.stopPropagation();
                    togglePinSpecificChat(item.file);
                };

                const renameBtn = document.createElement("button");
                renameBtn.type = "button";
                renameBtn.className = "btn-chat-item-rename";
                renameBtn.innerText = "✏️";
                renameBtn.onclick = (e) => {
                    e.stopPropagation();
                    renameSpecificChat(item.file, item.title || "Yeni Sohbet");
                };

                const delBtn = document.createElement("button");
                delBtn.type = "button";
                delBtn.className = "btn-chat-item-del";
                delBtn.innerText = "🗑️";
                delBtn.onclick = (e) => {
                    e.stopPropagation();
                    deleteSpecificChat(item.file);
                };

                btnsWrap.appendChild(pinBtn);
                btnsWrap.appendChild(renameBtn);
                btnsWrap.appendChild(delBtn);
                div.appendChild(titleDiv);
                div.appendChild(btnsWrap);
                box.appendChild(div);
            });
        }
        function renameSpecificChat(targetFile, fallbackTitle = "Yeni Sohbet") {
            if (!targetFile) return;
            const nextTitle = prompt("Sohbete yeni ad ver:", fallbackTitle);
            if (!nextTitle || !nextTitle.trim()) return;
            const cleanTitle = nextTitle.trim().slice(0, 45);
            const existingMeta = chatsMeta.find(it => it.file === targetFile);
            const pinFlag = (targetFile === currentChatFile) ? Boolean(currentChatPinned) : Boolean(existingMeta && existingMeta.pinned);

            if (targetFile === currentChatFile) {
                currentChatTitle = cleanTitle;
                updateChatHeaderUI();
                saveChatToLocalStore(targetFile, cleanTitle, chatHistory, savedImages, pinFlag);
            } else {
                const localMap = readLocalChatsMap();
                if (localMap[targetFile]) {
                    localMap[targetFile].title = cleanTitle;
                    writeLocalChatsMap(localMap);
                }
            }
            chatsMeta = sortChatsPinnedFirst(
                chatsMeta.map(it => it.file === targetFile ? Object.assign({}, it, { title: cleanTitle }) : it)
            );
            applyChatsSelectAndAutoOpen(chatsMeta, false);
            renderDrawerChats();

            apiFetch("/rename_chat", {
                method: "POST", headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ chat_file: targetFile, title: cleanTitle, pinned: pinFlag, client_uid: CLIENT_UID })
            }).catch(() => {});
        }
        function renameCurrentChat() {
            if (!currentChatFile) {
                newChat();
                setTimeout(() => {
                    if (currentChatFile) renameSpecificChat(currentChatFile, currentChatTitle);
                }, 150);
                return;
            }
            renameSpecificChat(currentChatFile, currentChatTitle || "");
        }

        function setRobotMood(mood) {
            let color = "#00ffcc";
            if (mood === "thinking") color = "#d633ff";
            if (mood === "speaking") color = "#ffcc00";
            if (mood === "happy") color = "#00ff66";
            if (mood === "surprised") color = "#ff66cc";
            document.documentElement.style.setProperty("--current-led", color);

            const robot = document.getElementById("miniRobotContainer");
            if (robot) {
                robot.classList.remove("mood-happy", "mood-thinking", "mood-surprised");
                if (mood === "happy") robot.classList.add("mood-happy");
                else if (mood === "thinking") robot.classList.add("mood-thinking");
                else if (mood === "surprised") robot.classList.add("mood-surprised");
            }
        }

        function triggerRobotWave() {
            const robot = document.getElementById("miniRobotContainer");
            if (!robot) return;
            if (robot.style.display === "none") {
                isRobotActive = true;
                robot.style.display = "flex";
                clampRobotToViewport();
                syncRobotShortcutUI();
            }
            robot.classList.remove("waving");
            void robot.offsetWidth;
            robot.classList.add("waving");
            setRobotMood("happy");
            speakSlowlyAndType("Merhaba! 👋");
            setTimeout(() => {
                robot.classList.remove("waving");
                setRobotMood("normal");
            }, 1850);
        }

        function triggerRobotJump() {
            const robot = document.getElementById("miniRobotContainer");
            if (!robot) return;
            if (robot.style.display === "none") {
                isRobotActive = true;
                robot.style.display = "flex";
                clampRobotToViewport();
                syncRobotShortcutUI();
            }
            robot.classList.remove("jumping");
            void robot.offsetWidth;
            robot.classList.add("jumping");
            setRobotMood("surprised");
            speakSlowlyAndType("Hop! Zıpladım! 🚀");
            setTimeout(() => {
                robot.classList.remove("jumping");
                setRobotMood("normal");
            }, 800);
        }

        function playIntroSequence() {
            const robotWrapper = document.getElementById("introRobotWrapper");
            const bubble = document.getElementById("introBubble");
            setRobotMood("speaking");
            setTimeout(() => { if (robotWrapper) robotWrapper.classList.add("arrived"); }, 150);
            if (bubble) bubble.textContent = "Merhaba! Yapay zekayı hazırlıyorum.";
            if (introAutoTimer) clearTimeout(introAutoTimer);
            introAutoTimer = setTimeout(() => launchMainApp(), 2200);
        }
        function triggerManualLaunch() {
            if (introAutoTimer) clearTimeout(introAutoTimer);
            launchMainApp();
        }
        function launchMainApp() {
            if (introAutoTimer) clearTimeout(introAutoTimer);
            const overlay = document.getElementById("introOverlay");
            if (overlay) overlay.style.display = "none";
            ensureChatInputReady(false);
            setRobotMood("normal");
            syncRobotShortcutUI();
            const robotElem = document.getElementById("miniRobotContainer");
            if (robotElem && isRobotActive && !document.body.classList.contains("keyboard-open")) {
                robotElem.style.display = "flex";
                clampRobotToViewport();
                startRobotRoaming();
            }
            maybeShowNameEntryPanel();
        }
        function startRobotRoaming() {
            const robotElem = document.getElementById("miniRobotContainer");
            if (walkTimer) clearInterval(walkTimer);
            walkTimer = setInterval(() => {
                if (!isRobotActive || isDraggingRobot || isRobotDancing || !robotElem || document.body.classList.contains("keyboard-open")) return;
                if (Math.random() < 0.05) walkDirection *= -1;
                const maxX = Math.max(8, window.innerWidth - robotElem.offsetWidth - 8);
                robotPosX += walkDirection * 2;
                if (robotPosX >= maxX) { robotPosX = maxX; walkDirection = -1; }
                else if (robotPosX <= 8) { robotPosX = 8; walkDirection = 1; }
                clampRobotToViewport();
            }, 110);
        }
        function clearChatImage() {
            selectedChatBase64Image = null;
            selectedExtraChatImages = [];
            document.getElementById("chatFileInput").value = "";
            renderChatMediaPreview();
        }
        function setRobotThinking(thinking, imageUrl = null) {
            const robot = document.getElementById("miniRobotContainer");
            const heldPhoto = document.getElementById("robotHeldPhoto");
            const heldImg = document.getElementById("robotHeldImg");
            if (!robot) return;
            setRobotMood(thinking ? "thinking" : "normal");
            robot.classList.toggle("thinking", !!thinking);
            if (heldPhoto) heldPhoto.style.display = (thinking && imageUrl) ? "block" : "none";
            if (thinking && imageUrl && heldImg) heldImg.src = imageUrl;
        }
        function speakSlowlyAndType(text) {
            if (isRobotDancing) return;
            const cleanText = String(text || "").replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
            const elem = document.getElementById("robotBubble");
            const robot = document.getElementById("miniRobotContainer");
            if (typingInterval) clearTimeout(typingInterval);
            if (robot) robot.classList.add("talking");
            document.documentElement.style.setProperty("--current-led", "#ffcc00");
            if (elem) elem.textContent = cleanText.slice(0, 120) || "Buradayım.";
            const talkMs = Math.min(4500, Math.max(1800, cleanText.length * 45));
            typingInterval = setTimeout(() => {
                if (robot) robot.classList.remove("talking");
                setRobotMood("normal");
            }, talkMs);
        }
        function toggleMiniRobot() {
            isRobotActive = !isRobotActive;
            if (!isRobotActive) stopRobotDanceAndSong();
            const robot = document.getElementById("miniRobotContainer");
            const btn = document.getElementById("robotToggleBtn");
            syncRobotShortcutUI();
            if (robot) robot.style.display = isRobotActive ? "flex" : "none";
            if (btn) btn.innerText = isRobotActive ? "🤖 LED Robot Aktif" : "🤖 LED Robot Kapalı";
        }
        function openRobotModal() { document.getElementById("robotModal").style.display = "flex"; }
        function closeRobotModal() {
            document.getElementById("robotModal").style.display = "none";
            selectedRobotBase64Image = null;
            document.getElementById("robotModalImgPreview").style.display = "none";
            document.getElementById("robotFileInput").value = "";
            document.getElementById("robotModalInput").value = "";
        }
        function sendRobotModalMsg() {
            const promptText = document.getElementById("robotModalInput").value.trim();
            const sentImage = selectedRobotBase64Image;
            if (!promptText && !sentImage) return;
            closeRobotModal();
            openTab("chatTab", document.querySelector(".nav-tabs .tab-btn"));
            selectedChatBase64Image = sentImage;
            document.getElementById("userInput").value = promptText || "Bunu oyuna ekle.";
            sendMsg(false);
        }
        function openTab(tabId, btn) {
            document.querySelectorAll(".tab-content").forEach(t => t.classList.remove("active"));
            document.querySelectorAll(".nav-tabs .tab-btn:not(.robot-shortcut-btn)").forEach(b => b.classList.remove("active"));
            document.getElementById(tabId).classList.add("active");
            if (btn) btn.classList.add("active");
            if (tabId === "galleryTab") loadGallery();
            if (tabId === "chatTab") ensureChatInputReady(false);
        }
        function applyChatsSelectAndAutoOpen(listItems, autoOpenLatest) {
            chatsMeta = sortChatsPinnedFirst(Array.isArray(listItems) ? listItems : []);
            const s = document.getElementById("chatSelect");
            s.innerHTML = '<option value="">Sohbet Seç...</option>';
            chatsMeta.forEach(f => {
                const selected = (f.file === currentChatFile) ? "selected" : "";
                const prefix = f.pinned ? "📌 " : "";
                s.innerHTML += `<option value="${escapeHtml(f.file)}" ${selected}>${escapeHtml(prefix + f.title)}</option>`;
            });
            if (autoOpenLatest && chatsMeta.length > 0) {
                const targetFile = (currentChatFile && chatsMeta.some(x => x.file === currentChatFile)) ? currentChatFile : chatsMeta[0].file;
                currentChatFile = targetFile;
                s.value = targetFile;
                loadChat(targetFile, true);
            }
        }
        function loadChatList(autoOpenLatest = false) {
            const localList = buildChatsListFromLocal();
            if (localList.length > 0) applyChatsSelectAndAutoOpen(localList, autoOpenLatest);
            apiFetch("/get_chats").then(r => r.json()).then(items => {
                const serverList = Array.isArray(items) ? items : [];
                syncLocalChatsToServerIfNeeded(serverList);
                const mergedMap = new Map();
                serverList.forEach(it => mergedMap.set(it.file, it));
                localList.forEach(it => {
                    const prev = mergedMap.get(it.file);
                    if (!prev) {
                        mergedMap.set(it.file, it);
                    } else {
                        mergedMap.set(it.file, Object.assign({}, prev, {
                            pinned: Boolean(prev.pinned || it.pinned),
                            updated_at: Math.max(prev.updated_at || 0, it.updated_at || 0)
                        }));
                    }
                });
                const merged = sortChatsPinnedFirst(Array.from(mergedMap.values()));
                if (merged.length > 0) applyChatsSelectAndAutoOpen(merged, autoOpenLatest && !localList.length);
            }).catch(() => {});
        }
        function loadChat(filename, silent = false) {
            if (!filename) return;
            currentChatFile = filename;
            try { localStorage.setItem(LOCAL_ACTIVE_CHAT_KEY, filename); } catch (_) {}
            const localRec = readLocalChatsMap()[filename];
            if (localRec) {
                currentChatTitle = localRec.title || filename;
                currentChatPinned = Boolean(localRec.pinned);
                if (Array.isArray(localRec.messages) && localRec.messages.length) {
                    chatHistory = localRec.messages.slice();
                    savedImages = Array.isArray(localRec.saved_images) ? localRec.saved_images.slice() : [];
                }
                updateChatHeaderUI();
                renderChat();
            }
            apiFetch("/get_chat/" + encodeURIComponent(filename)).then(r => r.json()).then(data => {
                const srvMsgs = Array.isArray(data.messages) ? data.messages : [];
                currentChatPinned = Boolean(data.pinned !== undefined ? data.pinned : (localRec ? localRec.pinned : false));
                if (srvMsgs.length > 0) {
                    chatHistory = srvMsgs;
                    savedImages = Array.isArray(data.saved_images) ? data.saved_images : [];
                    currentChatTitle = data.title || filename;
                    saveChatToLocalStore(currentChatFile, currentChatTitle, chatHistory, savedImages, currentChatPinned);
                }
                updateChatHeaderUI();
                renderChat();
            }).catch(() => {});
        }
        function escapeHtml(str) {
            return String(str || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
        }
        function formatBotText(raw) {
            const text = String(raw || "");
            const codeRegex = /```([a-zA-Z0-9_-]*)\s*\n([\s\S]*?)```/g;
            let result = "", lastIndex = 0, match;
            while ((match = codeRegex.exec(text)) !== null) {
                result += escapeHtml(text.slice(lastIndex, match.index)).replace(/\n/g, "<br>");
                const lang = (match[1] || "html").trim();
                const codeBody = match[2].replace(/\n$/, "");
                const snipIdx = registerCodeSnippet(lang, codeBody);
                result += `<div class="code-block-wrap"><div class="code-block-header"><span>${escapeHtml(lang)}</span><div class="code-btn-group"><button type="button" class="btn-copy-code" onclick="copyCodeSnippet(${snipIdx}, this)">📋 Kopyala</button><button type="button" class="btn-dl-code" onclick="downloadCodeSnippet(${snipIdx})">💾 İndir</button><button type="button" class="btn-play-code" onclick="openCodeRunner(${snipIdx})">▶️ Oynat</button></div></div><pre><code>${escapeHtml(codeBody)}</code></pre></div>`;
                lastIndex = codeRegex.lastIndex;
            }
            result += escapeHtml(text.slice(lastIndex)).replace(/\n/g, "<br>");
            return result;
        }
        function appendUserBubble(container, textVal, imgUrl = null, audioSrc = null) {
            const div = document.createElement("div");
            div.className = "msg-user";
            div.innerHTML = `<b>Sen: </b><span>${escapeHtml(textVal || "")}</span>`;
            if (imgUrl) {
                div.innerHTML += `<br><img src="${imgUrl}" style="max-width:180px;border-radius:10px;margin-top:6px;">`;
            }
            if (audioSrc) {
                div.innerHTML += `<br><audio controls src="${audioSrc}" style="max-width:220px;margin-top:6px;"></audio>`;
            }
            container.appendChild(div);
        }
        function appendBotBubble(container, textVal, replyId = null, durationText = null) {
            const div = document.createElement("div");
            div.className = "msg-bot";
            const id = replyId || ("msg-" + Date.now() + "-" + Math.random().toString(36).slice(2, 6));
            div.innerHTML = `<b>MUHAMMED ALİ AI: </b><span id="${id}">${formatBotText(textVal)}</span>`;
            if (durationText) {
                div.innerHTML += `<span class="timer-badge">${escapeHtml(durationText)}</span>`;
            }
            div.innerHTML += `<div class="audio-controls"><button type="button" class="btn-audio" onclick="speakTextById('${id}')">🔊 Oku</button><button type="button" class="btn-audio" onclick="stopSpeech()">⏹️ Durdur</button><button type="button" class="btn-audio" onclick="copyTextById('${id}')">📋 Kopyala</button><button type="button" class="btn-audio" onclick="regenerateLastBotResponse()">🔄 Tekrarla</button></div>`;
            container.appendChild(div);
        }
        function renderChat() {
            const chat = document.getElementById("chatbox");
            chat.innerHTML = "";
            chatHistory.forEach(h => {
                if (h.sender === "user") appendUserBubble(chat, h.text, h.image_url || null, null);
                else {
                    const durLabel = (typeof h.duration === "number") ? `⏱️ ${h.duration}s` : (h.duration ? `⏱️ ${h.duration}` : null);
                    appendBotBubble(chat, h.text, null, durLabel);
                }
            });
            chat.scrollTop = chat.scrollHeight;
            ensureChatInputReady(false);
        }
        function startVoice(targetInputId) {
            const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
            if (!Speech) return;
            const rec = new Speech();
            rec.lang = "tr-TR";
            rec.start();
            rec.onresult = e => { document.getElementById(targetInputId).value = e.results[0][0].transcript; };
        }
        function startVoiceAndSendCam() {
            const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
            if (!Speech) return;
            const rec = new Speech();
            rec.lang = "tr-TR";
            rec.onresult = e => { document.getElementById("camInput").value = e.results[0][0].transcript; sendCamMsg(false); };
            rec.start();
        }
        function sendMsg(isDirectImage = false) {
            const input = ensureChatInputReady(false);
            if (!input) return;
            const msg = isDirectImage ? "" : input.value.trim();
            const lowMsg = msg.toLowerCase();
            if (lowMsg.includes("selam") || lowMsg.includes("merhaba")) triggerRobotWave();
            if (lowMsg.includes("zıpla") || lowMsg.includes("zipla")) triggerRobotJump();

            const sentImage = selectedChatBase64Image;
            const extraImgs = selectedExtraChatImages.slice();
            const sentAudioName = selectedAudioFile ? selectedAudioFile.name : "";
            const sentAudioSrc = selectedAudioObjectUrl || null;
            if (!msg && !sentImage && !extraImgs.length && !sentAudioName) return;
            input.value = "";
            clearChatImage();
            clearSelectedAudio();

            const chat = document.getElementById("chatbox");
            const displayUserText = msg || (sentAudioName ? `[Ses: ${sentAudioName}]` : "[Görsel Gönderildi]");
            appendUserBubble(chat, displayUserText, sentImage || null, sentAudioSrc);

            const loadingId = "load-" + Date.now();
            const loadDiv = document.createElement("div");
            loadDiv.className = "msg-bot";
            loadDiv.id = loadingId;
            loadDiv.innerHTML = `Yazıyor... ⏳`;
            chat.appendChild(loadDiv);
            chat.scrollTop = chat.scrollHeight;
            setRobotThinking(true, sentImage);
            const reqStart = performance.now();

            apiFetch("/chat", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({
                    message: msg, chat_file: currentChatFile, coding_mode: isCodingMode,
                    response_mode: currentResponseMode, audio_name: sentAudioName,
                    image: sentImage, extra_images: extraImgs, user_profile: currentUserProfile, client_uid: CLIENT_UID
                })
            })
            .then(res => res.json())
            .then(data => {
                setRobotThinking(false);
                const reply = data.response;
                const secVal = (typeof data.duration === "number")
                    ? data.duration
                    : Number(((performance.now() - reqStart) / 1000).toFixed(1));
                const durText = `⏱️ ${secVal}s`;

                if (data.chat_file) currentChatFile = data.chat_file;
                if (data.title) currentChatTitle = data.title;
                if (typeof data.pinned === "boolean") currentChatPinned = data.pinned;
                if (Array.isArray(data.saved_images)) savedImages = data.saved_images;
                updateChatHeaderUI();

                chatHistory.push({sender: "user", text: displayUserText, image_url: data.saved_image_url || null});
                chatHistory.push({sender: "bot", text: reply, duration: secVal});
                if (currentChatFile) saveChatToLocalStore(currentChatFile, currentChatTitle, chatHistory, savedImages, currentChatPinned);

                const loadingElem = document.getElementById(loadingId);
                const tempHolder = document.createElement("div");
                appendBotBubble(tempHolder, reply, null, durText);
                if (loadingElem && tempHolder.firstChild) loadingElem.replaceWith(tempHolder.firstChild);
                chat.scrollTop = chat.scrollHeight;
                if (isRobotActive) speakSlowlyAndType(reply);
                loadChatList(false);
            })
            .catch(() => {
                setRobotThinking(false);
                const le = document.getElementById(loadingId);
                if (le) le.innerText = "Buradayım.";
            });
        }
        function captureCamToGalleryAndChat() {
            const video = document.getElementById("webcam");
            if (!videoStream || !video.videoWidth || !video.videoHeight) {
                document.getElementById("camStatus").innerText = "Önce kamerayı aç.";
                return;
            }
            const canvas = document.getElementById("camCanvas");
            canvas.width = video.videoWidth;
            canvas.height = video.videoHeight;
            canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
            const dataUrl = canvas.toDataURL("image/jpeg", 0.85);
            selectedChatBase64Image = dataUrl;
            renderChatMediaPreview();

            fetch(dataUrl).then(r => r.blob()).then(blob => {
                const fd = new FormData();
                fd.append("file", blob, `cam_${Date.now()}.jpg`);
                return apiFetch("/upload", { method: "POST", body: fd });
            }).then(r => r.json()).then(data => {
                if (data && data.success) {
                    if (data.url && !savedImages.includes(data.url)) {
                        savedImages.push(data.url);
                        updateChatHeaderUI();
                    }
                    document.getElementById("camStatus").innerText = "Kare galeriye ve sohbete eklendi.";
                }
            }).catch(() => {});
        }
        function sendCamMsg(isDirect) {
            const input = document.getElementById("camInput");
            const msg = isDirect ? "" : input.value.trim();
            input.value = "";
            document.getElementById("camStatus").innerText = "Kameraya bakıyorum... ⏳";

            let imageData = null;
            const video = document.getElementById("webcam");
            if (videoStream && video.videoWidth > 0 && video.videoHeight > 0) {
                const canvas = document.getElementById("camCanvas");
                canvas.width = video.videoWidth; canvas.height = video.videoHeight;
                canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
                imageData = canvas.toDataURL("image/jpeg", 0.8);
            }
            apiFetch("/chat", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ message: msg, image: imageData, coding_mode: isCodingMode, response_mode: currentResponseMode, user_profile: currentUserProfile, client_uid: CLIENT_UID })
            })
            .then(res => res.json())
            .then(data => {
                document.getElementById("camStatus").innerHTML = "<b>MUHAMMED ALİ AI:</b> " + formatBotText(data.response);
                document.getElementById("camAudioControls").style.display = "flex";
            });
        }
        function newChat() {
            chatHistory = []; savedImages = []; currentChatFile = null; currentChatTitle = "Yeni Sohbet"; currentChatPinned = false;
            clearChatImage(); clearSelectedAudio(); updateChatHeaderUI();
            apiFetch("/new_chat", { method: "POST" }).then(r => r.json()).then(data => {
                if (data && data.chat_file) {
                    currentChatFile = data.chat_file;
                    currentChatTitle = data.title || "Yeni Sohbet";
                    currentChatPinned = Boolean(data.pinned);
                    saveChatToLocalStore(currentChatFile, currentChatTitle, [], [], currentChatPinned);
                    updateChatHeaderUI();
                    loadChatList(false);
                }
            }).catch(() => {});
            document.getElementById("chatbox").innerHTML = "<div class='msg-bot'>Yeni sohbet açıldı.</div>";
        }
        function startCam() {
            stopCam();
            navigator.mediaDevices.getUserMedia({ video: { facingMode: facingMode } })
                .then(stream => { videoStream = stream; document.getElementById("webcam").srcObject = stream; });
        }
        function switchCam() { facingMode = (facingMode === "user") ? "environment" : "user"; startCam(); }
        function stopCam() {
            if (videoStream) { videoStream.getTracks().forEach(t => t.stop()); videoStream = null; }
        }
        function uploadImage() {
            const fileInput = document.getElementById("fileInput");
            if (!fileInput.files.length) return;
            const files = Array.from(fileInput.files);
            Promise.all(files.map(f => {
                const fd = new FormData();
                fd.append("file", f);
                return apiFetch("/upload", { method: "POST", body: fd }).then(r => r.json());
            })).then(() => loadGallery());
        }
        function loadGallery() {
            apiFetch("/get_gallery").then(r => r.json()).then(files => {
                const grid = document.getElementById("galleryGrid");
                grid.innerHTML = "";
                files.forEach(f => {
                    grid.innerHTML += `<div class="gallery-card"><img src="/uploads/${f}?client_uid=${encodeURIComponent(CLIENT_UID)}"><a class="btn-dl" href="/uploads/${f}?client_uid=${encodeURIComponent(CLIENT_UID)}" download>📥 İndir</a></div>`;
                });
            });
        }
    </script>
</body>
</html>
"""

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
