import json
import rules


def test_parse_proxy_formats():
    assert rules.parse_proxy("") is None
    assert rules.parse_proxy("1.2.3.4:8080") == {"server": "http://1.2.3.4:8080"}
    assert rules.parse_proxy("1.2.3.4:8080:user:pass") == {
        "server": "http://1.2.3.4:8080",
        "username": "user",
        "password": "pass",
    }
    assert rules.parse_proxy("http://user:p@ssword@gw.example.com:10001") == {
        "server": "http://gw.example.com:10001",
        "username": "user",
        "password": "p@ssword",
    }


def test_is_skip_response():
    assert rules.is_skip_response("SKIP") is True
    assert rules.is_skip_response("  skip. ") is True
    assert rules.is_skip_response("SKIP: off topic") is True
    assert rules.is_skip_response("he is the skipper of the team") is False
    assert rules.is_skip_response("") is True


def test_atomic_write_and_queue_dedup(tmp_path, monkeypatch):
    monkeypatch.setattr(rules, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(rules, "LOCK_DIR", str(tmp_path / "state" / ".locks"))

    target = tmp_path / "sample.json"
    rules.atomic_write_json(str(target), {"ok": True})
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True}

    item = {"tweet_id": "12345", "text": "hello"}
    rules.append_to_queue("test_acc", "camo", item)
    rules.append_to_queue("test_acc", "camo", item)
    q = rules.load_queue("test_acc")
    assert len(q["camo"]) == 1

    rules.remove_from_queue("test_acc", "camo", "12345")
    q_after = rules.load_queue("test_acc")
    assert len(q_after["camo"]) == 0
