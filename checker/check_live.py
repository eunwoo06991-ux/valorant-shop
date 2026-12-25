"""지금 하고 있는 게임의 우리 팀 / 상대 팀 티어 가져오기.

웹앱 📊 전적 탭의 "지금 게임 보기" 버튼으로 GitHub Actions 에서 실행됩니다. 환경 변수:
  RIOT_COOKIES(_2~_5), ACCOUNT, DISCORD_WEBHOOK_URL  전적 확인(check_matches.py)과 같아요
  REQ                                웹앱이 결과를 알아보려고 넣는 요청 번호
  GITHUB_TOKEN, GITHUB_REPOSITORY    결과를 저장소에 바로 올리는 데 써요 (Actions 가 자동으로 넣어 줌)
결과: docs/data/live.json
  state = "game"(게임 중) / "select"(요원 선택 중, 시작을 기다리는 중) / "none"(게임 중 아님) / "error"
  final = true 면 이번 요청은 끝난 거예요.
  account = 게임 중인 계정 번호. 앱에서 고른 계정이 게임 중이 아니면 등록된 다른 계정도 찾아봐요.
게임에서 이름을 숨긴 사람은 이름을 저장하지 않아요 (저장소가 공개라서 식별 번호도 저장하지 않아요).
"""

import base64
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from curl_cffi import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_matches as cm  # noqa: E402
import check_prefetch as cp  # noqa: E402
import check_store as cs  # noqa: E402

WAIT_SELECT = 240  # 요원 선택 중이면 게임이 시작될 때까지 기다리는 시간(초)
REGIONS = {"na": ["na", "latam", "br"]}  # 나머지는 shard 이름과 지역 이름이 같아요


def new_session():
    return requests.Session(impersonate="chrome")


def publish(data):
    """결과를 저장소에 바로 올려요. git push 보다 빨라요. 다른 작업과 겹치면(409) 다시 시도해요."""
    data = {"req": os.environ.get("REQ", ""), "updated_at": datetime.now(timezone.utc).isoformat(), **data}
    text = json.dumps(data, ensure_ascii=False, indent=1)
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        cs.DATA.mkdir(parents=True, exist_ok=True)
        (cs.DATA / "live.json").write_text(text, "utf-8")
        return
    url = f"https://api.github.com/repos/{repo}/contents/docs/data/live.json"
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
         "User-Agent": "valo-shop"}  # GitHub 는 User-Agent 가 없는 요청을 403 으로 거절해요 (curl_cffi 는 저절로 안 넣어 줘요)
    for i in range(3):
        old = requests.get(url, headers=h, timeout=30)
        body = {"message": "지금 게임 갱신 [skip ci]", "content": base64.b64encode(text.encode()).decode()}
        if old.status_code == 200:
            body["sha"] = old.json()["sha"]
        r = requests.put(url, headers=h, json=body, timeout=30)
        if r.status_code < 300:
            return
        print("저장 재시도:", r.status_code, r.text[:200])
        time.sleep(1 + i)
    push_file(text)


def push_file(text):
    """위 방법이 안 될 때는 다른 작업들처럼 git 으로 올려요."""
    def git(*args):
        r = subprocess.run(["git", *args], cwd=cs.ROOT, capture_output=True, text=True)
        if r.returncode:
            print("git", args[0], "실패:", (r.stderr or r.stdout)[-200:])
        return r.returncode == 0
    (cs.DATA / "live.json").write_text(text, "utf-8")
    git("config", "user.name", "valorant-shop-bot")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    git("add", "docs/data/live.json")
    git("commit", "-m", "지금 게임 갱신")
    for i in range(4):
        if git("pull", "--rebase", "-X", "theirs") and git("push"):
            return
        git("rebase", "--abort")
        time.sleep(1 + i)
    raise RuntimeError("결과를 저장소에 올리지 못했어요")


class LiveError(Exception):
    """앱 화면에 그대로 보여줄 오류 (저장소가 공개라서 짧은 이유만 적어요)."""


def login(slot=0):
    session = new_session()
    logged = cs.login(session, slot or cs.picked_slot() or 1)
    return (session, *logged) if logged else None


def riot_headers(access, ent, version):
    return {"Authorization": f"Bearer {access}", "X-Riot-Entitlements-JWT": ent,
            "X-Riot-ClientPlatform": cs.CLIENT_PLATFORM, "X-Riot-ClientVersion": version}


def load_static():
    """요원·맵·티어 이름, 게임 버전, 지금 액트. 로그인하는 동안 같이 불러와요."""
    s = new_session()
    version = cs.get_json(s, "GET", "https://valorant-api.com/v1/version")["data"]["riotClientVersion"]
    act = None
    try:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for x in cs.get_json(s, "GET", "https://valorant-api.com/v1/seasons")["data"]:
            if (x.get("type") or "").endswith("::Act") and x["startTime"] <= now < x["endTime"]:
                act = x["uuid"].lower()
    except Exception as e:  # noqa: BLE001
        print("액트 정보 실패:", e)
    return version, act, cm.load_meta(s)


def find_match(session, hosts, h, kind, puuid):
    """kind = core-game(게임 중) / pregame(요원 선택). 들어가 있으면 (주소, 경기 번호), 아니면 None."""
    for host in hosts:
        r = cm.call(session, "GET", f"{host}/{kind}/v1/players/{puuid}", h)
        if r.status_code == 200 and r.json().get("MatchID"):
            return host, r.json()["MatchID"]
        if r.status_code not in (200, 404):
            print(f"{kind} 조회 HTTP {r.status_code}: {r.text[:200]}")
            raise LiveError(f"라이엇 {kind} 응답 {r.status_code}")
    return None


def look(slot, version):
    """이 계정이 게임 중이거나 요원 선택 중인지 봐요. 로그인이 안 되면 state = "expired"."""
    logged = login(slot)
    if not logged:
        return {"slot": slot, "state": "expired"}
    session, access, ent, puuid, shard = logged
    h = riot_headers(access, ent, version)
    hosts = [f"https://glz-{r}-1.{shard}.a.pvp.net" for r in REGIONS.get(shard, [shard])]
    found = find_match(session, hosts, h, "core-game", puuid)
    state = "game" if found else "select" if find_match(session, hosts, h, "pregame", puuid) else "none"
    print(f"계정 {slot}: {state}")
    return {"slot": slot, "state": state, "session": session, "h": h, "puuid": puuid, "shard": shard, "hosts": hosts, "found": found}


def safe_look(slot, version):
    try:
        return look(slot, version)
    except Exception as e:  # noqa: BLE001
        print(f"계정 {slot} 확인 오류: {e}")
        return {"slot": slot, "state": "error", "why": str(e) if isinstance(e, LiveError) else type(e).__name__}


def pick_account(pool, version):
    """앱에서 고른 계정을 먼저 보고, 게임 중이 아니면 등록된 다른 계정을 한꺼번에 봐요."""
    first = cs.picked_slot() or 1
    looks = [safe_look(first, version)]
    if looks[0]["state"] not in ("game", "select"):
        rest = [n for n in range(1, cs.MAX_ACCOUNTS + 1) if n != first and cs.secret_of(n)]
        looks += pool.map(lambda n: safe_look(n, version), rest)
    for want in ("game", "select"):
        for x in looks:
            if x["state"] == want:
                return x, looks
    return None, looks


def current_rank(pd, h, sub, tiers, act):
    """지금 티어. 이번 액트에 경쟁전을 안 했으면 마지막 티어에 old 표시를 붙여요."""
    try:
        r = cm.call(new_session(), "GET", f"{pd}/mmr/v1/players/{sub}", h)
        if not r.ok:
            print("티어 조회 실패:", r.status_code)
            return {"failed": True}
        lu = r.json().get("LatestCompetitiveUpdate") or {}
    except Exception as e:  # noqa: BLE001
        print("티어 조회 오류:", e)
        return {"failed": True}
    t = cm.tier_info(tiers, lu.get("TierAfterUpdate"))
    if not t:
        return None
    old = bool(act and lu.get("SeasonID") and lu["SeasonID"].lower() != act)
    return {**t, "rr": lu.get("RankedRatingAfterUpdate"), "old": old}


def build(match, puuid, names, ranks, agents, maps):
    players = [p for p in match.get("Players") or [] if not p.get("IsCoach")]
    me = next((p for p in match.get("Players") or [] if p.get("Subject") == puuid), {})
    team_ids = {p.get("TeamID") for p in players}
    two_teams = len(team_ids) <= 2 and team_ids <= {"Blue", "Red"}
    rows = []
    for p in players:
        sub, mine = p.get("Subject"), p.get("Subject") == puuid
        hidden = bool((p.get("PlayerIdentity") or {}).get("Incognito")) and not mine
        nm = {} if hidden else names.get(sub, {})
        ag = agents.get((p.get("CharacterID") or "").lower(), {})
        # 데스매치는 팀 이름이 그 사람의 식별 번호라서 그대로 저장하지 않아요
        team = "all" if not two_teams else "ally" if p.get("TeamID") == me.get("TeamID") else "enemy"
        rows.append({"name": nm.get("name", ""), "tag": nm.get("tag", ""), "hidden": hidden, "me": mine, "team": team,
                     "agent": ag.get("name"), "agent_icon": ag.get("icon"), "rank": ranks.get(sub)})
    rows.sort(key=lambda x: (x["team"] == "enemy", -((x["rank"] or {}).get("tier") or 0)))
    queue = (match.get("MatchmakingData") or {}).get("QueueID") or ""
    m = maps.get((match.get("MapID") or "").lower(), {})
    if match.get("ProvisioningFlow") == "CustomGame":
        mode = "사용자 설정"
    else:
        mode = cm.QUEUE_KO.get(queue, queue) if queue else ""
    return {"state": "game", "final": True, "queue": mode, "map": m.get("name", ""), "map_img": m.get("img"), "players": rows}


def run():
    pool = ThreadPoolExecutor(max_workers=10)
    static = pool.submit(load_static)
    version, act, (agents, maps, tiers) = static.result()
    who, looks = pick_account(pool, version)
    # 어느 계정을 봤고 왜 못 찾았는지 앱에 보여줘요
    checked = [{k: x[k] for k in ("slot", "state", "why") if k in x} for x in looks]
    if not who:
        publish({"state": "none", "final": True, "checked": checked})
        return
    slot, session, h, puuid, hosts, found = (who[k] for k in ("slot", "session", "h", "puuid", "hosts", "found"))
    pd = f"https://pd.{who['shard']}.a.pvp.net"

    if not found:
        # 요원 선택 중: 상대 팀은 아직 알 수 없어서, 게임이 시작되면 바로 가져와요
        publish({"state": "select", "final": False, "account": slot})
        end, gone = time.time() + WAIT_SELECT, 0
        while not found and time.time() < end and gone < 5:
            time.sleep(3)
            found = find_match(session, hosts, h, "core-game", puuid)
            if not found:  # 누가 나가서 취소되면 둘 다 없어져요 (넘어가는 순간일 수도 있어서 몇 번 더 봐요)
                gone = 0 if find_match(session, hosts, h, "pregame", puuid) else gone + 1
    if not found:
        publish({"state": "none", "final": True, "checked": [{"slot": slot, "state": "none"}]})
        return

    host, match_id = found
    r = cm.call(session, "GET", f"{host}/core-game/v1/matches/{match_id}", h)
    if r.status_code == 404:  # 막 끝난 게임
        publish({"state": "none", "final": True, "checked": [{"slot": slot, "state": "none"}]})
        return
    if not r.ok:
        print(f"게임 정보 HTTP {r.status_code}: {r.text[:200]}")
        raise LiveError(f"라이엇 게임 정보 응답 {r.status_code}")
    match = r.json()
    players = [p for p in match.get("Players") or [] if p.get("Subject") and not p.get("IsCoach")]
    # 이름을 숨긴 사람은 이름을 아예 물어보지 않아요
    ask = [p["Subject"] for p in players if p["Subject"] == puuid or not (p.get("PlayerIdentity") or {}).get("Incognito")]
    jobs = {p["Subject"]: pool.submit(current_rank, pd, h, p["Subject"], tiers, act) for p in players}
    names = {}
    try:
        r = cm.call(session, "PUT", f"{pd}/name-service/v2/players", h, json=ask)
        names = {x.get("Subject"): {"name": x.get("GameName", ""), "tag": x.get("TagLine", "")} for x in (r.json() if r.ok else [])}
    except Exception as e:  # noqa: BLE001
        print("닉네임 조회 오류:", e)
    publish({**build(match, puuid, names, {s: j.result() for s, j in jobs.items()}, agents, maps), "account": slot})
    print(f"플레이어 {len(players)}명 저장")

    # 여기부터는 화면에 티어가 나온 뒤에 하는 일이라, 실패해도 티어 창에는 영향이 없어요
    try:
        cm.add_hidden(match_id, [p["Subject"] for p in players if p["Subject"] not in ask])
        cp.prefetch(h, pd, static.result(), [[s, *(names.get(s, {}).get(k) for k in ("name", "tag"))] for s in ask if s != puuid])
    except Exception as e:  # noqa: BLE001
        print("미리 찾기 실패:", e)


def main():
    try:
        run()
    except Exception as e:  # noqa: BLE001
        print("오류:", e)
        publish({"state": "error", "final": True, "error": "지금 게임 정보를 가져오지 못했어요. 잠시 뒤 다시 눌러 주세요."
                 f" ({e if isinstance(e, LiveError) else type(e).__name__})"})
        sys.exit(1)


if __name__ == "__main__":
    main()
