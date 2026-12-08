# -*- coding: utf-8 -*-
"""스파이크 2차 — www.law.go.kr 만 집중 진단한다.

1차 결과: 러너에서 www.law.go.kr 은 DNS 실패(gaierror), 그런데
open.law.go.kr 은 정상이고 둘은 같은 IP(27.101.207.66)다.
일시적 실패인지, 이름 자체가 막힌 건지 가른다.

전략
  A) 그냥 getaddrinfo 를 간격 두고 5회
  B) IPv4 로만 getaddrinfo
  C) Google DoH 로 이름을 풀어 IP 를 얻는다
  D) 얻은 IP 로 직접 붙고 Host 헤더 + SNI 를 세워 본문을 받는다
       → 되면 '런타임 DoH 해석 + IP 직결' 로 우회 가능
"""
import http.client
import json
import socket
import ssl
import sys
import time
import urllib.parse
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")

HOST = "www.law.go.kr"
PATH = "/법령/보험업법"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

print("=" * 90)
print(" 스파이크 2차 — %s 집중 진단" % HOST)
print(" 시각 : %s UTC" % time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()))
print("=" * 90)

# ── A) 재시도 ──────────────────────────────────────────────
print("\n[A] getaddrinfo 5회 (3초 간격)")
got = None
for i in range(1, 6):
    try:
        info = socket.getaddrinfo(HOST, 443, proto=socket.IPPROTO_TCP)
        got = info[0][4][0]
        print("  %d회: 성공 → %s" % (i, got))
        break
    except Exception as e:
        print("  %d회: 실패 %s" % (i, type(e).__name__))
    time.sleep(3)

# ── B) IPv4 전용 ───────────────────────────────────────────
print("\n[B] IPv4 전용 getaddrinfo")
try:
    info = socket.getaddrinfo(HOST, 443, family=socket.AF_INET, proto=socket.IPPROTO_TCP)
    print("  성공 → %s" % info[0][4][0])
    got = got or info[0][4][0]
except Exception as e:
    print("  실패 %s" % type(e).__name__)

# ── C) Google DoH ─────────────────────────────────────────
print("\n[C] Google DNS-over-HTTPS 로 이름 해석")
doh_ip = None
try:
    req = urllib.request.Request(
        "https://dns.google/resolve?name=%s&type=A" % HOST,
        headers={"accept": "application/dns-json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.load(r)
    answers = [a["data"] for a in d.get("Answer", []) if a.get("type") == 1]
    print("  Status=%s  Answer=%s" % (d.get("Status"), answers or "없음"))
    if answers:
        doh_ip = answers[0]
except Exception as e:
    print("  실패 %s : %s" % (type(e).__name__, str(e)[:80]))

target_ip = got or doh_ip
print("\n  → 사용할 IP : %s" % (target_ip or "없음"))

# ── D) IP 직결 + Host 헤더 + SNI ───────────────────────────
print("\n[D] IP 직결로 본문 받기 (Host 헤더 + SNI)")
if not target_ip:
    print("  IP 를 못 구해 건너뜀")
else:
    try:
        ctx = ssl.create_default_context()
        t0 = time.time()
        conn = http.client.HTTPSConnection(
            target_ip, 443, timeout=25, context=ctx)
        # SNI 와 Host 를 실제 도메인으로 세운다
        conn._create_connection = socket.create_connection
        conn.sock = ctx.wrap_socket(
            socket.create_connection((target_ip, 443), timeout=25),
            server_hostname=HOST)
        conn.putrequest("GET", urllib.parse.quote(PATH), skip_host=True)
        conn.putheader("Host", HOST)
        conn.putheader("User-Agent", UA)
        conn.putheader("Accept", "text/html,*/*;q=0.8")
        conn.putheader("Accept-Language", "ko-KR,ko;q=0.9")
        conn.putheader("Connection", "close")
        conn.endheaders()
        resp = conn.getresponse()
        body = resp.read()
        el = time.time() - t0
        print("  HTTP %d  크기 %d  %.2fs" % (resp.status, len(body), el))
        loc = resp.getheader("Location")
        if loc:
            print("  Location: %s" % loc[:100])
        text = body.decode("utf-8", "replace")
        print("  본문 앞부분: %s" % " ".join(text.split())[:140])
        print("  '보험업법' 포함: %s" % ("예" if "보험업법" in text else "아니오"))
        print("  판정: %s" % ("우회 가능 — 런타임 DoH + IP 직결로 쓸 수 있다"
                              if resp.status < 400 and len(body) > 5000 else
                              "응답은 오나 본문이 기대와 다름"))
        conn.close()
    except Exception as e:
        print("  실패 %s : %s" % (type(e).__name__, str(e)[:120]))
        print("  판정: IP 직결도 막힘 — 해외 IP 차단으로 보아야 한다")

# ── E) 같은 서버의 open.law.go.kr 재확인 ───────────────────
print("\n[E] 대조군 — open.law.go.kr (같은 IP)")
try:
    info = socket.getaddrinfo("open.law.go.kr", 443, proto=socket.IPPROTO_TCP)
    print("  DNS 성공 → %s" % info[0][4][0])
except Exception as e:
    print("  DNS 실패 %s" % type(e).__name__)
