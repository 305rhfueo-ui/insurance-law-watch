# -*- coding: utf-8 -*-
"""수집 → 비교 → 분석 → 렌더. 단일 진입점.

  python scripts/watch.py                 평소 실행 (Actions 가 부른다)
  python scripts/watch.py --dry-run       수집·비교까지만. 파일도 안 쓰고 API 도 안 부른다
  python scripts/watch.py --no-analyze    감지는 하되 Claude 를 부르지 않는다
  python scripts/watch.py --force-event 보험업법
                                          snapshot 을 일부러 틀리게 만들어 전 경로를 통과시킨다

원칙 (계리·재공제 에이전트와 동일)
  · 해석이 갈리는 사항은 결론 내지 않고 '확인 필요' 로 표시해 담당자에게 넘긴다
  · 근거 조문을 반드시 병기한다
  · 같은 개정을 두 번 알리지 않는다
"""
import argparse
import csv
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
SITE = ROOT / "site"
MAPPING = ROOT / "mapping" / "대응표.csv"
REFERENCE = ROOT / "reference" / "공제사업감독기준_2025-685.md"
SNAPSHOT = DATA / "snapshot.json"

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


# ══════════════════ 대응표 · 감독기준 원문 ══════════════════

def load_mapping():
    if not MAPPING.exists():
        return []
    with MAPPING.open(encoding="utf-8-sig", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def mapping_for(law_name):
    """바뀐 법령에 걸리는 감독기준 조문들."""
    rows = load_mapping()
    hit = []
    for r in rows:
        target = (r.get("대응_법령") or "").strip()
        if not target:
            continue
        # '보험업법' 이 바뀌면 '보험업법' 행만. '시행령' 은 '보험업법 시행령' 행만.
        if target == law_name:
            hit.append(r)
    return hit


_ARTICLE = re.compile(r"^#{1,6}\s*(제\s*\d+\s*조(?:의\d+)?)\s*(?:\(([^)]*)\))?", re.M)


def article_text(article):
    """감독기준 원문에서 조문 하나를 뽑는다. 없으면 빈 문자열."""
    if not REFERENCE.exists():
        return ""
    txt = REFERENCE.read_text(encoding="utf-8", errors="replace")
    key = article.replace(" ", "")
    marks = [(m.start(), m.group(1).replace(" ", "")) for m in _ARTICLE.finditer(txt)]
    for i, (pos, name) in enumerate(marks):
        if name == key:
            end = marks[i + 1][0] if i + 1 < len(marks) else len(txt)
            return txt[pos:end].strip()[:4000]
    # 헤딩이 아니라 본문 중간에 있는 경우
    m = re.search(r"(제\s*%s\s*조[^\n]*\n(?:.{0,3000}?))(?=\n제\s*\d+\s*조|\Z)"
                  % re.escape(key.replace("제", "").replace("조", "")), txt, re.S)
    return m.group(1).strip() if m else ""


# ══════════════════ 수집 · 비교 ══════════════════

def collect(assembly_key=None):
    laws = sources.all_law_status()
    fsc = sources.fsc_notices()
    out = {
        "갱신시각": now_kst().isoformat(timespec="seconds"),
        "법령": {s["법령"]: s for s in laws},
        "금융위예고": {it["id"]: it for it in fsc.get("items", [])},
    }
    errs = [s["법령"] for s in laws if "error" in s]
    if fsc.get("error"):
        errs.append("금융위예고")
    out["수집오류"] = errs
    return out


def diff(old, new, force=None):
    """변경 목록. [{종류, 법령, 전, 후}]"""
    events = []
    o_laws = (old or {}).get("법령", {})
    for name, cur in new["법령"].items():
        if "error" in cur:
            continue
        prev = o_laws.get(name)
        if force and name == force:
            prev = dict(prev or cur)
            prev["키"] = "강제-테스트"
            prev["공포번호"] = "(이전값 없음)"
        if prev is None:
            continue  # 최초 실행 — 기준선만 잡고 알리지 않는다
        if prev.get("키") != cur.get("키"):
            events.append({"종류": "법령개정", "법령": name, "전": prev, "후": cur})

    o_fsc = set((old or {}).get("금융위예고", {}).keys())
    for nid, it in new["금융위예고"].items():
        if old is None:
            break  # 최초 실행
        if nid not in o_fsc:
            events.append({"종류": "예고", "법령": "금융위 예고", "후": it})
    return events


# ══════════════════ 분석 (Claude) ══════════════════

SYSTEM = """너는 건설공제조합 공제사업실의 규제 모니터링 담당자다.

조합은 국토교통부 관할이라 보험업법과 금융위 감독규정이 직접 적용되지 않는다.
그러나 「공제조합 공제사업감독기준」(국토교통부고시 제2025-685호)이 보험업 관련
규정을 준용·참조하므로, 보험업법이 바뀌면 조합은 국토부에 감독기준 개정을
건의해야 할 수 있다.

지켜야 할 것
- 근거 조문을 반드시 병기한다. 추측으로 조문 번호를 지어내지 않는다.
- 해석이 갈리는 사항은 결론을 내지 말고 '확인 필요'에 적는다.
- 주어진 자료에 없는 내용은 모른다고 적는다.
- 조합 내부의 대응 전략이나 건의서 문안은 쓰지 않는다. 공개 사이트에 실린다.
- 간결하게. 담당자가 30초 안에 읽을 수 있어야 한다."""

TEMPLATE = """다음 법령이 개정되었다.

## 변경 내용
법령명: {법령}
이전: {전}
현재: {후}
원문: {url}

## 우리 감독기준에서 이 법령에 걸리는 조문 (대응표)
{대응}

## 해당 감독기준 조문 원문
{조문원문}

---
아래 JSON 형식으로만 답하라. 다른 말은 쓰지 마라.

{{
  "무엇이_바뀌었나": "한두 문장. 공포번호·시행일 변화와 개정구분을 포함",
  "영향받는_감독기준": [
    {{"조문": "제40조", "관계": "준용|유사|참조", "영향": "한 문장"}}
  ],
  "조합_영향": "두세 문장. 영향이 없어 보이면 그렇게 적는다",
  "건의_필요성": "있음|없음|확인 필요",
  "확인_필요": ["담당자가 원문을 봐야 하는 지점을 항목으로"]
}}"""


def analyze(ev):
    """Claude 로 영향 분석. 실패해도 이벤트는 남긴다."""
    if ev["종류"] != "법령개정":
        return None
    try:
        from anthropic import Anthropic
    except ImportError:
        return {"분석오류": "anthropic 패키지 없음"}
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        return {"분석오류": "ANTHROPIC_API_KEY 없음 — 분석 건너뜀"}

    rows = mapping_for(ev["법령"])
    if rows:
         대응 = "\n".join(
            "- 감독기준 %s(%s) ↔ %s %s · 관계 %s · 확신 %s · %s"
            % (r.get("감독기준_조문", ""), r.get("감독기준_제목", ""),
               r.get("대응_법령", ""), r.get("대응_조문", ""),
               r.get("관계", ""), r.get("확신", ""), r.get("비고", ""))
            for r in rows)
         원문 = "\n\n".join(
            t for t in (article_text(r.get("감독기준_조문", "")) for r in rows[:6]) if t)
    else:
        대응 = "(대응표에 이 법령에 걸리는 조문이 아직 없다)"
        원문 = ""

    전, 후 = ev.get("전", {}), ev["후"]
    prompt = TEMPLATE.format(
        법령=ev["법령"],
        전="%s 제%s호 · 공포 %s · 시행 %s" % (전.get("종류", "?"), 전.get("공포번호", "?"),
                                          전.get("공포일", "?"), 전.get("시행일", "?")),
        후="%s 제%s호 · 공포 %s · 시행 %s · %s" % (후.get("종류", ""), 후.get("공포번호", "-"),
                                               후.get("공포일", ""), 후.get("시행일", ""),
                                               후.get("개정구분", "")),
        url=후.get("url", ""),
        대응=대응,
        조문원문=원문 or "(원문 미확보)")

    try:
        client = Anthropic()
        resp = client.messages.create(
            model=MODEL,
            max_tokens=16000,
            thinking={"type": "adaptive"},
            output_config={"effort": "high"},
            system=SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )
        if resp.stop_reason == "refusal":
            return {"분석오류": "모델이 응답을 거절했다"}
        text = "".join(b.text for b in resp.content if b.type == "text")
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return {"분석오류": "JSON 을 못 찾음", "원문": text[:600]}
        out = json.loads(m.group(0))
        out["_사용"] = {"입력": resp.usage.input_tokens, "출력": resp.usage.output_tokens}
        return out
    except Exception as e:
        return {"분석오류": "%s: %s" % (type(e).__name__, str(e)[:200])}


# ══════════════════ 렌더 ══════════════════

def render(snapshot):
    evs = []
    for p in sorted(EVENTS.glob("*.json"), reverse=True):
        evs.append(load_json(p, {}))
    save_json(SITE / "data.json", {
        "생성시각": now_kst().isoformat(timespec="seconds"),
        "감시현황": snapshot.get("법령", {}),
        "수집오류": snapshot.get("수집오류", []),
        "금융위예고": list(snapshot.get("금융위예고", {}).values()),
        "이벤트": evs,
        "대응표": load_mapping(),
    })


# ══════════════════ 본체 ══════════════════

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-analyze", action="store_true")
    ap.add_argument("--force-event", metavar="법령명")
    args = ap.parse_args()

    sys.stdout.reconfigure(encoding="utf-8")
    print("보험업법 모니터 · %s" % now_kst().strftime("%Y-%m-%d %H:%M KST"))

    old = load_json(SNAPSHOT, None)
    new = collect()

    for name, s in new["법령"].items():
        if "error" in s:
            print("  ! %-22s %s" % (name, s["error"]))
        else:
            print("    %-22s %s 제%s호 · 시행 %s"
                  % (name, s["종류"], s["공포번호"] or "-", s["시행일"]))
    print("    금융위 예고(보험) %d건" % len(new["금융위예고"]))

    events = diff(old, new, force=args.force_event)
    if old is None:
        print("\n  최초 실행 — 기준선만 저장한다. 알림 없음.")
    print("\n  변경 감지: %d건" % len(events))
    for e in events:
        print("    · [%s] %s" % (e["종류"], e["법령"]))

    if args.dry_run:
        print("\n  --dry-run : 파일을 쓰지 않고 끝낸다.")
        return 0

    made = []
    for e in events:
        if e["종류"] == "법령개정":
            eid = "%s-%s-%s" % (now_kst().strftime("%Y-%m-%d"),
                                e["법령"].replace(" ", ""), e["후"].get("공포번호") or e["후"].get("공포일"))
        else:
            eid = "%s-예고-%s" % (now_kst().strftime("%Y-%m-%d"), e["후"]["id"])
        path = EVENTS / ("%s.json" % re.sub(r"[^\w가-힣\-]", "", eid))
        if path.exists():
            print("    (이미 있음) %s" % path.name)
            continue
        rec = dict(e)
        rec["id"] = eid
        rec["감지시각"] = now_kst().isoformat(timespec="seconds")
        if not args.no_analyze:
            rec["분석"] = analyze(e)
        save_json(path, rec)
        made.append(path.name)
        print("    + %s" % path.name)

    save_json(SNAPSHOT, new)
    render(new)
    print("\n  신규 이벤트 %d건 · snapshot·site/data.json 갱신" % len(made))

    # Actions 가 읽을 출력
    gh = os.environ.get("GITHUB_OUTPUT")
    if gh:
        with open(gh, "a", encoding="utf-8") as f:
            f.write("new_events=%d\n" % len(made))
            f.write("summary=%s\n" % (", ".join(e["법령"] for e in events) or "없음"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
