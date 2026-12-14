from orb_bot.alerts import Alerter


def test_payload_formats():
    assert Alerter("https://discord.com/api/webhooks/1/x").payload("hi") == {"content": "hi"}
    assert Alerter("https://api.telegram.org/botT/sendMessage", "42").payload("hi") == {"chat_id": "42", "text": "hi"}
    assert Alerter("https://example.com/hook").payload("hi") == {"text": "hi"}


def test_no_url_records_only():
    a = Alerter()
    a.send("x")
    assert a.sent == ["[ORB] x"]
