# 발로란트 상점 알림 앱

매일 오전 9시(상점 초기화) 직후 내 발로란트 상점을 자동으로 확인하고,
**찜한 스킨이 뜨면 디스코드로 알림**을 보내요. 폰에서 여는 웹앱으로
오늘 상점·야시장·보유 스킨을 보고, 찜 목록을 고칠 수 있어요.

> ⚠️ 라이엇 공식 기능이 아니에요. 커뮤니티에서 쓰는 비공식 방법이라 약관상 회색지대이고, 계정 제재 가능성이 0은 아니에요.
> 로그인 쿠키는 **비밀번호와 같아요.** 절대 다른 사람에게 보여주지 마세요.

비용은 모두 무료예요 (GitHub Actions + GitHub Pages).

---

## 한 번만 하면 되는 설정 (약 15분)

### 1단계. 디스코드 웹후크 만들기
1. 디스코드 앱에서 알림 받을 서버를 열어요. (없으면 왼쪽 **+** → "직접 만들기"로 나만의 서버를 만드세요)
2. 서버 이름 길게 누르기 → **설정** → **연동** → **웹후크** → **새 웹후크**
3. 이름을 "발로 상점"처럼 바꾸고, 알림 받을 채널을 고른 뒤 **웹후크 URL 복사**
4. 복사한 주소(`https://discord.com/api/webhooks/...`)를 메모장에 잠깐 붙여 두세요.

### 2단계. 라이엇 로그인 쿠키 가져오기
상점을 보려면 내 계정으로 로그인된 "쿠키"가 필요해요. **PC가 있으면 PC가 훨씬 쉬워요.**

**PC (크롬) 방법**
1. 크롬에 [Cookie-Editor](https://chromewebstore.google.com/search/Cookie-Editor) 확장 프로그램을 설치해요.
2. 아래 주소를 열고 라이엇 계정으로 로그인해요. **"로그인 상태 유지"를 꼭 체크**하세요.
   `https://auth.riotgames.com/authorize?redirect_uri=https%3A%2F%2Fplayvalorant.com%2Fopt_in&client_id=play-valorant-web-prod&response_type=token%20id_token&nonce=1&scope=account%20openid`
3. 로그인 후 playvalorant.com 으로 넘어가면 성공이에요.
4. 이제 `https://auth.riotgames.com/userinfo` 를 열고, 오른쪽 위 Cookie-Editor 아이콘 → **Export** → **JSON** 을 눌러요. (클립보드에 복사돼요)
5. 목록에 `ssid` 가 있는지 확인하세요. 없으면 2번부터 다시 해 주세요.

**안드로이드 폰 방법**
1. Play 스토어에서 **Firefox** 를 설치해요.
2. Firefox 메뉴 → **부가 기능** → "Cookie-Editor" 검색해서 추가해요. (검색에 안 나오면 PC 방법을 써 주세요)
3. 위 PC 방법의 2~5번을 Firefox에서 똑같이 해요. Cookie-Editor는 Firefox 메뉴 → 부가 기능 → Cookie-Editor 에서 열 수 있어요.

### 3단계. GitHub에 비밀값 2개 넣기
저장소 페이지 → **Settings** → 왼쪽 **Secrets and variables** → **Actions** → **New repository secret**

| Name (그대로 입력) | Secret (값) |
|---|---|
| `RIOT_COOKIES` | 2단계에서 복사한 쿠키 JSON 전체 |
| `DISCORD_WEBHOOK_URL` | 1단계에서 복사한 웹후크 주소 |

### 4단계. 웹앱용 GitHub 토큰 만들기 (찜 저장, "지금 확인" 버튼용)
1. [새 토큰 만들기 페이지](https://github.com/settings/personal-access-tokens/new) 를 열어요.
2. Token name: `valo-shop` / Expiration: **366 days**(또는 원하는 기간)
3. Repository access: **Only select repositories** → 이 저장소(`valorant-shop`)만 선택
4. Permissions → Repository permissions 에서
   - **Contents** → `Read and write`
   - **Actions** → `Read and write`
5. 맨 아래 **Generate token** → 나온 `github_pat_...` 를 복사해요.
6. 웹앱을 열고 ⚙️ **설정** 탭 → GitHub 토큰 칸에 붙여넣고 **설정 저장**. (이 폰 브라우저에만 저장돼요)

### 5단계. 웹앱 열기 + 홈 화면에 추가
- 주소: `https://<내 GitHub 아이디>.github.io/valorant-shop/`
- 크롬 메뉴(⋮) → **홈 화면에 추가** 하면 앱처럼 아이콘이 생겨요.
- 🛒 탭의 **지금 상점 다시 확인** 을 한 번 눌러서 제대로 되는지 확인하세요. 1~2분 뒤 상점이 보이면 끝!

---

## 사용법
- **❤️ 찜 탭**: 스킨 이름을 검색하거나 총 종류를 골라 ♡ 를 누른 뒤 **찜 목록 저장**.
- **🛒 오늘 상점**: 오늘 상점 4개 + 야시장(열렸을 때) + VP 잔액. 찜한 스킨은 빨갛게 빛나요.
- **🎒 보유**: 내가 가진 스킨 목록.
- **⚙️ 설정**: "매일 상점 요약도 받기"를 켜면 찜과 상관없이 매일 상점 4개를 디스코드로 받아요.
- 자동 확인은 매일 **오전 9시 3분쯤** 돌아요. GitHub 사정으로 10~30분 늦을 때도 있어요.

## 쿠키 다시 등록하기 (만료됐을 때)
디스코드에 "⚠️ 쿠키가 만료됐어요" 알림이 오면:
1. 2단계를 다시 해서 쿠키 JSON 을 복사하고
2. 저장소 → Settings → Secrets and variables → Actions → `RIOT_COOKIES` 옆 ✏️ → 새 값으로 저장
3. 웹앱에서 **지금 상점 다시 확인** 을 눌러요.

매번 확인할 때 쿠키를 자동으로 갱신해 두기 때문에 보통은 오래 가지만, 라이엇에서 다른 기기 로그인·비밀번호 변경 등이 있으면 끊길 수 있어요.

## 참고
- 이 저장소는 웹앱을 무료로 열기 위해 **공개(public)** 예요. 오늘 상점과 보유 스킨 목록은 다른 사람도 볼 수 있지만, 계정 이름이나 쿠키는 올라가지 않아요. (쿠키는 GitHub 비밀값과 암호화된 캐시에만 있어요)
- 찜 목록은 `docs/data/wishlist.json` 에서 직접 고쳐도 돼요. 스킨 ID 대신 `"프라임"` 처럼 이름 일부를 넣어도 매칭돼요.
