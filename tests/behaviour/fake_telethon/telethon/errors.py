class RPCError(Exception):
    pass
class ChatAdminRequiredError(RPCError):
    pass
class MessageDeleteForbiddenError(RPCError):
    pass
class FloodWaitError(RPCError):
    def __init__(self, seconds=1):
        self.seconds = seconds
class ChatForwardsRestrictedError(RPCError):
    pass
