class _Builder:
    def __init__(self, *a, **k):
        self.args, self.kwargs = a, k
class NewMessage(_Builder): pass
class MessageEdited(_Builder): pass
class Album(_Builder): pass
class ChatAction(_Builder): pass
class Raw(_Builder): pass
