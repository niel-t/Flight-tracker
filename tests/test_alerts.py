from flights.alerts import detect_drop


def test_drop_threshold():
    assert detect_drop(1000, 960, None, 5) is None
    assert detect_drop(1000, 940, None, 5) == "dropped 6%"


def test_target():
    assert detect_drop(700, 640, 650, 50) == "below target"
    assert detect_drop(640, 640, 650, 5) is None          # already below: no repeat
    assert detect_drop(None, 600, 650, 5) == "below target"


def test_first_price_without_target_is_quiet():
    assert detect_drop(None, 600, None, 5) is None


def test_target_only_is_quiet_above_the_target():
    assert detect_drop(1000, 800, 749, 5, True) is None
    assert detect_drop(800, 750, 749, 5, True) is None
    assert detect_drop(800, 749, 749, 5, True) == "below target"
    assert detect_drop(740, 690, 749, 5, True) == "dropped 7%"


def test_issue_mentions_and_assigns_the_owner(monkeypatch):
    import httpx
    from flights import alerts
    sent = {}
    monkeypatch.setattr(alerts.httpx, "post", lambda url, **kw: sent.update(kw, url=url) or httpx.Response(201))
    assert alerts.open_issue("me/repo", "t", "Deal", "text")
    assert sent["url"].endswith("/repos/me/repo/issues") and sent["json"]["assignees"] == ["me"] and sent["json"]["body"] == "@me text"
    assert not alerts.open_issue("me/repo", "", "Deal", "text")
