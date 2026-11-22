class PeerUser:
    def __init__(self, user_id): self.user_id = user_id
class PeerChannel:
    def __init__(self, channel_id): self.channel_id = channel_id
class User:
    def __init__(self, id, bot=False, first_name="User", username=None):
        self.id, self.bot, self.first_name, self.username = id, bot, first_name, username
class Channel:
    def __init__(self, id, title="Chan", username=None, broadcast=True, access_hash=111):
        self.id, self.title, self.username, self.broadcast, self.access_hash = id, title, username, broadcast, access_hash
class InputPeerChannel:
    def __init__(self, channel_id, access_hash): self.channel_id, self.access_hash = channel_id, access_hash
class InputMessagesFilterDocument: pass
class MessageEntityUrl: pass
class MessageEntityTextUrl: pass
class MessageEntityMention: pass
class MessageEntityBold: pass
