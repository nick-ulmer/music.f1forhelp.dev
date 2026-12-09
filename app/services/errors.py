"""
errors.py - the one custom exception used by the ingest pipeline.

`IngestError` means "this download failed for a reason the user can understand"
(bad URL, playlist URL, already in the library, site refused, and so on). Its
message is shown to the user in the web page. Any OTHER exception is treated as
a bug: it is logged in full on the server and the user only sees a generic
message, so internal details never leak into the page.
"""


class IngestError(Exception):
    """A user-facing, expected failure while adding a track."""


class JobCancelled(Exception):
    """The user pressed Cancel; the job stops and the item in progress is discarded."""
