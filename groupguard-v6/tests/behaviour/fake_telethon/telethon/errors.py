class RPCError(Exception):
    pass
class ChatAdminRequiredError(RPCError):
    pass
class MessageDeleteForbiddenError(RPCError):
    pass
class UserAdminInvalidError(RPCError):
    pass
class ChatNotModifiedError(RPCError):
    pass
class FloodWaitError(RPCError):
    def __init__(self, seconds=1):
        self.seconds = seconds
class ChatForwardsRestrictedError(RPCError):
    pass
class ChatWriteForbiddenError(RPCError):
    pass
class ChannelPrivateError(RPCError):
    pass
class UserNotParticipantError(RPCError):
    pass
class UserBannedInChannelError(RPCError):
    pass
class MessageIdInvalidError(RPCError):
    pass
class ScheduleTooMuchError(RPCError):
    pass
class BotResponseTimeoutError(RPCError):
    pass
class DataInvalidError(RPCError):
    pass
class MsgIdInvalidError(RPCError):
    pass
class PeerIdInvalidError(RPCError):
    pass
class PeerFloodError(RPCError):
    pass
