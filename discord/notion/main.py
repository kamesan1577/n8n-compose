"""
Discord → n8n 中継ボット（! プレフィックス・バッチ対応・タイムアウト修正版）

.env に設定:
DISCORD_TOKEN=…
N8N_WEBHOOK_URL=…
# 必要なら CUSTOM_HEADERS={"Authorization":"Bearer …"}
"""

import os
import json
import logging
import asyncio
from typing import Dict, List, Optional
from datetime import datetime, timedelta, timezone

import discord                # pip install discord.py
import requests               # pip install requests
from dotenv import load_dotenv  # pip install python-dotenv

# ── 環境変数読み込み ─────────────────────────
load_dotenv()
DISCORD_TOKEN   = os.getenv("DISCORD_TOKEN")
N8N_WEBHOOK_URL = os.getenv("N8N_WEBHOOK_URL")
CUSTOM_HEADERS  = os.getenv("CUSTOM_HEADERS")
if not DISCORD_TOKEN or not N8N_WEBHOOK_URL:
    raise RuntimeError(".env に DISCORD_TOKEN / N8N_WEBHOOK_URL を設定してください")

HEADERS = (json.loads(CUSTOM_HEADERS) if CUSTOM_HEADERS else {}) | {"Content-Type": "application/json"}

# ── Discord クライアント設定 ───────────────────
intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

# ── バッチ管理用クラス ─────────────────────────
class BatchSession:
    def __init__(self):
        self.title: Optional[str] = None
        self.body: List[str]     = []
        self.atts: List[dict]    = []
        self.last_ts: datetime   = datetime.now(timezone.utc)
        self.author: str = ""
        self.author_id: str = ""

    def append(self, msg: discord.Message):
        txt = msg.content.strip()
        self.atts.extend(_atts_to_json(msg.attachments))
        # メッセージの created_at は timezone-aware
        self.last_ts = msg.created_at
        self.author   = str(msg.author)
        self.author_id= str(msg.author.id)
        if self.title is None:
            self.title = txt or "(no title)"
        else:
            self.body.append(txt)

    def payload(self, ch: discord.abc.GuildChannel) -> dict:
        return {
            "title":           self.title,
            "content":         "\n".join(self.body).strip(),
            "channel_name":    ch.name,
            "channel_id":      str(ch.id),
            "author_username": self.author,
            "author_id":       self.author_id,
            "timestamp":       self.last_ts.isoformat(),
            "attachments":     self.atts,
        }

# チャンネルID → セッション
sessions: Dict[int, BatchSession] = {}

# ── タイムアウトチェックタスク ───────────────────
async def check_timeouts():
    await client.wait_until_ready()
    while not client.is_closed():
        now = datetime.now(timezone.utc)
        to_remove = []
        for cid, sess in sessions.items():
            # timezone-aware 同士の比較に修正
            if now - sess.last_ts > timedelta(minutes=10):
                ch = client.get_channel(cid)
                if ch:
                    await ch.send("⚠️ 10分間メッセージがなかったためバッチをタイムアウトしました。")
                payload = sess.payload(ch)
                logging.info("⏱ Timeout POST JSON: %s", json.dumps(payload, ensure_ascii=False))
                try:
                    _post_to_n8n(payload)
                except Exception:
                    logging.exception("Timeout POST failed")
                to_remove.append(cid)
        for cid in to_remove:
            sessions.pop(cid, None)
        await asyncio.sleep(60)  # 1分ごとにチェック

@client.event
async def on_ready():
    logging.info("Logged in as %s (id: %s)", client.user, client.user.id)
    # タイムアウト監視タスクを起動
    client.loop.create_task(check_timeouts())

@client.event
async def on_message(msg: discord.Message):
    if msg.author.bot:
        return

    text = msg.content.strip()
    cid  = msg.channel.id

    def is_cmd(cmds):
        return text.lower() in (f"!{c}" for c in cmds)

    # --- バッチ開始 ---
    if is_cmd(("start", "st")):
        sessions[cid] = BatchSession()
        await msg.channel.send("✅ バッチモード開始しました！`!end`までをまとめます。")
        logging.info("➡️ Batch START in #%s", msg.channel.name)
        return

    # --- バッチ終了 ---
    if is_cmd(("end", "en")):
        sess = sessions.pop(cid, None)
        if sess:
            await msg.channel.send("📤 バッチモード終了。まとめて送信します…")
            payload = sess.payload(msg.channel)
            logging.info("➡️ Batch END POST JSON: %s", json.dumps(payload, ensure_ascii=False))
            try:
                _post_to_n8n(payload)
            except Exception:
                logging.exception("Batch END POST failed")
        else:
            await msg.channel.send("⚠️ バッチは開始されていません。`!start`で開始してください。")
        return

    # --- バッチ中は蓄積のみ ---
    if cid in sessions:
        sessions[cid].append(msg)
        return

    # --- 通常メッセージは即時送信 ---
    payload = _single_payload(msg)
    logging.info("➡️ Single POST JSON: %s", json.dumps(payload, ensure_ascii=False))
    try:
        _post_to_n8n(payload)
    except Exception:
        logging.exception("Single POST failed")

# ── ユーティリティ関数 ─────────────────────────
def _atts_to_json(atts: List[discord.Attachment]) -> List[dict]:
    return [
        {"filename": a.filename, "url": a.url, "size": a.size, "content_type": a.content_type}
        for a in atts
    ]

def _single_payload(m: discord.Message) -> dict:
    txt = m.content.strip()
    return {
        "title":           txt or "(no title)",
        "content":         "",
        "channel_name":    m.channel.name,
        "channel_id":      str(m.channel.id),
        "author_username": str(m.author),
        "author_id":       str(m.author.id),
        "timestamp":       m.created_at.isoformat(),
        "attachments":     _atts_to_json(m.attachments),
    }

def _post_to_n8n(data: dict):
    resp = requests.post(N8N_WEBHOOK_URL, headers=HEADERS, json=data, timeout=10)
    resp.raise_for_status()

# ── 実行エントリポイント ───────────────────────
if __name__ == "__main__":
    client.run(DISCORD_TOKEN)
