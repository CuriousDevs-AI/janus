"""Email tracking, the parts with no database: signed tokens, the machine-open heuristics, and the
HTML version of an email with its links rewritten and the pixel added."""

from janus_api.crm import email_tracking as t


def test_tokens_are_signed_and_refuse_any_change() -> None:
    token = t.make_token("o", 7, 1234)
    assert t.read_token(token, "o") == (7, 1234, 0)
    # Numbers only: no address, name or subject ever travels in the link.
    assert "@" not in token and len(token) < 60
    body, signature = token.split(".")
    # Another company, another row, the other kind, or a changed signature: refused.
    for forged in (
        f"o8x1234x0.{signature}",
        f"o7x1235x0.{signature}",
        f"c7x1234x0.{signature}",
        f"{body}.{signature[:-1]}A" if signature[-1] != "A" else f"{body}.{signature[:-1]}B",
        body,
        "",
        "o7x1234x0.." + signature,
    ):
        assert t.read_token(forged, "o") is None
        assert t.read_token(forged, "c") is None
    click = t.make_token("c", 7, 1234, 3)
    assert t.read_token(click, "c") == (7, 1234, 3)
    assert t.read_token(click, "o") is None  # an open token never works as a click, or back


def test_machine_opens_are_labelled_honestly() -> None:
    later = 3600.0
    chrome = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
    )
    assert t.classify(chrome, later) == "browser"
    assert t.classify("Microsoft Office/16.0 (Windows NT 10.0; Microsoft Outlook 16.0)", later) == (
        "mail_app"
    )
    # Apple Mail and its Privacy Protection proxy load images on their own.
    apple = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)"
    )
    assert t.classify(apple, later) == "apple_mail"
    assert t.classify("Mozilla/5.0", later) == "apple_mail"
    gmail = (
        "Mozilla/5.0 (Windows NT 5.1; rv:11.0) Gecko Firefox/11.0 (via ggpht.com GoogleImageProxy)"
    )
    assert t.classify(gmail, later) == "gmail_proxy"
    assert t.classify("YahooMailProxy; https://help.yahoo.com/kb/yahoo-mail-proxy", later) == (
        "yahoo_proxy"
    )
    for scanner in (
        "",
        "python-requests/2.31",
        "Barracuda Sentinel",
        "curl/8.0",
        "Go-http-client/1.1",
    ):
        assert t.classify(scanner, later) == "scanner"
    # Within seconds of the send it is the receiving server, not a person.
    assert t.classify(chrome, 1.0, "open") == "prefetch"
    assert t.classify(chrome, 10.0, "open") == "browser"
    assert t.classify(chrome, 10.0, "click") == "prefetch"
    assert t.classify(chrome, 45.0, "click") == "browser"
    for automatic in ("apple_mail", "gmail_proxy", "yahoo_proxy", "scanner", "prefetch"):
        assert automatic in t.AUTOMATIC
    assert "browser" not in t.AUTOMATIC and "mail_app" not in t.AUTOMATIC


def test_links_are_found_labelled_and_only_http() -> None:
    text = (
        "Hi Asha,\n"
        "Price list: https://shop.example/prices.pdf.\n"
        "See (https://shop.example/a_(b)) and https://shop.example/prices.pdf again.\n"
        "javascript:alert(1) ftp://files.example/x http://user:pw@evil.example/\n"
        "Unsubscribe: https://app.example/unsubscribe/1:2:email:abc"
    )
    links = t.find_links(text)
    assert [(link.position, link.url, link.label) for link in links] == [
        (1, "https://shop.example/prices.pdf", "Price list"),
        (2, "https://shop.example/a_(b)", "shop.example/a_(b)"),
    ]
    assert t.safe_url("javascript:alert(1)") is None
    assert t.safe_url("https://ok.example/\r\nSet-Cookie:x") is None
    assert t.safe_url("//evil.example") is None
    many = "\n".join(f"https://shop.example/{n}" for n in range(30))
    assert len(t.find_links(many)) == t.MAX_LINKS


def test_html_version_rewrites_links_escapes_text_and_adds_the_pixel() -> None:
    text = "Price list: https://shop.example/p?a=1&b=2\n<b>not bold</b>\nBye https://app.example/unsubscribe/x"
    tracked = {"https://shop.example/p?a=1&b=2": "https://app.example/e/c/TOKEN"}
    out = t.render_html(text, tracked, "https://app.example/e/o/PIXEL")
    assert '<a href="https://app.example/e/c/TOKEN">https://shop.example/p?a=1&amp;b=2</a>' in out
    assert "&lt;b&gt;not bold&lt;/b&gt;" in out
    # The unsubscribe link goes straight to its page.
    assert '<a href="https://app.example/unsubscribe/x">' in out
    assert '<img src="https://app.example/e/o/PIXEL" width="1" height="1" alt=""' in out


def test_settings_are_cleaned_to_known_values() -> None:
    assert t.clean_settings(None) == {"sales": True, "transactional": False, "expiresDays": 90}
    assert t.clean_settings({"sales": False, "transactional": "yes", "expiresDays": 7}) == {
        "sales": False,
        "transactional": False,
        "expiresDays": 90,
    }
    assert t.category_of({"sequence_id": 1}, t.source_of({"sequence_id": 1})) == "sales"
    assert t.source_of({"workflow_id": "4", "workflow_name": "Workflow: Welcome"}) == "workflow"
    assert t.category_of({}, "workflow") == "transactional"
    assert t.source_of({"quote_id": "9"}) == "quote"
    assert t.source_of({}) == "manual"


def test_the_mail_carries_text_html_and_the_attachment() -> None:
    from janus_api.whatsapp.providers.base import Account, Upload
    from janus_api.whatsapp.providers.email import build

    account = Account(
        "email", "email:s@shop.example", "", "", "", {"from_address": "s@shop.example"}
    )
    payload = {
        "to": "asha@buyer.example",
        "subject": "Prices",
        "message_id": "<janus.1@shop.example>",
        "text": "Price list: https://shop.example/p",
        "html": t.render_html("Price list: https://shop.example/p", {}, "https://app/e/o/x"),
    }
    mail = build(account, payload, Upload(b"%PDF-1.4", "application/pdf", "quote.pdf"))
    assert mail.get_content_type() == "multipart/mixed"
    assert "Price list" in str(mail.get_body(("plain",)).get_content())  # type: ignore[union-attr]
    assert "/e/o/x" in str(mail.get_body(("html",)).get_content())  # type: ignore[union-attr]
    assert [a.get_filename() for a in mail.iter_attachments()] == ["quote.pdf"]
    # Without tracking the email is plain text, as before.
    plain = build(account, {k: v for k, v in payload.items() if k != "html"}, None)
    assert plain.get_content_type() == "text/plain"
