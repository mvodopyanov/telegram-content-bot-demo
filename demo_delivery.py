"""Exercise Bot.publish against SQLite with no network or credentials."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from bot import APIError, Bot, Store


class OfflineBot(Bot):
    def __init__(self, path, calls):
        self.store = Store(path)
        self.calls = calls
        self.timeout = False

    def menu(self, chat, pack):
        self.calls.append("menu")

    def send(self, chat, text):
        self.calls.append("shopping")
        if self.timeout:
            raise APIError(uncertain=True)

    def document(self, chat, pack):
        self.calls.append("document")


@patch("bot.time.sleep", return_value=None)
def main(_sleep):
    pack = {"shopping": "Demo"}
    with TemporaryDirectory(dir=Path(__file__).parent) as folder:
        path = Path(folder) / "demo.sqlite3"
        calls = []
        first = OfflineBot(path, calls)
        try:
            first.publish(pack, "demo")
            assert calls == ["menu", "shopping", "document"]
            assert first.store.delivery("demo:document") == "sent"
        finally:
            first.store.db.close()
        second = OfflineBot(path, calls)
        try:
            second.publish(pack, "demo")
            assert len(calls) == 3
            print("Restart: 3 initial calls, 0 duplicates")
            second.timeout = True
            try:
                second.publish(pack, "timeout")
            except APIError as error:
                assert error.uncertain
            else:
                raise AssertionError("Expected simulated timeout")
            assert second.store.delivery("timeout:shopping") == "uncertain"
            try:
                second.publish(pack, "timeout")
            except RuntimeError as error:
                assert "manual review" in str(error)
            else:
                raise AssertionError("Expected manual review")
            assert calls[3:] == ["menu", "shopping"]
            print("Timeout: uncertain, retry blocked until manual review")
        finally:
            second.store.db.close()


if __name__ == "__main__":
    main()
