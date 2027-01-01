"""WhatsApp group export -> de-duplicated news items.

Input: the .txt produced by WhatsApp "Export chat" (Android or iOS layout,
optionally inside the .zip WhatsApp makes when media is included).
Output: only the items not seen in earlier runs, with sender names and
phone numbers removed. Repeat posts (same text, lightly edited text,
same link, same attached file) count as one item.

The seen-state file stores only hashes (no message text), so it is safe
to commit. Raw exports must never be committed.

  python -m psx_monitor.whatsapp <export.txt|.zip> [--state data/news/seen.json]
                                  [--since YYYY-MM-DD] [--no-save] [--json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import re
import sys
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "news" / "seen.json"
KEEP_DAYS = 120          # forget hashes older than this
NEAR_DUP_BITS = 4        # simhash Hamming distance treated as "same item"
MIN_TOKENS_FOR_SIMHASH = 8

_INVIS = dict.fromkeys(map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\ufeff\u2066\u2067\u2068\u2069"), None)

# Android: "31/12/2026, 21:05 - Name: text"  or "12/31/26, 9:05 PM - Name: text"
_ANDROID = re.compile(
    r"^(?P<d>\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}),?\s+(?P<t>\d{1,2}:\d{2}(?::\d{2})?(?:\s?[APap]\.?[Mm]\.?)?)\s+[-–]\s+(?P<rest>.*)$")
# iOS: "[31/12/2026, 9:05:12 PM] Name: text"
_IOS = re.compile(
    r"^\[(?P<d>\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}),?\s+(?P<t>\d{1,2}:\d{2}(?::\d{2})?(?:\s?[APap]\.?[Mm]\.?)?)\]\s+(?P<rest>.*)$")

_URL = re.compile(r"https?://\S+", re.I)
_PHONE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{8,}\d(?!\w)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_ATTACH = [
    re.compile(r"^(?P<f>.+?\.\w{2,5})\s+\(file attached\)", re.I),          # Android
    re.compile(r"<attached:\s*(?P<f>[^>]+)>", re.I),                          # iOS
]
_MEDIA_OMITTED = re.compile(r"<media omitted>|image omitted|video omitted|document omitted|"
                            r"audio omitted|sticker omitted|gif omitted", re.I)
_SYSTEM = re.compile(r"(joined using this group's invite link|added|left|removed|changed the subject|"
                     r"changed this group's|changed the group|created group|messages and calls are end-to-end|"
                     r"deleted this message|this message was deleted|you deleted this message|"
                     r"pinned a message|changed their phone number|is now an admin)", re.I)
_EDITED = re.compile(r"\s*<this message was edited>\s*$", re.I)
_TRACKING = re.compile(r"[?&](utm_[^=&]+|fbclid|gclid|igshid|si|s|ref)=[^&#]*", re.I)


@dataclass
class Message:
    when: dt.datetime
    text: str = ""
    attachment: str | None = None
    lines: list[str] = field(default_factory=list)


def _parse_dt(d: str, t: str, dayfirst: bool) -> dt.datetime | None:
    d = re.sub(r"[.-]", "/", d)
    a, b, y = d.split("/")
    if len(y) == 2:
        y = "20" + y
    day, mon = (int(a), int(b)) if dayfirst else (int(b), int(a))
    t = t.upper().replace(".", "").replace("\u202f", " ").strip()
    fmt = None
    for f in ("%I:%M:%S %p", "%I:%M %p", "%I:%M:%S%p", "%I:%M%p", "%H:%M:%S", "%H:%M"):
        try:
            tm = dt.datetime.strptime(t, f).time()
            fmt = f
            break
        except ValueError:
            continue
    if fmt is None:
        return None
    try:
        return dt.datetime(int(y), mon, day, tm.hour, tm.minute, tm.second)
    except ValueError:
        return None


def _guess_dayfirst(lines: list[str]) -> bool:
    """Day-first unless some date has first field > 12 only in the month slot."""
    first_gt12 = second_gt12 = 0
    for ln in lines[:5000]:
        m = _ANDROID.match(ln) or _IOS.match(ln)
        if not m:
            continue
        a, b = re.split(r"[/.-]", m["d"])[:2]
        first_gt12 += int(a) > 12
        second_gt12 += int(b) > 12
    return not (second_gt12 > first_gt12)  # Pakistan default: day-first


def read_export(path: Path) -> str:
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".txt")]
            if not names:
                raise ValueError("zip has no chat .txt inside")
            names.sort(key=lambda n: ("chat" not in n.lower(), len(n)))
            return z.read(names[0]).decode("utf-8", errors="replace")
    return path.read_text(encoding="utf-8", errors="replace")


def parse(raw: str) -> list[Message]:
    lines = [ln.translate(_INVIS).rstrip("\r") for ln in raw.splitlines()]
    dayfirst = _guess_dayfirst(lines)
    msgs: list[Message] = []
    for ln in lines:
        m = _ANDROID.match(ln) or _IOS.match(ln)
        when = _parse_dt(m["d"], m["t"], dayfirst) if m else None
        if m and when:
            rest = m["rest"]
            # "Name: text"  -- system lines have no colon after the name
            if ": " in rest:
                _sender, body = rest.split(": ", 1)   # sender is discarded (privacy)
            else:
                if _SYSTEM.search(rest):
                    continue
                body = rest
            msgs.append(Message(when=when, lines=[body]))
        elif msgs:
            msgs[-1].lines.append(ln)
    out = []
    for msg in msgs:
        body = "\n".join(msg.lines).strip()
        body = _EDITED.sub("", body)
        if _SYSTEM.fullmatch(body.strip()) or body.lower() in ("this message was deleted", "you deleted this message"):
            continue
        for rx in _ATTACH:
            a = rx.search(body)
            if a:
                msg.attachment = a["f"].strip()
                body = rx.sub("", body).strip()
                break
        body = _MEDIA_OMITTED.sub("", body).strip()
        msg.text = scrub(body)
        if msg.text or msg.attachment:
            out.append(msg)
    return out


def scrub(text: str) -> str:
    """Remove phone numbers and e-mail addresses (member privacy); keep URLs."""
    urls = _URL.findall(text)
    tmp = _URL.sub("\x00", text)
    tmp = _EMAIL.sub("[email]", tmp)
    tmp = _PHONE.sub(lambda m: m.group(0) if _looks_numeric_data(m.group(0)) else "[phone]", tmp)
    for u in urls:
        tmp = tmp.replace("\x00", u, 1)
    return tmp.strip()


def _looks_numeric_data(s: str) -> bool:
    """Keep market numbers (166,739.28), dates and short figures - only 10-13 digit runs are phones."""
    s = s.strip()
    digits = re.sub(r"\D", "", s)
    if "," in s or not 10 <= len(digits) <= 13:
        return True
    if re.fullmatch(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}.*", s):   # a date
        return True
    return bool(re.fullmatch(r"\d+\.\d+", s))


def canon_url(u: str) -> str:
    u = u.rstrip(").,;'\"")
    u = _TRACKING.sub("", u).rstrip("?&")
    u = re.sub(r"^https?://(www\.|m\.)?", "", u, flags=re.I).rstrip("/")
    return u.lower()


def canon_file(name: str) -> str:
    n = name.lower()
    n = re.sub(r"^\d{8}-", "", n)                       # iOS "00000012-report.pdf"
    n = re.sub(r"^(img|vid|doc|ptt|aud)-\d{8}-wa\d+", r"\1", n)
    n = re.sub(r"\s*\(\d+\)(?=\.\w+$)", "", n)          # "report (1).pdf"
    return n


def norm_text(text: str) -> str:
    t = unicodedata.normalize("NFKC", text).lower()
    t = _URL.sub(" ", t)
    t = re.sub(r"^\s*forwarded( many times)?\s*", "", t)
    t = re.sub(r"[^\w\s%.]", " ", t)                    # drop emoji / punctuation
    t = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def simhash(tokens: list[str]) -> int:
    v = [0] * 64
    grams = [" ".join(tokens[i:i + 2]) for i in range(max(1, len(tokens) - 1))]
    for g in grams:
        h = int.from_bytes(hashlib.blake2b(g.encode(), digest_size=8).digest(), "big")
        for i in range(64):
            v[i] += 1 if h >> i & 1 else -1
    return sum(1 << i for i in range(64) if v[i] > 0)


def keys_for(msg: Message) -> tuple[list[str], int | None]:
    """Exact-match keys (text hash, each URL, attachment) plus a simhash."""
    keys = []
    nt = norm_text(msg.text)
    tokens = nt.split()
    if tokens:
        keys.append("t:" + hashlib.sha256(nt.encode()).hexdigest()[:20])
    for u in _URL.findall(msg.text):
        keys.append("u:" + hashlib.sha256(canon_url(u).encode()).hexdigest()[:20])
    if msg.attachment:
        keys.append("f:" + hashlib.sha256(canon_file(msg.attachment).encode()).hexdigest()[:20])
    sh = simhash(tokens) if len(tokens) >= MIN_TOKENS_FOR_SIMHASH else None
    return keys, sh


def _is_dup(keys, sh, msg: Message, seen_keys: set, seen_sh: list[int]) -> bool:
    text_keys = [k for k in keys if k.startswith("t:")]
    url_keys = [k for k in keys if k.startswith("u:")]
    file_keys = [k for k in keys if k.startswith("f:")]
    if any(k in seen_keys for k in text_keys + file_keys):
        return True
    # A bare link (little text of its own) repeated = same item
    if url_keys and len(norm_text(msg.text).split()) <= 12 and all(k in seen_keys for k in url_keys):
        return True
    if sh is not None and any(bin(sh ^ s).count("1") <= NEAR_DUP_BITS for s in seen_sh):
        return True
    return False


def load_state(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text())
    return {"keys": {}, "simhash": {}, "last_msg": None}


def save_state(path: Path, state: dict, today: dt.date) -> None:
    cutoff = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()
    state["keys"] = {k: d for k, d in state["keys"].items() if d >= cutoff}
    state["simhash"] = {k: d for k, d in state["simhash"].items() if d >= cutoff}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=0, sort_keys=True))


def new_items(msgs: list[Message], state: dict, since: dt.datetime | None = None):
    """Return (fresh_items, repeats_skipped). Mutates state."""
    seen_keys = set(state["keys"])
    seen_sh = [int(s, 16) for s in state["simhash"]]
    last = dt.datetime.fromisoformat(state["last_msg"]) if state.get("last_msg") else None
    fresh, repeats = [], 0
    for msg in sorted(msgs, key=lambda m: m.when):
        if since and msg.when < since:
            continue
        keys, sh = keys_for(msg)
        if not keys:
            continue
        day = msg.when.date().isoformat()
        if _is_dup(keys, sh, msg, seen_keys, seen_sh):
            repeats += 1
        else:
            fresh.append(msg)
        for k in keys:
            seen_keys.add(k)
            state["keys"].setdefault(k, day)
            state["keys"][k] = max(state["keys"][k], day)
        if sh is not None:
            seen_sh.append(sh)
            state["simhash"][f"{sh:016x}"] = day
        if last is None or msg.when > last:
            last = msg.when
    state["last_msg"] = last.isoformat() if last else None
    return fresh, repeats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export", type=Path)
    ap.add_argument("--state", type=Path, default=STATE)
    ap.add_argument("--since", help="ignore messages before this date (YYYY-MM-DD)")
    ap.add_argument("--no-save", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    msgs = parse(read_export(a.export))
    state = load_state(a.state)
    since = dt.datetime.fromisoformat(a.since) if a.since else None
    fresh, repeats = new_items(msgs, state, since)
    if not a.no_save:
        save_state(a.state, state, dt.date.today())
    if a.json:
        print(json.dumps({"parsed": len(msgs), "new": len(fresh), "repeats": repeats,
                          "items": [{"when": m.when.isoformat(timespec="minutes"), "text": m.text,
                                     "attachment": m.attachment} for m in fresh]}, ensure_ascii=False, indent=1))
    else:
        print(f"parsed {len(msgs)} messages | new items {len(fresh)} | repeats skipped {repeats}")
        for i, m in enumerate(fresh, 1):
            att = f" [file: {m.attachment}]" if m.attachment else ""
            print(f"\n#{i} {m.when:%d-%b %H:%M}{att}\n{m.text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
