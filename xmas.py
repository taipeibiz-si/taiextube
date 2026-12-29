"""
聖誕特輯 Tube：用 xmas.json 裡的關鍵字搜尋 YouTube，整理熱門聖誕影片，產生 docs/xmas.html。
每 3 小時才真的去搜尋一次（掛在新聞牆的每小時排程裡，其他時間直接跳過）。

用法：python xmas.py        （加 --force 可以不管間隔，馬上搜尋）
"""

import hashlib
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).parent
CONFIG = ROOT / "xmas.json"
DATA_FILE = ROOT / "data" / "xmas.json"
TW = timezone(timedelta(hours=8))
EVERY_HOURS = 3
PER_CAT = 120

try:
    from curl_cffi import requests as http
    session = http.Session(impersonate="chrome")
except ImportError:
    import requests as http
    session = http.Session()
    session.headers["User-Agent"] = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")
session.headers["Accept-Language"] = "zh-TW,zh;q=0.9,en;q=0.8"
session.cookies.set("SOCS", "CAI", domain=".youtube.com")

try:
    from opencc import OpenCC
    _cc = OpenCC("s2twp")
    to_tw = lambda s: _cc.convert(s).replace("臺", "台")
except Exception:
    to_tw = lambda s: s


def fetch(url, tries=3):
    for i in range(tries):
        try:
            r = session.get(url, timeout=25)
            if r.status_code == 200:
                return r.text
            msg = f"HTTP {r.status_code}"
        except Exception as e:
            msg = f"{type(e).__name__}: {str(e)[:100]}"
        print(f"  第 {i + 1} 次失敗：{msg}")
        time.sleep(3 + i * 3)
    return None


def load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def text(node):
    if not isinstance(node, dict):
        return ""
    if "simpleText" in node:
        return node["simpleText"]
    return "".join(r.get("text", "") for r in node.get("runs", []))


def walk(node):
    """在 YouTube 搜尋頁的資料裡找出所有影片。"""
    if isinstance(node, dict):
        if "videoRenderer" in node:
            yield node["videoRenderer"]
        for v in node.values():
            yield from walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk(v)


def to_number(s):
    """「12萬次觀看」「1,234,567 views」「1.2M views」→ 數字"""
    s = s.replace(",", "").replace(" ", "")
    m = re.search(r"([\d.]+)(萬|億|K|M|B)?", s, re.I)
    if not m:
        return 0
    n = float(m.group(1))
    unit = (m.group(2) or "").upper()
    return int(n * {"萬": 1e4, "億": 1e8, "K": 1e3, "M": 1e6, "B": 1e9}.get(unit, 1))


def to_seconds(s):
    parts = [int(p) for p in s.split(":") if p.isdigit()]
    sec = 0
    for p in parts:
        sec = sec * 60 + p
    return sec


AGO = [(r"(\d+)\s*(秒|second)", 1 / 86400), (r"(\d+)\s*(分鐘|minute)", 1 / 1440),
       (r"(\d+)\s*(小時|hour)", 1 / 24), (r"(\d+)\s*(天|day)", 1), (r"(\d+)\s*(週|week)", 7),
       (r"(\d+)\s*(個月|month)", 30), (r"(\d+)\s*(年|year)", 365)]


def days_ago(s):
    for pat, mult in AGO:
        m = re.search(pat, s, re.I)
        if m:
            return int(m.group(1)) * mult
    return None


def search(query, live=False):
    url = ("https://www.youtube.com/results?hl=zh-TW&gl=TW&search_query=" + quote(query)
           + ("&sp=EgJAAQ%3D%3D" if live else ""))   # sp=EgJAAQ：只搜尋「直播中」
    page = fetch(url)
    if not page:
        return []
    m = re.search(r"var ytInitialData\s*=\s*(\{.*?\});\s*</script>", page, re.S)
    if not m:
        print("  找不到搜尋結果（YouTube 頁面格式可能變了）")
        return []
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        print("  搜尋結果解析失敗")
        return []
    out = []
    for v in walk(data):
        vid = v.get("videoId")
        length = text(v.get("lengthText"))
        if not vid or v.get("upcomingEventData"):   # 還沒開始的預告直播不要
            continue
        if not length:
            # 沒有長度的是直播：確認真的「正在直播」
            marks = json.dumps(v.get("badges", [])) + json.dumps(v.get("thumbnailOverlays", []))
            if live and "LIVE" in marks.upper():
                out.append({"id": vid, "title": text(v.get("title")),
                            "channel": text(v.get("ownerText")) or text(v.get("longBylineText")),
                            "watching": to_number(text(v.get("viewCountText")))})
            continue
        if live:
            continue
        out.append({
            "id": vid,
            "title": text(v.get("title")),
            "channel": text(v.get("ownerText")) or text(v.get("longBylineText")),
            "views": to_number(text(v.get("viewCountText"))),
            "ago": days_ago(text(v.get("publishedTimeText"))),
            "sec": to_seconds(length),
        })
    return out


CITIES = ["台北", "臺北", "新北", "基隆", "桃園", "新竹", "苗栗", "台中", "臺中", "彰化", "南投",
          "雲林", "嘉義", "台南", "臺南", "高雄", "屏東", "宜蘭", "花蓮", "台東", "臺東", "澎湖", "金門", "馬祖"]


def find_city(title):
    """取標題裡最先出現的城市；「大台北」不算台北。"""
    t = title.replace("大台北", "").replace("大臺北", "")
    hits = [(t.find(c), c) for c in CITIES if c in t]
    return min(hits)[1].replace("臺", "台") if hits else ""


def find_kind(cfg, title):
    for key, _label, pat in cfg.get("event_kinds", []):
        if re.search(pat, title, re.I):
            return key
    return ""


def events(cfg, old, now):
    """「活動情報」：用 Google 新聞找台灣各地的聖誕市集、點燈、大餐消息。"""
    must = re.compile(cfg.get("events_must", "聖誕|耶誕"), re.I)
    bad = [w.lower() for w in cfg.get("exclude", []) + cfg.get("events_exclude", [])]
    def ok(title, src):
        text = (title + " " + src).lower()
        return must.search(title) and not any(w in text for w in bad)
    merged = {e["link"]: {**e, "city": find_city(e["title"]), "kind": find_kind(cfg, e["title"])}
              for e in old if ok(e["title"], e.get("source", ""))}
    for url in cfg.get("events", []):
        raw = fetch(url, tries=2)
        if not raw:
            continue
        try:
            root = ET.fromstring(raw.encode("utf-8"))
        except ET.ParseError:
            continue
        n = 0
        for it in root.iter("item"):
            title = (it.findtext("title") or "").strip()
            link = (it.findtext("link") or "").strip()
            src = (it.findtext("source") or "").strip()
            if src and title.endswith(" - " + src):
                title = title[: -len(src) - 3].strip()
            try:
                when = parsedate_to_datetime(it.findtext("pubDate")).astimezone(TW)
            except Exception:
                continue
            if not title or not link or not ok(title, src):
                continue
            merged.setdefault(link, {"title": title, "link": link, "source": src, "kind": find_kind(cfg, title),
                                     "time": when.isoformat(timespec="minutes"),
                                     "city": find_city(title)})
            n += 1
        print(f"[活動情報] 取得 {n} 則")
    cutoff = (now - timedelta(days=30)).isoformat()
    out, seen = [], set()
    for e in sorted(merged.values(), key=lambda e: e["time"], reverse=True):
        key = re.sub(r"[\s\W_]+", "", e["title"])
        if e["time"] < cutoff or key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out[:300]


def lives(cfg, old):
    """聖誕直播：芬蘭聖誕老人村等 24 小時直播。直播會換網址，所以每次都重新找。"""
    lc = cfg.get("live", {})
    must = re.compile(lc.get("must", "聖誕|Christmas|Santa"), re.I)
    badges = [(re.compile(p, re.I), label) for p, label in lc.get("badges", [[lc.get("prefer", "Santa Claus Village|Rovaniemi"), "🎅 聖誕老人村・北極圈"]])]
    bad = [w.lower() for w in cfg.get("exclude", [])]
    found, ok = {}, 0
    for q in lc.get("queries", []):
        print(f"[節慶直播] {q}")
        got = search(q, live=True)
        if got:
            ok += 1
        n = 0
        for v in got:
            t = v["title"]
            if not must.search(t) or any(w in t.lower() for w in bad):
                continue
            v["title"] = to_tw(t)
            hit = [i for i, (pat, _l) in enumerate(badges) if pat.search(t + " " + v["channel"])]
            v["rank"] = hit[0] if hit else len(badges)
            v["badge"] = badges[hit[0]][1] if hit else ""
            v["top"] = bool(hit)
            found.setdefault(v["id"], v)
            n += 1
        print(f"  正在直播 {len(got)} 個，留下 {n} 個")
        time.sleep(1.5)
    if not found:
        print("  這次沒找到直播，保留上次的清單")
        return old
    return sorted(found.values(), key=lambda v: (v["rank"], -v["watching"]))[:40]


def main():
    cfg = load(CONFIG, {})
    old = load(DATA_FILE, {})
    now = datetime.now(TW)
    last = old.get("updated")
    # 設定檔改過就馬上重新搜尋，不用等 3 小時
    cfg_hash = hashlib.md5(CONFIG.read_bytes()).hexdigest() if CONFIG.exists() else ""
    force = "--force" in sys.argv or cfg_hash != old.get("config")
    if not force and last and now - datetime.fromisoformat(last) < timedelta(hours=EVERY_HOURS):
        print(f"聖誕特輯：距離上次搜尋不到 {EVERY_HOURS} 小時，這次跳過")
        return
    until = cfg.get("until", "")
    active = now.month == 12 or (until and now.date().isoformat() <= until) or (now.month == 1 and now.day <= 6)
    if not force and not cfg.get("always_on") and not active:
        print(f"節慶特輯：不在 12/1～{until or '1/6'} 之間，不更新")
        return

    must = re.compile(cfg.get("must", "聖誕|耶誕|Christmas|Xmas"), re.I)
    bad = [w.lower() for w in cfg.get("exclude", [])]
    videos = {v["id"]: v for v in old.get("videos", [])}
    ok = 0
    for cat in cfg.get("categories", []):
        cat_must = re.compile(cat["must"], re.I) if cat.get("must") else must
        cat_also = re.compile(cat["must_also"], re.I) if cat.get("must_also") else None
        cat_bad = bad + [w.lower() for w in cat.get("exclude", [])]
        for q in cat["queries"]:
            print(f"[{cat['name']}] {q}")
            got = search(q)
            if got:
                ok += 1
            kept = 0
            for v in got:
                t = v["title"]
                if not cat_must.search(t) or any(w in t.lower() for w in cat_bad):
                    continue
                if cat_also and not cat_also.search(t):
                    continue
                if cat.get("min_sec") and v["sec"] < cat["min_sec"]:
                    continue
                if cat.get("max_sec") and v["sec"] > cat["max_sec"]:
                    continue
                pub = (now - timedelta(days=v["ago"])).date().isoformat() if v["ago"] is not None else ""
                item = videos.get(v["id"], {})
                videos[v["id"]] = {
                    "id": v["id"], "title": to_tw(t), "channel": v["channel"],
                    "views": max(v["views"], item.get("views", 0)),
                    "sec": v["sec"], "published": pub or item.get("published", ""),
                    # 360° 這種有自己 must 的分類優先，其他分類先搶到的就歸那一類
                    "cat": cat["name"] if cat.get("must") else item.get("cat", cat["name"]),
                    "seen": item.get("seen", now.date().isoformat()),
                }
                kept += 1
            print(f"  找到 {len(got)} 支，留下 {kept} 支")
            time.sleep(1.5)

    if ok == 0 and old.get("videos"):
        print("這次全部搜尋失敗，保留上次的資料")
        items = old["videos"]
    else:
        rules = {c["name"]: c for c in cfg.get("categories", [])}
        by_cat = {}
        for v in sorted(videos.values(), key=lambda v: v["views"], reverse=True):
            rule = rules.get(v["cat"], {})
            if any(w.lower() in v["title"].lower() for w in rule.get("exclude", [])):
                continue   # 分類排除的字（之前抓到的也清掉）
            if rule.get("max_days") and v.get("published"):
                if v["published"] < (now - timedelta(days=rule["max_days"])).date().isoformat():
                    continue   # 太舊的不要
            v["tw"] = bool(rule.get("prefer") and re.search(rule["prefer"], v["title"], re.I))
            by_cat.setdefault(v["cat"], []).append(v)
        # 有 prefer 的分類：台灣的排前面
        for name, lst in by_cat.items():
            lst.sort(key=lambda v: (not v.get("tw"), -v["views"]))
        items = [v for lst in by_cat.values() for v in lst[:PER_CAT]]

    news = events(cfg, old.get("events", []), now)
    live = lives(cfg, old.get("live", []))

    DATA_FILE.parent.mkdir(exist_ok=True)
    DATA_FILE.write_text(json.dumps({"updated": now.isoformat(timespec="minutes"), "config": cfg_hash,
                                     "videos": items,
                                     "events": news, "live": live}, ensure_ascii=False, indent=0), encoding="utf-8")
    payload = json.dumps({"kinds": [[k, label] for k, label, _p in cfg.get("event_kinds", [])],
                          "cats": [{"name": c["name"], "icon": c.get("icon", "🎄"), "note": c.get("note", ""),
                                    "season": c.get("season", "xmas")}
                                   for c in cfg.get("categories", [])], "videos": items,
                          "events": news, "live": live},
                         ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    page = (ROOT / "xmas_template.html").read_text(encoding="utf-8")
    page = page.replace("__DATA__", payload).replace("__UPDATED__", now.strftime("%Y/%m/%d %H:%M"))
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "xmas.html").write_text(page, encoding="utf-8")
    print(f"聖誕特輯：{ok} 個搜尋成功，共 {len(items)} 支影片、{len(news)} 則活動情報、{len(live)} 個直播，已產生 docs/xmas.html")


if __name__ == "__main__":
    main()
