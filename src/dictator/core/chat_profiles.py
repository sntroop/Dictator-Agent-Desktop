import re
from hashlib import sha256

from .jsonstore import JsonStore


def native_telegram_account(chat: str | None) -> str | None:
    """The native Telegram session uses its hexadecimal user ID, including the test-DC bit."""
    match = re.fullmatch(r"local-td-([0-9a-f]{1,16})", chat or "")
    return str(int(match[1], 16)) if match else None


class ChatProfiles:
    def __init__(self, path):
        self.store = JsonStore(path)

    def get(self, chat):
        return dict(self.store.value.get(chat, {}))

    @staticmethod
    def suggested_agents(agents, messages, title=""):
        def terms(text):
            # Prefixes match common case endings in local agent names and descriptions.
            return {word[:6] for word in re.findall(r"[^\W\d_]{3,}", text.casefold())
                    if word not in {"the", "and", "for", "you", "with", "this", "что", "как", "для", "это", "мне", "про"}}

        topics = terms(title)
        for msg in [m for m in messages[-30:] if m.get("role") == "user"][-5:]:
            topics.update(terms((msg.get("text") or "")[:1600]))
        ranked = []
        for agent in agents:
            score = 3 * len(topics & terms(agent.name)) + len(topics & terms(agent.instructions[:4000]))
            if score:
                ranked.append((-score, agent.name.casefold(), agent.id, agent))
        return [row[-1] for row in sorted(ranked)[:3]]

    def listed(self, account):
        return [chat for chat, p in self.store.value.items() if str(account) in p.get("listed_accounts", [])]

    def show_in_account(self, chat, account, show):
        account = str(int(account))
        accounts = set(self.get(chat).get("listed_accounts", []))
        if show:
            accounts.add(account)
        else:
            accounts.discard(account)
        self.set(chat, listed_accounts=sorted(accounts) or None)

    def forget(self, chat):
        def remove(data):
            data.pop(chat, None)
        self.store.update(remove)

    def set(self, chat, **values):
        def change(data):
            profile = {**data.get(chat, {}), **values}
            profile = {key: value for key, value in profile.items() if value is not None}
            updated = dict(data)
            if profile:
                updated[chat] = profile
            else:
                updated.pop(chat, None)
            return updated
        self.store.update(change)

    def link(self, account_id, peer_id, title):
        account_id, peer_id = str(int(account_id)), str(int(peer_id))
        key = "local-peer-" + sha256(f"{account_id}/{peer_id}".encode()).hexdigest()[:24]
        self.set(key, peer={"account_id": account_id, "chat": peer_id, "title": str(title)[:150]})
        return key
