class PeerUser:
    def __init__(self, user_id): self.user_id = user_id
class PeerChannel:
    def __init__(self, channel_id): self.channel_id = channel_id
class User:
    def __init__(self, id, bot=False, first_name="User", username=None, last_name=None):
        self.id, self.bot, self.first_name, self.username, self.last_name = id, bot, first_name, username, last_name
class ChatAdminRights:
    def __init__(self, post_messages=False, **flags):
        self.post_messages = post_messages
        for k, v in flags.items():
            setattr(self, k, v)
class Channel:
    def __init__(self, id, title="Chan", username=None, broadcast=True, access_hash=111, default_banned_rights=None,
                 creator=None, admin_rights=None, left=False, min=False):
        self.id, self.title, self.username, self.broadcast, self.access_hash = id, title, username, broadcast, access_hash
        self.default_banned_rights = default_banned_rights
        # what Telegram tells about OUR OWN rights in this channel (None = not an admin / not told)
        self.creator, self.admin_rights, self.left, self.min = creator, admin_rights, left, min
class InputPeerChannel:
    def __init__(self, channel_id, access_hash): self.channel_id, self.access_hash = channel_id, access_hash
class InputUserEmpty: pass
class InputUser:
    def __init__(self, user_id, access_hash): self.user_id, self.access_hash = user_id, access_hash
class InputMessagesFilterDocument: pass
class UpdatePendingJoinRequests:
    def __init__(self, peer, requests_pending=0, recent_requesters=()):
        self.peer, self.requests_pending, self.recent_requesters = peer, requests_pending, list(recent_requesters)
class UpdateChatParticipantAdmin:
    def __init__(self, chat_id, user_id, is_admin=True, version=1):
        self.chat_id, self.user_id, self.is_admin, self.version = chat_id, user_id, is_admin, version
class UpdateChannelParticipant:
    def __init__(self, channel_id, user_id, actor_id=1, date=0, prev_participant=None, new_participant=None):
        self.channel_id, self.user_id = channel_id, user_id
        self.actor_id, self.date = actor_id, date
        self.prev_participant, self.new_participant = prev_participant, new_participant

_RIGHTS = ("view_messages", "send_messages", "send_media", "send_stickers", "send_gifs", "send_games",
           "send_inline", "embed_links", "send_polls", "change_info", "invite_users", "pin_messages",
           "manage_topics", "send_photos", "send_videos", "send_roundvideos", "send_audios",
           "send_voices", "send_docs", "send_plain")
class ChatBannedRights:
    def __init__(self, until_date, **flags):
        self.until_date = until_date
        for k in _RIGHTS:
            setattr(self, k, bool(flags.pop(k, False)))
        if flags:
            raise TypeError("unknown rights: %s" % sorted(flags))

# media
class MessageMediaPhoto:
    def __init__(self, photo=None): self.photo = photo
class MessageMediaDocument:
    def __init__(self, document=None): self.document = document
class MessageMediaWebPage: pass
class MessageMediaPoll: pass
class Photo:
    def __init__(self, id, sizes=None): self.id, self.sizes = id, sizes or []
class Document:
    def __init__(self, id, size=None, mime_type="", attributes=None):
        self.id, self.size, self.mime_type, self.attributes = id, size, mime_type, attributes or []
class PhotoStrippedSize:
    def __init__(self, bytes): self.bytes = bytes
class DocumentAttributeFilename:
    def __init__(self, file_name): self.file_name = file_name
class DocumentAttributeAudio:
    def __init__(self, duration=0, title=None, performer=None, voice=False):
        self.duration, self.title, self.performer, self.voice = duration, title, performer, voice

# formatting entities
class MessageEntityUrl:
    def __init__(self, offset=0, length=0): self.offset, self.length = offset, length
class MessageEntityTextUrl:
    def __init__(self, offset=0, length=0, url=""): self.offset, self.length, self.url = offset, length, url
class MessageEntityMention:
    def __init__(self, offset=0, length=0): self.offset, self.length = offset, length
class MessageEntityMentionName:
    def __init__(self, offset=0, length=0, user_id=0): self.offset, self.length, self.user_id = offset, length, user_id
class MessageEntityBold:
    def __init__(self, offset=0, length=0): self.offset, self.length = offset, length

# inline / reply keyboards (the real ones have the same names and fields)
class KeyboardButtonCallback:
    def __init__(self, text, data, requires_password=None):
        self.text, self.data, self.requires_password = text, data, requires_password
class KeyboardButtonUrl:
    def __init__(self, text, url): self.text, self.url = text, url
class KeyboardButtonGame:
    def __init__(self, text): self.text = text
class KeyboardButtonSwitchInline:
    def __init__(self, text, query="", same_peer=False): self.text, self.query, self.same_peer = text, query, same_peer
class KeyboardButton:
    def __init__(self, text): self.text = text
class KeyboardButtonRow:
    def __init__(self, buttons): self.buttons = list(buttons)
class ReplyInlineMarkup:
    def __init__(self, rows): self.rows = list(rows)
class ReplyKeyboardMarkup:
    def __init__(self, rows): self.rows = list(rows)
