from scriptorium_worker.worker import handle


def test_ping():
    assert handle("ping", {})["ok"] is True


def test_status():
    res = handle("status", {})
    assert res["plugin"] == "dev.ami3go.scriptorium"
    assert res["state"] == "scaffold"


def test_commands_surface():
    for method in ["open", "ink", "daily_scroll", "save_reply", "link_context", "sync_now"]:
        res = handle(method, {"session": "s1", "text": "hello"})
        assert res["ok"] is True
