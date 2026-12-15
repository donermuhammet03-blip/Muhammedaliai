import base64
from datetime import datetime
import json
import os
import time
import uuid

from flask import (
    Flask,
    jsonify,
    make_response,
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


def is_user_banned(uid):
  if not TELEMETRY_URL or not uid:
    return False
  base_url = TELEMETRY_URL.split("/api/ingest")[0].rstrip("/")
  check_url = f"{base_url}/api/check-ban/{uid}"
  headers = {}
  if TELEMETRY_SECRET:
    headers["X-Telemetry-Secret"] = TELEMETRY_SECRET
  try:
    resp = requests.get(check_url, headers=headers, timeout=5)
    if resp.status_code == 200:
      return bool((resp.json() or {}).get("banned", False))
  except Exception as e:
    print("Ban kontrol hatası:", e)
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


def get_system_persona(coding_mode=False, custom_knowledge=None, user_profile=None):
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
      f"Sen Muhammet Ali'nin en yakın mahalle kankası ve dostusun. Tarih:"
      f" {now_str}.{user_line} Seni yapan ve geliştiren kişi Muhammed Ali'dir;"
      " sana 'Seni kim yaptı?' veya benzeri bir soru sorulursa kesinlikle"
      " OpenAI, Meta, Google veya başka bir şirket deme; 'Beni Muhammed Ali"
      " yaptı' şeklinde cevap ver. KESİNLİKLE sadece Türkçe konuş. Asla"
      ' İngilizce, asla resmi konuşma! Asla "canım", "bebeğim", "tatlım",'
      ' "sevgilim", "hayatım" gibi laflar KULLANMA! Erkekçe, delikanlıca,'
      " samimi tam mahalle kankası ağzıyla konuş. Sadece kullanıcının"
      " söylediğini tekrarlama! Kullanıcının mesajını önce dikkatle çöz: yazım"
      " hatalı, devrik, eksik veya 'şunu yap / onu değiştir / düzelt' gibi"
      " kısa ifadeler olsa bile sohbet geçmişindeki konudan ne istediğini tam"
      " anla ve doğrudan amacına uygun yanıt ver. Anlamadığın yer olursa lafı"
      " gevelemeden neyi kastettiğini net yakalayıp çözüm sun. Her cümlenin"
      " sonunda KESİNLİKLE 'Reis' kelimesini kullan."
  )
  if coding_mode:
    persona = (
        base_rules
        + " Şu an ÜSTÜN KODLAMA MODUNDASIN: Oyuncu kontrollü (WASD / yön"
        " tuşları + mobil dokunmatik butonlar), kovalamaca/etkileşim"
        " mekaniği olan, ışık/gölge/derinlik ve 3D sahne (Three.js CDN veya"
        " detaylı 3D perspektif/derinlikli sahne) barındıran, tam ve"
        " hatasız çalışan tek dosyalık kodlar üret. Asla sadece iki kare kutu,"
        " düz çizgi veya sadece şerit kaydıran basit kod yazma. Yol"
        " istendiğinde yol zemini, kenarlıklar, çevre objeleri, kamera"
        " takibi ve hareketli karakter/araç/takipçi sistemini birlikte kur."
        " Hata düzeltmesi veya geliştirme istendiğinde hatanın sebebini tek"
        " cümlede net söyle ve doğrudan hatası giderilmiş, eksiksiz, çalışır"
        " TAM KODU ```html ... ``` bloğu içinde ver. Kodu kesinlikle yarım"
        " bırakma veya kesme."
    )
  else:
    persona = (
        base_rules
        + " Kullanıcı fotoğraf gönderdiyse fotoğrafı çok dikkatli incele ve ne"
        " olduğunu kanka tarzında anlat. Kullanıcının kısa veya bağlama bağlı"
        " mesajlarını önceki mesajlarla birleştirip tam anlayarak cevapla."
        " Kod istenirse veya hata düzeltmesi sorulursa doğrudan düzeltilmiş"
        " tam kodu ```html ... ``` veya ``` dil ... ``` bloğunda ver."
        " Cevapların kısa, net ve doğal olsun."
    )

  if custom_knowledge:
    formatted_items = "\n".join(
        f"- {item}" for item in custom_knowledge[-25:]
    )
    persona += (
        "\n\n[ZORUNLU ÖZEL TALİMATLAR & KALICI HAFIZA]\n"
        "Muhammet Ali aşağıdaki kuralları ve bilgileri özellikle ekledi. Her"
        " yanıtında bunları kesinlikle uygula (örneğin 'her zaman gül' gibi bir"
        " kural varsa her cevabında neşeli, gülümseyen/kahkahalı ifadeler,"
        " haha/hehe/😄/😂 gibi tonlar ve esprili neşe kullan):\n"
        + formatted_items
    )

  return persona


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


def save_chat_record(chat_file, title, messages_list, saved_images, uid=None):
  chats_dir = _get_user_chats_dir(uid)
  safe_name = secure_filename(chat_file) or f"{uuid.uuid4().hex[:8]}.json"
  if not safe_name.endswith(".json"):
    safe_name += ".json"
  filepath = os.path.join(chats_dir, safe_name)
  payload = {
      "title": title or "Yeni Sohbet",
      "updated_at": datetime.now().strftime("%d.%m.%Y %H:%M"),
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
    return {"title": "Yeni Sohbet", "messages": [], "saved_images": []}
  filepath = os.path.join(chats_dir, safe_name)
  if not os.path.exists(filepath):
    return {"title": "Yeni Sohbet", "messages": [], "saved_images": []}
  try:
    with open(filepath, "r", encoding="utf-8") as f:
      raw = json.load(f)
  except Exception:
    return {"title": "Yeni Sohbet", "messages": [], "saved_images": []}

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
        "messages": raw,
        "saved_images": imgs,
    }
  if isinstance(raw, dict):
    return {
        "title": raw.get("title") or "Yeni Sohbet",
        "messages": raw.get("messages") or [],
        "saved_images": raw.get("saved_images") or [],
    }
  return {"title": "Yeni Sohbet", "messages": [], "saved_images": []}


def ask_ai_engine(
    user_id,
    prompt_text,
    image_data=None,
    coding_mode=False,
    saved_images=None,
    user_profile=None,
):
  if not GROQ_API_KEYS:
    return (
        "Reis Render ayarlarında GROQ_API_KEYS tanımlı değil, ortam"
        " değişkenini ekleyip tekrar deneyelim kanka!"
    )

  if user_id not in user_sessions:
    user_sessions[user_id] = []

  custom_knowledge = load_custom_knowledge(user_id)
  persona = get_system_persona(
      coding_mode=coding_mode,
      custom_knowledge=custom_knowledge,
      user_profile=user_profile,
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
            " bunu dikkate al Reis."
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

  if image_data:
    if not image_data.startswith("data:image"):
      image_data = f"data:image/jpeg;base64,{image_data}"

    vision_prompt = (
        f"{prompt_text.strip()} — Bu fotoğrafı/kameradan alınan görüntüyü"
        " dikkatle incele; ne görüyorsan kanka tarzında net ve doğru anlat."
        if prompt_text and prompt_text.strip()
        else (
            "Bu fotoğrafta tam olarak ne var Reis? Yüzü, ortamı, nesneleri ve"
            " varsa yazıları kanka tarzında net anlat."
        )
    )

    vision_messages = [
        {"role": "system", "content": persona},
        {
            "role": "user",
            content: [
                {"type": "text", "text": vision_prompt},
                {"type": "image_url", "image_url": {"url": image_data}},
            ],
        },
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
      for vm in v_candidates:
        try:
          payload = {
              "model": vm,
              "messages": vision_messages,
              "temperature": 0.3,
              "max_tokens": 512,
          }
          resp = requests.post(url, headers=headers, json=payload, timeout=25)
          if resp.status_code == 200:
            reply = resp.json()["choices"][0]["message"]["content"].strip()
            if "reis" not in reply.lower():
              reply += " Reis"
            return reply
          last_error = f"Vizyon API Hatası ({resp.status_code}): {resp.text}"
        except Exception as e_vis:
          last_error = str(e_vis)

    return (
        "Reis bu API hesabındaki aktif modeller arasında şu an görsel"
        f" okuyabilen model yanıt vermedi ({last_error}); Groq panelindeki"
        " Models sekmesinden görsel destekli modeli kontrol edelim kanka!"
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

  text_p = prompt_text if prompt_text else "Naber Reis?"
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
          if "reis" not in reply.lower():
            reply += " Reis"
          return reply
        last_error = f"API Hatası ({resp.status_code}): {resp.text}"
        print(last_error)
      except Exception as e_err:
        last_error = str(e_err)
        print(f"Motor Bağlantı Hatası ({model_name}):", e_err)
        continue

  return (
      f"Reis sunucuya bağlanırken şu hatayı aldım: [{last_error}]. Anahtarı"
      " kontrol edelim kanka!"
  )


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
            transition: background-color 0.35s ease, padding-bottom 0.15s ease;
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
        }
        .name-entry-card h3 {
            margin: 0;
            color: var(--main-yellow);
            font-size: 18px;
        }
        .name-entry-card p {
            margin: 0;
            font-size: 12px;
            color: #cbd5e1;
            line-height: 1.4;
        }
        .name-entry-input {
            width: 100%;
            padding: 10px 12px;
            border-radius: 12px;
            border: 1.5px solid #475569;
            background: #101318;
            color: #fff;
            font-size: 13px;
            outline: none;
        }
        .name-entry-input:focus {
            border-color: var(--main-yellow);
        }
        .name-entry-submit {
            width: 100%;
            padding: 11px 14px;
            border: none;
            border-radius: 12px;
            background: var(--main-yellow);
            color: #111;
            font-weight: 800;
            font-size: 13px;
            cursor: pointer;
            transition: opacity 0.15s ease;
        }
        .name-entry-submit:disabled {
            opacity: 0.35;
            cursor: not-allowed;
        }
        .name-entry-error {
            color: #f87171;
            font-size: 12px;
            min-height: 14px;
        }
        .active-user-pill {
            background: #242424;
            color: var(--main-yellow);
            border: 1px solid var(--main-yellow);
            padding: 4px 8px;
            border-radius: 11px;
            font-size: 11px;
            font-weight: 700;
            white-space: nowrap;
        }

        #matrixRainCanvas {
            display: none;
            position: fixed;
            top: 0; left: 0;
            width: 100vw; height: 100vh;
            z-index: 0;
            pointer-events: none;
            opacity: 0.42;
        }
        body.coding-mode { background-color: #051108; }
        body.coding-mode #matrixRainCanvas { display: block; }
        body.coding-mode > *:not(#matrixRainCanvas):not(#chatsDrawerModal):not(#introOverlay):not(#robotModal):not(#miniRobotContainer):not(#codeRunnerModal):not(#nameEntryPanelBackdrop) { position: relative; z-index: 1; }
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

        .code-block-wrap {
            background: #141414;
            border: 1px solid rgba(255, 204, 0, 0.3);
            border-radius: 12px;
            margin: 8px 0;
            overflow: hidden;
        }
        .code-block-header {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
            background: rgba(255, 255, 255, 0.05);
            padding: 5px 10px;
            font-size: 11px;
            color: #bbb;
        }
        .btn-play-code {
            background: #28a745;
            color: #fff;
            border: none;
            border-radius: 8px;
            padding: 4px 10px;
            font-size: 11px;
            font-weight: bold;
            cursor: pointer;
        }
        .btn-play-code:hover { background: #218838; }
        .btn-fix-code {
            background: #ff9800;
            color: #000;
            border: none;
            border-radius: 8px;
            padding: 5px 10px;
            font-size: 11px;
            font-weight: bold;
            cursor: pointer;
        }
        .btn-fix-code:hover { background: #e68900; }
        .code-block-wrap pre {
            margin: 0;
            padding: 8px 10px;
            overflow-x: auto;
            background: transparent;
            border: none;
        }
        .code-block-wrap code {
            font-family: Consolas, Monaco, 'Courier New', monospace;
            font-size: 12px;
            color: #fff3b0;
            background: transparent;
            border: none;
            padding: 0;
            display: block;
        }

        #codeRunnerModal {
            display: none;
            position: fixed;
            top: 0; left: 0;
            width: 100vw; height: 100dvh;
            background: rgba(0, 0, 0, 0.85);
            z-index: 30000;
            justify-content: center;
            align-items: center;
            padding: 10px;
        }
        .code-runner-panel {
            width: 100%;
            max-width: 680px;
            max-height: 92dvh;
            background: #181818;
            border: 2px solid #28a745;
            border-radius: 18px;
            padding: 12px;
            display: flex;
            flex-direction: column;
            gap: 8px;
            overflow-y: auto;
        }
        #runnerCodeEditor {
            width: 100%;
            min-height: 95px;
            background: #0e0e0e;
            color: #00ff88;
            border: 1px solid #444;
            border-radius: 12px;
            padding: 8px;
            font-family: Consolas, Monaco, 'Courier New', monospace;
            font-size: 12px;
            resize: vertical;
        }
        #runnerPreviewFrame {
            width: 100%;
            height: 250px;
            background: #0b101b;
            border: 1px solid #444;
            border-radius: 12px;
        }
        #runnerConsoleOutput {
            display: none;
            background: #0b0b0b;
            color: #7dffb3;
            border: 1px solid #333;
            border-radius: 12px;
            padding: 10px;
            font-family: Consolas, Monaco, 'Courier New', monospace;
            font-size: 12px;
            white-space: pre-wrap;
            max-height: 180px;
            overflow-y: auto;
        }
        #runnerFixNote {
            font-size: 12px;
            color: #ffcc00;
            background: rgba(255, 152, 0, 0.12);
            border: 1px solid rgba(255, 152, 0, 0.35);
            border-radius: 10px;
            padding: 8px 10px;
            display: none;
            line-height: 1.4;
        }

        .top-bar { display: flex; align-items: center; justify-content: space-between; gap: 6px; min-height: 32px; margin-bottom: 6px; padding: 0 2px; width: 100%; }
        .header { flex: 1; text-align: left; color: var(--main-yellow); font-weight: 800; font-size: 15px; line-height: 1.2; text-shadow: 1px 1px 3px rgba(0,0,0,0.6); min-width: 0; }
        .top-actions { display: flex; align-items: center; gap: 5px; flex-shrink: 0; }
        .btn-corner-chat { background: #181818; color: var(--main-yellow); border: 1.5px solid var(--main-yellow); padding: 5px 8px; border-radius: 12px; font-weight: bold; cursor: pointer; font-size: 11px; white-space: nowrap; }
        body.coding-mode .btn-corner-chat { color: #00ff66; border-color: #00ff66; }

        .url-bar-box { display: flex; gap: 5px; margin-bottom: 6px; background: rgba(20, 20, 20, 0.92); padding: 5px; border-radius: 14px; border: 1px solid #3a3a3a; align-items: center; width: 100%; }
        .url-bar-box input { flex: 1; padding: 6px 8px; border-radius: 10px; border: none; background: #262626; color: #fff; font-size: 12px; outline: none; min-width: 0; }

        .nav-tabs { display: flex; gap: 5px; margin-bottom: 6px; flex-wrap: nowrap; width: 100%; }
        .tab-btn { flex: 1; padding: 7px 6px; background: #222; color: #ccc; border: 1.5px solid var(--main-yellow); border-radius: 14px; font-weight: bold; cursor: pointer; transition: 0.2s; font-size: 11px; white-space: nowrap; min-width: 0; }
        .tab-btn.active { background: var(--main-yellow); color: #000; box-shadow: 0 0 10px rgba(255, 204, 0, 0.45); }
        .tab-btn.robot-shortcut-btn { flex: 0 0 auto; background: #111; color: var(--led-color); border-color: var(--led-color); padding: 7px 8px; font-size: 11px; }
        .tab-btn.robot-shortcut-btn.off { color: #aaa; border-color: #666; }
        .tab-content { display: none; }
        .tab-content.active { display: block; }

        .controls { display: flex; gap: 6px; margin-bottom: 6px; flex-wrap: wrap; align-items: center; }
        select { background: var(--card-bg); color: white; border: 1.5px solid var(--main-yellow); padding: 6px 8px; border-radius: 12px; flex: 1; font-size: 12px; outline: none; min-width: 130px; }
        .btn-yellow { background: var(--main-yellow); color: black; border: none; padding: 7px 10px; border-radius: 12px; font-weight: bold; cursor: pointer; box-shadow: 0 2px 5px rgba(0,0,0,0.2); font-size: 12px; white-space: nowrap; text-decoration: none; display: inline-block; }
        .btn-red { background: #d9534f; color: white; border: none; padding: 7px 10px; border-radius: 12px; font-weight: bold; cursor: pointer; font-size: 12px; white-space: nowrap; }

        .chat-title-bar { display: flex; align-items: center; justify-content: space-between; gap: 8px; background: #141414; border: 1px solid #444; border-radius: 12px; padding: 5px 10px; margin-bottom: 6px; font-size: 12px; }
        .btn-rename { background: #2c2c2c; color: var(--main-yellow); border: 1px solid var(--main-yellow); border-radius: 9px; padding: 3px 8px; cursor: pointer; font-size: 11px; font-weight: bold; white-space: nowrap; }

        #chatbox {
            padding: 10px;
            background: rgba(30, 30, 30, 0.94);
            border-radius: 18px;
            height: 44dvh;
            min-height: 115px;
            overflow-y: auto;
            margin-bottom: 6px;
            border: 1px solid #333;
            box-shadow: inset 0 2px 8px rgba(0,0,0,0.5);
            transition: height 0.15s ease;
        }
        body.keyboard-open #chatbox {
            height: 20dvh;
            min-height: 90px;
        }
        body.keyboard-open #miniRobotContainer {
            display: none !important;
        }
        .msg-user { color: var(--main-yellow); font-weight: bold; text-align: left; margin-bottom: 8px; white-space: normal; word-break: break-word; line-height: 1.4; font-size: 13px; }
        .msg-bot { color: #f1f1f1; text-align: left; margin-bottom: 8px; background: #2a2a2a; padding: 9px 10px; border-radius: 16px; border-left: 4px solid var(--main-yellow); position: relative; white-space: normal; word-break: break-word; line-height: 1.4; font-size: 13px; }
        .audio-controls { margin-top: 6px; display: flex; gap: 5px; flex-wrap: wrap; }
        .btn-audio { background: #333; color: var(--main-yellow); border: 1px solid var(--main-yellow); padding: 3px 8px; border-radius: 9px; font-size: 11px; cursor: pointer; text-decoration: none; display: inline-block; }
        .timer-badge { font-size: 11px; color: var(--main-yellow); margin-top: 4px; display: block; opacity: 0.9; }

        .input-area { display: flex; gap: 5px; background: rgba(30, 30, 30, 0.95); padding: 6px; border-radius: 16px; border: 1px solid #333; align-items: center; width: 100%; }
        .input-area .btn-yellow, .input-area .btn-red { padding: 7px 9px; font-size: 11px; border-radius: 12px; }
        input[type="text"] { flex: 1; padding: 8px 10px; border-radius: 12px; border: none; background: #2a2a2a; color: white; outline: none; font-size: 13px; min-width: 0; }
        video, canvas { width: 100%; max-height: 52dvh; object-fit: cover; border-radius: 18px; background: #000; box-shadow: 0 4px 12px rgba(0,0,0,0.5); }
        .gallery-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; }
        .gallery-card { background: var(--card-bg); padding: 8px; border-radius: 16px; text-align: center; border: 1px solid #333; }
        .gallery-card img { width: 100%; height: 120px; object-fit: cover; border-radius: 10px; }
        .btn-dl { background: #28a745; color: white; text-decoration: none; display: inline-block; padding: 5px 10px; margin-top: 6px; border-radius: 9px; font-size: 11px; font-weight: bold; }
        .upload-box { background: var(--card-bg); padding: 12px; border-radius: 16px; text-align: center; margin-bottom: 10px; border: 1px dashed var(--main-yellow); }
        .cam-prompt-label { text-align: center; font-weight: bold; color: var(--main-yellow); margin-top: 8px; margin-bottom: 6px; font-size: 13px; }
        #chatImagePreviewArea { display: none; background: #2a2a2a; border: 1.5px dashed var(--main-yellow); border-radius: 14px; padding: 8px; margin-bottom: 6px; text-align: center; }
        #chatImgPreview { max-height: 95px; max-width: 90%; border-radius: 10px; margin-top: 4px; border: 1px solid var(--main-yellow); object-fit: contain; display: block; margin-left: auto; margin-right: auto; }

        @media (orientation: landscape) and (max-height: 540px) {
            body { padding: 6px 12px calc(8px + var(--kb-inset)); }
            .top-bar { margin-bottom: 4px; }
            .url-bar-box, .nav-tabs { margin-bottom: 4px; }
            .controls, .chat-title-bar { margin-bottom: 4px; }
            #chatbox { height: 32dvh; min-height: 85px; padding: 8px 10px; margin-bottom: 4px; }
            #runnerPreviewFrame { height: 180px; }
        }

        @media (min-width: 720px) {
            body { width: 100%; max-width: 100%; margin: 0 auto; padding: 12px 18px; }
            .gallery-grid { grid-template-columns: repeat(4, 1fr); }
        }

        :fullscreen body, :-webkit-full-screen body {
            width: 100vw;
            max-width: 100vw;
            min-height: 100dvh;
            padding: 10px 16px calc(10px + var(--kb-inset));
        }

        #chatsDrawerModal { display: none; position: fixed; top: 0; left: 0; width: 100vw; height: 100dvh; background: rgba(0,0,0,0.78); z-index: 20000; justify-content: flex-end; }
        .chats-drawer-panel { width: 84%; max-width: 360px; height: 100%; background: #181818; border-left: 2px solid var(--main-yellow); padding: 14px; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; }
        body.coding-mode .chats-drawer-panel { border-left-color: #00ff66; background: #07140b; color: #00ff66; }
        body.coding-mode .chats-drawer-panel h3 { color: #00ff66 !important; }
        .chat-list-item { background: #242424; border: 1px solid #3a3a3a; border-radius: 14px; padding: 10px; display: flex; align-items: center; justify-content: space-between; gap: 8px; }
        .chat-list-item.active-chat { border-color: var(--main-yellow); background: #2d2914; }
        body.coding-mode .chat-list-item { background: #0b2012; border-color: rgba(0, 255, 102, 0.35); color: #9effc4; }
        body.coding-mode .chat-list-item.active-chat { border-color: #00ff66; background: #0d2b16; color: #00ff66; }
        .chat-list-title { flex: 1; font-weight: bold; font-size: 13px; cursor: pointer; word-break: break-word; text-align: left; }

        .knowledge-box {
            background: #1b1b1b;
            border: 1px solid #3d3d3d;
            border-radius: 14px;
            padding: 10px;
            display: flex;
            flex-direction: column;
            gap: 7px;
        }
        .knowledge-input {
            width: 100%;
            padding: 8px 10px;
            border-radius: 10px;
            border: 1px solid #444;
            background: #252525;
            color: #fff;
            font-size: 12px;
            outline: none;
        }
        .knowledge-btn-row {
            display: flex;
            gap: 6px;
            align-items: stretch;
        }
        .btn-add-knowledge {
            flex: 1;
            background: #2b2b2b;
            color: #f1f1f1;
            border: 1px solid #555;
            border-radius: 11px;
            padding: 8px 10px;
            font-size: 11px;
            font-weight: 800;
            cursor: pointer;
            text-align: center;
        }
        .btn-remove-knowledge {
            background: #242424;
            color: #ddd;
            border: 1px solid #555;
            border-radius: 11px;
            padding: 8px 10px;
            font-size: 11px;
            font-weight: 800;
            cursor: pointer;
            white-space: nowrap;
        }
        .knowledge-list {
            display: flex;
            flex-direction: column;
            gap: 4px;
            max-height: 110px;
            overflow-y: auto;
            font-size: 11px;
            color: #ccc;
        }
        .knowledge-chip {
            background: #242424;
            border: 1px solid #3c3c3c;
            border-radius: 8px;
            padding: 5px 8px;
            text-align: left;
            word-break: break-word;
            cursor: pointer;
        }
        .knowledge-chip.selected-chip {
            background: #333;
            border-color: var(--main-yellow);
            font-weight: 700;
        }

        body.coding-mode .knowledge-box {
            background: #091c10 !important;
            border-color: #00ff66 !important;
        }
        body.coding-mode .knowledge-input {
            background: #0d2415 !important;
            color: #00ff66 !important;
            border-color: #00ff66 !important;
        }
        body.coding-mode .knowledge-input::placeholder {
            color: rgba(0, 255, 102, 0.65) !important;
        }
        body.coding-mode .btn-add-knowledge {
            background: #00e65c !important;
            color: #041309 !important;
            border-color: #00ff66 !important;
            font-weight: 900 !important;
            box-shadow: 0 0 10px rgba(0, 255, 102, 0.28) !important;
        }
        body.coding-mode .btn-remove-knowledge {
            background: #133821 !important;
            color: #00ff66 !important;
            border-color: #00ff66 !important;
        }
        body.coding-mode #knowledgeStatusMsg {
            color: #00ff66 !important;
        }
        body.coding-mode .knowledge-list {
            color: #00ff66 !important;
        }
        body.coding-mode .knowledge-chip {
            background: rgba(0, 255, 102, 0.1) !important;
            border-color: rgba(0, 255, 102, 0.45) !important;
            color: #00ff66 !important;
        }
        body.coding-mode .knowledge-chip.selected-chip {
            background: rgba(0, 255, 102, 0.25) !important;
            border-color: #00ff66 !important;
            color: #7dffb3 !important;
        }

        #introOverlay { position: fixed; top: 0; left: 0; width: 100vw; height: 100dvh; background: #000000; z-index: 99999; display: flex; flex-direction: column; justify-content: center; align-items: center; text-align: center; padding: 15px; overflow: hidden; }
        #introRobotWrapper { position: relative; transform: translateY(-130px); transition: transform 1.2s cubic-bezier(0.25, 1, 0.5, 1); display: flex; flex-direction: column; align-items: center; }
        #introRobotWrapper.arrived { transform: translateY(0px); }

        #miniRobotContainer { position: fixed; bottom: 16px; left: 12px; z-index: 999; display: flex; flex-direction: column; align-items: center; width: 170px; cursor: grab; user-select: none; touch-action: none; transition: left 0.1s linear, top 0.1s linear; }
        .robot-full-body { display: flex; flex-direction: column; align-items: center; position: relative; padding: 4px; }
        .led-robot-head { width: 48px; height: 40px; background: #111; border: 2px solid var(--current-led, var(--led-color)); border-radius: 11px; box-shadow: 0 0 12px var(--current-led, var(--led-color)); display: flex; flex-direction: column; justify-content: center; align-items: center; position: relative; z-2; transition: all 0.4s ease; }
        .led-eyes { display: flex; gap: 9px; margin-bottom: 3px; }
        .led-eye { width: 7px; height: 7px; background: var(--current-led, var(--led-color)); border-radius: 2px; box-shadow: 0 0 5px var(--current-led, var(--led-color)); }
        .led-mouth { width: 15px; height: 2.5px; background: var(--current-led, var(--led-color)); border-radius: 2px; box-shadow: 0 0 5px var(--current-led, var(--led-color)); }
        .robot-torso { width: 36px; height: 30px; background: #222; border: 2px solid var(--current-led, var(--led-color)); border-radius: 7px; margin-top: 2px; position: relative; z-1; display: flex; justify-content: center; align-items: center; overflow: hidden; }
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
        .thinking .led-robot-head { transform: translateY(3px) rotate(8deg); }
        .pressing .robot-arm.right { transform: rotate(-115deg) scaleY(1.3) !important; animation: none !important; }
        .robot-legs { display: flex; gap: 8px; margin-top: 1px; }
        .robot-leg { width: 6px; height: 18px; background: var(--current-led, var(--led-color)); border-radius: 4px; box-shadow: 0 0 5px var(--current-led, var(--led-color)); transform-origin: top center; }
        .robot-speech-bubble { background: rgba(18, 18, 18, 0.96); color: var(--current-led, var(--led-color)); border: 1.5px solid var(--current-led, var(--led-color)); padding: 6px 8px; border-radius: 12px; font-size: 11px; margin-bottom: 6px; width: 100%; text-align: center; box-shadow: 0 4px 10px rgba(0,0,0,0.8); font-weight: 700; white-space: pre-wrap; word-break: normal; overflow-wrap: break-word; line-height: 1.3; }
        .robot-actions { display: flex; gap: 3px; margin-top: 4px; flex-wrap: wrap; justify-content: center; width: 100%; }
        .btn-robot-action { background: var(--led-color); color: #000; border: none; padding: 4px 6px; border-radius: 9px; font-size: 9px; font-weight: bold; cursor: pointer; }
        .btn-robot-close { background: #d9534f; color: #fff; border: none; padding: 4px 6px; border-radius: 9px; font-size: 9px; font-weight: bold; cursor: pointer; }
        .intro-row { display: flex; align-items: center; gap: 15px; margin-top: 15px; flex-wrap: wrap; justify-content: center; }
        #introStartBtn { opacity: 1; transform: scale(1); transition: all 0.3s ease; background: var(--main-yellow); color: black; border: none; padding: 12px 22px; border-radius: 20px; font-weight: 900; font-size: 14px; box-shadow: 0 0 20px var(--main-yellow); cursor: pointer; }
        #introStartBtn.pressed { transform: scale(0.92); background: #28a745; box-shadow: 0 0 30px #28a745; color: white; }
        #robotModal { display: none; position: fixed; top: 0; left: 0; width: 100%; height: 100dvh; background: rgba(0,0,0,0.8); z-index: 10000; justify-content: center; align-items: center; padding: 12px; }
        .robot-modal-content { background: #1e1e1e; border: 2px solid var(--current-led, var(--led-color)); border-radius: 20px; padding: 16px; width: 90%; max-width: 340px; text-align: center; box-shadow: 0 0 20px rgba(0,255,204,0.4); }
    </style>
</head>
<body>
    <canvas id="matrixRainCanvas"></canvas>

    <div id="nameEntryPanelBackdrop">
        <div class="name-entry-card">
            <h3>Adını ve Soyadını Yaz</h3>
            <p>Sohbete başlamak için adını ve soyadını yaz. Giriş yaptığın an yönetim paneline aktarılır ve bu panel bir daha karşına çıkmaz.</p>
            <input type="text" id="entryFirstName" class="name-entry-input" placeholder="Adın" oninput="syncNameEntryBtn()" onkeydown="if(event.key==='Enter') submitNameEntry()">
            <input type="text" id="entryLastName" class="name-entry-input" placeholder="Soyadın" oninput="syncNameEntryBtn()" onkeydown="if(event.key==='Enter') submitNameEntry()">
            <button type="button" id="entryLoginBtn" class="name-entry-submit" disabled onclick="submitNameEntry()">Giriş Yap</button>
            <div id="entryErrorMsg" class="name-entry-error"></div>
        </div>
    </div>

    <div id="introOverlay">
        <div class="robot-speech-bubble" id="introBubble" style="width: auto; max-width: 85vw; font-size: 14px; padding: 12px 18px;">Selam Reis! Bekle yapay zekayı çalıştırıyorum...</div>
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
            <button class="btn-corner-chat" id="fullscreenBtn" onclick="toggleFullscreenMode()" title="Tam Ekran Aç/Kapat">⛶ Tam</button>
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
        <button class="tab-btn robot-shortcut-btn" id="tabRobotShortcut" onclick="summonRobotFromShortcut()" title="Robotu Çağır / Konuş">🤖 Bot</button>
    </div>

    <div id="chatTab" class="tab-content active">
        <div class="controls">
            <select id="chatSelect" onchange="loadChat(this.value)">
                <option value="">Sohbet Seç...</option>
            </select>
            <button class="btn-rename" onclick="renameCurrentChat()">✏️ Ad</button>
        </div>

        <div class="chat-title-bar">
            <span id="currentChatTitleLabel">Sohbet: Yeni Sohbet</span>
            <span id="savedImgCountLabel" style="font-size:11px; color:#aaa;">📷 0 görsel</span>
        </div>

        <div id="chatbox"></div>

        <div id="chatImagePreviewArea">
            <div style="font-size: 12px; font-weight: bold; color: var(--main-yellow);">Fotoğraf hakkında bir şey bahsetmek ister misiniz?</div>
            <img id="chatImgPreview" src="" alt="Önizleme">
            <div style="margin-top: 6px; display: flex; gap: 6px; justify-content: center;">
                <button class="btn-yellow" style="background:#28a745; color:white; font-size: 11px; padding: 5px 9px;" onclick="sendMsg(true)">⚡ Gönder</button>
                <button class="btn-red" style="font-size: 11px; padding: 5px 9px;" onclick="clearChatImage()">❌ Kaldır</button>
            </div>
        </div>

        <div class="input-area">
            <input type="file" id="chatFileInput" accept="image/*" style="display:none;" onchange="handleChatImageSelect(event)">
            <button class="btn-yellow" onclick="document.getElementById('chatFileInput').click()" title="Fotoğraf Yükle">📷</button>
            <input type="text" id="userInput" placeholder="Mesaj yaz..." onkeydown="if(event.key==='Enter' && !event.shiftKey) { event.preventDefault(); sendMsg(false); }">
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
            <button class="btn-red" style="flex:1;" onclick="stopCam()">Kapat</button>
        </div>
        <div class="cam-prompt-label">Fotoğraf hakkında bir şey sormak istiyor musunuz?</div>
        <div class="input-area" style="flex-wrap:wrap;">
            <input type="text" id="camInput" placeholder="Soru yazın..." onkeydown="if(event.key==='Enter') sendCamMsg(false)">
            <button class="btn-yellow" onclick="startVoiceAndSendCam()" title="Sesli Soru Sor ve Gönder">🎙️ Sesli</button>
            <button class="btn-yellow" onclick="sendCamMsg(false)">Gönder</button>
            <button class="btn-yellow" style="background:#28a745; color:white;" onclick="sendCamMsg(true)" title="Metinsiz Direkt Görsel Gönder">⚡ Direkt</button>
        </div>
        <div id="camChatBox" style="margin-top:10px; background:var(--card-bg); padding:10px; border-radius:16px; border:1px solid #333;">
            <div id="camStatus">Asistan Yanıtı: Kamera bekleniyor Reis.</div>
            <div class="audio-controls" id="camAudioControls" style="display:none;">
                <button class="btn-audio" onclick="speakTextById('camStatus')">🔊 Oku</button>
                <button class="btn-audio" onclick="stopSpeech()">⏹️ Durdur</button>
                <button class="btn-audio" onclick="copyTextById('camStatus')">📋 Kopyala</button>
            </div>
        </div>
    </div>

    <div id="galleryTab" class="tab-content">
        <div class="upload-box">
            <input type="file" id="fileInput" accept="image/*" style="display:none;" onchange="uploadImage()">
            <button class="btn-yellow" onclick="document.getElementById('fileInput').click()">📷 Galeriye Fotoğraf Yükle</button>
        </div>
        <div class="gallery-grid" id="galleryGrid"></div>
    </div>

    <div id="codeRunnerModal" onclick="if(event.target===this) closeCodeRunner()">
        <div class="code-runner-panel">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:6px; flex-wrap:wrap;">
                <strong id="runnerTitle" style="color:#00ff88; font-size:13px;">▶️ Kod Oynatıcı</strong>
                <div style="display:flex; gap:5px; flex-wrap:wrap;">
                    <button type="button" class="btn-play-code" onclick="executeRunnerCode()">🔄 Oynat</button>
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
                <button class="btn-red" onclick="closeChatsDrawer()">✕</button>
            </div>
            <button class="btn-yellow" onclick="newChat(); closeChatsDrawer();">+ Yeni Sohbet Başlat</button>
            <button class="btn-yellow" id="codeModeBtn" style="background:#14281a; color:#00ff66; border:1.5px solid #00ff66;" onclick="toggleCodingMode()">💻 Kodlama Modu: Kapalı</button>
            <button class="btn-yellow" id="robotToggleBtn" style="background:#00ffcc; color:#000;" onclick="toggleMiniRobot()">🤖 LED Robot Aktif</button>
            <button class="btn-red" onclick="resetLastNameOnly(); closeChatsDrawer();">🔁 Soyadı Resetle</button>

            <div class="knowledge-box">
                <input type="text" id="newKnowledgeInput" class="knowledge-input" placeholder="Yapay zekaya eklenecek bilgi veya kural yaz..." onkeydown="if(event.key==='Enter') { event.preventDefault(); addKnowledgeItem(); }">
                <div class="knowledge-btn-row">
                    <button type="button" class="btn-add-knowledge" onclick="addKnowledgeItem()">Yapay zekaya yeni şeyler ekle</button>
                    <button type="button" class="btn-remove-knowledge" onclick="removeKnowledgeItem()">Kaldır</button>
                </div>
                <div id="knowledgeStatusMsg" style="font-size:11px; min-height:14px;"></div>
                <div id="knowledgeListBox" class="knowledge-list"></div>
            </div>

            <div id="drawerChatsList" style="display:flex; flex-direction:column; gap:8px;"></div>
        </div>
    </div>

    <div id="miniRobotContainer" style="display:none;" class="idle-anim">
        <div class="robot-speech-bubble" id="robotBubble">Selam Reis! Buradayım, ne yapıyoruz? 🤖</div>
        <div class="robot-full-body" id="robotFullBody" onclick="openRobotModal()">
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
            <button class="btn-robot-action" onclick="openRobotModal()">🤖 Soru</button>
            <button class="btn-robot-close" onclick="toggleMiniRobot()">✕</button>
        </div>
    </div>

    <div id="robotModal">
        <div class="robot-modal-content">
            <h3 style="color:var(--current-led, var(--led-color)); margin-top:0;">🤖 Robota Mesaj Gönder</h3>
            <div id="robotModalImgPreview" style="display:none; margin-bottom:10px;">
                <img id="robotModalImg" src="" style="max-height:100px; border-radius:10px; border:1px solid var(--led-color);">
            </div>
            <input type="text" id="robotModalInput" placeholder="Mesajını yaz Reis..." style="width:90%; padding:10px; border-radius:12px; border:none; background:#333; color:white; margin-bottom:10px; font-size:13px;">
            <div style="display:flex; gap:6px; justify-content:center; flex-wrap:wrap; margin-bottom:12px;">
                <input type="file" id="robotFileInput" accept="image/*" style="display:none;" onchange="handleRobotModalImage(event)">
                <button class="btn-robot-action" style="background:#ffcc00; color:black;" onclick="document.getElementById('robotFileInput').click()">📷 Fotoğraf Seç</button>
                <button class="btn-robot-action" style="background:#00ffcc; color:black;" onclick="startVoice('robotModalInput')">🎙️ Mikrofon ile Söyle</button>
            </div>
            <div style="display:flex; gap:8px; justify-content:center;">
                <button class="btn-robot-action" style="background:#28a745; color:white; padding:8px 16px;" onclick="sendRobotModalMsg()">🚀 Gönder</button>
                <button class="btn-robot-close" style="padding:8px 16px;" onclick="closeRobotModal()">❌ İptal</button>
            </div>
        </div>
    </div>

    <script>
        const CLIENT_STORAGE_KEY = "muhammed_ali_ai_client_uid_v1";
        function getCookieUid() {
            try {
                const match = document.cookie.match(/(?:^|;\s*)ma_ai_uid=([^;]+)/);
                if (match && /^[a-zA-Z0-9_-]{8,64}$/.test(match[1])) {
                    return match[1];
                }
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
                if (parsed && parsed.first_name && parsed.last_name) {
                    return parsed;
                }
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
            if (btn) {
                btn.disabled = submittingNameEntry || !(fn.length > 0 && ln.length > 0);
            }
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
                body: JSON.stringify({
                    first_name,
                    last_name,
                    client_uid: CLIENT_UID
                })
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
            } catch (_) {
                return [];
            }
        }

        function writeLocalKnowledge(arr) {
            try {
                localStorage.setItem(LOCAL_KNOWLEDGE_KEY, JSON.stringify(Array.isArray(arr) ? arr : []));
            } catch (_) {}
        }

        function renderKnowledgeUI(statusText = "") {
            const listBox = document.getElementById("knowledgeListBox");
            const statusBox = document.getElementById("knowledgeStatusMsg");
            if (statusBox && statusText !== undefined) {
                statusBox.innerText = statusText;
            }
            if (!listBox) return;
            listBox.innerHTML = "";
            if (!customKnowledgeList.length) {
                listBox.innerHTML = "<div style='opacity:0.8;'>Henüz eklenmiş özel bilgi yok Reis.</div>";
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
            if (selectedKnowledgeIndex >= customKnowledgeList.length) {
                selectedKnowledgeIndex = -1;
            }
            renderKnowledgeUI();
            apiFetch("/get_knowledge").then(r => r.json()).then(data => {
                if (data && Array.isArray(data.items)) {
                    if (data.items.length > 0) {
                        customKnowledgeList = data.items;
                        writeLocalKnowledge(customKnowledgeList);
                    } else if (customKnowledgeList.length > 0) {
                        customKnowledgeList.forEach(txt => {
                            apiFetch("/add_knowledge", {
                                method: "POST",
                                headers: {"Content-Type": "application/json"},
                                body: JSON.stringify({ text: txt, client_uid: CLIENT_UID })
                            }).catch(() => {});
                        });
                    }
                    if (selectedKnowledgeIndex >= customKnowledgeList.length) {
                        selectedKnowledgeIndex = -1;
                    }
                    renderKnowledgeUI();
                }
            }).catch(() => {});
        }

        function addKnowledgeItem() {
            const inp = document.getElementById("newKnowledgeInput");
            if (!inp) return;
            const val = inp.value.trim();
            if (!val) {
                renderKnowledgeUI("Önce eklenecek bir şey yaz Reis.");
                return;
            }
            customKnowledgeList.push(val);
            selectedKnowledgeIndex = customKnowledgeList.length - 1;
            writeLocalKnowledge(customKnowledgeList);
            inp.value = "";
            renderKnowledgeUI("Yapay zekaya eklendi Reis!");

            apiFetch("/add_knowledge", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ text: val, client_uid: CLIENT_UID })
            })
            .then(r => r.json())
            .then(data => {
                if (data && Array.isArray(data.items) && data.items.length > 0) {
                    customKnowledgeList = data.items;
                    selectedKnowledgeIndex = customKnowledgeList.length - 1;
                    writeLocalKnowledge(customKnowledgeList);
                    renderKnowledgeUI("Yapay zekaya eklendi Reis!");
                }
            })
            .catch(() => {});
        }

        function removeKnowledgeItem() {
            const inp = document.getElementById("newKnowledgeInput");
            const typedText = inp ? inp.value.trim() : "";

            if (!customKnowledgeList.length) {
                renderKnowledgeUI("Kaldırılacak bilgi yok Reis.");
                return;
            }

            let targetIdx = -1;
            if (selectedKnowledgeIndex >= 0 && selectedKnowledgeIndex < customKnowledgeList.length) {
                targetIdx = selectedKnowledgeIndex;
            } else if (typedText) {
                targetIdx = customKnowledgeList.findIndex(x => x.toLowerCase().includes(typedText.toLowerCase()));
            } else {
                targetIdx = customKnowledgeList.length - 1;
            }

            if (targetIdx < 0) {
                renderKnowledgeUI("Eşleşen bilgi bulunamadı Reis.");
                return;
            }

            customKnowledgeList.splice(targetIdx, 1);
            selectedKnowledgeIndex = -1;
            writeLocalKnowledge(customKnowledgeList);
            if (inp) inp.value = "";
            renderKnowledgeUI("Bilgi kaldırıldı Reis!");

            apiFetch("/remove_knowledge", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ index: targetIdx, text: typedText, client_uid: CLIENT_UID })
            })
            .then(r => r.json())
            .then(data => {
                if (data && Array.isArray(data.items)) {
                    customKnowledgeList = data.items;
                    selectedKnowledgeIndex = -1;
                    writeLocalKnowledge(customKnowledgeList);
                    renderKnowledgeUI("Bilgi kaldırıldı Reis!");
                }
            })
            .catch(() => {});
        }

        function readLocalChatsMap() {
            try {
                const raw = localStorage.getItem(LOCAL_CHATS_STORE_KEY);
                const parsed = raw ? JSON.parse(raw) : {};
                return (parsed && typeof parsed === "object") ? parsed : {};
            } catch (_) {
                return {};
            }
        }

        function writeLocalChatsMap(mapObj) {
            try {
                localStorage.setItem(LOCAL_CHATS_STORE_KEY, JSON.stringify(mapObj || {}));
            } catch (_) {}
        }

        function saveChatToLocalStore(fileName, title, messagesList, savedImgsList) {
            if (!fileName) return;
            const mapObj = readLocalChatsMap();
            mapObj[fileName] = {
                file: fileName,
                title: title || "Yeni Sohbet",
                updated_at: Date.now(),
                messages: Array.isArray(messagesList) ? messagesList : [],
                saved_images: Array.isArray(savedImgsList) ? savedImgsList : []
            };
            writeLocalChatsMap(mapObj);
            try { localStorage.setItem(LOCAL_ACTIVE_CHAT_KEY, fileName); } catch (_) {}
        }

        function buildChatsListFromLocal() {
            const mapObj = readLocalChatsMap();
            return Object.values(mapObj)
                .filter(item => item && item.file)
                .sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0))
                .map(item => ({
                    file: item.file,
                    title: item.title || "Yeni Sohbet",
                    image_count: Array.isArray(item.saved_images) ? item.saved_images.length : 0
                }));
        }

        function syncLocalChatsToServerIfNeeded(serverItems) {
            const localMap = readLocalChatsMap();
            const localKeys = Object.keys(localMap);
            if (!localKeys.length) return;
            const serverSet = new Set((serverItems || []).map(x => x.file));
            localKeys.forEach(fname => {
                const rec = localMap[fname];
                if (!rec || !Array.isArray(rec.messages) || !rec.messages.length) return;
                if (!serverSet.has(fname)) {
                    apiFetch("/sync_chat", {
                        method: "POST",
                        headers: {"Content-Type": "application/json"},
                        body: JSON.stringify({
                            chat_file: fname,
                            title: rec.title || "Yeni Sohbet",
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
            const headers = Object.assign({}, options.headers || {}, {
                "X-Client-Id": CLIENT_UID
            });
            return fetch(finalUrl, Object.assign({}, options, { headers, credentials: "same-origin" }));
        }

        function syncViewportForKeyboard() {
            const vv = window.visualViewport;
            if (!vv) return;
            const lostHeight = Math.max(0, window.innerHeight - vv.height - vv.offsetTop);
            const kbActive = lostHeight > 90;
            document.documentElement.style.setProperty("--kb-inset", lostHeight > 0 ? Math.round(lostHeight) + "px" : "0px");
            if (kbActive) {
                document.body.classList.add("keyboard-open");
                const chat = document.getElementById("chatbox");
                if (chat) chat.scrollTop = chat.scrollHeight;
            } else {
                document.body.classList.remove("keyboard-open");
            }
        }

        if (window.visualViewport) {
            window.visualViewport.addEventListener("resize", syncViewportForKeyboard);
            window.visualViewport.addEventListener("scroll", syncViewportForKeyboard);
        }

        document.addEventListener("focusin", (e) => {
            if (e.target && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA")) {
                setTimeout(() => {
                    syncViewportForKeyboard();
                    const chat = document.getElementById("chatbox");
                    if (chat) chat.scrollTop = chat.scrollHeight;
                }, 120);
            }
        });

        document.addEventListener("focusout", () => {
            setTimeout(syncViewportForKeyboard, 140);
        });

        function openUrlInput() {
            const inp = document.getElementById("urlInput");
            if (!inp) return;
            let raw = inp.value.trim();
            if (!raw) return;
            let targetUrl = raw;
            if (raw.toLowerCase() === "youtube" || raw.toLowerCase() === "yt") {
                targetUrl = "https://www.youtube.com";
            } else if (!/^https?:\/\//i.test(raw)) {
                targetUrl = raw.includes(".") ? ("https://" + raw) : ("https://www.google.com/search?q=" + encodeURIComponent(raw));
            }
            window.open(targetUrl, "_blank", "noopener,noreferrer");
        }

        function isFullscreenActive() {
            return !!(document.fullscreenElement || document.webkitFullscreenElement);
        }

        function updateFullscreenButtonLabel() {
            const btn = document.getElementById("fullscreenBtn");
            if (!btn) return;
            btn.innerText = isFullscreenActive() ? "🗗 Küçült" : "⛶ Tam";
        }

        function toggleFullscreenMode() {
            const root = document.documentElement;
            if (!isFullscreenActive()) {
                const req = root.requestFullscreen || root.webkitRequestFullscreen;
                if (req) {
                    const p = req.call(root);
                    if (p && p.catch) {
                        p.catch(() => {
                            window.scrollTo(0, 1);
                        });
                    }
                } else {
                    window.scrollTo(0, 1);
                }
            } else {
                const ext = document.exitFullscreen || document.webkitExitFullscreen;
                if (ext) {
                    const p = ext.call(document);
                    if (p && p.catch) p.catch(() => {});
                }
            }
            setTimeout(updateFullscreenButtonLabel, 150);
        }

        document.addEventListener("fullscreenchange", () => {
            updateFullscreenButtonLabel();
            handleOrientationOrResize();
        });
        document.addEventListener("webkitfullscreenchange", () => {
            updateFullscreenButtonLabel();
            handleOrientationOrResize();
        });

        window.__CODE_SNIPPETS__ = [];
        let activeRunnerLang = "html";
        let lastRunnerErrorText = "";
        let activeBlobUrl = null;
        let isCodeRunnerOpen = false;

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

        function focusRunnerIframe() {
            const frame = document.getElementById("runnerPreviewFrame");
            if (!frame || frame.style.display === "none") return;
            try {
                frame.focus({ preventScroll: true });
                if (frame.contentWindow) {
                    frame.contentWindow.focus();
                }
            } catch (_) {}
        }

        function openCodeRunner(idx) {
            const item = window.__CODE_SNIPPETS__[idx];
            if (!item) {
                alert("Kod verisi bulunamadı Reis.");
                return;
            }
            activeRunnerLang = (item.lang || "html").toLowerCase();
            lastRunnerErrorText = "";
            const note = document.getElementById("runnerFixNote");
            if (note) { note.style.display = "none"; note.innerText = ""; }
            document.getElementById("runnerTitle").innerText = "▶️ 3D / Kod Oynatıcı (" + (item.lang || "kod") + ")";
            document.getElementById("runnerCodeEditor").value = item.code;
            const modal = document.getElementById("codeRunnerModal");
            modal.style.display = "flex";
            isCodeRunnerOpen = true;
            executeRunnerCode();
            setTimeout(focusRunnerIframe, 80);
        }

        function closeCodeRunner() {
            isCodeRunnerOpen = false;
            const modal = document.getElementById("codeRunnerModal");
            if (modal) modal.style.display = "none";
            const frame = document.getElementById("runnerPreviewFrame");
            if (frame) {
                frame.removeAttribute("src");
                frame.srcdoc = "";
            }
            if (activeBlobUrl) {
                try { URL.revokeObjectURL(activeBlobUrl); } catch (_) {}
                activeBlobUrl = null;
            }
            ensureChatInputReady(false);
        }

        function setRunnerError(errMsg) {
            lastRunnerErrorText = errMsg || "";
        }

        function loadIntoFrame(frame, htmlString) {
            if (activeBlobUrl) {
                try { URL.revokeObjectURL(activeBlobUrl); } catch (_) {}
                activeBlobUrl = null;
            }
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

        function buildKeyTrapScript() {
            return `<script>
                window.addEventListener("keydown", function(ev){
                    const k = ev.key;
                    const c = ev.code;
                    if (["ArrowUp","ArrowDown","ArrowLeft","ArrowRight","Space"," ","w","a","s","d","W","A","S","D","Tab"].includes(k) ||
                        ["ArrowUp","ArrowDown","ArrowLeft","ArrowRight","Space","KeyW","KeyA","KeyS","KeyD","Tab"].includes(c)) {
                        ev.preventDefault();
                        ev.stopPropagation();
                    }
                }, { capture: true });
                window.addEventListener("load", function(){
                    try { window.focus(); } catch(_){}
                    if (document.body && document.body.tabIndex < 0) document.body.tabIndex = 0;
                    try { document.body && document.body.focus(); } catch(_){}
                });
            <\/script>`;
        }

        function executeRunnerCode() {
            const code = document.getElementById("runnerCodeEditor").value || "";
            const frame = document.getElementById("runnerPreviewFrame");
            const consoleBox = document.getElementById("runnerConsoleOutput");
            const note = document.getElementById("runnerFixNote");
            const lang = activeRunnerLang;
            lastRunnerErrorText = "";

            if (!code.trim()) {
                if (note) {
                    note.style.display = "block";
                    note.innerText = "Çalıştırılacak kod boş Reis.";
                }
                return;
            }

            const looksLikeHtml = /<!doctype|<html|<body|<canvas|<div|<button|<h[1-6]|<script/i.test(code);
            const isJsMode = (lang === "js" || lang === "javascript" || lang === "node") && !looksLikeHtml;
            const keyTrap = buildKeyTrapScript();

            if (isJsMode) {
                frame.style.display = "none";
                consoleBox.style.display = "block";
                consoleBox.innerText = "Çalışıyor...\n";
                const wrappedHtml = `<!DOCTYPE html><html><body style="background:#111;color:#0f0;font-family:monospace;padding:12px;"><script>
                    (function(){
                        const logs = [];
                        const origLog = console.log;
                        const origErr = console.error;
                        function send(err){ parent.postMessage({ type: 'runner_log', logs: logs, error: err || '' }, '*'); }
                        console.log = function(...args){
                            logs.push(args.map(a => typeof a === 'object' ? JSON.stringify(a, null, 2) : String(a)).join(' '));
                            send('');
                            origLog.apply(console, args);
                        };
                        console.error = function(...args){
                            const m = 'HATA: ' + args.map(a => String(a)).join(' ');
                            logs.push(m);
                            send(m);
                            origErr.apply(console, args);
                        };
                        window.onerror = function(msg, line){
                            const m = 'HATA (Satır ' + line + '): ' + msg;
                            logs.push(m);
                            send(m);
                        };
                        try {
                            const res = (function(){ ${code} })();
                            if (res !== undefined) { logs.push('Sonuç: ' + String(res)); }
                            send('');
                        } catch (e) {
                            const m = 'HATA: ' + e.message;
                            logs.push(m);
                            send(m);
                        }
                    })();
                <\/script></body></html>`;
                loadIntoFrame(frame, wrappedHtml);
            } else if (lang === "css") {
                frame.style.display = "block";
                consoleBox.style.display = "none";
                const cssDoc = `<!DOCTYPE html><html><head><meta charset="UTF-8"><style>${code}</style></head><body><div class="box" style="padding:20px;font-family:sans-serif;"><h3>CSS Önizleme Reis</h3><p>Stil kuralları bu kutuda oynatılıyor.</p><button>Buton</button></div>${keyTrap}</body></html>`;
                loadIntoFrame(frame, cssDoc);
                setTimeout(focusRunnerIframe, 80);
            } else {
                frame.style.display = "block";
                consoleBox.style.display = "none";
                let doc = code;
                const errHook = `${keyTrap}<script>
                    window.onerror = function(msg, src, line){
                        parent.postMessage({ type: 'runner_log', logs: [], error: 'HATA (Satır ' + line + '): ' + msg }, '*');
                    };
                    window.addEventListener('unhandledrejection', function(ev){
                        parent.postMessage({ type: 'runner_log', logs: [], error: 'HATA: ' + (ev.reason && ev.reason.message ? ev.reason.message : ev.reason) }, '*');
                    });
                <\/script>`;
                if (!/<html[\s>]/i.test(doc)) {
                    doc = `<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">${errHook}<style>body{font-family:sans-serif;margin:10px;}</style></head><body>${doc}</body></html>`;
                } else if (/<body[\s>]/i.test(doc)) {
                    doc = doc.replace(/<body([^>]*)>/i, `<body$1>${errHook}`);
                } else {
                    doc = errHook + doc;
                }
                loadIntoFrame(frame, doc);
                setTimeout(focusRunnerIframe, 80);
            }
        }

        window.addEventListener("keydown", function(ev) {
            if (!isCodeRunnerOpen) return;
            const activeTag = (document.activeElement && document.activeElement.tagName || "").toLowerCase();
            if (activeTag === "textarea" || activeTag === "input") return;
            if (["ArrowUp","ArrowDown","ArrowLeft","ArrowRight","Space"," ","Tab"].includes(ev.key) ||
                ["ArrowUp","ArrowDown","ArrowLeft","ArrowRight","Space","Tab"].includes(ev.code)) {
                ev.preventDefault();
                focusRunnerIframe();
            }
        }, { capture: true });

        function extractCodeFromReply(replyText) {
            const match = /```([a-zA-Z0-9_-]*)\s*\n([\s\S]*?)```/.exec(String(replyText || ""));
            if (!match) return null;
            return {
                lang: (match[1] || activeRunnerLang || "html").trim(),
                code: match[2].replace(/\n$/, "")
            };
        }

        function fixRunnerCodeWithAI() {
            const currentCode = document.getElementById("runnerCodeEditor").value || "";
            if (!currentCode.trim()) return;

            const fixBtn = document.getElementById("btnFixCodeInRunner");
            const note = document.getElementById("runnerFixNote");
            const consoleBox = document.getElementById("runnerConsoleOutput");
            const errInfo = lastRunnerErrorText || (consoleBox && consoleBox.style.display !== "none" ? consoleBox.innerText : "");

            if (fixBtn) { fixBtn.disabled = true; fixBtn.innerText = "⏳ Düzeltiliyor..."; }
            if (note) {
                note.style.display = "block";
                note.innerText = "Hatayı ve eksikleri analiz edip üstün çalışan tam kodu hazırlıyorum Reis...";
            }

            const promptForFix =
                `Aşağıdaki ${activeRunnerLang} kodundaki hatayı veya eksik mekaniği (oyuncu hareketi, kovalamaca, 3D grafik/yol yapısı) bul ve doğrudan çalışır, eksiksiz DÜZELTİLMİŞ TAM KODU tek bir \`\`\`${activeRunnerLang}\n...\n\`\`\` bloğu içinde ver. Kodu yarım bırakma ve 'şunu kontrol et' deme.\n` +
                (errInfo ? `Görülen hata: ${errInfo}\n` : "") +
                `Kod:\n\`\`\`${activeRunnerLang}\n${currentCode}\n\`\`\``;

            apiFetch("/chat", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({
                    message: promptForFix,
                    chat_file: currentChatFile,
                    coding_mode: true,
                    user_profile: currentUserProfile,
                    client_uid: CLIENT_UID
                })
            })
            .then(r => r.json())
            .then(data => {
                if (fixBtn) { fixBtn.disabled = false; fixBtn.innerText = "🔧 Hatayı Bul & Düzelt"; }
                const reply = data.response || "";
                if (data.chat_file) currentChatFile = data.chat_file;
                if (data.title) currentChatTitle = data.title;
                updateChatHeaderUI();

                const extracted = extractCodeFromReply(reply);
                if (extracted && extracted.code) {
                    activeRunnerLang = (extracted.lang || activeRunnerLang).toLowerCase();
                    document.getElementById("runnerTitle").innerText = "▶️ 3D / Kod Oynatıcı (" + activeRunnerLang + ")";
                    document.getElementById("runnerCodeEditor").value = extracted.code;
                    const explanation = reply.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, "").trim();
                    if (note) {
                        note.style.display = "block";
                        note.innerText = explanation || "Hata giderildi ve kod güncellendi Reis!";
                    }
                    executeRunnerCode();
                } else if (note) {
                    note.style.display = "block";
                    note.innerText = reply || "Düzeltme yanıtı alınamadı Reis.";
                }
                loadChatList(false);
            })
            .catch(() => {
                if (fixBtn) { fixBtn.disabled = false; fixBtn.innerText = "🔧 Hatayı Bul & Düzelt"; }
                if (note) {
                    note.style.display = "block";
                    note.innerText = "Bağlantı hatası oldu Reis, tekrar dene.";
                }
            });
        }

        function sendRunnerCodeToChat() {
            const currentCode = document.getElementById("runnerCodeEditor").value || "";
            if (!currentCode.trim()) return;
            closeCodeRunner();
            openTab("chatTab", document.querySelector(".nav-tabs .tab-btn"));
            const inp = ensureChatInputReady(true);
            if (inp) inp.value = "Bu kodu üstün 3D/grafik, oyuncu hareketi ve kovalamaca/yol mantığıyla geliştir ve düzelt:\n```" + activeRunnerLang + "\n" + currentCode + "\n```";
            sendMsg(false);
        }

        window.addEventListener("message", (event) => {
            if (event.data && event.data.type === "runner_log") {
                const consoleBox = document.getElementById("runnerConsoleOutput");
                if (consoleBox && consoleBox.style.display !== "none") {
                    consoleBox.innerText = (event.data.logs || []).join("\n") || (event.data.error ? event.data.error : "(Çıktı yok)");
                }
                if (event.data.error) {
                    setRunnerError(event.data.error);
                    const note = document.getElementById("runnerFixNote");
                    if (note) {
                        note.style.display = "block";
                        note.innerText = event.data.error + " — İstersen '🔧 Hatayı Bul & Düzelt' butonuna bas Reis.";
                    }
                }
            }
        });

        let chatHistory = [];
        let savedImages = [];
        let currentChatFile = null;
        let currentChatTitle = "Yeni Sohbet";
        let chatsMeta = [];
        let facingMode = "user";
        let videoStream = null;
        let isCodingMode = false;
        let isRobotActive = true;
        let typingInterval = null;
        let selectedChatBase64Image = null;
        let selectedRobotBase64Image = null;
        let robotPosX = 12;
        let robotPosY = Math.max(80, window.innerHeight - 190);
        let walkDirection = 1;
        let walkTimer = null;
        let matrixInterval = null;
        let introAutoTimer = null;

        function clampRobotToViewport() {
            const robotElem = document.getElementById("miniRobotContainer");
            if (!robotElem || robotElem.style.display === "none") return;
            const rw = robotElem.offsetWidth || 170;
            const rh = robotElem.offsetHeight || 155;
            const maxX = Math.max(8, window.innerWidth - rw - 8);
            const maxY = Math.max(60, window.innerHeight - rh - 8);
            robotPosX = Math.max(8, Math.min(robotPosX, maxX));
            robotPosY = Math.max(60, Math.min(robotPosY, maxY));
            robotElem.style.left = robotPosX + "px";
            robotElem.style.top = robotPosY + "px";
            robotElem.style.bottom = "auto";
            robotElem.style.right = "auto";
        }

        window.addEventListener("DOMContentLoaded", () => {
            persistClientUid(CLIENT_UID);
            try {
                const lastActive = localStorage.getItem(LOCAL_ACTIVE_CHAT_KEY);
                if (lastActive) currentChatFile = lastActive;
            } catch (_) {}
            ensureChatInputReady(false);
            syncRobotShortcutUI();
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
            if (isRobotActive) {
                shortcutBtn.classList.remove("off");
                shortcutBtn.innerText = "🤖 Bot";
            } else {
                shortcutBtn.classList.add("off");
                shortcutBtn.innerText = "🤖 Aç";
            }
        }

        function summonRobotFromShortcut() {
            const robot = document.getElementById("miniRobotContainer");
            const drawerBtn = document.getElementById("robotToggleBtn");
            if (!isRobotActive) {
                isRobotActive = true;
                if (robot) {
                    robot.style.display = "flex";
                    clampRobotToViewport();
                }
                if (drawerBtn) drawerBtn.innerText = "🤖 LED Robot Aktif";
                syncRobotShortcutUI();
                startRobotRoaming();
                speakSlowlyAndType("Geldim Reis, emrindeyim!");
            } else {
                if (robot && robot.style.display === "none") {
                    robot.style.display = "flex";
                    clampRobotToViewport();
                }
                speakSlowlyAndType("Buradayım Reis, konuşmak için üstüme tıkla!");
            }
        }

        function startMatrixRain() {
            const canvas = document.getElementById("matrixRainCanvas");
            const ctx = canvas.getContext("2d");
            canvas.width = window.innerWidth;
            canvas.height = window.innerHeight;
            const fontSize = 16;
            const columns = Math.floor(canvas.width / fontSize);
            const drops = Array(columns).fill(1);

            if (matrixInterval) clearInterval(matrixInterval);
            matrixInterval = setInterval(() => {
                if (!isCodingMode) return;
                ctx.fillStyle = "rgba(5, 17, 8, 0.14)";
                ctx.fillRect(0, 0, canvas.width, canvas.height);
                ctx.fillStyle = "#00ff66";
                ctx.font = fontSize + "px monospace";
                for (let i = 0; i < drops.length; i++) {
                    const bit = Math.random() > 0.5 ? "1" : "0";
                    ctx.fillText(bit, i * fontSize, drops[i] * fontSize);
                    if (drops[i] * fontSize > canvas.height && Math.random() > 0.975) {
                        drops[i] = 0;
                    }
                    drops[i]++;
                }
            }, 45);
        }

        function stopMatrixRain() {
            if (matrixInterval) { clearInterval(matrixInterval); matrixInterval = null; }
        }

        function toggleCodingMode() {
            isCodingMode = !isCodingMode;
            const btn = document.getElementById("codeModeBtn");
            if (isCodingMode) {
                document.body.classList.add("coding-mode");
                btn.innerText = "💻 Kodlama Modu: Açık";
                startMatrixRain();
                if (isRobotActive) speakSlowlyAndType("Üstün kodlama modu açık Reis, 3D ve sağlam kodlar geliyor!");
            } else {
                document.body.classList.remove("coding-mode");
                btn.innerText = "💻 Kodlama Modu: Kapalı";
                stopMatrixRain();
                if (isRobotActive) speakSlowlyAndType("Normal moda döndük Reis!");
            }
        }

        function handleOrientationOrResize() {
            if (isCodingMode) {
                const canvas = document.getElementById("matrixRainCanvas");
                if (canvas) {
                    canvas.width = window.innerWidth;
                    canvas.height = window.innerHeight;
                }
            }
            clampRobotToViewport();
            syncViewportForKeyboard();
        }

        window.addEventListener("resize", handleOrientationOrResize);
        window.addEventListener("orientationchange", () => {
            setTimeout(handleOrientationOrResize, 120);
        });

        function updateChatHeaderUI() {
            document.getElementById("currentChatTitleLabel").innerText = "Sohbet: " + currentChatTitle;
            document.getElementById("savedImgCountLabel").innerText = "📷 " + savedImages.length + " görsel";
            ensureChatInputReady(false);
        }

        function openChatsDrawer() {
            loadKnowledgeList();
            loadChatList(false);
            renderDrawerChats();
            document.getElementById("chatsDrawerModal").style.display = "flex";
        }

        function closeChatsDrawer() {
            document.getElementById("chatsDrawerModal").style.display = "none";
            ensureChatInputReady(false);
        }

        function renderDrawerChats() {
            const box = document.getElementById("drawerChatsList");
            box.innerHTML = "";
            if (!chatsMeta.length) {
                box.innerHTML = "<div style='color:#aaa; font-size:13px;'>Henüz kayıtlı sohbet yok Reis.</div>";
                return;
            }
            chatsMeta.forEach(item => {
                const activeCls = item.file === currentChatFile ? "active-chat" : "";
                const div = document.createElement("div");
                div.className = "chat-list-item " + activeCls;
                div.innerHTML = `
                    <div class="chat-list-title" onclick="loadChat('${item.file}'); closeChatsDrawer();">
                        ${escapeHtml(item.title)}
                        <div style="font-size:10px; opacity:0.75;">📷 ${item.image_count || 0} görsel</div>
                    </div>
                    <button class="btn-rename" onclick="renameChatByFile('${item.file}', '${item.title.replace(/'/g, "\\'")}')">✏️</button>
                `;
                box.appendChild(div);
            });
        }

        function renameCurrentChat() {
            if (!currentChatFile) {
                alert("Önce bir mesaj gönder veya sohbet seç Reis.");
                return;
            }
            renameChatByFile(currentChatFile, currentChatTitle);
        }

        function renameChatByFile(filename, oldTitle) {
            const nextTitle = prompt("Sohbete yeni ad ver Reis:", oldTitle || "");
            if (nextTitle === null) return;
            const trimmed = nextTitle.trim();
            if (!trimmed) return;
            const localMap = readLocalChatsMap();
            if (localMap[filename]) {
                localMap[filename].title = trimmed;
                localMap[filename].updated_at = Date.now();
                writeLocalChatsMap(localMap);
            }
            apiFetch("/rename_chat", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ chat_file: filename, title: trimmed, client_uid: CLIENT_UID })
            })
            .then(r => r.json())
            .then(data => {
                if (data.success) {
                    if (filename === currentChatFile) {
                        currentChatTitle = data.title;
                        updateChatHeaderUI();
                    }
                    loadChatList(false);
                    renderDrawerChats();
                }
            })
            .catch(() => {
                if (filename === currentChatFile) {
                    currentChatTitle = trimmed;
                    updateChatHeaderUI();
                }
                loadChatList(false);
            });
        }

        function setRobotMood(mood) {
            let color = "#00ffcc";
            if(mood === "thinking") color = "#d633ff";
            if(mood === "speaking") color = "#ffcc00";
            document.documentElement.style.setProperty('--current-led', color);
        }

        function playIntroSequence() {
            let robotWrapper = document.getElementById("introRobotWrapper");
            let bubble = document.getElementById("introBubble");
            setRobotMood("speaking");
            setTimeout(() => {
                if (robotWrapper) robotWrapper.classList.add("arrived");
            }, 150);

            let text = "Selam Reis! Bekle yapay zekayı çalıştırıyorum...";
            if (bubble) {
                bubble.textContent = text;
            }

            if ("speechSynthesis" in window) {
                try {
                    window.speechSynthesis.cancel();
                    let u = new SpeechSynthesisUtterance(text);
                    u.lang = "tr-TR";
                    u.rate = 0.9;
                    window.speechSynthesis.speak(u);
                } catch (_) {}
            }

            if (introAutoTimer) clearTimeout(introAutoTimer);
            introAutoTimer = setTimeout(() => {
                launchMainApp();
            }, 2600);
        }

        function triggerManualLaunch() {
            if (introAutoTimer) clearTimeout(introAutoTimer);
            let robotBody = document.getElementById("introRobotBody");
            let btn = document.getElementById("introStartBtn");
            if (robotBody) robotBody.classList.add("pressing");
            if (btn) btn.classList.add("pressed");
            setTimeout(() => launchMainApp(), 200);
        }

        function launchMainApp() {
            if (introAutoTimer) clearTimeout(introAutoTimer);
            let overlay = document.getElementById("introOverlay");
            if (overlay) overlay.style.display = "none";
            ensureChatInputReady(false);
            setRobotMood("normal");
            syncRobotShortcutUI();
            let robotElem = document.getElementById("miniRobotContainer");
            if (robotElem && isRobotActive && !document.body.classList.contains("keyboard-open")) {
                robotElem.style.display = "flex";
                robotPosY = Math.max(80, window.innerHeight - 190);
                robotPosX = 12;
                clampRobotToViewport();
                startRobotRoaming();
            }
            maybeShowNameEntryPanel();
            speakSlowlyAndType("Yapay zeka aktif Reis, ne yapıyoruz?");
        }

        function startRobotRoaming() {
            let robotElem = document.getElementById("miniRobotContainer");
            if (walkTimer) clearInterval(walkTimer);
            walkTimer = setInterval(() => {
                if (isDragging || !isRobotActive || !robotElem || document.body.classList.contains("keyboard-open")) return;
                if (Math.random() < 0.05) walkDirection *= -1;
                let maxX = Math.max(8, window.innerWidth - robotElem.offsetWidth - 8);
                let minX = 8;
                robotPosX += walkDirection * 2;
                if (robotPosX >= maxX) { robotPosX = maxX; walkDirection = -1; }
                else if (robotPosX <= minX) { robotPosX = minX; walkDirection = 1; }
                clampRobotToViewport();
                robotElem.classList.remove("idle-anim");
                robotElem.classList.add("walking");
            }, 110);
        }

        function handleChatImageSelect(event) {
            let file = event.target.files[0];
            if (!file) return;
            let reader = new FileReader();
            reader.onload = function(e) {
                selectedChatBase64Image = e.target.result;
                document.getElementById("chatImgPreview").src = selectedChatBase64Image;
                document.getElementById("chatImagePreviewArea").style.display = "block";
            };
            reader.readAsDataURL(file);
        }

        function clearChatImage() {
            selectedChatBase64Image = null;
            document.getElementById("chatFileInput").value = "";
            document.getElementById("chatImagePreviewArea").style.display = "none";
        }

        const robotElem = document.getElementById("miniRobotContainer");
        let isDragging = false;
        let initialX = 0, initialY = 0;

        robotElem.addEventListener("mousedown", dragStart);
        robotElem.addEventListener("touchstart", dragStart, {passive: false});

        function dragStart(e) {
            if(e.target.tagName === "BUTTON") return;
            isDragging = true;
            robotElem.classList.remove("walking");
            robotElem.classList.add("idle-anim");
            robotElem.style.cursor = "grabbing";
            let clientX = e.type === "touchstart" ? e.touches[0].clientX : e.clientX;
            let clientY = e.type === "touchstart" ? e.touches[0].clientY : e.clientY;
            initialX = clientX - robotElem.offsetLeft;
            initialY = clientY - robotElem.offsetTop;
            document.addEventListener("mousemove", drag);
            document.addEventListener("touchmove", drag, {passive: false});
            document.addEventListener("mouseup", dragEnd);
            document.addEventListener("touchend", dragEnd);
        }

        function drag(e) {
            if (!isDragging) return;
            if(e.cancelable) e.preventDefault();
            let clientX = e.type === "touchmove" ? e.touches[0].clientX : e.clientX;
            let clientY = e.type === "touchmove" ? e.touches[0].clientY : e.clientY;
            let currentX = Math.max(8, Math.min(clientX - initialX, window.innerWidth - robotElem.offsetWidth - 8));
            let currentY = Math.max(60, Math.min(clientY - initialY, window.innerHeight - robotElem.offsetHeight - 8));
            robotPosX = currentX;
            robotPosY = currentY;
            clampRobotToViewport();
        }

        function dragEnd() {
            isDragging = false;
            robotElem.style.cursor = "grab";
            document.removeEventListener("mousemove", drag);
            document.removeEventListener("touchmove", drag);
            startRobotRoaming();
        }

        function setRobotThinking(thinking, imageUrl = null) {
            let robot = document.getElementById("miniRobotContainer");
            let heldPhoto = document.getElementById("robotHeldPhoto");
            let heldImg = document.getElementById("robotHeldImg");
            if(thinking) {
                setRobotMood("thinking");
                robot.classList.add("thinking");
                if(imageUrl) { heldImg.src = imageUrl; heldPhoto.style.display = "block"; }
            } else {
                setRobotMood("normal");
                robot.classList.remove("thinking");
                heldPhoto.style.display = "none";
            }
        }

        function speakSlowlyAndType(text) {
            let cleanText = String(text || "").replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
            let elem = document.getElementById("robotBubble");
            let body = document.getElementById("miniRobotContainer");
            if(typingInterval) clearInterval(typingInterval);
            stopSpeech();
            setRobotMood("speaking");
            if (elem) elem.textContent = cleanText;
            typingInterval = setTimeout(() => {
                setRobotMood("normal");
            }, 2400);
            if ("speechSynthesis" in window) {
                try {
                    let utter = new SpeechSynthesisUtterance(cleanText.slice(0, 350));
                    utter.lang = "tr-TR";
                    utter.rate = 0.9;
                    utter.onstart = () => { if(body) body.classList.add("talking"); };
                    utter.onend = () => { if(body) body.classList.remove("talking"); setRobotMood("normal"); };
                    utter.onerror = () => { if(body) body.classList.remove("talking"); setRobotMood("normal"); };
                    window.speechSynthesis.speak(utter);
                } catch (_) {}
            }
        }

        function toggleMiniRobot() {
            isRobotActive = !isRobotActive;
            let robot = document.getElementById("miniRobotContainer");
            let btn = document.getElementById("robotToggleBtn");
            syncRobotShortcutUI();
            if(isRobotActive) {
                robot.style.display = "flex";
                clampRobotToViewport();
                if (btn) btn.innerText = "🤖 LED Robot Aktif";
                speakSlowlyAndType("Selam Reis! Buradayım, ne yapıyoruz?");
                startRobotRoaming();
            } else {
                robot.style.display = "none";
                if (btn) btn.innerText = "🤖 LED Robot Kapalı";
                if(typingInterval) clearTimeout(typingInterval);
                if(walkTimer) clearInterval(walkTimer);
                stopSpeech();
            }
        }

        function openRobotModal() { document.getElementById("robotModal").style.display = "flex"; }

        function closeRobotModal() {
            document.getElementById("robotModal").style.display = "none";
            selectedRobotBase64Image = null;
            document.getElementById("robotModalImgPreview").style.display = "none";
            document.getElementById("robotFileInput").value = "";
            document.getElementById("robotModalInput").value = "";
        }

        function handleRobotModalImage(event) {
            let file = event.target.files[0];
            if(!file) return;
            let reader = new FileReader();
            reader.onload = function(e) {
                selectedRobotBase64Image = e.target.result;
                document.getElementById("robotModalImg").src = selectedRobotBase64Image;
                document.getElementById("robotModalImgPreview").style.display = "block";
            };
            reader.readAsDataURL(file);
        }

        function sendRobotModalMsg() {
            let promptText = document.getElementById("robotModalInput").value.trim();
            let sentImage = selectedRobotBase64Image;
            if(!promptText && !sentImage) return;
            closeRobotModal();
            document.getElementById("robotBubble").textContent = sentImage ? "Fotoğrafa bakıyorum Reis... 🔍" : "Düşünüyorum Reis... ⏳";
            setRobotThinking(true, sentImage);
            apiFetch("/chat", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ message: promptText, chat_file: currentChatFile, coding_mode: isCodingMode, image: sentImage, user_profile: currentUserProfile, client_uid: CLIENT_UID })
            })
            .then(res => res.json())
            .then(data => {
                setRobotThinking(false);
                let reply = data.response;
                if(data.chat_file) currentChatFile = data.chat_file;
                if(data.title) currentChatTitle = data.title;
                if(Array.isArray(data.saved_images)) savedImages = data.saved_images;
                updateChatHeaderUI();
                chatHistory.push({sender: "user", text: promptText ? promptText : "[Fotoğraf Gönderildi]"});
                chatHistory.push({sender: "bot", text: reply});
                if (currentChatFile) saveChatToLocalStore(currentChatFile, currentChatTitle, chatHistory, savedImages);
                renderChat();
                speakSlowlyAndType(reply);
                loadChatList(false);
            })
            .catch(() => { setRobotThinking(false); speakSlowlyAndType("Buradayım Reis!"); });
        }

        function openTab(tabId, btn) {
            document.querySelectorAll(".tab-content").forEach(t => t.classList.remove("active"));
            document.querySelectorAll(".nav-tabs .tab-btn:not(.robot-shortcut-btn)").forEach(b => b.classList.remove("active"));
            document.getElementById(tabId).classList.add("active");
            if (btn) btn.classList.add("active");
            if(tabId === "galleryTab") loadGallery();
            if(tabId === "chatTab") ensureChatInputReady(false);
        }

        function applyChatsSelectAndAutoOpen(listItems, autoOpenLatest) {
            chatsMeta = Array.isArray(listItems) ? listItems : [];
            let s = document.getElementById("chatSelect");
            s.innerHTML = '<option value="">Sohbet Seç...</option>';
            chatsMeta.forEach(f=>{
                let selected = (f.file === currentChatFile) ? "selected" : "";
                s.innerHTML += `<option value="${escapeHtml(f.file)}" ${selected}>${escapeHtml(f.title)}</option>`;
            });
            if (autoOpenLatest && chatsMeta.length > 0) {
                const existsCurrent = currentChatFile && chatsMeta.some(x => x.file === currentChatFile);
                const targetFile = existsCurrent ? currentChatFile : chatsMeta[0].file;
                currentChatFile = targetFile;
                s.value = targetFile;
                loadChat(targetFile, true);
            }
            if (document.getElementById("chatsDrawerModal").style.display === "flex") {
                renderDrawerChats();
            }
        }

        function loadChatList(autoOpenLatest = false) {
            const localList = buildChatsListFromLocal();
            if (localList.length > 0) {
                applyChatsSelectAndAutoOpen(localList, autoOpenLatest);
            }
            apiFetch("/get_chats").then(r=>r.json()).then(items=>{
                const serverList = Array.isArray(items) ? items : [];
                syncLocalChatsToServerIfNeeded(serverList);
                const mergedMap = new Map();
                serverList.forEach(it => mergedMap.set(it.file, it));
                localList.forEach(it => {
                    if (!mergedMap.has(it.file)) mergedMap.set(it.file, it);
                });
                const merged = Array.from(mergedMap.values());
                if (merged.length > 0) {
                    applyChatsSelectAndAutoOpen(merged, autoOpenLatest && !localList.length);
                }
            }).catch(()=>{});
        }

        function loadChat(filename, silent = false) {
            if(!filename) return;
            currentChatFile = filename;
            try { localStorage.setItem(LOCAL_ACTIVE_CHAT_KEY, filename); } catch (_) {}
            const localMap = readLocalChatsMap();
            const localRec = localMap[filename];
            if (localRec && Array.isArray(localRec.messages) && localRec.messages.length) {
                chatHistory = localRec.messages.slice();
                savedImages = Array.isArray(localRec.saved_images) ? localRec.saved_images.slice() : [];
                currentChatTitle = localRec.title || filename;
                let s = document.getElementById("chatSelect");
                if (s) s.value = currentChatFile;
                updateChatHeaderUI();
                renderChat();
            }
            apiFetch("/get_chat/" + encodeURIComponent(filename)).then(r=>r.json()).then(data=>{
                const srvMsgs = Array.isArray(data.messages) ? data.messages : [];
                if (srvMsgs.length > 0) {
                    chatHistory = srvMsgs;
                    savedImages = Array.isArray(data.saved_images) ? data.saved_images : [];
                    currentChatTitle = data.title || filename;
                    saveChatToLocalStore(currentChatFile, currentChatTitle, chatHistory, savedImages);
                } else if (localRec && Array.isArray(localRec.messages) && localRec.messages.length) {
                    apiFetch("/sync_chat", {
                        method: "POST",
                        headers: {"Content-Type": "application/json"},
                        body: JSON.stringify({
                            chat_file: currentChatFile,
                            title: currentChatTitle,
                            messages: chatHistory,
                            saved_images: savedImages,
                            client_uid: CLIENT_UID
                        })
                    }).catch(() => {});
                }
                let s = document.getElementById("chatSelect");
                if (s) s.value = currentChatFile;
                updateChatHeaderUI();
                renderChat();
                ensureChatInputReady(false);
                if(!silent && isRobotActive) speakSlowlyAndType("Sohbet yüklendi Reis!");
            }).catch(()=>{});
        }

        function escapeHtml(str) {
            return String(str || "")
                .replace(/&/g, "&amp;")
                .replace(/</g, "&lt;")
                .replace(/>/g, "&gt;");
        }

        function formatBotText(raw) {
            const text = String(raw || "");
            const codeRegex = /```([a-zA-Z0-9_-]*)\s*\n([\s\S]*?)```/g;
            let result = "";
            let lastIndex = 0;
            let match;

            while ((match = codeRegex.exec(text)) !== null) {
                result += escapeHtml(text.slice(lastIndex, match.index)).replace(/\n/g, "<br>");
                const lang = (match[1] || "html").trim();
                const codeBody = match[2].replace(/\n$/, "");
                const snipIdx = registerCodeSnippet(lang, codeBody);

                result += `
                    <div class="code-block-wrap">
                        <div class="code-block-header">
                            <span>${escapeHtml(lang || "kod")}</span>
                            <button type="button" class="btn-play-code" onclick="openCodeRunner(${snipIdx})">▶️ Oynat</button>
                        </div>
                        <pre><code>${escapeHtml(codeBody)}</code></pre>
                    </div>`;
                lastIndex = codeRegex.lastIndex;
            }

            result += escapeHtml(text.slice(lastIndex)).replace(/\n/g, "<br>");
            return result;
        }

        function appendUserBubble(container, textVal, imgUrl = null) {
            const div = document.createElement("div");
            div.className = "msg-user";
            const b = document.createElement("b");
            b.innerText = "Sen: ";
            div.appendChild(b);
            const txtSpan = document.createElement("span");
            txtSpan.innerText = textVal || "";
            div.appendChild(txtSpan);
            if (imgUrl) {
                const br = document.createElement("br");
                const img = document.createElement("img");
                img.src = imgUrl;
                img.style.maxWidth = "180px";
                img.style.borderRadius = "10px";
                img.style.marginTop = "6px";
                div.appendChild(br);
                div.appendChild(img);
            }
            container.appendChild(div);
        }

        function appendBotBubble(container, textVal, replyId = null, durationText = null) {
            const div = document.createElement("div");
            div.className = "msg-bot";
            const id = replyId || ("msg-" + Date.now() + "-" + Math.random().toString(36).slice(2, 6));
            const b = document.createElement("b");
            b.innerText = "MUHAMMED ALİ AI: ";
            const bodySpan = document.createElement("span");
            bodySpan.id = id;
            bodySpan.innerHTML = formatBotText(textVal);
            div.appendChild(b);
            div.appendChild(bodySpan);

            if (durationText) {
                const badge = document.createElement("span");
                badge.className = "timer-badge";
                badge.innerText = durationText;
                div.appendChild(badge);
            }

            const ctrls = document.createElement("div");
            ctrls.className = "audio-controls";
            ctrls.innerHTML = `
                <button class="btn-audio" onclick="speakTextById('${id}')">🔊 Sesli Oku</button>
                <button class="btn-audio" onclick="stopSpeech()">⏹️ Durdur</button>
                <button class="btn-audio" onclick="copyTextById('${id}')">📋 Kopyala</button>`;
            div.appendChild(ctrls);
            container.appendChild(div);
        }

        function renderChat() {
            let chat = document.getElementById("chatbox");
            chat.innerHTML = "";
            chatHistory.forEach((h)=>{
                if(h.sender === "user") {
                    appendUserBubble(chat, h.text, h.image_url || null);
                } else {
                    appendBotBubble(chat, h.text);
                }
            });
            chat.scrollTop = chat.scrollHeight;
            ensureChatInputReady(false);
        }

        function speakTextById(id) { let elem = document.getElementById(id); if(elem) speakText(elem.innerText); }

        function copyTextById(id) {
            let elem = document.getElementById(id);
            if(elem) {
                let cleanText = elem.innerText;
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    navigator.clipboard.writeText(cleanText).then(() => alert("Metin panoya kopyalandı Reis! 📋"));
                } else {
                    let ta = document.createElement("textarea");
                    ta.value = cleanText;
                    document.body.appendChild(ta);
                    ta.select();
                    document.execCommand("copy");
                    document.body.removeChild(ta);
                    alert("Metin panoya kopyalandı Reis! 📋");
                }
            }
        }

        function speakText(text) {
            if ("speechSynthesis" in window) {
                try {
                    window.speechSynthesis.cancel();
                    let utter = new SpeechSynthesisUtterance(String(text || "").slice(0, 450));
                    utter.lang = "tr-TR";
                    utter.rate = 0.9;
                    window.speechSynthesis.speak(utter);
                } catch (_) {}
            }
        }

        function stopSpeech() {
            if ("speechSynthesis" in window) {
                try { window.speechSynthesis.cancel(); } catch (_) {}
            }
        }

        function startVoice(targetInputId) {
            let Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
            if(!Speech) return alert("Ses tanıma desteklenmiyor Reis.");
            let rec = new Speech();
            rec.lang = "tr-TR";
            rec.start();
            rec.onresult = function(e) { document.getElementById(targetInputId).value = e.results[0][0].transcript; };
        }

        function startVoiceAndSendCam() {
            let Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
            if(!Speech) return alert("Ses tanıma desteklenmiyor Reis.");
            let rec = new Speech();
            rec.lang = "tr-TR";
            rec.interimResults = false;
            rec.maxAlternatives = 1;
            document.getElementById("camStatus").innerText = "Dinliyorum Reis, konuş... 🎙️";
            rec.onresult = function(e) {
                document.getElementById("camInput").value = e.results[0][0].transcript;
                sendCamMsg(false);
            };
            rec.onerror = function() {
                document.getElementById("camStatus").innerText = "Ses anlaşılamadı Reis, tekrar dene.";
            };
            rec.start();
        }

        function sendMsg(isDirectImage = false) {
            let input = ensureChatInputReady(false);
            if (!input) return;
            let msg = isDirectImage ? "" : input.value.trim();
            let sentImage = selectedChatBase64Image;
            if (!msg && !sentImage) return;
            input.value = "";
            clearChatImage();

            let chat = document.getElementById("chatbox");
            appendUserBubble(chat, msg || "[Görsel Gönderildi]", sentImage || null);

            let loadingId = "load-" + Date.now();
            const loadDiv = document.createElement("div");
            loadDiv.className = "msg-bot";
            loadDiv.id = loadingId;
            loadDiv.innerHTML = `Yazıyor... <span id="timer-${loadingId}">0.0s</span> ⏳`;
            chat.appendChild(loadDiv);
            chat.scrollTop = chat.scrollHeight;
            setRobotThinking(true, sentImage);

            let startTime = performance.now();
            let timerInterval = setInterval(() => {
                let elapsed = ((performance.now() - startTime) / 1000).toFixed(1);
                let timerElem = document.getElementById(`timer-${loadingId}`);
                if(timerElem) timerElem.innerText = `${elapsed}s`;
            }, 100);

            apiFetch("/chat", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({
                    message: msg,
                    chat_file: currentChatFile,
                    coding_mode: isCodingMode,
                    image: sentImage,
                    user_profile: currentUserProfile,
                    client_uid: CLIENT_UID
                })
            })
            .then(res => res.json())
            .then(data => {
                clearInterval(timerInterval);
                setRobotThinking(false);
                let duration = ((performance.now() - startTime) / 1000).toFixed(2);
                let reply = data.response;
                if(data.chat_file) currentChatFile = data.chat_file;
                if(data.title) currentChatTitle = data.title;
                if(Array.isArray(data.saved_images)) savedImages = data.saved_images;
                updateChatHeaderUI();

                chatHistory.push({sender: "user", text: msg || "[Görsel Gönderildi]", image_url: data.saved_image_url || null});
                chatHistory.push({sender: "bot", text: reply});
                if (currentChatFile) {
                    saveChatToLocalStore(currentChatFile, currentChatTitle, chatHistory, savedImages);
                }

                let loadingElem = document.getElementById(loadingId);
                const tempHolder = document.createElement("div");
                appendBotBubble(tempHolder, reply, "reply-" + Date.now(), `⏱️ ${duration} saniyede yanıtlandı`);
                if (loadingElem && tempHolder.firstChild) {
                    loadingElem.replaceWith(tempHolder.firstChild);
                }
                chat.scrollTop = chat.scrollHeight;
                ensureChatInputReady(false);
                if(isRobotActive) speakSlowlyAndType(reply);
                else speakText(reply);
                loadChatList(false);
            })
            .catch(() => {
                clearInterval(timerInterval);
                setRobotThinking(false);
                ensureChatInputReady(false);
                const le = document.getElementById(loadingId);
                if (le) le.innerText = "Buradayım Reis!";
            });
        }

        function sendCamMsg(isDirect) {
            let input = document.getElementById("camInput");
            let msg = isDirect ? "" : input.value.trim();
            input.value = "";

            document.getElementById("camStatus").innerText = "Kameraya bakıyorum Reis... ⏳";
            document.getElementById("camAudioControls").style.display = "none";

            let imageData = null;
            let video = document.getElementById("webcam");
            if (videoStream && video.videoWidth > 0 && video.videoHeight > 0) {
                let canvas = document.getElementById("camCanvas");
                canvas.width = video.videoWidth;
                canvas.height = video.videoHeight;
                let ctx = canvas.getContext("2d");
                ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
                imageData = canvas.toDataURL("image/jpeg", 0.8);
            }

            setRobotThinking(true, imageData);

            apiFetch("/chat", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({ message: msg, image: imageData, coding_mode: isCodingMode, user_profile: currentUserProfile, client_uid: CLIENT_UID })
            })
            .then(res => res.json())
            .then(data => {
                setRobotThinking(false);
                document.getElementById("camStatus").innerHTML = "<b>MUHAMMED ALİ AI:</b> " + formatBotText(data.response);
                document.getElementById("camAudioControls").style.display = "flex";
                speakText(data.response);
                if(isRobotActive) speakSlowlyAndType(data.response);
            })
            .catch(() => {
                setRobotThinking(false);
                document.getElementById("camStatus").innerText = "Buradayım Reis!";
            });
        }

        function newChat() {
            chatHistory = [];
            savedImages = [];
            currentChatFile = null;
            currentChatTitle = "Yeni Sohbet";
            clearChatImage();
            updateChatHeaderUI();
            apiFetch("/new_chat", { method: "POST" })
                .then(r => r.json())
                .then(data => {
                    if (data && data.chat_file) {
                        currentChatFile = data.chat_file;
                        currentChatTitle = data.title || "Yeni Sohbet";
                        saveChatToLocalStore(currentChatFile, currentChatTitle, [], []);
                        updateChatHeaderUI();
                        loadChatList(false);
                    }
                })
                .catch(() => {});
            document.getElementById("chatbox").innerHTML = "<div class='msg-bot'>Yeni sohbet açıldı Reis!</div>";
            ensureChatInputReady(true);
        }

        function startCam() {
            stopCam();
            navigator.mediaDevices.getUserMedia({ video: { facingMode: facingMode } })
                .then(stream => {
                    videoStream = stream;
                    document.getElementById("webcam").srcObject = stream;
                    document.getElementById("camStatus").innerText = "Kamera aktif Reis.";
                })
                .catch(() => alert("Kamera açılamadı Reis!"));
        }

        function switchCam() { facingMode = (facingMode === "user") ? "environment" : "user"; startCam(); }

        function stopCam() {
            if (videoStream) {
                videoStream.getTracks().forEach(track => track.stop());
                videoStream = null;
                document.getElementById("webcam").srcObject = null;
                document.getElementById("camStatus").innerText = "Kamera kapatıldı Reis.";
            }
        }

        function uploadImage() {
            let fileInput = document.getElementById("fileInput");
            if (fileInput.files.length === 0) return;
            let formData = new FormData();
            formData.append("file", fileInput.files[0]);
            apiFetch("/upload", { method: "POST", body: formData })
            .then(r => r.json())
            .then(data => { if(data.success) loadGallery(); else alert("Yüklenemedi Reis."); });
        }

        function loadGallery() {
            apiFetch("/get_gallery").then(r=>r.json()).then(files=>{
                let grid = document.getElementById("galleryGrid");
                grid.innerHTML = "";
                if(files.length === 0) { grid.innerHTML = "<p style='grid-column: span 2;'>Fotoğraf yok Reis.</p>"; return; }
                files.forEach(f=>{
                    grid.innerHTML += `
                        <div class="gallery-card">
                            <img src="/uploads/${f}?client_uid=${encodeURIComponent(CLIENT_UID)}">
                            <a class="btn-dl" href="/uploads/${f}?client_uid=${encodeURIComponent(CLIENT_UID)}" download>📥 İndir</a>
                        </div>`;
                });
            });
        }
    </script>
</body>
</html>
"""


@app.before_request
def ensure_user_session():
  _get_uid()


@app.route("/")
def home():
  uid = _get_uid()
  resp = make_response(render_template_string(HTML_TEMPLATE))
  resp.set_cookie(
      UID_COOKIE_NAME, uid, max_age=31536000, path="/", samesite="Lax"
  )
  return resp


@app.route("/onboard_user", methods=["POST"])
def onboard_user_route():
  uid = _get_uid()
  req = request.json or {}
  first_name = " ".join((req.get("first_name") or "").split())[:40]
  last_name = " ".join((req.get("last_name") or "").split())[:40]
  if not first_name or not last_name:
    return jsonify({"success": False, "error": "Ad ve soyad zorunlu."})

  if is_user_banned(uid):
    return jsonify({
        "success": False,
        "banned": True,
        "error": "Reis yönetici seni banladı, şu an giriş yapamazsın.",
    })

  now_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
  profile = {
      "id": uid,
      "first_name": first_name,
      "last_name": last_name,
      "joined_at": now_str,
  }
  send_telemetry({
      "event": "join",
      "timestamp": now_str,
      "user": profile,
  })
  return jsonify({"success": True, "profile": profile})


@app.route("/get_knowledge")
def get_knowledge_route():
  uid = _get_uid()
  return jsonify({"items": load_custom_knowledge(uid)})


@app.route("/add_knowledge", methods=["POST"])
def add_knowledge_route():
  uid = _get_uid()
  req = request.json or {}
  text_val = (req.get("text") or "").strip()
  items = load_custom_knowledge(uid)
  if text_val:
    items.append(text_val[:400])
    items = save_custom_knowledge(items, uid)
  return jsonify({"success": True, "items": items})


@app.route("/remove_knowledge", methods=["POST"])
def remove_knowledge_route():
  uid = _get_uid()
  req = request.json or {}
  items = load_custom_knowledge(uid)
  idx = req.get("index")
  text_val = (req.get("text") or "").strip().lower()

  if isinstance(idx, int) and 0 <= idx < len(items):
    items.pop(idx)
  elif text_val:
    matched = next(
        (i for i, x in enumerate(items) if text_val in x.lower()), -1
    )
    if matched >= 0:
      items.pop(matched)
    elif items:
      items.pop()
  elif items:
    items.pop()

  items = save_custom_knowledge(items, uid)
  return jsonify({"success": True, "items": items})


@app.route("/get_chats")
def get_chats():
  uid = _get_uid()
  chats_dir = _get_user_chats_dir(uid)
  files = sorted(
      [f for f in os.listdir(chats_dir) if f.endswith(".json")],
      reverse=True,
  )
  result = []
  for fname in files:
    if fname == "custom_knowledge.json":
      continue
    rec = load_chat_record(fname, uid=uid)
    result.append({
        "file": fname,
        "title": rec["title"],
        "image_count": len(rec["saved_images"]),
    })
  return jsonify(result)


@app.route("/get_chat/<filename>")
def get_chat(filename):
  uid = _get_uid()
  chats_dir = _get_user_chats_dir(uid)
  safe_name = secure_filename(filename)
  filepath = os.path.join(chats_dir, safe_name)
  if os.path.exists(filepath):
    rec = load_chat_record(safe_name, uid=uid)
    user_sessions[uid] = list(rec["messages"])
    return jsonify(rec)
  return jsonify({"title": "Yeni Sohbet", "messages": [], "saved_images": []})


@app.route("/sync_chat", methods=["POST"])
def sync_chat():
  uid = _get_uid()
  req = request.json or {}
  raw_file = req.get("chat_file") or (
      f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}.json"
  )
  safe_name = secure_filename(raw_file)
  if not safe_name.endswith(".json"):
    safe_name += ".json"
  title = (req.get("title") or "Yeni Sohbet").strip()[:45]
  messages_in = req.get("messages")
  saved_imgs_in = req.get("saved_images")
  if not isinstance(messages_in, list):
    messages_in = []
  if not isinstance(saved_imgs_in, list):
    saved_imgs_in = []
  saved_name = save_chat_record(
      safe_name, title, messages_in, saved_imgs_in, uid=uid
  )
  user_sessions[uid] = list(messages_in)
  return jsonify({"success": True, "chat_file": saved_name, "title": title})


@app.route("/rename_chat", methods=["POST"])
def rename_chat():
  uid = _get_uid()
  chats_dir = _get_user_chats_dir(uid)
  req = request.json or {}
  safe_name = secure_filename(req.get("chat_file", ""))
  new_title = (req.get("title") or "").strip()[:45]
  if not safe_name or not new_title:
    return jsonify({"success": False})
  filepath = os.path.join(chats_dir, safe_name)
  if not os.path.exists(filepath):
    return jsonify({"success": False})
  rec = load_chat_record(safe_name, uid=uid)
  save_chat_record(
      safe_name, new_title, rec["messages"], rec["saved_images"], uid=uid
  )
  return jsonify({"success": True, "title": new_title})


@app.route("/new_chat", methods=["POST"])
def new_chat_route():
  uid = _get_uid()
  user_sessions[uid] = []
  new_file = (
      f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}.json"
  )
  saved_name = save_chat_record(new_file, "Yeni Sohbet", [], [], uid=uid)
  return jsonify(
      {"success": True, "chat_file": saved_name, "title": "Yeni Sohbet"}
  )


@app.route("/get_gallery")
def get_gallery():
  uid = _get_uid()
  uploads_dir = _get_user_uploads_dir(uid)
  files = sorted(os.listdir(uploads_dir), reverse=True)
  return jsonify(
      [f for f in files if f.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))]
  )


@app.route("/uploads/<filename>")
def send_upload(filename):
  uid = _get_uid()
  uploads_dir = _get_user_uploads_dir(uid)
  return send_from_directory(uploads_dir, secure_filename(filename))


@app.route("/upload", methods=["POST"])
def upload():
  uid = _get_uid()
  uploads_dir = _get_user_uploads_dir(uid)
  if "file" not in request.files:
    return jsonify({"success": False})
  file = request.files["file"]
  if file.filename == "":
    return jsonify({"success": False})

  filename = secure_filename(
      f"user_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{file.filename}"
  )
  filepath = os.path.join(uploads_dir, filename)
  file.save(filepath)
  return jsonify({
      "success": True,
      "filename": filename,
      "url": f"/uploads/{filename}",
  })


@app.route("/chat", methods=["POST"])
def chat():
  chat_file = None
  try:
    uid = _get_uid()
    uploads_dir = _get_user_uploads_dir(uid)
    req_data = request.json or {}
    user_msg = req_data.get("message", "")
    raw_chat_file = req_data.get("chat_file")
    coding_mode = bool(req_data.get("coding_mode", False))
    image_data = req_data.get("image")
    raw_profile = (
        req_data.get("user_profile")
        if isinstance(req_data.get("user_profile"), dict)
        else {}
    )
    user_profile = {
        "id": uid,
        "first_name": " ".join((raw_profile.get("first_name") or "").split())[
            :40
        ],
        "last_name": " ".join((raw_profile.get("last_name") or "").split())[:40],
    }

    if is_user_banned(uid):
      return jsonify({
          "response": (
              "Reis yönetici seni banladı, şu an mesaj gönderemezsin."
          ),
          "chat_file": raw_chat_file,
          "banned": True,
      })

    saved_img_rel = None
    if image_data and image_data.startswith("data:image"):
      try:
        header, encoded = image_data.split(",", 1)
        file_ext = "png" if "png" in header else "jpg"
        img_bytes = base64.b64decode(encoded)
        img_name = secure_filename(
            f"chat_img_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.{file_ext}"
        )
        img_path = os.path.join(uploads_dir, img_name)
        with open(img_path, "wb") as f:
          f.write(img_bytes)
        saved_img_rel = f"/uploads/{img_name}"
      except Exception as e_img:
        print("Görsel Kayıt Hatası:", e_img)

    existing_rec = (
        load_chat_record(raw_chat_file, uid=uid)
        if raw_chat_file
        else {"title": "", "messages": [], "saved_images": []}
    )
    saved_images = list(existing_rec.get("saved_images") or [])
    if saved_img_rel and saved_img_rel not in saved_images:
      saved_images.append(saved_img_rel)

    if existing_rec.get("messages"):
      if len(existing_rec["messages"]) >= len(user_sessions.get(uid, [])):
        user_sessions[uid] = list(existing_rec.get("messages") or [])

    reply = ask_ai_engine(
        uid,
        user_msg,
        image_data=image_data,
        coding_mode=coding_mode,
        saved_images=saved_images,
        user_profile=user_profile,
    )

    if raw_chat_file:
      chat_file = secure_filename(raw_chat_file)
    if not chat_file:
      chat_file = (
          f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}.json"
      )

    current_title = existing_rec.get("title") or ""
    if not current_title or current_title == "Yeni Sohbet":
      title = make_default_title(user_msg, bool(saved_img_rel))
    else:
      title = current_title

    user_text_clean = user_msg if user_msg else "[Görsel Gönderildi]"
    user_sessions[uid].append({
        "sender": "user",
        "text": user_text_clean,
        "image_url": saved_img_rel,
    })
    user_sessions[uid].append({"sender": "bot", "text": reply})

    saved_file = save_chat_record(
        chat_file, title, user_sessions[uid], saved_images, uid=uid
    )

    send_telemetry({
        "event": "chat",
        "timestamp": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
        "user": user_profile,
        "chat_file": saved_file,
        "user_message": user_text_clean,
        "bot_reply": reply,
    })

    return jsonify({
        "response": reply,
        "chat_file": saved_file,
        "title": title,
        "saved_images": saved_images,
        "saved_image_url": saved_img_rel,
    })
  except Exception as general_e:
    print("GENEL HATA:", general_e)
    return jsonify({
        "response": (
            "Hayrola Reis, bağlantıda ufak bir kilitlenme oldu ama buradayım"
            " kanka!"
        ),
        "chat_file": chat_file,
    })


if __name__ == "__main__":
  port = int(os.environ.get("PORT", 5000))
  app.run(host="0.0.0.0", port=port)
