"""스킨 번들마다 VALORANT 공식 유튜브 채널의 트레일러(시네마틱) 영상을 찾아 둬요.

영상은 복사하지 않고 유튜브 영상 ID만 저장해요 (웹앱은 유튜브 플레이어로 재생).
- VALORANT 공식 채널 안에서만 검색해요 (@VALORANT/search).
- 스킨과 번들은 게임 파일 경로의 내부 코드명(예: Cyberpunk = 글리치팝 1, Cyberpunk2 = 글리치팝 2.0)으로 정확히 짝지어요.
- 이름이 같은 번들이 여러 개(1.0 / 2.0 / 3.0)면 영상 제목의 번호, 아니면 영상이 올라온 순서로 버전을 맞춰요.
  그래도 확실하지 않으면 버튼을 안 보여줘요.
결과: docs/data/cinematics.json
  {"format": 2, "bundles": {번들UUID: {"id", "title", "en", "ko", "ver"}}, "skins": {스킨UUID: 번들UUID}}
"""

import json
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus

from curl_cffi import requests

OUT = Path(__file__).resolve().parent.parent / "docs" / "data" / "cinematics.json"
FORMAT = 2
RECENT_DAYS = 450   # 이름 같은 번들 중 영상이 하나뿐이면, 최근 영상일 때만 '가장 최신 버전' 것으로 봐요


def norm(x: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (x or "").lower()).strip()


def bundle_code(path):
    m = re.search(r"StorefrontItem_(.+?)_DataAsset", path or "")
    if not m:
        return None
    c = re.sub(r"_?(theme)?_?(mega)?_?bundle.*$", "", m.group(1).lower())
    return c.replace("_", "") or None


def skin_code(path):
    parts = (path or "").split("/")
    return parts[-2].lower().replace("_", "") if len(parts) > 2 else None


def code_version(code):
    m = re.search(r"(\d+)$", code)
    return int(m.group(1)) if m and int(m.group(1)) < 10 else 1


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


def age_days(s: str) -> int:
    m = re.search(r"(\d+)\s*(y|mo|w|d|h|min|year|month|week|day|hour)", (s or "").lower())
    if not m:
        return 99999
    n, u = int(m.group(1)), m.group(2)
    return n * {"y": 365, "year": 365, "mo": 30, "month": 30, "w": 7, "week": 7, "d": 1, "day": 1}.get(u, 0)


def name_hits(title: str, name: str):
    """제목에서 번들 이름이 나오는 곳마다, 바로 뒤에 붙은 숫자(버전)를 돌려줘요. 없으면 None."""
    t, n = norm(title), norm(name)
    hits = [m.group(2) for m in re.finditer(rf"(^| ){re.escape(n)}(?: (\d+))?(?= |$)", t)]
    if not hits and " " in n:  # "Neo Frontier" ↔ "NeoFrontier"
        compact = n.replace(" ", "")
        hits = [m.group(2) for m in re.finditer(rf"(^| ){compact}(?: (\d+))?(?= |$)", t)]
    return hits


def channel_search(session, query):
    r = session.get(f"https://www.youtube.com/@VALORANT/search?query={quote_plus(query)}&hl=en&gl=US",
                    headers={"Accept-Language": "en-US,en;q=0.9"}, cookies={"CONSENT": "YES+1"}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    m = re.search(r"var ytInitialData = (\{.*?\});</script>", r.text, re.S)
    if not m:
        raise RuntimeError("검색 결과를 읽지 못했어요")
    out, seen = [], set()
    for v in walk(json.loads(m.group(1))):
        vid = v.get("videoId")
        if vid and vid not in seen:
            seen.add(vid)
            out.append({"id": vid, "title": text(v.get("title")), "age": age_days(text(v.get("publishedTimeText")))})
    return out


def candidates(videos, name):
    """트레일러 영상 중 제목에 번들 이름이 들어간 것. 각 영상에 제목 속 버전 번호(있으면)를 붙여요."""
    out = []
    for v in videos:
        t = norm(v["title"])
        if not any(k in t for k in ("trailer", "reveal", "cinematic")):
            continue
        hits = name_hits(v["title"], name)
        if hits:
            out.append({**v, "num": next((int(h) for h in hits if h), None)})
    return out


def assign(group, cands):
    """이름이 같은 번들들(group)에 영상을 짝지어요. 돌려주는 값: {번들UUID: 영상}"""
    if len(group) == 1:
        plain = [c for c in cands if c["num"] is None or c["num"] > 9]  # '2.0' 같은 번호 붙은 건 다른 번들
        return {group[0]["uuid"]: plain[0]} if plain else {}
    res, used = {}, set()
    by_ver = {t["ver"]: t for t in group}
    for c in cands:  # 제목에 번호가 있으면 그 버전 (예: "Prime 2.0")
        if c["num"] in by_ver and by_ver[c["num"]]["uuid"] not in res:
            res[by_ver[c["num"]]["uuid"]] = c
            used.add(c["id"])
    left_v = sorted(v for v, t in by_ver.items() if t["uuid"] not in res)
    left_c = sorted([c for c in cands if c["id"] not in used and c["num"] is None], key=lambda c: -c["age"])
    if left_v and len(left_c) == len(left_v):  # 영상 수 = 버전 수 → 오래된 영상부터 1편, 2편…
        for v, c in zip(left_v, left_c):
            res[by_ver[v]["uuid"]] = c
    elif len(left_c) == 1 and left_v and left_v[-1] == max(by_ver) and left_c[0]["age"] < RECENT_DAYS:
        res[by_ver[left_v[-1]]["uuid"]] = left_c[0]  # 최근 영상 하나뿐 → 가장 최신 버전
    return res


def main():
    session = requests.Session(impersonate="chrome")

    def get(p):
        return session.get(f"https://valorant-api.com/v1/{p}", timeout=60).json()["data"]

    ko = {b["uuid"]: b["displayName"] for b in get("bundles?language=ko-KR")}
    skins_by_code = defaultdict(list)
    for s in get("weapons/skins"):
        c = skin_code(s.get("assetPath"))
        if c:
            skins_by_code[c].append(s["uuid"].lower())

    groups = defaultdict(list)
    for b in get("bundles"):
        c, name = bundle_code(b.get("assetPath")), (b.get("displayName") or "").strip()
        # 스킨이 실제로 들어 있는 번들만 (VCT 팀 캡슐 등은 트레일러가 없어서 제외)
        if c and name and c in skins_by_code and not name.upper().startswith("VCT"):
            groups[norm(name)].append({"uuid": b["uuid"], "code": c, "en": name, "ko": ko.get(b["uuid"], name),
                                       "ver": code_version(c)})

    prev = json.loads(OUT.read_text("utf-8")) if OUT.exists() else {}
    prev_found = prev.get("bundles", {}) if prev.get("format") == FORMAT else {}
    found, fails, stopped = {}, 0, False
    print(f"번들 이름 {len(groups)}개를 공식 채널에서 찾아요")
    for key, group in sorted(groups.items()):
        if stopped:  # 유튜브가 막으면 남은 번들은 지난번 결과를 그대로 써요
            for t in group:
                if t["uuid"] in prev_found:
                    found[t["uuid"]] = {**prev_found[t["uuid"]], "code": t["code"]}
            continue
        if len(group) > 1 and len({t["ver"] for t in group}) != len(group):
            print("· 구분 불가, 건너뜀:", group[0]["en"])
            continue
        try:
            vids = []
            for wait in (0, 3, 8, 15):  # 유튜브가 가끔 빈 결과를 줘서 새 연결로 몇 번 다시 시도해요
                time.sleep(wait)
                if wait:
                    session = requests.Session(impersonate="chrome")
                vids = channel_search(session, group[0]["en"])
                if vids:
                    break
            if not vids:
                raise RuntimeError("검색 결과가 비어 있어요")
            fails = 0
        except Exception as e:  # noqa: BLE001
            print("✗", group[0]["en"], e)
            for t in group:
                if t["uuid"] in prev_found:
                    found[t["uuid"]] = {**prev_found[t["uuid"]], "code": t["code"]}
            fails += 1
            if fails >= 8:
                print("유튜브가 계속 막아서 나머지는 지난번 결과를 쓸게요")
                stopped = True
            continue
        got = assign(group, candidates(vids, group[0]["en"]))
        for t in group:
            c = got.get(t["uuid"])
            label = t["en"] + (f" v{t['ver']}" if len(group) > 1 else "")
            print(("✓ " if c else "· ") + label, ("→ " + c["title"]) if c else "")
            if c:
                found[t["uuid"]] = {"id": c["id"], "title": c["title"], "en": t["en"], "ko": t["ko"],
                                    "ver": t["ver"] if len(group) > 1 else None, "code": t["code"]}
        time.sleep(2.5)

    # 같은 영상이 이름이 다른 번들 두 개 이상에 걸리면 확실하지 않으니 모두 빼요
    uses = defaultdict(list)
    for uid, v in found.items():
        uses[v["id"]].append(uid)
    for ids in uses.values():
        if len(ids) > 1:
            print("· 같은 영상이 여러 번들에 걸려서 뺌:", ", ".join(found[i]["en"] for i in ids))
            for i in ids:
                found.pop(i, None)

    skin_map = {s: uid for uid, v in found.items() for s in skins_by_code[v.pop("code")]}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"format": FORMAT, "updated_at": datetime.now(timezone.utc).isoformat(),
                               "bundles": found, "skins": skin_map}, ensure_ascii=False, sort_keys=True), "utf-8")
    print(f"트레일러 찾은 번들 {len(found)}개 · 버튼 생기는 스킨 {len(skin_map)}개")


if __name__ == "__main__":
    main()
