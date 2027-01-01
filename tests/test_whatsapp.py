import datetime as dt
import io
import zipfile

from psx_monitor import whatsapp as wa

ANDROID = """\
31/12/2026, 09:01 - Messages and calls are end-to-end encrypted. No one outside of this chat can read them.
31/12/2026, 09:02 - Admin created group "PSX Research"
31/12/2026, 09:05 - Admin: SBP keeps policy rate unchanged at 12pc; MPC cites oil risk from Iran tensions and Dec CPI outlook
31/12/2026, 09:06 - Ali Khan: +92 300 1234567 call me for the file
31/12/2026, 09:10 - Admin: AHL Strategy 2027.pdf (file attached)
AHL Strategy 2027
31/12/2026, 09:30 - Admin: Forwarded
SBP keeps policy rate unchanged at 12pc!! MPC cites oil risk from Iran tensions and Dec CPI outlook 🔥
31/12/2026, 10:00 - Admin: https://www.brecorder.com/news/40456135/oil-surges?utm_source=wa
31/12/2026, 10:15 - Admin: https://brecorder.com/news/40456135/oil-surges
31/12/2026, 11:00 - Admin: KSE-100 closed at 168,254.74, up 1,193 points.
Volume 445m shares.
31/12/2026, 11:01 - Admin: <Media omitted>
31/12/2026, 11:02 - Admin: This message was deleted
31/12/2026, 11:05 - Bilal left
"""

IOS = """\
[01/01/2027, 9:05:12 AM] Admin: Petrol raised Rs2 to Rs308/litre, diesel cut Rs2 to Rs309 from 1 Jan per OGRA notification
[01/01/2027, 9:06:00 AM] Admin: \u200e<attached: 00000012-AHL Strategy 2027.pdf>
[01/01/2027, 9:07:00 AM] Admin: SBP keeps policy rate unchanged at 12pc; MPC cites oil risk from Iran tensions and Dec CPI outlook <This message was edited>
"""


def test_parse_android_strips_system_and_senders():
    msgs = wa.parse(ANDROID)
    texts = [m.text for m in msgs]
    assert not any("end-to-end" in t or "created group" in t or "left" == t for t in texts)
    assert not any("Admin" in t or "Ali Khan" in t for t in texts)
    assert "[phone]" in texts[1] and "1234567" not in texts[1]
    assert any(m.attachment == "AHL Strategy 2027.pdf" for m in msgs)
    multi = [m for m in msgs if "168,254.74" in m.text][0]
    assert "Volume 445m" in multi.text          # continuation line kept
    assert multi.when == dt.datetime(2026, 12, 31, 11, 0)


def test_dedupe_within_export():
    state = {"keys": {}, "simhash": {}, "last_msg": None}
    fresh, repeats = wa.new_items(wa.parse(ANDROID), state)
    texts = [m.text for m in fresh]
    assert sum("policy rate" in t for t in texts) == 1   # forwarded copy w/ emoji = same
    assert sum("brecorder" in t for t in texts) == 1     # same link, tracking param stripped
    assert repeats == 2


def test_dedupe_across_runs_and_ios():
    state = {"keys": {}, "simhash": {}, "last_msg": None}
    wa.new_items(wa.parse(ANDROID), state)
    fresh, repeats = wa.new_items(wa.parse(IOS), state)
    assert [m.text[:6] for m in fresh] == ["Petrol"]     # same PDF + edited repost skipped
    assert repeats == 2
    assert fresh[0].when == dt.datetime(2027, 1, 1, 9, 5, 12)


def test_reimport_same_export_gives_nothing_new():
    state = {"keys": {}, "simhash": {}, "last_msg": None}
    wa.new_items(wa.parse(ANDROID), state)
    fresh, _ = wa.new_items(wa.parse(ANDROID), state)
    assert fresh == []


def test_market_numbers_and_dates_not_scrubbed():
    assert wa.scrub("KSE-100 168,254.74 on 2026-12-31, target 1,200,000") == \
        "KSE-100 168,254.74 on 2026-12-31, target 1,200,000"
    assert wa.scrub("contact 03001234567") == "contact [phone]"


def test_zip_export_and_state_roundtrip(tmp_path):
    z = tmp_path / "WhatsApp Chat with PSX Research.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("WhatsApp Chat with PSX Research.txt", ANDROID)
        f.writestr("00000012-AHL Strategy 2027.pdf", b"%PDF")
    assert "policy rate" in wa.read_export(z)
    st = tmp_path / "seen.json"
    state = wa.load_state(st)
    wa.new_items(wa.parse(wa.read_export(z)), state)
    wa.save_state(st, state, dt.date(2027, 1, 1))
    raw = st.read_text()
    assert "policy" not in raw and "Admin" not in raw     # hashes only
    assert wa.load_state(st)["last_msg"].startswith("2026-12-31T11:00")  # media-only post dropped
