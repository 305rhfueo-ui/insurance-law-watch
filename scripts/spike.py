# -*- coding: utf-8 -*-
"""도달성 스파이크 — GitHub Actions 러너에서 법령 소스에 닿는지 측정한다.

이 파일은 버린다. 결과를 docs/진행기록.md 에 옮겨 적은 뒤 삭제할 것.

측정하는 것
  · DNS 가 풀리는가            → 안 풀리면 네트워크/DNS 문제
  · TCP 연결이 되는가           → 여기서 타임아웃이면 방화벽 드롭 의심
  · HTTP 응답이 오는가          → 상태코드 · 최종 URL · 본문 크기
  · 본문에 기대한 말이 들어있나 → 차단 안내 페이지를 200 으로 주는 경우를 걸러낸다

표준 라이브러리만 쓴다. pip install 단계를 없애 변수를 줄이기 위해서.
"""
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
TIMEOUT = 20

# (이름, URL, 본문에 있어야 할 말)
TARGETS = [
    ("법제처 웹 · 보험업법 본문",
     "https://www.law.go.kr/법령/보험업법", "보험업법"),
    ("법제처 웹 · 시행령 본문",
     "https://www.law.go.kr/법령/보험업법시행령", "시행령"),
    ("법제처 DRF API (등록 없이)",
     "http://www.law.go.kr/DRF/lawSearch.do?OC=test&target=law&type=XML&query=보험업법", "<"),
    ("법제처 공동활용 포털",
     "https://open.law.go.kr/LSO/openApi/guideResult.do", "API"),
    ("열린국회정보 포털",
     "https://open.assembly.go.kr/portal/openapi/main.do", "국회"),
    ("열린국회정보 API (키 없이)",
     "https://open.assembly.go.kr/portal/openapi/nzmimeepazxkubdpn?Type=json&pSize=3", ""),
    ("금융위 · 홈",
     "https://www.fsc.go.kr/", "금융위"),
    ("금융위 · 입법예고 목록",
     "https://www.fsc.go.kr/po040301", ""),
    ("국민참여입법센터",
     "https://opinion.lawmaking.go.kr/", ""),
    ("법제처 moleg",
     "https://www.moleg.go.kr/", ""),
]


def runner_ip():
    try:
        with urllib.request.urlopen("https://api.ipify.org", timeout=10) as r:
            return r.read().decode().strip()
    except Exception as e:
        return "확인 실패 (%s)" % type(e).__name__


def check(name, url, expect):
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname
    port = parts.port or (443 if parts.scheme == "https" else 80)
    row = {"이름": name, "호스트": host}

    # 1) DNS
    t0 = time.time()
    try:
        info = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        row["DNS"] = info[0][4][0]
    except Exception as e:
        row["DNS"] = "실패 %s" % type(e).__name__
        row["TCP"] = row["HTTP"] = "-"
        row["판정"] = "DNS 실패"
        return row

    # 2) TCP
    t0 = time.time()
    try:
        s = socket.create_connection((host, port), timeout=TIMEOUT)
        s.close()
        row["TCP"] = "%.2fs" % (time.time() - t0)
    except Exception as e:
        row["TCP"] = "실패 %s (%.1fs)" % (type(e).__name__, time.time() - t0)
        row["HTTP"] = "-"
        row["판정"] = "TCP 차단 의심"
        return row

    # 3) HTTP
    t0 = time.time()
    try:
        # 한글 경로를 퍼센트 인코딩
        safe = urllib.parse.urlsplit(url)
        url2 = urllib.parse.urlunsplit((
            safe.scheme, safe.netloc,
            urllib.parse.quote(safe.path), safe.query, safe.fragment))
        req = urllib.request.Request(url2, headers={
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ko-KR,ko;q=0.9",
        })
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ctx) as r:
            body = r.read()
            row["HTTP"] = "%d" % r.status
            row["크기"] = "%d" % len(body)
            row["시간"] = "%.2fs" % (time.time() - t0)
            row["최종URL"] = r.geturl()[:70]
            text = body.decode("utf-8", "replace")
            row["본문"] = " ".join(text.split())[:90]
            if expect and expect not in text:
                row["판정"] = "응답은 오나 기대 문구 없음 (차단 안내 가능)"
            else:
                row["판정"] = "정상"
    except urllib.error.HTTPError as e:
        row["HTTP"] = "%d" % e.code
        row["크기"] = "-"
        row["시간"] = "%.2fs" % (time.time() - t0)
        row["판정"] = "HTTP 오류"
        try:
            row["본문"] = " ".join(e.read().decode("utf-8", "replace").split())[:90]
        except Exception:
            row["본문"] = ""
    except Exception as e:
        row["HTTP"] = "실패 %s" % type(e).__name__
        row["시간"] = "%.2fs" % (time.time() - t0)
        row["판정"] = "HTTP 차단/타임아웃 의심"
        row["본문"] = str(e)[:90]
    return row


print("=" * 100)
print(" 도달성 스파이크")
print(" 러너 공인 IP : %s" % runner_ip())
print(" 시각         : %s UTC" % time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()))
print("=" * 100)

rows = []
for name, url, expect in TARGETS:
    r = check(name, url, expect)
    rows.append(r)
    print("\n▌%s" % name)
    print("  URL    : %s" % url)
    print("  DNS    : %s" % r.get("DNS", "-"))
    print("  TCP    : %s" % r.get("TCP", "-"))
    print("  HTTP   : %s   크기 %s   %s" % (r.get("HTTP", "-"), r.get("크기", "-"), r.get("시간", "-")))
    if r.get("최종URL"):
        print("  최종   : %s" % r["최종URL"])
    if r.get("본문"):
        print("  본문   : %s" % r["본문"])
    print("  판정   : %s" % r.get("판정", "-"))

print("\n" + "=" * 100)
print(" 요약")
print("=" * 100)
print(" %-30s %-8s %-10s %-12s %s" % ("소스", "HTTP", "크기", "TCP", "판정"))
for r in rows:
    print(" %-30s %-8s %-10s %-12s %s"
          % (r["이름"][:30], r.get("HTTP", "-"), r.get("크기", "-"),
             r.get("TCP", "-"), r.get("판정", "-")))

ok = sum(1 for r in rows if r.get("판정") == "정상")
print("\n 정상 %d / 전체 %d" % (ok, len(rows)))
