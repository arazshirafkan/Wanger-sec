from .tl import types

_BASE = 10 ** 12

def get_peer_id(p):
    if isinstance(p, types.PeerUser):
        return p.user_id
    if isinstance(p, types.PeerChannel):
        return -(_BASE + p.channel_id)
    if isinstance(p, types.Channel):
        return -(_BASE + p.id)
    if isinstance(p, types.User):
        return p.id
    raise TypeError(p)

def resolve_id(marked):
    if marked <= -_BASE:
        return -marked - _BASE, types.PeerChannel
    if marked < 0:
        return -marked, None
    return marked, types.PeerUser

def get_input_user(u):
    return ("input_user", u.id)
