# -*- coding: utf-8 -*-
"""수집 → 비교 → 요약 → 렌더. 단일 진입점.

  python scripts/watch.py                 평소 실행 (Actions 가 부른다)
  python scripts/watch.py --dry-run       수집·비교까지만. 파일도 안 쓰고 API 도 안 부른다
  python scripts/watch.py --no-summary    Claude 를 부르지 않는다
  python scripts/watch.py --force-event 보험업법
                                          snapshot 을 일부러 틀리게 만들어 전 경로를 통과시킨다
  python scripts/watch.py --resummarize   이미 받은 예고를 다시 요약한다 (프롬프트 고쳤을 때)

무엇을 모으나
  ① 법령 현황 — 보험업법·시행령·시행규칙·감독규정·시행세칙의 공포번호·시행일
  ② 개정 예고 — 금융위 입법예고/규정변경예고의 개정이유·주요내용·의견제출기한·첨부파일
     이것이 이 에이전트의 핵심이다. 규제기관이 직접 쓴 '개정 주요내용' 이기 때문.

원칙
  · 해석이 갈리면 결론 내지 않고 '확인 필요' 로 표시한다
  · 같은 것을 두 번 알리지 않는다
  · 첫 실행은 기준선만 잡고 알리지 않는다
"""
import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import sources  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
EVENTS = DATA / "events"
NOTICES = DATA / "notices.json"
SNAPSHOT = DATA / "snapshot.json"
SITE = ROOT / "site"

MODEL = "claude-opus-5-5"
KST = datetime.timezone(datetime.timedelta(hours=9))


def now_kst():
    return datetime.datetime.now(KST)


def load_json(p, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ══════════════════ 요약 (Claude) ══════════════════

SYSTEM = """너는 건설공제조합 공제사업실 담당자를 돕는다.

조합은 국토교통부 관할이라 보험업법과 금융위 감독규정이 직접 적용되지 않는다.
다만 조합의 공제사업은 보험과 구조가 같아서, 보험 쪽 규제 변화가 조합의 업무·상품·
준비금 적립 방식에 참고가 되거나 나중에 감독기준 개정 논의로 이어질 수 있다.

조합이 하는 일 — 건설공사공제 · 조립공제 · 완성공사물공제 · (해외)근로자재해공제 ·
영업배상책임공제 · 단체상해공제 · 공사대금채권공제, 그리고 이들의 재공제(재보험).
준비금 적립, 공제계리, 재공제 회계처리가 주요 업무다.

지켜야 할 것
- 금융위 예고에는 조합과 무관한 것이 많이 섞인다. 관련성을 솔직하게 낮게 매겨라.
  억지로 연결하지 마라. '없음' 이 정답인 경우가 많다.
- 주어진 자료에 없는 내용은 지어내지 마라. 조문 번호를 추측하지 마라.
- 확실하지 않으면 '확인 필요' 에 적어라.
- 조합 내부의 대응 방침이나 건의 문안은 쓰지 마라. 공개 사이트에 실린다.
- 간결하게. 담당자가 20초 안에 읽고 열어볼지 말지 정할 수 있어야 한다."""

TEMPLATE = """금융위원회 예고다.

제목: {제목}
구분: {구분} · {법률구분}
예고기간: {예고기간}

## 개정이유
{개정이유}

## 주요내용
{주요내용}

---
아래 JSON 으로만 답하라. 다른 말은 쓰지 마라.

{{
  "관련성": "높음|보통|낮음|없음",
  "관련성_이유": "한 문장. 조합 업무와 어떻게 닿는지 또는 왜 무관한지",
  "핵심": ["개정의 핵심을 한 줄씩, 최대 3개"],
  "확인_필요": ["담당자가 원문이나 첨부를 봐야 할 지점. 없으면 빈 배열"]
}}"""


def summarize(notice):
    try:
        from anthropic import Anthropic
    except ImportError:
        return {"요약오류": "anthropic 패키지 없음"}
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        return {"요약오류": "ANTHROPIC_API_KEY 없음 — 요약 건너뜀"}

    prompt = TEMPLATE.format(
        제목=notice.get("제목", ""),
        구분=notice.get("구분", ""),
        법률구분=notice.get("법률구분", ""),
        예고기간=notice.get("예고기간", "—"),
        개정이유=notice.get("개정이유") or "(본문에서 못 찾음)",
        주요내용=notice.get("주요내용") or notice.get("본문", "")[:3000] or "(없음)")
    try:
        client = Anthropic()
        resp = client.messages.create(
            model=MODEL,
            max_tokens=8000,
            thinking={"type": "adaptive"},
            output_config={"effort": "medium"},
            system=SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )
        if resp.stop_reason == "refusal":
            return {"요약오류": "모델이 응답을 거절했다"}
        text = "".join(b.text for b in resp.content if b.type == "text")
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return {"요약오류": "JSON 을 못 찾음", "원문": text[:500]}
        out = json.loads(m.group(0))
        out["_사용"] = {"입력": resp.usage.input_tokens, "출력": resp.usage.output_tokens}
        return out
    except Exception as e:
        return {"요약오류": "%s: %s" % (type(e).__name__, str(e)[:200])}


# ══════════════════ 수집 ══════════════════

def collect_laws():
    laws = sources.all_law_status()
    return {s["법령"]: s for s in laws}


def collect_notices(cache, no_summary=False, resummarize=False):
    """목록을 훑고, 처음 보는 건만 상세를 받아 요약한다."""
    lst = sources.fsc_notices(pages=6)
    new_ids = []
    for it in lst.get("items", []):
        nid = it["id"]
        if nid in cache and not resummarize:
            continue
        d = sources.fsc_detail(nid)
        if d.get("error"):
            print("    ! 상세 실패 [%s] %s" % (nid, d["error"]))
            continue
        d["수집시각"] = now_kst().isoformat(timespec="seconds")
        if not no_summary:
            d["요약"] = summarize(d)
        if nid not in cache:
            new_ids.append(nid)
        cache[nid] = d
    return cache, new_ids, lst.get("error")


# ══════════════════ 렌더 ══════════════════

def dday(end):
    if not end:
        return None
    try:
        e = datetime.date.fromisoformat(end)
    except Exception:
        return None
    return (e - now_kst().date()).days


def render(laws, notices, errs):
    items = sorted(notices.values(),
                   key=lambda d: (d.get("등록일") or "", d.get("id")), reverse=True)
    for d in items:
        d["남은일수"] = dday(d.get("예고종료"))
    evs = [load_json(p, {}) for p in sorted(EVENTS.glob("*.json"), reverse=True)]
    save_json(SITE / "data.json", {
        "생성시각": now_kst().isoformat(timespec="seconds"),
        "법령현황": laws,
        "예고": items,
        "변경이력": evs,
        "수집오류": errs,
    })


# ══════════════════ 본체 ══════════════════

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-summary", action="store_true")
    ap.add_argument("--resummarize", action="store_true")
    ap.add_argument("--force-event", metavar="법령명")
    args = ap.parse_args()

    sys.stdout.reconfigure(encoding="utf-8")
    print("보험업법 모니터 · %s" % now_kst().strftime("%Y-%m-%d %H:%M KST"))

    # ① 법령 현황
    old = load_json(SNAPSHOT, None)
    laws = collect_laws()
    errs = [n for n, s in laws.items() if "error" in s]
    for n, s in laws.items():
        if "error" in s:
            print("  ! %-22s %s" % (n, s["error"]))
        else:
            print("    %-22s %s 제%s호 · 시행 %s"
                  % (n, s["종류"], s["공포번호"] or "-", s["시행일"]))

    # 법령 변경 감지
    events = []
    o_laws = (old or {}).get("법령", {})
    for name, cur in laws.items():
        if "error" in cur:
            continue
        prev = o_laws.get(name)
        if args.force_event and name == args.force_event:
            prev = dict(prev or cur)
            prev["키"] = "강제-테스트"
            prev["공포번호"] = "(이전값 없음)"
        if prev is None:
            continue
        if prev.get("키") != cur.get("키"):
            events.append({"법령": name, "전": prev, "후": cur})

    if old is None:
        print("\n  최초 실행 — 법령 기준선만 저장한다.")
    print("  법령 변경: %d건" % len(events))
    for e in events:
        print("    · %s" % e["법령"])

    if args.dry_run:
        cache = load_json(NOTICES, {})
        lst = sources.fsc_notices(pages=6)
        have = sum(1 for it in lst.get("items", []) if it["id"] in cache)
        print("  예고 목록 %d건 (이미 받은 것 %d건)" % (len(lst.get("items", [])), have))
        for it in lst.get("items", []):
            print("    [%s] %s" % (it["id"], it["제목"][:60]))
        print("\n  --dry-run : 파일을 쓰지 않고 끝낸다.")
        return 0

    # ② 예고 수집
    cache = load_json(NOTICES, {})
    first_run = not cache
    cache, new_ids, lerr = collect_notices(
        cache, no_summary=args.no_summary, resummarize=args.resummarize)
    if lerr:
        errs.append("금융위 목록")
    print("  예고 %d건 보관 · 신규 %d건" % (len(cache), len(new_ids)))
    for nid in new_ids:
        d = cache[nid]
        rel = (d.get("요약") or {}).get("관련성", "—")
        print("    + [%s] %s  (관련성 %s)" % (nid, d.get("제목", "")[:48], rel))

    # ③ 이벤트 파일 (법령 변경만)
    made = []
    for e in events:
        eid = "%s-%s-%s" % (now_kst().strftime("%Y-%m-%d"),
                            e["법령"].replace(" ", ""),
                            e["후"].get("공포번호") or e["후"].get("공포일"))
        path = EVENTS / ("%s.json" % re.sub(r"[^\w가-힣\-]", "", eid))
        if path.exists():
            continue
        rec = dict(e)
        rec["id"] = eid
        rec["감지시각"] = now_kst().isoformat(timespec="seconds")
        save_json(path, rec)
        made.append(path.name)
        print("    + %s" % path.name)

    save_json(SNAPSHOT, {"갱신시각": now_kst().isoformat(timespec="seconds"), "법령": laws})
    save_json(NOTICES, cache)
    render(laws, cache, errs)

    alert = len(made) + (0 if first_run else len(new_ids))
    print("\n  알릴 것 %d건 (법령 %d · 신규 예고 %d%s)"
          % (alert, len(made), len(new_ids), ", 첫 실행이라 예고는 알리지 않음" if first_run else ""))

    gh = os.environ.get("GITHUB_OUTPUT")
    if gh:
        with open(gh, "a", encoding="utf-8") as f:
            f.write("new_count=%d\n" % alert)
            f.write("new_notices=%s\n" % ("" if first_run else ",".join(new_ids)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
