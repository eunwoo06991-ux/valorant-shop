"""스킨 번들마다 VALORANT 공식 유튜브 채널의 트레일러(시네마틱) 영상을 찾아 둬요.

영상은 복사하지 않고 유튜브 영상 ID만 저장해요 (웹앱은 유튜브 플레이어로 재생).
공식 채널(VALORANT) 영상 중 제목에 번들 이름이 들어간 것만 인정해요. 못 찾으면 버튼이 안 보여요.
결과: docs/data/cinematics.json  {"bundles": {"번들영어이름": {"id": "...", "title": "..."} | null}, "checked": {...}}
"""

import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote_plus

from curl_cffi import requests

OUT = Path(__file__).resolve().parent.parent / "docs" / "data" / "cinematics.json"
OFFICIAL = {"valorant", "valorant champions tour"}
MAX_SEARCHES = 120          # 한 번 돌 때 최대 검색 수 (나머지는 다음번에)
RETRY_MISS_DAYS = 30        # 못 찾은 번들은 30일 뒤 다시 찾아봐요


def norm(x: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (x or "").lower()).strip()


def walk(o):
    if isinstance(o, dict):
        if "videoRenderer" in o:
            yield o["videoRenderer"]
        for v in o.values():
            yield from walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v)


def text(node) -> str:
    if not node:
        return ""
    if "simpleText" in node:
        return node["simpleText"]
    return "".join(r.get("text", "") for r in node.get("runs", []))


def search(session, bundle: str):
    q = f"VALORANT {bundle} skins trailer"
    r = session.get(f"https://www.youtube.com/results?search_query={quote_plus(q)}&hl=en&gl=US",
                    headers={"Accept-Language": "en-US,en;q=0.9"}, cookies={"CONSENT": "YES+1"}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    m = re.search(r"var ytInitialData = (\{.*?\});</script>", r.text, re.S) or \
        re.search(r'window\["ytInitialData"\] = (\{.*?\});', r.text, re.S)
    if not m:
        raise RuntimeError("검색 결과를 읽지 못했어요")
    data = json.loads(m.group(1))
    want = norm(bundle)
    for v in walk(data):
        title, owner = text(v.get("title")), text(v.get("ownerText") or v.get("longBylineText")).strip().lower()
        t = norm(title)
        if owner in OFFICIAL and v.get("videoId") and re.search(rf"(^| ){re.escape(want)}( (?!\d)|$)", t) and \
                any(k in t for k in ("trailer", "cinematic", "reveal")):
            return {"id": v["videoId"], "title": title}
    return None


def main():
    prev = json.loads(OUT.read_text("utf-8")) if OUT.exists() else {}
    found, checked = prev.get("bundles", {}), prev.get("checked", {})
    session = requests.Session(impersonate="chrome")
    bundles = session.get("https://valorant-api.com/v1/bundles", timeout=30).json()["data"]
    names = sorted({b["displayName"].strip() for b in bundles if b.get("displayName")})
    now = datetime.now(timezone.utc)
    todo = [n for n in names if n not in found or (found[n] is None and (
        now - datetime.fromisoformat(checked.get(n, "2000-01-01T00:00:00+00:00")) > timedelta(days=RETRY_MISS_DAYS)))]
    print(f"번들 {len(names)}개 중 이번에 찾을 것 {min(len(todo), MAX_SEARCHES)}개")
    fails = 0
    for n in todo[:MAX_SEARCHES]:
        try:
            found[n] = search(session, n)
            checked[n] = now.isoformat()
            print(("✓ " if found[n] else "· ") + n, found[n]["title"] if found[n] else "")
            fails = 0
        except Exception as e:  # noqa: BLE001
            print("✗", n, e)
            fails += 1
            if fails >= 5:
                print("유튜브가 계속 막아서 이번엔 여기까지 할게요")
                break
        time.sleep(1.5)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"updated_at": now.isoformat(), "bundles": found, "checked": checked},
                              ensure_ascii=False, indent=0, sort_keys=True), "utf-8")
    print("트레일러 찾은 번들:", sum(1 for v in found.values() if v))


if __name__ == "__main__":
    main()
