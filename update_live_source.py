#!/usr/bin/env python3
"""电视直播源更新+托管（Altare 云服务器版）。

拉取山东电信 m3u，失败回退本地缓存，去重、追加额外频道，
输出 live.m3u 并通过 HTTP 提供给电视软件订阅。

配置：同目录 config.json
{
  "source_url": "山东电信源地址",
  "extra_channels": [{"name": "上海五星体育", "group": "体育", "url": "..."}],
  "port": 8080,
  "refresh_hours": 6,
  "min_channels": 20
}
环境变量 SOURCE_URL 可覆盖 config.json。
"""
import json
import os
import re
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / "config.json"
CACHE_PATH = BASE / "cache-source.m3u"
OUTPUT_PATH = BASE / "live.m3u"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"


def load_config():
    cfg = {"source_url": "", "extra_channels": [], "port": 8080,
           "refresh_hours": 6, "min_channels": 20}
    if CONFIG_PATH.exists():
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    if os.environ.get("SOURCE_URL"):
        cfg["source_url"] = os.environ["SOURCE_URL"]
    if os.environ.get("PORT"):
        cfg["port"] = int(os.environ["PORT"])
    return cfg


def parse_m3u(text):
    channels, pending = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            name = line.rsplit(",", 1)[-1].strip() if "," in line else ""
            pending = {"name": name, "extinf": line, "url": ""}
        elif line.startswith("#"):
            continue
        elif pending is not None:
            pending["url"] = line
            if pending["name"] and pending["url"]:
                channels.append(pending)
            pending = None
    return channels


def fetch_source(cfg):
    url = cfg["source_url"]
    if url and "在此填" not in url:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20) as resp:
                text = resp.read().decode("utf-8", "replace")
            if len(parse_m3u(text)) < cfg["min_channels"]:
                raise ValueError("频道数低于下限，疑似源异常")
            CACHE_PATH.write_text(text, encoding="utf-8")
            return text, "在线源"
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 在线拉取失败: {e}", flush=True)
    if CACHE_PATH.exists():
        return CACHE_PATH.read_text(encoding="utf-8"), "本地缓存（回退）"
    raise RuntimeError("无在线源且无缓存，未生成文件")


def build_playlist(cfg):
    text, used = fetch_source(cfg)
    parsed = parse_m3u(text)
    if not parsed:
        raise RuntimeError("源里无有效频道，未覆盖现有文件")
    seen, channels, dup = set(), [], 0
    for ch in parsed:
        key = ch["name"].strip().lower() + "|" + ch["url"].strip()
        if key in seen:
            dup += 1
        else:
            seen.add(key)
            channels.append(ch)
    telecom_count = len(channels)
    # 网络频道源：虎牙/斗鱼/B站/咪咕/电影轮播等公网频道，按分组过滤
    net_added = 0
    for src in cfg.get("extra_sources", []):
        try:
            req = urllib.request.Request(src["url"], headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=25) as resp:
                net_text = resp.read().decode("utf-8-sig", "replace")
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 网络源拉取失败 {src.get('name')}: {e}", flush=True)
            continue
        groups = src.get("groups") or []
        for ch in parse_m3u(net_text):
            m = re.search(r'group-title="([^"]*)"', ch["extinf"])
            grp = m.group(1) if m else ""
            if groups and not any(g in grp for g in groups):
                continue
            key = ch["name"].strip().lower() + "|" + ch["url"].strip()
            if key not in seen:
                seen.add(key)
                channels.append(ch)
                net_added += 1
    extra_added = 0
    for ex in cfg.get("extra_channels", []):
        if not ex.get("name") or not ex.get("url") or "在此填" in ex["url"]:
            continue
        key = ex["name"].strip().lower() + "|" + ex["url"].strip()
        if key not in seen:
            seen.add(key)
            group = ex.get("group") or "额外频道"
            channels.append({
                "name": ex["name"],
                "extinf": f'#EXTINF:-1 group-title="{group}",{ex["name"]}',
                "url": ex["url"],
            })
            extra_added += 1
    old_keys = set()
    if OUTPUT_PATH.exists():
        for old in parse_m3u(OUTPUT_PATH.read_text(encoding="utf-8")):
            old_keys.add(old["name"].strip().lower() + "|" + old["url"].strip())
        OUTPUT_PATH.replace(BASE / "live.prev.m3u")
    new_keys = {c["name"].strip().lower() + "|" + c["url"].strip() for c in channels}
    out = "#EXTM3U\n" + "".join(f"{c['extinf']}\n{c['url']}\n" for c in channels)
    OUTPUT_PATH.write_text(out, encoding="utf-8")
    # 分拆订阅：telecom=第一版(电信+五星)，net=网络频道，all=全部
    telecom = channels[:telecom_count] + channels[telecom_count+net_added:]
    net = channels[telecom_count:telecom_count+net_added]
    (BASE/"telecom.m3u").write_text("#EXTM3U\n"+"".join(f"{c['extinf']}\n{c['url']}\n" for c in telecom),encoding="utf-8")
    (BASE/"net.m3u").write_text("#EXTM3U\n"+"".join(f"{c['extinf']}\n{c['url']}\n" for c in net),encoding="utf-8")
    stats = {
        "source": used, "total": len(channels), "parsed": len(parsed),
        "deduped": dup, "extra_added": extra_added, "net_added": net_added,
        "added": len(new_keys - old_keys), "removed": len(old_keys - new_keys),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    print(f"[ok] {stats}", flush=True)
    return stats


STATS = {}


def refresh_loop(cfg):
    while True:
        try:
            STATS.update(build_playlist(cfg))
        except Exception as e:  # noqa: BLE001
            print(f"[error] 更新失败，保留旧源: {e}", flush=True)
        time.sleep(max(1, cfg["refresh_hours"]) * 3600)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        files = {"/": OUTPUT_PATH, "/live.m3u": OUTPUT_PATH, "/live.txt": OUTPUT_PATH,
                 "/all.m3u": OUTPUT_PATH, "/telecom.m3u": BASE/"telecom.m3u",
                 "/net.m3u": BASE/"net.m3u"}
        if self.path in files:
            target = files[self.path]
            if target.exists():
                body = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "audio/x-mpegurl; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(503)
            self.end_headers()
            self.wfile.write("直播源尚未生成".encode())
        elif self.path == "/status":
            body = json.dumps(STATS, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    cfg = load_config()
    threading.Thread(target=refresh_loop, args=(cfg,), daemon=True).start()
    print(f"直播源服务启动，端口 {cfg['port']}，每 {cfg['refresh_hours']} 小时更新", flush=True)
    HTTPServer(("0.0.0.0", cfg["port"]), Handler).serve_forever()
