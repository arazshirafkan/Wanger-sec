"""Fake request objects: they only remember their keyword arguments."""
class _Req:
    def __init__(self, **kw):
        self.__dict__.update(kw)
    def __repr__(self):
        return "%s(%s)" % (type(self).__name__, ", ".join("%s=%r" % kv for kv in sorted(self.__dict__.items())))

class channels:
    class ToggleAntiSpamRequest(_Req): pass
    class DeleteParticipantHistoryRequest(_Req): pass
    class ToggleSlowModeRequest(_Req): pass
    class GetFullChannelRequest(_Req): pass

class messages:
    class GetScheduledHistoryRequest(_Req): pass
    class DeleteScheduledMessagesRequest(_Req): pass
    class GetChatInviteImportersRequest(_Req): pass
    class HideChatJoinRequestRequest(_Req): pass
    class EditChatDefaultBannedRightsRequest(_Req): pass
    class GetBotCallbackAnswerRequest(_Req): pass
