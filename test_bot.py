"""Quick test: verify bot API connectivity and message reception."""
import json, requests, os
from dotenv import load_dotenv
load_dotenv()

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

results = []

# 1) Bot identity
me = requests.get(f"https://api.telegram.org/bot{TOKEN}/getMe").json()
results.append(f"Bot OK: {me.get('ok')} | Name: {me.get('result',{}).get('username','?')}")

# 2) Fetch updates
resp = requests.get(
    f"https://api.telegram.org/bot{TOKEN}/getUpdates",
    params={"timeout": 10, "allowed_updates": '["message","channel_post"]'},
    timeout=15,
)
data = resp.json()
results.append(f"Updates OK: {data.get('ok')} | Count: {len(data.get('result', []))}")

for u in data.get("result", []):
    uid = u["update_id"]
    if "message" in u:
        m = u["message"]
        results.append(f"  [{uid}] TYPE=message | CHAT={m['chat']['id']} | TEXT={m.get('text','(none)')[:100]}")
    elif "channel_post" in u:
        m = u["channel_post"]
        results.append(f"  [{uid}] TYPE=channel_post | CHAT={m['chat']['id']} | TEXT={m.get('text','(none)')[:100]}")
    else:
        results.append(f"  [{uid}] TYPE={[k for k in u.keys() if k != 'update_id']}")

if not data.get("result"):
    results.append("NO UPDATES FOUND.")
    results.append(f"Expected CHAT_ID: {CHAT_ID}")
    results.append("Possible: messages already consumed by previous getUpdates, or bot lacks channel read permission")

output = "\n".join(results)
print(output)
with open("test_result.txt", "w", encoding="utf-8") as f:
    f.write(output)
