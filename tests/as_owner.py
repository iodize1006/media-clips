"""Tests' stand-in for a signed-in server owner.

Sign-in can't be turned off in the app, so tests of everything behind it
replace the session lookup instead: everyone_is_owner() makes every request
the owner's, whatever cookie it carries. Nothing in the app reads a switch
for this; it lives here and in tools/mock_server.py, neither of which is
in the image.

REAL is the app's own lookup, for tests of sign-in itself (test_auth):
    mock.patch.object(AU, "session_user", as_owner.REAL)
"""
import auth as AU
import clipper as c

REAL = AU.session_user


def owner(token=None):
    return {"id": str(c.OWNER_PLEX_ID), "username": "admin", "thumb": None, "admin": True, "blocked": False}


def everyone_is_owner():
    AU.session_user = owner
