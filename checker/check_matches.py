"""발로란트 전적 가져오기 (내 전적 / 닉네임#태그로 다른 사람 전적).

웹앱의 📊 전적 탭에서 GitHub Actions 로 실행됩니다. 환경 변수:
  RIOT_COOKIES(_2~_5)  라이엇 로그인 쿠키 (상점 확인과 같은 값)
  ACCOUNT              어느 계정으로 볼지 (비우면 계정 1)
  DISCORD_WEBHOOK_URL  쿠키 캐시 암호화 키로만 쓰여요 (알림은 보내지 않음)
  RIOT_ID              비우면 내 전적, "닉네임#태그" 면 그 사람 전적
  REQ                  웹앱이 결과를 알아보려고 넣는 요청 번호
  HENRIK_API_KEY       (선택) 닉네임 찾기가 안 될 때 쓰는 비공식 API 키
결과: docs/data/matches/<키>.json  (키 = "me"(계정 2~5 는 "me-번호") 또는 소문자 "닉네임#태그"의 UTF-8 16진수)
"""

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from curl_cffi import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_store as cs  # noqa: E402

OUT = cs.DATA / "matches"
IDS_FILE = OUT / "ids.json"
MATCH_COUNT = 10

QUEUE_KO = {
    "competitive": "경쟁전", "unrated": "일반전", "swiftplay": "신속플레이", "spikerush": "스파이크 돌격",
    "deathmatch": "데스매치", "ggteam": "확전", "hurm": "팀 데스매치", "premier": "프리미어",
    "onefa": "복제", "snowball": "눈싸움 대결", "newmap": "새 맵", "": "사용자 설정",
}


def norm_id(riot_id: str) -> str:
    name, _, tag = riot_id.partition("#")
    return f"{name.strip()}#{tag.strip()}".lower()


def me_key(slot: int) -> str:
    return "me" if slot == 1 else f"me-{slot}"


def file_key(riot_id: str) -> str:
    return me_key(cs.picked_slot() or 1) if not riot_id else norm_id(riot_id).encode("utf-8").hex()


def write(key: str, data: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{key}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")


def targets_file() -> Path:
    """미리 전적을 찾아 둘 사람 명단 (저장소에는 안 올라가는 임시 파일)."""
    return Path(os.environ.get("RUNNER_TEMP") or cs.ROOT / ".cache") / "prefetch.json"


HIDDEN_FILE = cs.ROOT / ".cache" / "hidden.bin"


def load_hidden() -> dict:
    """지금 게임 창에서 이름을 숨기고 있던 사람 {경기 번호: [식별 번호]}. 전적에서도 이름을 안 보여줘요. (암호화해서 보관)"""
    try:
        return json.loads(cs._fernet().decrypt(HIDDEN_FILE.read_bytes()))
    except Exception:  # noqa: BLE001
        return {}


def add_hidden(match_id: str, subs: list) -> None:
    data = load_hidden()
    data.pop(match_id, None)
    data[match_id] = subs
    HIDDEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    HIDDEN_FILE.write_bytes(cs._fernet().encrypt(json.dumps(dict(list(data.items())[-200:])).encode()))


def call(session, method, url, headers, **kw):
    """라이엇 서버 호출. 너무 자주 부르면(429) 잠깐 쉬었다가 다시 시도해요."""
    for wait in (0, 3, 8):
        if wait:
            time.sleep(wait)
        r = session.request(method, url, headers=headers, timeout=30, **kw)
        if r.status_code == 429:
            continue
        return r
    return r


def load_meta(session):
    def get(path):
        return cs.get_json(session, "GET", f"https://valorant-api.com/v1/{path}")["data"]
    agents = {a["uuid"].lower(): {"name": a["displayName"], "icon": a.get("displayIcon")}
              for a in get("agents?language=ko-KR&isPlayableCharacter=true")}
    maps = {m["mapUrl"].lower(): {"name": m["displayName"], "img": m.get("listViewIcon") or m.get("splash")}
            for m in get("maps?language=ko-KR") if m.get("mapUrl")}
    tiers = {}
    seasons = get("competitivetiers?language=ko-KR")
    if seasons:
        for t in seasons[-1]["tiers"]:
            tiers[t["tier"]] = {"name": t["tierName"], "icon": t.get("smallIcon") or t.get("largeIcon"),
                                "color": "#" + (t.get("color") or "ffffffff")[:6]}
    return agents, maps, tiers


def tier_info(tiers, n):
    n = int(n or 0)
    if n < 3:
        return None
    t = tiers.get(n)
    return {"tier": n, **t} if t else {"tier": n, "name": f"{n}티어", "icon": None, "color": "#888888"}


def find_puuid_by_alias(session, access, name, tag):
    """라이엇 계정 서버에 닉네임#태그로 물어봐요 (친구 추가할 때 쓰는 방식)."""
    try:
        r = call(session, "GET", f"https://api.account.riotgames.com/aliases/v1/aliases?gameName={quote(name)}&tagLine={quote(tag)}",
                 {"Authorization": f"Bearer {access}"})
        if r.status_code >= 400:
            print("닉네임 조회(라이엇) 실패:", r.status_code, r.text[:200])
            return None
        data = r.json()
        for item in (data if isinstance(data, list) else [data]):
            if isinstance(item, dict) and item.get("puuid"):
                return item["puuid"]
    except Exception as e:  # noqa: BLE001
        print("닉네임 조회(라이엇) 오류:", e)
    return None


def find_puuid_by_henrik(session, name, tag):
    key = os.environ.get("HENRIK_API_KEY", "").strip()
    if not key:
        return None
    try:
        r = session.get(f"https://api.henrikdev.xyz/valorant/v2/account/{quote(name)}/{quote(tag)}",
                        headers={"Authorization": key}, timeout=30)
        if r.ok:
            return (r.json().get("data") or {}).get("puuid")
        print("닉네임 조회(henrik) 실패:", r.status_code)
    except Exception as e:  # noqa: BLE001
        print("닉네임 조회(henrik) 오류:", e)
    return None


def summarize(detail, puuid, agents, maps, tiers, names=None, rank_at=None, hidden=None):
    names = names or {}
    info = detail.get("matchInfo", {})
    hide = set((hidden or {}).get(info.get("matchId"), [])) - {puuid}
    players = detail.get("players", [])
    teams = {t.get("teamId"): t for t in detail.get("teams") or []}
    me = next((p for p in players if p.get("subject") == puuid), None)
    if not me:
        return None
    my_team = teams.get(me.get("teamId"), {})
    others = [t for tid, t in teams.items() if tid != me.get("teamId")]
    enemy_rounds = max((t.get("roundsWon", 0) for t in others), default=0)
    if not teams:
        result = "-"
    elif my_team.get("won"):
        result = "승"
    elif any(t.get("won") for t in others):
        result = "패"
    else:
        result = "무"
    queue = info.get("queueID") or ""
    m = maps.get((info.get("mapId") or "").lower(), {})
    rounds = max(1, (me.get("stats") or {}).get("roundsPlayed") or 1)

    # 끝난 경기에는 누가 파티였는지 들어 있어요. 두 명 이상인 파티에 번호만 붙여요 (파티 id 는 저장하지 않아요).
    # 이름을 숨긴 사람은 빼고, 모두 한 파티로 나오는 사용자 설정 게임은 나누지 않아요.
    party_ids = [p.get("partyId") for p in players if queue and p.get("partyId") and p.get("subject") not in hide]
    party_no = {pid: i + 1 for i, pid in enumerate(x for x in dict.fromkeys(party_ids) if party_ids.count(x) > 1)}

    def row(p):
        st = p.get("stats") or {}
        ag = agents.get((p.get("characterId") or "").lower(), {})
        nm = names.get(p.get("subject"), {})
        secret = p.get("subject") in hide
        return {"name": "" if secret else p.get("gameName") or nm.get("name", ""),
                "tag": "" if secret else p.get("tagLine") or nm.get("tag", ""), "hidden": secret,
                "team": p.get("teamId"),
                "agent": ag.get("name"), "agent_icon": ag.get("icon"),
                "k": st.get("kills", 0), "d": st.get("deaths", 0), "a": st.get("assists", 0),
                "acs": round((st.get("score") or 0) / max(1, st.get("roundsPlayed") or rounds)),
                "rank": player_rank(p), "me": p.get("subject") == puuid,
                "party": None if p.get("subject") in hide else party_no.get(p.get("partyId"))}

    def player_rank(p):
        # 경쟁전이면 경기 정보에 그때 티어가 들어 있어요. 아니면 그 사람의 경쟁전 기록에서 이 경기 직전 티어를 찾아요.
        t = tier_info(tiers, p.get("competitiveTier"))
        if t:
            return {**t, "src": "match"}
        if rank_at and p.get("subject"):
            n = rank_at(p["subject"], info.get("gameStartMillis") or 0)
            t = tier_info(tiers, n)
            if t:
                return {**t, "src": "history"}
        return None

    me_row = row(me)
    roster = sorted((row(p) for p in players), key=lambda x: (x["team"] != me.get("teamId"), -x["acs"]))
    return {
        "id": info.get("matchId"), "start": info.get("gameStartMillis"),
        "length_min": round((info.get("gameLengthMillis") or 0) / 60000),
        "queue": QUEUE_KO.get(queue, queue or "사용자 설정"),
        "map": m.get("name", "알 수 없는 맵"), "map_img": m.get("img"),
        "result": result, "score": f"{my_team.get('roundsWon', 0)}:{enemy_rounds}" if len(teams) == 2 else "",
        **{k: me_row[k] for k in ("agent", "agent_icon", "k", "d", "a", "acs", "rank")},
        "partied": bool(party_ids), "players": roster,
    }


def main():
    riot_id = os.environ.get("RIOT_ID", "").strip()
    req = os.environ.get("REQ", "")
    key = file_key(riot_id)
    now = datetime.now(timezone.utc).isoformat()
    base = {"riot_id": riot_id, "req": req, "updated_at": now}

    if riot_id and "#" not in riot_id:
        write(key, {**base, "error": "닉네임#태그 형식으로 입력해 주세요. (예: 홍길동#KR1)"})
        return

    session = requests.Session(impersonate="chrome")
    login = cs.login(session, cs.picked_slot() or 1)
    if not login:
        write(key, {**base, "error": "라이엇 로그인 쿠키가 만료됐어요. 가이드의 '쿠키 다시 등록하기'를 해 주세요."})
        sys.exit(1)
    access, ent, my_puuid, shard = login

    version = cs.get_json(session, "GET", "https://valorant-api.com/v1/version")["data"]["riotClientVersion"]
    h = {"Authorization": f"Bearer {access}", "X-Riot-Entitlements-JWT": ent,
         "X-Riot-ClientPlatform": cs.CLIENT_PLATFORM, "X-Riot-ClientVersion": version}
    pd = f"https://pd.{shard}.a.pvp.net"
    agents, maps, tiers = load_meta(session)

    ids = json.loads(IDS_FILE.read_text("utf-8")) if IDS_FILE.exists() else {}
    hidden = load_hidden()
    if riot_id and norm_id(riot_id) not in ids:  # 미리 찾아 둔 사람이면 그 파일에 번호가 있어요
        try:
            ids[norm_id(riot_id)] = json.loads((OUT / f"{key}.json").read_text("utf-8"))["puuid"]
        except Exception:  # noqa: BLE001
            pass

    def history(puuid, n):
        r = call(session, "GET", f"{pd}/match-history/v1/history/{puuid}?startIndex=0&endIndex={n}", h)
        if r.status_code >= 400:
            print("전적 목록 실패:", r.status_code, r.text[:200])
            return None
        return r.json().get("History", [])

    local = threading.local()

    def tsession():
        """여러 개를 동시에 불러오려고 작업마다 따로 연결을 써요 (라이엇 pd 서버는 토큰만 있으면 돼요)."""
        if not hasattr(local, "s"):
            local.s = requests.Session(impersonate="chrome")
        return local.s

    pool = ThreadPoolExecutor(max_workers=6)
    details_cache = {}

    def details(match_id):
        if match_id not in details_cache:
            r = call(tsession(), "GET", f"{pd}/match-details/v1/matches/{match_id}", h)
            details_cache[match_id] = r.json() if r.ok else None
            if not r.ok:
                print("경기 정보 실패:", match_id, r.status_code)
        return details_cache[match_id]

    name_cache = {}

    def lookup_names(*dets):
        """라이엇이 경기 정보에서 닉네임을 빼고 줘서, 이름 서비스로 한 번에 물어봐요 (여러 경기를 한꺼번에)."""
        subs = list(dict.fromkeys(p.get("subject") for detail in dets for p in (detail or {}).get("players", [])
                                  if p.get("subject") and not p.get("gameName") and p.get("subject") not in name_cache))
        if subs:
            try:
                r = call(session, "PUT", f"{pd}/name-service/v2/players", h, json=subs)
                for x in (r.json() if r.ok else []):
                    name_cache[x.get("Subject")] = {"name": x.get("GameName", ""), "tag": x.get("TagLine", "")}
                if not r.ok:
                    print("닉네임 조회 실패:", r.status_code, r.text[:200])
            except Exception as e:  # noqa: BLE001
                print("닉네임 조회 오류:", e)
        return name_cache

    updates_cache = {}

    def load_updates(sub):
        r = call(tsession(), "GET", f"{pd}/mmr/v1/players/{sub}/competitiveupdates?startIndex=0&endIndex=20&queue=competitive", h)
        if not r.ok:
            print("경쟁전 기록 실패:", r.status_code)
        return sub, (r.json().get("Matches") or []) if r.ok else None

    def rank_at(sub, start_ms):
        """경쟁전 기록(최근 20판)에서 이 경기 시작 전에 끝난 가장 최근 경쟁전의 티어. 모르면 None."""
        if sub not in updates_cache:
            updates_cache[sub] = load_updates(sub)[1]
        ups = updates_cache[sub]
        if not ups or not start_ms:
            return None
        before = [u for u in ups if (u.get("MatchStartTime") or 0) < start_ms]
        if before:
            return max(before, key=lambda u: u.get("MatchStartTime") or 0).get("TierAfterUpdate")
        if len(ups) < 20:  # 기록 전체가 이 경기 뒤 → 이 경기 때는 아직 경쟁전 기록이 없었어요
            return None
        return None  # 20판보다 더 예전 경기라 알 수 없어요

    def remember(*dets):
        nm = lookup_names(*dets)
        secret = {(d["matchInfo"].get("matchId"), s) for d in dets if d for s in hidden.get(d["matchInfo"].get("matchId"), [])}
        for mid, p in ((d["matchInfo"].get("matchId"), q) for d in dets if d for q in d.get("players", [])):
            if (mid, p.get("subject")) in secret:
                continue
            name = p.get("gameName") or nm.get(p.get("subject"), {}).get("name")
            tag = p.get("tagLine") or nm.get(p.get("subject"), {}).get("tag")
            if name and tag and p.get("subject"):
                ids[norm_id(f"{name}#{tag}")] = p["subject"]

    # 1) 누구의 전적인지 PUUID 찾기
    if not riot_id:
        puuid = my_puuid
    else:
        name, _, tag = riot_id.partition("#")
        name, tag = name.strip(), tag.strip()
        puuid = ids.get(norm_id(riot_id)) or find_puuid_by_alias(session, access, name, tag) \
            or find_puuid_by_henrik(session, name, tag)
        if not puuid:  # 내 최근 경기에서 같이 한 사람이면 찾을 수 있어요
            for hst in (history(my_puuid, 20) or []):
                remember(details(hst["MatchID"]))
                puuid = ids.get(norm_id(riot_id))
                if puuid:
                    break
        if not puuid:
            write(key, {**base, "error": "이 닉네임#태그를 찾지 못했어요. 철자와 태그를 확인해 주세요. "
                                         "(최근에 같이 게임한 사람은 찾을 확률이 높아요)"})
            return

    # 2) 최근 경기
    hist = history(puuid, MATCH_COUNT)
    if hist is None:
        write(key, {**base, "puuid": puuid, "error": "전적을 불러오지 못했어요. 비공개로 해 뒀거나 라이엇이 막았을 수 있어요."})
        return
    matches = []
    display = riot_id
    # 경기 정보 10개를 동시에 불러오고, 닉네임은 한 번에 물어보고, 경쟁전 기록(당시 티어)도 동시에 불러와요
    dets = list(pool.map(details, [hst["MatchID"] for hst in hist]))
    remember(*dets)
    need = {p.get("subject") for d in dets for p in (d or {}).get("players", [])
            if p.get("subject") and int(p.get("competitiveTier") or 0) < 3} - set(updates_cache)
    for sub, ups in pool.map(load_updates, need):
        updates_cache[sub] = ups
    for hst, d in zip(hist, dets):
        s = summarize(d, puuid, agents, maps, tiers, name_cache, rank_at, hidden) if d else None
        if s:
            matches.append(s)
            me = next((p for p in s["players"] if p.get("me")), {})
            if me.get("name"):
                display = f"{me['name']}#{me.get('tag', '')}"

    if not riot_id:  # 최근 3경기에서 만난 사람은 결과를 올린 뒤에 전적을 미리 찾아 둬요 (check_prefetch.py)
        people = []
        for d in [d for d in dets[:3] if d]:
            for p in d.get("players", []):
                sub, nm = p.get("subject"), name_cache.get(p.get("subject"), {})
                if sub and sub != puuid and sub not in hidden.get(d["matchInfo"].get("matchId"), []):
                    people.append([sub, p.get("gameName") or nm.get("name"), p.get("tagLine") or nm.get("tag")])
        targets_file().parent.mkdir(parents=True, exist_ok=True)
        targets_file().write_text(json.dumps(people, ensure_ascii=False), "utf-8")

    # 3) 현재 랭크
    rank = None
    r = call(session, "GET", f"{pd}/mmr/v1/players/{puuid}", h)
    if r.ok:
        lu = r.json().get("LatestCompetitiveUpdate") or {}
        rank = tier_info(tiers, lu.get("TierAfterUpdate"))
        if rank:
            rank["rr"] = lu.get("RankedRatingAfterUpdate")
    else:
        print("랭크 조회 실패:", r.status_code)

    if not riot_id and display == riot_id:
        try:
            names = cs.get_json(session, "PUT", f"{pd}/name-service/v2/players", headers=h, json=[puuid])
            display = f"{names[0]['GameName']}#{names[0]['TagLine']}"
        except Exception as e:  # noqa: BLE001
            print("내 닉네임 조회 실패:", e)

    write(key, {**base, "puuid": puuid, "display": display or riot_id, "rank": rank, "matches": matches,
                "error": None if matches or hist == [] else "경기 정보를 불러오지 못했어요."})
    OUT.mkdir(parents=True, exist_ok=True)
    IDS_FILE.write_text(json.dumps(ids, ensure_ascii=False, indent=0), "utf-8")
    print(f"{display}: 경기 {len(matches)}개 저장")


if __name__ == "__main__":
    main()
