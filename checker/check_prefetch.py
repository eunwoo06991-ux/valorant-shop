"""다른 사람 전적 미리 찾아 두기 (최근 3경기에서 만난 사람 / 지금 게임에 있는 사람).

앱에서 그 사람을 누르면 기다리지 않고 바로 보이게, docs/data/matches/ 에 미리 저장해요.
라이엇 서버에 너무 많이 묻지 않으려고 이렇게 줄였어요:
  - 한 사람당 최근 5경기만, 다른 모드의 "당시 티어"는 빼고 (앱에서 새로고침하면 전부 나와요)
  - 3시간 안에 찾아 둔 사람은 건너뛰기, 한 번에 4개씩만 묻기, 라이엇이 막으면(429) 멈추기
이름을 숨긴 사람은 명단에 넣지 않아요.
"""

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from curl_cffi import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_matches as cm  # noqa: E402
import check_store as cs  # noqa: E402

PRE_MATCHES = 5
MAX_PEOPLE = 30
FRESH = timedelta(hours=3)
KEEP = timedelta(days=2)
TIME_LIMIT = 150  # 초


class Blocked(Exception):
    """라이엇이 너무 자주 묻는다고 막았거나 시간이 다 됐어요."""


def read(path):
    try:
        return json.loads(path.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def age(data):
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(data["updated_at"])
    except Exception:  # noqa: BLE001
        return timedelta(days=999)


def cleanup():
    """미리 찾아 둔 지 오래된 파일은 지워요 (직접 검색한 전적은 그대로 둬요)."""
    for f in cm.OUT.glob("*.json"):
        if f.name in ("ids.json", "me.json"):
            continue
        d = read(f)
        if d.get("pre") and age(d) > KEEP:
            f.unlink()


def prefetch(h, pd, static, people):
    """people = [[puuid, 닉네임, 태그], ...] 앞에 있는 사람부터 찾아요."""
    _, _, (agents, maps, tiers) = static
    hidden = cm.load_hidden()
    cleanup()
    todo, seen = [], set()
    for sub, name, tag in people:
        if not sub or not name or not tag or sub in seen:
            continue
        seen.add(sub)
        riot_id = f"{name}#{tag}"
        old = read(cm.OUT / f"{cm.file_key(riot_id)}.json")
        if not old.get("matches") or age(old) > FRESH:
            todo.append((sub, riot_id))
    todo = todo[:MAX_PEOPLE]
    print(f"미리 찾을 사람 {len(todo)}명 (명단 {len(seen)}명)")
    end, stop, local = time.time() + TIME_LIMIT, threading.Event(), threading.local()
    details, locks, guard = {}, {}, threading.Lock()

    def ask(method, url, **kw):
        if not hasattr(local, "s"):
            local.s = requests.Session(impersonate="chrome")
        for wait in (5, 15, 0):
            if stop.is_set() or time.time() > end:
                raise Blocked
            r = local.s.request(method, url, headers=h, timeout=30, **kw)
            if r.status_code != 429:
                return r.json() if r.ok else None
            time.sleep(wait)
        stop.set()
        raise Blocked

    def detail(mid):
        # 같은 경기에 있던 사람이 많아서, 한 번 받은 경기는 다시 묻지 않아요
        with guard:
            lock = locks.setdefault(mid, threading.Lock())
        with lock:
            if mid not in details:
                details[mid] = ask("GET", f"{pd}/match-details/v1/matches/{mid}")
            return details[mid]

    def one(item):
        sub, riot_id = item
        try:
            hist = ask("GET", f"{pd}/match-history/v1/history/{sub}?startIndex=0&endIndex={PRE_MATCHES}")
            if hist is None:
                return 0
            dets = [d for d in (detail(x["MatchID"]) for x in hist.get("History") or []) if d]
            if not dets:
                return 0
            subs = list({p["subject"] for d in dets for p in d.get("players", []) if p.get("subject")})
            names = {x.get("Subject"): {"name": x.get("GameName", ""), "tag": x.get("TagLine", "")}
                     for x in ask("PUT", f"{pd}/name-service/v2/players", json=subs) or []}
            matches = [m for m in (cm.summarize(d, sub, agents, maps, tiers, names, hidden=hidden) for d in dets) if m]
            if not matches:
                return 0
            lu = (ask("GET", f"{pd}/mmr/v1/players/{sub}") or {}).get("LatestCompetitiveUpdate") or {}
            rank = cm.tier_info(tiers, lu.get("TierAfterUpdate"))
            if rank:
                rank["rr"] = lu.get("RankedRatingAfterUpdate")
            cm.write(cm.file_key(riot_id), {
                "riot_id": riot_id, "req": "", "updated_at": datetime.now(timezone.utc).isoformat(), "pre": True,
                "puuid": sub, "display": riot_id, "rank": rank, "matches": matches, "error": None})
            return 1
        except Blocked:
            return 0
        except Exception as e:  # noqa: BLE001
            print("미리 찾기 오류:", e)
            return 0

    with ThreadPoolExecutor(max_workers=4) as pool:
        done = sum(pool.map(one, todo))
    print(f"{done}명 저장" + (" (라이엇이 잠깐 막아서 멈췄어요)" if stop.is_set() else ""))


def main():
    """전적 확인(matches.yml)이 끝난 뒤 따로 실행돼요. 명단은 check_matches.py 가 임시 파일로 남겨요."""
    f = cm.targets_file()
    people = json.loads(f.read_text("utf-8")) if f.exists() else []
    if not people:
        print("미리 찾을 사람이 없어요")
        return
    import check_live as cl
    logged = cl.login()
    if not logged:
        return
    _, access, ent, _, shard = logged
    static = cl.load_static()
    prefetch(cl.riot_headers(access, ent, static[0]), f"https://pd.{shard}.a.pvp.net", static, people)


if __name__ == "__main__":
    main()
