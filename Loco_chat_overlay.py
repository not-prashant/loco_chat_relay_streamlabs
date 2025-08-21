import time
import threading
import json
from collections import deque

from flask import Flask, Response, jsonify, make_response

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC



# ==============================
# CONFIG
# ==============================
STREAM_URL = "https://loco.com/streamers/gambitislive"

CHAT_ITEM_SEL = "div.loco-chat-message-el-container"
USERNAME_SEL = ".loco-chat-message-user-name"
MESSAGE_TEXT_SEL = ".chat-elements-item span"

WINDOW_WIDTH = 1400
WINDOW_HEIGHT = 900
RECENT_BUFFER_SIZE = 100

# ==============================
# APP STATE
# ==============================
app = Flask(__name__)
messages = deque(maxlen=RECENT_BUFFER_SIZE)
messages_lock = threading.Lock()


def add_message(msg):
    with messages_lock:
        messages.append(msg)


def get_message_snapshot():
    with messages_lock:
        return list(messages)


# ==============================
# HTML OVERLAY
# ==============================
HTML_PAGE = """
<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>OBS Chat Overlay</title>
  <style>
    html, body {
      margin: 0; padding: 0;
      background: transparent;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Arial, sans-serif;
    }
    #chat {
      box-sizing: border-box;
      width: 100vw;
      height: 100vh;
      padding: 12px 16px;
      display: flex;
      flex-direction: column;
      justify-content: flex-end;
      gap: 8px;
    }
    .line {
      display: inline-block;
      font-size: 18px;
      line-height: 1.35;
      color: #ffffff;
      padding: 8px 12px;
      background: rgba(0,0,0,0.35);
      border-radius: 12px;
      backdrop-filter: blur(2px);
      -webkit-backdrop-filter: blur(2px);
      max-width: 80%;
      word-break: break-word;
    }
    .name {
      font-weight: 700;
      opacity: 0.95;
      margin-right: 8px;
    }
    .msg {
      opacity: 0.95;
    }
  </style>
</head>
<body>
  <div id="chat"></div>
  <script>
    const chat = document.getElementById('chat');

    function addLine(user, text) {
      const div = document.createElement('div');
      div.className = 'line';
      div.innerHTML = '<span class="name">' + escapeHtml(user) + ':</span>' +
                      '<span class="msg">' + escapeHtml(text) + '</span>';
      chat.appendChild(div);
      chat.scrollTop = chat.scrollHeight;
      while (chat.childNodes.length > 150) chat.removeChild(chat.firstChild);
    }

    function escapeHtml(s) {
      return s.replace(/[&<>"']/g, m => ({
        '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
      }[m]));
    }

    fetch('/history')
      .then(r => r.json())
      .then(arr => { arr.forEach(([u, t]) => addLine(u, t)) })
      .catch(()=>{});

    const es = new EventSource('/events');
    es.onmessage = (e) => {
      try {
        const { user, text } = JSON.parse(e.data);
        addLine(user, text);
      } catch (err) { console.error(err); }
    };
  </script>
</body>
</html>
"""


@app.route("/")
def index():
    resp = make_response(HTML_PAGE)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/history")
def history():
    return jsonify(get_message_snapshot())


@app.route("/events")
def sse():
    def event_stream(last_idx=[0]):
        while True:
            snapshot = get_message_snapshot()
            if len(snapshot) > last_idx[0]:
                for user, text in snapshot[last_idx[0]:]:
                    yield f"data: {json.dumps({'user': user, 'text': text})}\n\n"
                last_idx[0] = len(snapshot)
            time.sleep(0.5)

    return Response(event_stream(), mimetype="text/event-stream")


# ==============================
# SELENIUM SCRAPER THREAD
# ==============================
def run_scraper():
    print("🚀 Scraper thread started")
    while True:
        driver = None
        try:
            chrome_options = Options()
            chrome_options.add_experimental_option("excludeSwitches", ["enable-logging"])
            chrome_options.add_argument("--log-level=3")

            # Run headless
            chrome_options.add_argument("--headless=new")
            chrome_options.add_argument("--disable-gpu")
            chrome_options.add_argument("--no-sandbox")
            chrome_options.add_argument("--disable-dev-shm-usage")
            chrome_options.add_argument("--disable-software-rasterizer")
            chrome_options.add_argument("--disable-webgl")
            chrome_options.add_argument("--disable-webgl2")
            chrome_options.add_argument("--disable-logging")
            chrome_options.add_argument("--mute-audio")

            service = Service()
            driver = webdriver.Chrome(service=service, options=chrome_options)

            driver.set_window_size(WINDOW_WIDTH, WINDOW_HEIGHT)
            driver.get(STREAM_URL)
            print("🌐 Loaded:", driver.current_url)

            WebDriverWait(driver, 30).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, CHAT_ITEM_SEL))
            )
            print("✅ Chat loaded")

            seen = set()

            def extract_messages():
                items = driver.find_elements(By.CSS_SELECTOR, CHAT_ITEM_SEL)
                for el in items:
                    try:
                        user = el.find_element(By.CSS_SELECTOR, USERNAME_SEL).text.strip()
                        spans = el.find_elements(By.CSS_SELECTOR, MESSAGE_TEXT_SEL)
                        if len(spans) < 3:
                            continue
                        text = spans[-1].text.strip()
                        if not user or not text:
                            continue
                        key = f"{user}|{text}"
                        if key not in seen:
                            seen.add(key)
                            yield (user, text)
                    except Exception:
                        continue

            while True:
                for (user, text) in extract_messages():
                    print(f"📩 {user}: {text}")
                    add_message((user, text))
                time.sleep(1.0)

        except Exception as e:
            print("⚠️ Scraper error:", e)
            try:
                if driver:
                    driver.quit()
            except Exception:
                pass
            time.sleep(3)
            continue


def start_threads():
    t = threading.Thread(target=run_scraper, daemon=True)
    t.start()


if __name__ == "__main__":
    start_threads()
    app.run(host="127.0.0.1", port=5000, debug=False, use_reloader=False, threaded=True)
