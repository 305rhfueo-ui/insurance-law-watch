# -*- coding: utf-8 -*-
"""소스별 수집.

이 파일이 가장 자주 깨진다. 정부 사이트 구조가 바뀌면 여기만 고친다.

fetch() 가 3단 폴백을 쓰는 이유
  2026-12-08 스파이크에서 Actions 러너의 DNS 가 www.law.go.kr 을 한 번
  못 풀었다(gaierror). 같은 러너에서 곧바로 다시 하니 풀렸다. 즉 일시적이다.
  주 1회만 도는 작업이라 한 번 실패하면 일주일을 날리므로, 재시도와
  DoH 해석, IP 직결까지 깔아 둔다. 셋 다 스파이크에서 동작을 확인했다.
"""
import http.client
import json
import re
import socket
import ssl
import time
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
TIMEOUT = 25
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9",
}


class FetchError(Exception):
    pass


def _doh(host):
    """Google DNS-over-HTTPS 로 A 레코드를 얻는다."""
    req = urllib.request.Request(
        "https://dns.google/resolve?name=%s&type=A" % urllib.parse.quote(host),
        headers={"accept": "application/dns-json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.load(r)
    for a in d.get("Answer", []):
        if a.get("type") == 1:
            return a["data"]
    return None


def _direct(ip, host, path, scheme):
    """IP 로 직접 붙고 Host 헤더·SNI 를 도메인으로 세운다."""
    if scheme == "https":
        ctx = ssl.create_default_context()
        sock = ctx.wrap_socket(
            socket.create_connection((ip, 443), timeout=TIMEOUT),
            server_hostname=host)
        conn = http.client.HTTPSConnection(ip, 443, timeout=TIMEOUT, context=ctx)
    else:
        sock = socket.create_connection((ip, 80), timeout=TIMEOUT)
        conn = http.client.HTTPConnection(ip, 80, timeout=TIMEOUT)
    conn.sock = sock
    try:
        conn.putrequest("GET", path, skip_host=True)
        conn.putheader("Host", host)
        for k, v in HEADERS.items():
            conn.putheader(k, v)
        conn.putheader("Connection", "close")
        conn.endheaders()
        resp = conn.getresponse()
        if resp.status >= 400:
            raise FetchError("IP 직결 HTTP %d" % resp.status)
        return resp.read()
    finally:
        conn.close()


def fetch(url, tries=3):
    """본문을 문자열로 돌려준다. 3단 폴백."""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname
    path = urllib.parse.quote(parts.path) or "/"
    if parts.query:
        path += "?" + parts.query
    safe_url = urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, urllib.parse.quote(parts.path),
         parts.query, ""))

    last = None

    # 1단 — 평범하게
    for i in range(tries):
        try:
            req = urllib.request.Request(safe_url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            last = e
            if i < tries - 1:
                time.sleep(2 * (i + 1))

    # 2단 — DoH 로 이름을 풀어 다시
    try:
        ip = _doh(host)
    except Exception as e:
        ip = None
        last = e
    if ip:
        # 3단 — IP 직결 + Host 헤더
        try:
            return _direct(ip, host, path, parts.scheme).decode("utf-8", "replace")
        except Exception as e:
            last = e

    raise FetchError("%s 실패 — %s: %s" % (url, type(last).__name__, str(last)[:120]))


# ══════════════════ 법제처 — 법령 현행 상태 ══════════════════

# 세 가지 형식을 한 식으로 받는다
#   법령     : 보험업법 [시행 2025. 1. 31.] [법률 제20436호, 2024. 9. 20., 타법개정]
#   고시     : 보험업감독규정 [시행 2026. 11. 9.] [금융위원회고시 제2026-49호, 2026. 11. 9., 일부개정]
#   세칙     : 보험업감독업무시행세칙 [시행 2026. 9. 10.] [금융감독원세칙 , 2026. 8. 28., 일부개정]
#              ↑ 번호가 아예 없다. 그래서 앞칸을 통째로 받고 뒤에서 쪼갠다.
_META = re.compile(
    r"\[시행\s*(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?\s*\]\s*"
    r"\[([^,\]]*),\s*(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?\s*,\s*([^\]]+?)\s*\]")

# "법률 제20436호" / "금융위원회고시 제2026-49호" / "금융감독원세칙"
_KIND_NO = re.compile(r"^\s*(\S+?)\s*(?:제\s*([\d\-]+)\s*호)?\s*$")

LAWS = [
    ("보험업법", "https://www.law.go.kr/법령/보험업법"),
    ("보험업법 시행령", "https://www.law.go.kr/법령/보험업법시행령"),
    ("보험업법 시행규칙", "https://www.law.go.kr/법령/보험업법시행규칙"),
    ("보험업감독규정", "https://www.law.go.kr/행정규칙/보험업감독규정"),
    ("보험업감독업무시행세칙", "https://www.law.go.kr/행정규칙/보험업감독업무시행세칙"),
]


def _d(y, m, d):
    return "%04d-%02d-%02d" % (int(y), int(m), int(d))


def law_status(name, url):
    """법령 한 건의 현행 상태. 실패하면 error 를 담아 돌려준다."""
    out = {"법령": name, "url": url, "확인시각": time.strftime("%Y-%m-%dT%H:%M:%S+09:00",
                                                          time.localtime(time.time() + 9 * 3600 - time.timezone))}
    try:
        html = fetch(url)
    except Exception as e:
        out["error"] = str(e)[:200]
        return out

    m = _META.search(html)
    if not m:
        out["error"] = "메타 문구를 못 찾음 (페이지 구조 변경 의심)"
        return out

    sy, sm, sd, head, py, pm, pd, how = m.groups()
    km = _KIND_NO.match(head)
    kind = km.group(1) if km else head.strip()
    no = (km.group(2) if km else None) or ""

    out.update({
        "종류": kind,              # 법률 / 대통령령 / 총리령 / 금융위원회고시 / 금융감독원세칙
        "공포번호": no,            # 세칙은 번호가 없어 빈 값. 공포일로 변경을 판정한다.
        "공포일": _d(py, pm, pd),
        "시행일": _d(sy, sm, sd),
        "개정구분": how.strip(),
        "제목줄": " ".join(m.group(0).split()),
    })
    # 변경 판정 키 — 번호가 있으면 번호, 없으면 공포일
    out["키"] = "%s|%s" % (out["공포번호"] or "-", out["공포일"])
    return out


def all_law_status():
    return [law_status(n, u) for n, u in LAWS]


# ══════════════════ 금융위 — 입법예고 / 규정변경예고 ══════════════════

FSC_LIST = "https://www.fsc.go.kr/po040301?curPage=%d"
FSC_VIEW = "https://www.fsc.go.kr/po040301/view?noticeId=%s"

# 제목에 이 말이 들어가면 우리 대상으로 본다
FSC_KEYWORDS = ("보험업법", "보험업감독규정", "보험업감독업무시행세칙",
                "보험업", "책임준비금", "재보험")

_FSC_ITEM = re.compile(
    r'<a[^>]+href="\.?/?po040301/view\?noticeId=(\d+)[^"]*"[^>]*>(.*?)</a>', re.S)
_TAG = re.compile(r"<[^>]+>")


def _clean(s):
    s = _TAG.sub(" ", s)
    for a, b in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                 ("&quot;", '"'), ("&#39;", "'"), ("&ldquo;", "“"), ("&rdquo;", "”"),
                 ("&ndash;", "–"), ("&middot;", "·"), ("&middot", "·")):
        s = s.replace(a, b)
    return " ".join(s.split())


def fsc_notices(pages=6, limit=40):
    """금융위 입법예고·규정변경예고 목록 중 보험 관련 건. 여러 쪽을 훑는다."""
    seen, items, err = set(), [], None
    for p in range(1, pages + 1):
        try:
            html = fetch(FSC_LIST % p)
        except Exception as e:
            err = str(e)[:200]
            break
        for m in _FSC_ITEM.finditer(html):
            nid = m.group(1)
            if nid in seen:
                continue
            seen.add(nid)
            title = _clean(m.group(2))
            if not title or not any(k in title for k in FSC_KEYWORDS):
                continue
            items.append({"id": nid, "제목": title, "url": FSC_VIEW % nid})
            if len(items) >= limit:
                return {"items": items}
    out = {"items": items}
    if err:
        out["error"] = err
    return out


# ── 예고 상세 ──────────────────────────────────────────────
# <div class="subject">제목</div>
# <div class="day"><span>2026-11-25</span><span>조회수 : 22122</span></div>
# <div class="info type2"><span><strong>구분</strong>입법예고</span>…<strong>예고기간</strong>2026-11-25 ~ 2027-01-04</span></div>
# <div class="body"><div class="cont">본문</div></div>

_SUBJ = re.compile(r'<div class="subject">(.*?)</div>', re.S)
_DAY = re.compile(r'<div class="day">(.*?)</div>', re.S)
_INFO = re.compile(r'<span><strong>([^<]+)</strong>(.*?)</span>', re.S)
_CONT = re.compile(r'<div class="body">.*?<div class="cont">(.*?)</div>\s*</div>', re.S)
# <div class="file-list"><span class="name">이름 (48 KB)</span>…<a href="/comm/getFile?...">
_FILE = re.compile(
    r'<div class="file-list">\s*<span class="name">(.*?)</span>(.*?)</div>', re.S)
_FILE_HREF = re.compile(r'href="(/comm/getFile[^"]+)"')
_PERIOD = re.compile(r"(\d{4}-\d{2}-\d{2})\s*~\s*(\d{4}-\d{2}-\d{2})")

# 본문을 절로 자른다 — "1. 개정이유", "2. 주요내용", "3. 의견제출"
# 공고마다 띄어쓰기가 다르다 — "1. 개정이유" / "1. 개정 이유" / "2. 주요 내용"
_SEC = re.compile(
    r"(?:^|\s)(\d)\s*\.\s*(개정\s*이유|제정\s*이유|주요\s*내용|의견\s*제출|그\s*밖의\s*사항)")


def fsc_detail(notice_id):
    """예고 상세 — 개정이유·주요내용·의견제출·첨부파일."""
    url = FSC_VIEW % notice_id
    out = {"id": str(notice_id), "url": url}
    try:
        html = fetch(url)
    except Exception as e:
        out["error"] = str(e)[:200]
        return out

    m = _SUBJ.search(html)
    if m:
        out["제목"] = _clean(m.group(1))
    m = _DAY.search(html)
    if m:
        d = re.search(r"\d{4}-\d{2}-\d{2}", _clean(m.group(1)))
        if d:
            out["등록일"] = d.group(0)

    for k, v in _INFO.findall(html):
        k, v = _clean(k), _clean(v)
        if k in ("구분", "법률구분", "담당부서", "담당자", "연락처"):
            out[k] = v
        elif k == "예고기간":
            out["예고기간"] = v
            p = _PERIOD.search(v)
            if p:
                out["예고시작"], out["예고종료"] = p.group(1), p.group(2)

    m = _CONT.search(html)
    body = _clean(m.group(1)) if m else ""
    out["본문"] = body[:9000]

    # 절 나누기 — 제목 끝(end)부터 다음 제목 시작(start)까지가 내용
    marks = [(mm.start(), mm.end(), mm.group(2).replace(" ", ""))
             for mm in _SEC.finditer(body)]
    for i, (_, head_end, name) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(body)
        seg = body[head_end:end].strip(" .·-–") .strip()
        if name in ("개정이유", "제정이유"):
            out["개정이유"] = seg[:2500]
        elif name == "주요내용":
            out["주요내용"] = seg[:4000]
        elif name == "의견제출":
            out["의견제출"] = seg[:2000]

    files, seen = [], set()
    for label, tail in _FILE.findall(html):
        name = _clean(label)
        h = _FILE_HREF.search(tail)
        if not name or not h or name in seen:
            continue
        seen.add(name)
        href = h.group(1).replace("&amp;", "&")
        files.append({"이름": name[:120], "url": "https://www.fsc.go.kr" + href})
    out["첨부"] = files[:12]
    return out


# ══════════════════ 국회 — 보험업법 개정안 (선택) ══════════════════
# v1 에서는 쓰지 않는다. 발의 단계까지 보려면 ASSEMBLY_API_KEY 를 넣고 켠다.

ASSEMBLY_BILL = "https://open.assembly.go.kr/portal/openapi/nzmimeepazxkubdpn"


def assembly_bills(api_key, query="보험업법", rows=20):
    if not api_key:
        return {"error": "ASSEMBLY_API_KEY 없음 — 건너뜀", "items": []}
    url = "%s?KEY=%s&Type=json&pIndex=1&pSize=%d&BILL_NAME=%s" % (
        ASSEMBLY_BILL, api_key, rows, urllib.parse.quote(query))
    try:
        raw = fetch(url)
        data = json.loads(raw)
    except Exception as e:
        return {"error": str(e)[:200], "items": []}

    rowsets = []
    for v in data.values():
        if isinstance(v, list):
            for part in v:
                if isinstance(part, dict) and "row" in part:
                    rowsets.extend(part["row"])
    items = [{
        "의안번호": r.get("BILL_NO"),
        "의안명": r.get("BILL_NAME"),
        "제안자": r.get("PROPOSER"),
        "제안일": r.get("PROPOSE_DT"),
        "처리상태": r.get("PROC_RESULT"),
        "url": r.get("DETAIL_LINK"),
    } for r in rowsets]
    return {"items": items}


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    print("── 법령 현행 상태 ──")
    for s in all_law_status():
        if "error" in s:
            print("  %-24s 실패: %s" % (s["법령"], s["error"]))
        else:
            print("  %-24s %s 제%s호 · 공포 %s · 시행 %s · %s"
                  % (s["법령"], s["종류"], s["공포번호"], s["공포일"], s["시행일"], s["개정구분"]))
    print("\n── 금융위 예고 (보험 관련) ──")
    r = fsc_notices()
    if r.get("error"):
        print("  실패:", r["error"])
    for it in r["items"][:10]:
        print("  [%s] %s" % (it["id"], it["제목"][:70]))
    if not r["items"]:
        print("  (현재 보험 관련 예고 없음)")
