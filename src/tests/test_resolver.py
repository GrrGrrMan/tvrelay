from tvrelay.resolver import extract_and_resolve

ALLOWED = ("v.douyin.com", "vm.tiktok.com", "vt.tiktok.com", "b23.tv")


def test_raw_douyin_room_id():
    assert extract_and_resolve("646454278948", ALLOWED) == "https://live.douyin.com/646454278948"


def test_douyin_share_text_shortlink():
    called = []

    def fake_resolver(url, timeout, ua):
        called.append(url)
        return "https://www.douyin.com/search/test?live_web_rid=646454278948&foo=bar"

    raw = "复制打开抖音，看看直播 https://v.douyin.com/AbCdEf/ 精彩!"
    result = extract_and_resolve(raw, ALLOWED, resolver=fake_resolver)
    assert called == ["https://v.douyin.com/AbCdEf/"]
    assert result == "https://live.douyin.com/646454278948"


def test_ssrf_substring_bypass_blocked():
    called = []

    def fake_resolver(url, timeout, ua):
        called.append(url)
        return "https://live.douyin.com/111111"

    raw = "http://127.0.0.1:8080/test?ref=v.douyin.com"
    result = extract_and_resolve(raw, ALLOWED, resolver=fake_resolver)
    assert called == []
    assert result == "http://127.0.0.1:8080/test?ref=v.douyin.com"


def test_tiktok_live_normalized():
    raw = "https://www.tiktok.com/@creator/live?enter_from_merge=share"
    assert extract_and_resolve(raw, ALLOWED) == "https://www.tiktok.com/@creator/live"


def test_empty_or_invalid():
    assert extract_and_resolve("", ALLOWED) == ""
    assert extract_and_resolve("no link here", ALLOWED) == ""
    assert extract_and_resolve("file:///etc/passwd", ALLOWED) == ""